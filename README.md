# CV Matcher

[![Tests](https://github.com/elk1o/ai-cv-matcher/actions/workflows/tests.yml/badge.svg)](https://github.com/elk1o/ai-cv-matcher/actions/workflows/tests.yml)

CV Matcher is a web application that compares a job offer with your CV. You upload your CV, paste a job offer, review the profile extracted from your CV, and get a compatibility percentage together with a checklist of the requirements you meet, partially meet, or miss, each backed by evidence from your own profile.

The backend is built with FastAPI, LangChain, and LangGraph, with Gemini as the model. The frontend is a dependency-free web app (plain HTML, CSS and JavaScript) served by the same FastAPI app, so the whole project is a single deployment.

The whole application is protected by an access key, so that strangers who find the URL cannot use up the shared LLM quota. The current version works end to end: it reads a PDF or DOCX CV, stores the text of the CV and of the offer, and runs a multi-agent LangGraph graph that extracts a structured profile from the CV and the requirements from the offer in parallel, and then pauses so the user can review the profile (human in the loop). After the review, the graph compares the profile with each requirement of the offer (`evaluate`, one LLM call), checks in code that every quoted evidence really appears in the profile (`verify_evidence`, with a bounded retry loop), and computes the score in code (`compute_score`). The interface then shows the score, each requirement next to the part of the CV that supports it, and a closing text chosen by score range, and lets you download all of it as a PDF report. See [Project status](#project-status) for what works today and what comes next.

## What is included

- A FastAPI application that serves a health check and the static frontend from a single URL.
- **Access control**: the whole application, frontend and API, requires a shared access key kept in an environment variable. The user types it in a login page and the server sets a signed session cookie. The application does not start without that variable. See [Access control](#access-control).
- Pydantic schemas for the API contract in `app/schemas.py`, with input validation (length limits, score range, allowed statuses).
- **Step 1, CV upload** (`POST /cv`): the file type is detected from its content, the text is extracted locally from PDF (PyMuPDF) or DOCX (python-docx, including tables) and stored in memory. **No LLM is called in this step.**
- **Step 2, offer upload** (`POST /offer`): the pasted text is validated, stripped, and stored in memory. **No LLM is called in this step either.**
- **Step 3, analysis** (`POST /match`): a LangGraph graph runs two LLM extractions in parallel (the profile from the CV, the requirements from the offer), then **pauses at a human review node** (`interrupt()` with a checkpointer) and returns the profile and a `thread_id` so the user can review it.
- **Step 3b, result** (`POST /match/{thread_id}/resume`): resumes the paused graph with the profile confirmed by the user, runs `evaluate` (the only node that reasons about the match), `verify_evidence` and `compute_score` (both in code), and returns `{score, requirements}`.
- **PDF report** (`POST /match/{thread_id}/report`): the comparison (score, bars and one card per requirement), the conclusions, and the offer and confirmed profile, built from the finished analysis, with the look of the web app. No LLM call, and the report is not stored on the server. See [PDF report](#pdf-report).
- **Data deletion** (`DELETE /profile`): removes the stored profile and the raw CV and offer texts.
- Three prompts in `app/prompts.py` (CV extraction, offer extraction and evaluation), structured in five sections (role, context, exact task, constraints with guardrails, output format).
- A pytest suite in `tests/` (CV files, extraction and evaluation nodes, graph wiring, the human-review pause and the retry loop, endpoints, access control, errors, prompts, and schemas) and a GitHub Actions workflow that runs it on every push and pull request. The tests never call the LLM.
- A four-step frontend written in plain HTML, CSS and JavaScript, connected to the backend (see [Frontend](#frontend)): upload the CV, paste the offer, analyse (review the extracted profile and read the result) and a closing "Conclusiones" step with the report download.
- A welcome page with a short explanation, then the login page (`static/login.html`), and a "Cerrar sesión" button. Any `401` from the API sends the user back to the login page.
- A defined API contract between the frontend and the backend, described below.

### How the steps fit together

```text
Step 1  POST /cv      validate file, extract text locally, store it       (no LLM)
Step 2  POST /offer   validate text, store it                             (no LLM)
Step 3  POST /match   LangGraph graph
                      ├── extract_profile  (CV text   -> Profile)   ┐ in parallel,
                      └── extract_offer    (offer text -> requirements) ┘ two LLM calls
                              │ (both finished: join)
                              ▼
                      review_human   <- interrupt(): the graph PAUSES here
                      -> returns {thread_id, profile} for manual review
Step 3b POST /match/{thread_id}/resume  -> resumes with the confirmed profile
                      evaluate         <- ONE LLM call: OK / Partial / KO + a quote per requirement
                      verify_evidence  <- code: the quote must appear in the profile (back to evaluate if not)
                      compute_score    <- code: OK = 1, Partial = 0.5, KO = 0 -> 0-100
                      -> returns {score, requirements}
Step 4  front-end: a closing text chosen by the score, read from static/scoring.json
        POST /match/{thread_id}/report  -> PDF of the finished analysis   (no LLM)
```

Only the CV profile is reviewed by the user; the requirements extracted from the offer are accepted as the model returned them.

### CV file handling

`POST /cv` runs two steps, each with its own error type so the router can answer with the right HTTP status:

1. **Detect the file type by its magic bytes**, not by its name or extension. A PDF starts with `%PDF`; a DOCX is a ZIP that contains `word/document.xml`; old `.doc` files (OLE) are rejected with a clear message. Password-protected PDFs and corrupt files are rejected too.
2. **Extract the text.** PDF blocks are sorted so two-column CVs read in order; DOCX paragraphs and tables keep the document order, and merged table cells are not duplicated. A DOCX whose uncompressed size exceeds 50 MB is rejected before opening it (zip bomb protection).

The file service (`app/services/cv_extraction.py`) does not import FastAPI. It raises its own exceptions and the router translates them:

| Exception | Meaning | HTTP status |
|---|---|---|
| `UnsupportedFileError` | Not a valid PDF/DOCX, `.doc`, corrupt, password-protected, or oversized DOCX | 415 |
| `EmptyCVError` | The file has no extractable text (for example, a scanned PDF) | 422 |

Uploads larger than 5 MB are rejected with `413`; the server reads at most 5 MB + 1 byte, so an oversized file is never fully loaded in memory.

### PDF report

`POST /match/{thread_id}/report` receives `{"date": "YYYY-MM-DD"}` (the user's local date, used only in the file name; the report itself shows no date) and returns `informe-compatibilidad-YYYY-MM-DD.pdf`.

- **The data comes from the finished thread**, not from the client: the offer that was analysed, the profile confirmed by the user, the requirements and the score. `get_finished_analysis` (`builder.py`) only reads it. An unknown thread gives `404` (also after a server restart) and an unfinished one `409`.
- **Built with PyMuPDF**, the library that already reads the CVs, in `app/services/report_pdf.py`. Nothing is written to disk or kept in memory on the server.
- **Every text is treated as untrusted.** It is HTML-escaped; control, format and surrogate characters are removed; long words get invisible break points (otherwise the overflow is silently lost); and emojis lose their modifiers, which the fonts cannot draw. Emojis come out in black and white.
- **Limits.** The profile is cut at 60,000 characters with a notice in the report, and the layout stops at 100 pages.
- **Content, in order**: the compatibility (score, bars and requirement cards), the conclusions, and "Tu información" (the offer and the profile).
- **Look**: a light version of the web app: white page with the network of nodes, the light blue strip, translucent cards, pills and two-sided requirement cards. MuPDF only lays out the text; every shape is drawn by the code, underneath it. The colors are copied into `report_pdf.py`, so a change in `style.css` has to be repeated there.
- **Page breaks.** Each block is laid out on its own and boxes are never split. A MuPDF text that starts where not even its first line fits draws nothing more, so running text only starts when there is room. `tests/test_report.py` covers both.
- **One report at a time**: a lock, because MuPDF does not support several threads.

### The analysis graph

The graph lives in `app/graph/`:

| File | Content |
|---|---|
| `state.py` | `MatchState`, the shared state. `log` uses a reducer so parallel nodes can both write to it. |
| `nodes.py` | The nodes (`extract_profile`, `extract_offer`, `review_human`, `evaluate`, `verify_evidence`, `compute_score`), the draft schemas sent to the model, the cleaning functions, the retry routing and the LLM call. |
| `builder.py` | Compiles the graph once, with an in-memory checkpointer, starts a run for each analysis (`build_graph`), resumes a paused one (`resume_graph`) and reads a finished one (`get_finished_analysis`). |
| `errors.py` | Domain exceptions and their user-facing messages (in Spanish). |

How the extraction nodes work:

- **One LLM helper for both nodes.** `_ask_llm_to_extract(system_prompt, text, schema, what)` builds the prompt (the text is sent between `<text>` and `</text>`), calls Gemini with structured output, and translates provider errors into domain errors.
- **Limit-free draft schemas.** Gemini rejects schemas with many nested limits ("too many states for serving"), so the model fills `_ProfileDraft` and `_OfferDraft` without limits and the limits are applied afterwards in code (`_to_profile`, `_to_requirements`).
- **Cleaning in code.** Long fields are truncated, entries without a title are dropped, each profile section is capped at 50 entries, and requirements are trimmed, deduplicated ignoring capitalization (a duplicate that is mandatory anywhere stays mandatory), and capped at 30. If no requirement is found, the node raises an error instead of continuing with an empty list.
- **At most 30,000 characters of the CV** are sent to the model.
- **Retries and timeout** are constants in `nodes.py` (`LLM_MAX_RETRIES`, `LLM_TIMEOUT_SECONDS`).

Errors raised inside a node propagate unchanged out of the graph, and the router translates them:

| Exception | Meaning | HTTP status |
|---|---|---|
| `ModelQuotaError` | The shared Gemini quota or rate limit is exhausted | 503 |
| `ModelUnavailableError` | Gemini is overloaded or returned a server error | 503 |
| `ExtractionError` | The model failed, returned an invalid result, or the offer has no requirements | 502 |

#### Human review (interrupt)

The graph does not finish after the extraction: it stops at `review_human` so the user can correct the profile before anything is evaluated.

- **`interrupt()` and a checkpointer.** `review_human` calls `interrupt()`, which stops the graph and saves its state in a `MemorySaver` checkpointer. The first call returns the state reached so far, and `POST /match` answers with the extracted profile and the `thread_id` of that run.
- **The graph is compiled once**, at import time, not on every request. The checkpointer lives inside the compiled graph; if each request compiled its own, a later request could never find the paused run.
- **One `thread_id` per analysis** (`uuid4`). It identifies the paused run, so two users analysing at the same time do not interfere.
- **`review_human` does nothing else.** When the graph resumes, the node runs again from its first line, so it contains no LLM call that would be repeated. The profile sent back by the user is validated as a `Profile` before replacing the one the model produced.
- **The extraction is not repeated on resume**: only the interrupted node runs again.
- **Resuming** (`POST /match/{thread_id}/resume`, `resume_graph` in `builder.py`). Before resuming, it checks with `get_state` that the thread exists and is paused at `review_human`; otherwise it raises `ThreadNotFoundError` (`404`). A second resume of the same thread (a double click) therefore gets `404` and does not run again. Threads never expire by time: they live in memory until the server restarts. It then runs `evaluate`, `verify_evidence` and `compute_score` and returns `{score, requirements}`.
- **The checkpointer registers our types.** `MemorySaver` uses a `JsonPlusSerializer` with `allowed_msgpack_modules` listing `app.schemas.Profile`, `Requirement`, `OfferRequirement` and `OfferResponse`. Without it, langgraph warns when reading them from a checkpoint and will block them in a future version. Any new type stored in the state must be added to `_ALLOWED_MSGPACK_MODULES` in `builder.py`.
- **Both extraction branches must finish first.** `review_human` is joined to both (`add_edge(["extract_profile", "extract_offer"], "review_human")`); two separate edges would run it twice.

#### Evaluation (after the review)

- **`evaluate` is the only node that reasons**, with ONE LLM call. The model receives the confirmed profile and the numbered requirements and answers, per requirement, `number`, `status` (`OK`, `Partial` or `KO`) and a literal quote (`evidence`). The schema has no limits and `status` is a plain string, because Gemini rejects nested limits; both are validated in code. The text of each requirement always comes from the offer, never from the model, and a missing, repeated or unknown status counts as `KO`.
- **`verify_evidence` is code.** The model sometimes invents quotes, so every `OK` or `Partial` quote must appear in the profile (ignoring case, whitespace, quote marks and ellipsis). If something is not found and there are attempts left (`MAX_EVALUATION_ATTEMPTS = 2`, counted in `attempts`), the graph goes back to `evaluate`. When the attempts are over, the unverified evaluations become `KO` without evidence, so an invented quote never reaches the user and the loop always ends.
- **`compute_score` is code**, never the model: `OK` = 1, `Partial` = 0.5, `KO` = 0, the average as a percentage rounded half up. The same evaluations always give the same score. Whether a mandatory requirement should weigh more than a nice-to-have is still an open decision.

The extraction prompts ask for the output in Spanish: if the CV or the offer is written in another language, the profile and the requirements are translated, except proper names, technologies, and tools.

## Frontend

Plain HTML, CSS and JavaScript in `static/`, with no build step and no dependencies. Every value that comes from the backend is written with `textContent`, never `innerHTML`.

**Flow.** Without a session the browser lands on `login.html`, which has two phases: a welcome card (headline, a short explanation, the three steps of the analysis, the privacy note and an "Empezar" button) and then the access form. With a valid key, `index.html` shows the four steps:

1. **Tu CV**: upload and consent.
2. **Oferta**: paste the text, or use an example.
3. **Análisis**: start the analysis, review and edit the extracted profile, confirm, and read the result. While the score is being computed, the edit, remove and add buttons of every section are disabled.
4. **Conclusiones**: a text chosen by the score range, with a count of met, partial and missing requirements, a list of next steps and the "Descargar informe (PDF)" button.

**Profile review.** Each section is a list of entries with "Editar" and "Quitar". Skills are usually many, so they are shown as chips (name plus a small edit and remove button); the other sections stay as cards.

**Result.** The score with a bar, then a summary with three bars (Cumple, Parcial, No cumple) whose width is proportional to the largest count (a bar with a count of 0 keeps the minimum width that fits its text). Below, each requirement is a card with two sides: the offer (quoted, neutral) and the CV (colored by status, with the quote from the profile or "Nada en tu perfil lo respalda."). The offer text is the requirement as the model extracted it, possibly translated or reworded, not a literal copy.

**Conclusions.** `static/scoring.json` has one entry per range (0-25, 26-50, 51-75, 76-100) with a title, three short paragraphs and four next steps. The tone is always positive and the text is generic, not tied to any sector. It is the single source for the screen and for the PDF report: the front end requests it and the backend reads it from disk. To change a range or a text, edit that file.

**Report download.** The first click generates the PDF; while it does, the button, "Volver al detalle", "Analizar otra oferta" and "Borrar mis datos" are disabled. The file is kept only in the page's memory, so going back to the result and returning downloads the same one without a new request. It is discarded with the result: another offer, "Borrar mis datos", an expired review, logout or reload.

**Look.** A light blue strip with the logo and "Análisis de candidaturas laborales con inteligencia artificial" is common to every screen. The page is dark, with an animated network of nodes drawn on a canvas (`bg.js`), and cards in dark translucent glass with light text. The animation runs slower, not frozen, when the system asks to reduce motion, and there is no pause control. `favicon.svg` is the logo. The welcome page and the access form need `bg.js`, `favicon.svg` and `style.css` before login, so they are in the public paths of `app/auth.py`.

## Design decisions

- **The score is not computed by the LLM.** The model judges each requirement against the profile, citing the exact profile entry; the quote is then checked in code, and the percentage is calculated in code (OK = 1, Partial = 0.5, KO = 0), so it is reproducible and explainable. The one thing code cannot check is whether a real quote really supports the requirement: that judgement stays with the model.
- **The application is closed by default.** It will not start without `ACCESS_KEY`, and without it every route except `/health` answers `503`. A deployment that forgot the variable fails visibly instead of publishing an open application that spends the Gemini quota.
- **Steps 1 and 2 do not use AI.** Uploading only validates and extracts text; all LLM work happens in step 3, inside one graph, so quota is only spent when the user starts the analysis.
- **The user reviews the extracted profile.** Extraction errors would silently contaminate the match, so the graph pauses (`interrupt()`) and lets the user edit the profile before evaluating. The offer is not reviewed.
- **Untrusted input is treated as untrusted.** Job offers and CV text can carry prompt injection. The text is sent between `<text>` tags, the system prompt tells the model to treat it as data and to ignore instructions inside it, and the frontend renders every backend value with `textContent`, never `innerHTML`.
- **Privacy by design.** A CV is personal data: the original file is never stored, the raw CV and offer texts live only in memory and are removed by `DELETE /profile`, error messages never include the CV text, and the frontend exposes a "Delete my data" action. The prompt also tells the model to leave out contact data (name, email, phone, address). Note that the CV text is sent to Google Gemini for step 3, and the interface says so. The PDF report is built on request and not stored. Known limitation: the checkpointer keeps the CV and offer texts of every analysis, paused or finished, in memory until the server restarts, and `DELETE /profile` does not remove those runs yet, so a report can still be requested with a finished `thread_id`.
- **Limits are enforced in code, not trusted to the LLM.** Oversized fields are truncated instead of rejected, because a 201-character title does not justify an error.
- **Quota and overload errors are not the user's fault.** When the shared Gemini quota is exhausted or the model is overloaded, the API answers `503`, not `429`, with a generic message; the provider's details are never sent to the client.
- **Services do not import FastAPI.** They raise domain exceptions; the routers translate them into HTTP responses.

## Access control

The application is meant for a small group, so it uses one shared access key instead of user accounts.

**Why there is a key:** every analysis calls the LLM, and the Gemini quota is shared and limited. Without the key, anyone who found the public URL could exhaust it and leave the application unusable. The key decides who can use it; it does not limit how much someone who has it can use (a daily usage quota is not implemented yet).

How it works:

1. The key is read from the `ACCESS_KEY` environment variable. The user types it in `static/login.html`.
2. `POST /auth/login` compares it in constant time. If it matches, the server sets a **cookie** (`HttpOnly`, `SameSite=Strict`, `Secure` when the request came through https) that lasts 8 hours. The cookie is created and checked by the backend; JavaScript cannot read it.
3. The cookie never contains the key. It holds an expiry time and an HMAC signature made with `SESSION_SECRET`, a separate secret, so a stolen cookie gives no material to guess the key offline.
4. A middleware in `app/auth.py` lets a request through only if its cookie is valid. Without a session, a browser asking for a page is redirected to `/login.html` and API calls get `401`. Only `/health` and what the login page needs (`login.html`, `login.js`, `style.css`, `bg.js`, `favicon.svg`) are public. Protected responses are sent with `Cache-Control: no-store`, so the browser does not show them again after logout.
5. `POST /auth/logout` deletes the cookie.

Protection against guessing the key:

- A wrong key waits one second before answering.
- After **5 failed attempts in 15 minutes**, the client is blocked and gets `429` with a `Retry-After` header. While blocked, even the right key is refused. A successful login resets the counter.
- Clients are told apart by address. Behind Render's proxy the last entry of `X-Forwarded-For` is used, because the entries before it can be written by the client. This assumes the proxy appends the real address at the end; check it after deploying (if every user were counted as the same client, five failures from one person would block everybody).

Limitations:

- The key is shared, and all users work on the same single anonymous user's data. Per-user isolation is planned.
- Sessions are stateless: logging out removes the cookie from that browser, but a stolen cookie stays valid until it expires (8 hours) or until `SESSION_SECRET` changes.
- If `SESSION_SECRET` is not set, a random one is generated at every start, so all sessions end when the server restarts.
- The attempt counter is in memory and per process: it resets on restart.
- Use a long, random key. The limit on attempts makes guessing slow, not impossible.

## Technology

Python, FastAPI, Uvicorn, Pydantic, `python-multipart` for file uploads, PyMuPDF and python-docx to read CVs (PyMuPDF also writes the PDF report), LangChain with `langchain-google-genai` (Gemini) and LangGraph for the multi-agent graph, pytest and HTTPX for tests, GitHub Actions for continuous integration, and vanilla HTML, CSS, and JavaScript for the frontend. A vector store is planned for a later phase. The pinned dependency versions are listed in [requirements.txt](requirements.txt).

## Repository structure

```text
.
├── .github/
│   └── workflows/
│       └── tests.yml          # runs pytest on every push and pull request
├── app/
│   ├── __init__.py
│   ├── main.py                # app creation, access middleware, routers, static files mounted last
│   ├── auth.py                # access key, signed session cookie, middleware
│   ├── login_limiter.py       # limit of failed login attempts per client
│   ├── schemas.py             # Pydantic models for the API contract
│   ├── prompts.py             # system prompts: CV extraction, offer extraction, evaluation
│   ├── graph/
│   │   ├── state.py           # MatchState (shared state of the graph)
│   │   ├── nodes.py           # all nodes, cleaning functions, retry routing, LLM call
│   │   ├── builder.py         # compiles the graph once (checkpointer), starts and resumes a run
│   │   └── errors.py          # domain exceptions and user messages
│   ├── routers/
│   │   ├── auth.py            # POST /auth/login and POST /auth/logout
│   │   ├── cv.py              # POST /cv
│   │   ├── offer.py           # POST /offer
│   │   ├── match.py           # POST /match, .../{thread_id}/resume and .../report
│   │   └── profile.py         # DELETE /profile
│   └── services/
│       ├── cv_extraction.py   # file detection and text extraction (no LLM)
│       ├── document_store.py  # in-memory store of the raw CV and offer texts
│       ├── report_pdf.py      # PDF report of a finished analysis (no LLM)
│       └── profile_store.py   # in-memory store of the profile
├── static/
│   ├── index.html             # the four steps
│   ├── login.html             # welcome page, then the access key screen
│   ├── login.js
│   ├── app.js                 # steps, API calls, result, conclusions, report download
│   ├── scoring.json       # closing texts by score range (screen and report)
│   ├── bg.js                  # animated network background (canvas)
│   ├── favicon.svg
│   └── style.css
├── tests/
│   ├── conftest.py            # sets ACCESS_KEY for the tests and gives every client a session
│   ├── test_auth.py           # access key, session cookie, login limit, startup without key
│   ├── test_cv.py             # file detection, text extraction, /cv and /profile
│   ├── test_health.py         # /health
│   ├── test_offer.py          # /offer
│   ├── test_nodes.py          # extraction and evaluation nodes, verification, score, LLM error handling
│   ├── test_graph.py          # graph wiring, pause at review_human, resume, retry loop
│   ├── test_match.py          # POST /match, resume, report and their HTTP error codes
│   ├── test_errors.py         # domain exceptions
│   ├── test_prompts.py        # sanity checks of the system prompts
│   ├── test_report.py         # PDF report: content, hostile text, limits, page breaks
│   └── test_schemas.py        # schema validation
├── .gitignore
├── LICENSE
├── requirements.txt
└── README.md
```

## Getting started

Use Python 3.10 or newer, then create and activate a virtual environment from the repository root and install the dependencies:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

On Windows PowerShell, activate the environment with `.venv\Scripts\Activate.ps1`.

The backend needs these environment variables. Put them in a `.env` file at the repository root (it is loaded at startup and ignored by git) or export them in your shell:

```text
ACCESS_KEY=<long random key the users type to enter>
SESSION_SECRET=<another long random value, different from ACCESS_KEY>   # optional
GEMINI_MODEL=<name of the Gemini model to use>
GOOGLE_API_KEY=<your Google AI API key>
```

- `ACCESS_KEY` is **required**: the application refuses to start without it.
- `SESSION_SECRET` is optional. Without it a random one is used and all sessions end when the server restarts. Set it if you want sessions to survive restarts; change it to close every session.
- `GEMINI_MODEL` and `GOOGLE_API_KEY` are used by the analysis step. If `GEMINI_MODEL` is missing, `POST /match` fails when it reaches the LLM. Steps 1 and 2 do not need them.
- The tests need none of these: `tests/conftest.py` sets its own values.

To generate a random value: `python -c "import secrets; print(secrets.token_urlsafe(32))"`. Do not commit `.env` or any credentials.

## Running the application

Run the server from the repository root:

```bash
uvicorn app.main:app --reload
```

Then open:

- `http://127.0.0.1:8000/` for the four-step interface (it sends you to the welcome and login page until you enter the key).
- `http://127.0.0.1:8000/health` for the health check (the only route that needs no key).
- `http://127.0.0.1:8000/docs` for the interactive API documentation generated by FastAPI (also behind the login).

The static files are mounted last in `app/main.py` on purpose: a mount on `/` would otherwise capture every route registered after it.

The frontend has no automated tests: check it by hand in a browser (hard reload with Ctrl+F5 after changing static files, because they are cached).

## Running tests

Install the dependencies as described in [Getting started](#getting-started), then run from the repository root:

```bash
python -m pytest tests -v
```

Use `-s` as well if you want to see the output printed by the tests:

```bash
python -m pytest tests -vs
```

The tests are deterministic, need no network or API key, and consume no quota:

- CV tests build PDF and DOCX files in memory.
- Node tests replace `ChatGoogleGenerativeAI` with a fake model, so the real prompt template and the real error handling run. They cover the cleaning functions, the retries and timeout passed to the client, the translation of a rate limit (429) into `ModelQuotaError`, of a provider error into `ModelUnavailableError`, and of anything else into `ExtractionError`.
- Graph tests replace the extraction nodes with fakes (and compile a fresh graph for each test) to check the wiring, that both branches run with their own text, that the graph pauses at `review_human` with a real `thread_id`, that resuming applies the profile edited by the user without calling the model again, that an unknown or already resumed thread raises `ThreadNotFoundError`, that an invalid profile is rejected, that threads are independent, that the checkpointer does not warn about unregistered types, and that errors reach the router unchanged.
- Access tests check what is blocked and what is public, the cookie flags, forged and expired cookies, the secret rotation, the limit of failed attempts, that the application answers `503` without `ACCESS_KEY`, and (in a separate process) that it refuses to start without it.
- `tests/conftest.py` sets `ACCESS_KEY` and `SESSION_SECRET` before the app is imported and gives every test client a valid session, so the other tests do not need to log in; the access tests remove it.
- Router tests replace the graph and check the preconditions (`409` when a step is missing) and every error code, including `POST /match/{thread_id}/resume` (`200`, `404`, `422`, `502`, `503`, `401` without a session). One test runs the real graph with fake extraction nodes: `POST /match`, then resume, then a second resume (`404`).
- Evaluation tests (`test_nodes.py`, `test_graph.py`) cover the mapping of the model output (missing, repeated or unknown statuses count as `KO`), the verification of quotes (case, whitespace and quote marks), the retry loop and its end when the attempts are over, and the score (weights, rounding half up, determinism).
- Prompt tests catch stray curly braces (which LangChain would read as template variables) and leftover tags that contradict the human message.
- Step 1 and step 2 tests check that the LLM is never called.
- Report tests read the text back from the PDF (content, hostile text, size limits, page breaks) and, in `test_match.py`, cover `200`, `401`, `404`, `409`, `422` and `500` with the real graph and fake model nodes.

### Continuous integration

The workflow in `.github/workflows/tests.yml` runs the same command on every push to `master` and on every pull request. It installs the dependencies from `requirements.txt` on Python 3.12 and has read-only access to the repository. It only reports the result of the tests; it does not deploy anything. Deployment is handled separately by Render (see [Deployment](#deployment)).

## API contract

This is the contract defined by the schemas in `app/schemas.py`. Every endpoint except `/health`, `POST /auth/login`, and `POST /auth/logout` needs the session cookie obtained at login.

| Action | Endpoint | Request | Response |
|---|---|---|---|
| Log in | `POST /auth/login` | `{"key": "..."}` | `204 No Content` and the session cookie |
| Log out | `POST /auth/logout` | none | `204 No Content` |
| Upload a CV | `POST /cv` | `multipart/form-data`, field `file` | `{"characters": 1234}` |
| Upload an offer | `POST /offer` | `{"offer": "..."}` | `{"characters": 1234}` |
| Start the analysis | `POST /match` | none (uses the stored CV and offer) | `{"thread_id": "...", "profile": {...}}`; the graph is paused waiting for the review |
| Delete the user's data | `DELETE /profile` | none | `204 No Content` |
| Resume the analysis | `POST /match/{thread_id}/resume` | `{"profile": {...}}` | `{"score": 72, "requirements": [...]}` |
| Download the report | `POST /match/{thread_id}/report` | `{"date": "2026-03-07"}` | the PDF (`application/pdf`, as an attachment) |

A profile has the sections `experience`, `education`, `courses`, `skills`, `languages`, and `achievements`, each a list of up to 50 entries. An entry is `{"title": "...", "detail": "..."}`: `title` is required (1 to 200 characters), `detail` is optional (up to 2000), and surrounding whitespace is stripped.

The offer text must be between 10 and 8000 characters after stripping. The result `score` is an integer from 0 to 100. Each requirement of the result is `{"text": "...", "status": "...", "evidence": "..."}`, where `status` is `OK`, `Partial`, or `KO`, and `evidence` is optional and `null` when the profile has nothing to support the requirement.

Error responses (the `detail` message is in Spanish, since the user sees it):

| Endpoint | Status | When |
|---|---|---|
| Any protected endpoint | `401` | No valid session (API calls; browsers asking for a page are redirected to `/login.html`) |
| Any endpoint except `/health` | `503` | `ACCESS_KEY` is not configured on the server |
| `POST /auth/login` | `401` | Wrong key |
| `POST /auth/login` | `422` | The key is missing, empty, or longer than 200 characters |
| `POST /auth/login` | `429` | Too many failed attempts; `Retry-After` says how many seconds to wait |
| `POST /cv` | `413` | The file is larger than 5 MB |
| `POST /cv` | `415` | The file is not a valid PDF or DOCX (also `.doc`, corrupt, password-protected) |
| `POST /cv` | `422` | The file has no extractable text, or the `file` field is missing |
| `POST /offer` | `422` | The offer is shorter than 10 characters after stripping, or longer than 8000 |
| `POST /match` | `409` | The CV or the offer has not been uploaded yet |
| `POST /match` | `502` | The model failed, returned an invalid result, or the offer has no requirements |
| `POST /match` | `503` | The shared model quota is exhausted, or the model is overloaded |
| `POST /match/{thread_id}/resume` | `404` | The thread does not exist or is no longer waiting for the review (for example, a second resume of the same thread) |
| `POST /match/{thread_id}/resume` | `422` | The profile is invalid |
| `POST /match/{thread_id}/resume` | `502` | The model failed or returned an invalid result |
| `POST /match/{thread_id}/resume` | `503` | The shared model quota is exhausted, or the model is overloaded |
| `POST /match/{thread_id}/report` | `404` | The analysis does not exist (for example, the server restarted) |
| `POST /match/{thread_id}/report` | `409` | The analysis has no result yet |
| `POST /match/{thread_id}/report` | `422` | The date is missing or invalid |
| `POST /match/{thread_id}/report` | `500` | The PDF could not be built (fixed message, no CV content) |

Texts and profiles are kept in memory under a single anonymous user, so they are lost on restart.

## Deployment

The target platform is the Render free plan, deploying directly from GitHub:

- Build command: `pip install -r requirements.txt`
- Start command: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
- Environment variables (Environment tab of the service): `ACCESS_KEY` (required: without it the deploy fails to start), `SESSION_SECRET` (optional, keeps sessions across restarts), `GOOGLE_API_KEY`, and `GEMINI_MODEL`.
- The health check path is `/health`; it is public and does not call the model.

After deploying, open the URL in a private window: it must ask for the key.

Free web services sleep after a period of inactivity, so the first request can take around a minute. Free instance disks are ephemeral, so persistent data will need an external database.

## Project status

The project is under development.

Done:

- FastAPI application serving the health check and the frontend.
- Pydantic schemas for the API contract, with validation.
- Step 1 and step 2: server-side validation, local text extraction, and in-memory storage, without any LLM call.
- LangGraph graph with the two extraction nodes running in parallel, error handling for quota and overload, and `POST /match` returning the profile for review.
- Human review: `review_human` with `interrupt()`, an in-memory checkpointer, the graph compiled once, and a real `thread_id` per analysis.
- `POST /match/{thread_id}/resume`: resumes the paused graph with the confirmed profile (`404` for an unknown or already finished thread). It then evaluates the requirements and returns `{score, requirements}`.
- `evaluate` (one LLM call), `verify_evidence` (quotes must appear in the profile, with a bounded retry loop) and `compute_score` (in code).
- Access control: shared key in an environment variable, login page, signed session cookie, logout, `SESSION_SECRET` separated from the key, limit of failed attempts, and a startup check that refuses to run without the key.
- Extraction prompts structured in five sections, with prompt-injection guardrails and Spanish output.
- Frontend with four steps (the fourth, "Conclusiones", with the report download), character counters, loading indicators, the profile review screen (skills as chips) and the result with each requirement next to its evidence. See [Frontend](#frontend).
- A welcome page, a common light blue strip on every screen, dark glass cards, an animated network background and a favicon.
- pytest suite and a GitHub Actions workflow that runs it on every push and pull request.
- PDF report of the analysis, downloaded from the last step.

Next:

1. Delete the runs of the checkpointer when the user deletes their data, and clean up abandoned ones.
2. Add persistence (an optional, consented "save my profile"), per-user data isolation, per-user access, and a daily usage quota.

## Author

elk1o.dev@gmail.com

## License

This project is licensed under the MIT License. See [LICENSE](LICENSE) for details.
"""
Nodes of the matching graph. Each one is a function: state in, partial state out.
"""
import os
import re
import logging
import math
from app.graph.state import MatchState
from app.schemas import OfferRequirement, OfferResponse, Profile, Requirement
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.exceptions import ModelRateLimitError, ModelAPIError
from langgraph.types import interrupt
from app.graph.errors import ExtractionError, ModelQuotaError, QUOTA_MESSAGE, \
ModelUnavailableError, MODEL_UNAVAILABLE_MESSAGE
from pydantic import BaseModel
from app.prompts import CV_EXTRACTION_SYSTEM_PROMPT, OFFER_EXTRACTION_SYSTEM_PROMPT, EVALUATION_SYSTEM_PROMPT

logger = logging.getLogger(__name__)

MAX_TEXT_CHARS = 30_000  # max CV text length sent to the LLM
MAX_TITLE_CHARS = 200
MAX_DETAIL_CHARS = 2000
MAX_ENTRIES_PER_SECTION = 50
_PROFILE_SECTIONS = ["experience", "education", "courses", "skills", "languages", "achievements"]

LLM_MAX_RETRIES = 2
LLM_TIMEOUT_SECONDS = 90

MAX_EVALUATION_ATTEMPTS = 2  # evaluate runs at most this many times (1 try + 1 retry)
MAX_EVIDENCE_CHARS = 500
SCORE_WEIGHTS = {"OK": 1.0, "Partial": 0.5, "KO": 0.0}

MAX_REQUIREMENTS = 30
MAX_REQUIREMENT_CHARS = 300

class _RequirementDraft(BaseModel):
    """Requirement as returned by the LLM. No limits (Gemini rejects nested limits)."""
    text: str
    mandatory: bool

class _OfferDraft(BaseModel):
    """Schema sent to the LLM for the offer. The limits are applied in _to_requirements."""
    requirements: list[_RequirementDraft]

class _EntryDraft(BaseModel):
    """Entry as returned by the LLM. No limits: Gemini rejects schemas with many nested
    limits ("too many states for serving")."""
    title: str
    detail: str

class _ProfileDraft(BaseModel):
    """Schema sent to the LLM. The limits are applied afterwards, in _to_profile."""
    experience: list[_EntryDraft]
    education: list[_EntryDraft]
    courses: list[_EntryDraft]
    skills: list[_EntryDraft]
    languages: list[_EntryDraft]
    achievements: list[_EntryDraft]

def _clean_entries(entries: list[_EntryDraft]) -> list[dict]:
    cleaned = []
    for entry in entries:
        title = entry.title.strip()[:MAX_TITLE_CHARS].strip()
        if not title:  # an entry without a title is useless
            continue
        cleaned.append({"title": title, "detail": entry.detail.strip()[:MAX_DETAIL_CHARS]})
    return cleaned[:MAX_ENTRIES_PER_SECTION]

def _to_profile(draft: _ProfileDraft) -> Profile:
    """Apply the limits to the LLM draft and validate it as a Profile.

    Fields are truncated instead of rejected: a 201-character title does not justify a 502.
    """
    data = {name: _clean_entries(getattr(draft, name)) for name in _ProfileDraft.model_fields}
    return Profile.model_validate(data)

def _to_requirements(draft: _OfferDraft) -> list[Requirement]:
    """Clean the LLM draft: trim, truncate, drop empty and duplicated requirements."""
    unique: dict[str, Requirement] = {}
    for item in draft.requirements:
        text = item.text.strip()[:MAX_REQUIREMENT_CHARS].strip()
        if not text:  # a requirement without text is useless
            continue
        key = text.casefold()  # same requirement with different capitalization
        if key in unique:
            if item.mandatory:  # if it appears as mandatory anywhere, keep it mandatory
                unique[key].mandatory = True
            continue
        unique[key] = Requirement(text=text, mandatory=item.mandatory)

    requirements = list(unique.values())[:MAX_REQUIREMENTS]
    if not requirements:
        raise ExtractionError("No se han encontrado requisitos en la oferta. Revisa el texto.")
    return requirements

def _build_prompt(system_prompt: str) -> ChatPromptTemplate:
    return ChatPromptTemplate.from_messages(
        [("system", system_prompt), ("human", "<text>\n{text_to_analyze}\n</text>")]
    )

def _ask_llm_to_extract(system_prompt, text, schema, what):
    # Lazy import: faster startup, and the tests do not need the Google SDK.
    from langchain_google_genai import ChatGoogleGenerativeAI

    model = os.environ.get("GEMINI_MODEL")
    if not model:
        raise RuntimeError("Falta la variable de entorno GEMINI_MODEL.")

    prompt = _build_prompt(system_prompt)
    llm = ChatGoogleGenerativeAI(model=model, max_retries=LLM_MAX_RETRIES, timeout=LLM_TIMEOUT_SECONDS)

    chain = prompt | llm.with_structured_output(schema)
    try:
        result = chain.invoke({"text_to_analyze": text})
        return schema.model_validate(result)
    except ModelRateLimitError as exc:
        logger.warning("Model quota exceeded: %s", type(exc).__name__)
        raise ModelQuotaError(QUOTA_MESSAGE) from exc
    except ModelAPIError as exc:
        logger.warning("Model unavailable: %s", type(exc).__name__)
        raise ModelUnavailableError(MODEL_UNAVAILABLE_MESSAGE) from exc
    except Exception as exc:
        logger.exception("Extraction of %s failed: %s", what, type(exc).__name__)
        raise ExtractionError(f"No se pudo extraer {what}. Inténtalo de nuevo.") from exc


def extract_profile(state: MatchState) -> MatchState:
    """ Get cv text and extract structured info with LLM """
    draft = _ask_llm_to_extract(
        CV_EXTRACTION_SYSTEM_PROMPT, state["cv_text"][:MAX_TEXT_CHARS], _ProfileDraft, "el perfil del CV"
    )
    return {
        "profile": _to_profile(draft),
        "log": ["Estructurado el texto del CV"]
    }    

def extract_offer(state: MatchState) -> MatchState:
    """ Get offer text and extract the requirements with LLM """
    draft = _ask_llm_to_extract(
        OFFER_EXTRACTION_SYSTEM_PROMPT, state["offer_text"], _OfferDraft, "los requisitos de la oferta"
    )
    return {
        "requirements": _to_requirements(draft),
        "log": ["Estructurado el texto de la oferta"]
    }
        
def review_human(state: MatchState) -> MatchState:
    """Pause the graph so the user can edit profile (HITL).

    Keep this node alone: when the graph resumes, the node runs again from its first line,
    so an LLM call inside it would be repeated.
    """
    # interrupt() stops the graph here. The value passed in Command(resume=...) is what it returns.
    edited = interrupt({"profile": state["profile"].model_dump()})
    return {
        "profile": Profile.model_validate(edited),
        "log": ["Perfil revisado por el usuario"],
    }

class _EvaluationDraft(BaseModel):
    """One evaluation as returned by the LLM. No limits, and status is a plain string: it is
    validated in code (see _to_evaluations)."""
    number: int
    status: str
    evidence: str


class _EvaluationsDraft(BaseModel):
    evaluations: list[_EvaluationDraft]
    

def _profile_lines(profile: Profile) -> list[str]:
    """Every entry of the profile as one line "title: detail". These are the only lines the
    LLM may quote, and the ones verify_evidence searches."""
    lines = []
    for section in _PROFILE_SECTIONS:
        for entry in getattr(profile, section):
            lines.append(f"{entry.title}: {entry.detail}" if entry.detail else entry.title)
    return lines


def _format_for_evaluation(profile: Profile, requirements: list[Requirement]) -> str:
    parts = ["PERFIL"]
    for section in _PROFILE_SECTIONS:
        entries = getattr(profile, section)
        if entries:
            parts.append(f"[{section}]")
            parts += [f"- {e.title}: {e.detail}" if e.detail else f"- {e.title}" for e in entries]
    parts.append("\nREQUISITOS")
    parts += [f"{i}. {r.text}" for i, r in enumerate(requirements, start=1)]
    return "\n".join(parts)


def _to_evaluations(draft: _EvaluationsDraft, requirements: list[Requirement]) -> list[OfferRequirement]:
    """One evaluation per requirement, in the order of the offer. The text always comes from
    our requirements (never from the LLM). A missing, repeated or unknown status counts as KO."""
    by_number = {}
    for item in draft.evaluations:
        by_number.setdefault(item.number, item)  # if the LLM repeats a number, the first wins

    evaluations = []
    for number, requirement in enumerate(requirements, start=1):
        item = by_number.get(number)
        status = item.status.strip() if item else "KO"
        evidence = item.evidence.strip()[:MAX_EVIDENCE_CHARS].strip() if item else ""
        if status not in SCORE_WEIGHTS:
            status = "KO"
        if status == "KO" or not evidence:
            evidence = ""
        if status != "KO" and not evidence:  # OK/Partial without a quote cannot be verified
            status = "KO"
        evaluations.append(
            OfferRequirement(text=requirement.text, status=status, evidence=evidence or None)
        )
    return evaluations


def evaluate(state: MatchState) -> MatchState:
    """Compare every requirement with the profile. Writes `evaluations` and `attempts`."""
    requirements = state["requirements"]
    draft = _ask_llm_to_extract(
        EVALUATION_SYSTEM_PROMPT,
        _format_for_evaluation(state["profile"], requirements),
        _EvaluationsDraft,
        "la evaluación de los requisitos",
    )
    return {
        "evaluations": _to_evaluations(draft, requirements),
        "attempts": state.get("attempts", 0) + 1,
        "log": ["Requisitos evaluados"],
    }


def _normalize(text: str) -> str:
    """Casefold and collapse whitespace, so that line breaks and capitalization do not matter."""
    return re.sub(r"\s+", " ", text).casefold().strip()


def _quote_core(evidence: str) -> str:
    """Drop the quotes and ellipsis the LLM often adds around a literal quote."""
    return _normalize(evidence.strip(" \t\n\"'“”«»…").removesuffix("...").removeprefix("..."))


def _unverified(state: MatchState) -> list[int]:
    """Indexes of the evaluations whose evidence does not appear in the profile."""
    haystack = _normalize("\n".join(_profile_lines(state["profile"])))
    bad = []
    for i, item in enumerate(state["evaluations"]):
        if item.status == "KO":
            continue
        core = _quote_core(item.evidence or "")
        if not core or core not in haystack:
            bad.append(i)
    return bad


def verify_evidence(state: MatchState) -> MatchState:
    """Check that each evidence really appears in the profile (code, no LLM).

    If something is invented and there are attempts left, leave it as is: the graph goes back
    to evaluate (see route_after_verify). With no attempts left, an unverified evaluation is
    downgraded to KO without evidence, so the invented quote never reaches the user.
    """
    bad = _unverified(state)
    if not bad or state.get("attempts", 0) < MAX_EVALUATION_ATTEMPTS:
        return {"log": [f"Evidencias verificadas ({len(bad)} sin verificar)"]}

    evaluations = list(state["evaluations"])
    for i in bad:
        evaluations[i] = OfferRequirement(text=evaluations[i].text, status="KO", evidence=None)
    return {"evaluations": evaluations, "log": [f"{len(bad)} evidencias no verificadas pasadas a KO"]}


def route_after_verify(state: MatchState) -> str:
    """Retry loop: go back to evaluate while something is unverified (verify_evidence has
    already downgraded it when the attempts are over, so the loop always ends)."""
    return "evaluate" if _unverified(state) else "compute_score"


def compute_score(state: MatchState) -> MatchState:
    """Score computed in code (never by the LLM). Writes `result`."""
    evaluations = state["evaluations"]
    total = sum(SCORE_WEIGHTS[item.status] for item in evaluations)
    # floor(x + 0.5) rounds halves up; Python's round() would round 72.5 to 72 but 73.5 to 74.
    score = math.floor(100 * total / len(evaluations) + 0.5) if evaluations else 0
    return {
        "result": OfferResponse(score=score, requirements=evaluations),
        "log": [f"Puntuación calculada: {score}"],
    }

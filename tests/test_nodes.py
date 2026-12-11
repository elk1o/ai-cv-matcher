"""Tests of the extraction nodes (app/graph/nodes.py). The LLM is never called: the Google
client is replaced by a fake, so the real prompt template and the real error handling run."""
import pytest
from langchain_core.exceptions import ModelAPIError, ModelRateLimitError
from langchain_core.runnables import RunnableLambda

from app.graph import nodes
from app.schemas import OfferRequirement, Profile, ProfileEntry, Requirement
from app.graph.errors import (
    MODEL_UNAVAILABLE_MESSAGE,
    QUOTA_MESSAGE,
    ExtractionError,
    ModelQuotaError,
    ModelUnavailableError,
)
from app.graph.nodes import (
    MAX_EVALUATION_ATTEMPTS,
    MAX_EVIDENCE_CHARS,
    _EvaluationDraft,
    _EvaluationsDraft,
    _format_for_evaluation,
    _profile_lines,
    _to_evaluations,
    compute_score,
    evaluate,
    route_after_verify,
    verify_evidence,
    MAX_REQUIREMENT_CHARS,
    MAX_REQUIREMENTS,
    _build_prompt,
    _ask_llm_to_extract,
    _EntryDraft,
    _OfferDraft,
    _ProfileDraft,
    _RequirementDraft,
    _to_profile,
    _to_requirements,
    extract_offer,
    extract_profile,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def make_profile_draft(**sections) -> _ProfileDraft:
    base = {name: [] for name in _ProfileDraft.model_fields}
    base.update({k: [_EntryDraft(**e) for e in v] for k, v in sections.items()})
    return _ProfileDraft(**base)


def make_offer_draft(*items) -> _OfferDraft:
    return _OfferDraft(requirements=[_RequirementDraft(text=t, mandatory=m) for t, m in items])


class FakeGoogleModel:
    """Stands in for ChatGoogleGenerativeAI. `behaviour` receives what the chain sends to the
    model (the rendered prompt) and either returns the structured result or raises."""

    created_with: dict = {}
    behaviour = None

    def __init__(self, **kwargs):
        FakeGoogleModel.created_with = kwargs

    def with_structured_output(self, schema):
        return RunnableLambda(lambda prompt_value: FakeGoogleModel.behaviour(prompt_value))


@pytest.fixture
def fake_model(monkeypatch):
    """Installs the fake model. Usage: fake_model(lambda prompt_value: result_or_raise)."""
    monkeypatch.setenv("GEMINI_MODEL", "fake-model")
    monkeypatch.setattr("langchain_google_genai.ChatGoogleGenerativeAI", FakeGoogleModel)

    def install(behaviour):
        FakeGoogleModel.behaviour = behaviour

    return install


# ---------------------------------------------------------------------------
# Prompt template
# ---------------------------------------------------------------------------
def test_prompt_wraps_the_text_in_text_tags():
    prompt = _build_prompt("sistema")
    assert prompt.input_variables == ["text_to_analyze"]
    human = prompt.invoke({"text_to_analyze": "hola"}).messages[1].content
    assert human == "<text>\nhola\n</text>"


# ---------------------------------------------------------------------------
# _to_profile
# ---------------------------------------------------------------------------
def test_to_profile_returns_profile():
    draft = make_profile_draft(skills=[{"title": "Python", "detail": ""}])
    assert _to_profile(draft).skills[0].title == "Python"


def test_to_profile_truncates_long_fields():
    draft = make_profile_draft(skills=[{"title": "T" * 500, "detail": "D" * 5000}])
    entry = _to_profile(draft).skills[0]
    assert len(entry.title) == 200
    assert len(entry.detail) == 2000


def test_to_profile_drops_entries_without_title():
    draft = make_profile_draft(skills=[{"title": "   ", "detail": "x"}, {"title": "SQL", "detail": ""}])
    assert [e.title for e in _to_profile(draft).skills] == ["SQL"]


def test_to_profile_caps_entries_per_section():
    draft = make_profile_draft(skills=[{"title": f"skill {i}", "detail": ""} for i in range(80)])
    assert len(_to_profile(draft).skills) == 50


@pytest.mark.parametrize("draft_class", [_ProfileDraft, _OfferDraft])
def test_draft_schemas_have_no_limits(draft_class):
    # Gemini rejects schemas with nested limits ("too many states"): the ones we send must have none.
    schema = str(draft_class.model_json_schema())
    for keyword in ("maxItems", "minItems", "maxLength", "minLength"):
        assert keyword not in schema


# ---------------------------------------------------------------------------
# _to_requirements
# ---------------------------------------------------------------------------
def test_to_requirements_trims_and_drops_empty():
    result = _to_requirements(make_offer_draft(("  Python  ", True), ("", True), ("   ", False), ("Inglés B2", False)))
    assert [(r.text, r.mandatory) for r in result] == [("Python", True), ("Inglés B2", False)]


def test_to_requirements_truncates_long_text():
    result = _to_requirements(make_offer_draft(("a" * 500, True)))
    assert len(result[0].text) == MAX_REQUIREMENT_CHARS


def test_to_requirements_caps_the_number_of_requirements():
    result = _to_requirements(make_offer_draft(*[(f"requisito {i}", True) for i in range(MAX_REQUIREMENTS + 10)]))
    assert len(result) == MAX_REQUIREMENTS


def test_to_requirements_removes_duplicates_ignoring_case():
    result = _to_requirements(make_offer_draft(("Docker", False), ("docker", False), ("DOCKER", False)))
    assert [r.text for r in result] == ["Docker"]


def test_to_requirements_keeps_mandatory_if_any_duplicate_is_mandatory():
    result = _to_requirements(make_offer_draft(("Docker", False), ("docker", True)))
    assert len(result) == 1 and result[0].mandatory is True


@pytest.mark.parametrize("items", [(), (("   ", True),)])
def test_to_requirements_rejects_an_empty_result(items):
    with pytest.raises(ExtractionError, match="requisitos"):
        _to_requirements(make_offer_draft(*items))


# ---------------------------------------------------------------------------
# _ask_llm_to_extract (fake Google model, real template and real error handling)
# ---------------------------------------------------------------------------
def test_ask_llm_returns_the_validated_schema(fake_model):
    fake_model(lambda _prompt: make_offer_draft(("Python", True)))
    result = _ask_llm_to_extract("sistema", "oferta", _OfferDraft, "los requisitos")
    assert isinstance(result, _OfferDraft)
    assert result.requirements[0].text == "Python"


def test_ask_llm_sends_the_text_inside_text_tags(fake_model):
    seen = {}

    def behaviour(prompt_value):
        seen["messages"] = prompt_value.messages
        return make_offer_draft(("Python", True))

    fake_model(behaviour)
    _ask_llm_to_extract("sistema", "texto de la oferta", _OfferDraft, "los requisitos")
    assert seen["messages"][0].content == "sistema"
    assert seen["messages"][1].content == "<text>\ntexto de la oferta\n</text>"


def test_ask_llm_uses_the_configured_retries_and_timeout(fake_model):
    fake_model(lambda _prompt: make_offer_draft(("Python", True)))
    _ask_llm_to_extract("sistema", "oferta", _OfferDraft, "los requisitos")
    assert FakeGoogleModel.created_with["model"] == "fake-model"
    assert FakeGoogleModel.created_with["max_retries"] == nodes.LLM_MAX_RETRIES
    assert FakeGoogleModel.created_with["timeout"] == nodes.LLM_TIMEOUT_SECONDS


def test_ask_llm_requires_the_model_name(monkeypatch):
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    with pytest.raises(RuntimeError, match="GEMINI_MODEL"):
        _ask_llm_to_extract("sistema", "texto", _OfferDraft, "los requisitos")


def test_ask_llm_turns_rate_limit_into_quota_error(fake_model):
    error = ModelRateLimitError("429 RESOURCE_EXHAUSTED gemini-x quota")

    def behaviour(_prompt):
        raise error

    fake_model(behaviour)
    with pytest.raises(ModelQuotaError) as info:
        _ask_llm_to_extract("sistema", "texto", _OfferDraft, "los requisitos")
    assert str(info.value) == QUOTA_MESSAGE  # provider details are not leaked
    assert info.value.__cause__ is error


def test_ask_llm_turns_provider_503_into_unavailable_error(fake_model):
    error = ModelAPIError("503 UNAVAILABLE high demand")

    def behaviour(_prompt):
        raise error

    fake_model(behaviour)
    with pytest.raises(ModelUnavailableError) as info:
        _ask_llm_to_extract("sistema", "texto", _OfferDraft, "los requisitos")
    assert str(info.value) == MODEL_UNAVAILABLE_MESSAGE
    assert info.value.__cause__ is error


def test_ask_llm_wraps_any_other_error_in_extraction_error(fake_model):
    def behaviour(_prompt):
        raise TimeoutError("sin red")

    fake_model(behaviour)
    with pytest.raises(ExtractionError, match="los requisitos de la oferta"):
        _ask_llm_to_extract("sistema", "texto", _OfferDraft, "los requisitos de la oferta")


def test_ask_llm_rejects_an_empty_model_output(fake_model):
    fake_model(lambda _prompt: None)
    with pytest.raises(ExtractionError):
        _ask_llm_to_extract("sistema", "texto", _OfferDraft, "los requisitos")


def test_ask_llm_rejects_output_that_does_not_match_the_schema(fake_model):
    fake_model(lambda _prompt: {"requirements": "no es una lista"})
    with pytest.raises(ExtractionError):
        _ask_llm_to_extract("sistema", "texto", _OfferDraft, "los requisitos")


# ---------------------------------------------------------------------------
# The two nodes
# ---------------------------------------------------------------------------
def test_extract_profile_node_returns_profile_and_log(monkeypatch):
    seen = {}

    def fake_ask(system_prompt, text, schema, what):
        seen.update(system_prompt=system_prompt, text=text, schema=schema)
        return make_profile_draft(skills=[{"title": "Python", "detail": ""}])

    monkeypatch.setattr(nodes, "_ask_llm_to_extract", fake_ask)
    out = extract_profile({"cv_text": "mi cv"})
    assert seen["schema"] is _ProfileDraft
    assert seen["system_prompt"] == nodes.CV_EXTRACTION_SYSTEM_PROMPT
    assert seen["text"] == "mi cv"
    assert out["profile"].skills[0].title == "Python"
    assert len(out["log"]) == 1


def test_extract_profile_node_limits_the_cv_text_sent_to_the_model(monkeypatch):
    seen = {}

    def fake_ask(system_prompt, text, schema, what):
        seen["length"] = len(text)
        return make_profile_draft()

    monkeypatch.setattr(nodes, "_ask_llm_to_extract", fake_ask)
    extract_profile({"cv_text": "a" * (nodes.MAX_TEXT_CHARS + 1000)})
    assert seen["length"] == nodes.MAX_TEXT_CHARS


def test_extract_offer_node_returns_clean_requirements(monkeypatch):
    seen = {}

    def fake_ask(system_prompt, text, schema, what):
        seen.update(system_prompt=system_prompt, text=text, schema=schema)
        return make_offer_draft(("  Python  ", True), ("Docker", False))

    monkeypatch.setattr(nodes, "_ask_llm_to_extract", fake_ask)
    out = extract_offer({"offer_text": "la oferta"})
    assert seen["schema"] is _OfferDraft
    assert seen["system_prompt"] == nodes.OFFER_EXTRACTION_SYSTEM_PROMPT
    assert [(r.text, r.mandatory) for r in out["requirements"]] == [("Python", True), ("Docker", False)]
    assert len(out["log"]) == 1

# ---------------------------------------------------------------------------
# evaluate / verify_evidence / compute_score
# ---------------------------------------------------------------------------
PROFILE = Profile(
    experience=[ProfileEntry(title="Backend en Acme", detail="3 años con Python y FastAPI")],
    skills=[ProfileEntry(title="Docker")],
)
REQS = [
    Requirement(text="3+ años de Python", mandatory=True),
    Requirement(text="Docker", mandatory=True),
    Requirement(text="Kubernetes", mandatory=False),
]


def draft_of(*items) -> _EvaluationsDraft:
    return _EvaluationsDraft(
        evaluations=[_EvaluationDraft(number=n, status=s, evidence=e) for n, s, e in items]
    )


def make_state(evaluations, attempts=1, profile=PROFILE):
    return {"profile": profile, "requirements": REQS, "evaluations": evaluations, "attempts": attempts}


def ev(status, evidence=None, text="r"):
    return OfferRequirement(text=text, status=status, evidence=evidence)


def test_evaluation_draft_schema_has_no_limits():
    schema = str(_EvaluationsDraft.model_json_schema())
    for keyword in ("maxItems", "minItems", "maxLength", "minLength", "enum"):
        assert keyword not in schema


def test_format_for_evaluation_numbers_the_requirements_and_lists_the_profile():
    text = _format_for_evaluation(PROFILE, REQS)
    assert "1. 3+ años de Python" in text and "3. Kubernetes" in text
    assert "- Backend en Acme: 3 años con Python y FastAPI" in text
    assert "- Docker" in text


def test_to_evaluations_keeps_the_order_and_the_text_of_the_offer():
    draft = draft_of((2, "OK", "Docker"), (1, "Partial", "3 años con Python"), (3, "KO", ""))
    result = _to_evaluations(draft, REQS)
    assert [r.text for r in result] == [r.text for r in REQS]  # texts come from our requirements
    assert [r.status for r in result] == ["Partial", "OK", "KO"]
    assert result[2].evidence is None


def test_to_evaluations_missing_requirement_is_ko():
    result = _to_evaluations(draft_of((1, "OK", "Docker")), REQS)
    assert [r.status for r in result] == ["OK", "KO", "KO"]


@pytest.mark.parametrize("status", ["Maybe", "ok", "", "Cumple"])
def test_to_evaluations_unknown_status_is_ko(status):
    result = _to_evaluations(draft_of((1, status, "Docker")), REQS)
    assert result[0].status == "KO" and result[0].evidence is None


def test_to_evaluations_ok_without_evidence_is_ko():
    assert _to_evaluations(draft_of((1, "OK", "  ")), REQS)[0].status == "KO"


def test_to_evaluations_ko_never_keeps_evidence_and_truncates_long_evidence():
    result = _to_evaluations(draft_of((1, "KO", "algo"), (2, "OK", "D" * 5000)), REQS)
    assert result[0].evidence is None
    assert len(result[1].evidence) == MAX_EVIDENCE_CHARS


def test_to_evaluations_repeated_number_first_one_wins():
    result = _to_evaluations(draft_of((1, "OK", "Docker"), (1, "KO", "")), REQS)
    assert result[0].status == "OK"


def test_evaluate_node_calls_the_model_once_and_counts_the_attempt(fake_model):
    prompts = []

    def behaviour(prompt_value):
        prompts.append(prompt_value.to_string())
        return draft_of((1, "OK", "3 años con Python y FastAPI"), (2, "OK", "Docker"), (3, "KO", ""))

    fake_model(behaviour)
    out = evaluate({"profile": PROFILE, "requirements": REQS, "attempts": 1})
    assert len(prompts) == 1
    assert "Kubernetes" in prompts[0] and "Docker" in prompts[0]
    assert out["attempts"] == 2
    assert [e.status for e in out["evaluations"]] == ["OK", "OK", "KO"]


def test_evaluate_node_translates_quota_errors(fake_model):
    def behaviour(_pv):
        raise ModelRateLimitError("429")

    fake_model(behaviour)
    with pytest.raises(ModelQuotaError):
        evaluate({"profile": PROFILE, "requirements": REQS})


def test_profile_lines_has_every_entry():
    assert _profile_lines(PROFILE) == ["Backend en Acme: 3 años con Python y FastAPI", "Docker"]


@pytest.mark.parametrize(
    "evidence",
    ["Docker", "docker", "3 años con Python", '"3 años con Python"', "…3 años con Python…", "3  años\ncon Python"],
)
def test_verify_accepts_literal_quotes_ignoring_case_whitespace_and_quote_marks(evidence):
    state = make_state([ev("OK", evidence)])
    assert route_after_verify(state) == "compute_score"
    verify_evidence(state)  # nothing to change


@pytest.mark.parametrize("evidence", ["Kubernetes", "5 años con Python", "Docker y Kubernetes", None, ""])
def test_verify_detects_an_invented_or_missing_quote(evidence):
    state = make_state([ev("OK", evidence)], attempts=1)
    assert route_after_verify(state) == "evaluate"
    assert "evaluations" not in verify_evidence(state)  # attempts left: leave it for the retry


def test_verify_downgrades_unverified_evaluations_when_attempts_are_over():
    state = make_state([ev("OK", "inventado", "a"), ev("Partial", "Docker", "b"), ev("KO", None, "c")],
                       attempts=MAX_EVALUATION_ATTEMPTS)
    out = verify_evidence(state)["evaluations"]
    assert [(e.status, e.evidence) for e in out] == [("KO", None), ("Partial", "Docker"), ("KO", None)]
    assert [e.text for e in out] == ["a", "b", "c"]
    assert route_after_verify({**state, "evaluations": out}) == "compute_score"  # the loop ends


def test_verify_does_not_look_for_quotes_in_ko():
    assert route_after_verify(make_state([ev("KO", None)])) == "compute_score"


@pytest.mark.parametrize(
    "statuses, score",
    [
        (["OK", "OK", "OK"], 100),
        (["KO", "KO", "KO"], 0),
        (["OK", "Partial", "KO"], 50),
        (["Partial"], 50),
        (["OK", "OK", "Partial"], 83),   # 83.33 -> 83
        (["OK", "Partial", "Partial", "KO", "KO", "KO", "KO", "KO"], 25),
        (["Partial"] * 3 + ["KO"] * 5, 19),  # 18.75 -> 19
        (["Partial"] + ["KO"] * 7, 6),  # 6.25 -> 6
        (["Partial", "KO"] * 1, 25),
    ],
)
def test_compute_score_is_ok_1_partial_half_ko_0(statuses, score):
    evaluations = [ev(s, "x" if s != "KO" else None) for s in statuses]
    result = compute_score({"evaluations": evaluations})["result"]
    assert result.score == score
    assert result.requirements == evaluations


def test_compute_score_rounds_halves_up():
    # 1 Partial + 1 OK out of 8 = 18.75 is not a half; 4 requirements with 0.5 total = 12.5 -> 13
    evaluations = [ev("Partial", "x")] + [ev("KO")] * 3
    assert compute_score({"evaluations": evaluations})["result"].score == 13


def test_compute_score_is_deterministic():
    evaluations = [ev("OK", "x"), ev("Partial", "x"), ev("KO")]
    assert compute_score({"evaluations": evaluations}) == compute_score({"evaluations": evaluations})


def test_compute_score_without_evaluations_is_zero():
    assert compute_score({"evaluations": []})["result"].score == 0

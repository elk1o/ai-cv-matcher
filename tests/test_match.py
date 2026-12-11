"""Tests of POST /match (router). The graph is replaced by a fake: here only the preconditions
and the translation of errors into HTTP codes are tested."""
import pytest
from fastapi.testclient import TestClient

from app.graph.errors import (
    MODEL_UNAVAILABLE_MESSAGE,
    QUOTA_MESSAGE,
    THREAD_NOT_FOUND_MESSAGE,
    ExtractionError,
    ModelQuotaError,
    ModelUnavailableError,
    ThreadNotFoundError,
)
from app.main import app
from app.graph import builder
from app.schemas import MatchInitialResponse, Profile, OfferRequirement, OfferResponse, ProfileEntry, Requirement
from app.services import document_store

client = TestClient(app)
USER = document_store.DEFAULT_USER


@pytest.fixture(autouse=True)
def clean_store():
    document_store._cv_texts.clear()
    document_store._offer_texts.clear()
    yield
    document_store._cv_texts.clear()
    document_store._offer_texts.clear()


def store_both():
    document_store.save_cv_text(USER, "texto del cv")
    document_store.save_offer_text(USER, "texto de la oferta")


def forbid_graph(monkeypatch):
    def forbidden(*_args):
        raise AssertionError("the graph must not run when a step is missing")

    monkeypatch.setattr("app.routers.match.build_graph", forbidden)


def test_match_requires_cv_and_offer(monkeypatch):
    forbid_graph(monkeypatch)
    assert client.post("/match").status_code == 409


def test_match_requires_the_offer_too(monkeypatch):
    forbid_graph(monkeypatch)
    document_store.save_cv_text(USER, "texto del cv")
    assert client.post("/match").status_code == 409


def test_match_requires_the_cv_too(monkeypatch):
    forbid_graph(monkeypatch)
    document_store.save_offer_text(USER, "texto de la oferta")
    assert client.post("/match").status_code == 409


def test_match_returns_thread_id_and_profile_to_review(monkeypatch):
    store_both()
    seen = {}

    def fake_graph(cv_text, offer_text):
        seen["inputs"] = (cv_text, offer_text)
        return MatchInitialResponse(thread_id="abc-123", profile=Profile(skills=[ProfileEntry(title="Python")]))

    monkeypatch.setattr("app.routers.match.build_graph", fake_graph)
    response = client.post("/match")
    assert response.status_code == 200
    body = response.json()
    assert body["thread_id"] == "abc-123"
    assert body["profile"]["skills"][0]["title"] == "Python"
    assert seen["inputs"] == ("texto del cv", "texto de la oferta")


@pytest.mark.parametrize(
    "error, status, message",
    [
        (ModelQuotaError(QUOTA_MESSAGE), 503, QUOTA_MESSAGE),
        (ModelUnavailableError(MODEL_UNAVAILABLE_MESSAGE), 503, MODEL_UNAVAILABLE_MESSAGE),
        (ExtractionError("No se pudo extraer el perfil del CV."), 502, "No se pudo extraer el perfil del CV."),
    ],
)
def test_match_translates_graph_errors_into_http_codes(monkeypatch, error, status, message):
    store_both()

    def failing(_cv, _offer):
        raise error

    monkeypatch.setattr("app.routers.match.build_graph", failing)
    response = client.post("/match")
    assert response.status_code == status
    assert response.json()["detail"] == message

# ---------------------------------------------------------------------------
# POST /match/{thread_id}/resume
# ---------------------------------------------------------------------------
PROFILE_BODY = {"profile": {"skills": [{"title": "Python"}]}}


def test_resume_returns_score_and_requirements(monkeypatch):
    seen = {}

    def fake_resume(thread_id, profile):
        seen["args"] = (thread_id, profile)
        return OfferResponse(
            score=50, requirements=[OfferRequirement(text="Python", status="Partial", evidence="Python")]
        )

    monkeypatch.setattr("app.routers.match.resume_graph", fake_resume)
    response = client.post("/match/abc-123/resume", json=PROFILE_BODY)
    assert response.status_code == 200
    assert response.json() == {
        "score": 50,
        "requirements": [{"text": "Python", "status": "Partial", "evidence": "Python"}],
    }
    assert seen["args"][0] == "abc-123"
    assert seen["args"][1].skills[0].title == "Python"


def test_resume_unknown_thread_is_404(monkeypatch):
    def missing(_thread_id, _profile):
        raise ThreadNotFoundError(THREAD_NOT_FOUND_MESSAGE)

    monkeypatch.setattr("app.routers.match.resume_graph", missing)
    response = client.post("/match/nope/resume", json=PROFILE_BODY)
    assert response.status_code == 404
    assert response.json()["detail"] == THREAD_NOT_FOUND_MESSAGE


def test_resume_invalid_profile_is_422_and_graph_is_not_called(monkeypatch):
    def forbidden(*_args):
        raise AssertionError("the graph must not run with an invalid profile")

    monkeypatch.setattr("app.routers.match.resume_graph", forbidden)
    body = {"profile": {"skills": [{"title": ""}]}}
    assert client.post("/match/abc/resume", json=body).status_code == 422
    assert client.post("/match/abc/resume", json={}).status_code == 422


@pytest.mark.parametrize(
    "error, status, message",
    [
        (ModelQuotaError(QUOTA_MESSAGE), 503, QUOTA_MESSAGE),
        (ModelUnavailableError(MODEL_UNAVAILABLE_MESSAGE), 503, MODEL_UNAVAILABLE_MESSAGE),
        (ExtractionError("fallo del modelo"), 502, "fallo del modelo"),
    ],
)
def test_resume_translates_model_errors(monkeypatch, error, status, message):
    def failing(_thread_id, _profile):
        raise error

    monkeypatch.setattr("app.routers.match.resume_graph", failing)
    response = client.post("/match/abc/resume", json=PROFILE_BODY)
    assert response.status_code == status
    assert response.json()["detail"] == message


def test_resume_requires_a_session():
    anonymous = TestClient(app)
    anonymous.cookies.clear()
    response = anonymous.post("/match/abc/resume", json=PROFILE_BODY)
    assert response.status_code == 401


def test_full_flow_match_then_resume_then_double_click(monkeypatch):
    # Real graph and router; only the two extraction nodes are fake (no LLM).
    def fake_profile(_state):
        return {"profile": Profile(skills=[ProfileEntry(title="Python")]), "log": ["perfil"]}

    def fake_offer(_state):
        return {"requirements": [Requirement(text="Python", mandatory=True)], "log": ["oferta"]}

    monkeypatch.setattr(builder, "extract_profile", fake_profile)
    monkeypatch.setattr(builder, "extract_offer", fake_offer)
    def fake_evaluate(state):
        evaluations = [
            OfferRequirement(text=r.text, status="OK", evidence="Rust") for r in state["requirements"]
        ]
        return {"evaluations": evaluations, "attempts": 1, "log": ["eval"]}

    monkeypatch.setattr(builder, "evaluate", fake_evaluate)
    monkeypatch.setattr(builder, "_graph", builder._compile_graph())
    store_both()

    started = client.post("/match")
    assert started.status_code == 200
    thread_id = started.json()["thread_id"]

    body = {"profile": {"skills": [{"title": "Rust"}]}}
    resumed = client.post(f"/match/{thread_id}/resume", json=body)
    assert resumed.status_code == 200
    assert resumed.json() == {
        "score": 100,
        "requirements": [{"text": "Python", "status": "OK", "evidence": "Rust"}],
    }

    again = client.post(f"/match/{thread_id}/resume", json=body)  # double click
    assert again.status_code == 404

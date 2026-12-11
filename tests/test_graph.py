"""Tests of the graph wiring (app/graph/builder.py and state.py). The extraction nodes are
replaced by fakes: here we check how they are connected, not what they do."""
import uuid  # NEW (review)

import pytest
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command  # NEW (review)

from app.graph import builder
from app.graph.errors import ExtractionError, ModelQuotaError, ThreadNotFoundError
from app.graph.state import MatchState
from app.schemas import MatchInitialResponse, Profile, ProfileEntry, Requirement


def fake_profile_node(calls):
    def node(state):
        calls.append(("extract_profile", state["cv_text"]))
        return {"profile": Profile(skills=[ProfileEntry(title="Python")]), "log": ["perfil"]}
    return node


def fake_offer_node(calls):
    def node(state):
        calls.append(("extract_offer", state["offer_text"]))
        return {"requirements": [Requirement(text="Python", mandatory=True)], "log": ["oferta"]}
    return node


# NEW (review): the graph is compiled once at import time, so patching builder.extract_profile
# is not enough any more. This fixture patches the nodes and THEN compiles a fresh graph
# (with its own checkpointer) just for the test.
@pytest.fixture
def use_fake_nodes(monkeypatch):
    def install(profile_node=None, offer_node=None, calls=None):
        calls = [] if calls is None else calls
        monkeypatch.setattr(builder, "extract_profile", profile_node or fake_profile_node(calls))
        monkeypatch.setattr(builder, "extract_offer", offer_node or fake_offer_node(calls))
        monkeypatch.setattr(builder, "_graph", builder._compile_graph())
        return calls
    return install


def test_build_graph_runs_both_branches_with_their_own_text(use_fake_nodes):
    calls = use_fake_nodes()
    builder.build_graph("texto cv", "texto oferta")
    assert sorted(calls) == [("extract_offer", "texto oferta"), ("extract_profile", "texto cv")]


def test_build_graph_returns_the_extracted_profile(use_fake_nodes):
    use_fake_nodes()
    result = builder.build_graph("cv", "oferta")
    assert isinstance(result, MatchInitialResponse)
    assert result.profile.skills[0].title == "Python"


# NEW (review)
def test_build_graph_returns_a_real_thread_id(use_fake_nodes):
    use_fake_nodes()
    thread_id = builder.build_graph("cv", "oferta").thread_id
    assert str(uuid.UUID(thread_id)) == thread_id  # raises if it is not a valid uuid


# NEW (review)
def test_each_analysis_gets_its_own_thread_id(use_fake_nodes):
    use_fake_nodes()
    assert builder.build_graph("cv", "oferta").thread_id != builder.build_graph("cv", "oferta").thread_id


@pytest.mark.parametrize("error", [ExtractionError("fallo"), ModelQuotaError("cuota")])
def test_build_graph_propagates_node_errors_unchanged(use_fake_nodes, error):
    # The router relies on this: it translates these exceptions into HTTP codes.
    def failing(_state):
        raise error

    use_fake_nodes(offer_node=failing)
    with pytest.raises(type(error)):
        builder.build_graph("cv", "oferta")


# ---------------------------------------------------------------------------
# NEW (review): human review (interrupt / resume)
# ---------------------------------------------------------------------------
def config_of(thread_id):
    return {"configurable": {"thread_id": thread_id}}


def test_graph_pauses_at_review_human(use_fake_nodes):
    use_fake_nodes()
    thread_id = builder.build_graph("cv", "oferta").thread_id
    snapshot = builder._graph.get_state(config_of(thread_id))
    assert snapshot.next == ("review_human",)  # waiting for the user, not finished


def test_resume_applies_the_profile_edited_by_the_user(use_fake_nodes):
    use_fake_nodes()
    thread_id = builder.build_graph("cv", "oferta").thread_id
    edited = Profile(skills=[ProfileEntry(title="Rust")]).model_dump()
    final = builder._graph.invoke(Command(resume=edited), config_of(thread_id))
    assert [e.title for e in final["profile"].skills] == ["Rust"]  # the edit replaced the LLM's profile
    assert builder._graph.get_state(config_of(thread_id)).next == ()  # finished


def test_resume_does_not_run_the_extraction_again(use_fake_nodes):
    calls = use_fake_nodes()
    thread_id = builder.build_graph("cv", "oferta").thread_id
    assert len(calls) == 2
    builder._graph.invoke(Command(resume=Profile().model_dump()), config_of(thread_id))
    assert len(calls) == 2  # no new LLM calls on resume


def test_resume_rejects_an_invalid_profile(use_fake_nodes):
    use_fake_nodes()
    thread_id = builder.build_graph("cv", "oferta").thread_id
    with pytest.raises(Exception):
        builder._graph.invoke(Command(resume={"skills": [{"title": ""}]}), config_of(thread_id))


def test_threads_are_independent(use_fake_nodes):
    use_fake_nodes()
    first = builder.build_graph("cv", "oferta").thread_id
    second = builder.build_graph("cv", "oferta").thread_id
    edited = Profile(skills=[ProfileEntry(title="Rust")]).model_dump()
    builder._graph.invoke(Command(resume=edited), config_of(first))
    assert builder._graph.get_state(config_of(second)).next == ("review_human",)  # still waiting


def test_resume_graph_applies_the_edited_profile(use_fake_nodes):
    use_fake_nodes()
    thread_id = builder.build_graph("cv", "oferta").thread_id
    edited = Profile(skills=[ProfileEntry(title="Rust")])
    result = builder.resume_graph(thread_id, edited)
    assert [e.title for e in result.profile.skills] == ["Rust"]


def test_resume_graph_does_not_repeat_the_extraction(use_fake_nodes):
    calls = use_fake_nodes()
    thread_id = builder.build_graph("cv", "oferta").thread_id
    builder.resume_graph(thread_id, Profile())
    assert len(calls) == 2


def test_resume_graph_unknown_thread_raises(use_fake_nodes):
    use_fake_nodes()
    with pytest.raises(ThreadNotFoundError):
        builder.resume_graph("no-existe", Profile())


def test_resume_graph_second_resume_raises_and_does_not_run_again(use_fake_nodes):
    use_fake_nodes()
    thread_id = builder.build_graph("cv", "oferta").thread_id
    builder.resume_graph(thread_id, Profile(skills=[ProfileEntry(title="Rust")]))
    with pytest.raises(ThreadNotFoundError):
        builder.resume_graph(thread_id, Profile(skills=[ProfileEntry(title="Go")]))
    final = builder._graph.get_state(config_of(thread_id)).values
    assert [e.title for e in final["profile"].skills] == ["Rust"]  # the second one did not apply


def test_checkpointer_registers_our_types_so_it_does_not_warn(use_fake_nodes, caplog):
    # langgraph warns (and will block in a future version) when it deserializes an
    # unregistered type from a checkpoint. It warns once per type, so reset that memory.
    from langgraph.checkpoint.serde import jsonplus

    jsonplus._warned_unregistered_types.clear()
    use_fake_nodes()
    thread_id = builder.build_graph("cv", "oferta").thread_id
    builder.resume_graph(thread_id, Profile())
    assert "unregistered type" not in caplog.text


def test_state_log_merges_entries_written_by_parallel_nodes():
    # Without the reducer on `log`, two parallel nodes writing it would conflict (or one would be lost).
    workflow = StateGraph(MatchState)
    workflow.add_node("a", lambda _s: {"log": ["from a"]})
    workflow.add_node("b", lambda _s: {"log": ["from b"]})
    workflow.add_edge(START, "a")
    workflow.add_edge(START, "b")
    workflow.add_edge("a", END)
    workflow.add_edge("b", END)
    final = workflow.compile().invoke({"log": ["start"]})
    assert sorted(final["log"]) == ["from a", "from b", "start"]
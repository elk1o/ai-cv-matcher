"""
Builds and runs the matching graph (step 3).
"""
import uuid

from app.graph.state import MatchState
from langgraph.checkpoint.memory import MemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import StateGraph, END, START
from app.graph.nodes import (
    extract_profile, extract_offer, review_human, evaluate, verify_evidence, compute_score,
    route_after_verify,
)
from langgraph.types import Command
from app.graph.errors import (
    ThreadNotFoundError, THREAD_NOT_FOUND_MESSAGE, ANALYSIS_NOT_FOUND_MESSAGE,
    AnalysisNotFinishedError, ANALYSIS_NOT_FINISHED_MESSAGE,
)
from app.schemas import MatchInitialResponse, OfferResponse, Profile

# Our own types stored in the state. The checkpointer only deserializes types it is told about
# (otherwise a warning today and an error in a future langgraph version).
_ALLOWED_MSGPACK_MODULES = [
    ("app.schemas", "Profile"),
    ("app.schemas", "Requirement"),
    ("app.schemas", "OfferRequirement"),
    ("app.schemas", "OfferResponse"),
]


def _compile_graph():
    workflow = StateGraph(MatchState)

    workflow.add_node("extract_profile", extract_profile)
    workflow.add_node("extract_offer", extract_offer)
    workflow.add_node("review_human", review_human)
    workflow.add_node("evaluate", evaluate)
    workflow.add_node("verify_evidence", verify_evidence)
    workflow.add_node("compute_score", compute_score)

    workflow.add_edge(START, "extract_profile")
    workflow.add_edge(START, "extract_offer")

    workflow.add_edge(["extract_profile", "extract_offer"], "review_human")
    workflow.add_edge("review_human", "evaluate")
    workflow.add_edge("evaluate", "verify_evidence")
    # Retry loop: back to evaluate while some evidence is invented (bounded by MAX_EVALUATION_ATTEMPTS).
    workflow.add_conditional_edges(
        "verify_evidence", route_after_verify, {"evaluate": "evaluate", "compute_score": "compute_score"}
    )
    workflow.add_edge("compute_score", END)

    return workflow.compile(
        checkpointer=MemorySaver(serde=JsonPlusSerializer(allowed_msgpack_modules=_ALLOWED_MSGPACK_MODULES))
    )

_graph = _compile_graph()


def build_graph(cv_text: str, offer_text: str):
    thread_id = str(uuid.uuid4())
    config = {"configurable": {"thread_id": thread_id}}

    initial_input = {
        "cv_text": cv_text,
        "offer_text": offer_text,
        "log": []
    }
    
    state = _graph.invoke(initial_input, config)
    
    return MatchInitialResponse(
        thread_id=thread_id,
        profile=state["profile"],
    )

def resume_graph(thread_id: str, profile: Profile) -> OfferResponse:
    """Resume a graph paused at review_human with the profile confirmed by the user.

    Raises ThreadNotFoundError if the thread does not exist or is not paused at review_human
    (for example, it already finished: a second resume must not run again).
    """
    config = {"configurable": {"thread_id": thread_id}}

    snapshot = _graph.get_state(config)
    if snapshot.next != ("review_human",):
        raise ThreadNotFoundError(THREAD_NOT_FOUND_MESSAGE)

    state = _graph.invoke(Command(resume=profile.model_dump()), config)

    return state["result"]

def get_finished_analysis(thread_id: str) -> MatchState:
    """State of a finished analysis (offer text, confirmed profile and result). It only reads.

    Raises ThreadNotFoundError if the thread does not exist and AnalysisNotFinishedError if it
    has not reached the result.
    """
    snapshot = _graph.get_state({"configurable": {"thread_id": thread_id}})
    if not snapshot.values:
        raise ThreadNotFoundError(ANALYSIS_NOT_FOUND_MESSAGE)
    if snapshot.next or "result" not in snapshot.values:
        raise AnalysisNotFinishedError(ANALYSIS_NOT_FINISHED_MESSAGE)
    return snapshot.values

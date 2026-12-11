"""
Builds and runs the matching graph (step 3).
"""
import uuid

from app.graph.state import MatchState
from langgraph.checkpoint.memory import MemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import StateGraph, END, START
from app.graph.nodes import extract_profile, extract_offer, review_human
from langgraph.types import Command
from app.graph.errors import ThreadNotFoundError, THREAD_NOT_FOUND_MESSAGE
from app.schemas import MatchInitialResponse, Profile, ProfileResponse

# Our own types stored in the state. The checkpointer only deserializes types it is told about
# (otherwise a warning today and an error in a future langgraph version).
_ALLOWED_MSGPACK_MODULES = [("app.schemas", "Profile"), ("app.schemas", "Requirement")]


def _compile_graph():
    workflow = StateGraph(MatchState)

    workflow.add_node("extract_profile", extract_profile)
    workflow.add_node("extract_offer", extract_offer)
    workflow.add_node("review_human", review_human)

    workflow.add_edge(START, "extract_profile")
    workflow.add_edge(START, "extract_offer")

    workflow.add_edge(["extract_profile", "extract_offer"], "review_human")
    workflow.add_edge("review_human", END)  # for now; evaluate will go here later

    return workflow.compile(
        checkpointer=MemorySaver(serde=JsonPlusSerializer(allowed_msgpack_modules=_ALLOWED_MSGPACK_MODULES))
    )  # NEW (review)

_graph = _compile_graph()  # NEW (review)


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

def resume_graph(thread_id: str, profile: Profile) -> ProfileResponse:
    """Resume a graph paused at review_human with the profile confirmed by the user.

    Raises ThreadNotFoundError if the thread does not exist or is not paused at review_human
    (for example, it already finished: a second resume must not run again).
    """
    config = {"configurable": {"thread_id": thread_id}}

    snapshot = _graph.get_state(config)
    if snapshot.next != ("review_human",):
        raise ThreadNotFoundError(THREAD_NOT_FOUND_MESSAGE)

    state = _graph.invoke(Command(resume=profile.model_dump()), config)

    # PROVISIONAL: the real response is {score, requirements}. It arrives with evaluate,
    # verify_evidence and compute_score. For now we return the confirmed profile.
    return ProfileResponse(profile=state["profile"])

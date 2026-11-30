"""
Builds and runs the matching graph (step 3).
"""
import uuid

from app.graph.state import MatchState
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import StateGraph, END, START
from app.graph.nodes import extract_profile, extract_offer, review_human
from app.schemas import MatchInitialResponse

def _compile_graph():
    workflow = StateGraph(MatchState)

    workflow.add_node("extract_profile", extract_profile)
    workflow.add_node("extract_offer", extract_offer)
    workflow.add_node("review_human", review_human)

    workflow.add_edge(START, "extract_profile")
    workflow.add_edge(START, "extract_offer")

    workflow.add_edge(["extract_profile", "extract_offer"], "review_human")
    workflow.add_edge("review_human", END)  # for now; evaluate will go here later

    return workflow.compile(checkpointer=MemorySaver())  # NEW (review)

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
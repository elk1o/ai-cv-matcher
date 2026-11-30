import operator
from typing import TypedDict, Annotated, List, Literal

from app.schemas import OfferRequirement, OfferResponse, Profile, Requirement


class MatchState(TypedDict, total=False):
    # --- Inputs (filled by build_graph before the graph starts) ---
    cv_text: str       # raw text of the CV (step 1)
    offer_text: str    # raw text of the job offer (step 2)

    profile: Profile           # written by extract_profile
    requirements: List[Requirement]    # written by extract_offer

    # --- Match ---
    evaluations: List[OfferRequirement]  # written by evaluate (status + evidence per requirement)
    attempts: int                        # evaluate retries, to stop the review loop
    result: OfferResponse                # written by compute_score: the final answer

    log: Annotated[List[str], operator.add]
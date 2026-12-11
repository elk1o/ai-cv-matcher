from fastapi import APIRouter, HTTPException

from app.graph.builder import build_graph, resume_graph
from app.schemas import MatchInitialResponse, ProfileConfirmRequest, ProfileResponse
from app.graph.errors import ExtractionError, ModelQuotaError, ModelUnavailableError, ThreadNotFoundError
from app.services.document_store import DEFAULT_USER, get_cv_text, get_offer_text

router = APIRouter()

@router.post("/match", response_model=MatchInitialResponse)
def match():    
    cv_text = get_cv_text(DEFAULT_USER)
    offer_text = get_offer_text(DEFAULT_USER)
    
    if cv_text is None or offer_text is None:
        raise HTTPException(status_code=409, detail="Primero sube tu CV y la oferta.")
    try:
        return build_graph(cv_text, offer_text)
    except ModelQuotaError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except ModelUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except ExtractionError as exc:
        raise HTTPException(status_code=502, detail=str(exc))


@router.post("/match/{thread_id}/resume", response_model=ProfileResponse)
def resume(thread_id: str, body: ProfileConfirmRequest):
    # response_model is PROVISIONAL (see resume_graph): it will become {score, requirements}.
    try:
        return resume_graph(thread_id, body.profile)
    except ThreadNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ModelQuotaError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except ModelUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except ExtractionError as exc:
        raise HTTPException(status_code=502, detail=str(exc))

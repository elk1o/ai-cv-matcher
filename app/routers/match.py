from fastapi import APIRouter, HTTPException, Response

from app.graph.builder import build_graph, get_finished_analysis, resume_graph
from app.schemas import MatchInitialResponse, OfferResponse, ProfileConfirmRequest, ReportRequest
from app.graph.errors import (
    AnalysisNotFinishedError, ExtractionError, ModelQuotaError, ModelUnavailableError, ThreadNotFoundError,
)
from app.services.document_store import DEFAULT_USER, get_cv_text, get_offer_text
from app.services.report_pdf import ReportError, build_report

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


@router.post("/match/{thread_id}/resume", response_model=OfferResponse)
def resume(thread_id: str, body: ProfileConfirmRequest):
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

@router.post("/match/{thread_id}/report", response_class=Response)
def create_report(thread_id: str, body: ReportRequest):
    try:
        analysis = get_finished_analysis(thread_id)
        result = analysis["result"]
        pdf = build_report(analysis["offer_text"], analysis["profile"], result.requirements, result.score)
    except ThreadNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except AnalysisNotFinishedError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ReportError:
        # Fixed message: the cause could contain text of the CV.
        raise HTTPException(status_code=500, detail="No se pudo generar el informe.")

    filename = f"informe-compatibilidad-{body.date.isoformat()}.pdf"
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )

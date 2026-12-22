class ModelQuotaError(Exception):
    """The model provider's quota or rate limit is exhausted (not the user's fault)."""

QUOTA_MESSAGE = "El servicio ha alcanzado su límite de uso. Inténtalo de nuevo más tarde."

class ExtractionError(Exception):
    """The model did not return a valid profile."""

class ModelUnavailableError(Exception):
    """The model is exhausted (not the user's nor app fault)."""

MODEL_UNAVAILABLE_MESSAGE = "Modelo saturado. Inténtalo de nuevo más tarde."

class ThreadNotFoundError(Exception):
    """The thread does not exist or is no longer waiting for the profile review."""

THREAD_NOT_FOUND_MESSAGE = "La revisión ha caducado. Vuelve a iniciar el análisis."

ANALYSIS_NOT_FOUND_MESSAGE = (
    "El análisis ya no está disponible. Vuelve a iniciarlo para generar el informe."
)

class AnalysisNotFinishedError(Exception):
    """The thread exists but has no result yet."""

ANALYSIS_NOT_FINISHED_MESSAGE = "El análisis todavía no ha terminado."

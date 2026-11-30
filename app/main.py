from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
load_dotenv()
from app.auth import auth_middleware, get_access_key
from app.routers import auth, cv, match, offer, profile 

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"

app = FastAPI(title="CV Matcher")
app.middleware("http")(auth_middleware)

if get_access_key() is None:
    raise RuntimeError("Falta la variable de entorno ACCESS_KEY (ver README). La aplicación no arranca sin ella.")

@app.get("/health")
def health():
    return {"status": "ok"}

app.include_router(auth.router)
app.include_router(cv.router)
app.include_router(offer.router)
app.include_router(match.router)
app.include_router(profile.router)

# The static files are mounted LAST on purpose: a mount on "/" would capture every route registered after it.
app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
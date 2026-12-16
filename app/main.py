import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.api.deps import require_access
from app.api.routes.config import router as config_router
from app.api.routes.health import router as health_router
from app.api.routes.jobs import router as jobs_router
from app.api.routes.notifications import router as notifications_router
from app.api.routes.observability import router as observability_router
from app.api.routes.scoring import router as scoring_router
from app.api.routes.sources import router as sources_router
from app.api.routes.worker import router as worker_router
from app.core.config import get_settings
from app.core.locks import PipelineBusyError
from app.core.logging import setup_logging
from app.sources.custom import SourceError

setup_logging()
logger = logging.getLogger(__name__)
settings = get_settings()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # sempre sobe: ligar/desligar a agenda é decidido pela configuração, em tempo real
    try:
        from app.workers.scheduler import start_scheduler

        app.state.scheduler = await run_in_threadpool(start_scheduler, False)
    except Exception as e:
        app.state.scheduler = None
        logger.warning("Falha ao iniciar scheduler: %s", e)
    yield
    if app.state.scheduler is not None:
        await run_in_threadpool(app.state.scheduler.shutdown)


app = FastAPI(
    title="Job Finder API",
    description="Agente automatizado de busca, filtragem e notificação de vagas",
    version="0.1.0",
    lifespan=lifespan,
)

if settings.cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["*"],
        allow_headers=["Authorization", "Content-Type"],
    )
app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)


@app.exception_handler(PipelineBusyError)
def pipeline_busy(request: Request, exc: PipelineBusyError):
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(SourceError)
def source_error(request: Request, exc: SourceError):
    return JSONResponse(status_code=422, content={"detail": str(exc)})


app.include_router(health_router)
for protected in (
    jobs_router,
    sources_router,
    notifications_router,
    worker_router,
    scoring_router,
    observability_router,
    config_router,
):
    app.include_router(protected, dependencies=[Depends(require_access)])


@app.get("/", tags=["root"])
def root():
    return {
        "name": settings.app_name,
        "version": "0.1.0",
        "env": settings.app_env,
        "docs": "/docs",
        "health": "/health",
        "frontend": "/ui",
    }


# Frontend simples (vanilla HTML/JS) — sem dependência extra (aiofiles)
_STATIC_DIR = Path(__file__).parent / "static"
_INDEX = _STATIC_DIR / "index.html"

if _STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=_STATIC_DIR), name="static")


@app.get("/ui", tags=["frontend"], include_in_schema=False)
def ui():
    if _INDEX.exists():
        return FileResponse(_INDEX, media_type="text/html")
    return {"error": "frontend not built", "expected": str(_INDEX)}


@app.get("/frontend", tags=["frontend"], include_in_schema=False)
def frontend():
    # alias para /ui
    if _INDEX.exists():
        return FileResponse(_INDEX, media_type="text/html")
    return RedirectResponse(url="/ui")


@app.get("/app", tags=["frontend"], include_in_schema=False)
def app_alias():
    return RedirectResponse(url="/ui")


logger.info("App initialized env=%s debug=%s", settings.app_env, settings.debug)

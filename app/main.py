"""Application entry point: builds the FastAPI app and runs it with uvicorn."""

from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.trustedhost import TrustedHostMiddleware

from app import __version__
from app.api.access_log import install_access_log_filter
from app.api.ask_routes import router as ask_router
from app.api.csrf import CSRFMiddleware
from app.api.nylas_routes import router as nylas_router
from app.api.plan_routes import router as plan_router
from app.api.routes import router
from app.api.task_routes import router as task_router
from app.api.session import SessionMiddleware
from app.config import get_settings
from app.database.session import init_db
from app.services.plans import cleanup_old_plans
from app.services.tasks import cleanup_done_tasks


@asynccontextmanager
async def lifespan(application: FastAPI):
    # uvicorn has configured its loggers by now; mask the OAuth code in the access log.
    install_access_log_filter()
    # Create missing tables at startup. Without DATABASE_URL, or with an unreachable
    # database, init_db logs one line and the app runs without storage.
    if await run_in_threadpool(init_db):
        # Delete done tasks older than DONE_TASK_HOURS and plans older than
        # RETENTION_DAYS; neither raises.
        await run_in_threadpool(cleanup_done_tasks, get_settings())
        await run_in_threadpool(cleanup_old_plans, get_settings())
    yield


def create_app() -> FastAPI:
    settings = get_settings()
    application = FastAPI(title=settings.app_name, version=__version__, debug=settings.debug, lifespan=lifespan)
    application.add_middleware(SessionMiddleware)
    # Starlette runs the middleware added last first (add_middleware inserts at position 0).
    # CSRF runs before the session and the routes: a blocked request never reaches them.
    application.add_middleware(CSRFMiddleware, settings=settings)
    # Host check (DNS rebinding) runs before everything, CSRF included: a rebound page is
    # "same-origin" for the browser, so only the Host header gives it away. Unknown host -> 400.
    application.add_middleware(
        TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts, www_redirect=False
    )
    application.include_router(router)
    application.include_router(nylas_router)
    application.include_router(task_router)
    application.include_router(plan_router)
    application.include_router(ask_router)
    return application


app = create_app()


def main() -> None:
    settings = get_settings()
    uvicorn.run("app.main:app", host=settings.host, port=settings.port, reload=settings.debug)


if __name__ == "__main__":
    main()

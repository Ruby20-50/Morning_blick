"""Application entry point: builds the FastAPI app and runs it with uvicorn."""

from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI
from fastapi.concurrency import run_in_threadpool

from app import __version__
from app.api.csrf import CSRFMiddleware
from app.api.nylas_routes import router as nylas_router
from app.api.routes import router
from app.api.task_routes import router as task_router
from app.api.session import SessionMiddleware
from app.config import get_settings
from app.database.session import init_db
from app.services.tasks import cleanup_done_tasks


@asynccontextmanager
async def lifespan(application: FastAPI):
    # Create missing tables at startup. Without DATABASE_URL, or with an unreachable
    # database, init_db logs one line and the app runs without storage.
    if await run_in_threadpool(init_db):
        # Delete done tasks older than DONE_TASK_HOURS; never raises.
        await run_in_threadpool(cleanup_done_tasks, get_settings())
    yield


def create_app() -> FastAPI:
    settings = get_settings()
    application = FastAPI(title=settings.app_name, version=__version__, debug=settings.debug, lifespan=lifespan)
    application.add_middleware(SessionMiddleware)
    # Added last, so it runs first: a blocked request never reaches the session or a route.
    application.add_middleware(CSRFMiddleware, settings=settings)
    application.include_router(router)
    application.include_router(nylas_router)
    application.include_router(task_router)
    return application


app = create_app()


def main() -> None:
    settings = get_settings()
    uvicorn.run("app.main:app", host=settings.host, port=settings.port, reload=settings.debug)


if __name__ == "__main__":
    main()

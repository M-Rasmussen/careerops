from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.api import applicant_info, applicant_profile, applications, companies, discovery, health, jobs, matching, resume_import
from app.config import get_discovery_env
from app.db import SessionLocal
from app.services.worker import SyncWorker

worker = SyncWorker(SessionLocal, get_discovery_env())


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    worker.start()  # no-op when DISCOVERY_WORKER_ENABLED=false (tests)
    yield
    worker.stop()


app = FastAPI(title="CareerOps API", version="0.6.0", lifespan=lifespan)
app.include_router(health.router)
app.include_router(jobs.router)
app.include_router(applications.router)
app.include_router(matching.router)
app.include_router(discovery.router)
app.include_router(companies.router)
app.include_router(applicant_profile.router)
app.include_router(applicant_info.router)
app.include_router(resume_import.router)


@app.exception_handler(RequestValidationError)
async def validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
    # Same shape as FastAPI's default, minus the submitted values ("input"/"ctx"), which can be personal data.
    detail = [{"loc": e["loc"], "msg": e["msg"].removeprefix("Value error, "), "type": e["type"]} for e in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": detail})

import logging
import os
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from app.agent import google_auth
from app.agent.chatgpt_auth import CALLBACK_PATH
from app.api import ai_generation, applicant_info, chatgpt, gmail, applicant_profile, application_documents, applications, companies, conversations, cover_letters, discovery, document_drafts, documents, health, jobs, match_queue, matching, resume_import, resume_preparation
from app.config import get_discovery_env, get_matching_queue_env
from app.db import SessionLocal
from app.services.worker import GmailWorker, MatchWorker, ResumeWorker, SyncWorker

worker = SyncWorker(SessionLocal, get_discovery_env())
match_worker = MatchWorker(SessionLocal, get_matching_queue_env())
resume_worker = ResumeWorker(SessionLocal, os.environ.get("RESUME_WORKER_ENABLED", "true").lower() != "false",
                             max(1, min(int(os.environ.get("RESUME_CONCURRENCY", "2")), 4)))
gmail_worker = GmailWorker(SessionLocal, os.environ.get("GMAIL_SYNC_WORKER_ENABLED", "true").lower() != "false")


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    worker.start()  # no-op when DISCOVERY_WORKER_ENABLED=false (tests)
    resume_worker.start()
    match_worker.start()  # legacy AI matching: a no-op unless MATCHING_WORKER_ENABLED=true; never enqueues
    gmail_worker.start()  # syncs only after the applicant started the Gmail import
    yield
    gmail_worker.stop()
    resume_worker.stop()
    match_worker.stop()
    worker.stop()


# The only names this API answers to: the browser (directly or through the Vite proxy, which keeps its Host), curl and
# the Docker healthcheck all use these. Any port, since API_PORT / WEB_PORT are configurable.
TRUSTED_HOST = re.compile(r"(localhost|127\.0\.0\.1)(:[0-9]{1,5})?")


class TrustedHostMiddleware:
    """DNS-rebinding protection for every route: a hostile site that points its own domain at 127.0.0.1 still sends its
    own name in Host, so anything but exactly one localhost Host header is refused before routing. Stricter than
    Starlette's TrustedHostMiddleware, which only compares the text before the first ':' (accepting "localhost:x@evil")."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            hosts = [value for name, value in scope["headers"] if name == b"host"]
            if len(hosts) != 1 or not TRUSTED_HOST.fullmatch(hosts[0].decode("latin-1").lower()):
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})  # before accept: the server answers 403
                else:
                    await JSONResponse({"detail": "Invalid host header"}, status_code=400)(scope, receive, send)
                return
        await self.app(scope, receive, send)


CALLBACK_PATHS = (CALLBACK_PATH, google_auth.CALLBACK_PATH)  # ChatGPT's and Google's OAuth callbacks
# The interactive API pages run scripts from an outside server in this API's own origin, where a script could read
# everything the app can. Off unless a developer turns them on, never needed by the app.
API_DOCS_ENABLED = os.environ.get("API_DOCS_ENABLED", "false").lower() == "true"
DOCS_PATHS = ("/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json") if API_DOCS_ENABLED else ()
# Every other route, present or future, is refused without the checks below. Only GET, only these exact paths, never
# application data: is it running, the OAuth callbacks (browser navigations from another site; they act only with the
# single-use state of a sign-in that was started by a POST that passed the checks), and the API's description if enabled.
PUBLIC_PATHS = frozenset({"/health", *CALLBACK_PATHS, *DOCS_PATHS})
REQUEST_HEADER = "x-careerops-request"  # every other request must send `X-CareerOps-Request: 1`


class CrossSiteRequestMiddleware:
    """Protects every request, reads included, except GET on PUBLIC_PATHS. Requires:
    - `X-CareerOps-Request: 1`. A custom header can't be sent by a form, a page navigation or a "simple" cross-site fetch,
      and a cross-site fetch that adds it needs a CORS preflight this API never approves (no CORS middleware). The main
      defence against other sites, and the only one that also covers browsers that send neither header below. It is not
      a secret and authenticates nobody.
    - `Sec-Fetch-Site` absent or `same-origin` (not `same-site`: another localhost port is a different app; not `none`:
      what a browser extension's own requests carry. Scripts can't set or change this header in a browser).
    - `Origin` absent or exactly this origin (`http://` + Host, which TrustedHostMiddleware has already checked); a
      `null`, malformed or foreign Origin is refused.
    Absent Origin / Sec-Fetch-Site (curl, scripts) is accepted only together with the header.
    Not covered: an extension working inside an open CareerOps page or rewriting headers, and other local programs."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":  # none exist, and they'd need their own check (a page can't add the header)
            await send({"type": "websocket.close", "code": 1008})  # before accept: the server answers 403
            return
        if scope["type"] == "http" and not (scope["method"] == "GET" and scope["path"] in PUBLIC_PATHS):
            headers = Headers(scope=scope)
            origins, fetch_site = headers.getlist("origin"), headers.getlist("sec-fetch-site")
            if headers.getlist(REQUEST_HEADER) != ["1"]:
                detail = "Missing or invalid X-CareerOps-Request header. Send `X-CareerOps-Request: 1` with every request."
            elif fetch_site not in ([], ["same-origin"]) or (
                    origins and origins != [f"http://{headers.get('host', '').lower()}"]):
                detail = "Cross-site requests are not allowed."
            else:
                detail = None
            if detail:
                await JSONResponse({"detail": detail}, status_code=403)(scope, receive, send)
                return
        await self.app(scope, receive, send)


class RedactCallbackQuery(logging.Filter):
    """The OAuth callbacks' query strings (authorization code, state) never reach the access log."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str) and "?" in args[2]:
            path = args[2].split("?", 1)[0]
            if path in CALLBACK_PATHS:
                record.args = (*args[:2], path + "?[redacted]", *args[3:])
        return True


# uvicorn configures its loggers before importing the app and doesn't remove filters, so this one stays in place
logging.getLogger("uvicorn.access").addFilter(RedactCallbackQuery())

app = FastAPI(title="CareerOps API", version="0.6.0", lifespan=lifespan,
              openapi_url="/openapi.json" if API_DOCS_ENABLED else None)  # without it FastAPI adds none of DOCS_PATHS
app.add_middleware(CrossSiteRequestMiddleware)
app.add_middleware(TrustedHostMiddleware)  # added last = runs first: Host is trusted before Origin is compared to it
app.include_router(health.router)
app.include_router(jobs.router)
app.include_router(applications.router)
app.include_router(match_queue.router)
app.include_router(matching.router)
app.include_router(ai_generation.router)
app.include_router(chatgpt.router)
app.include_router(gmail.router)
app.include_router(discovery.router)
app.include_router(companies.router)
app.include_router(applicant_profile.router)
app.include_router(applicant_info.router)
app.include_router(application_documents.router)
app.include_router(document_drafts.router)
app.include_router(cover_letters.router)
app.include_router(conversations.router)
app.include_router(conversations.pending_router)
app.include_router(resume_preparation.router)
app.include_router(resume_import.router)
app.include_router(documents.router)


@app.exception_handler(RequestValidationError)
async def validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
    # Same shape as FastAPI's default, minus the submitted values ("input"/"ctx"), which can be personal data.
    detail = [{"loc": e["loc"], "msg": e["msg"].removeprefix("Value error, "), "type": e["type"]} for e in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": detail})

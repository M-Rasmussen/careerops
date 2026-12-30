"""CareerOps' real request protection (the classes from backend/app/main.py) in front of dummy routes. No database, no data."""
import uvicorn
from app.main import CrossSiteRequestMiddleware, TrustedHostMiddleware
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route


async def echo(request: Request) -> JSONResponse:
    names = ("origin", "sec-fetch-site", "sec-fetch-mode", "sec-fetch-dest", "host")
    return JSONResponse({n: request.headers.get(n) for n in names})


# /health stands in for a CareerOps page on the API's own port: it is public there too
app = Starlette(routes=[Route("/health", lambda r: HTMLResponse("<title>page</title>")), Route("/api/echo", echo, methods=["GET", "POST"])])
app.add_middleware(CrossSiteRequestMiddleware)
app.add_middleware(TrustedHostMiddleware)
uvicorn.run(app, host="127.0.0.1", port=8000, log_level="warning")

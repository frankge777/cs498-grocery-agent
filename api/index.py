"""FastAPI backend (Vercel Python function; also runs locally with uvicorn).

Local:  .venv/bin/uvicorn api.index:app --reload --port 8000
"""

from __future__ import annotations

import html
import os
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Literal

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

# python.org builds on macOS ship without root certificates, so every HTTPS
# call to Kroger fails with CERTIFICATE_VERIFY_FAILED. Use certifi's bundle
# (installed with the openai/httpx dependency) unless one is configured.
if not os.environ.get("SSL_CERT_FILE"):
    try:
        import certifi

        os.environ["SSL_CERT_FILE"] = certifi.where()
    except ImportError:
        pass

from fastapi import FastAPI, HTTPException, Query, Request, Response  # noqa: E402
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse  # noqa: E402
from fastapi.responses import StreamingResponse  # noqa: E402
from pydantic import BaseModel, Field  # noqa: E402

from grocery_bench.kroger import KrogerAPIError  # noqa: E402
from grocery_web import service  # noqa: E402
from grocery_web import interactive_service  # noqa: E402
from grocery_web import real_cart_service  # noqa: E402
from grocery_web import kroger_web_auth  # noqa: E402
from grocery_web.streaming import stream  # noqa: E402

app = FastAPI(title="Grocery Agent API")


class AgentRequest(BaseModel):
    instruction: str = Field(..., max_length=2000)
    source: Optional[str] = "auto"
    zip_code: Optional[str] = None
    location_id: Optional[str] = None
    context: Dict[str, Any] = Field(default_factory=dict)
    clarification_answer: Optional[str] = Field(None, max_length=1000)
    use_verifier: bool = True


class InteractiveStartRequest(BaseModel):
    instruction: str = Field(..., max_length=2000)
    source: Optional[str] = "auto"
    zip_code: Optional[str] = None
    location_id: Optional[str] = None
    context: Dict[str, Any] = Field(default_factory=dict)
    selection_mode: Literal["recommend", "user_choice"] = "recommend"


class InteractiveResumeRequest(BaseModel):
    session_token: str
    answers: Optional[Dict[str, Any]] = None
    clarification_answers: Optional[Dict[str, Any]] = None
    candidate_review_answers: Optional[Dict[str, Any]] = None
    reconsider_requirement_ids: Optional[list[str]] = None
    recommendation_answer: Optional[Dict[str, Any]] = None
    substitution_answers: Optional[Dict[str, Any]] = None
    quantity_review_answers: Optional[Dict[str, Any]] = None
    cancellation_answer: Optional[Dict[str, Any]] = None


def _call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except service.ServiceError as error:
        raise HTTPException(status_code=error.status, detail=str(error)) from error
    except KrogerAPIError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error


@app.get("/api/health")
def health() -> dict:
    return {
        "ok": True,
        "kroger_configured": service.kroger_configured(),
        "deepseek_configured": service.deepseek_configured(),
        "default_source": "live" if service.kroger_configured() else "snapshot",
        "session_configured": interactive_service.session_configured(),
        "real_cart_available": real_cart_service.available(),
    }


@app.get("/api/locations")
def locations(zip_code: str = Query(..., pattern=r"^\d{5}$"), source: str = "auto") -> dict:
    return _call(service.find_locations, zip_code, source)


@app.get("/api/products")
def products(q: str = Query(..., min_length=3, max_length=100), source: str = "auto",
             zip_code: Optional[str] = None, location_id: Optional[str] = None,
             limit: int = Query(10, ge=1, le=50)) -> dict:
    return _call(service.search_products, q, source, zip_code, location_id, limit)


@app.get("/api/products/{product_id}")
def product(product_id: str, source: str = "auto", zip_code: Optional[str] = None,
            location_id: Optional[str] = None) -> dict:
    return _call(service.product_detail, product_id, source, zip_code, location_id)


@app.post("/api/agent/run")
def agent_run(request: AgentRequest) -> dict:
    return _call(
        service.run_agent,
        request.instruction,
        source=request.source,
        zip_code=request.zip_code,
        location_id=request.location_id,
        context=request.context,
        clarification_answer=request.clarification_answer,
        use_verifier=request.use_verifier,
    )


@app.post("/api/agent/interactive/start")
def interactive_start(request: InteractiveStartRequest) -> dict:
    return _call(interactive_service.start, request.instruction, source=request.source,
                 zip_code=request.zip_code, location_id=request.location_id, context=request.context,
                 selection_mode=request.selection_mode, fallback_when_primary_empty=True)


@app.post("/api/agent/interactive/resume")
def interactive_resume(request: InteractiveResumeRequest) -> dict:
    return _call(interactive_service.resume, request.session_token,
                 answers=request.answers, clarification_answers=request.clarification_answers,
                 candidate_review_answers=request.candidate_review_answers,
                 reconsider_requirement_ids=request.reconsider_requirement_ids,
                 recommendation_answer=request.recommendation_answer,
                 substitution_answers=request.substitution_answers,
                 quantity_review_answers=request.quantity_review_answers,
                 cancellation_answer=request.cancellation_answer)


def _ndjson(lines) -> StreamingResponse:
    return StreamingResponse(lines, media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/agent/interactive/stream/start")
def interactive_stream_start(request: InteractiveStartRequest) -> StreamingResponse:
    """Same as /interactive/start, streamed as NDJSON progress lines (see grocery_web.streaming)."""
    return _ndjson(stream(interactive_service.start, request.instruction, source=request.source,
                          zip_code=request.zip_code, location_id=request.location_id,
                          context=request.context, selection_mode=request.selection_mode,
                          fallback_when_primary_empty=True))


@app.post("/api/agent/interactive/stream/resume")
def interactive_stream_resume(request: InteractiveResumeRequest) -> StreamingResponse:
    return _ndjson(stream(interactive_service.resume, request.session_token,
                          answers=request.answers, clarification_answers=request.clarification_answers,
                          candidate_review_answers=request.candidate_review_answers,
                          reconsider_requirement_ids=request.reconsider_requirement_ids,
                          recommendation_answer=request.recommendation_answer,
                          substitution_answers=request.substitution_answers,
                          quantity_review_answers=request.quantity_review_answers,
                          cancellation_answer=request.cancellation_answer))


class RealCartPrepareRequest(BaseModel):
    steps: list[Dict[str, Any]]
    modality: Literal["PICKUP", "DELIVERY"] = "PICKUP"


class RealCartCommitRequest(BaseModel):
    plan_id: str = Field(..., max_length=200000)
    confirm: str = Field(..., max_length=200000)


# Real Kroger cart. Local server: the single-account loopback bridge
# (real_cart_service). Hosted (Vercel): each visitor signs in with Kroger and
# keeps their own encrypted token cookie (kroger_web_auth).
def _web_mode() -> bool:
    return not real_cart_service.available()


def _base_url(request: Request) -> str:
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    return f"{proto}://{host}"


def _set(response: Response, name: str, value: str, max_age: int) -> None:
    response.set_cookie(name, value, max_age=max_age, httponly=True, secure=True, samesite="lax", path="/api/kroger")


def _apply(response: Response, cookies: dict) -> None:
    for name, value in cookies.items():
        _set(response, name, value, kroger_web_auth.AUTH_SECONDS)


def _page(title: str, text: str, status: int = 200) -> HTMLResponse:
    body = ("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<title>{html.escape(title)}</title><body style='font:16px system-ui;max-width:520px;margin:15vh auto;padding:0 16px'>"
            f"<h1 style='font-size:22px'>{html.escape(title)}</h1><p>{html.escape(text)}</p>"
            "<script>setTimeout(function(){window.close()},1500)</script>")
    return HTMLResponse(body, status_code=status, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


@app.get("/api/kroger/account")
def kroger_account_status(request: Request) -> dict:
    if _web_mode():
        return _call(kroger_web_auth.status, request.cookies.get(kroger_web_auth.AUTH_COOKIE))
    return _call(real_cart_service.status)


@app.post("/api/kroger/account/connect")
def kroger_account_connect() -> dict:
    if _web_mode():
        return {"status": "redirect", "open_url": "/api/kroger/login"}
    return _call(real_cart_service.connect)


@app.get("/api/kroger/login")
def kroger_login(request: Request):
    url, cookie = _call(kroger_web_auth.login_url, _base_url(request))
    response = RedirectResponse(url, status_code=303, headers={"Cache-Control": "no-store"})
    _set(response, kroger_web_auth.OAUTH_COOKIE, cookie, kroger_web_auth.OAUTH_SECONDS)
    return response


@app.get("/api/kroger/callback")
def kroger_callback(request: Request, code: Optional[str] = None, state: Optional[str] = None,
                    error: Optional[str] = None):
    try:
        auth = kroger_web_auth.complete(code, state, error, request.cookies.get(kroger_web_auth.OAUTH_COOKIE))
    except (service.ServiceError, kroger_web_auth.AccountError) as failure:
        response = _page("Kroger sign-in did not finish", f"{failure} You can close this tab.", 400)
    else:
        response = _page("Kroger account connected",
                         "Nothing has been added to your cart. Go back to the ShopSpec tab; it updates by itself.")
        _set(response, kroger_web_auth.AUTH_COOKIE, auth, kroger_web_auth.AUTH_SECONDS)
    response.delete_cookie(kroger_web_auth.OAUTH_COOKIE, path="/api/kroger")
    return response


@app.post("/api/kroger/logout")
def kroger_logout() -> Response:
    response = JSONResponse({"authorized": False})
    for name in (kroger_web_auth.AUTH_COOKIE, kroger_web_auth.SENT_COOKIE):
        response.delete_cookie(name, path="/api/kroger")
    return response


@app.post("/api/kroger/cart/prepare")
def kroger_cart_prepare(body: RealCartPrepareRequest, request: Request) -> dict:
    if _web_mode():
        return _call(kroger_web_auth.prepare, body.steps, body.modality,
                     request.cookies.get(kroger_web_auth.AUTH_COOKIE))
    return _call(real_cart_service.prepare, body.steps, body.modality)


@app.post("/api/kroger/cart/commit")
def kroger_cart_commit(body: RealCartCommitRequest, request: Request, response: Response) -> dict:
    if _web_mode():
        result, cookies = _call(kroger_web_auth.commit, body.plan_id, body.confirm,
                                request.cookies.get(kroger_web_auth.AUTH_COOKIE),
                                request.cookies.get(kroger_web_auth.SENT_COOKIE))
        _apply(response, cookies)
        return result
    return _call(real_cart_service.commit, body.plan_id, body.confirm)

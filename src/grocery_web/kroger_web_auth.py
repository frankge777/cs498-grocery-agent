"""Hosted, per-visitor Kroger sign-in and cart addition (no server-side storage).

Each visitor signs in on Kroger's own page (Authorization Code + PKCE, scope
cart.basic:write). Their tokens live only in their own browser, in an
HttpOnly cookie encrypted with a key derived from GROCERY_SESSION_SECRET, so
the stateless serverless function never stores anyone's credentials.

Cart additions reuse the local bridge's rules (real_cart.completed_addition
and the fresh quote): only a completed, verified LIVE plan, re-read from
Kroger, shown as a preview, and sent only after the visitor confirms that
exact preview. The preview is a signed, 5-minute token. A cookie remembers
which previews this browser already sent so a double click cannot add twice.
The registered redirect URI must match exactly: https://<host>/api/kroger/callback.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import time
import urllib.parse
from typing import Any, List, Mapping, Optional

from cryptography.fernet import Fernet, InvalidToken

from grocery_bench.kroger import KrogerClient

from . import service
from .kroger_account import BASE, AccountError, AccountHTTPError, AccountTransport
from .real_cart import RealCartBridge, completed_addition, digest

SCOPE = "cart.basic:write"
AUTH_COOKIE = "ss_kroger"
OAUTH_COOKIE = "ss_kroger_oauth"
SENT_COOKIE = "ss_kroger_sent"
OAUTH_SECONDS = 600
AUTH_SECONDS = 30 * 24 * 3600
PLAN_SECONDS = 300
CALLBACK_PATH = "/api/kroger/callback"


class WebAuthError(service.ServiceError):
    pass


# ------------------------------------------------------------------ crypto
def _fernet(purpose: str) -> Fernet:
    from .interactive_service import _secret

    key = hashlib.sha256(b"shopspec-kroger-web:" + purpose.encode() + b":" + _secret(None)).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def seal(purpose: str, payload: Mapping[str, Any]) -> str:
    return _fernet(purpose).encrypt(json.dumps(payload, separators=(",", ":")).encode()).decode()


def unseal(purpose: str, token: Optional[str], max_age: int) -> Optional[dict]:
    if not token:
        return None
    try:
        return json.loads(_fernet(purpose).decrypt(token.encode(), ttl=max_age))
    except (InvalidToken, ValueError):
        return None


# ------------------------------------------------------------------ oauth
def redirect_uri(base_url: str) -> str:
    override = os.environ.get("KROGER_WEB_REDIRECT_URI")
    return override or base_url.rstrip("/") + CALLBACK_PATH


def login_url(base_url: str) -> tuple[str, str]:
    """Return (Kroger authorize URL, sealed OAuth cookie value)."""
    client = service.kroger_client()
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    uri = redirect_uri(base_url)
    params = {"client_id": client.client_id, "response_type": "code", "redirect_uri": uri, "scope": SCOPE,
              "state": state, "code_challenge": challenge, "code_challenge_method": "S256"}
    cookie = seal("oauth", {"state": state, "verifier": verifier, "redirect_uri": uri})
    return BASE + "/connect/oauth2/authorize?" + urllib.parse.urlencode(params), cookie


def _token(fields: Mapping[str, str], transport=None) -> dict:
    client = service.kroger_client()
    credentials = base64.b64encode(f"{client.client_id}:{client.client_secret}".encode()).decode()
    try:
        result = (transport or AccountTransport()).request(
            "POST", BASE + "/connect/oauth2/token",
            {"Authorization": "Basic " + credentials, "Content-Type": "application/x-www-form-urlencoded",
             "Accept": "application/json"}, urllib.parse.urlencode(fields).encode(), 30)
    except AccountHTTPError as error:
        raise WebAuthError(f"Kroger refused the sign-in (HTTP {error.status}). Connect again.",
                           status=401 if error.status in {400, 401} else 502) from None
    except AccountError as error:
        raise WebAuthError("Could not reach Kroger to sign in. Try again.", status=502) from None
    if not isinstance(result, dict) or not isinstance(result.get("access_token"), str) or not result["access_token"]:
        raise WebAuthError("Kroger did not return a user access token", status=502)
    if "scope" in result and SCOPE not in str(result["scope"]).split():
        raise WebAuthError("Kroger did not grant cart.basic:write", status=403)
    try:
        lifetime = max(60, int(result.get("expires_in", 1800)))
    except (TypeError, ValueError):
        lifetime = 1800
    return {"access_token": result["access_token"], "refresh_token": result.get("refresh_token"),
            "expires_at": time.time() + lifetime, "client_id": client.client_id}


def complete(code: Optional[str], state: Optional[str], error: Optional[str], oauth_cookie: Optional[str],
             transport=None) -> str:
    """Exchange the callback code; returns the sealed auth cookie value."""
    pending = unseal("oauth", oauth_cookie, OAUTH_SECONDS)
    if not pending:
        raise WebAuthError("Sign-in expired or was started in another browser. Start again.")
    if not state or not secrets.compare_digest(state, pending["state"]):
        raise WebAuthError("Sign-in state did not match. Start again.")
    if error:
        raise WebAuthError("Kroger sign-in was declined or this app is not set up for this address.", status=403)
    if not code:
        raise WebAuthError("Kroger did not return an authorization code.")
    token = _token({"grant_type": "authorization_code", "code": code,
                    "redirect_uri": pending["redirect_uri"], "code_verifier": pending["verifier"]}, transport)
    return _auth_cookie(token)


def _auth_cookie(token: Mapping[str, Any]) -> str:
    value = seal("auth", token)
    if len(value) > 3800:  # stay under the 4 KB cookie limit; the refresh token is enough
        value = seal("auth", {**token, "access_token": "", "expires_at": 0})
    return value


def account(auth_cookie: Optional[str]) -> Optional[dict]:
    value = unseal("auth", auth_cookie, AUTH_SECONDS)
    if not value or value.get("client_id") != service.kroger_client().client_id:
        return None
    return value


def access(auth_cookie: Optional[str], transport=None) -> tuple[dict, Optional[str]]:
    """Valid token for this visitor, plus a refreshed cookie value when it changed."""
    value = account(auth_cookie)
    if not value:
        raise WebAuthError("Connect your Kroger account first", status=401)
    if value.get("access_token") and value.get("expires_at", 0) > time.time() + 30:
        return value, None
    if not value.get("refresh_token"):
        raise WebAuthError("Your Kroger sign-in expired. Connect again.", status=401)
    fresh = _token({"grant_type": "refresh_token", "refresh_token": value["refresh_token"]}, transport)
    fresh["refresh_token"] = fresh.get("refresh_token") or value["refresh_token"]
    return fresh, _auth_cookie(fresh)


def status(auth_cookie: Optional[str]) -> dict:
    value = account(auth_cookie) if service.kroger_configured() else None
    return {"available": service.kroger_configured(), "mode": "web", "authorized": bool(value),
            "connecting": False, "connect_error": None,
            "reason": None if service.kroger_configured() else "Kroger credentials are not configured",
            "real_cart_read_supported": False, "checkout_supported": False}


# ------------------------------------------------------------ cart addition
class _ClientAccount:
    def __init__(self):
        self.client = service.kroger_client()


def _quote(target, modality):
    bridge = RealCartBridge.__new__(RealCartBridge)
    bridge.account = _ClientAccount()
    try:
        return bridge._quote(target, modality)
    except AccountError as error:
        raise WebAuthError(str(error), status=409) from error


def _preview(target, quote, modality):
    plan = seal("plan", {"target": target, "quote": quote, "modality": modality,
                         "nonce": secrets.token_urlsafe(8)})
    return {"status": "awaiting_real_cart_confirmation", "plan_id": plan, **quote,
            "expires_at": time.time() + PLAN_SECONDS,
            "effect": "ADD these quantities to your existing Kroger cart; existing contents cannot be read or replaced",
            "cart_verification": "Check your Kroger cart after submission; this is not checkout"}


def prepare(steps: List[Mapping[str, Any]], modality: str, auth_cookie: Optional[str]) -> dict:
    if modality not in {"PICKUP", "DELIVERY"}:
        raise WebAuthError("Use PICKUP or DELIVERY")
    if not account(auth_cookie):
        raise WebAuthError("Connect your Kroger account first", status=401)
    cleaned = [{k: v for k, v in dict(step).items() if k not in ("session_token", "products")} for step in steps]
    try:
        target = completed_addition({"steps": cleaned})
    except ValueError as error:
        raise WebAuthError(str(error), status=422) from error
    return _preview(target, _quote(target, modality), modality)


def _sent(sent_cookie: Optional[str]) -> list:
    return (unseal("sent", sent_cookie, AUTH_SECONDS) or {}).get("plans", [])


def _unknown() -> dict:
    return {"status": "unknown", "error": "The addition may or may not have gone through. Check your Kroger "
                                          "cart before trying again."}


def commit(plan_id: str, confirm: str, auth_cookie: Optional[str], sent_cookie: Optional[str],
           transport=None) -> tuple[dict, dict]:
    """Returns (response, cookies to set)."""
    if not isinstance(plan_id, str) or confirm != plan_id:
        raise WebAuthError("Explicit confirmation of this exact preview is required", status=422)
    plan = unseal("plan", plan_id, PLAN_SECONDS)
    if not plan:
        raise WebAuthError("Preview expired. Preview again before adding.", status=409)
    plan_key = digest(plan_id)[:32]
    sent = _sent(sent_cookie)
    if plan_key in sent:
        raise WebAuthError("This preview was already sent. Check your Kroger cart before adding again.", status=409)
    token, refreshed = access(auth_cookie, transport)
    cookies = {AUTH_COOKIE: refreshed} if refreshed else {}
    quote = _quote(plan["target"], plan["modality"])
    if quote != plan["quote"]:
        return {**_preview(plan["target"], quote, plan["modality"]), "status": "needs_reconfirmation"}, cookies
    items = [{"upc": i["upc"], "quantity": i["quantity"], "modality": plan["modality"]} for i in quote["items"]]
    # Remember the attempt before sending: an unknown outcome must not be retried blindly.
    cookies[SENT_COOKIE] = seal("sent", {"plans": (sent + [plan_key])[-20:]})
    try:
        (transport or AccountTransport()).request(
            "PUT", BASE + "/cart/add",
            {"Authorization": "Bearer " + token["access_token"], "Content-Type": "application/json",
             "Accept": "application/json"}, json.dumps({"items": items}).encode(), 30)
    except AccountHTTPError as error:
        if error.status in {400, 401, 403}:
            cookies[SENT_COOKIE] = seal("sent", {"plans": sent[-20:]})  # rejected: nothing was added
            raise WebAuthError(f"Kroger rejected the addition (HTTP {error.status}). Nothing was added.",
                               status=502) from error
        return _unknown(), cookies
    except Exception:  # timeout / network: keep the "sent" mark so it is not blindly retried
        return _unknown(), cookies
    return {"status": "submitted", "plan_id": plan_key, "api_request_accepted": True,
            "verified_remote_cart": False, "requires_user_cart_check": True, "items": quote["items"],
            "addition_subtotal_cents": quote["subtotal_cents"], "checkout_performed": False}, cookies

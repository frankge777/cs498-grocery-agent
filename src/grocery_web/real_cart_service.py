"""HTTP wrapper for the local, single-account real Kroger cart bridge.

The bridge stores one shopper's OAuth tokens in .kroger-account/ on this
machine (see docs/real-kroger-cart.md), so these endpoints only run on a local
server. A hosted deployment (Vercel sets VERCEL=1) reports them unavailable
instead of sharing one person's Kroger account with every visitor.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, List, Mapping

from . import service

CONNECT_COMMAND = ".venv/bin/python scripts/kroger_account.py connect"


def available() -> bool:
    return not os.environ.get("VERCEL") and os.environ.get("GROCERY_REAL_CART", "1") != "0"


def _bridge():
    if not available():
        raise service.ServiceError(
            "Real Kroger cart submission only runs on a local server (single-account bridge)", status=501)
    if not service.kroger_configured():
        raise service.ServiceError("Kroger credentials are not configured", status=503)
    from .kroger_account import KrogerAccount
    from .real_cart import RealCartBridge

    return RealCartBridge(KrogerAccount())


def _guard(fn):
    from .kroger_account import AccountError

    try:
        return fn()
    except AccountError as error:
        raise service.ServiceError(str(error), status=409) from error
    except ValueError as error:
        raise service.ServiceError(str(error), status=422) from error


def status() -> dict:
    base = {"available": available(), "connect_command": CONNECT_COMMAND}
    if not available():
        return {**base, "authorized": False,
                "reason": "Hosted deployment: real cart submission is local-only"}
    if not service.kroger_configured():
        return {**base, "authorized": False, "reason": "Kroger credentials are not configured"}
    waiting = _connect_thread is not None and _connect_thread.is_alive()
    return {**base, **_guard(lambda: _bridge().account.status()),
            "connecting": waiting, "connect_error": None if waiting else _connect_error}


_connect_thread = None
_connect_error = None


def connect() -> dict:
    """Start the local Kroger sign-in (same flow as `scripts/kroger_account.py connect`).

    Runs the loopback callback server on the registered redirect port in a
    background thread and returns the local page to open. The shopper signs
    in on Kroger's own page; this server never sees the password.
    """
    global _connect_thread, _connect_error
    import importlib.util
    import socket
    import threading
    import time
    import urllib.parse

    bridge = _bridge()
    account = bridge.account
    redirect = os.environ.get("KROGER_REDIRECT_URI") or "http://127.0.0.1:8765/oauth/callback"
    parsed = urllib.parse.urlsplit(redirect)
    open_url = f"{parsed.scheme}://{parsed.netloc}/"
    if _connect_thread is not None and _connect_thread.is_alive():
        return {"status": "waiting_for_kroger_sign_in", "open_url": open_url}

    path = Path(__file__).resolve().parents[2] / "scripts" / "kroger_account.py"
    spec = importlib.util.spec_from_file_location("kroger_account_cli", path)
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    _connect_error = None

    def run():
        global _connect_error
        try:
            cli.connect(account, redirect)
        except Exception as error:  # timeout or a declined/failed sign-in
            _connect_error = str(error)

    _connect_thread = threading.Thread(target=run, daemon=True)
    _connect_thread.start()
    for _ in range(40):  # wait until the callback server is listening
        with socket.socket() as sock:
            if sock.connect_ex((parsed.hostname, parsed.port)) == 0:
                break
        time.sleep(0.05)
    return {"status": "waiting_for_kroger_sign_in", "open_url": open_url}


def _clean_steps(steps: List[Mapping[str, Any]]) -> List[dict]:
    if not isinstance(steps, list) or not steps or len(steps) > 60:
        raise service.ServiceError("steps must be the list of interactive responses (1..60)")
    return [{k: v for k, v in dict(step).items() if k not in ("session_token", "products")} for step in steps]


def prepare(steps: List[Mapping[str, Any]], modality: str = "PICKUP") -> dict:
    cleaned = _clean_steps(steps)
    purchase_id = hashlib.sha256(json.dumps(cleaned, sort_keys=True).encode()).hexdigest()
    bridge = _bridge()
    return _guard(lambda: bridge.prepare({"steps": cleaned}, purchase_id, modality))


def commit(plan_id: str, confirm: str) -> dict:
    bridge = _bridge()
    return _guard(lambda: bridge.commit(plan_id, confirm))

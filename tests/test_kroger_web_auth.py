"""Hosted per-visitor Kroger sign-in and cart addition (fake Kroger transport)."""

import os
import time
import unittest
import urllib.parse
from unittest import mock

os.environ.setdefault("GROCERY_SESSION_SECRET", "x" * 48)
os.environ.setdefault("KROGER_CLIENT_ID", "test-client")
os.environ.setdefault("KROGER_CLIENT_SECRET", "test-secret")

from grocery_web import kroger_web_auth as w  # noqa: E402
from grocery_web import service  # noqa: E402
from grocery_web.kroger_account import AccountError, AccountHTTPError  # noqa: E402


class FakeTransport:
    def __init__(self, fail_add=None):
        self.calls = []
        self.fail_add = fail_add

    def request(self, method, url, headers, data, timeout=30):
        self.calls.append((method, url, data))
        if url.endswith("/connect/oauth2/token"):
            return {"access_token": "access-" + str(len(self.calls)), "refresh_token": "refresh",
                    "expires_in": 1800, "scope": "cart.basic:write"}
        if url.endswith("/cart/add"):
            if self.fail_add:
                raise self.fail_add
            return {}
        raise AssertionError(url)


QUOTE = {"items": [{"product_id": "0001111060903", "upc": "0001111060903", "name": "Eggs", "package_size": "12 ct",
                    "quantity": 1, "price_cents": 149, "line_total_cents": 149}],
         "subtotal_cents": 149, "location_id": "02100946", "modality": "PICKUP", "budget_cents": None,
         "facts_hash": "h", "remote_cart_total_known": False}


class WebAuthTests(unittest.TestCase):
    def setUp(self):
        service._kroger_client = None

    def signed_in(self, transport=None):
        url, oauth = w.login_url("https://shop.example")
        state = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["state"][0]
        return w.complete("code123", state, None, oauth, transport or FakeTransport())

    def test_login_url_uses_pkce_and_exact_redirect(self):
        url, oauth = w.login_url("https://shop.example/")
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        self.assertEqual(q["redirect_uri"], ["https://shop.example/api/kroger/callback"])
        self.assertEqual(q["scope"], ["cart.basic:write"])
        self.assertEqual(q["code_challenge_method"], ["S256"])
        self.assertNotIn("test-secret", url)
        self.assertIsNotNone(w.unseal("oauth", oauth, 600))

    def test_state_mismatch_and_missing_cookie_are_rejected(self):
        _, oauth = w.login_url("https://shop.example")
        with self.assertRaises(w.WebAuthError):
            w.complete("c", "wrong-state", None, oauth, FakeTransport())
        with self.assertRaises(w.WebAuthError):
            w.complete("c", "s", None, None, FakeTransport())

    def test_cookie_is_encrypted_and_tamper_proof(self):
        cookie = self.signed_in()
        self.assertNotIn("access-", cookie)
        self.assertTrue(w.status(cookie)["authorized"])
        self.assertFalse(w.status(cookie[:-4] + "AAAA")["authorized"])

    def test_expired_access_token_is_refreshed(self):
        cookie = w.seal("auth", {"access_token": "old", "refresh_token": "refresh", "expires_at": time.time() - 5,
                                 "client_id": "test-client"})
        token, refreshed = w.access(cookie, FakeTransport())
        self.assertTrue(token["access_token"].startswith("access-"))
        self.assertIsNotNone(refreshed)

    def plan(self):
        target = {"quantities": {"0001111060903": 1}, "location_id": "02100946", "budget_cents": None, "requirements": []}
        with mock.patch.object(w, "_quote", return_value=QUOTE):
            return w._preview(target, QUOTE, "PICKUP")["plan_id"]

    def test_commit_needs_exact_confirmation_and_blocks_resend(self):
        cookie, plan = self.signed_in(), self.plan()
        transport = FakeTransport()
        with mock.patch.object(w, "_quote", return_value=QUOTE):
            with self.assertRaises(w.WebAuthError):
                w.commit(plan, "something-else", cookie, None, transport)
            result, cookies = w.commit(plan, plan, cookie, None, transport)
            self.assertEqual(result["status"], "submitted")
            self.assertEqual(sum(1 for c in transport.calls if c[1].endswith("/cart/add")), 1)
            with self.assertRaises(w.WebAuthError):
                w.commit(plan, plan, cookie, cookies[w.SENT_COOKIE], transport)

    def test_changed_prices_need_reconfirmation_without_sending(self):
        cookie, plan = self.signed_in(), self.plan()
        transport = FakeTransport()
        changed = {**QUOTE, "subtotal_cents": 199}
        with mock.patch.object(w, "_quote", return_value=changed):
            result, _ = w.commit(plan, plan, cookie, None, transport)
        self.assertEqual(result["status"], "needs_reconfirmation")
        self.assertFalse(any(c[1].endswith("/cart/add") for c in transport.calls))

    def test_unknown_outcome_is_remembered_rejection_is_not(self):
        cookie, plan = self.signed_in(), self.plan()
        with mock.patch.object(w, "_quote", return_value=QUOTE):
            result, cookies = w.commit(plan, plan, cookie, None, FakeTransport(fail_add=AccountError("timeout")))
            self.assertEqual(result["status"], "unknown")
            self.assertIn(w.SENT_COOKIE, cookies)
            with self.assertRaises(w.WebAuthError):
                w.commit(plan, plan, cookie, None, FakeTransport(fail_add=AccountHTTPError(400)))

    def test_prepare_requires_sign_in_and_a_completed_live_plan(self):
        with self.assertRaises(w.WebAuthError) as ctx:
            w.prepare([{"status": "complete"}], "PICKUP", None)
        self.assertEqual(ctx.exception.status, 401)
        with self.assertRaises(w.WebAuthError) as ctx:
            w.prepare([{"status": "complete", "data_source": "snapshot"}], "PICKUP", self.signed_in())
        self.assertEqual(ctx.exception.status, 422)


if __name__ == "__main__":
    unittest.main()

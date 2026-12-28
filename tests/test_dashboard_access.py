"""Signed Access tokens, domain checks, and protection of remote application routes."""
import asyncio
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI, HTTPException
import jwt
from jwt import PyJWKClientConnectionError
from starlette.requests import Request

from app.api import dashboard_market_data
from app.services.dashboard_access import CONFIG_KEYS, CloudflareAccessMiddleware, require_dashboard_access
from tests.test_market_data_api import request


ACCESS_ENV = dict(zip(CONFIG_KEYS, (
    "stocks.example.com", "test-team.cloudflareaccess.com", "test-audience", "owner@example.com",
)))


class DashboardAccessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def setUp(self):
        self.environment = patch.dict("os.environ", ACCESS_ENV)
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.keys = Mock()
        self.keys.get_signing_key_from_jwt.return_value = SimpleNamespace(key=self.private_key.public_key())
        key_patch = patch("app.services.dashboard_access.signing_keys", return_value=self.keys)
        self.lookup = key_patch.start()
        self.addCleanup(key_patch.stop)

    def token(self, changes=None, key=None):
        now = datetime.now(timezone.utc)
        claims = {
            "iss": "https://test-team.cloudflareaccess.com", "aud": ["test-audience"],
            "sub": "test-user-id", "email": "owner@example.com",
            "iat": now - timedelta(seconds=5), "exp": now + timedelta(minutes=5),
        }
        claims.update(changes or {})
        return jwt.encode(claims, key or self.private_key, algorithm="RS256", headers={"kid": "test-key"})

    def connection(self, token=None, headers=None, client="192.0.2.1"):
        values = {"host": "stocks.example.com", "x-forwarded-proto": "https",
                  "x-forwarded-for": "192.0.2.1", "sec-fetch-site": "same-origin"}
        if token is not None:
            values["cf-access-jwt-assertion"] = token
        values.update(headers or {})
        return Request({
            "type": "http", "scheme": "http", "method": "GET",
            "path": "/api/local/dashboard/market-data/2330", "query_string": b"",
            "client": (client, 1234), "server": ("127.0.0.1", 8000),
            "headers": [(key.encode(), value.encode()) for key, value in values.items()],
        })

    def assert_denied(self, expected, connection):
        with self.assertRaises(HTTPException) as failure:
            require_dashboard_access(connection)
        self.assertEqual(failure.exception.status_code, expected)

    def test_local_bypass_requires_local_host_and_no_proxy_headers(self):
        local = Request({"type": "http", "scheme": "http", "path": "/", "query_string": b"",
                         "client": ("127.0.0.1", 1234), "server": ("127.0.0.1", 8000),
                         "headers": [(b"host", b"127.0.0.1:8000")]})
        with patch.dict("os.environ", {key: "" for key in CONFIG_KEYS}):
            require_dashboard_access(local)
            self.assert_denied(403, self.connection(client="127.0.0.1",
                                                   headers={"host": "127.0.0.1:8000"}))
        self.lookup.assert_not_called()

    def test_remote_requires_signed_unexpired_token_for_this_app_and_account(self):
        for changes in (
            {"exp": datetime.now(timezone.utc) - timedelta(seconds=1)},
            {"nbf": datetime.now(timezone.utc) + timedelta(minutes=5)},
            {"iss": "https://other-team.cloudflareaccess.com"},
            {"aud": ["other-audience"]},
        ):
            with self.subTest(changes=changes):
                self.assert_denied(401, self.connection(self.token(changes)))
        self.assert_denied(401, self.connection(self.token(key=self.other_key)))
        unsigned = jwt.encode({"email": "owner@example.com"}, key="", algorithm="none")
        self.assert_denied(401, self.connection(unsigned))
        symmetric = jwt.encode({"email": "owner@example.com"}, key="test-secret-long-enough-to-use-hs256", algorithm="HS256",
                               headers={"kid": "test-key"})
        self.assert_denied(401, self.connection(symmetric))
        self.assert_denied(401, self.connection("not-a-token"))
        self.assert_denied(401, self.connection())
        self.assert_denied(403, self.connection(self.token({"email": "other@example.com"})))
        allowed = self.connection(self.token(), {"origin": "https://stocks.example.com"})
        require_dashboard_access(allowed)
        self.assertTrue(allowed.scope["state"]["cloudflare_access_verified"])
        require_dashboard_access(allowed)
        self.assertEqual(self.lookup.call_args.args, ("https://test-team.cloudflareaccess.com",))

    def test_domain_origin_and_configuration_fail_closed(self):
        token = self.token()
        for headers in (
            {"host": "stocks.example.com.attacker.example"},
            {"host": "stocks.example.com:8000"},
            {"origin": "https://other.example.com"},
            {"sec-fetch-site": "cross-site"},
        ):
            with self.subTest(headers=headers):
                self.assert_denied(403, self.connection(token, headers))
        duplicate = self.connection(token)
        duplicate.scope["headers"].append((b"host", b"other.example.com"))
        self.assert_denied(403, duplicate)
        self.lookup.assert_not_called()
        for name in CONFIG_KEYS:
            with self.subTest(name=name), patch.dict("os.environ", {name: ""}):
                with self.assertRaises(HTTPException) as failure:
                    require_dashboard_access(self.connection(token))
                self.assertEqual(failure.exception.status_code, 503)
                self.assertIn(name, failure.exception.detail)
                self.assertNotIn(token, failure.exception.detail)
        with patch.dict("os.environ", {CONFIG_KEYS[1]: "https://attacker.example.com/"}):
            self.assert_denied(503, self.connection(token))
        with patch.dict("os.environ", {CONFIG_KEYS[2]: "請填寫應用程式識別碼"}):
            with self.assertRaises(HTTPException) as failure:
                require_dashboard_access(self.connection(token))
            self.assertIn(CONFIG_KEYS[2], failure.exception.detail)
            self.assertNotIn("請填寫應用程式識別碼", failure.exception.detail)
        self.lookup.assert_not_called()

    def test_key_service_failure_does_not_expose_data(self):
        self.keys.get_signing_key_from_jwt.side_effect = PyJWKClientConnectionError("private network details")
        with self.assertRaises(HTTPException) as failure:
            require_dashboard_access(self.connection(self.token()))
        self.assertEqual(failure.exception.status_code, 503)
        self.assertNotIn("private network", failure.exception.detail)

    def test_expired_browser_page_offers_access_logout_and_api_keeps_json(self):
        expired = self.token({"exp": datetime.now(timezone.utc) - timedelta(seconds=1)})
        connection = self.connection(expired, {"accept": "text/html"})
        connection.scope["path"] = "/dashboard"
        messages = []

        async def downstream(scope, receive, send):
            self.fail("An invalid browser session must not reach the protected page")

        async def receive():
            return {"type": "http.request", "body": b""}

        async def send(message):
            messages.append(message)

        with self.assertLogs("app.services.dashboard_access", level="WARNING") as logs:
            asyncio.run(CloudflareAccessMiddleware(downstream)(connection.scope, receive, send))
        self.assertTrue(any("ExpiredSignatureError" in line for line in logs.output))
        self.assertFalse(any(expired in line for line in logs.output))
        start = next(message for message in messages if message["type"] == "http.response.start")
        content = b"".join(message.get("body", b"") for message in messages)
        self.assertEqual(start["status"], 401)
        self.assertIn((b"content-type", b"text/html; charset=utf-8"), start["headers"])
        self.assertIn(b"/cdn-cgi/access/logout?returnTo=https%3A%2F%2Fstocks.example.com%2Fdashboard", content)
        self.assertNotIn(expired.encode(), content)

        app = FastAPI()
        app.add_middleware(CloudflareAccessMiddleware)
        status, payload = asyncio.run(request(
            app, "/api/local/dashboard/market-data/2330", token=None, client="192.0.2.1",
            extra_headers=[(b"host", b"stocks.example.com"), (b"cf-access-jwt-assertion", expired.encode()),
                           (b"accept", b"text/html")],
        ))
        self.assertEqual(status, 401)
        self.assertIn("detail", payload)

    def test_middleware_guards_page_api_and_control_routes_and_local_works(self):
        app = FastAPI()
        app.add_middleware(CloudflareAccessMiddleware)
        calls = Mock()

        @app.get("/dashboard")
        @app.get("/static/analysis.js")
        @app.get("/api/v1/backfill/control")
        def endpoint():
            calls()
            return {"ok": True}

        app.include_router(dashboard_market_data.router)
        repo = Mock()
        repo.periods.return_value = ["2026-11-17"]
        repo.current.return_value = {"data": [{"market": "TWSE"}]}
        remote = [(b"host", b"stocks.example.com"), (b"x-forwarded-proto", b"https")]
        auth = remote + [(b"cf-access-jwt-assertion", self.token().encode())]
        for url in ("/dashboard", "/static/analysis.js", "/api/v1/backfill/control",
                    "/api/local/dashboard/market-data/2330"):
            with self.subTest(url=url):
                status, _ = asyncio.run(request(app, url, token=None, client="192.0.2.1", extra_headers=remote))
                self.assertEqual(status, 401)
        calls.assert_not_called()
        with patch.object(dashboard_market_data, "mysql_reader", return_value=nullcontext(repo)):
            status, data = asyncio.run(request(app, "/api/local/dashboard/market-data/2330", token=None,
                                               client="192.0.2.1", extra_headers=auth))
        self.assertEqual((status, data["period"]), (200, "2026-11-17"))
        self.keys.get_signing_key_from_jwt.assert_called_once()
        navigation = auth + [(b"sec-fetch-site", b"cross-site"), (b"sec-fetch-mode", b"navigate"),
                             (b"sec-fetch-dest", b"document")]
        status, _ = asyncio.run(request(app, "/dashboard", token=None, client="192.0.2.1",
                                       extra_headers=navigation))
        self.assertEqual(status, 200)
        status, _ = asyncio.run(request(app, "/api/v1/backfill/control", token=None, client="192.0.2.1",
                                       extra_headers=navigation))
        self.assertEqual(status, 403)
        status, _ = asyncio.run(request(app, "/dashboard", token=None, client="127.0.0.1",
                                       extra_headers=[(b"host", b"127.0.0.1:8000")]))
        self.assertEqual(status, 200)


if __name__ == "__main__":
    unittest.main()

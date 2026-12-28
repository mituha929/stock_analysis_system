"""Local dashboard access and signed Cloudflare Access authentication."""
from dataclasses import dataclass
from functools import lru_cache
from html import escape
import logging
import os
import re
from threading import Lock
from urllib.parse import quote

import jwt
from fastapi import HTTPException
from jwt import PyJWKClient, PyJWKClientConnectionError, PyJWTError
from starlette.concurrency import run_in_threadpool
from starlette.requests import HTTPConnection
from starlette.responses import HTMLResponse, JSONResponse


CONFIG_KEYS = (
    "CAPITAL_CF_ACCESS_HOSTS",
    "CAPITAL_CF_ACCESS_TEAM_DOMAIN",
    "CAPITAL_CF_ACCESS_AUD",
    "CAPITAL_CF_ACCESS_ALLOWED_EMAILS",
)
LOCAL_HOST = re.compile(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]+)?", re.IGNORECASE)
DOMAIN = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")
FORWARDED_HEADERS = (
    "forwarded", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto",
    "cf-connecting-ip", "cf-access-jwt-assertion",
)
key_lock = Lock()
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AccessConfig:
    hosts: frozenset[str]
    issuer: str
    audience: str
    emails: frozenset[str]

    @classmethod
    def from_env(cls):
        hosts = frozenset(part.strip().lower() for part in os.getenv(CONFIG_KEYS[0], "").split(",") if part.strip())
        team = os.getenv(CONFIG_KEYS[1], "").strip().lower()
        audience = os.getenv(CONFIG_KEYS[2], "").strip()
        emails = frozenset(part.strip().lower() for part in os.getenv(CONFIG_KEYS[3], "").split(",") if part.strip())
        valid = (
            bool(hosts) and all(DOMAIN.fullmatch(host) for host in hosts),
            bool(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.cloudflareaccess\.com", team)),
            bool(re.fullmatch(r"[A-Za-z0-9_-]{1,256}", audience)),
            bool(emails) and all(re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) for email in emails),
        )
        invalid = [name for name, accepted in zip(CONFIG_KEYS, valid) if not accepted]
        if invalid:
            raise HTTPException(503, "Cloudflare Access 設定缺少或格式錯誤，請檢查 .env 的 " + "、".join(invalid))
        return cls(hosts, f"https://{team}", audience, emails)


def is_local_request(request):
    return (
        request.client is not None
        and request.client.host in {"127.0.0.1", "::1"}
        and LOCAL_HOST.fullmatch(request.headers.get("host", "")) is not None
        and not any(header in request.headers for header in FORWARDED_HEADERS)
    )


@lru_cache(maxsize=4)
def signing_keys(issuer):
    return PyJWKClient(f"{issuer}/cdn-cgi/access/certs", timeout=5, lifespan=300)


def require_dashboard_access(request):
    # Multiple values for security-sensitive headers have ambiguous proxy semantics.
    if any(len(request.headers.getlist(name)) > 1 for name in ("host", "origin", "cf-access-jwt-assertion")):
        raise HTTPException(403, "請求的存取資訊不正確。")
    # Access signs users in on the team domain, then navigates back to the page.
    login_navigation = (
        request.scope.get("method") in {"GET", "HEAD"}
        and request.headers.get("sec-fetch-mode") == "navigate"
        and request.headers.get("sec-fetch-dest") == "document"
        and not request.scope.get("path", "").startswith("/api/")
    )
    if request.headers.get("sec-fetch-site") not in (None, "same-origin", "none") and not login_navigation:
        raise HTTPException(403, "請從同一個網域的 dashboard 頁面查詢。")
    if is_local_request(request):
        host = request.headers["host"]
        if request.headers.get("origin") not in (None, f"{request.url.scheme}://{host}"):
            raise HTTPException(403, "請從本機的 dashboard 頁面查詢。")
        return

    if not any(os.getenv(key, "").strip() for key in CONFIG_KEYS):
        raise HTTPException(403, "請從本機的 dashboard 查詢，或由管理者設定 Cloudflare Access。")
    config = AccessConfig.from_env()
    host = request.headers.get("host", "").lower().removesuffix(":443")
    if host not in config.hosts:
        raise HTTPException(403, "這個網域尚未允許存取 dashboard。")
    if request.headers.get("origin") not in (None, f"https://{request.headers['host']}"):
        raise HTTPException(403, "請從同一個網域的 dashboard 頁面查詢。")
    if request.scope.get("state", {}).get("cloudflare_access_verified"):
        return
    token = request.headers.get("cf-access-jwt-assertion", "")
    if not token or len(token) > 16384:
        raise HTTPException(401, "請先透過 Cloudflare Access 登入，再重新整理頁面。")
    try:
        # Reject invalid algorithms before fetching keys from the fixed, configured issuer.
        header = jwt.get_unverified_header(token)
        if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str) or not header["kid"]:
            raise jwt.InvalidTokenError()
        with key_lock:
            key = signing_keys(config.issuer).get_signing_key_from_jwt(token).key
        claims = jwt.decode(
            token, key, algorithms=["RS256"], issuer=config.issuer, audience=config.audience,
            options={"require": ["exp", "iat", "iss", "aud", "sub", "email"]},
        )
    except PyJWKClientConnectionError as exc:
        raise HTTPException(503, "暫時無法驗證 Cloudflare 登入，請稍後再試。") from exc
    except (PyJWTError, TypeError, ValueError) as exc:
        logger.warning("Cloudflare Access token rejected (%s)", type(exc).__name__)
        raise HTTPException(401, "登入憑證無效或已過期，請重新登入 Cloudflare Access。") from exc
    email = claims.get("email")
    if not isinstance(email, str) or email.lower() not in config.emails:
        raise HTTPException(403, "這個帳號尚未獲准使用 dashboard。")
    state = request.scope.setdefault("state", {})
    state["cloudflare_access_verified"] = True


class CloudflareAccessMiddleware:
    """Protect every remote HTTP/WebSocket route once Access is configured."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] in {"http", "websocket"} and any(os.getenv(key, "").strip() for key in CONFIG_KEYS):
            try:
                await run_in_threadpool(require_dashboard_access, HTTPConnection(scope))
            except HTTPException as exc:
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                else:
                    request = HTTPConnection(scope)
                    browser_page = (
                        scope.get("method") in {"GET", "HEAD"}
                        and not scope.get("path", "").startswith("/api/")
                        and "text/html" in request.headers.get("accept", "")
                    )
                    if exc.status_code == 401 and browser_page:
                        host = request.headers["host"].lower().removesuffix(":443")
                        return_to = quote(f"https://{host}/dashboard", safe="")
                        login = f"/cdn-cgi/access/logout?returnTo={return_to}"
                        response = HTMLResponse(
                            '<!doctype html><html lang="zh-Hant"><meta charset="utf-8">'
                            '<meta name="viewport" content="width=device-width,initial-scale=1">'
                            '<title>重新登入</title><body style="font-family:system-ui;padding:32px;line-height:1.7">'
                            '<h1>請重新登入</h1><p>目前的登入憑證無法通過驗證。'
                            '點選下方按鈕更新 Cloudflare 登入工作階段。</p>'
                            f'<a href="{escape(login, quote=True)}">重新登入並返回儀表板</a></body></html>',
                            status_code=401, headers={"Cache-Control": "private, no-store"},
                        )
                    else:
                        response = JSONResponse({"detail": exc.detail}, status_code=exc.status_code,
                                                headers={"Cache-Control": "private, no-store"})
                    await response(scope, receive, send)
                return
        await self.app(scope, receive, send)

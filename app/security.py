"""Доступ к личным данным владельца сервера, заголовки ответов и лимиты запросов.

Classroom, Telegram-агент, SmartLMS и почта подключаются одним владельцем сервера, а сайт
открыт всем. Поэтому личные данные по умолчанию закрыты и открываются двумя способами:

- HSE_OWNER_TOKEN: владелец один раз вводит ключ на сайте и получает cookie HttpOnly;
- HSE_LOCAL_OWNER=true: сайт запущен на своём компьютере и открыт с него же.
"""

import hashlib
import hmac
import ipaddress
import secrets
import time
from collections import OrderedDict, deque
from urllib.parse import urlsplit

from fastapi import Request
from starlette.datastructures import MutableHeaders

from app.config import Settings

OWNER_COOKIE = "vasya_owner"
OWNER_SESSION_SECONDS = 30 * 24 * 3600
_PROXY_HEADERS = ("x-forwarded-for", "forwarded", "x-real-ip", "x-forwarded-host")


def _signature(token: str, expires: str) -> str:
    return hmac.new(token.encode(), f"owner:{expires}".encode(), hashlib.sha256).hexdigest()


def issue_owner_cookie(settings: Settings, now: float | None = None) -> str:
    expires = str(int((now or time.time()) + OWNER_SESSION_SECONDS))
    return f"{expires}.{_signature(settings.owner_token.get_secret_value(), expires)}"


def valid_owner_token(settings: Settings, candidate: str) -> bool:
    expected = settings.owner_token
    return expected is not None and hmac.compare_digest(
        candidate.encode(), expected.get_secret_value().encode()
    )


def _valid_owner_cookie(settings: Settings, cookie: str | None) -> bool:
    if settings.owner_token is None or not cookie:
        return False
    expires, _, signature = cookie.partition(".")
    if not expires.isascii() or not expires.isdigit() or int(expires) < time.time():
        return False
    expected = _signature(settings.owner_token.get_secret_value(), expires)
    return hmac.compare_digest(signature.encode(), expected.encode())


def _is_loopback(host: str | None) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host or "").is_loopback
    except ValueError:
        return False


def _is_local_request(request: Request) -> bool:
    # Прокси на том же сервере тоже приходит с 127.0.0.1, поэтому одного адреса мало:
    # режим включается явно, а запрос с признаками прокси или чужим Host не считается своим.
    return (
        _is_loopback(request.client.host if request.client else None)
        and _is_loopback(request.url.hostname)
        and not any(name in request.headers for name in _PROXY_HEADERS)
    )


def is_owner(request: Request) -> bool:
    settings = request.app.state.settings
    if _valid_owner_cookie(settings, request.cookies.get(OWNER_COOKIE)):
        return True
    return settings.local_owner and _is_local_request(request)


def site_url(request: Request) -> str:
    """Адрес сайта для посетителя; за прокси он задаётся настройкой HSE_PUBLIC_URL."""
    return request.app.state.settings.public_url or str(request.base_url).rstrip("/")


def is_cross_site(request: Request) -> bool:
    """Запрос на изменение отправила страница другого сайта (подделка запроса, CSRF)."""
    if request.method in {"GET", "HEAD", "OPTIONS"}:
        return False
    fetch_site = request.headers.get("sec-fetch-site")
    if fetch_site is not None:
        return fetch_site not in {"same-origin", "none"}
    origin = request.headers.get("origin")
    if origin is None:
        return False
    known = {urlsplit(site_url(request)).netloc, request.headers.get("host", "")}
    return urlsplit(origin).netloc not in known


class RateLimiter:
    """Скользящее окно в памяти процесса; число ключей ограничено, чтобы память не росла."""

    def __init__(self, max_keys: int = 4096):
        self._hits: OrderedDict[str, deque[float]] = OrderedDict()
        self._max_keys = max_keys

    def allow(self, key: str, limit: int, seconds: float, now: float | None = None) -> bool:
        current = time.monotonic() if now is None else now
        hits = self._hits.setdefault(key, deque())
        self._hits.move_to_end(key)
        while hits and hits[0] <= current - seconds:
            hits.popleft()
        while len(self._hits) > self._max_keys:
            self._hits.popitem(last=False)
        if len(hits) >= limit:
            return False
        hits.append(current)
        return True


def allow_request(request: Request, scope: str, *, limit: int, seconds: float) -> bool:
    client = request.client.host if request.client else "unknown"
    limiter: RateLimiter = request.app.state.rate_limiter
    return limiter.allow(f"{scope}:{client}", limit, seconds)


class SecurityMiddleware:
    """Ставит защитные заголовки и отклоняет слишком большие тела запросов."""

    def __init__(self, app, max_body_bytes: int = 256_000):
        self.app = app
        self.max_body_bytes = max_body_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        nonce = secrets.token_urlsafe(16)
        scope.setdefault("state", {})["csp_nonce"] = nonce
        path = scope["path"]

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.setdefault("X-Content-Type-Options", "nosniff")
                headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
                headers.setdefault("X-Frame-Options", "DENY")
                headers.setdefault("Permissions-Policy", "camera=(), geolocation=(), microphone=()")
                # Swagger UI на /docs загружает скрипты с CDN, политика сайта ему не подходит.
                if path not in {"/docs", "/redoc"}:
                    headers.setdefault("Content-Security-Policy", content_security_policy(nonce))
                if path.startswith("/api/"):
                    headers.setdefault("Cache-Control", "no-store")
            await send(message)

        length = next((v for k, v in scope["headers"] if k == b"content-length"), b"0")
        if not length.isdigit() or int(length) > self.max_body_bytes:
            await _reject_large_body(send_with_headers)
            return
        received = 0

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_body_bytes:
                    # Тело без Content-Length: рвём чтение, не накапливая его в памяти.
                    return {"type": "http.disconnect"}
            return message

        await self.app(scope, limited_receive, send_with_headers)


async def _reject_large_body(send) -> None:
    body = (
        '{"error":{"code":"request_too_large",'
        '"message":"Запрос слишком большой.","retryable":false}}'
    ).encode()
    await send(
        {
            "type": "http.response.start",
            "status": 413,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


def content_security_policy(nonce: str) -> str:
    return "; ".join(
        (
            "default-src 'self'",
            f"script-src 'self' 'nonce-{nonce}'",
            f"style-src 'self' 'nonce-{nonce}'",
            # Разметка задаёт задержки анимаций через style="--i: 0".
            "style-src-attr 'unsafe-inline'",
            "img-src 'self' data:",
            "connect-src 'self'",
            "object-src 'none'",
            "base-uri 'none'",
            "form-action 'self'",
            "frame-ancestors 'none'",
        )
    )

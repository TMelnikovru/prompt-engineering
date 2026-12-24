"""Личные данные владельца закрыты для гостей; сайт отдаёт защитные заголовки."""

import re
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.security import OWNER_COOKIE, RateLimiter, issue_owner_cookie

TOKEN = "owner-token-for-tests"  # не настоящий ключ
PERSONAL = [
    ("GET", "/api/v1/integrations/classroom/status"),
    ("GET", "/api/v1/integrations/classroom/auth"),
    ("POST", "/api/v1/integrations/classroom/sync"),
    ("POST", "/api/v1/integrations/classroom/disconnect"),
    ("GET", "/api/v1/telegram/watcher/status"),
    ("POST", "/api/v1/telegram/watcher/scan"),
    ("POST", "/api/v1/telegram/watcher/items/x/dismiss"),
    ("POST", "/api/v1/telegram/watcher/items/x/restore"),
]


def make_client(tmp_path, base_url="http://testserver", **options):
    settings = Settings(
        _env_file=None,
        local_data_dir=tmp_path,
        local_auto_refresh=False,
        **{"owner_token": TOKEN, **options},
    )
    return TestClient(create_app(settings), base_url=base_url, follow_redirects=False)


@pytest.mark.parametrize(("method", "path"), PERSONAL)
def test_guest_cannot_read_or_change_personal_sources(tmp_path, method, path):
    response = make_client(tmp_path).request(method, path)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "owner_required"


def test_guest_cannot_inject_a_task_through_the_sample_analyzer(tmp_path):
    body = {"messages": [{"text": "Сдать контест до 20.12.2026"}]}
    client = make_client(tmp_path)
    assert client.post("/api/v1/telegram/watcher/test-analyze", json=body).status_code == 401
    assert not list(tmp_path.glob("*watcher*"))


def test_owner_logs_in_once_and_can_log_out(tmp_path):
    client = make_client(tmp_path)
    assert client.get("/api/v1/owner/session").json() == {"owner": False, "login_available": True}
    assert client.post("/api/v1/owner/session", json={"token": "wrong"}).status_code == 401
    login = client.post("/api/v1/owner/session", json={"token": TOKEN})
    assert login.status_code == 200 and TOKEN not in login.text
    cookie = login.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie and TOKEN not in cookie
    assert client.get("/api/v1/telegram/watcher/status").status_code == 200
    # Без базы сводки нет, но доступ к ней владельцу открыт.
    summary = client.get("/api/v1/knowledge/summary")
    assert summary.json()["error"]["code"] == "database_not_configured"
    client.delete("/api/v1/owner/session")
    assert client.get("/api/v1/telegram/watcher/status").status_code == 401
    guest = client.get("/api/v1/knowledge/summary")
    assert guest.json()["error"]["code"] != "database_not_configured"


def test_owner_login_is_rate_limited(tmp_path):
    client = make_client(tmp_path)
    codes = [
        client.post("/api/v1/owner/session", json={"token": "wrong"}).status_code for _ in range(6)
    ]
    assert codes == [401] * 5 + [429]


@pytest.mark.parametrize("mangle", ["expired", "forged", "garbage"])
def test_bad_owner_cookies_are_rejected(tmp_path, mangle):
    client = make_client(tmp_path)
    settings = client.app.state.settings
    valid = issue_owner_cookie(settings)
    cookie = {
        "expired": issue_owner_cookie(settings, now=time.time() - 40 * 24 * 3600),
        "forged": str(int(time.time()) + 10**6) + "." + valid.partition(".")[2],
        "garbage": "²³.x",
    }[mangle]
    response = client.get(
        "/api/v1/telegram/watcher/status",
        headers={"Cookie": f"{OWNER_COOKIE}={cookie}".encode()},
    )
    assert response.status_code == 401


@pytest.mark.parametrize(
    ("client_host", "url", "headers", "allowed"),
    [
        ("127.0.0.1", "http://127.0.0.1:8000", {}, True),
        ("127.0.0.1", "http://localhost:8000", {}, True),
        # Прокси на том же сервере, чужой Host (DNS rebinding) и другой компьютер.
        ("127.0.0.1", "http://127.0.0.1:8000", {"X-Forwarded-For": "203.0.113.5"}, False),
        ("127.0.0.1", "http://evil.example", {}, False),
        ("192.168.1.20", "http://127.0.0.1:8000", {}, False),
    ],
)
def test_local_owner_mode_trusts_only_this_computer(tmp_path, client_host, url, headers, allowed):
    app = make_client(tmp_path, owner_token=None, local_owner=True).app
    client = TestClient(app, base_url=url, client=(client_host, 50000))
    assert client.get("/api/v1/owner/session", headers=headers).json()["owner"] is allowed


def test_local_requests_are_guests_unless_the_mode_is_enabled(tmp_path):
    app = make_client(tmp_path, owner_token=None).app
    client = TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000))
    assert client.get("/api/v1/owner/session").json()["owner"] is False


def test_pages_have_a_strict_policy_and_every_inline_block_has_its_nonce(tmp_path):
    client = make_client(tmp_path)
    first, second = client.get("/"), client.get("/")
    policy = first.headers["content-security-policy"]
    nonce = re.search(r"script-src 'self' 'nonce-([^']+)'", policy)[1]
    assert nonce not in second.headers["content-security-policy"]
    assert "unsafe-inline" not in policy.replace("style-src-attr 'unsafe-inline'", "")
    for tag in re.findall(r"<(?:script|style)\b[^>]*>", first.text):
        assert "src=" in tag or f'nonce="{nonce}"' in tag, tag
    assert not re.search(r"\son\w+=", first.text)
    assert first.headers["x-content-type-options"] == "nosniff"
    assert client.get("/api/v1/health").headers["cache-control"] == "no-store"


def test_oversized_body_is_rejected(tmp_path):
    client = make_client(tmp_path)
    assert client.post("/api/v1/plan", content=b"x" * 300_000).status_code == 413
    assert client.post("/api/v1/plan", content=iter([b"x" * 200_000] * 2)).status_code >= 400


def test_rate_limiter_forgets_old_hits_and_stays_bounded():
    limiter = RateLimiter(max_keys=3)
    assert [limiter.allow("a", 2, 10, now=t) for t in (0, 1, 2, 11)] == [True, True, False, True]
    for index in range(50):
        limiter.allow(str(index), 1, 10, now=20)
    assert len(limiter._hits) == 3


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({"Sec-Fetch-Site": "cross-site"}, 403),
        ({"Origin": "https://evil.example"}, 403),
        ({"Sec-Fetch-Site": "same-origin", "Origin": "http://testserver"}, 200),
        ({}, 200),
    ],
)
def test_other_sites_cannot_act_for_the_owner(tmp_path, headers, status):
    client = make_client(tmp_path)
    client.cookies.set(OWNER_COOKIE, issue_owner_cookie(client.app.state.settings))
    response = client.post("/api/v1/integrations/classroom/disconnect", headers=headers)
    assert response.status_code == status


def test_owner_cookie_is_secure_behind_an_https_proxy(tmp_path):
    client = make_client(tmp_path, public_url="https://vasya.example")
    login = client.post("/api/v1/owner/session", json={"token": TOKEN})
    assert login.status_code == 200
    assert "secure" in login.headers["set-cookie"].lower()


def test_compose_passes_every_documented_setting():
    documented = set(re.findall(r"^#?\s*((?:HSE|GEMINI)_[A-Z_]+)=", _read(".env.example"), re.M))
    compose = _read("compose.yaml")
    # Эти параметры нужны только на своём компьютере и в тестах либо заданы образом.
    local = {
        "HSE_LOCAL_OWNER",
        "HSE_TEST_DATABASE_URL",
        "HSE_TELEGRAM_SESSION_PATH",
        "HSE_DB_POOL_SIZE",
        "HSE_DB_CONNECT_TIMEOUT",
    }
    assert {name for name in documented if name not in compose} <= local


def _read(name: str) -> str:
    return (Path(__file__).resolve().parent.parent / name).read_text(encoding="utf-8")


def test_answer_says_whether_it_was_built_for_the_owner(owner_client, tmp_path):
    settings = Settings(_env_file=None, demo_mode=False, local_data_dir=tmp_path)
    with TestClient(create_app(settings)) as api:
        assert api.get("/api/v1/dashboard").json()["meta"]["owner"] is True


def test_guest_answer_is_marked_as_a_guest_one(tmp_path):
    settings = Settings(_env_file=None, demo_mode=False, local_data_dir=tmp_path)
    with TestClient(create_app(settings)) as api:
        assert api.get("/api/v1/dashboard").json()["meta"]["owner"] is False

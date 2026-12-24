"""HTTP API подключения Google Classroom через OAuth 2.0 (только чтение)."""

from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Query, Request
from fastapi.responses import RedirectResponse

from app.api.ingestion import error
from app.api.owner import owner_required
from app.api.schemas import ApiError
from app.security import is_owner
from app.services.google_classroom import (
    ClassroomError,
    build_authorization_url,
    disconnect_classroom,
    exchange_code_for_tokens,
    get_classroom_status,
    resolve_redirect_uri,
    sync_google_classroom,
    verify_oauth_state,
)

router = APIRouter(prefix="/api/v1/integrations/classroom", tags=["Google Classroom"])


@router.get(
    "/status",
    summary="Состояние подключения Google Classroom OAuth",
)
def status(request: Request) -> Any:
    if denied := owner_required(request):
        return denied
    return get_classroom_status(request.app.state.settings, str(request.base_url))


@router.get(
    "/auth",
    summary="Перейти к входу через Google Classroom (OAuth 2.0, только чтение)",
    responses={503: {"model": ApiError}},
)
def auth_start(request: Request) -> Any:
    if denied := owner_required(request):
        return denied
    settings = request.app.state.settings
    redirect_uri = resolve_redirect_uri(settings, str(request.base_url))
    try:
        url, _ = build_authorization_url(settings, redirect_uri)
    except ClassroomError as exc:
        return error(503, exc.code, exc.message)
    return RedirectResponse(url=url, status_code=302)


@router.get(
    "/callback",
    summary="Обработка ответа Google OAuth и первичная синхронизация заданий",
)
async def auth_callback(
    request: Request,
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    oauth_error: str | None = Query(default=None, alias="error"),
) -> RedirectResponse:
    if oauth_error:
        qs = urlencode({"classroom": "denied"})
        return RedirectResponse(url=f"/?{qs}#today", status_code=302)
    if not is_owner(request) or not code or not verify_oauth_state(state):
        qs = urlencode({"classroom": "invalid_state"})
        return RedirectResponse(url=f"/?{qs}#today", status_code=302)

    settings = request.app.state.settings
    redirect_uri = resolve_redirect_uri(settings, str(request.base_url))
    try:
        await exchange_code_for_tokens(settings, code, redirect_uri)
        await sync_google_classroom(settings)
    except ClassroomError as exc:
        qs = urlencode({"classroom": "error", "classroom_code": exc.code})
        return RedirectResponse(url=f"/?{qs}#today", status_code=302)
    return RedirectResponse(url="/?classroom=connected#today", status_code=302)


@router.post(
    "/sync",
    summary="Обновить задания и дедлайны из Google Classroom",
    responses={502: {"model": ApiError}, 503: {"model": ApiError}},
)
async def sync(request: Request) -> Any:
    if denied := owner_required(request):
        return denied
    try:
        return await sync_google_classroom(request.app.state.settings)
    except ClassroomError as exc:
        if exc.code in {"classroom_not_configured", "classroom_not_connected"}:
            return error(503, exc.code, exc.message)
        return error(502, exc.code, exc.message, retryable=True)


@router.post(
    "/disconnect",
    summary="Отключить Google Classroom и удалить локальный токен",
)
def disconnect(request: Request) -> Any:
    if denied := owner_required(request):
        return denied
    disconnect_classroom(request.app.state.settings)
    return get_classroom_status(request.app.state.settings, str(request.base_url))

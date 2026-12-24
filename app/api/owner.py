"""Вход владельца сервера: открывает личные источники (Classroom, SmartLMS, Telegram, почту)."""

from typing import Any

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from app.api.ingestion import error
from app.api.schemas import ApiError
from app.security import (
    OWNER_COOKIE,
    OWNER_SESSION_SECONDS,
    allow_request,
    is_cross_site,
    is_owner,
    issue_owner_cookie,
    site_url,
    valid_owner_token,
)

router = APIRouter(prefix="/api/v1/owner", tags=["Владелец"])


class OwnerState(BaseModel):
    owner: bool
    login_available: bool


class OwnerLogin(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    token: SecretStr = Field(min_length=1, max_length=200)


def owner_required(request: Request):
    """Ответ с отказом или None, если запрос пришёл от владельца."""
    if is_cross_site(request):
        return error(403, "cross_site_request", "Запрос пришёл с другого сайта.")
    if is_owner(request):
        return None
    return error(401, "owner_required", "Это личные данные владельца. Войди по ключу владельца.")


@router.get("/session", response_model=OwnerState, summary="Открыты ли личные источники")
def session(request: Request) -> OwnerState:
    return OwnerState(
        owner=is_owner(request),
        login_available=request.app.state.settings.owner_token is not None,
    )


@router.post(
    "/session",
    response_model=OwnerState,
    summary="Войти по ключу владельца",
    responses={401: {"model": ApiError}, 429: {"model": ApiError}, 503: {"model": ApiError}},
)
def login(request: Request, response: Response, body: OwnerLogin) -> Any:
    settings = request.app.state.settings
    if settings.owner_token is None:
        return error(503, "owner_login_disabled", "Вход владельца не настроен на сервере.")
    if not allow_request(request, "owner-login", limit=5, seconds=300):
        return error(429, "too_many_attempts", "Слишком много попыток. Подожди пять минут.")
    if not valid_owner_token(settings, body.token.get_secret_value()):
        return error(401, "invalid_owner_token", "Ключ не подошёл.")
    response.set_cookie(
        OWNER_COOKIE,
        issue_owner_cookie(settings),
        max_age=OWNER_SESSION_SECONDS,
        httponly=True,
        secure=site_url(request).startswith("https://"),
        # Lax, а не Strict: иначе возврат с входа Google приходит без cookie.
        samesite="lax",
        path="/",
    )
    return OwnerState(owner=True, login_available=True)


@router.delete("/session", response_model=OwnerState, summary="Закрыть личные источники")
def logout(request: Request, response: Response) -> OwnerState:
    response.delete_cookie(OWNER_COOKIE, path="/", httponly=True, samesite="lax")
    return OwnerState(
        owner=False, login_available=request.app.state.settings.owner_token is not None
    )

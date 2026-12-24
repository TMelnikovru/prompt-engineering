"""HTTP API рекомендаций ближайших курсов, лекций и событий из Telegram-дайджестов ВШЭ."""

from typing import Annotated

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from app.api.schemas import ApiError, ApiErrorDetail
from app.connectors.telegram_public import PublicChannelError, channel_name
from app.security import allow_request
from app.services.recommendations import (
    EventCategory,
    RecommendationsResponse,
    get_recommendations,
)

router = APIRouter(prefix="/api/v1", tags=["recommendations"])

MAX_CUSTOM_CHANNELS = 12
REFRESH_WINDOW_SECONDS = 600


def _parse_channels(raw: str) -> list[str] | None:
    parts = [item.strip() for item in raw.split(",") if item.strip()]
    if not parts:
        return None
    if len(parts) > MAX_CUSTOM_CHANNELS:
        raise PublicChannelError("telegram_too_many_channels")
    return list(dict.fromkeys("@" + channel_name(item).lower() for item in parts))


def _too_many_channels(request: Request, channels: list[str] | None) -> JSONResponse | None:
    """Свой список каналов заставляет сервер читать новые страницы, поэтому ограничен."""
    if channels is None or allow_request(
        request, "custom-channels", limit=20, seconds=REFRESH_WINDOW_SECONDS
    ):
        return None
    return JSONResponse(
        status_code=429,
        content=ApiError(
            error=ApiErrorDetail(
                code="too_many_requests",
                message="Слишком много запросов к каналам. Попробуй через несколько минут.",
                retryable=True,
            )
        ).model_dump(),
    )


def _may_refresh(request: Request) -> bool:
    """Сверх лимита отдаём уже собранное, а не ошибку."""
    return allow_request(
        request, "recommendations-refresh", limit=6, seconds=REFRESH_WINDOW_SECONDS
    )


def _parse_interests(raw: str) -> list[str]:
    return [item.strip() for item in raw.split(",") if item.strip()][:10]


@router.get(
    "/recommendations",
    response_model=RecommendationsResponse,
    summary="Рекомендации ближайших курсов и лекций из Telegram-каналов ВШЭ",
    description=(
        "Извлекает лекции, семинары, курсы и события из дайджестов и анонсов Telegram-каналов "
        "(по умолчанию «ФКН НИУ ВШЭ», «ФКН внеучебка», «ФКН со звёздочкой», ЦНО ФКН и ПАД ФКН). "
        "Если PostgreSQL подключён и содержит посты, читает из БД; иначе загружает публичные "
        "каналы напрямую через t.me/s с коротким кешем."
    ),
    responses={400: {"model": ApiError, "description": "Некорректный список каналов"}},
)
async def recommendations(
    request: Request,
    interests: Annotated[str, Query(max_length=400)] = "",
    program: Annotated[str | None, Query(max_length=120)] = None,
    category: Annotated[EventCategory | None, Query()] = None,
    days_ahead: Annotated[int | None, Query(ge=1, le=365)] = None,
    channels: Annotated[str, Query(max_length=500)] = "",
    include_past: Annotated[bool, Query()] = False,
    refresh: Annotated[bool, Query()] = False,
) -> RecommendationsResponse | JSONResponse:
    try:
        parsed_channels = _parse_channels(channels)
    except PublicChannelError as exc:
        return JSONResponse(
            status_code=400,
            content=ApiError(
                error=ApiErrorDetail(
                    code=exc.code,
                    message=(
                        "Укажите корректные @username публичных Telegram-каналов (не более 12)."
                    ),
                )
            ).model_dump(),
        )
    if limited := _too_many_channels(request, parsed_channels):
        return limited
    return await get_recommendations(
        request.app.state.database,
        request.app.state.settings,
        channels=parsed_channels,
        interests=_parse_interests(interests),
        program=program,
        category=category,
        days_ahead=days_ahead,
        include_past=include_past,
        force_refresh=refresh and _may_refresh(request),
    )


@router.post(
    "/recommendations/refresh",
    response_model=RecommendationsResponse,
    summary="Обновить Telegram-каналы и пересчитать рекомендации курсов и лекций",
    responses={400: {"model": ApiError, "description": "Некорректный список каналов"}},
)
async def refresh_recommendations(
    request: Request,
    interests: Annotated[str, Query(max_length=400)] = "",
    program: Annotated[str | None, Query(max_length=120)] = None,
    category: Annotated[EventCategory | None, Query()] = None,
    days_ahead: Annotated[int | None, Query(ge=1, le=365)] = None,
    channels: Annotated[str, Query(max_length=500)] = "",
    include_past: Annotated[bool, Query()] = False,
) -> RecommendationsResponse | JSONResponse:
    try:
        parsed_channels = _parse_channels(channels)
    except PublicChannelError as exc:
        return JSONResponse(
            status_code=400,
            content=ApiError(
                error=ApiErrorDetail(
                    code=exc.code,
                    message=(
                        "Укажите корректные @username публичных Telegram-каналов (не более 12)."
                    ),
                )
            ).model_dump(),
        )
    if limited := _too_many_channels(request, parsed_channels):
        return limited
    return await get_recommendations(
        request.app.state.database,
        request.app.state.settings,
        channels=parsed_channels,
        interests=_parse_interests(interests),
        program=program,
        category=category,
        days_ahead=days_ahead,
        include_past=include_past,
        force_refresh=_may_refresh(request),
    )

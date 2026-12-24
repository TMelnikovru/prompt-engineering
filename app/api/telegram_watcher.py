"""HTTP API агента мониторинга личного Telegram для ВАСИ."""

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field

from app.api.ingestion import error
from app.api.owner import owner_required
from app.api.schemas import ApiError
from app.services.telegram_watcher import (
    WatcherError,
    analyze_sample_messages,
    get_watcher_status,
    scan_telegram_watcher,
    set_watcher_item_status,
)

router = APIRouter(prefix="/api/v1/telegram/watcher", tags=["Telegram-агент"])


class WatcherScanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    wiki_source_id: str | None = Field(default=None, pattern=r"^wiki:[0-9a-f]{32}$")


class SampleTelegramMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    chat_name: str = Field(default="Учебный чат", max_length=120)
    sender: str = Field(default="Преподаватель", max_length=120)
    text: str = Field(min_length=1, max_length=4000)
    url: str | None = Field(default=None, max_length=500)


class WatcherTestAnalyzeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    messages: list[SampleTelegramMessage] = Field(min_length=1, max_length=10)
    wiki_source_id: str | None = Field(default=None, pattern=r"^wiki:[0-9a-f]{32}$")


@router.get(
    "/status",
    summary="Состояние Telegram-агента и список найденных изменений",
)
def status(request: Request) -> Any:
    if denied := owner_required(request):
        return denied
    return get_watcher_status(request.app.state.settings)


@router.post(
    "/scan",
    summary="Проверить группы и каналы Telegram прямо сейчас",
    responses={
        400: {"model": ApiError},
        502: {"model": ApiError},
        503: {"model": ApiError},
    },
)
async def scan(request: Request, body: WatcherScanRequest | None = None) -> Any:
    if denied := owner_required(request):
        return denied
    settings = request.app.state.settings
    try:
        return await scan_telegram_watcher(
            request.app.state.database,
            settings,
            wiki_source_id=body.wiki_source_id if body else None,
        )
    except WatcherError as exc:
        if exc.code in {
            "telegram_not_configured",
            "telegram_authorization_required",
            "telegram_no_chats_selected",
            "telegram_folder_not_found",
            "watcher_disabled",
        }:
            return error(503, exc.code, exc.message)
        return error(502, exc.code, exc.message, retryable=True)


@router.post(
    "/items/{item_id}/dismiss",
    summary="Отменить или скрыть изменение, найденное Telegram-агентом",
    responses={404: {"model": ApiError}},
)
def dismiss_item(request: Request, item_id: str) -> Any:
    if denied := owner_required(request):
        return denied
    updated = set_watcher_item_status(request.app.state.settings, item_id, "dismissed")
    if updated is None:
        return error(404, "watcher_item_not_found", "Запись Telegram-агента не найдена.")
    return {"item": updated.model_dump(mode="json")}


@router.post(
    "/items/{item_id}/restore",
    summary="Вернуть отменённое изменение Telegram-агента обратно в ВАСЮ",
    responses={404: {"model": ApiError}},
)
def restore_item(request: Request, item_id: str) -> Any:
    if denied := owner_required(request):
        return denied
    updated = set_watcher_item_status(request.app.state.settings, item_id, "applied")
    if updated is None:
        return error(404, "watcher_item_not_found", "Запись Telegram-агента не найдена.")
    return {"item": updated.model_dump(mode="json")}


@router.post(
    "/test-analyze",
    summary="Проверить разбор сообщения агентом и применить его в ВАСЮ",
    responses={502: {"model": ApiError}},
)
async def test_analyze(request: Request, body: WatcherTestAnalyzeRequest) -> Any:
    if denied := owner_required(request):
        return denied
    try:
        return await analyze_sample_messages(
            request.app.state.database,
            request.app.state.settings,
            [m.model_dump() for m in body.messages],
            wiki_source_id=body.wiki_source_id,
        )
    except WatcherError as exc:
        return error(502, exc.code, exc.message, retryable=True)

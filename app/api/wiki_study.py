"""HTTP API каталога и подключения учебной группы напрямую с Вики ФКН (wiki.cs.hse.ru)."""

from typing import Any

from fastapi import APIRouter, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from app.api.ingestion import SyncResult, error
from app.api.schemas import ApiError
from app.connectors.wiki_study import WikiCatalog, WikiSelection, WikiStudyError
from app.security import allow_request
from app.services.ingestion import SyncBusy
from app.services.wiki_study import get_wiki_catalog, sync_wiki_profile

router = APIRouter(prefix="/api/v1/integrations/wiki", tags=["Вики ФКН"])


class WikiStudySyncResult(SyncResult):
    source_id: str
    cached: bool = False


@router.get(
    "/catalog",
    response_model=WikiCatalog,
    summary="Каталог программ, курсов, групп и предметов с Вики ФКН",
    description=(
        "Читает актуальную таблицу курсов бакалавриата с главной страницы «Wiki ФКН» "
        "(ПАД, ПМИ, ПИ, КНАД, ЭАД и др.). Работает напрямую без сторонних сайтов и без БД."
    ),
    responses={502: {"model": ApiError}},
)
async def catalog(request: Request) -> Any:
    try:
        return await get_wiki_catalog(request.app.state.settings)
    except WikiStudyError:
        return error(
            502,
            "wiki_catalog_unavailable",
            "Не удалось загрузить каталог программ с Вики ФКН. Попробуй ещё раз.",
        )


@router.post(
    "/profile/sync",
    response_model=WikiStudySyncResult,
    summary="Подключить выбранную программу, курс и группу с Вики ФКН",
    description=(
        "Загружает только курсы выбранной программы и курса, а из таблиц по группам "
        "извлекает дедлайны и ссылки строго для указанной группы. "
        "Работает и с PostgreSQL, и без базы данных (в памяти процесса)."
    ),
    responses={
        400: {"model": ApiError},
        409: {"model": ApiError},
        429: {"model": ApiError},
        502: {"model": WikiStudySyncResult | ApiError},
    },
)
async def sync_profile(request: Request, selection: WikiSelection) -> Any:
    if not allow_request(request, "profile-sync", limit=20, seconds=600):
        return error(429, "too_many_requests", "Слишком много запросов. Подожди несколько минут.")
    try:
        result = await sync_wiki_profile(
            request.app.state.database, request.app.state.settings, selection
        )
        return JSONResponse(
            status_code=502 if result["status"] == "failed" else 200,
            content=jsonable_encoder(result),
        )
    except WikiStudyError as exc:
        if exc.code == "wiki_invalid_selection":
            return error(400, exc.code, "Выбери программу, курс и группу из каталога Вики ФКН.")
        return error(502, exc.code, "Не получилось получить страницы Вики ФКН. Попробуй позже.")
    except SyncBusy:
        return error(
            409, "wiki_sync_in_progress", "Вики ФКН уже обновляется. Попробуй через минуту."
        )

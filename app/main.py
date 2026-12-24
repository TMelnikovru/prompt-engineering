import asyncio
import json
import logging
import re
from contextlib import asynccontextmanager, suppress
from hashlib import sha256
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app import __version__
from app.api.dsba import router as dsba_router
from app.api.google_classroom import router as google_classroom_router
from app.api.ingestion import router as ingestion_router
from app.api.owner import router as owner_router
from app.api.planning import router as planning_router
from app.api.recommendations import router as recommendations_router
from app.api.routes import router
from app.api.telegram_watcher import router as telegram_watcher_router
from app.api.wiki_study import router as wiki_study_router
from app.config import Settings
from app.db.session import Database
from app.security import RateLimiter, SecurityMiddleware
from app.services.fake_data import FAKE_MATERIALS
from app.services.google_classroom import load_classroom_tokens, sync_google_classroom
from app.services.recommendations import fetch_live_public_posts, load_persisted_telegram_cache
from app.services.telegram_watcher import scan_telegram_watcher
from app.services.wiki_study import load_persisted_profiles, refresh_persisted_wiki_profiles

logger = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parent.parent


class ImmutableFiles(StaticFiles):
    """Файлы по адресу с хешем сборки: новая сборка получает новый адрес, проверять их незачем."""

    def file_response(self, *args, **kwargs) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


class AnyBuildFiles(StaticFiles):
    """Адреса прошлых сборок: страница, открытая до обновления сервера, не теряет файлы."""

    def lookup_path(self, path: str):
        return super().lookup_path(re.sub(r"^[0-9a-f]{12}[/\\]", "", path))

    def file_response(self, *args, **kwargs) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


async def _local_auto_refresh_loop(database: Database | None, settings: Settings) -> None:
    """Фоново обновляет публичные Telegram-каналы и сохранённые профили Вики ФКН."""

    async def telegram_channels() -> None:
        if settings.telegram_public_channels and settings.telegram_recommendations_live_fallback:
            await fetch_live_public_posts(
                list(settings.telegram_public_channels), settings, force_refresh=True
            )

    async def wiki_profiles() -> None:
        await refresh_persisted_wiki_profiles(database, settings)

    async def classroom() -> None:
        if load_classroom_tokens(settings) is not None:
            await sync_google_classroom(settings)

    await asyncio.sleep(5)
    while True:
        # Источники независимы: сбой одного не отменяет обновление остальных.
        for refresh in (telegram_channels, wiki_profiles, classroom):
            try:
                await refresh()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Фоновое обновление не выполнено: %s", refresh.__name__)
        await asyncio.sleep(settings.local_refresh_interval_seconds)


async def _telegram_watcher_loop(database: Database | None, settings: Settings) -> None:
    """Фоново проверяет личный Telegram (папка ВШЭ / выбранные чаты) и применяет обновления."""
    await asyncio.sleep(15)
    while True:
        try:
            has_session = (
                bool(settings.telegram_api_id and settings.telegram_api_hash)
                and settings.telegram_session_path.expanduser().is_file()
            )
            has_scope = bool(
                settings.telegram_watcher_all_groups
                or settings.telegram_folder
                or settings.telegram_chats
            )
            if has_session and has_scope:
                await scan_telegram_watcher(database, settings)
        except asyncio.CancelledError:
            raise
        except Exception:
            # Сбой одного прохода не останавливает фоновые обновления, но должен быть виден.
            logger.exception("Фоновое обновление не выполнено")
        await asyncio.sleep(settings.telegram_watcher_interval_seconds)


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved_settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        database = Database(resolved_settings) if resolved_settings.database_url else None
        application.state.database = database
        load_persisted_profiles(resolved_settings)
        load_persisted_telegram_cache(resolved_settings)
        refresh_task: asyncio.Task | None = None
        watcher_task: asyncio.Task | None = None
        if resolved_settings.local_auto_refresh and not resolved_settings.demo_mode:
            refresh_task = asyncio.create_task(
                _local_auto_refresh_loop(database, resolved_settings)
            )
            if resolved_settings.telegram_watcher_enabled:
                watcher_task = asyncio.create_task(
                    _telegram_watcher_loop(database, resolved_settings)
                )
        try:
            yield
        finally:
            for bg_task in (refresh_task, watcher_task):
                if bg_task is not None:
                    bg_task.cancel()
                    with suppress(asyncio.CancelledError):
                        await bg_task
            if database is not None:
                await database.close()
            application.state.database = None

    application = FastAPI(
        title="HSE Study Agent",
        version=__version__,
        lifespan=lifespan,
        description=(
            "Контракт для разработки сайта учебного агента. "
            "Вики ФКН, DSBA Online по выбранной группе, сводки Telegram, "
            "библиотека PostgreSQL и сохранённые результаты ИИ-обработки. "
            "Записи Telegram и ИИ-сводки требуют X-Ingestion-Token. "
            "Готовность живых подключений зависит от настройки и последней синхронизации. "
            "Личные источники владельца сервера закрыты для гостей и требуют входа владельца."
        ),
    )
    application.state.settings = resolved_settings
    application.state.database = None
    application.state.rate_limiter = RateLimiter()
    application.add_middleware(SecurityMiddleware)
    application.include_router(router)
    application.include_router(planning_router)
    application.include_router(owner_router)
    application.include_router(dsba_router)
    application.include_router(google_classroom_router)
    application.include_router(wiki_study_router)
    application.include_router(ingestion_router)
    application.include_router(recommendations_router)
    application.include_router(telegram_watcher_router)
    static_root = ROOT / "frontend" / "static"
    digest = sha256()
    for asset in sorted(path for path in static_root.rglob("*") if path.is_file()):
        digest.update(asset.relative_to(static_root).as_posix().encode())
        digest.update(asset.read_bytes())
    asset_version = digest.hexdigest()[:12]
    # Relative JS imports inherit this prefix and load the same asset generation.
    application.mount(
        "/static/" + asset_version, ImmutableFiles(directory=static_root), name="static"
    )
    application.mount("/static", AnyBuildFiles(directory=static_root), name="static-legacy")
    templates = Jinja2Templates(directory=ROOT / "frontend" / "templates")

    @application.get("/demo/materials/{slug}", response_class=HTMLResponse, include_in_schema=False)
    def fake_material(request: Request, slug: str) -> HTMLResponse:
        if not resolved_settings.fake_data_enabled or slug not in FAKE_MATERIALS:
            raise HTTPException(status_code=404)
        title, course, text = FAKE_MATERIALS[slug]
        return templates.TemplateResponse(
            request=request,
            name="fake-material.html",
            context={
                "title": title,
                "course": course,
                "text": text,
                "nonce": request.state.csp_nonce,
            },
        )

    @application.get("/", response_class=HTMLResponse, include_in_schema=False)
    def index(request: Request) -> HTMLResponse:
        response = templates.TemplateResponse(
            request=request,
            name="index.html",
            context={
                "demo_mode": resolved_settings.demo_mode,
                "fake_enabled": resolved_settings.fake_data_enabled,
                "icons": request.url_for("static", path="/icons.svg").path,
                "nonce": request.state.csp_nonce,
            },
        )
        response.headers["Cache-Control"] = "no-cache"
        return response

    # Service worker действует только на свой путь и ниже, поэтому отдаётся из корня сайта.
    offline = [
        path.relative_to(static_root).as_posix()
        for pattern in ("js/*.js", "css/app.css", "fonts/*.woff2", "icons.svg")
        for path in sorted(static_root.glob(pattern))
        if path.name != "telegram.js"
    ]
    worker = (static_root / "sw.js").read_text("utf-8")
    worker = worker.replace("__VERSION__", asset_version).replace("__FILES__", json.dumps(offline))

    @application.get("/sw.js", include_in_schema=False)
    def service_worker() -> Response:
        return Response(worker, media_type="text/javascript", headers={"Cache-Control": "no-cache"})

    @application.get("/manifest.webmanifest", include_in_schema=False)
    def manifest() -> FileResponse:
        return FileResponse(
            static_root / "manifest.webmanifest", media_type="application/manifest+json"
        )

    @application.get("/icon-{size}.png", include_in_schema=False)
    def app_icon(size: Literal["192", "512"]) -> FileResponse:
        return FileResponse(static_root / f"icon-{size}.png")

    @application.get("/telegram", response_class=HTMLResponse, include_in_schema=False)
    def telegram_page(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(request=request, name="telegram.html")

    return application


app = create_app()

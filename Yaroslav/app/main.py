import asyncio
from contextlib import asynccontextmanager, suppress
from hashlib import sha256
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app import __version__
from app.api.dsba import router as dsba_router
from app.api.ingestion import router as ingestion_router
from app.api.recommendations import router as recommendations_router
from app.api.routes import router
from app.api.wiki_study import router as wiki_study_router
from app.config import Settings
from app.db.session import Database
from app.services.fake_data import FAKE_MATERIALS
from app.services.recommendations import fetch_live_public_posts, load_persisted_telegram_cache
from app.services.wiki_study import load_persisted_profiles, refresh_persisted_wiki_profiles

ROOT = Path(__file__).resolve().parent.parent


async def _local_auto_refresh_loop(database: Database | None, settings: Settings) -> None:
    """Фоново обновляет публичные Telegram-каналы и сохранённые профили Вики ФКН."""
    await asyncio.sleep(5)
    while True:
        try:
            if (
                settings.telegram_public_channels
                and settings.telegram_recommendations_live_fallback
            ):
                await fetch_live_public_posts(
                    list(settings.telegram_public_channels), settings, force_refresh=True
                )
            await refresh_persisted_wiki_profiles(database, settings)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        await asyncio.sleep(settings.local_refresh_interval_seconds)


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved_settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        database = Database(resolved_settings) if resolved_settings.database_url else None
        application.state.database = database
        load_persisted_profiles(resolved_settings)
        load_persisted_telegram_cache(resolved_settings)
        refresh_task: asyncio.Task | None = None
        if resolved_settings.local_auto_refresh and not resolved_settings.demo_mode:
            refresh_task = asyncio.create_task(
                _local_auto_refresh_loop(database, resolved_settings)
            )
        try:
            yield
        finally:
            if refresh_task is not None:
                refresh_task.cancel()
                with suppress(asyncio.CancelledError):
                    await refresh_task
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
            "Персональные задания, план и напоминания ещё не формируются из вики и Telegram."
        ),
    )
    application.state.settings = resolved_settings
    application.state.database = None
    application.include_router(router)
    application.include_router(dsba_router)
    application.include_router(wiki_study_router)
    application.include_router(ingestion_router)
    application.include_router(recommendations_router)
    static_root = ROOT / "frontend" / "static"
    digest = sha256()
    for asset in sorted(path for path in static_root.rglob("*") if path.is_file()):
        digest.update(asset.relative_to(static_root).as_posix().encode())
        digest.update(asset.read_bytes())
    asset_version = digest.hexdigest()[:12]
    # Relative JS imports inherit this prefix and load the same asset generation.
    application.mount("/static/" + asset_version, StaticFiles(directory=static_root), name="static")
    application.mount("/static", StaticFiles(directory=static_root), name="static-legacy")
    templates = Jinja2Templates(directory=ROOT / "frontend" / "templates")

    @application.get("/demo/materials/{slug}", response_class=HTMLResponse, include_in_schema=False)
    def fake_material(request: Request, slug: str) -> HTMLResponse:
        if not resolved_settings.fake_data_enabled or slug not in FAKE_MATERIALS:
            raise HTTPException(status_code=404)
        title, course, text = FAKE_MATERIALS[slug]
        return templates.TemplateResponse(
            request=request,
            name="fake-material.html",
            context={"title": title, "course": course, "text": text},
        )

    @application.get("/", response_class=HTMLResponse, include_in_schema=False)
    def index(request: Request) -> HTMLResponse:
        response = templates.TemplateResponse(
            request=request,
            name="index.html",
            context={
                "demo_mode": resolved_settings.demo_mode,
                "fake_enabled": resolved_settings.fake_data_enabled,
            },
        )
        response.headers["Cache-Control"] = "no-cache"
        return response

    @application.get("/telegram", response_class=HTMLResponse, include_in_schema=False)
    def telegram_page(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(request=request, name="telegram.html")

    return application


app = create_app()

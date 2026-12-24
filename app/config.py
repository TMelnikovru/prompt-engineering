from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.db.url import postgresql_url

DEFAULT_HSE_PUBLIC_CHANNELS: tuple[str, ...] = (
    "@fcs_hse",
    "@fcs_life",
    "@sci_fcs",
    "@cshsedpo",
    "@dsba_hse",
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="HSE_",
        env_file=".env",
        env_ignore_empty=True,
        extra="ignore",
        hide_input_in_errors=True,
        populate_by_name=True,
    )

    demo_mode: bool = False
    # Кнопка «Посмотреть демо» на входе: вымышленные данные, помеченные как пример.
    fake_data_enabled: bool = True
    # Личные источники владельца (Classroom, SmartLMS, Telegram, почта) закрыты для гостей.
    # Их открывает ключ владельца на сайте или запуск на своём компьютере.
    owner_token: SecretStr | None = Field(default=None, min_length=16, repr=False)
    local_owner: bool = False
    # Адрес сайта для посетителей (https://...): нужен за прокси, где сам сервер видит http.
    public_url: str | None = None
    timezone: str = "Europe/Moscow"
    database_url: SecretStr | None = Field(default=None, repr=False)
    db_pool_size: int = Field(default=5, ge=1, le=50)
    db_connect_timeout: int = Field(default=5, ge=1, le=30)
    wiki_api_url: str = "https://wiki.cs.hse.ru/api.php"
    wiki_seeds: list[str] = Field(
        default_factory=lambda: ["Заглавная страница"], min_length=1, max_length=50
    )
    wiki_max_pages: int = Field(default=25, ge=1, le=500)
    wiki_max_depth: int = Field(default=1, ge=0, le=5)
    wiki_request_timeout: float = Field(default=20, ge=0.05, le=120)
    wiki_request_delay: float = Field(default=0.25, ge=0, le=30)
    wiki_interval_seconds: int = Field(default=900, ge=60)
    wiki_retry_seconds: int = Field(default=60, ge=1)
    dsba_base_url: str = "https://dsba.online"
    dsba_request_timeout: float = Field(default=20, ge=0.05, le=60)
    dsba_max_records: int = Field(default=1000, ge=1, le=5000)
    dsba_max_profiles: int = Field(default=40, ge=1, le=200)
    dsba_interval_seconds: int = Field(default=900, ge=60)
    # Почта ВШЭ (Яндекс 360). Пароль — пароль приложения, только в серверном .env.
    mail_imap_host: str = "imap.yandex.ru"
    mail_imap_port: int = Field(default=993, ge=1, le=65535)
    mail_imap_ssl: bool = True
    mail_username: str | None = None
    mail_password: SecretStr | None = Field(default=None, repr=False)
    mail_folders: list[str] = Field(default_factory=lambda: ["INBOX"], min_length=1, max_length=20)
    mail_lookback_days: int = Field(default=30, ge=1, le=365)
    mail_max_messages: int = Field(default=200, ge=1, le=2000)
    # Только письма с этих доменов попадают в базу и к модели; пустой список — все письма.
    mail_allowed_sender_domains: list[str] = Field(default_factory=lambda: ["hse.ru"])
    mail_web_url: str = "https://mail.yandex.ru"
    # OAuth Яндекса вместо пароля: вход через ЕЛК делает сам студент (python -m app.mail login).
    mail_oauth_client_id: str | None = None
    mail_oauth_client_secret: SecretStr | None = Field(default=None, repr=False)
    mail_oauth_token: SecretStr | None = Field(default=None, repr=False)
    mail_oauth_base_url: str = "https://oauth.yandex.ru"
    mail_request_timeout: float = Field(default=30, ge=1, le=120)
    mail_interval_seconds: int = Field(default=600, ge=60)
    mail_retry_seconds: int = Field(default=60, ge=1)
    # SmartLMS (edu.hse.ru, Moodle): ключ студента со страницы «Ключи безопасности».
    smartlms_base_url: str = "https://edu.hse.ru"
    smartlms_token: SecretStr | None = Field(default=None, repr=False)
    # Личная ссылка «Экспорт календаря» (export_execute.php?...&authtoken=...): секрет.
    smartlms_calendar_url: SecretStr | None = Field(default=None, repr=False)
    smartlms_lookback_days: int = Field(default=7, ge=0, le=90)
    smartlms_lookahead_days: int = Field(default=60, ge=1, le=365)
    smartlms_max_events: int = Field(default=500, ge=1, le=5000)
    smartlms_request_timeout: float = Field(default=30, ge=1, le=120)
    smartlms_interval_seconds: int = Field(default=900, ge=60)
    smartlms_retry_seconds: int = Field(default=60, ge=1)
    ingestion_token: SecretStr | None = Field(default=None, repr=False)
    telegram_api_id: int | None = Field(default=None, gt=0, repr=False)
    telegram_api_hash: SecretStr | None = Field(default=None, repr=False)
    telegram_session_path: Path = Path(".sessions/telegram.session")
    telegram_chats: list[str] = Field(default_factory=list, max_length=50)
    # Имя папки Telegram (например, «ВШЭ»): при MTProto-синхронизации добавляет все её чаты/каналы.
    telegram_folder: str | None = None
    telegram_history_days: int = Field(default=7, ge=1, le=365)
    telegram_batch_size: int = Field(default=200, ge=1, le=2000)
    telegram_edit_scan_limit: int = Field(default=100, ge=0, le=1000)
    telegram_interval_seconds: int = Field(default=120, ge=30)
    telegram_request_timeout: float = Field(default=30, ge=0.1, le=180)
    telegram_summary_messages: int = Field(default=200, ge=1, le=1000)
    telegram_pdf_max_bytes: int = Field(default=8_000_000, ge=1000, le=20_000_000)
    telegram_pdf_max_pages: int = Field(default=30, ge=1, le=200)
    telegram_pdf_max_chars: int = Field(default=40000, ge=1000, le=200000)
    # Открытые каналы через t.me/s/<канал>: по умолчанию официальные каналы ФКН ВШЭ.
    telegram_public_channels: list[str] = Field(
        default_factory=lambda: list(DEFAULT_HSE_PUBLIC_CHANNELS), max_length=50
    )
    telegram_public_pages: int = Field(default=3, ge=1, le=20)
    telegram_public_history_days: int = Field(default=30, ge=1, le=365)
    telegram_public_interval_seconds: int = Field(default=600, ge=60)
    telegram_recommendations_cache_seconds: int = Field(default=600, ge=0, le=86400)
    telegram_recommendations_live_fallback: bool = True
    # Локальное хранение кеша Вики ФКН и Telegram-каналов на диске (без PostgreSQL)
    # и фоновое автообновление внутри веб-процесса.
    local_data_dir: Path = Path(".local_data")
    local_persistence: bool = True
    local_auto_refresh: bool = True
    local_refresh_interval_seconds: int = Field(default=600, ge=60, le=86400)
    # Агент мониторинга личного Telegram (папка ВШЭ + выбранные чаты) через Gemini API.
    telegram_watcher_enabled: bool = True
    telegram_watcher_all_groups: bool = False
    telegram_watcher_ignore_chats: list[str] = Field(default_factory=list, max_length=100)
    telegram_watcher_interval_seconds: int = Field(default=300, ge=60, le=86400)
    telegram_watcher_lookback_days: int = Field(default=7, ge=1, le=90)
    telegram_watcher_max_messages_per_chat: int = Field(default=60, ge=5, le=300)
    gemini_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("GEMINI_API_KEY", "HSE_GEMINI_API_KEY"),
        repr=False,
    )
    gemini_model: str = "gemini-2.5-flash"
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta"
    # Google Classroom OAuth 2.0 (read-only: курсы, задания, статусы сдачи).
    google_classroom_client_id: str | None = None
    google_classroom_client_secret: SecretStr | None = Field(default=None, repr=False)
    google_classroom_redirect_uri: str | None = None
    google_classroom_auth_url: str = "https://accounts.google.com/o/oauth2/v2/auth"
    google_classroom_token_url: str = "https://oauth2.googleapis.com/token"
    google_classroom_api_url: str = "https://classroom.googleapis.com/v1"
    google_classroom_request_timeout: float = Field(default=20, ge=1, le=120)
    # Бот @BotFather: группы, куда он добавлен, напоминания и /plan владельцу.
    telegram_bot_token: SecretStr | None = Field(default=None, repr=False)
    telegram_bot_owner: str | None = None
    telegram_reminder_hours: list[int] = Field(default_factory=lambda: [24, 3], max_length=5)
    telegram_reminder_dsba_source: str | None = Field(default=None, pattern=r"^dsba:[0-9a-f]{32}$")
    telegram_plan_minutes: int = Field(default=120, ge=15, le=720)
    openai_api_key: SecretStr | None = Field(
        default=None, validation_alias="OPENAI_API_KEY", repr=False
    )
    openai_base_url: str = "https://api.openai.com/v1"
    extraction_model: str = Field(
        default="gpt-6-luna", validation_alias=AliasChoices("HSE_EXTRACTION_MODEL", "OPENAI_MODEL")
    )
    summary_model: str = "gpt-6.1-sol"
    ai_timeout: float = Field(default=60, ge=0.05, le=180)
    ai_chunk_chars: int = Field(default=12000, ge=1000, le=40000)
    ai_max_chunks: int = Field(default=8, ge=1, le=20)

    @field_validator("telegram_chats", mode="before")
    @classmethod
    def valid_telegram_chats(cls, value):
        if not isinstance(value, list):
            raise ValueError("Укажите JSON-массив выбранных Telegram-чатов")
        from app.connectors.telegram_refs import normalize_chat_ref

        return list(dict.fromkeys(normalize_chat_ref(item) for item in value))

    @field_validator("telegram_public_channels", mode="before")
    @classmethod
    def valid_telegram_public_channels(cls, value):
        if not isinstance(value, list):
            raise ValueError("Укажите JSON-массив публичных Telegram-каналов")
        from app.connectors.telegram_public import PublicChannelError, channel_name

        try:
            return list(dict.fromkeys("@" + channel_name(str(item)).lower() for item in value))
        except PublicChannelError as exc:
            raise ValueError(exc.code) from None

    @field_validator(
        "wiki_api_url",
        "openai_base_url",
        "gemini_base_url",
        "google_classroom_auth_url",
        "google_classroom_token_url",
        "google_classroom_api_url",
        "dsba_base_url",
        "mail_web_url",
        "mail_oauth_base_url",
        "smartlms_base_url",
        "public_url",
    )
    @classmethod
    def valid_http_endpoint(cls, value: str | None) -> str | None:
        from urllib.parse import urlsplit

        if value is None:
            return None
        url = urlsplit(value)
        if url.scheme not in {"http", "https"} or not url.hostname or url.username:
            raise ValueError("Укажите HTTP(S) URL без учётных данных")
        return value.rstrip("/")

    @model_validator(mode="after")
    def calendar_on_smartlms_host(self) -> "Settings":
        from urllib.parse import urlsplit

        if self.smartlms_calendar_url is not None:
            url = urlsplit(self.smartlms_calendar_url.get_secret_value())
            if url.scheme != "https" or url.hostname != urlsplit(self.smartlms_base_url).hostname:
                raise ValueError("Ссылка календаря должна вести на HTTPS-адрес SmartLMS")
        return self

    @field_validator("mail_allowed_sender_domains")
    @classmethod
    def normalized_domains(cls, value: list[str]) -> list[str]:
        return [item.strip().lower().lstrip("@.") for item in value if item.strip()]

    @field_validator("database_url")
    @classmethod
    def valid_database_url(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None:
            postgresql_url(value.get_secret_value())
        return value

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError("Укажите существующий часовой пояс IANA") from exc
        return value

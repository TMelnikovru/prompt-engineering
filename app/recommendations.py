"""CLI рекомендаций курсов и лекций из Telegram-дайджестов ВШЭ.

Работает и с PostgreSQL, и напрямую через публичные каналы t.me/s (без настройки БД).
"""

import argparse
import json

from app.config import Settings
from app.db.session import Database
from app.runtime import run as run_async
from app.services.recommendations import get_recommendations
from app.services.telegram_bot import sync_public_channels


async def execute(args) -> int:
    settings = Settings()
    database = Database(settings) if settings.database_url else None
    try:
        if args.command == "sync":
            if database is None:
                print(
                    json.dumps(
                        {
                            "note": "database_not_configured",
                            "message": (
                                "БД не настроена — показываю живой разбор публичных каналов."
                            ),
                        },
                        ensure_ascii=False,
                    )
                )
            else:
                sync_result = await sync_public_channels(database, settings)
                print(json.dumps({"sync": sync_result}, ensure_ascii=False, default=str))

        channels = (
            [item.strip() for item in args.channels.split(",") if item.strip()]
            if args.channels
            else None
        )
        interests = [item.strip() for item in args.interests.split(",") if item.strip()]
        result = await get_recommendations(
            database,
            settings,
            channels=channels,
            interests=interests,
            program=args.program,
            category=args.category,
            days_ahead=args.days,
            include_past=args.include_past,
            force_refresh=args.command == "sync",
        )
        if args.as_json:
            print(result.model_dump_json(indent=2))
            return 0

        print(f"Режим: {result.source_mode} | Найдено актуальных: {len(result.items)}")
        for ch in result.channels:
            state = (
                f"{ch.posts_count} пост., {ch.events_count} соб." if ch.status == "ok" else ch.error
            )
            print(f"  • {ch.channel} ({ch.title}): {state}")
        print()
        for idx, item in enumerate(result.items[: args.limit], 1):
            when = (
                item.starts_at.strftime("%d.%m %H:%M")
                if item.starts_at
                else item.start_date.strftime("%d.%m.%Y")
                if item.start_date
                else item.date_text or "дата не указана"
            )
            print(f"{idx}. [{item.score}] ({item.category_label}) {item.title}")
            print(
                f"   Когда: {when}"
                + (
                    f" | Регистрация: {item.registration_deadline_text}"
                    if item.registration_deadline_text
                    else ""
                )
            )
            if item.reasons:
                print("   Почему: " + "; ".join(item.reasons))
            print(f"   Ссылка: {item.details_url or item.source_url}")
        return 0
    finally:
        if database is not None:
            await database.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("list", "sync"), default="list", nargs="?")
    parser.add_argument(
        "--interests", default="", help="Интересы через запятую, напр. 'ИИ и ML,Математика'"
    )
    parser.add_argument("--program", default=None, help="Учебная программа, напр. DSBA")
    parser.add_argument(
        "--category", choices=("lecture", "course", "workshop", "event"), default=None
    )
    parser.add_argument("--channels", default="", help="Список @каналов через запятую")
    parser.add_argument("--days", type=int, default=None, help="Горизонт в днях")
    parser.add_argument("--limit", type=int, default=15)
    parser.add_argument("--include-past", action="store_true")
    parser.add_argument("--json", dest="as_json", action="store_true")
    try:
        raise SystemExit(run_async(execute(parser.parse_args())))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

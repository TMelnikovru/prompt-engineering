"""CLI агента мониторинга Telegram: status, scan, test."""

import argparse
import json

from app.config import Settings
from app.db.session import Database
from app.runtime import run as run_async
from app.services.telegram_watcher import (
    WatcherError,
    analyze_sample_messages,
    get_watcher_status,
    scan_telegram_watcher,
)
from app.services.wiki_study import load_persisted_profiles


async def execute(command: str, text: str | None = None, chat_name: str = "Учебный чат") -> int:
    settings = Settings()
    load_persisted_profiles(settings)
    database = Database(settings) if settings.database_url else None
    try:
        if command == "status":
            print(json.dumps(get_watcher_status(settings), ensure_ascii=False, indent=2))
            return 0
        if command == "scan":
            result = await scan_telegram_watcher(database, settings)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if command == "test":
            if not text:
                print(json.dumps({"error": "pass --text"}, ensure_ascii=False))
                return 2
            result = await analyze_sample_messages(
                database, settings, [{"chat_name": chat_name, "text": text}]
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        return 2
    except WatcherError as exc:
        print(json.dumps({"error": exc.code, "message": exc.message}, ensure_ascii=False))
        return 2
    finally:
        if database is not None:
            await database.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("status", "scan", "test"))
    parser.add_argument("--text", default=None, help="Текст сообщения для команды test")
    parser.add_argument("--chat", default="Учебный чат", help="Название чата для команды test")
    args = parser.parse_args()
    raise SystemExit(run_async(execute(args.command, text=args.text, chat_name=args.chat)))


if __name__ == "__main__":
    main()

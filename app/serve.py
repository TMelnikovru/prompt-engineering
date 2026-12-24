"""Локальный запуск сайта на Windows с совместимым с psycopg циклом событий.

`python -m app.serve [--port 8000] [--owner]`. В Docker и на Linux используйте uvicorn напрямую.
"""

import argparse
import os
import sys
from pathlib import Path

import uvicorn

from app.runtime import run


def _attach_background_logs() -> None:
    """В pythonw.exe stdout/stderr равны None — перенаправляем их в .local_data/server.log."""
    data_dir = Path(".local_data")
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "server.pid").write_text(str(os.getpid()), encoding="ascii")
    if sys.stdout is None or sys.stderr is None:
        log_file = (data_dir / "server.log").open("a", encoding="utf-8")
        if sys.stdout is None:
            sys.stdout = log_file
        if sys.stderr is None:
            sys.stderr = log_file


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument(
        "--owner",
        action="store_true",
        help="открыть личные источники тому, кто заходит с этого же компьютера",
    )
    args = parser.parse_args()
    if args.owner:
        os.environ.setdefault("HSE_LOCAL_OWNER", "true")
    _attach_background_logs()
    server = uvicorn.Server(
        uvicorn.Config("app.main:app", host=args.host, port=args.port, use_colors=False)
    )
    run(server.serve())


if __name__ == "__main__":
    main()

"""Единственный источник текущего времени приложения: тесты подменяют его целиком."""

from datetime import UTC, datetime, tzinfo


def now(zone: tzinfo = UTC) -> datetime:
    return datetime.now(zone)

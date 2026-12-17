"""Подключение к SQLite и служебные функции."""
from __future__ import annotations

import sqlite3
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = ROOT / "db" / "schema.sql"
REPORTS_DIR = ROOT / "reports"
DEFAULT_DB_PATH = ROOT / "data" / "expim.sqlite3"


def connect(db_path: str | Path) -> sqlite3.Connection:
    # isolation_level=None — транзакциями управляем сами (класс Tx).
    # check_same_thread=False — FastAPI может открыть и закрыть соединение в разных потоках
    # пула; одно соединение живёт ровно один запрос и между запросами не делится.
    conn = sqlite3.connect(str(db_path), isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))


def load_sql(name: str) -> str:
    return (REPORTS_DIR / name).read_text(encoding="utf-8")


def to_kop(rub: Decimal | float | str | int) -> int:
    """Рубли → копейки без ошибок float."""
    return int((Decimal(str(rub)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def to_rub(kop: int | None) -> float:
    return round((kop or 0) / 100, 2)


class Tx:
    """Транзакция: BEGIN IMMEDIATE … COMMIT, при исключении ROLLBACK."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def __enter__(self) -> sqlite3.Connection:
        self.conn.execute("BEGIN IMMEDIATE")
        return self.conn

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.conn.execute("ROLLBACK" if exc_type else "COMMIT")
        return False

"""Наполнение БД данными задания: справочник, поступления, ответы API Ozon и WB.

Запуск отдельно: py -m app.seed  (пересоздаёт data/expim.sqlite3)
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from .connectors import load_purchases, sync_marketplace
from .db import DEFAULT_DB_PATH, ROOT, Tx, connect, init_schema
from .ledger import load_catalog


def _read(rel: str) -> dict:
    return json.loads((ROOT / rel).read_text(encoding="utf-8"))


def seed(conn: sqlite3.Connection) -> None:
    with Tx(conn):
        load_catalog(conn, _read("data/catalog.json"))
        load_purchases(conn, _read("data/purchases.json"))
        sync_marketplace(conn, "ozon", _read("mock_api/ozon.json"))
        sync_marketplace(conn, "wb", _read("mock_api/wb.json"))


def reset_database(db_path: str | Path) -> None:
    """Удаляет все данные и загружает заново данные задания."""
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = connect(db_path)
    try:
        conn.executescript(
            "PRAGMA foreign_keys = OFF;"
            "DROP TABLE IF EXISTS fifo_allocations; DROP TABLE IF EXISTS expenses;"
            "DROP TABLE IF EXISTS returns; DROP TABLE IF EXISTS sales; DROP TABLE IF EXISTS purchases;"
            "DROP TABLE IF EXISTS sync_runs; DROP TABLE IF EXISTS raw_events;"
            "DROP TABLE IF EXISTS marketplace_offers; DROP TABLE IF EXISTS products;"
            "DROP TABLE IF EXISTS marketplaces; PRAGMA foreign_keys = ON;"
        )
        init_schema(conn)
        seed(conn)
    finally:
        conn.close()


def ensure_database(db_path: str | Path) -> None:
    """Создаёт и наполняет БД, если её ещё нет."""
    if not Path(db_path).exists():
        reset_database(db_path)


if __name__ == "__main__":
    reset_database(DEFAULT_DB_PATH)
    print(f"БД создана: {DEFAULT_DB_PATH}")

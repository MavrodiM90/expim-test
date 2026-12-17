"""Ядро учёта: справочники, ввод операций и пересчёт FIFO."""
from __future__ import annotations

import sqlite3

from .fifo import Lot, SaleLine, allocate_fifo


def marketplace_id(conn: sqlite3.Connection, code: str) -> int:
    row = conn.execute("SELECT id FROM marketplaces WHERE code = ?", (code,)).fetchone()
    if row is None:
        raise LookupError(f"Неизвестная площадка: {code}")
    return row["id"]


def product_exists(conn: sqlite3.Connection, product_id: int) -> bool:
    return conn.execute("SELECT 1 FROM products WHERE id = ?", (product_id,)).fetchone() is not None


def load_catalog(conn: sqlite3.Connection, catalog: dict) -> None:
    """Справочник площадок, товаров и их карточек на площадках (идемпотентно)."""
    for m in catalog["marketplaces"]:
        conn.execute(
            "INSERT INTO marketplaces (code, name) VALUES (?, ?) "
            "ON CONFLICT(code) DO UPDATE SET name = excluded.name",
            (m["code"], m["name"]),
        )
    for p in catalog["products"]:
        conn.execute(
            "INSERT INTO products (sku, name) VALUES (?, ?) "
            "ON CONFLICT(sku) DO UPDATE SET name = excluded.name",
            (p["sku"], p["name"]),
        )
    for o in catalog["offers"]:
        conn.execute(
            """INSERT INTO marketplace_offers (product_id, marketplace_id, external_sku)
               VALUES ((SELECT id FROM products WHERE sku = ?), ?, ?)
               ON CONFLICT(marketplace_id, external_sku) DO UPDATE SET product_id = excluded.product_id""",
            (o["sku"], marketplace_id(conn, o["marketplace"]), str(o["external_sku"])),
        )


def recompute_product(conn: sqlite3.Connection, product_id: int) -> None:
    """Пересчитывает FIFO товара с нуля. Если продаж больше остатка — InsufficientStockError,
    и вызывающий код откатывает транзакцию целиком."""
    lots = [
        Lot(r["id"], r["purchase_date"], r["qty"], r["unit_cost_kop"])
        for r in conn.execute(
            "SELECT id, purchase_date, qty, unit_cost_kop FROM purchases WHERE product_id = ?",
            (product_id,),
        )
    ]
    sales = [
        SaleLine(r["id"], r["sale_date"], r["qty"])
        for r in conn.execute(
            "SELECT id, sale_date, qty FROM sales WHERE product_id = ?", (product_id,)
        )
    ]
    result = allocate_fifo(lots, sales)
    conn.execute(
        "DELETE FROM fifo_allocations WHERE sale_id IN (SELECT id FROM sales WHERE product_id = ?)",
        (product_id,),
    )
    conn.executemany(
        "INSERT INTO fifo_allocations (sale_id, purchase_id, qty, unit_cost_kop, cost_kop) "
        "VALUES (?, ?, ?, ?, ?)",
        [(a.sale_id, a.purchase_id, a.qty, a.unit_cost, a.cost) for a in result.allocations],
    )


def recompute_all(conn: sqlite3.Connection) -> None:
    for row in conn.execute("SELECT id FROM products").fetchall():
        recompute_product(conn, row["id"])


def add_purchase(conn: sqlite3.Connection, *, product_id: int, date: str, qty: int,
                 unit_cost_kop: int, source: str = "manual", external_id: str | None = None) -> int:
    """Новое поступление. Вызывать внутри транзакции: пересчёт затрагивает и прошлые продажи,
    если партия задним числом."""
    if not product_exists(conn, product_id):
        raise LookupError(f"Товар #{product_id} не найден")
    cur = conn.execute(
        """INSERT INTO purchases (product_id, purchase_date, qty, unit_cost_kop, source, external_id)
           VALUES (?, ?, ?, ?, ?, ?)
           ON CONFLICT(source, external_id) DO UPDATE SET
               product_id = excluded.product_id, purchase_date = excluded.purchase_date,
               qty = excluded.qty, unit_cost_kop = excluded.unit_cost_kop
           RETURNING id""",
        (product_id, date, qty, unit_cost_kop, source, external_id),
    )
    new_id = cur.fetchone()["id"]
    recompute_product(conn, product_id)
    return new_id


def add_sale(conn: sqlite3.Connection, *, marketplace: str, product_id: int, date: str, qty: int,
             unit_price_kop: int, expenses_kop: dict[str, int] | None = None) -> int:
    """Новая продажа вручную с расходами по ней. Вызывать внутри транзакции."""
    if not product_exists(conn, product_id):
        raise LookupError(f"Товар #{product_id} не найден")
    mp_id = marketplace_id(conn, marketplace)
    sale_id = conn.execute(
        "INSERT INTO sales (marketplace_id, product_id, sale_date, qty, unit_price_kop) "
        "VALUES (?, ?, ?, ?, ?) RETURNING id",
        (mp_id, product_id, date, qty, unit_price_kop),
    ).fetchone()["id"]
    for exp_type, amount in (expenses_kop or {}).items():
        if amount:
            conn.execute(
                "INSERT INTO expenses (marketplace_id, product_id, sale_id, expense_date, type, amount_kop) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (mp_id, product_id, sale_id, date, exp_type, amount),
            )
    recompute_product(conn, product_id)
    return sale_id

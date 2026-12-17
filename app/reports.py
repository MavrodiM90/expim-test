"""Отчёты. Основа — SQL из папки reports/, здесь только агрегация и перевод в рубли."""
from __future__ import annotations

import sqlite3

from .db import load_sql, to_rub

MIN_DATE, MAX_DATE = "0001-01-01", "9999-12-31"
EXPENSE_TYPES = ("commission", "logistics", "ads", "other")
MONEY_FIELDS = ("revenue", "cogs", "commission", "logistics", "ads", "other", "expenses", "profit")


def _period(date_from: str | None, date_to: str | None) -> dict:
    return {"date_from": date_from or MIN_DATE, "date_to": date_to or MAX_DATE}


def _margin(profit_kop: int, revenue_kop: int) -> float | None:
    return round(profit_kop / revenue_kop * 100, 1) if revenue_kop else None


def pnl_rows(conn: sqlite3.Connection, date_from=None, date_to=None) -> list[dict]:
    """Строки reports/pnl_by_product.sql (товар × площадка), суммы в копейках."""
    return [dict(r) for r in conn.execute(load_sql("pnl_by_product.sql"), _period(date_from, date_to))]


def _aggregate(rows: list[dict], keys: tuple[str, ...]) -> list[dict]:
    groups: dict[tuple, dict] = {}
    for r in rows:
        k = tuple(r[key] for key in keys)
        g = groups.setdefault(k, {**{key: r[key] for key in keys}, "qty": 0,
                                  **{f"{f}_kop": 0 for f in MONEY_FIELDS}})
        g["qty"] += r["qty"]
        for f in MONEY_FIELDS:
            g[f"{f}_kop"] += r[f"{f}_kop"]
    return list(groups.values())


def _to_public(row: dict) -> dict:
    out = {k: v for k, v in row.items() if not k.endswith("_kop")}
    for f in MONEY_FIELDS:
        if f"{f}_kop" in row:
            out[f] = to_rub(row[f"{f}_kop"])
    if "revenue_kop" in row:
        out["margin_pct"] = _margin(row["profit_kop"], row["revenue_kop"])
    return out


def stock_lots(conn: sqlite3.Connection, on_date: str | None = None) -> list[dict]:
    rows = conn.execute(load_sql("stock_by_lot.sql"), {"on_date": on_date or MAX_DATE})
    out = []
    for r in rows:
        r = dict(r)
        if r["qty_left"] > 0:
            r["value_kop"] = r["qty_left"] * r["unit_cost_kop"]
            out.append(r)
    return out


def stock(conn: sqlite3.Connection, on_date: str | None = None) -> dict:
    lots = stock_lots(conn, on_date)
    by_product: dict[int, dict] = {}
    for lot in lots:
        p = by_product.setdefault(lot["product_id"], {
            "product_id": lot["product_id"], "sku": lot["sku"], "product_name": lot["product_name"],
            "qty": 0, "value_kop": 0, "lots": []})
        p["qty"] += lot["qty_left"]
        p["value_kop"] += lot["value_kop"]
        p["lots"].append({"purchase_id": lot["purchase_id"], "purchase_date": lot["purchase_date"],
                          "qty_left": lot["qty_left"], "unit_cost": to_rub(lot["unit_cost_kop"]),
                          "value": to_rub(lot["value_kop"])})
    products = [{**{k: v for k, v in p.items() if k != "value_kop"}, "value": to_rub(p["value_kop"])}
                for p in by_product.values()]
    return {"on_date": on_date, "products": products,
            "total_qty": sum(p["qty"] for p in by_product.values()),
            "total_value": to_rub(sum(p["value_kop"] for p in by_product.values()))}


def summary(conn: sqlite3.Connection, date_from=None, date_to=None) -> dict:
    rows = pnl_rows(conn, date_from, date_to)
    total = {f"{f}_kop": sum(r[f"{f}_kop"] for r in rows) for f in MONEY_FIELDS}
    by_mp = _aggregate(rows, ("marketplace", "marketplace_name"))
    sales_count = conn.execute(
        "SELECT COUNT(*) FROM sales WHERE sale_date BETWEEN :date_from AND :date_to",
        _period(date_from, date_to),
    ).fetchone()[0]
    return {
        "period": {"from": date_from, "to": date_to},
        "revenue": to_rub(total["revenue_kop"]),
        "cogs": to_rub(total["cogs_kop"]),
        "expenses": to_rub(total["expenses_kop"]),
        "profit": to_rub(total["profit_kop"]),
        "margin_pct": _margin(total["profit_kop"], total["revenue_kop"]),
        "stock_value": stock(conn, date_to)["total_value"],
        "sales_count": sales_count,
        "expense_structure": [
            {"marketplace": m["marketplace"], "marketplace_name": m["marketplace_name"],
             **{t: to_rub(m[f"{t}_kop"]) for t in EXPENSE_TYPES}}
            for m in sorted(by_mp, key=lambda m: m["marketplace"], reverse=True)
        ],
    }


def by_product(conn, date_from=None, date_to=None) -> list[dict]:
    rows = _aggregate(pnl_rows(conn, date_from, date_to), ("product_id", "sku", "product_name"))
    return [_to_public(r) for r in sorted(rows, key=lambda r: -r["profit_kop"])]


def by_marketplace(conn, date_from=None, date_to=None) -> list[dict]:
    rows = _aggregate(pnl_rows(conn, date_from, date_to), ("marketplace", "marketplace_name"))
    return [_to_public(r) for r in sorted(rows, key=lambda r: -r["profit_kop"])]


def by_product_marketplace(conn, date_from=None, date_to=None) -> list[dict]:
    return [_to_public(r) for r in pnl_rows(conn, date_from, date_to)]


SALES_SQL = """
SELECT s.id, s.sale_date, m.code AS marketplace, m.name AS marketplace_name,
       p.id AS product_id, p.sku, p.name AS product_name, s.qty, s.unit_price_kop,
       s.qty * s.unit_price_kop AS revenue_kop,
       COALESCE((SELECT SUM(cost_kop) FROM fifo_allocations a WHERE a.sale_id = s.id), 0) AS cogs_kop,
       COALESCE((SELECT SUM(amount_kop) FROM expenses e WHERE e.sale_id = s.id), 0) AS expenses_kop,
       CASE WHEN s.external_id IS NULL THEN 'manual' ELSE 'api' END AS source
  FROM sales s
  JOIN products p ON p.id = s.product_id
  JOIN marketplaces m ON m.id = s.marketplace_id
 WHERE s.sale_date BETWEEN :date_from AND :date_to
 ORDER BY s.sale_date, s.id
"""


def sales_list(conn, date_from=None, date_to=None) -> list[dict]:
    out = []
    for r in conn.execute(SALES_SQL, _period(date_from, date_to)):
        r = dict(r)
        r["profit_kop"] = r["revenue_kop"] - r["cogs_kop"] - r["expenses_kop"]
        pub = _to_public(r)
        pub["unit_price"] = to_rub(r["unit_price_kop"])
        pub.pop("unit_price_kop", None)
        out.append(pub)
    return out


def purchases_list(conn, date_from=None, date_to=None) -> list[dict]:
    rows = conn.execute(
        """SELECT pu.id, pu.purchase_date, p.id AS product_id, p.sku, p.name AS product_name,
                  pu.qty, pu.unit_cost_kop, pu.source,
                  pu.qty - COALESCE((SELECT SUM(qty) FROM fifo_allocations a WHERE a.purchase_id = pu.id), 0)
                    AS qty_left
             FROM purchases pu JOIN products p ON p.id = pu.product_id
            WHERE pu.purchase_date BETWEEN :date_from AND :date_to
            ORDER BY pu.purchase_date, pu.id""",
        _period(date_from, date_to),
    )
    return [{**{k: r[k] for k in r.keys() if k != "unit_cost_kop"},
             "unit_cost": to_rub(r["unit_cost_kop"]),
             "total": to_rub(r["qty"] * r["unit_cost_kop"])} for r in rows]


def sale_breakdown(conn, sale_id: int) -> dict | None:
    """Детализация продажи: выручка, какие партии списаны по FIFO, какие расходы."""
    sale = conn.execute(
        "SELECT * FROM (" + SALES_SQL.replace("ORDER BY s.sale_date, s.id", "") + ") WHERE id = :id",
        {**_period(None, None), "id": sale_id},
    ).fetchone()
    if sale is None:
        return None
    sale = dict(sale)
    allocations = [
        {"purchase_id": a["purchase_id"], "purchase_date": a["purchase_date"], "qty": a["qty"],
         "unit_cost": to_rub(a["unit_cost_kop"]), "cost": to_rub(a["cost_kop"])}
        for a in conn.execute(
            """SELECT a.purchase_id, pu.purchase_date, a.qty, a.unit_cost_kop, a.cost_kop
                 FROM fifo_allocations a JOIN purchases pu ON pu.id = a.purchase_id
                WHERE a.sale_id = ? ORDER BY pu.purchase_date, pu.id""", (sale_id,))
    ]
    expenses = [
        {"type": e["type"], "date": e["expense_date"], "amount": to_rub(e["amount_kop"]),
         "external_id": e["external_id"]}
        for e in conn.execute(
            "SELECT type, expense_date, amount_kop, external_id FROM expenses WHERE sale_id = ? ORDER BY id",
            (sale_id,))
    ]
    profit_kop = sale["revenue_kop"] - sale["cogs_kop"] - sale["expenses_kop"]
    return {
        "sale": {"id": sale["id"], "date": sale["sale_date"], "marketplace": sale["marketplace"],
                 "marketplace_name": sale["marketplace_name"], "product_id": sale["product_id"],
                 "sku": sale["sku"], "product_name": sale["product_name"], "qty": sale["qty"],
                 "unit_price": to_rub(sale["unit_price_kop"]), "source": sale["source"]},
        "revenue": to_rub(sale["revenue_kop"]),
        "cogs": to_rub(sale["cogs_kop"]),
        "fifo_allocations": allocations,
        "expenses": expenses,
        "expenses_total": to_rub(sale["expenses_kop"]),
        "profit": to_rub(profit_kop),
        "margin_pct": _margin(profit_kop, sale["revenue_kop"]),
    }

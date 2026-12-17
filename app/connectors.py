"""Коннекторы площадок: ответ API → сырой слой raw_events → нормализация в ядро.

У каждой площадки свой формат. Коннектор знает только его и приводит данные к общим
таблицам sales и expenses. Ядро и отчёты о площадках не знают ничего, кроме marketplace_id.
Новая площадка (например, Яндекс Маркет) = новый коннектор, ядро не меняется.

Загрузка идемпотентна: повторный ответ с теми же операциями ничего не дублирует
(upsert по (marketplace, external_id)), а изменённая задним числом запись обновляется,
и FIFO затронутых товаров пересчитывается с нуля.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .db import to_kop
from .ledger import marketplace_id, recompute_product

OZON_EXPENSE_TYPES = {
    "SaleCommission": "commission",
    "MarketplaceServiceItemDirectFlowLogistic": "logistics",
    "MarketplaceServiceItemReturnFlowLogistic": "logistics",
    "OperationPromotion": "ads",
}


class UnmappedOfferError(LookupError):
    """Товар площадки не сопоставлен с нашим SKU — такие операции нельзя молча терять."""


@dataclass
class SyncStats:
    received: int = 0
    inserted: int = 0
    changed: int = 0
    unchanged: int = 0
    products: set[int] = field(default_factory=set)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _store_raw(conn: sqlite3.Connection, mp_id: int, endpoint: str, external_id: str,
               record: dict, stats: SyncStats) -> None:
    payload = json.dumps(record, ensure_ascii=False, sort_keys=True)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    stats.received += 1
    row = conn.execute(
        "SELECT payload_hash FROM raw_events WHERE marketplace_id = ? AND endpoint = ? AND external_id = ?",
        (mp_id, endpoint, external_id),
    ).fetchone()
    now = _now()
    if row is None:
        conn.execute(
            "INSERT INTO raw_events (marketplace_id, endpoint, external_id, payload, payload_hash, "
            "first_seen_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (mp_id, endpoint, external_id, payload, digest, now, now),
        )
        stats.inserted += 1
    elif row["payload_hash"] != digest:
        conn.execute(
            "UPDATE raw_events SET payload = ?, payload_hash = ?, updated_at = ? "
            "WHERE marketplace_id = ? AND endpoint = ? AND external_id = ?",
            (payload, digest, now, mp_id, endpoint, external_id),
        )
        stats.changed += 1
    else:
        stats.unchanged += 1


def _product_by_offer(conn: sqlite3.Connection, mp_id: int, external_sku: str) -> int:
    row = conn.execute(
        "SELECT product_id FROM marketplace_offers WHERE marketplace_id = ? AND external_sku = ?",
        (mp_id, str(external_sku)),
    ).fetchone()
    if row is None:
        raise UnmappedOfferError(f"Карточка {external_sku} не сопоставлена с товаром компании")
    return row["product_id"]


def _upsert_sale(conn, mp_id, product_id, date, qty, unit_price_kop, external_id) -> int:
    return conn.execute(
        """INSERT INTO sales (marketplace_id, product_id, sale_date, qty, unit_price_kop, external_id)
           VALUES (?, ?, ?, ?, ?, ?)
           ON CONFLICT(marketplace_id, external_id) DO UPDATE SET
               product_id = excluded.product_id, sale_date = excluded.sale_date,
               qty = excluded.qty, unit_price_kop = excluded.unit_price_kop
           RETURNING id""",
        (mp_id, product_id, date, qty, unit_price_kop, external_id),
    ).fetchone()["id"]


def _upsert_expense(conn, mp_id, product_id, sale_id, date, exp_type, amount_kop, external_id) -> None:
    conn.execute(
        """INSERT INTO expenses (marketplace_id, product_id, sale_id, expense_date, type, amount_kop, external_id)
           VALUES (?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(marketplace_id, external_id) DO UPDATE SET
               product_id = excluded.product_id, sale_id = excluded.sale_id,
               expense_date = excluded.expense_date, type = excluded.type,
               amount_kop = excluded.amount_kop""",
        (mp_id, product_id, sale_id, date, exp_type, amount_kop, external_id),
    )


def _sale_id_by_external(conn, mp_id, external_id) -> int | None:
    row = conn.execute(
        "SELECT id FROM sales WHERE marketplace_id = ? AND external_id = ?", (mp_id, external_id)
    ).fetchone()
    return row["id"] if row else None


def _normalize_ozon(conn: sqlite3.Connection, mp_id: int, data: dict, stats: SyncStats) -> None:
    for posting in data["postings"]["result"]:
        date = posting["in_process_at"][:10]
        for item in posting["products"]:
            ext_id = f'{posting["posting_number"]}:{item["offer_id"]}'
            _store_raw(conn, mp_id, "postings", ext_id, {**posting, "products": [item]}, stats)
            product_id = _product_by_offer(conn, mp_id, item["offer_id"])
            _upsert_sale(conn, mp_id, product_id, date, int(item["quantity"]),
                         to_kop(item["price"]), ext_id)
            stats.products.add(product_id)

    for op in data["transactions"]["result"]["operations"]:
        ext_id = str(op["operation_id"])
        _store_raw(conn, mp_id, "transactions", ext_id, op, stats)
        product_id = _product_by_offer(conn, mp_id, op["offer_id"])
        sale_id = _sale_id_by_external(conn, mp_id, f'{op["posting_number"]}:{op["offer_id"]}')
        exp_type = OZON_EXPENSE_TYPES.get(op["operation_type"], "other")
        _upsert_expense(conn, mp_id, product_id, sale_id, op["operation_date"], exp_type,
                        abs(to_kop(op["amount"])), f"tx:{ext_id}")
        stats.products.add(product_id)


def _normalize_wb(conn: sqlite3.Connection, mp_id: int, data: dict, stats: SyncStats) -> None:
    for row in data["report_detail"]:
        ext_id = str(row["rrd_id"])
        _store_raw(conn, mp_id, "report_detail", ext_id, row, stats)
        if row["doc_type_name"] != "Продажа":
            continue  # возвраты в прототипе не обрабатываются (см. README)
        product_id = _product_by_offer(conn, mp_id, row["nm_id"])
        date = row["sale_dt"][:10]
        qty = int(row["quantity"])
        # retail_price_withdisc_rub — цена единицы с учётом скидки
        sale_id = _upsert_sale(conn, mp_id, product_id, date, qty,
                               to_kop(row["retail_price_withdisc_rub"]), row["srid"])
        _upsert_expense(conn, mp_id, product_id, sale_id, date, "commission",
                        to_kop(row["ppvz_sales_commission"]), f"rrd:{ext_id}:commission")
        _upsert_expense(conn, mp_id, product_id, sale_id, date, "logistics",
                        to_kop(row["delivery_rub"]), f"rrd:{ext_id}:logistics")
        stats.products.add(product_id)

    for adv in data.get("adv_costs", []):
        ext_id = str(adv["adv_id"])
        _store_raw(conn, mp_id, "adv_costs", ext_id, adv, stats)
        product_id = _product_by_offer(conn, mp_id, adv["nm_id"])
        sale_id = _sale_id_by_external(conn, mp_id, adv["srid"])
        _upsert_expense(conn, mp_id, product_id, sale_id, adv["upd_time"][:10], "ads",
                        to_kop(adv["upd_sum"]), f"adv:{ext_id}")
        stats.products.add(product_id)


NORMALIZERS = {"ozon": _normalize_ozon, "wb": _normalize_wb}


def sync_marketplace(conn: sqlite3.Connection, code: str, data: dict) -> SyncStats:
    """Загрузка одного ответа API площадки. Вызывать внутри транзакции."""
    mp_id = marketplace_id(conn, code)
    run_id = conn.execute(
        "INSERT INTO sync_runs (marketplace_id, started_at) VALUES (?, ?) RETURNING id", (mp_id, _now())
    ).fetchone()["id"]
    stats = SyncStats()
    NORMALIZERS[code](conn, mp_id, data, stats)
    for product_id in stats.products:
        recompute_product(conn, product_id)
    conn.execute(
        "UPDATE sync_runs SET finished_at = ?, received = ?, inserted = ?, changed = ?, unchanged = ?, "
        "status = 'ok' WHERE id = ?",
        (_now(), stats.received, stats.inserted, stats.changed, stats.unchanged, run_id),
    )
    return stats


def load_purchases(conn: sqlite3.Connection, data: dict) -> None:
    """Поступления из учётной системы компании (идемпотентно по номеру документа)."""
    from .ledger import add_purchase

    for doc in data["documents"]:
        product = conn.execute("SELECT id FROM products WHERE sku = ?", (doc["sku"],)).fetchone()
        if product is None:
            raise LookupError(f"Неизвестный SKU в поступлении {doc['doc_id']}: {doc['sku']}")
        add_purchase(conn, product_id=product["id"], date=doc["date"], qty=int(doc["qty"]),
                     unit_cost_kop=to_kop(doc["unit_cost"]), source="erp", external_id=doc["doc_id"])

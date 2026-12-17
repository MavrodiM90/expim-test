"""Тесты ключевой бизнес-логики на эталоне, посчитанном вручную по данным задания.

Эталон:
  себестоимость: Ozon А = 1×800 + 1×1000 = 1800; WB А = 1×1000 = 1000; Ozon Б = 2×600 = 1200; итого 4000
  выручка 6900, расходы 1290, прибыль 1610, маржа 23,3 %
  прибыль по строкам: Ozon А 650, WB А 200, Ozon Б 760
  остатки: А 1 шт. на 1000, Б 3 шт. на 1800, всего 2800
"""
import pytest

from app.fifo import InsufficientStockError, Lot, SaleLine, allocate_fifo


def _ids(client):
    products = {p["sku"]: p["id"] for p in client.get("/api/products").json()}
    return products["SKU-A"], products["SKU-B"]


def test_fifo_allocation_and_stock_match_reference(client):
    # 1) Чистая функция FIFO на данных товара А
    lots = [Lot(1, "2026-12-01", 1, 800_00), Lot(2, "2026-12-03", 3, 1000_00)]
    sales = [SaleLine(10, "2026-12-05", 2), SaleLine(11, "2026-12-06", 1)]
    result = allocate_fifo(lots, sales)
    by_sale = {}
    for a in result.allocations:
        by_sale[a.sale_id] = by_sale.get(a.sale_id, 0) + a.cost
    assert by_sale == {10: 1800_00, 11: 1000_00}
    assert [(a.purchase_id, a.qty) for a in result.allocations if a.sale_id == 10] == [(1, 1), (2, 1)]
    assert result.remaining == {1: 0, 2: 1}

    # 2) То же через загрузку из «API» площадок и БД
    sales_api = {(s["marketplace"], s["sku"]): s for s in client.get("/api/sales").json()}
    assert sales_api[("ozon", "SKU-A")]["cogs"] == 1800
    assert sales_api[("wb", "SKU-A")]["cogs"] == 1000
    assert sales_api[("ozon", "SKU-B")]["cogs"] == 1200

    breakdown = client.get(f'/api/sales/{sales_api[("ozon", "SKU-A")]["id"]}/breakdown').json()
    assert [(a["purchase_date"], a["qty"], a["unit_cost"]) for a in breakdown["fifo_allocations"]] == [
        ("2026-12-01", 1, 800), ("2026-12-03", 1, 1000)]

    stock = client.get("/api/stock").json()
    per_product = {p["sku"]: (p["qty"], p["value"]) for p in stock["products"]}
    assert per_product == {"SKU-A": (1, 1000), "SKU-B": (3, 1800)}
    assert stock["total_value"] == 2800


def test_pnl_matches_reference_and_reload_is_idempotent(client):
    s = client.get("/api/summary").json()
    assert (s["revenue"], s["cogs"], s["expenses"], s["profit"]) == (6900, 4000, 1290, 1610)
    assert s["margin_pct"] == 23.3
    assert s["stock_value"] == 2800

    rows = {(r["marketplace"], r["sku"]): r["profit"] for r in client.get("/api/pnl").json()}
    assert rows == {("ozon", "SKU-A"): 650, ("wb", "SKU-A"): 200, ("ozon", "SKU-B"): 760}

    by_mp = {r["marketplace"]: r["profit"] for r in client.get("/api/by-marketplace").json()}
    assert by_mp == {"ozon": 1410, "wb": 200}

    # фильтр периода: только 05–06.12 → две продажи товара А
    period = client.get("/api/summary", params={"from": "2026-12-05", "to": "2026-12-06"}).json()
    assert (period["revenue"], period["cogs"], period["expenses"], period["profit"]) == (4500, 2800, 850, 850)

    # повторная загрузка тех же ответов API не дублирует операции
    import json

    from app.connectors import sync_marketplace
    from app.db import ROOT, Tx, connect

    conn = connect(client.app.state.db_path)
    with Tx(conn):
        stats = sync_marketplace(conn, "ozon", json.loads((ROOT / "mock_api/ozon.json").read_text("utf-8")))
    conn.close()
    assert stats.inserted == 0 and stats.unchanged == stats.received
    again = client.get("/api/summary").json()
    assert (again["revenue"], again["profit"]) == (6900, 1610)


def test_new_operations_recalculate_and_oversell_is_rejected(client):
    product_a, product_b = _ids(client)

    # новая продажа WB Б 08.12: 1 шт. по 1200 списывается из партии Б по 600
    r = client.post("/api/sales", json={"date": "2026-12-08", "marketplace": "wb", "product_id": product_b,
                                        "qty": 1, "unit_price": "1200", "commission": "120"})
    assert r.status_code == 201, r.text
    bd = r.json()["breakdown"]
    assert bd["cogs"] == 600 and bd["fifo_allocations"][0]["purchase_date"] == "2026-12-04"
    assert bd["profit"] == 480

    stock = {p["sku"]: (p["qty"], p["value"]) for p in client.get("/api/stock").json()["products"]}
    assert stock["SKU-B"] == (2, 1200)
    s = client.get("/api/summary").json()
    assert (s["revenue"], s["cogs"], s["profit"], s["stock_value"]) == (8100, 4600, 2090, 2200)

    # продажа сверх остатка → 409, в БД ничего не меняется (транзакция откатывается)
    r = client.post("/api/sales", json={"date": "2026-12-09", "marketplace": "ozon", "product_id": product_a,
                                        "qty": 5, "unit_price": "1500"})
    assert r.status_code == 409
    assert "Недостаточно остатка" in r.json()["detail"]
    assert client.get("/api/summary").json() == s

    # продажа задним числом раньше поступления тоже не проходит: 02.12 на складе только 1 шт. А
    r = client.post("/api/sales", json={"date": "2026-12-02", "marketplace": "wb", "product_id": product_a,
                                        "qty": 2, "unit_price": "1500"})
    assert r.status_code == 409

    # поступление задним числом 02.12 (1 шт. А по 900) пересчитывает уже прошедшие продажи
    r = client.post("/api/purchases", json={"date": "2026-12-02", "product_id": product_a,
                                            "qty": 1, "unit_cost": "900"})
    assert r.status_code == 201
    cogs = {(x["marketplace"], x["sku"]): x["cogs"] for x in client.get("/api/sales").json()}
    assert cogs[("ozon", "SKU-A")] == 800 + 900
    assert cogs[("wb", "SKU-A")] == 1000

    # невалидный ввод отклоняется
    assert client.post("/api/sales", json={"date": "2026-12-10", "marketplace": "ozon", "product_id": product_a,
                                           "qty": 0, "unit_price": "100"}).status_code == 422

    with pytest.raises(InsufficientStockError):
        allocate_fifo([Lot(1, "2026-12-01", 1, 100)], [SaleLine(1, "2026-12-02", 2)])

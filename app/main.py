"""HTTP API и раздача страницы дашборда.

Запуск: py -m uvicorn app.main:app --host 127.0.0.1 --port 8000
"""
from __future__ import annotations

import os
from datetime import date as Date
from decimal import Decimal
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import reports
from .db import DEFAULT_DB_PATH, Tx, connect, to_kop
from .fifo import InsufficientStockError
from .ledger import add_purchase, add_sale
from .seed import ensure_database, reset_database

STATIC_DIR = Path(__file__).parent / "static"
Money = Decimal  # рубли, до копеек

DATE_MIN, DATE_MAX = Date(2000, 1, 1), Date(2100, 12, 31)


def _check_date(v: Date) -> Date:
    if not (DATE_MIN <= v <= DATE_MAX):
        raise ValueError("дата вне допустимого диапазона 2000–2100")
    return v


class PurchaseIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    date: Date
    product_id: int = Field(gt=0)
    qty: int = Field(gt=0, le=1_000_000)
    unit_cost: Money = Field(ge=0, le=100_000_000, max_digits=12, decimal_places=2)

    _date = field_validator("date")(_check_date)


class SaleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    date: Date
    marketplace: Literal["ozon", "wb"]
    product_id: int = Field(gt=0)
    qty: int = Field(gt=0, le=1_000_000)
    unit_price: Money = Field(ge=0, le=100_000_000, max_digits=12, decimal_places=2)
    commission: Money = Field(default=Decimal(0), ge=0, le=100_000_000, max_digits=12, decimal_places=2)
    logistics: Money = Field(default=Decimal(0), ge=0, le=100_000_000, max_digits=12, decimal_places=2)
    ads: Money = Field(default=Decimal(0), ge=0, le=100_000_000, max_digits=12, decimal_places=2)

    _date = field_validator("date")(_check_date)


def create_app(db_path: str | Path | None = None) -> FastAPI:
    db_path = Path(db_path or os.environ.get("EXPIM_DB", DEFAULT_DB_PATH))
    ensure_database(db_path)

    app = FastAPI(title="EXPIM — управленческая аналитика", version="0.1.0")
    app.state.db_path = db_path

    def get_conn(request: Request):
        conn = connect(request.app.state.db_path)
        try:
            yield conn
        finally:
            conn.close()

    def period(date_from: Date | None = Query(None, alias="from"),
               date_to: Date | None = Query(None, alias="to")) -> tuple[str | None, str | None]:
        if date_from and date_to and date_from > date_to:
            raise HTTPException(422, "Начало периода позже конца")
        return (date_from.isoformat() if date_from else None, date_to.isoformat() if date_to else None)

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/api/summary")
    def api_summary(p=Depends(period), conn=Depends(get_conn)):
        return reports.summary(conn, *p)

    @app.get("/api/by-product")
    def api_by_product(p=Depends(period), conn=Depends(get_conn)):
        return reports.by_product(conn, *p)

    @app.get("/api/by-marketplace")
    def api_by_marketplace(p=Depends(period), conn=Depends(get_conn)):
        return reports.by_marketplace(conn, *p)

    @app.get("/api/pnl")
    def api_pnl(p=Depends(period), conn=Depends(get_conn)):
        """Строки отчёта reports/pnl_by_product.sql: товар × площадка."""
        return reports.by_product_marketplace(conn, *p)

    @app.get("/api/stock")
    def api_stock(on: Date | None = Query(None, description="Остатки на дату, по умолчанию — все"),
                  conn=Depends(get_conn)):
        return reports.stock(conn, on.isoformat() if on else None)

    @app.get("/api/products")
    def api_products(conn=Depends(get_conn)):
        return [dict(r) for r in conn.execute("SELECT id, sku, name FROM products ORDER BY sku")]

    @app.get("/api/purchases")
    def api_purchases(p=Depends(period), conn=Depends(get_conn)):
        return reports.purchases_list(conn, *p)

    @app.get("/api/sales")
    def api_sales(p=Depends(period), conn=Depends(get_conn)):
        return reports.sales_list(conn, *p)

    @app.get("/api/sales/{sale_id}/breakdown")
    def api_sale_breakdown(sale_id: int, conn=Depends(get_conn)):
        result = reports.sale_breakdown(conn, sale_id)
        if result is None:
            raise HTTPException(404, "Продажа не найдена")
        return result

    @app.post("/api/purchases", status_code=201)
    def api_add_purchase(body: PurchaseIn, conn=Depends(get_conn)):
        try:
            with Tx(conn):
                new_id = add_purchase(conn, product_id=body.product_id, date=body.date.isoformat(),
                                      qty=body.qty, unit_cost_kop=to_kop(body.unit_cost))
        except LookupError as e:
            raise HTTPException(404, str(e))
        return {"id": new_id, "summary": reports.summary(conn)}

    @app.post("/api/sales", status_code=201)
    def api_add_sale(body: SaleIn, conn=Depends(get_conn)):
        try:
            with Tx(conn):
                new_id = add_sale(
                    conn, marketplace=body.marketplace, product_id=body.product_id,
                    date=body.date.isoformat(), qty=body.qty, unit_price_kop=to_kop(body.unit_price),
                    expenses_kop={"commission": to_kop(body.commission),
                                  "logistics": to_kop(body.logistics), "ads": to_kop(body.ads)},
                )
        except InsufficientStockError as e:
            # транзакция уже откачена: в БД ничего не изменилось
            raise HTTPException(409, str(e))
        except LookupError as e:
            raise HTTPException(404, str(e))
        return {"id": new_id, "breakdown": reports.sale_breakdown(conn, new_id)}

    @app.post("/api/reset")
    def api_reset(request: Request):
        """Вернуть данные к исходным из задания."""
        reset_database(request.app.state.db_path)
        return {"status": "ok"}

    return app


app = create_app()

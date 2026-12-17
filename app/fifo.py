"""Расчёт себестоимости по FIFO — чистая функция без БД и побочных эффектов.

На вход партии и продажи одного товара, на выход — списания (какая партия, сколько штук,
по какой цене) и остатки партий. Расчёт всегда идёт с нуля и детерминирован: одинаковые
данные дают одинаковый результат. Поэтому изменение задним числом обрабатывается простым
пересчётом, а не правкой старых списаний.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Lot:
    """Партия поступления."""
    id: int
    date: str          # YYYY-MM-DD
    qty: int
    unit_cost: int     # копейки


@dataclass(frozen=True)
class SaleLine:
    """Продажа товара."""
    id: int
    date: str
    qty: int


@dataclass(frozen=True)
class Allocation:
    """Списание части партии в продажу."""
    sale_id: int
    purchase_id: int
    qty: int
    unit_cost: int
    cost: int


@dataclass(frozen=True)
class FifoResult:
    allocations: list[Allocation]
    remaining: dict[int, int]   # purchase_id -> сколько штук осталось


class InsufficientStockError(ValueError):
    """На дату продажи товара на складе меньше, чем продано. Тихий минус не допускается."""

    def __init__(self, sale: SaleLine, available: int):
        self.sale = sale
        self.available = available
        y, m, d = sale.date.split("-")
        super().__init__(
            f"Недостаточно остатка на {d}.{m}.{y}: продажа требует {sale.qty} шт., "
            f"а на складе на эту дату {available} шт. Операция не сохранена."
        )


def allocate_fifo(lots: list[Lot], sales: list[SaleLine]) -> FifoResult:
    """Списывает партии в продажи по FIFO.

    Продажа может забирать только партии, поступившие не позже даты продажи.
    Порядок партий и продаж — по (дата, id), поэтому результат не зависит от порядка входа.
    """
    ordered_lots = sorted(lots, key=lambda lot: (lot.date, lot.id))
    ordered_sales = sorted(sales, key=lambda s: (s.date, s.id))
    left = {lot.id: lot.qty for lot in ordered_lots}
    allocations: list[Allocation] = []
    pointer = 0  # первая партия, в которой ещё что-то осталось

    for sale in ordered_sales:
        if sale.qty <= 0:
            raise ValueError(f"Количество в продаже #{sale.id} должно быть больше нуля")
        need = sale.qty
        i = pointer
        while need > 0:
            if i >= len(ordered_lots) or ordered_lots[i].date > sale.date:
                available = sale.qty - need + sum(
                    left[lot.id] for lot in ordered_lots[i:] if lot.date <= sale.date
                )
                raise InsufficientStockError(sale, available)
            lot = ordered_lots[i]
            take = min(need, left[lot.id])
            if take > 0:
                left[lot.id] -= take
                need -= take
                allocations.append(
                    Allocation(sale.id, lot.id, take, lot.unit_cost, take * lot.unit_cost)
                )
            if left[lot.id] == 0:
                i += 1
        while pointer < len(ordered_lots) and left[ordered_lots[pointer].id] == 0:
            pointer += 1

    return FifoResult(allocations=allocations, remaining=left)

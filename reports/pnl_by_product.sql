-- P&L по товарам в разрезе площадок за период.
-- Используется API: /api/summary, /api/by-product, /api/by-marketplace (app/reports.py).
-- Параметры: :date_from, :date_to (YYYY-MM-DD, включительно).
--
-- Выручка и себестоимость относятся к периоду по дате продажи.
-- Расход, привязанный к продаже, тоже по дате продажи; непривязанный — по своей дате.
WITH lines AS (
    -- продажи: выручка и себестоимость FIFO
    SELECT s.product_id,
           s.marketplace_id,
           s.qty                                        AS qty,
           s.qty * s.unit_price_kop                     AS revenue_kop,
           COALESCE((SELECT SUM(a.cost_kop)
                       FROM fifo_allocations a
                      WHERE a.sale_id = s.id), 0)       AS cogs_kop,
           0 AS commission_kop, 0 AS logistics_kop, 0 AS ads_kop, 0 AS other_kop
      FROM sales s
     WHERE s.sale_date BETWEEN :date_from AND :date_to

    UNION ALL

    -- расходы площадки
    SELECT COALESCE(e.product_id, s.product_id),
           e.marketplace_id,
           0, 0, 0,
           CASE WHEN e.type = 'commission' THEN e.amount_kop ELSE 0 END,
           CASE WHEN e.type = 'logistics'  THEN e.amount_kop ELSE 0 END,
           CASE WHEN e.type = 'ads'        THEN e.amount_kop ELSE 0 END,
           CASE WHEN e.type IN ('storage', 'other') THEN e.amount_kop ELSE 0 END
      FROM expenses e
      LEFT JOIN sales s ON s.id = e.sale_id
     WHERE COALESCE(s.sale_date, e.expense_date) BETWEEN :date_from AND :date_to
)
SELECT p.id                    AS product_id,
       p.sku                   AS sku,
       p.name                  AS product_name,
       m.code                  AS marketplace,
       m.name                  AS marketplace_name,
       SUM(l.qty)              AS qty,
       SUM(l.revenue_kop)      AS revenue_kop,
       SUM(l.cogs_kop)         AS cogs_kop,
       SUM(l.commission_kop)   AS commission_kop,
       SUM(l.logistics_kop)    AS logistics_kop,
       SUM(l.ads_kop)          AS ads_kop,
       SUM(l.other_kop)        AS other_kop,
       SUM(l.commission_kop + l.logistics_kop + l.ads_kop + l.other_kop) AS expenses_kop,
       SUM(l.revenue_kop) - SUM(l.cogs_kop)
         - SUM(l.commission_kop + l.logistics_kop + l.ads_kop + l.other_kop) AS profit_kop
  FROM lines l
  JOIN products p     ON p.id = l.product_id
  JOIN marketplaces m ON m.id = l.marketplace_id
 GROUP BY p.id, m.id
 ORDER BY profit_kop DESC, p.sku, m.code;

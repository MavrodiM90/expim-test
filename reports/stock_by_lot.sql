-- Остатки по партиям на дату :on_date (YYYY-MM-DD, включительно) и их стоимость по FIFO.
-- Используется API: /api/stock и карточка «Деньги в остатках».
-- Остаток партии = поступило − списано FIFO в продажи с датой не позже :on_date.
SELECT pu.id                AS purchase_id,
       pr.id                AS product_id,
       pr.sku               AS sku,
       pr.name              AS product_name,
       pu.purchase_date     AS purchase_date,
       pu.qty               AS qty_in,
       pu.unit_cost_kop     AS unit_cost_kop,
       pu.qty - COALESCE((SELECT SUM(a.qty)
                            FROM fifo_allocations a
                            JOIN sales s ON s.id = a.sale_id
                           WHERE a.purchase_id = pu.id
                             AND s.sale_date <= :on_date), 0) AS qty_left
  FROM purchases pu
  JOIN products pr ON pr.id = pu.product_id
 WHERE pu.purchase_date <= :on_date
 ORDER BY pr.sku, pu.purchase_date, pu.id;

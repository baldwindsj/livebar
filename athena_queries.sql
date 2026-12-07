-- Replace YOUR-BUCKET (4 places) and the date in the report queries.
-- Run each statement separately in the Athena query editor.

-- 1. Database
CREATE DATABASE IF NOT EXISTS livebar;

-- 2. Orders table (partition projection = no Glue crawler needed)
CREATE EXTERNAL TABLE IF NOT EXISTS livebar.orders (
  order_id    string,
  ts          string,
  ts_epoch    bigint,
  customer    string,
  source      string,
  total_cents int,
  items       array<struct<item_id:string, name:string, qty:int, price_cents:int>>
)
PARTITIONED BY (dt string, hour string)
ROW FORMAT SERDE 'org.openx.data.jsonserde.JsonSerDe'
LOCATION 's3://YOUR-BUCKET/orders/'
TBLPROPERTIES (
  'projection.enabled'       = 'true',
  'projection.dt.type'       = 'date',
  'projection.dt.format'     = 'yyyy-MM-dd',
  'projection.dt.range'      = '2026-12-01,NOW',
  'projection.hour.type'     = 'integer',
  'projection.hour.range'    = '0,23',
  'projection.hour.digits'   = '2',
  'storage.location.template'= 's3://YOUR-BUCKET/orders/dt=${dt}/hour=${hour}/'
);

-- 3. Quarantine table (rejected orders)
CREATE EXTERNAL TABLE IF NOT EXISTS livebar.quarantine (
  ts     string,
  reason string,
  raw    string
)
PARTITIONED BY (dt string)
ROW FORMAT SERDE 'org.openx.data.jsonserde.JsonSerDe'
LOCATION 's3://YOUR-BUCKET/quarantine/'
TBLPROPERTIES (
  'projection.enabled'       = 'true',
  'projection.dt.type'       = 'date',
  'projection.dt.format'     = 'yyyy-MM-dd',
  'projection.dt.range'      = '2026-12-01,NOW',
  'storage.location.template'= 's3://YOUR-BUCKET/quarantine/dt=${dt}/'
);

-- ================= LAST CALL REPORT =================
-- Note: dt/hour are UTC. 2 PM Eastern = hour 19 UTC.

-- A. Night summary
SELECT count(*)                           AS orders,
       sum(total_cents) / 100.0           AS revenue,
       round(avg(total_cents) / 100.0, 2) AS avg_ticket
FROM livebar.orders
WHERE dt = '2026-12-08' AND source = 'phone';

-- B. Best sellers
SELECT i.name,
       sum(i.qty)                        AS sold,
       sum(i.qty * i.price_cents) / 100.0 AS revenue
FROM livebar.orders
CROSS JOIN UNNEST(items) AS t(i)
WHERE dt = '2026-12-08' AND source = 'phone'
GROUP BY i.name
ORDER BY sold DESC;

-- C. Peak minute (Eastern time)
SELECT date_format(from_unixtime(ts_epoch) AT TIME ZONE 'America/New_York', '%h:%i %p') AS minute,
       count(*) AS orders
FROM livebar.orders
WHERE dt = '2026-12-08' AND source = 'phone'
GROUP BY 1
ORDER BY orders DESC
LIMIT 5;

-- D. Top customers
SELECT customer, count(*) AS orders, sum(total_cents) / 100.0 AS spent
FROM livebar.orders
WHERE dt = '2026-12-08' AND source = 'phone'
GROUP BY customer
ORDER BY spent DESC
LIMIT 5;

-- E. Why orders were rejected
SELECT reason, count(*) AS times
FROM livebar.quarantine
WHERE dt = '2026-12-08'
GROUP BY reason
ORDER BY times DESC;

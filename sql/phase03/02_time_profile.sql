-- Complete hour grid gives zero for an observed slot with no events.
, hours AS (
    SELECT 0 AS hour_bj FROM scope
    UNION ALL SELECT hour_bj + 1 FROM hours WHERE hour_bj < 23
),
date_hours AS (
    SELECT event_date_bj AS day_bj,event_hour_bj AS hour_bj,COUNT(*) AS events_total,
           SUM(behavior_type='pv') AS pv,SUM(behavior_type='fav') AS fav,
           SUM(behavior_type='cart') AS cart,SUM(behavior_type='buy') AS buy
    FROM events GROUP BY event_date_bj,event_hour_bj
),
filled AS (
    SELECT c.day_bj,h.hour_bj,COALESCE(q.events_total,0) AS events_total,
           COALESCE(q.pv,0) AS pv,COALESCE(q.fav,0) AS fav,
           COALESCE(q.cart,0) AS cart,COALESCE(q.buy,0) AS buy
    FROM calendar c CROSS JOIN hours h
    LEFT JOIN date_hours q ON q.day_bj=c.day_bj AND q.hour_bj=h.hour_bj
)
SELECT 'day_hour' AS grain,day_bj,hour_bj,NULL AS band_start_hour,events_total,pv,fav,cart,buy
FROM filled
UNION ALL
SELECT 'hour',NULL,hour_bj,NULL,SUM(events_total),SUM(pv),SUM(fav),SUM(cart),SUM(buy)
FROM filled GROUP BY hour_bj
UNION ALL
SELECT 'time_band',NULL,NULL,(hour_bj DIV 6)*6,SUM(events_total),SUM(pv),SUM(fav),SUM(cart),SUM(buy)
FROM filled GROUP BY (hour_bj DIV 6)*6
ORDER BY grain,day_bj,hour_bj,band_start_hour;

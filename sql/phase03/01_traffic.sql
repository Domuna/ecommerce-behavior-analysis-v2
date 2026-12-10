-- ROLLUP recomputes unique users for the whole observation window.
, stats AS (
    SELECT event_date_bj AS day_bj, GROUPING(event_date_bj) AS is_period,
           COUNT(*) AS events_total, SUM(behavior_type='pv') AS pv,
           SUM(behavior_type='fav') AS fav, SUM(behavior_type='cart') AS cart,
           SUM(behavior_type='buy') AS buy,
           COUNT(DISTINCT CASE WHEN behavior_type='pv' THEN user_id END) AS browser_uv,
           COUNT(DISTINCT user_id) AS active_uv
    FROM events GROUP BY event_date_bj WITH ROLLUP
),
grain_rows AS (
    SELECT 'day' AS grain, c.day_bj, COALESCE(q.events_total,0) AS events_total,
           COALESCE(q.pv,0) AS pv, COALESCE(q.fav,0) AS fav, COALESCE(q.cart,0) AS cart,
           COALESCE(q.buy,0) AS buy, COALESCE(q.browser_uv,0) AS browser_uv,
           COALESCE(q.active_uv,0) AS active_uv
    FROM calendar c LEFT JOIN stats q ON q.day_bj=c.day_bj AND q.is_period=0
    UNION ALL
    SELECT 'window',NULL,COALESCE(q.events_total,0),COALESCE(q.pv,0),COALESCE(q.fav,0),
           COALESCE(q.cart,0),COALESCE(q.buy,0),COALESCE(q.browser_uv,0),COALESCE(q.active_uv,0)
    FROM scope s LEFT JOIN stats q ON q.is_period=1
)
SELECT grain,day_bj,events_total,pv,fav,cart,buy,browser_uv,active_uv,
       IF(grain='day',active_uv,NULL) AS dau,
       pv / NULLIF(browser_uv,0) AS pv_per_browser,
       pv / NULLIF(active_uv,0) AS pv_per_active_user
FROM grain_rows ORDER BY grain,day_bj;

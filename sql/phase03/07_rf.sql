-- Fixed end-date reference. Calendar R<=3 and event F>=2 separate four groups.
, buyer_rf AS (
    SELECT e.user_id,COUNT(*) AS frequency,
           DATEDIFF(s.end_date,DATE(MAX(e.event_time_utc) + INTERVAL 8 HOUR)) AS recency_days
    FROM events e CROSS JOIN scope s
    WHERE e.behavior_type='buy'
    GROUP BY e.user_id,s.end_date
),
assigned AS (
    SELECT recency_days,frequency,
           CASE WHEN recency_days<=3 AND frequency>=2 THEN 'recent_repeat'
                WHEN recency_days<=3 THEN 'recent_single'
                WHEN frequency>=2 THEN 'earlier_repeat' ELSE 'earlier_single' END AS segment
    FROM buyer_rf
),
summary AS (
    SELECT segment,COUNT(*) AS buyer_uv,SUM(frequency) AS purchase_events,
           MIN(recency_days) AS minimum_r,MAX(recency_days) AS maximum_r,
           MIN(frequency) AS minimum_f,MAX(frequency) AS maximum_f
    FROM assigned GROUP BY segment
),
segments AS (
    SELECT 'recent_repeat' AS segment UNION ALL SELECT 'recent_single'
    UNION ALL SELECT 'earlier_repeat' UNION ALL SELECT 'earlier_single'
)
SELECT d.segment,s.end_date AS reference_day_bj,COALESCE(q.buyer_uv,0) AS buyer_uv,
       COALESCE(q.purchase_events,0) AS purchase_events,q.minimum_r,q.maximum_r,q.minimum_f,q.maximum_f,
       COALESCE(q.buyer_uv,0)/NULLIF(SUM(COALESCE(q.buyer_uv,0)) OVER (),0) AS buyer_share
FROM segments d CROSS JOIN scope s LEFT JOIN summary q ON q.segment=d.segment
ORDER BY d.segment;

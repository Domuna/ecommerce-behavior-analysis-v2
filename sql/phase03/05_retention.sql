-- One row per active user and Beijing day before joining back at exact offsets.
, user_days AS (
    SELECT DISTINCT user_id,event_date_bj AS day_bj FROM events
),
counts AS (
    SELECT a.day_bj,COUNT(*) AS cohort_users,COUNT(b.user_id) AS d1_users,COUNT(c.user_id) AS d3_users
    FROM user_days a
    LEFT JOIN user_days b ON b.user_id=a.user_id AND b.day_bj=a.day_bj + INTERVAL 1 DAY
    LEFT JOIN user_days c ON c.user_id=a.user_id AND c.day_bj=a.day_bj + INTERVAL 3 DAY
    GROUP BY a.day_bj
)
SELECT cal.day_bj AS cohort_day_bj,COALESCE(q.cohort_users,0) AS cohort_users,
       cal.day_bj + INTERVAL 1 DAY < s.end_date AS d1_observable,
       IF(cal.day_bj + INTERVAL 1 DAY < s.end_date,COALESCE(q.d1_users,0),NULL) AS d1_users,
       IF(cal.day_bj + INTERVAL 1 DAY < s.end_date,COALESCE(q.d1_users,0)/NULLIF(q.cohort_users,0),NULL) AS d1_rate,
       cal.day_bj + INTERVAL 3 DAY < s.end_date AS d3_observable,
       IF(cal.day_bj + INTERVAL 3 DAY < s.end_date,COALESCE(q.d3_users,0),NULL) AS d3_users,
       IF(cal.day_bj + INTERVAL 3 DAY < s.end_date,COALESCE(q.d3_users,0)/NULLIF(q.cohort_users,0),NULL) AS d3_rate
FROM calendar cal CROSS JOIN scope s LEFT JOIN counts q ON q.day_bj=cal.day_bj
ORDER BY cal.day_bj;

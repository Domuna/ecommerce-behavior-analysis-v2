-- Purchase events, not orders. Same-second qualifying rows have zero-second gaps.
, purchases AS (
    SELECT user_id,item_id,category_id,event_time_utc,event_date_bj
    FROM events WHERE behavior_type='buy'
),
buyer_counts AS (
    SELECT user_id,COUNT(*) AS purchases,COUNT(DISTINCT event_date_bj) AS purchase_days
    FROM purchases GROUP BY user_id
),
buyers AS (
    SELECT COUNT(*) AS buyer_uv,COALESCE(SUM(purchases),0) AS purchase_events,
           COUNT(CASE WHEN purchases>=2 THEN 1 END) AS repeated_event_users,
           COUNT(CASE WHEN purchase_days>=2 THEN 1 END) AS repeat_day_users
    FROM buyer_counts
),
ordered AS (
    SELECT event_time_utc,event_date_bj,LAG(event_time_utc) OVER event_order AS previous_time,
           LAG(event_date_bj) OVER event_order AS previous_day
    FROM purchases
    WINDOW event_order AS (PARTITION BY user_id ORDER BY event_time_utc,item_id,category_id)
),
intervals AS (
    SELECT TIMESTAMPDIFF(SECOND,previous_time,event_time_utc) AS gap_seconds,
           event_date_bj > previous_day AS crosses_day
    FROM ordered WHERE previous_time IS NOT NULL
),
gap_summary AS (
    SELECT COUNT(*) AS interval_count,COUNT(CASE WHEN gap_seconds=0 THEN 1 END) AS same_second_intervals,
           COALESCE(SUM(gap_seconds),0) AS interval_seconds_sum,AVG(gap_seconds) AS mean_gap_seconds,
           COUNT(CASE WHEN crosses_day THEN 1 END) AS cross_day_intervals,
           COALESCE(SUM(CASE WHEN crosses_day THEN gap_seconds END),0) AS cross_day_seconds_sum,
           AVG(CASE WHEN crosses_day THEN gap_seconds END) AS mean_cross_day_gap_seconds
    FROM intervals
)
SELECT b.*,repeated_event_users/NULLIF(buyer_uv,0) AS repeated_event_rate,
       repeat_day_users/NULLIF(buyer_uv,0) AS repeat_day_rate,g.*
FROM buyers b CROSS JOIN gap_summary g CROSS JOIN scope;

-- Shared CTEs. The runner binds the snapshot and Beijing calendar endpoints.
params AS (
    SELECT CONVERT(%(snapshot_id)s USING ascii) COLLATE ascii_bin AS snapshot_id,
           CAST(%(start_date)s AS DATE) AS start_date,
           CAST(%(end_date)s AS DATE) AS end_date
),
scope AS (
    SELECT p.*, CAST(p.end_date AS DATETIME) - INTERVAL 8 HOUR AS end_utc
    FROM params p
    JOIN snapshot_load s ON s.snapshot_id = p.snapshot_id
    WHERE s.status = 'complete' AND s.committed_rows = s.expected_rows
),
events AS (
    SELECT e.user_id, e.item_id, e.category_id, e.behavior_type,
           e.event_time_utc, e.event_date_bj, e.event_hour_bj
    FROM scope s
    JOIN sample_event e ON e.snapshot_id = s.snapshot_id
    WHERE e.event_date_bj >= s.start_date AND e.event_date_bj < s.end_date
),
calendar AS (
    SELECT start_date AS day_bj FROM scope
    UNION ALL
    SELECT DATE_ADD(c.day_bj, INTERVAL 1 DAY) FROM calendar c CROSS JOIN scope s
    WHERE DATE_ADD(c.day_bj, INTERVAL 1 DAY) < s.end_date
)

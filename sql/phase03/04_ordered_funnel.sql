-- First PV per same user and item. Only nested strict paths enter the last step.
, anchors AS (
    SELECT user_id,item_id,MIN(event_time_utc) AS first_view
    FROM events WHERE behavior_type='pv'
    GROUP BY user_id,item_id
),
hits AS (
    SELECT a.user_id,a.item_id,
           MIN(CASE WHEN e.behavior_type IN ('cart','fav') THEN e.event_time_utc END) AS first_intent,
           MAX(CASE WHEN e.behavior_type='buy' THEN e.event_time_utc END) AS last_buy
    -- Probe the materialized anchors from the smaller set of non-PV events.
    FROM events e
    STRAIGHT_JOIN anchors a ON a.user_id=e.user_id AND a.item_id=e.item_id
    CROSS JOIN scope s
    WHERE e.behavior_type IN ('fav','cart','buy')
      AND a.first_view + INTERVAL 24 HOUR <= s.end_utc
      AND e.event_time_utc > a.first_view AND e.event_time_utc < a.first_view + INTERVAL 24 HOUR
    GROUP BY a.user_id,a.item_id
),
steps AS (
    SELECT a.user_id,a.item_id,DATE(a.first_view + INTERVAL 8 HOUR) AS cohort_day_bj,
           a.first_view + INTERVAL 24 HOUR <= s.end_utc AS eligible,
           h.first_intent IS NOT NULL AS intent,
           h.last_buy IS NOT NULL AS direct_buy,
           COALESCE(h.first_intent < h.last_buy,FALSE) AS strict_buy
    FROM anchors a CROSS JOIN scope s LEFT JOIN hits h ON h.user_id=a.user_id AND h.item_id=a.item_id
),
counts AS (
    SELECT cohort_day_bj,GROUPING(cohort_day_bj) AS is_period,
           COUNT(*) AS anchors_pairs,COUNT(DISTINCT user_id) AS anchors_users,
           SUM(NOT eligible) AS censored_pairs,
           COUNT(DISTINCT CASE WHEN NOT eligible THEN user_id END) AS users_with_censored_pairs,
           SUM(eligible) AS entry_pairs,COUNT(DISTINCT CASE WHEN eligible THEN user_id END) AS entry_users,
           SUM(intent) AS intent_pairs,COUNT(DISTINCT CASE WHEN intent THEN user_id END) AS intent_users,
           SUM(direct_buy) AS direct_pairs,COUNT(DISTINCT CASE WHEN direct_buy THEN user_id END) AS direct_users,
           SUM(strict_buy) AS strict_pairs,COUNT(DISTINCT CASE WHEN strict_buy THEN user_id END) AS strict_users
    FROM steps GROUP BY cohort_day_bj WITH ROLLUP
),
grains AS (
    SELECT 0 AS is_period,day_bj AS cohort_day_bj FROM calendar
    UNION ALL
    SELECT 1,NULL FROM scope
),
filled AS (
    SELECT g.is_period,g.cohort_day_bj,
           COALESCE(c.anchors_pairs,0) AS anchors_pairs,COALESCE(c.anchors_users,0) AS anchors_users,
           COALESCE(c.censored_pairs,0) AS censored_pairs,
           COALESCE(c.users_with_censored_pairs,0) AS users_with_censored_pairs,
           COALESCE(c.entry_pairs,0) AS entry_pairs,COALESCE(c.entry_users,0) AS entry_users,
           COALESCE(c.intent_pairs,0) AS intent_pairs,COALESCE(c.intent_users,0) AS intent_users,
           COALESCE(c.direct_pairs,0) AS direct_pairs,COALESCE(c.direct_users,0) AS direct_users,
           COALESCE(c.strict_pairs,0) AS strict_pairs,COALESCE(c.strict_users,0) AS strict_users
    FROM grains g LEFT JOIN counts c ON c.is_period=g.is_period AND c.cohort_day_bj <=> g.cohort_day_bj
)
SELECT IF(is_period=1,'window','cohort_day') AS grain,cohort_day_bj,
       anchors_pairs,anchors_users,censored_pairs,users_with_censored_pairs,
       entry_pairs,entry_users,intent_pairs,intent_users,direct_pairs,direct_users,strict_pairs,strict_users,
       direct_pairs-strict_pairs AS direct_only_pairs,direct_users-strict_users AS direct_only_users,
       intent_pairs / NULLIF(entry_pairs,0) AS intent_pair_rate,
       strict_pairs / NULLIF(intent_pairs,0) AS intent_to_buy_pair_rate,
       direct_pairs / NULLIF(entry_pairs,0) AS direct_pair_rate,
       (direct_pairs-strict_pairs) / NULLIF(entry_pairs,0) AS direct_only_pair_rate,
       strict_pairs / NULLIF(entry_pairs,0) AS strict_pair_rate,
       intent_users / NULLIF(entry_users,0) AS intent_user_rate,
       strict_users / NULLIF(intent_users,0) AS intent_to_buy_user_rate,
       direct_users / NULLIF(entry_users,0) AS direct_user_rate,
       (direct_users-strict_users) / NULLIF(entry_users,0) AS direct_only_user_rate,
       strict_users / NULLIF(entry_users,0) AS strict_user_rate
FROM filled ORDER BY is_period,cohort_day_bj;

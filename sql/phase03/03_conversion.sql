-- Unordered intersections are distinct user sets, independent of event ratios.
, flags AS (
    SELECT user_id,SUM(behavior_type='pv') AS pv,
           SUM(behavior_type IN ('fav','cart')) AS intent,
           SUM(behavior_type='buy') AS buy
    FROM events GROUP BY user_id
),
counts AS (
    SELECT COALESCE(SUM(pv),0) AS pv,COALESCE(SUM(intent),0) AS intent,
           COALESCE(SUM(buy),0) AS buy,
           COUNT(CASE WHEN pv>0 THEN 1 END) AS browser_uv,
           COUNT(CASE WHEN buy>0 THEN 1 END) AS buyer_uv,
           COUNT(CASE WHEN pv>0 AND buy>0 THEN 1 END) AS browser_buyer_uv,
           COUNT(CASE WHEN pv>0 AND intent>0 THEN 1 END) AS browser_intent_uv
    FROM flags
)
SELECT c.*,buy / NULLIF(pv,0) AS buy_event_ratio,intent / NULLIF(pv,0) AS intent_event_ratio,
       browser_buyer_uv / NULLIF(browser_uv,0) AS overlap_purchase_rate,
       browser_intent_uv / NULLIF(browser_uv,0) AS overlap_intent_rate
FROM counts c CROSS JOIN scope;

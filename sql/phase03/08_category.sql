-- Buyer share uses all active users in this category as its denominator.
, category_stats AS (
    SELECT category_id,COUNT(*) AS events_total,
           SUM(behavior_type='pv') AS pv,SUM(behavior_type='fav') AS fav,
           SUM(behavior_type='cart') AS cart,SUM(behavior_type='buy') AS buy,
           COUNT(DISTINCT user_id) AS active_uv,
           COUNT(DISTINCT CASE WHEN behavior_type='buy' THEN user_id END) AS buyer_uv
    FROM events GROUP BY category_id
),
supported AS (
    SELECT *,pv>=%(category_pv_min)s AND active_uv>=%(category_uv_min)s AS sufficient_support
    FROM category_stats
)
SELECT *,ROW_NUMBER() OVER (ORDER BY pv DESC,category_id) AS pv_rank,
       IF(sufficient_support,buyer_uv/NULLIF(active_uv,0),NULL) AS purchase_user_rate
FROM supported ORDER BY pv_rank;

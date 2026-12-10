-- Fixed candidate pool and same-scope median. No causal interpretation.
, category_stats AS (
    SELECT category_id,SUM(behavior_type='pv') AS pv,SUM(behavior_type='buy') AS buy,
           COUNT(DISTINCT user_id) AS active_uv,
           COUNT(DISTINCT CASE WHEN behavior_type='buy' THEN user_id END) AS buyer_uv
    FROM events GROUP BY category_id
),
eligible AS (
    SELECT *,buyer_uv/NULLIF(active_uv,0) AS purchase_user_rate
    FROM category_stats WHERE pv>=%(anomaly_pv_min)s AND active_uv>=%(anomaly_uv_min)s
),
ordered AS (
    SELECT *,ROW_NUMBER() OVER (ORDER BY purchase_user_rate,category_id) AS median_rank,
           COUNT(*) OVER () AS baseline_categories
    FROM eligible
),
baseline AS (
    SELECT AVG(purchase_user_rate) AS baseline_median
    FROM ordered
    WHERE median_rank IN ((baseline_categories + 1) DIV 2,(baseline_categories + 2) DIV 2)
)
SELECT ranked.category_id,ranked.pv,ranked.buy,ranked.active_uv,ranked.buyer_uv,
       ranked.purchase_user_rate,ranked.baseline_categories,b.baseline_median,
       %(anomaly_pv_min)s AS pv_min,%(anomaly_uv_min)s AS active_uv_min,
       CAST(%(anomaly_fraction)s AS DECIMAL(5,4)) AS baseline_fraction,
       b.baseline_median * CAST(%(anomaly_fraction)s AS DECIMAL(5,4)) AS cutoff_rate,
       IF(b.baseline_median>0 AND ranked.purchase_user_rate<=b.baseline_median * CAST(%(anomaly_fraction)s AS DECIMAL(5,4)),1,0)
           AS is_candidate
FROM ordered ranked CROSS JOIN baseline b
ORDER BY is_candidate DESC,purchase_user_rate,pv DESC,category_id;

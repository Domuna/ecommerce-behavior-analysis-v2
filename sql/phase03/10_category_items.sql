-- Find PV support first. Rejoin to count users and the full behavior mix.
, exposure AS (
    SELECT category_id,item_id,COUNT(*) AS pv
    FROM events WHERE behavior_type='pv' GROUP BY category_id,item_id
    HAVING COUNT(*) >= %(item_pv_min)s
),
stats AS (
    SELECT e.category_id,e.item_id,COUNT(*) AS events_total,
           MAX(x.pv) AS pv,SUM(e.behavior_type='fav') AS fav,SUM(e.behavior_type='cart') AS cart,
           SUM(e.behavior_type='buy') AS buy,COUNT(DISTINCT e.user_id) AS active_uv,
           COUNT(DISTINCT CASE WHEN e.behavior_type='buy' THEN e.user_id END) AS buyer_uv
    FROM events e JOIN exposure x USING (category_id,item_id)
    GROUP BY e.category_id,e.item_id
    HAVING COUNT(DISTINCT e.user_id) >= %(item_uv_min)s
),
ranked AS (
    SELECT *,buyer_uv/NULLIF(active_uv,0) AS purchase_user_rate,
           ROW_NUMBER() OVER (PARTITION BY category_id ORDER BY pv DESC,item_id) AS pv_rank
    FROM stats
)
SELECT * FROM ranked WHERE pv_rank <= 3 ORDER BY category_id,pv_rank;

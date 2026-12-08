MATCH (e:Entity)<-[:BELONGS_TO]-(:Product)<-[r:REVIEWED]-()
WITH e, count(*) AS review_count, sum(r.rating)/count(r.rating) AS mean
WHERE review_count >= $min_reviews AND mean >= $min_rating
RETURN e.entity_id AS entity_id, e.display_title AS display_title, e.year AS year,
       review_count, round(mean,3) AS avg_rating
ORDER BY mean DESC, review_count DESC, entity_id LIMIT $top_n

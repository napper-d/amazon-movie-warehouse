MATCH (:Entity {entity_id:$entity_id})<-[:BELONGS_TO]-(p)<-[r:REVIEWED]-(u:Reviewer)
RETURN $entity_id AS entity_id,p.asin AS asin,r.review_id AS review_id,u.reviewer_id AS reviewer_id,r.profile_name AS profile_name,r.review_date AS review_date,r.rating AS rating,r.helpful_yes AS helpful_yes,
 r.helpful_total AS helpful_total,r.summary AS summary,r.body AS body
ORDER BY r.helpful_yes IS NULL,helpful_yes DESC,review_id LIMIT $top_n

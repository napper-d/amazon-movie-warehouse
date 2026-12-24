SELECT ep.entity_id,r.asin,r.review_id,r.reviewer_id,r.profile_name,r.review_date::text AS review_date,r.rating,r.helpful_yes,r.helpful_total,r.summary,r.body
FROM {entity_product} ep JOIN {review} r ON r.asin=ep.asin WHERE ep.entity_id=%(entity_id)s
ORDER BY r.helpful_yes DESC NULLS LAST,r.review_id LIMIT %(top_n)s

MATCH ()-[r:REVIEWED]->()
RETURN count(*) AS reviews,
 count(CASE WHEN r.rating IS NULL OR r.rating<1 OR r.rating>5 THEN 1 END) AS invalid_rating,
 count(*)-count(r.review_date) AS missing_date,
 count(CASE WHEN r.helpful_yes>r.helpful_total OR r.helpful_yes<0 OR r.helpful_total<0 THEN 1 END) AS invalid_votes,
 null AS missing_body, null AS missing_user

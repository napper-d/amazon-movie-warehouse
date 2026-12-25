MATCH (u:Reviewer)-[r:REVIEWED]->()
RETURN count(*) AS reviews,
 count(CASE WHEN r.rating IS NULL OR r.rating<1 OR r.rating>5 THEN 1 END) AS invalid_rating,
 count(*)-count(r.review_date) AS missing_date,
 count(CASE WHEN r.helpful_yes>r.helpful_total OR r.helpful_yes<0 OR r.helpful_total<0 THEN 1 END) AS invalid_votes,
 count(CASE WHEN r.body IS NULL OR trim(r.body)='' THEN 1 END) AS missing_body,
 count(CASE WHEN u.reviewer_id IS NULL OR trim(u.reviewer_id)='' THEN 1 END) AS missing_user

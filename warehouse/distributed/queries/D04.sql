SELECT count(*) AS reviews,
 count(CASE WHEN rating IS NULL OR rating<1 OR rating>5 THEN 1 END) AS invalid_rating,
 count(*)-count(review_date) AS missing_date,
 count(CASE WHEN helpful_yes>helpful_total OR helpful_yes<0 OR helpful_total<0 THEN 1 END) AS invalid_votes,
 CASE WHEN {deep} THEN count(CASE WHEN body IS NULL OR trim(body)='' THEN 1 END) END AS missing_body,
 CASE WHEN {deep} THEN count(CASE WHEN reviewer_id IS NULL OR trim(reviewer_id)='' THEN 1 END) END AS missing_user
FROM movie_dw.review

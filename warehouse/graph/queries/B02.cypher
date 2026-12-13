MATCH (:Reviewer)-[r:REVIEWED]->(p:Product {v8_class:'movie'})
WITH toInteger(left(r.review_date,4)) AS year, r.rating AS rating
WHERE $year_from <= year <= $year_to
RETURN year, count(*) AS review_count, round(sum(rating)/count(rating),3) AS avg_rating
ORDER BY year

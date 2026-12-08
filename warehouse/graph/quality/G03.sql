-- Independent relational reference, not used by the Neo4j adapter.
WITH movies AS MATERIALIZED (
  SELECT eg.entity_id, (SELECT count(*) FROM entity_product p JOIN review r USING(asin)
                       WHERE p.entity_id=eg.entity_id) AS reviews
  FROM entity_genre eg WHERE eg.source='imdb' AND eg.genre_id=:genre_id
), actors AS MATERIALIZED (
  SELECT m.entity_id,p.person_id,m.reviews FROM movies m JOIN entity_person p USING(entity_id)
  WHERE p.role='actor' AND (:strict=0 OR p.sources IN ('imdb','imdb,page'))
), winners AS (
  SELECT a.person_id x,b.person_id y,c.person_id z,count(*) entity_count,sum(a.reviews) review_count
  FROM actors a JOIN actors b ON b.entity_id=a.entity_id AND a.person_id<b.person_id
  JOIN actors c ON c.entity_id=a.entity_id AND b.person_id<c.person_id
  GROUP BY x,y,z ORDER BY review_count DESC,entity_count DESC,x,y,z LIMIT :top_n
)
SELECT x person1_id,a.name person1_name,y person2_id,b.name person2_name,
       z person3_id,c.name person3_name,entity_count,review_count
FROM winners JOIN person a ON a.person_id=x JOIN person b ON b.person_id=y JOIN person c ON c.person_id=z
ORDER BY review_count DESC,entity_count DESC,x,y,z

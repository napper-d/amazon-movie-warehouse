SELECT d.person_id AS director_id,p.name AS director_name,a.person_id AS actor_id,b.name AS actor_name,
 count(*) AS collaboration_count
FROM movie_dw.entity_person d JOIN movie_dw.entity_person a ON d.entity_id=a.entity_id AND d.person_id<>a.person_id
JOIN movie_dw.person p ON p.person_id=d.person_id JOIN movie_dw.person b ON b.person_id=a.person_id
WHERE d.role='director' AND a.role='actor'
 AND (NOT {strict} OR (d.sources IN ('imdb','imdb,page') AND a.sources IN ('imdb','imdb,page')))
GROUP BY d.person_id,p.name,a.person_id,b.name HAVING count(*) >= {min_collaborations}
ORDER BY collaboration_count DESC,director_id,actor_id LIMIT {top_n}

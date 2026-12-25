WITH films AS (
 SELECT g.entity_id,count(r.review_id) AS reviews FROM {entity_genre} g
 JOIN {entity_product} ep ON ep.entity_id=g.entity_id LEFT JOIN {review} r ON ep.asin=r.asin
 WHERE g.source='imdb' AND g.genre_id=%(genre_id)s GROUP BY g.entity_id
), credits AS (
 SELECT entity_id,person_id FROM {entity_person}
 WHERE role='actor' AND (NOT %(strict)s OR sources IN ('imdb','imdb,page'))
), ranked AS (
 SELECT a.person_id AS ida,b.person_id AS idb,c.person_id AS idc,count(*) AS entity_count,sum(f.reviews)::bigint AS review_count
 FROM films f
 JOIN credits a ON a.entity_id=f.entity_id
JOIN credits b ON b.entity_id=f.entity_id AND a.person_id<b.person_id
JOIN credits c ON c.entity_id=f.entity_id AND b.person_id<c.person_id
 GROUP BY a.person_id,b.person_id,c.person_id
 ORDER BY review_count DESC,entity_count DESC,ida,idb,idc LIMIT %(top_n)s
)
SELECT pa.person_id AS person1_id,pa.name AS person1_name,pb.person_id AS person2_id,pb.name AS person2_name,pc.person_id AS person3_id,pc.name AS person3_name,t.entity_count,t.review_count FROM ranked t
JOIN {person} pa ON pa.person_id=t.ida
JOIN {person} pb ON pb.person_id=t.idb
JOIN {person} pc ON pc.person_id=t.idc
ORDER BY review_count DESC,entity_count DESC,ida,idb,idc

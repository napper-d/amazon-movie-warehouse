MATCH (e:Entity)
WITH count(*) AS entities,count(*)-count(e.year) AS missing_year,count(*)-count(e.tconst) AS missing_id,
 count(CASE WHEN e.year>$year THEN 1 END) AS future,count(CASE WHEN toString(e.year_conflict) IN ['1','true'] THEN 1 END) AS conflicts
RETURN entities,missing_year,missing_id,future,conflicts,COUNT { (:Product) } AS products,COUNT { ()-[:REVIEWED]->() } AS reviews

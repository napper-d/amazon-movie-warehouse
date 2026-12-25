SELECT count(*) AS entities,count(*)-count(year) AS missing_year,count(*)-count(tconst) AS missing_id,
 count(CASE WHEN year>%(year)s THEN 1 END) AS future,count(CASE WHEN year_conflict=1 THEN 1 END) AS conflicts,
 (SELECT count(*) FROM {product}) AS products,(SELECT count(*) FROM {review}) AS reviews FROM {entity}

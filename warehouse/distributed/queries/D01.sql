SELECT count(*) AS entities,count(*)-count(year) AS missing_year,count(*)-count(tconst) AS missing_id,
 count(CASE WHEN year>{year} THEN 1 END) AS future,count(CASE WHEN year_conflict=1 THEN 1 END) AS conflicts,
 (SELECT count(*) FROM movie_dw.product) AS products,(SELECT count(*) FROM movie_dw.review) AS reviews FROM movie_dw.entity

SELECT v8_class,count(*) AS product_count,round(count(*)/sum(count(*)) OVER (),4) AS share
FROM movie_dw.product GROUP BY v8_class ORDER BY product_count DESC,v8_class

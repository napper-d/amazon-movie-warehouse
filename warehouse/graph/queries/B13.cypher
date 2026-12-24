MATCH (p:Product)
WITH p.v8_class AS c,count(*) AS n
WITH collect({c:c,n:n}) AS groups,sum(n) AS total
UNWIND groups AS g
RETURN g.c AS v8_class,g.n AS product_count,round(1.0*g.n/total,4,'HALF_UP') AS share ORDER BY product_count DESC,v8_class

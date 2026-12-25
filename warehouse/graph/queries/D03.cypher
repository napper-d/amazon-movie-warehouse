MATCH (p:Product)
RETURN p.page_status AS page_status,p.v8_class AS v8_class,count(*) AS product_count
ORDER BY product_count DESC,page_status,v8_class

SELECT page_status,v8_class,count(*) AS product_count FROM {product}
GROUP BY page_status,v8_class ORDER BY product_count DESC,page_status,v8_class

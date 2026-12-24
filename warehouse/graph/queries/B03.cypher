MATCH ()-[r:REVIEWED]->(:Product {v8_class:'movie'})
WITH date(left(r.review_date,10)) AS d WHERE d.year=$year
WITH CASE WHEN $granularity='month' THEN d.month ELSE d.quarter END AS n,count(*) AS total
WITH collect({n:n,total:total}) AS counts
UNWIND range(1,CASE WHEN $granularity='month' THEN 12 ELSE 4 END) AS i
RETURN toString($year)+'-'+CASE WHEN $granularity='month' THEN right('0'+toString(i),2) ELSE 'Q'+toString(i) END AS period,coalesce(head([x IN counts WHERE x.n=i | x.total]),0) AS review_count ORDER BY i

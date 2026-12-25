MATCH ()-[r:REVIEWED]->(:Product {v8_class:'movie'})
WITH date(left(r.review_date,10)) AS d WHERE $year_from<=d.year<=$year_to
WITH d.dayOfWeek AS n,count(*) AS total
WITH collect({n:n,total:total}) AS counts
UNWIND range(1,7) AS i
RETURN i AS weekday,coalesce(head([x IN counts WHERE x.n=i | x.total]),0) AS review_count ORDER BY i

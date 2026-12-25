MATCH (e:Entity)<-[:BELONGS_TO]-()<- [r:REVIEWED]-()
WITH e,date(left(min(r.review_date),10)) AS dt WHERE dt.year=$year
RETURN CASE $granularity WHEN 'weekday' THEN dt.dayOfWeek WHEN 'quarter' THEN dt.quarter ELSE dt.month END AS period,
 count(*) AS entity_count ORDER BY period

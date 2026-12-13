import type { QueryDef } from '../types'

const GENRES = [
  { value: 'G_DRAMA', label: '剧情' },
  { value: 'G_COMEDY', label: '喜剧' },
  { value: 'G_ACTION_ADVENTURE', label: '动作冒险' },
  { value: 'G_THRILLER', label: '惊悚' },
  { value: 'G_ROMANCE', label: '爱情' },
  { value: 'G_HORROR', label: '恐怖' },
  { value: 'G_DOCUMENTARY', label: '纪录片' },
  { value: 'G_ANIMATION', label: '动画' },
  { value: 'G_SCI_FI', label: '科幻' },
  { value: 'G_CRIME', label: '犯罪' },
  { value: 'G_MYSTERY', label: '悬疑' },
  { value: 'G_FANTASY', label: '奇幻' },
  { value: 'G_FAMILY', label: '家庭' },
  { value: 'G_BIOGRAPHY', label: '传记' },
  { value: 'G_HISTORY', label: '历史' },
  { value: 'G_WAR', label: '战争' },
  { value: 'G_WESTERN', label: '西部' },
  { value: 'G_MUSICAL', label: '歌舞' },
  { value: 'G_MUSIC', label: '音乐' },
  { value: 'G_SPORT', label: '体育' },
  { value: 'G_SHORT', label: '短片' },
  { value: 'G_FILM_NOIR', label: '黑色电影' },
  { value: 'G_NEWS', label: '新闻' },
  { value: 'G_REALITY_TV', label: '真人秀' },
  { value: 'G_TALK_SHOW', label: '脱口秀' },
  { value: 'G_GAME_SHOW', label: '游戏节目' },
]

const ALL_GENRES = [{ value: '', label: '全部类型' }, ...GENRES]

export const QUERIES: QueryDef[] = [
  {
    id: 'B01',
    category: '时间',
    title: '年度电影数',
    description: '按作品年份统计实体数量，观察电影供给的年度变化。',
    params: [
      { key: 'year_from', label: '起始年份', type: 'number', defaultValue: 1900 },
      { key: 'year_to', label: '结束年份', type: 'number', defaultValue: 2030 },
    ],
    columns: [
      { key: 'year', label: '年份', align: 'right', format: 'year' },
      { key: 'entity_count', label: '实体数', align: 'right', format: 'integer' },
    ],
    sql: `SELECT year, COUNT(DISTINCT entity_id) AS entity_count
FROM entity
WHERE year BETWEEN :year_from AND :year_to
GROUP BY year
ORDER BY year;`,
    profile: 'scan',
  },
  {
    id: 'B02',
    category: '时间',
    title: '年度评论量与均分',
    description: '按评论时间聚合电影评论量与平均评分。',
    params: [
      { key: 'year_from', label: '起始年份', type: 'number', defaultValue: 1900 },
      { key: 'year_to', label: '结束年份', type: 'number', defaultValue: 2030 },
    ],
    columns: [
      { key: 'year', label: '年份', align: 'right', format: 'year' },
      { key: 'review_count', label: '评论数', align: 'right', format: 'integer' },
      { key: 'avg_rating', label: '平均评分', align: 'right', format: 'decimal' },
    ],
    sql: `SELECT EXTRACT(YEAR FROM r.review_date) AS year,
       COUNT(*) AS review_count,
       ROUND(AVG(r.rating), 3) AS avg_rating
FROM review r
JOIN product p USING (asin)
WHERE p.v8_class = 'movie'
  AND EXTRACT(YEAR FROM r.review_date) BETWEEN :year_from AND :year_to
GROUP BY 1
ORDER BY 1;`,
    profile: 'scan',
  },
  {
    id: 'B03',
    category: '时间',
    title: '月度 / 季度评论量',
    description: '固定某一年，按月或按季度拆分电影评论量。',
    params: [
      { key: 'year', label: '年份', type: 'number', defaultValue: 2010 },
      {
        key: 'granularity',
        label: '粒度',
        type: 'select',
        defaultValue: 'month',
        options: [
          { value: 'month', label: '按月' },
          { value: 'quarter', label: '按季度' },
        ],
      },
    ],
    columns: [
      { key: 'period', label: '期间' },
      { key: 'review_count', label: '评论数', align: 'right', format: 'integer' },
    ],
    sql: `SELECT DATE_TRUNC(:granularity, r.review_date) AS period,
       COUNT(*) AS review_count
FROM review r
JOIN product p USING (asin)
WHERE p.v8_class = 'movie'
  AND EXTRACT(YEAR FROM r.review_date) = :year
GROUP BY 1
ORDER BY 1;`,
    profile: 'scan',
  },
  {
    id: 'B04',
    category: '时间',
    title: '周几评论量',
    description: '按星期几统计电影评论量，观察观影讨论的周期性。',
    params: [
      { key: 'year_from', label: '起始年份', type: 'number', defaultValue: 1900 },
      { key: 'year_to', label: '结束年份', type: 'number', defaultValue: 2030 },
    ],
    columns: [
      { key: 'weekday', label: '星期', align: 'right', format: 'integer' },
      { key: 'review_count', label: '评论数', align: 'right', format: 'integer' },
    ],
    sql: `SELECT EXTRACT(ISODOW FROM r.review_date) AS weekday,
       COUNT(*) AS review_count
FROM review r
JOIN product p USING (asin)
WHERE p.v8_class = 'movie'
  AND EXTRACT(YEAR FROM r.review_date) BETWEEN :year_from AND :year_to
GROUP BY 1
ORDER BY 1;`,
    profile: 'scan',
  },
  {
    id: 'B05',
    category: '片名',
    title: '片名检索与版本数',
    description: '按关键词检索作品，返回版本数、商品数与评论量。',
    params: [
      { key: 'keyword', label: '关键词', type: 'text', defaultValue: 'Harry' },
      { key: 'limit', label: '返回条数', type: 'number', defaultValue: 20 },
    ],
    columns: [
      { key: 'entity_id', label: '实体 ID' },
      { key: 'display_title', label: '片名' },
      { key: 'year', label: '年份', align: 'right', format: 'year' },
      { key: 'version_count', label: '版本数', align: 'right', format: 'integer' },
      { key: 'product_count', label: '商品数', align: 'right', format: 'integer' },
      { key: 'review_count', label: '评论数', align: 'right', format: 'integer' },
    ],
    sql: `SELECT e.entity_id, e.display_title, e.year, e.size AS version_count,
       COUNT(DISTINCT ep.asin) AS product_count,
       COUNT(DISTINCT r.review_id) AS review_count
FROM entity e
LEFT JOIN entity_product ep USING (entity_id)
LEFT JOIN review r USING (asin)
WHERE e.display_title ILIKE '%' || :keyword || '%'
GROUP BY e.entity_id, e.display_title, e.year, e.size
ORDER BY e.year
LIMIT :limit;`,
    profile: 'point',
  },
  {
    id: 'B06',
    category: '人物',
    title: '导演作品数',
    description: '按人物查询导演作品数量，可切换严格 IMDb 口径。',
    params: [
      { key: 'person_name', label: '人物姓名', type: 'text', defaultValue: 'Alfred Hitchcock' },
      { key: 'strict', label: '严格口径', type: 'boolean', defaultValue: true  },
    ],
    columns: [
      { key: 'person_id', label: '人物 ID' },
      { key: 'name', label: '姓名' },
      { key: 'directed_count', label: '导演作品数', align: 'right', format: 'integer' },
    ],
    sql: `SELECT p.person_id, p.name, COUNT(DISTINCT ep.entity_id) AS directed_count
FROM person p
JOIN entity_person ep USING (person_id)
WHERE p.name = :person_name
  AND ep.role = 'director'
  AND (:strict = FALSE OR ep.sources IN ('imdb', 'imdb,page'))
GROUP BY p.person_id, p.name;`,
    profile: 'point',
  },
  {
    id: 'B07',
    category: '人物',
    title: '演员参演 / 主演作品数',
    description: '分别统计全部参演与主演作品数，主演用 billing order 前 5 作为代理。',
    params: [
      { key: 'person_name', label: '人物姓名', type: 'text', defaultValue: 'Charles King' },
      { key: 'strict', label: '严格口径', type: 'boolean', defaultValue: true  },
    ],
    columns: [
      { key: 'person_id', label: '人物 ID' },
      { key: 'name', label: '姓名' },
      { key: 'acted_count', label: '参演作品数', align: 'right', format: 'integer' },
      { key: 'lead_count', label: '主演作品数', align: 'right', format: 'integer' },
    ],
    sql: `SELECT p.person_id, p.name,
       COUNT(DISTINCT ep.entity_id) AS acted_count,
       COUNT(DISTINCT CASE
         WHEN ep.ordering ~ '^[0-9]+$'
          AND CAST(ep.ordering AS INTEGER) <= 5
         THEN ep.entity_id END) AS lead_count
FROM person p
JOIN entity_person ep USING (person_id)
WHERE p.name = :person_name
  AND ep.role = 'actor'
  AND (:strict = FALSE OR ep.sources IN ('imdb', 'imdb,page'))
GROUP BY p.person_id, p.name;`,
    profile: 'point',
  },
  {
    id: 'B08',
    category: '类型',
    title: '类型电影数',
    description: '按类型统计作品数量，严格口径只使用 IMDb 来源。',
    params: [
      { key: 'genre_id', label: '类型', type: 'select', defaultValue: '', options: ALL_GENRES },
      { key: 'strict', label: '严格口径', type: 'boolean', defaultValue: true  },
    ],
    columns: [
      { key: 'genre_id', label: '类型 ID' },
      { key: 'name_zh', label: '类型' },
      { key: 'entity_count', label: '实体数', align: 'right', format: 'integer' },
    ],
    sql: `SELECT g.genre_id, g.name_zh, COUNT(DISTINCT eg.entity_id) AS entity_count
FROM genre_dim g
JOIN entity_genre eg USING (genre_id)
WHERE (:genre_id = '' OR g.genre_id = :genre_id)
  AND (:strict = FALSE OR eg.source = 'imdb')
GROUP BY g.genre_id, g.name_zh
ORDER BY entity_count DESC;`,
    profile: 'scan',
  },
  {
    id: 'B09',
    category: '关系',
    title: '演员—演员合作 TopN',
    description: '统计共同出演同一作品的演员对，按合作次数排序。',
    params: [
      { key: 'min_collaborations', label: '最少合作次数', type: 'number', defaultValue: 2 },
      { key: 'top_n', label: 'TopN', type: 'number', defaultValue: 20 },
      { key: 'genre_id', label: '限定类型', type: 'select', defaultValue: '', options: ALL_GENRES },
    ],
    columns: [
      { key: 'person1_id', label: '演员 1 ID' },
      { key: 'person1_name', label: '演员 1' },
      { key: 'person2_id', label: '演员 2 ID' },
      { key: 'person2_name', label: '演员 2' },
      { key: 'collaboration_count', label: '合作次数', align: 'right', format: 'integer' },
    ],
    sql: `SELECT a.person_id AS person1_id, pa.name AS person1_name,
       b.person_id AS person2_id, pb.name AS person2_name,
       COUNT(DISTINCT a.entity_id) AS collaboration_count
FROM entity_person a
JOIN entity_person b ON a.entity_id = b.entity_id
JOIN person pa ON pa.person_id = a.person_id
JOIN person pb ON pb.person_id = b.person_id
WHERE a.role = 'actor' AND b.role = 'actor'
  AND a.person_id < b.person_id
GROUP BY 1, 2, 3, 4
HAVING COUNT(DISTINCT a.entity_id) >= :min_collaborations
ORDER BY collaboration_count DESC, person1_id
LIMIT :top_n;`,
    profile: 'relation',
  },
  {
    id: 'B10',
    category: '关系',
    title: '导演—演员合作 TopN',
    description: '统计导演与演员在同一作品中的合作次数。',
    params: [
      { key: 'min_collaborations', label: '最少合作次数', type: 'number', defaultValue: 2 },
      { key: 'top_n', label: 'TopN', type: 'number', defaultValue: 20 },
    ],
    columns: [
      { key: 'director_id', label: '导演 ID' },
      { key: 'director_name', label: '导演' },
      { key: 'actor_id', label: '演员 ID' },
      { key: 'actor_name', label: '演员' },
      { key: 'collaboration_count', label: '合作次数', align: 'right', format: 'integer' },
    ],
    sql: `SELECT d.person_id AS director_id, pd.name AS director_name,
       a.person_id AS actor_id, pa.name AS actor_name,
       COUNT(DISTINCT d.entity_id) AS collaboration_count
FROM entity_person d
JOIN entity_person a ON d.entity_id = a.entity_id
JOIN person pd ON pd.person_id = d.person_id
JOIN person pa ON pa.person_id = a.person_id
WHERE d.role = 'director' AND a.role = 'actor'
GROUP BY 1, 2, 3, 4
HAVING COUNT(DISTINCT d.entity_id) >= :min_collaborations
ORDER BY collaboration_count DESC, director_id
LIMIT :top_n;`,
    profile: 'relation',
  },
  {
    id: 'B11',
    category: '评价',
    title: '高分电影 TopN',
    description: '在评论数达到阈值的前提下，按平均评分返回高分作品。',
    params: [
      { key: 'min_reviews', label: '最少评论数', type: 'number', defaultValue: 5 },
      { key: 'min_rating', label: '最低均分', type: 'number', defaultValue: 4.0 },
      { key: 'top_n', label: 'TopN', type: 'number', defaultValue: 20 },
    ],
    columns: [
      { key: 'entity_id', label: '实体 ID' },
      { key: 'display_title', label: '片名' },
      { key: 'year', label: '年份', align: 'right', format: 'year' },
      { key: 'review_count', label: '评论数', align: 'right', format: 'integer' },
      { key: 'avg_rating', label: '平均评分', align: 'right', format: 'decimal' },
    ],
    sql: `SELECT e.entity_id, e.display_title, e.year,
       COUNT(r.review_id) AS review_count,
       ROUND(AVG(r.rating), 2) AS avg_rating
FROM entity e
JOIN entity_product ep USING (entity_id)
JOIN review r USING (asin)
GROUP BY e.entity_id, e.display_title, e.year
HAVING COUNT(r.review_id) >= :min_reviews
   AND AVG(r.rating) >= :min_rating
ORDER BY avg_rating DESC, review_count DESC
LIMIT :top_n;`,
    profile: 'point',
  },
  {
    id: 'B12',
    category: '类型',
    title: '类型 + 年代统计',
    description: '限定类型与年份范围，按年统计作品数、评论量与均分。',
    params: [
      { key: 'genre_id', label: '类型', type: 'select', defaultValue: 'G_DRAMA', options: GENRES },
      { key: 'year_from', label: '起始年份', type: 'number', defaultValue: 1900 },
      { key: 'year_to', label: '结束年份', type: 'number', defaultValue: 2030 },
    ],
    columns: [
      { key: 'year', label: '年份', align: 'right', format: 'year' },
      { key: 'entity_count', label: '实体数', align: 'right', format: 'integer' },
      { key: 'review_count', label: '评论数', align: 'right', format: 'integer' },
      { key: 'avg_rating', label: '平均评分', align: 'right', format: 'decimal' },
    ],
    sql: `SELECT e.year,
       COUNT(DISTINCT e.entity_id) AS entity_count,
       COUNT(r.review_id) AS review_count,
       ROUND(AVG(r.rating), 2) AS avg_rating
FROM entity e
JOIN entity_genre eg USING (entity_id)
LEFT JOIN entity_product ep USING (entity_id)
LEFT JOIN review r USING (asin)
WHERE eg.genre_id = :genre_id
  AND eg.source = 'imdb'
  AND e.year BETWEEN :year_from AND :year_to
GROUP BY e.year
ORDER BY e.year;`,
    profile: 'scan',
  },
  {
    id: 'B13',
    category: '溯源',
    title: '非电影数据量',
    description: '按 v8 分类统计商品构成，说明交付包中非电影数据的规模。',
    params: [],
    columns: [
      { key: 'v8_class', label: 'v8 类别' },
      { key: 'product_count', label: '商品数', align: 'right', format: 'integer' },
      { key: 'share', label: '占比', align: 'right', format: 'percent' },
    ],
    sql: `SELECT v8_class,
       COUNT(*) AS product_count,
       ROUND(COUNT(*) * 1.0 / SUM(COUNT(*)) OVER (), 4) AS share
FROM product
GROUP BY v8_class
ORDER BY product_count DESC, v8_class;`,
    profile: 'scan',
  },
  {
    id: 'B14',
    category: '溯源',
    title: '哈利波特系列溯源',
    description: '从关键词回到系列整体规模与第一部明细，回答“这个数字怎么来的”。',
    params: [
      { key: 'keyword', label: '关键词', type: 'text', defaultValue: 'Harry Potter'  },
    ],
    columns: [
      { key: 'entity_count', label: '实体数', align: 'right', format: 'integer' },
      { key: 'product_count', label: '商品数', align: 'right', format: 'integer' },
      { key: 'review_count', label: '评论数', align: 'right', format: 'integer' },
      { key: 'first_entity_id', label: '第一部 ID' },
      { key: 'first_title', label: '第一部片名' },
      { key: 'first_year', label: '首映年', align: 'right', format: 'year' },
      { key: 'first_version_count', label: '版本数', align: 'right', format: 'integer' },
      { key: 'first_product_count', label: '商品数', align: 'right', format: 'integer' },
      { key: 'first_review_count', label: '评论数', align: 'right', format: 'integer' },
    ],
    sql: `WITH matched AS (
  SELECT entity_id, display_title, year, size FROM entity
  WHERE display_title ILIKE '%' || :keyword || '%'
), totals AS (
  SELECT COUNT(*) AS entity_count,
         (SELECT COUNT(*) FROM entity_product
          WHERE entity_id IN (SELECT entity_id FROM matched)) AS product_count,
         (SELECT COUNT(*) FROM entity_product ep
          JOIN review r ON r.asin = ep.asin
          WHERE ep.entity_id IN (SELECT entity_id FROM matched)) AS review_count
  FROM matched
), first AS (
  SELECT * FROM matched
  ORDER BY year NULLS LAST, display_title, entity_id
  LIMIT 1
)
SELECT t.entity_count, t.product_count, t.review_count,
       f.entity_id AS first_entity_id, f.display_title AS first_title,
       f.year AS first_year, f.size AS first_version_count,
       (SELECT COUNT(*) FROM entity_product ep
        WHERE ep.entity_id = f.entity_id) AS first_product_count,
       (SELECT COUNT(*) FROM entity_product ep
        JOIN review r ON r.asin = ep.asin
        WHERE ep.entity_id = f.entity_id) AS first_review_count
FROM totals t LEFT JOIN first f ON TRUE;`,
    profile: 'point',
  },
  {
    id: 'S01',
    category: '展示',
    title: '实体全景',
    description: '单个作品的全景视图：属性、类型、主创与评论统计。',
    params: [
      { key: 'entity_id', label: '实体 ID / tconst', type: 'text', defaultValue: 'EB000L212HC' },
    ],
    columns: [
      { key: 'entity_id', label: '实体 ID' },
      { key: 'display_title', label: '片名' },
      { key: 'year', label: '年份', align: 'right', format: 'year' },
      { key: 'runtime_minutes', label: '片长', align: 'right', format: 'integer' },
      { key: 'imdb_title_type', label: '类型' },
      { key: 'genres', label: '题材' },
      { key: 'directors', label: '导演' },
      { key: 'cast', label: '主演' },
      { key: 'review_count', label: '评论数', align: 'right', format: 'integer' },
      { key: 'avg_rating', label: '均分', align: 'right', format: 'decimal' },
    ],
    sql: `MATCH (e:Entity {entity_id: $entity_id})
OPTIONAL MATCH (e)-[:HAS_GENRE]->(g:Genre)
OPTIONAL MATCH (e)-[:DIRECTED]-(d:Person)
OPTIONAL MATCH (e)-[:ACTED_IN]-(a:Person)
RETURN e.entity_id, e.display_title, e.year, e.runtime_minutes,
       e.imdb_title_type,
       collect(DISTINCT g.name) AS genres,
       collect(DISTINCT d.name) AS directors,
       collect(DISTINCT a.name) AS cast;`,
    profile: 'point',
  },
  {
    id: 'S02',
    category: '展示',
    title: '类型内演员组合',
    description: '在指定类型内寻找共同出演最多的演员组合。',
    params: [
      { key: 'genre_id', label: '类型', type: 'select', defaultValue: 'G_DRAMA', options: GENRES },
      { key: 'top_n', label: 'TopN', type: 'number', defaultValue: 20 },
    ],
    columns: [
      { key: 'person1_id', label: '演员 1 ID' },
      { key: 'person1_name', label: '演员 1' },
      { key: 'person2_id', label: '演员 2 ID' },
      { key: 'person2_name', label: '演员 2' },
      { key: 'entity_count', label: '合作作品数', align: 'right', format: 'integer' },
      { key: 'review_count', label: '评论总量', align: 'right', format: 'integer' },
    ],
    sql: `MATCH (g:Genre {genre_id: $genre_id})<-[:HAS_GENRE]-(e:Entity)
      <-[:ACTED_IN]-(p1:Person),
      (e)<-[:ACTED_IN]-(p2:Person)
WHERE p1.person_id < p2.person_id
RETURN p1.person_id, p1.name, p2.person_id, p2.name,
       COUNT(DISTINCT e) AS entity_count
ORDER BY entity_count DESC
LIMIT $top_n;`,
    profile: 'relation',
  },
  {
    id: 'S03',
    category: '展示',
    title: '正面评价占比',
    description: '用 rating >= 4 作为正面评价代理，比较作品的好评比例。',
    params: [
      { key: 'genre_id', label: '类型', type: 'select', defaultValue: '', options: ALL_GENRES },
      { key: 'year_from', label: '起始年份', type: 'number', defaultValue: 1900 },
      { key: 'year_to', label: '结束年份', type: 'number', defaultValue: 2030 },
      { key: 'top_n', label: 'TopN', type: 'number', defaultValue: 20 },
    ],
    columns: [
      { key: 'entity_id', label: '实体 ID' },
      { key: 'display_title', label: '片名' },
      { key: 'review_count', label: '评论数', align: 'right', format: 'integer' },
      { key: 'positive_count', label: '正面数', align: 'right', format: 'integer' },
      { key: 'positive_ratio', label: '正面占比', align: 'right', format: 'percent' },
    ],
    sql: `SELECT e.entity_id, e.display_title,
       COUNT(r.review_id) AS review_count,
       SUM(CASE WHEN r.rating >= 4 THEN 1 ELSE 0 END) AS positive_count,
       ROUND(SUM(CASE WHEN r.rating >= 4 THEN 1 ELSE 0 END) * 100.0
             / COUNT(r.review_id), 2) AS positive_ratio
FROM entity e
JOIN entity_product ep USING (entity_id)
JOIN review r USING (asin)
WHERE e.year BETWEEN :year_from AND :year_to
GROUP BY e.entity_id, e.display_title
HAVING COUNT(r.review_id) >= 5
ORDER BY positive_ratio DESC
LIMIT 20;`,
    profile: 'scan',
  },
]

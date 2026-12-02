import type { QueryDef } from '../types'

const GENRES = [
  { value: 'Drama', label: '剧情' },
  { value: 'Comedy', label: '喜剧' },
  { value: 'Action', label: '动作' },
  { value: 'Thriller', label: '惊悚' },
  { value: 'Romance', label: '爱情' },
  { value: 'Horror', label: '恐怖' },
  { value: 'Documentary', label: '纪录片' },
  { value: 'Animation', label: '动画' },
]

const ALL_GENRES = [{ value: '', label: '全部类型' }, ...GENRES]

export const QUERIES: QueryDef[] = [
  {
    id: 'B01',
    category: '时间',
    title: '年度电影数',
    description: '按作品年份统计实体数量，观察电影供给的年度变化。',
    params: [
      { key: 'year_from', label: '起始年份', type: 'number', defaultValue: 2015 },
      { key: 'year_to', label: '结束年份', type: 'number', defaultValue: 2024 },
    ],
    columns: [
      { key: 'year', label: '年份', align: 'right', format: 'year' },
      { key: 'entity_count', label: '实体数', align: 'right', format: 'integer' },
    ],
    rows: [
      { year: 2015, entity_count: 4820 },
      { year: 2016, entity_count: 5012 },
      { year: 2017, entity_count: 5260 },
      { year: 2018, entity_count: 5488 },
      { year: 2019, entity_count: 5634 },
      { year: 2020, entity_count: 4210 },
      { year: 2021, entity_count: 4890 },
      { year: 2022, entity_count: 5320 },
      { year: 2023, entity_count: 5140 },
      { year: 2024, entity_count: 4870 },
    ],
    sql: `SELECT year, COUNT(DISTINCT entity_id) AS entity_count
FROM entity
WHERE year BETWEEN :year_from AND :year_to
GROUP BY year
ORDER BY year;`,
    baseMs: 420,
    profile: 'scan',
  },
  {
    id: 'B02',
    category: '时间',
    title: '年度评论量与均分',
    description: '按评论时间聚合电影评论量与平均评分。',
    params: [
      { key: 'year_from', label: '起始年份', type: 'number', defaultValue: 2015 },
      { key: 'year_to', label: '结束年份', type: 'number', defaultValue: 2024 },
    ],
    columns: [
      { key: 'year', label: '年份', align: 'right', format: 'year' },
      { key: 'review_count', label: '评论数', align: 'right', format: 'integer' },
      { key: 'avg_rating', label: '平均评分', align: 'right', format: 'decimal' },
    ],
    rows: [
      { year: 2015, review_count: 82340, avg_rating: 4.12 },
      { year: 2016, review_count: 91420, avg_rating: 4.08 },
      { year: 2017, review_count: 98760, avg_rating: 4.15 },
      { year: 2018, review_count: 104230, avg_rating: 4.09 },
      { year: 2019, review_count: 112870, avg_rating: 4.18 },
      { year: 2020, review_count: 76120, avg_rating: 4.21 },
      { year: 2021, review_count: 89450, avg_rating: 4.16 },
      { year: 2022, review_count: 102340, avg_rating: 4.11 },
      { year: 2023, review_count: 118760, avg_rating: 4.07 },
      { year: 2024, review_count: 126450, avg_rating: 4.13 },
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
    baseMs: 860,
    profile: 'scan',
  },
  {
    id: 'B03',
    category: '时间',
    title: '月度 / 季度评论量',
    description: '固定某一年，按月或按季度拆分电影评论量。',
    params: [
      { key: 'year', label: '年份', type: 'number', defaultValue: 2024 },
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
    rows: [
      { period: '2024-01', review_count: 8420 },
      { period: '2024-02', review_count: 7910 },
      { period: '2024-03', review_count: 9100 },
      { period: '2024-04', review_count: 8760 },
      { period: '2024-05', review_count: 10240 },
      { period: '2024-06', review_count: 11320 },
      { period: '2024-07', review_count: 12480 },
      { period: '2024-08', review_count: 11890 },
      { period: '2024-09', review_count: 10640 },
      { period: '2024-10', review_count: 9870 },
      { period: '2024-11', review_count: 11240 },
      { period: '2024-12', review_count: 12150 },
    ],
    sql: `SELECT DATE_TRUNC(:granularity, r.review_date) AS period,
       COUNT(*) AS review_count
FROM review r
JOIN product p USING (asin)
WHERE p.v8_class = 'movie'
  AND EXTRACT(YEAR FROM r.review_date) = :year
GROUP BY 1
ORDER BY 1;`,
    baseMs: 310,
    profile: 'scan',
  },
  {
    id: 'B04',
    category: '时间',
    title: '周几评论量',
    description: '按星期几统计电影评论量，观察观影讨论的周期性。',
    params: [
      { key: 'year_from', label: '起始年份', type: 'number', defaultValue: 2015 },
      { key: 'year_to', label: '结束年份', type: 'number', defaultValue: 2024 },
    ],
    columns: [
      { key: 'weekday', label: '星期', align: 'right', format: 'integer' },
      { key: 'review_count', label: '评论数', align: 'right', format: 'integer' },
    ],
    rows: [
      { weekday: 1, review_count: 152340 },
      { weekday: 2, review_count: 148900 },
      { weekday: 3, review_count: 151200 },
      { weekday: 4, review_count: 149870 },
      { weekday: 5, review_count: 158430 },
      { weekday: 6, review_count: 182340 },
      { weekday: 7, review_count: 176890 },
    ],
    sql: `SELECT EXTRACT(ISODOW FROM r.review_date) AS weekday,
       COUNT(*) AS review_count
FROM review r
JOIN product p USING (asin)
WHERE p.v8_class = 'movie'
  AND EXTRACT(YEAR FROM r.review_date) BETWEEN :year_from AND :year_to
GROUP BY 1
ORDER BY 1;`,
    baseMs: 290,
    profile: 'scan',
  },
  {
    id: 'B05',
    category: '片名',
    title: '片名检索与版本数',
    description: '按关键词检索作品，返回版本数、商品数与评论量。',
    params: [
      { key: 'keyword', label: '关键词', type: 'text', defaultValue: 'Harry Potter' },
      { key: 'limit', label: '返回条数', type: 'number', defaultValue: 10 },
    ],
    columns: [
      { key: 'entity_id', label: '实体 ID' },
      { key: 'display_title', label: '片名' },
      { key: 'year', label: '年份', align: 'right', format: 'year' },
      { key: 'version_count', label: '版本数', align: 'right', format: 'integer' },
      { key: 'product_count', label: '商品数', align: 'right', format: 'integer' },
      { key: 'review_count', label: '评论数', align: 'right', format: 'integer' },
    ],
    rows: [
      { entity_id: 'tt0241527', display_title: "Harry Potter and the Sorcerer's Stone", year: 2001, version_count: 42, product_count: 38, review_count: 12400 },
      { entity_id: 'tt0295297', display_title: 'Harry Potter and the Chamber of Secrets', year: 2002, version_count: 34, product_count: 29, review_count: 9120 },
      { entity_id: 'tt0304141', display_title: 'Harry Potter and the Prisoner of Azkaban', year: 2004, version_count: 36, product_count: 31, review_count: 9870 },
      { entity_id: 'tt0373889', display_title: 'Harry Potter and the Goblet of Fire', year: 2005, version_count: 33, product_count: 28, review_count: 10450 },
      { entity_id: 'tt0417741', display_title: 'Harry Potter and the Order of the Phoenix', year: 2007, version_count: 31, product_count: 26, review_count: 8930 },
      { entity_id: 'tt0926084', display_title: 'Harry Potter and the Deathly Hallows: Part 1', year: 2010, version_count: 29, product_count: 25, review_count: 8120 },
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
    baseMs: 120,
    profile: 'point',
  },
  {
    id: 'B06',
    category: '人物',
    title: '导演作品数',
    description: '按人物查询导演作品数量，可切换严格 IMDb 口径。',
    params: [
      { key: 'person_name', label: '人物姓名', type: 'text', defaultValue: 'Christopher Nolan' },
      { key: 'strict', label: '严格口径', type: 'boolean', defaultValue: true },
    ],
    columns: [
      { key: 'person_id', label: '人物 ID' },
      { key: 'name', label: '姓名' },
      { key: 'directed_count', label: '导演作品数', align: 'right', format: 'integer' },
    ],
    rows: [{ person_id: 'nm0634240', name: 'Christopher Nolan', directed_count: 12 }],
    sql: `SELECT p.person_id, p.name, COUNT(DISTINCT ep.entity_id) AS directed_count
FROM person p
JOIN entity_person ep USING (person_id)
WHERE p.name = :person_name
  AND ep.role = 'director'
  AND (:strict = FALSE OR ep.sources IN ('imdb', 'imdb,page'))
GROUP BY p.person_id, p.name;`,
    baseMs: 45,
    profile: 'point',
  },
  {
    id: 'B07',
    category: '人物',
    title: '演员参演 / 主演作品数',
    description: '分别统计全部参演与主演作品数，主演用 billing order 前 5 作为代理。',
    params: [
      { key: 'person_name', label: '人物姓名', type: 'text', defaultValue: 'Tom Hanks' },
      { key: 'strict', label: '严格口径', type: 'boolean', defaultValue: true },
    ],
    columns: [
      { key: 'person_id', label: '人物 ID' },
      { key: 'name', label: '姓名' },
      { key: 'acted_count', label: '参演作品数', align: 'right', format: 'integer' },
      { key: 'lead_count', label: '主演作品数', align: 'right', format: 'integer' },
    ],
    rows: [{ person_id: 'nm0000158', name: 'Tom Hanks', acted_count: 96, lead_count: 41 }],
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
    baseMs: 52,
    profile: 'point',
  },
  {
    id: 'B08',
    category: '类型',
    title: '类型电影数',
    description: '按类型统计作品数量，严格口径只使用 IMDb 来源。',
    params: [
      { key: 'genre_id', label: '类型', type: 'select', defaultValue: '', options: ALL_GENRES },
      { key: 'strict', label: '严格口径', type: 'boolean', defaultValue: true },
    ],
    columns: [
      { key: 'genre_id', label: '类型 ID' },
      { key: 'name_zh', label: '类型' },
      { key: 'entity_count', label: '实体数', align: 'right', format: 'integer' },
    ],
    rows: [
      { genre_id: 'Drama', name_zh: '剧情', entity_count: 48210 },
      { genre_id: 'Comedy', name_zh: '喜剧', entity_count: 36420 },
      { genre_id: 'Action', name_zh: '动作', entity_count: 28140 },
      { genre_id: 'Thriller', name_zh: '惊悚', entity_count: 19870 },
      { genre_id: 'Romance', name_zh: '爱情', entity_count: 17650 },
      { genre_id: 'Horror', name_zh: '恐怖', entity_count: 12480 },
      { genre_id: 'Documentary', name_zh: '纪录片', entity_count: 9840 },
      { genre_id: 'Animation', name_zh: '动画', entity_count: 7620 },
    ],
    sql: `SELECT g.genre_id, g.name_zh, COUNT(DISTINCT eg.entity_id) AS entity_count
FROM genre_dim g
JOIN entity_genre eg USING (genre_id)
WHERE (:genre_id = '' OR g.genre_id = :genre_id)
  AND (:strict = FALSE OR eg.source = 'imdb')
GROUP BY g.genre_id, g.name_zh
ORDER BY entity_count DESC;`,
    baseMs: 380,
    profile: 'scan',
  },
  {
    id: 'B09',
    category: '关系',
    title: '演员—演员合作 TopN',
    description: '统计共同出演同一作品的演员对，按合作次数排序。',
    params: [
      { key: 'min_collaborations', label: '最少合作次数', type: 'number', defaultValue: 3 },
      { key: 'top_n', label: 'TopN', type: 'number', defaultValue: 10 },
      { key: 'genre_id', label: '限定类型', type: 'select', defaultValue: '', options: ALL_GENRES },
    ],
    columns: [
      { key: 'person1_id', label: '演员 1 ID' },
      { key: 'person1_name', label: '演员 1' },
      { key: 'person2_id', label: '演员 2 ID' },
      { key: 'person2_name', label: '演员 2' },
      { key: 'collaboration_count', label: '合作次数', align: 'right', format: 'integer' },
    ],
    rows: [
      { person1_id: 'nm0000158', person1_name: 'Tom Hanks', person2_id: 'nm0000212', person2_name: 'Meg Ryan', collaboration_count: 5 },
      { person1_id: 'nm0000138', person1_name: 'Leonardo DiCaprio', person2_id: 'nm0000134', person2_name: 'Robert De Niro', collaboration_count: 4 },
      { person1_id: 'nm0000093', person1_name: 'Brad Pitt', person2_id: 'nm0000151', person2_name: 'Morgan Freeman', collaboration_count: 4 },
      { person1_id: 'nm0000136', person1_name: 'Johnny Depp', person2_id: 'nm0000307', person2_name: 'Helena Bonham Carter', collaboration_count: 4 },
      { person1_id: 'nm0000354', person1_name: 'Matt Damon', person2_id: 'nm0000174', person2_name: 'Ben Affleck', collaboration_count: 3 },
      { person1_id: 'nm0000168', person1_name: 'Samuel L. Jackson', person2_id: 'nm0000237', person2_name: 'John Travolta', collaboration_count: 3 },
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
    baseMs: 1240,
    profile: 'relation',
  },
  {
    id: 'B10',
    category: '关系',
    title: '导演—演员合作 TopN',
    description: '统计导演与演员在同一作品中的合作次数。',
    params: [
      { key: 'min_collaborations', label: '最少合作次数', type: 'number', defaultValue: 3 },
      { key: 'top_n', label: 'TopN', type: 'number', defaultValue: 10 },
    ],
    columns: [
      { key: 'director_id', label: '导演 ID' },
      { key: 'director_name', label: '导演' },
      { key: 'actor_id', label: '演员 ID' },
      { key: 'actor_name', label: '演员' },
      { key: 'collaboration_count', label: '合作次数', align: 'right', format: 'integer' },
    ],
    rows: [
      { director_id: 'nm0000217', director_name: 'Martin Scorsese', actor_id: 'nm0000134', actor_name: 'Robert De Niro', collaboration_count: 8 },
      { director_id: 'nm0000233', director_name: 'Quentin Tarantino', actor_id: 'nm0000168', actor_name: 'Samuel L. Jackson', collaboration_count: 6 },
      { director_id: 'nm0000229', director_name: 'Steven Spielberg', actor_id: 'nm0000158', actor_name: 'Tom Hanks', collaboration_count: 5 },
      { director_id: 'nm0634240', director_name: 'Christopher Nolan', actor_id: 'nm0000138', actor_name: 'Leonardo DiCaprio', collaboration_count: 4 },
      { director_id: 'nm0634240', director_name: 'Christopher Nolan', actor_id: 'nm0000288', actor_name: 'Christian Bale', collaboration_count: 4 },
      { director_id: 'nm0000399', director_name: 'David Fincher', actor_id: 'nm0000093', actor_name: 'Brad Pitt', collaboration_count: 3 },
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
    baseMs: 980,
    profile: 'relation',
  },
  {
    id: 'B11',
    category: '评价',
    title: '高分电影 TopN',
    description: '在评论数达到阈值的前提下，按平均评分返回高分作品。',
    params: [
      { key: 'min_reviews', label: '最少评论数', type: 'number', defaultValue: 50 },
      { key: 'min_rating', label: '最低均分', type: 'number', defaultValue: 8 },
      { key: 'top_n', label: 'TopN', type: 'number', defaultValue: 10 },
    ],
    columns: [
      { key: 'entity_id', label: '实体 ID' },
      { key: 'display_title', label: '片名' },
      { key: 'year', label: '年份', align: 'right', format: 'year' },
      { key: 'review_count', label: '评论数', align: 'right', format: 'integer' },
      { key: 'avg_rating', label: '平均评分', align: 'right', format: 'decimal' },
    ],
    rows: [
      { entity_id: 'tt0111161', display_title: 'The Shawshank Redemption', year: 1994, review_count: 2450, avg_rating: 9.28 },
      { entity_id: 'tt0068646', display_title: 'The Godfather', year: 1972, review_count: 1980, avg_rating: 9.21 },
      { entity_id: 'tt0468569', display_title: 'The Dark Knight', year: 2008, review_count: 2310, avg_rating: 9.05 },
      { entity_id: 'tt0167260', display_title: 'The Lord of the Rings: The Return of the King', year: 2003, review_count: 1870, avg_rating: 8.98 },
      { entity_id: 'tt0108052', display_title: "Schindler's List", year: 1993, review_count: 1420, avg_rating: 8.91 },
      { entity_id: 'tt0120737', display_title: 'The Lord of the Rings: The Fellowship of the Ring', year: 2001, review_count: 1930, avg_rating: 8.87 },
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
    baseMs: 720,
    profile: 'point',
  },
  {
    id: 'B12',
    category: '类型',
    title: '类型 + 年代统计',
    description: '限定类型与年份范围，按年统计作品数、评论量与均分。',
    params: [
      { key: 'genre_id', label: '类型', type: 'select', defaultValue: 'Drama', options: GENRES },
      { key: 'year_from', label: '起始年份', type: 'number', defaultValue: 2010 },
      { key: 'year_to', label: '结束年份', type: 'number', defaultValue: 2024 },
    ],
    columns: [
      { key: 'year', label: '年份', align: 'right', format: 'year' },
      { key: 'entity_count', label: '实体数', align: 'right', format: 'integer' },
      { key: 'review_count', label: '评论数', align: 'right', format: 'integer' },
      { key: 'avg_rating', label: '平均评分', align: 'right', format: 'decimal' },
    ],
    rows: [
      { year: 2017, entity_count: 3120, review_count: 68420, avg_rating: 4.02 },
      { year: 2018, entity_count: 3260, review_count: 72110, avg_rating: 4.06 },
      { year: 2019, entity_count: 3410, review_count: 75890, avg_rating: 4.09 },
      { year: 2020, entity_count: 2480, review_count: 51240, avg_rating: 4.12 },
      { year: 2021, entity_count: 2960, review_count: 60310, avg_rating: 4.08 },
      { year: 2022, entity_count: 3150, review_count: 66980, avg_rating: 4.04 },
      { year: 2023, entity_count: 3080, review_count: 71240, avg_rating: 4.01 },
      { year: 2024, entity_count: 2890, review_count: 74650, avg_rating: 4.05 },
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
    baseMs: 640,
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
    rows: [
      { v8_class: 'movie', product_count: 160584, share: 63.46 },
      { v8_class: 'not_applicable', product_count: 40609, share: 16.05 },
      { v8_class: 'non_movie', product_count: 28800, share: 11.38 },
      { v8_class: 'series', product_count: 8271, share: 3.27 },
      { v8_class: 'concert_or_other', product_count: 8086, share: 3.2 },
      { v8_class: 'collection', product_count: 4442, share: 1.76 },
      { v8_class: 'uncertain', product_count: 2267, share: 0.9 },
    ],
    sql: `SELECT v8_class,
       COUNT(*) AS product_count,
       ROUND(COUNT(*) * 100.0 / SUM(COUNT(*)) OVER (), 2) AS share
FROM product
GROUP BY v8_class
ORDER BY product_count DESC;`,
    baseMs: 210,
    profile: 'scan',
  },
  {
    id: 'B14',
    category: '溯源',
    title: '哈利波特系列溯源',
    description: '从关键词回到系列整体规模与第一部明细，回答“这个数字怎么来的”。',
    params: [
      { key: 'keyword', label: '关键词', type: 'text', defaultValue: 'Harry Potter' },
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
    rows: [
      {
        entity_count: 11,
        product_count: 96,
        review_count: 24830,
        first_entity_id: 'tt0241527',
        first_title: "Harry Potter and the Sorcerer's Stone",
        first_year: 2001,
        first_version_count: 42,
        first_product_count: 38,
        first_review_count: 12400,
      },
    ],
    sql: `WITH matched AS (
  SELECT * FROM entity
  WHERE display_title ILIKE '%' || :keyword || '%'
), first AS (
  SELECT * FROM matched
  ORDER BY year NULLS LAST, display_title
  LIMIT 1
)
SELECT (SELECT COUNT(*) FROM matched) AS entity_count,
       (SELECT COUNT(*) FROM entity_product
        WHERE entity_id IN (SELECT entity_id FROM matched)) AS product_count,
       (SELECT COUNT(*) FROM review
        WHERE asin IN (SELECT asin FROM entity_product
                       WHERE entity_id IN (SELECT entity_id FROM matched))) AS review_count,
       (SELECT entity_id FROM first) AS first_entity_id,
       (SELECT display_title FROM first) AS first_title,
       (SELECT year FROM first) AS first_year,
       (SELECT size FROM first) AS first_version_count;`,
    baseMs: 160,
    profile: 'point',
  },
  {
    id: 'S01',
    category: '展示',
    title: '实体全景',
    description: '单个作品的全景视图：属性、类型、主创与评论统计。',
    params: [
      { key: 'entity_id', label: '实体 ID / tconst', type: 'text', defaultValue: 'tt0241527' },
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
    rows: [
      {
        entity_id: 'tt0241527',
        display_title: "Harry Potter and the Sorcerer's Stone",
        year: 2001,
        runtime_minutes: 152,
        imdb_title_type: 'movie',
        genres: '["Adventure","Family","Fantasy"]',
        directors: '["Chris Columbus"]',
        cast: '["Daniel Radcliffe","Rupert Grint","Emma Watson"]',
        review_count: 12400,
        avg_rating: 4.42,
      },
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
    baseMs: 80,
    profile: 'point',
  },
  {
    id: 'S02',
    category: '展示',
    title: '类型内演员组合',
    description: '在指定类型内寻找共同出演最多的演员组合。',
    params: [
      { key: 'genre_id', label: '类型', type: 'select', defaultValue: 'Drama', options: GENRES },
      { key: 'top_n', label: 'TopN', type: 'number', defaultValue: 10 },
    ],
    columns: [
      { key: 'person1_id', label: '演员 1 ID' },
      { key: 'person1_name', label: '演员 1' },
      { key: 'person2_id', label: '演员 2 ID' },
      { key: 'person2_name', label: '演员 2' },
      { key: 'entity_count', label: '合作作品数', align: 'right', format: 'integer' },
      { key: 'review_count', label: '评论总量', align: 'right', format: 'integer' },
    ],
    rows: [
      { person1_id: 'nm0000138', person1_name: 'Leonardo DiCaprio', person2_id: 'nm0000134', person2_name: 'Robert De Niro', entity_count: 4, review_count: 18600 },
      { person1_id: 'nm0000093', person1_name: 'Brad Pitt', person2_id: 'nm0000151', person2_name: 'Morgan Freeman', entity_count: 4, review_count: 15240 },
      { person1_id: 'nm0000158', person1_name: 'Tom Hanks', person2_id: 'nm0000212', person2_name: 'Meg Ryan', entity_count: 5, review_count: 12880 },
      { person1_id: 'nm0000168', person1_name: 'Samuel L. Jackson', person2_id: 'nm0000237', person2_name: 'John Travolta', entity_count: 3, review_count: 9840 },
      { person1_id: 'nm0000354', person1_name: 'Matt Damon', person2_id: 'nm0000174', person2_name: 'Ben Affleck', entity_count: 3, review_count: 7620 },
    ],
    sql: `MATCH (g:Genre {genre_id: $genre_id})<-[:HAS_GENRE]-(e:Entity)
      <-[:ACTED_IN]-(p1:Person),
      (e)<-[:ACTED_IN]-(p2:Person)
WHERE p1.person_id < p2.person_id
RETURN p1.person_id, p1.name, p2.person_id, p2.name,
       COUNT(DISTINCT e) AS entity_count
ORDER BY entity_count DESC
LIMIT $top_n;`,
    baseMs: 560,
    profile: 'relation',
  },
  {
    id: 'S03',
    category: '展示',
    title: '正面评价占比',
    description: '用 rating >= 4 作为正面评价代理，比较作品的好评比例。',
    params: [
      { key: 'genre_id', label: '类型', type: 'select', defaultValue: '', options: ALL_GENRES },
      { key: 'year_from', label: '起始年份', type: 'number', defaultValue: 2010 },
      { key: 'year_to', label: '结束年份', type: 'number', defaultValue: 2024 },
    ],
    columns: [
      { key: 'entity_id', label: '实体 ID' },
      { key: 'display_title', label: '片名' },
      { key: 'review_count', label: '评论数', align: 'right', format: 'integer' },
      { key: 'positive_count', label: '正面数', align: 'right', format: 'integer' },
      { key: 'positive_ratio', label: '正面占比', align: 'right', format: 'percent' },
    ],
    rows: [
      { entity_id: 'tt0111161', display_title: 'The Shawshank Redemption', review_count: 2450, positive_count: 2310, positive_ratio: 94.29 },
      { entity_id: 'tt0068646', display_title: 'The Godfather', review_count: 1980, positive_count: 1820, positive_ratio: 91.92 },
      { entity_id: 'tt0468569', display_title: 'The Dark Knight', review_count: 2310, positive_count: 2100, positive_ratio: 90.91 },
      { entity_id: 'tt0167260', display_title: 'The Lord of the Rings: The Return of the King', review_count: 1870, positive_count: 1680, positive_ratio: 89.84 },
      { entity_id: 'tt0108052', display_title: "Schindler's List", review_count: 1420, positive_count: 1260, positive_ratio: 88.73 },
      { entity_id: 'tt0120737', display_title: 'The Lord of the Rings: The Fellowship of the Ring', review_count: 1930, positive_count: 1700, positive_ratio: 88.08 },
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
    baseMs: 690,
    profile: 'scan',
  },
]

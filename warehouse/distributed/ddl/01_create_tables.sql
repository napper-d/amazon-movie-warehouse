-- =====================================================================
-- 分布式数仓 DDL（Hive 3.x / Spark SQL 兼容语法）
-- 负责人：R3
-- 数据源：交付包 20261202，字段与类型已用 PRAGMA table_info 核对
--
-- 引擎：Spark 3.5.10（local 模式 + 内置 catalog）
-- 设计要点见 docs/04_存储设计/分布式.md：
--   1. 全部为外部表 + Parquet
--   2. review 按 review_year / review_month 二级分区（191.6 万行，最大表）
--   3. person / person_alias 按 person_id 分桶 16
--      entity_person 按 entity_id 分桶 16
--   4. 小维表不分区不分桶
--
-- 注意：LOCATION 中的 __DATA_ROOT__ 由 init_tables.py 在执行前替换为
--       仓库内绝对路径，避免在 DDL 中硬编码本机路径。
-- =====================================================================

CREATE DATABASE IF NOT EXISTS movie_dw
  COMMENT '电影数据仓库 - 分布式（Hive/Spark）';

USE movie_dw;

-- ---------------------------------------------------------------------
-- 1. 类型维度（27 行，8 列）
-- ---------------------------------------------------------------------
CREATE EXTERNAL TABLE IF NOT EXISTS genre_dim (
  genre_id    STRING,
  code        STRING,
  name_en     STRING,
  name_zh     STRING,
  parent_id   STRING,
  definition  STRING,
  scope_note  STRING,
  status      STRING
)
USING PARQUET
LOCATION '__DATA_ROOT__/genre_dim'
TBLPROPERTIES ('parquet.compression' = 'snappy');

-- ---------------------------------------------------------------------
-- 2. 商品表（253,059 行，15 列）
--    按 v8_class 分区：B02–B04 过滤 movie 时只读一个分区
-- ---------------------------------------------------------------------
CREATE EXTERNAL TABLE IF NOT EXISTS product (
  asin               STRING,
  title              STRING,
  page_status        STRING,
  v8_confidence      STRING,
  category_l1        STRING,
  category_path      STRING,
  media_format       STRING,
  runtime_minutes    DOUBLE,
  tconst             STRING,
  imdb_match_status  STRING,
  director_count     BIGINT,
  actor_count        BIGINT,
  genre_count        BIGINT
)
USING PARQUET
PARTITIONED BY (v8_class STRING)
LOCATION '__DATA_ROOT__/product'
TBLPROPERTIES ('parquet.compression' = 'snappy');

-- ---------------------------------------------------------------------
-- 3. 评论事实表（1,916,021 行，11 列）
--    按 review_year / review_month 二级分区：
--      B02 年度评论量  -> 年分区裁剪
--      B03 月度/季度    -> 年+月分区裁剪
--      B04 周几         -> 无法裁剪，作为对照组
-- ---------------------------------------------------------------------
CREATE EXTERNAL TABLE IF NOT EXISTS review (
  review_id        BIGINT,
  asin             STRING,
  reviewer_id      STRING,
  profile_name     STRING,
  rating           DOUBLE,
  review_date      DATE,
  summary          STRING,
  body             STRING,
  helpful_yes      BIGINT,
  helpful_total    BIGINT,
  duplicate_count  BIGINT
)
USING PARQUET
PARTITIONED BY (review_year INT, review_month INT)
LOCATION '__DATA_ROOT__/review'
TBLPROPERTIES ('parquet.compression' = 'snappy');

-- ---------------------------------------------------------------------
-- 4. 实体表（109,402 行，14 列）
-- ---------------------------------------------------------------------
CREATE EXTERNAL TABLE IF NOT EXISTS entity (
  entity_id            STRING,
  tconst               STRING,
  size                 BIGINT,
  method               STRING,
  confidence           STRING,
  representative_asin  STRING,
  display_title        STRING,
  year                 BIGINT,
  year_conflict        BIGINT,
  runtime_minutes      DOUBLE,
  imdb_title_type      STRING,
  genre_count          BIGINT,
  person_count         BIGINT,
  has_imdb_credit      BIGINT
)
USING PARQUET
LOCATION '__DATA_ROOT__/entity'
TBLPROPERTIES ('parquet.compression' = 'snappy');

-- ---------------------------------------------------------------------
-- 5. 桥表
-- ---------------------------------------------------------------------

-- 实体—商品（160,584 行；asin 是主键，一个商品只归属一个实体）
CREATE EXTERNAL TABLE IF NOT EXISTS entity_product (
  asin       STRING,
  entity_id  STRING
)
USING PARQUET
LOCATION '__DATA_ROOT__/entity_product'
TBLPROPERTIES ('parquet.compression' = 'snappy');

-- 商品—类型（235,868 行；主键 asin+genre_id+source）
CREATE EXTERNAL TABLE IF NOT EXISTS product_genre (
  asin      STRING,
  genre_id  STRING,
  source    STRING
)
USING PARQUET
LOCATION '__DATA_ROOT__/product_genre'
TBLPROPERTIES ('parquet.compression' = 'snappy');

-- 实体—类型（140,479 行；主键 entity_id+genre_id+source）
CREATE EXTERNAL TABLE IF NOT EXISTS entity_genre (
  entity_id  STRING,
  genre_id   STRING,
  source     STRING
)
USING PARQUET
LOCATION '__DATA_ROOT__/entity_genre'
TBLPROPERTIES ('parquet.compression' = 'snappy');

-- ---------------------------------------------------------------------
-- 6. 人物表（226,220 行，6 列）
--    分桶说明：导出的 Parquet 未按 16 桶组织，声明 CLUSTERED BY 会触发
--    INVALID_BUCKET_FILE。分桶作为 optimization/ 里的独立实验。
-- ---------------------------------------------------------------------
CREATE EXTERNAL TABLE IF NOT EXISTS person (
  person_id        STRING,
  name             STRING,
  name_key         STRING,
  source           STRING,
  name_form        STRING,
  imdb_name_match  BIGINT
)
USING PARQUET
LOCATION '__DATA_ROOT__/person'
TBLPROPERTIES ('parquet.compression' = 'snappy');

-- 人物别名（231,643 行，5 列）
-- 分桶说明：导出的 Parquet 未按 16 桶组织，声明 CLUSTERED BY 会触发
-- INVALID_BUCKET_FILE。分桶作为 optimization/ 里的独立实验（rebuild_bucketed）。
CREATE EXTERNAL TABLE IF NOT EXISTS person_alias (
  person_id  STRING,
  raw_name   STRING,
  name_key   STRING,
  source     STRING,
  name_form  STRING
)
USING PARQUET
LOCATION '__DATA_ROOT__/person_alias'
TBLPROPERTIES ('parquet.compression' = 'snappy');

-- 实体—人物（583,641 行，10 列）
-- 注意 ordering 是 TEXT，主演判定必须 CAST(ordering AS INT)
CREATE EXTERNAL TABLE IF NOT EXISTS entity_person (
  entity_id         STRING,
  person_id         STRING,
  role              STRING,
  sources           STRING,
  confidence        STRING,
  link_method       STRING,
  page_link_method  STRING,
  via_asin          STRING,
  ordering          STRING,
  character         STRING
)
USING PARQUET
LOCATION '__DATA_ROOT__/entity_person'
TBLPROPERTIES ('parquet.compression' = 'snappy');

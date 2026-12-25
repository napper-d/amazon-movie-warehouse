-- =====================================================================
-- 跨语言片名检索扩展表（extended/full 9169）
-- 数据由 load/load_title_lookup.py 从 title_lookup.csv 写出 Parquet；
-- 一行是「规范化片名键 -> 作品实体」的一条映射，主键
-- (normalized_title, entity_id)。表在 B05 中用于中文别名精确匹配。
-- =====================================================================
CREATE EXTERNAL TABLE IF NOT EXISTS movie_dw.title_lookup_9169 (
  normalized_title  STRING,
  entity_id         STRING,
  alias_title       STRING,
  tconst            STRING,
  source            STRING
)
USING PARQUET
LOCATION '__DATA_ROOT__/title_lookup_9169'
TBLPROPERTIES ('parquet.compression' = 'snappy');

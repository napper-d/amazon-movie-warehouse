-- =====================================================================
-- 跨语言片名查询扩展表（extended/full 9169，PostgreSQL）
-- 数据由 warehouse/relational/load/load_title_lookup.py 从
-- title_lookup.csv 校验后导入；一行是「规范化片名键 -> 作品实体」映射。
-- 联合主键防重，entity_id 外键保证作品在现有全量实体表中。
-- 默认 schema 为 relational_full，装载脚本会按目标 schema 渲染。
-- =====================================================================
CREATE TABLE IF NOT EXISTS relational_full.title_lookup_9169 (
    normalized_title TEXT NOT NULL,
    entity_id TEXT NOT NULL REFERENCES relational_full.entity (entity_id),
    alias_title TEXT NOT NULL,
    tconst TEXT NOT NULL,
    source TEXT NOT NULL,
    PRIMARY KEY (normalized_title, entity_id)
);

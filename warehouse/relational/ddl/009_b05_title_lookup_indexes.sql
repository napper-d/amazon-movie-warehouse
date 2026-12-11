CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public;

CREATE INDEX IF NOT EXISTS entity_display_title_trgm
    ON relational_full.entity
    USING gin (lower(display_title COLLATE "C") public.gin_trgm_ops);

CREATE INDEX IF NOT EXISTS entity_product_entity_id_idx
    ON relational_full.entity_product (entity_id);

ANALYZE relational_full.entity;
ANALYZE relational_full.entity_product;

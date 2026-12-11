CREATE SCHEMA IF NOT EXISTS relational_sample;

CREATE TABLE IF NOT EXISTS relational_sample.dim_entity (
    entity_id TEXT PRIMARY KEY,
    display_title TEXT NOT NULL,
    year INTEGER,
    size INTEGER NOT NULL
);

ALTER TABLE relational_sample.dim_entity ADD COLUMN IF NOT EXISTS size INTEGER;

CREATE TABLE IF NOT EXISTS relational_sample.bridge_entity_product (
    asin TEXT PRIMARY KEY,
    entity_id TEXT NOT NULL REFERENCES relational_sample.dim_entity (entity_id)
);

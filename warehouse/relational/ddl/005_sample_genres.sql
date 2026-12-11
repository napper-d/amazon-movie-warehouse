CREATE SCHEMA IF NOT EXISTS relational_sample;

CREATE TABLE IF NOT EXISTS relational_sample.dim_genre (
    genre_id TEXT PRIMARY KEY,
    name_zh TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS relational_sample.bridge_entity_genre (
    entity_id TEXT NOT NULL,
    genre_id TEXT NOT NULL REFERENCES relational_sample.dim_genre (genre_id),
    source TEXT NOT NULL,
    PRIMARY KEY (entity_id, genre_id, source)
);

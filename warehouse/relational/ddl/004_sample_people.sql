CREATE SCHEMA IF NOT EXISTS relational_sample;

CREATE TABLE IF NOT EXISTS relational_sample.dim_person (
    person_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    name_key TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS relational_sample.bridge_entity_person (
    entity_id TEXT NOT NULL,
    person_id TEXT NOT NULL REFERENCES relational_sample.dim_person (person_id),
    role TEXT NOT NULL,
    sources TEXT NOT NULL,
    ordering TEXT,
    PRIMARY KEY (entity_id, person_id, role)
);

ALTER TABLE relational_sample.bridge_entity_person ADD COLUMN IF NOT EXISTS ordering TEXT;

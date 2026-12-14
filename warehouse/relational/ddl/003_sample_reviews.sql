CREATE SCHEMA IF NOT EXISTS relational_sample;

CREATE TABLE IF NOT EXISTS relational_sample.dim_product (
    asin TEXT PRIMARY KEY,
    v8_class TEXT NOT NULL,
    title TEXT,
    media_format TEXT
);

CREATE TABLE IF NOT EXISTS relational_sample.fact_review (
    review_id BIGINT PRIMARY KEY,
    asin TEXT NOT NULL REFERENCES relational_sample.dim_product (asin),
    review_date DATE,
    rating NUMERIC
);

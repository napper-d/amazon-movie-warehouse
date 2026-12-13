CREATE SCHEMA IF NOT EXISTS relational_full;

CREATE TABLE IF NOT EXISTS relational_full.genre_dim (
    genre_id TEXT PRIMARY KEY,
    code TEXT NOT NULL,
    name_en TEXT NOT NULL,
    name_zh TEXT NOT NULL,
    parent_id TEXT,
    definition TEXT NOT NULL,
    scope_note TEXT NOT NULL,
    status TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS relational_full.product (
    asin TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    page_status TEXT NOT NULL,
    v8_class TEXT NOT NULL,
    v8_confidence TEXT,
    category_l1 TEXT,
    category_path TEXT,
    media_format TEXT,
    runtime_minutes DOUBLE PRECISION,
    tconst TEXT,
    imdb_match_status TEXT NOT NULL,
    director_count INTEGER NOT NULL,
    actor_count INTEGER NOT NULL,
    genre_count INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS relational_full.entity (
    entity_id TEXT PRIMARY KEY,
    tconst TEXT,
    size INTEGER NOT NULL,
    method TEXT NOT NULL,
    confidence TEXT NOT NULL,
    representative_asin TEXT NOT NULL REFERENCES relational_full.product (asin),
    display_title TEXT NOT NULL,
    year INTEGER,
    year_conflict INTEGER NOT NULL,
    runtime_minutes DOUBLE PRECISION,
    imdb_title_type TEXT,
    genre_count INTEGER NOT NULL,
    person_count INTEGER NOT NULL,
    has_imdb_credit INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS relational_full.person (
    person_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    name_key TEXT NOT NULL,
    source TEXT NOT NULL,
    name_form TEXT NOT NULL,
    imdb_name_match INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS relational_full.review (
    review_id BIGINT PRIMARY KEY,
    asin TEXT NOT NULL REFERENCES relational_full.product (asin),
    reviewer_id TEXT NOT NULL,
    profile_name TEXT,
    rating DOUBLE PRECISION,
    review_date TEXT,
    summary TEXT NOT NULL,
    body TEXT NOT NULL,
    helpful_yes INTEGER,
    helpful_total INTEGER,
    duplicate_count INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS relational_full.entity_product (
    asin TEXT PRIMARY KEY REFERENCES relational_full.product (asin),
    entity_id TEXT NOT NULL REFERENCES relational_full.entity (entity_id)
);

CREATE TABLE IF NOT EXISTS relational_full.product_genre (
    asin TEXT NOT NULL REFERENCES relational_full.product (asin),
    genre_id TEXT NOT NULL REFERENCES relational_full.genre_dim (genre_id),
    source TEXT NOT NULL,
    PRIMARY KEY (asin, genre_id, source)
);

CREATE TABLE IF NOT EXISTS relational_full.entity_genre (
    entity_id TEXT NOT NULL REFERENCES relational_full.entity (entity_id),
    genre_id TEXT NOT NULL REFERENCES relational_full.genre_dim (genre_id),
    source TEXT NOT NULL,
    PRIMARY KEY (entity_id, genre_id, source)
);

CREATE TABLE IF NOT EXISTS relational_full.person_alias (
    person_id TEXT NOT NULL REFERENCES relational_full.person (person_id),
    raw_name TEXT NOT NULL,
    name_key TEXT NOT NULL,
    source TEXT NOT NULL,
    name_form TEXT NOT NULL,
    PRIMARY KEY (person_id, raw_name)
);

CREATE TABLE IF NOT EXISTS relational_full.entity_person (
    entity_id TEXT NOT NULL REFERENCES relational_full.entity (entity_id),
    person_id TEXT NOT NULL REFERENCES relational_full.person (person_id),
    role TEXT NOT NULL,
    sources TEXT NOT NULL,
    confidence TEXT NOT NULL,
    link_method TEXT NOT NULL,
    page_link_method TEXT,
    via_asin TEXT,
    ordering TEXT,
    "character" TEXT,
    PRIMARY KEY (entity_id, person_id, role)
);

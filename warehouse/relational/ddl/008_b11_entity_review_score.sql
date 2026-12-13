CREATE TABLE IF NOT EXISTS relational_full.entity_review_score (
    entity_id TEXT PRIMARY KEY,
    review_count BIGINT NOT NULL,
    avg_rating_raw NUMERIC
);

-- 先锁住源表，确保刷新与全量装载使用相同的锁顺序。
LOCK TABLE relational_full.review, relational_full.entity_product IN ACCESS SHARE MODE;
LOCK TABLE relational_full.entity_review_score IN SHARE ROW EXCLUSIVE MODE;

DELETE FROM relational_full.entity_review_score;

INSERT INTO relational_full.entity_review_score (entity_id, review_count, avg_rating_raw)
SELECT ep.entity_id, COUNT(*), AVG(r.rating::numeric)
FROM relational_full.entity_product AS ep
JOIN relational_full.review AS r ON r.asin = ep.asin
GROUP BY ep.entity_id;

CREATE INDEX IF NOT EXISTS entity_review_score_rank
    ON relational_full.entity_review_score (avg_rating_raw DESC, review_count DESC, entity_id COLLATE "C")
    WHERE avg_rating_raw IS NOT NULL;

ANALYZE relational_full.entity_review_score;

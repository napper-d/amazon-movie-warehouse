-- Task 2：阶段性与最终核对查询（见 task2_page_collection/Task2_操作指引.md 第 7 节）

-- 必查 1：状态分布（全部产品有状态，无 pending/fetching 遗留）
SELECT crawl_status, COUNT(*) AS product_count
FROM crawl.crawl_queue
GROUP BY crawl_status
ORDER BY product_count DESC;

-- 必查 2：清单完整性 = 253,059
SELECT
  (SELECT COUNT(*) FROM crawl.crawl_queue) AS queue_count,
  (SELECT COUNT(DISTINCT product_id) FROM staging.review_raw) AS target_count;

-- 必查 3：证据量 / 平均大小 / 时间跨度
SELECT
  COUNT(*)            AS evidence_count,
  AVG(content_bytes)  AS avg_gzip_bytes,
  MIN(fetched_at)     AS first_fetch,
  MAX(fetched_at)     AS last_fetch
FROM crawl.page_evidence;

-- 必查 4：失败清单（供重试或人工复核）
SELECT product_id, crawl_status, attempt_count, last_error
FROM crawl.crawl_queue
WHERE crawl_status NOT IN ('success','snapshot_found')
ORDER BY attempt_count DESC
LIMIT 500;

-- 必查 5：按 run 汇总尝试结果
SELECT run_id, outcome, COUNT(*) AS attempts
FROM crawl.crawl_attempts
GROUP BY run_id, outcome
ORDER BY run_id DESC, attempts DESC;

-- 必查 6：卡在 fetching 的疑似 stale 记录（超过 1 小时无进展）
SELECT product_id, last_state_at
FROM crawl.crawl_queue
WHERE crawl_status = 'fetching'
  AND last_state_at < now() - interval '1 hour';

-- 必查 7：来源路线与证据来源分布（路线 A/B/C 各自规模，证明无"来源不明"的证据）
SELECT source_route, COUNT(*) AS products,
       COUNT(*) FILTER (WHERE crawl_status = 'success') AS succeeded
FROM crawl.crawl_queue
GROUP BY source_route
ORDER BY products DESC;

SELECT fetched_by, COUNT(*) AS evidence_rows, MIN(snapshot_date) AS oldest_snapshot,
       MAX(snapshot_date) AS newest_snapshot
FROM crawl.page_evidence
GROUP BY fetched_by
ORDER BY evidence_rows DESC;

-- 必查 8：无快照清单（路线 B 下"跑过但档案里没有"的产品，需在报告中说明）
SELECT COUNT(*) AS no_snapshot_count
FROM crawl.crawl_queue
WHERE crawl_status = 'no_snapshot';

-- Existing databases: run in one transaction while acquisition is stopped.
-- Keep immutable attempts/evidence and preserve every other allowed queue value.
LOCK TABLE crawl.crawl_queue IN SHARE ROW EXCLUSIVE MODE;
DO $migration$
DECLARE
    definition text;
    invalid_count bigint;
BEGIN
    SELECT pg_get_expr(conbin,conrelid) INTO definition
    FROM pg_constraint
    WHERE conrelid='crawl.crawl_queue'::regclass
      AND conname='crawl_queue_crawl_status_check' AND contype='c';
    IF definition IS NULL THEN
        RAISE EXCEPTION 'crawl queue status constraint missing';
    END IF;
    IF position(quote_literal('captcha_or_blocked') IN definition)=0 THEN
        IF position(quote_literal('service_region_unavailable') IN definition)=0 THEN
            RAISE EXCEPTION 'unrecognized queue constraint; no change applied';
        END IF;
        RETURN;
    END IF;
    IF EXISTS (SELECT 1 FROM crawl.crawl_attempts WHERE outcome='running')
       OR EXISTS (SELECT 1 FROM crawl.crawl_queue WHERE crawl_status='fetching') THEN
        RAISE EXCEPTION 'stop acquisition before changing queue status names';
    END IF;
    SELECT count(*) INTO invalid_count
    FROM crawl.page_acquisition_current
    WHERE queue_status='captcha_or_blocked'
      AND processing_status IS DISTINCT FROM 'service_region_unavailable';
    IF invalid_count<>0 THEN
        RAISE EXCEPTION '% rows are not confirmed region restrictions; no change applied',invalid_count;
    END IF;
    ALTER TABLE crawl.crawl_queue DROP CONSTRAINT crawl_queue_crawl_status_check;
    UPDATE crawl.crawl_queue
    SET crawl_status='service_region_unavailable'
    WHERE crawl_status='captcha_or_blocked';
    EXECUTE 'ALTER TABLE crawl.crawl_queue ADD CONSTRAINT crawl_queue_crawl_status_check CHECK ('
        || replace(definition,quote_literal('captcha_or_blocked'),quote_literal('service_region_unavailable'))
        || ')';
END
$migration$;

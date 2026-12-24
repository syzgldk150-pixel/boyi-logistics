-- Station calendar days are Beijing dates. seen_at is UTC and is set only by a reporting phone.
ALTER TABLE driver_tasks
    ADD COLUMN claimed_day DATE NULL,
    ADD COLUMN delivery_progress VARCHAR(20) NOT NULL DEFAULT '',
    ADD COLUMN seen_at DATETIME NULL,
    ADD COLUMN handover VARCHAR(16) NOT NULL DEFAULT '',
    ADD COLUMN handover_reason VARCHAR(128) NOT NULL DEFAULT '',
    ADD COLUMN signed_day DATE NULL,
    ADD INDEX ix_driver_day (handover,claimed_day,driver_id);

-- A retake increments revision without changing the assignment. Never use the arrival or refresh date.
UPDATE driver_tasks t JOIN (
    SELECT tracking_number,MAX(id) assignment_id
    FROM driver_events WHERE action IN ('claim','assign','release')
    GROUP BY tracking_number
) a ON a.tracking_number=t.tracking_number
JOIN driver_events e ON e.id=a.assignment_id AND e.task_driver_id=t.driver_id AND e.action IN ('claim','assign')
SET t.claimed_day=DATE(TIMESTAMPADD(SECOND,UNIX_TIMESTAMP(e.created_at)+28800,'1970-01-01')),
    t.updated_at=t.updated_at
WHERE t.driver_id IS NOT NULL AND t.claimed_day IS NULL AND e.task_revision<=t.revision;

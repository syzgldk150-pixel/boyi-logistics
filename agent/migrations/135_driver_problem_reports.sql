-- One review per driver contact event. The original redacted screenshot stays in driver_event_images.
CREATE TABLE IF NOT EXISTS driver_problem_reports (
    event_id BIGINT UNSIGNED PRIMARY KEY,
    problem_type VARCHAR(48) NOT NULL,
    description VARCHAR(200) NOT NULL,
    owner_type VARCHAR(64) NOT NULL,
    driver_confirmed BOOLEAN NOT NULL DEFAULT FALSE,
    state VARCHAR(16) NOT NULL DEFAULT 'review',
    attempt INT UNSIGNED NOT NULL DEFAULT 0,
    operator VARCHAR(128) NOT NULL DEFAULT '',
    guid VARCHAR(128) NOT NULL DEFAULT '',
    reason VARCHAR(200) NOT NULL DEFAULT '',
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    INDEX ix_driver_problem_work (state,updated_at,event_id),
    CONSTRAINT fk_driver_problem_event FOREIGN KEY (event_id) REFERENCES driver_event_images (event_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

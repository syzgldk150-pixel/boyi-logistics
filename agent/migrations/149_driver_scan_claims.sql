-- A scan opens a single ticket, never a substitute arrival-statistics run.
-- Timestamps of driver observations are Beijing wall time. Permit expiry uses UTC.
CREATE TABLE IF NOT EXISTS driver_scan_claims (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    tracking_number VARCHAR(64) NOT NULL,
    scanned_code VARCHAR(64) NOT NULL,
    driver_id BIGINT UNSIGNED NOT NULL,
    revision INT UNSIGNED NOT NULL,
    expected INT UNSIGNED NOT NULL,
    arrived INT UNSIGNED NULL,
    observed_at DATETIME(6) NOT NULL,
    listed_at_claim BOOLEAN NOT NULL,
    confirmed_at DATETIME(6) NULL,
    recheck_request CHAR(64) NULL,
    rechecked_at DATETIME(6) NULL,
    rechecked_arrived INT UNSIGNED NULL,
    rechecked_total INT UNSIGNED NULL,
    closed_at DATETIME(6) NULL,
    closed_by VARCHAR(128) NULL,
    note VARCHAR(200) NOT NULL DEFAULT '',
    UNIQUE KEY uq_driver_scan_assignment (tracking_number,revision),
    KEY ix_driver_scan_open (closed_at,confirmed_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

ALTER TABLE driver_tasks ADD COLUMN scan_claim_id BIGINT UNSIGNED NULL;

-- Console issues a short-lived permit only after device or desk authentication.
-- The Agent consumes it before a read. No session, customer data or TMS result is stored here.
CREATE TABLE IF NOT EXISTS driver_scan_requests (
    request_hash CHAR(64) PRIMARY KEY,
    scan_code VARCHAR(64) NOT NULL,
    driver_id BIGINT UNSIGNED NULL,
    report_id BIGINT UNSIGNED NULL,
    expires_at DATETIME NOT NULL,
    KEY ix_driver_scan_expiry (expires_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

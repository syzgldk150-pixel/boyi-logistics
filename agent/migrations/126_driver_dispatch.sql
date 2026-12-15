-- Single-station delivery. Console and Agent use the runtime DB; no writes to finance.
CREATE TABLE IF NOT EXISTS driver_devices (
    driver_id BIGINT UNSIGNED PRIMARY KEY,
    login_name VARCHAR(40) UNIQUE, password_hash VARCHAR(255),
    failures INT NOT NULL DEFAULT 0, locked_until DATETIME,
    ticket_hash CHAR(64) UNIQUE, ticket_until DATETIME,
    device_hash CHAR(64) UNIQUE, valid_until DATETIME,
    bound_at DATETIME, changed_by VARCHAR(128) NOT NULL,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS driver_tasks (
    tracking_number VARCHAR(64) PRIMARY KEY,
    driver_id BIGINT UNSIGNED NULL, revision INT UNSIGNED NOT NULL DEFAULT 1,
    partial_claim BOOLEAN NOT NULL DEFAULT FALSE,
    print_state VARCHAR(20) NOT NULL DEFAULT '',
    issue VARCHAR(64) NOT NULL DEFAULT '',
    proof_id CHAR(32) NULL,
    details JSON NULL, location JSON NULL, checked_at DATETIME NULL, geo_at DATETIME NULL,
    estimate JSON NULL, calculated_at DATETIME NULL,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    INDEX ix_driver_owner(driver_id,updated_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS driver_print_jobs (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    request_id CHAR(32) NOT NULL, tracking_number VARCHAR(64) NOT NULL,
    driver_id BIGINT UNSIGNED NOT NULL, revision INT UNSIGNED NOT NULL,
    reprint BOOLEAN NOT NULL, state VARCHAR(20) NOT NULL,
    reason VARCHAR(128) NOT NULL DEFAULT '',
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uq_driver_request(request_id,tracking_number),
    INDEX ix_driver_queue(state,id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS driver_proofs (
    id CHAR(32) PRIMARY KEY, tracking_number VARCHAR(64) NOT NULL,
    driver_id BIGINT UNSIGNED NOT NULL, revision INT UNSIGNED NOT NULL,
    sign_image MEDIUMBLOB NOT NULL, receipt_image MEDIUMBLOB NULL,
    sign_digest CHAR(64) NOT NULL UNIQUE, receipt_digest CHAR(64) UNIQUE,
    verified_code BOOLEAN NOT NULL, state VARCHAR(24) NOT NULL,
    reason VARCHAR(128) NOT NULL DEFAULT '',
    signed_at DATETIME NULL, receipt_at DATETIME NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    INDEX ix_driver_proof(state,created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS driver_events (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    actor VARCHAR(128) NOT NULL, action VARCHAR(32) NOT NULL,
    tracking_number VARCHAR(64) NULL, detail VARCHAR(128) NOT NULL DEFAULT '',
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    INDEX ix_driver_events(tracking_number,id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS driver_settings (
    id TINYINT PRIMARY KEY, warning_minutes SMALLINT UNSIGNED NOT NULL DEFAULT 60,
    automatic BOOLEAN NOT NULL DEFAULT FALSE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
INSERT IGNORE INTO driver_settings (id) VALUES (1);

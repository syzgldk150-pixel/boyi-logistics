-- Changsha line haul is independent of platform tracking and voucher posting.
CREATE TABLE IF NOT EXISTS {{waybill_db}}.line_waybills (
 id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
 own_no VARCHAR(64) NOT NULL,
 boyi_id BIGINT NULL,
 voucher_id BIGINT NULL,
 open_date DATE NOT NULL,
 destination VARCHAR(160) NULL,
 pieces INT UNSIGNED NULL,
 revenue DECIMAL(16,2) NULL,
 cost DECIMAL(16,2) NULL,
 payment VARCHAR(120) NULL,
 arrival DATE NULL,
 contact_id BIGINT NULL,
 company VARCHAR(128) NULL,
 contact_snapshot JSON NULL,
 downstream VARCHAR(128) NULL,
 confirmed TINYINT NOT NULL DEFAULT 0,
 revision INT UNSIGNED NOT NULL DEFAULT 1,
 updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
 UNIQUE KEY uq_line_own (own_no),
 UNIQUE KEY uq_line_boyi (boyi_id),
 KEY idx_line_date (open_date,id),
 KEY idx_line_company (company,downstream)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS {{waybill_db}}.line_waybill_events (
 id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
 line_id BIGINT UNSIGNED NOT NULL,
 action VARCHAR(32) NOT NULL,
 actor VARCHAR(160) NOT NULL,
 snapshot JSON NOT NULL,
 created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
 KEY idx_line_history (line_id,id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Keep retry bytes only until both immutable objects have been verified on NAS.
CREATE TABLE IF NOT EXISTS {{waybill_db}}.line_waybill_archives (
 line_id BIGINT UNSIGNED NOT NULL PRIMARY KEY,
 folder VARCHAR(180) NOT NULL,
 original_hash CHAR(64) NOT NULL,
 scan_hash CHAR(64) NOT NULL,
 original_data LONGBLOB NULL,
 scan_data LONGBLOB NULL,
 actor VARCHAR(160) NOT NULL,
 created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
 archived_at DATETIME(6) NULL,
 UNIQUE KEY uq_line_original (original_hash),
 KEY idx_line_pending (archived_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Platform review is a reconciliation decision, never a second financial posting.
CREATE TABLE IF NOT EXISTS {{finance_db}}.finance_line_charge_reviews (
 boyi_id BIGINT NOT NULL PRIMARY KEY,
 fingerprint CHAR(64) NOT NULL,
 selected_lines JSON NOT NULL,
 confirmed_cost DECIMAL(20,4) NOT NULL,
 revision INT UNSIGNED NOT NULL DEFAULT 1,
 actor VARCHAR(160) NOT NULL,
 confirmed_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

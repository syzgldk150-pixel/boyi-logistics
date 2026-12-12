CREATE TABLE IF NOT EXISTS {{finance_db}}.finance_daily_checks (
 id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY, business_day DATE NOT NULL,
 scheduled_day DATE NULL, result_json JSON NOT NULL, issue_hash CHAR(64) NOT NULL,
 actor VARCHAR(128) NOT NULL, created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
 delivery VARCHAR(20) NOT NULL DEFAULT 'none',
 UNIQUE KEY uq_finance_scheduled(scheduled_day), KEY idx_daily_date(business_day,id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
CREATE TABLE IF NOT EXISTS {{finance_db}}.finance_daily_notes (
 id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY, check_id BIGINT UNSIGNED NOT NULL,
 body VARCHAR(500) NOT NULL, actor VARCHAR(128) NOT NULL, created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
 KEY idx_daily_note(check_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
ALTER TABLE {{finance_db}}.finance_settings ADD COLUMN daily_notify TINYINT(1) NOT NULL DEFAULT 0;

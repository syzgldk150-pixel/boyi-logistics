-- One immutable revision per proposal or review. GL entry identities invalidate replaced vouchers.
CREATE TABLE IF NOT EXISTS {{finance_db}}.finance_flow_allocations (
 id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
 voucher_id BIGINT UNSIGNED NOT NULL,
 period_month CHAR(7) NOT NULL,
 fingerprint CHAR(64) NOT NULL,
 state ENUM('submitted','approved','returned','revoked') NOT NULL,
 parts JSON NOT NULL,
 reason VARCHAR(255) NOT NULL,
 actor VARCHAR(128) NOT NULL,
 created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
 KEY idx_flow_version(period_month,voucher_id,id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

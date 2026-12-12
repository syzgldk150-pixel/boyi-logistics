CREATE TABLE IF NOT EXISTS {{finance_db}}.finance_dimension_snapshots (
 close_id BIGINT UNSIGNED NOT NULL, row_no INT UNSIGNED NOT NULL, account_code VARCHAR(32) NOT NULL,
 site_code VARCHAR(64) NULL, business_line VARCHAR(64) NULL, project_id BIGINT UNSIGNED NULL, party_id BIGINT UNSIGNED NULL,
 opening_net DECIMAL(20,4) NOT NULL, period_debit DECIMAL(20,4) NOT NULL, period_credit DECIMAL(20,4) NOT NULL,
 closing_net DECIMAL(20,4) NOT NULL, PRIMARY KEY(close_id,row_no), KEY idx_dimension_close(close_id,account_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
ALTER TABLE {{finance_db}}.finance_period_closes ADD COLUMN report_version INT UNSIGNED NULL, ADD COLUMN dimension_hash CHAR(64) NULL;

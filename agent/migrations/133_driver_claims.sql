-- Applications are evidence, never a second copy of a delivery bill.
CREATE TABLE IF NOT EXISTS {{finance_db}}.finance_driver_claims (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    driver_id BIGINT UNSIGNED NOT NULL,
    tracking_number VARCHAR(64) NOT NULL,
    kind ENUM('platform','other') NOT NULL,
    fee_name VARCHAR(60) NOT NULL,
    amount DECIMAL(18,4) NOT NULL,
    reason VARCHAR(200) NOT NULL,
    request_id CHAR(32) NOT NULL,
    photo MEDIUMBLOB NULL,
    photo_digest CHAR(64) NULL,
    status ENUM('pending','approved','rejected','declared','credited') NOT NULL DEFAULT 'pending',
    active_claim TINYINT GENERATED ALWAYS AS (IF(status='rejected',NULL,1)) STORED,
    reviewed_by VARCHAR(128) NULL,
    reviewed_at DATETIME(6) NULL,
    review_note VARCHAR(200) NULL,
    approved_amount DECIMAL(18,4) NULL,
    balance_type VARCHAR(60) NULL,
    declared_amount DECIMAL(18,4) NULL,
    declaration_date DATE NULL,
    declared_by VARCHAR(128) NULL,
    declared_at DATETIME(6) NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    revision INT UNSIGNED NOT NULL DEFAULT 1,
    UNIQUE KEY uq_driver_claim_request (driver_id,request_id),
    UNIQUE KEY uq_driver_claim_name (driver_id,tracking_number,kind,fee_name,active_claim),
    UNIQUE KEY uq_driver_claim_income (tracking_number,balance_type,active_claim),
    KEY ix_driver_claim_queue (status,id),
    CONSTRAINT fk_driver_claim_owner FOREIGN KEY (driver_id)
        REFERENCES {{finance_db}}.finance_delivery_drivers (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- One immutable, independently payable line per approval or positive subsequent difference.
CREATE TABLE IF NOT EXISTS {{finance_db}}.finance_driver_adjustments (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    claim_id BIGINT UNSIGNED NOT NULL,
    source_settlement_id BIGINT UNSIGNED NOT NULL,
    driver_id BIGINT UNSIGNED NOT NULL,
    tracking_number VARCHAR(64) NOT NULL,
    fee_name VARCHAR(60) NOT NULL,
    business_date DATE NOT NULL,
    amount DECIMAL(18,4) NOT NULL,
    basis_json JSON NOT NULL,
    status ENUM('confirmed','settled','paid') NOT NULL DEFAULT 'confirmed',
    created_by VARCHAR(128) NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    settled_by VARCHAR(128) NULL,
    settled_at DATETIME(6) NULL,
    paid_by VARCHAR(128) NULL,
    paid_at DATETIME(6) NULL,
    payment_date DATE NULL,
    book_id BIGINT UNSIGNED NULL,
    revision INT UNSIGNED NOT NULL DEFAULT 1,
    KEY ix_driver_adj_claim (claim_id,id),
    KEY ix_driver_adj_date (driver_id,business_date),
    KEY ix_driver_adj_payment (status,book_id,payment_date),
    CONSTRAINT fk_driver_adj_claim FOREIGN KEY (claim_id)
        REFERENCES {{finance_db}}.finance_driver_claims (id),
    CONSTRAINT fk_driver_adj_source FOREIGN KEY (source_settlement_id)
        REFERENCES {{finance_db}}.finance_delivery_driver_settlements (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS {{finance_db}}.finance_driver_reconciliations (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    driver_id BIGINT UNSIGNED NOT NULL,
    month_start DATE NOT NULL,
    digest CHAR(64) NOT NULL,
    status ENUM('confirmed','disputed','resolved') NOT NULL,
    reason VARCHAR(200) NULL,
    summary_json JSON NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    reply VARCHAR(200) NULL,
    resolved_by VARCHAR(128) NULL,
    resolved_at DATETIME(6) NULL,
    open_response TINYINT GENERATED ALWAYS AS (IF(status='resolved',NULL,1)) STORED,
    UNIQUE KEY uq_driver_rec_version (driver_id,month_start,digest,status,open_response),
    KEY ix_driver_rec_queue (status,id),
    CONSTRAINT fk_driver_rec_owner FOREIGN KEY (driver_id)
        REFERENCES {{finance_db}}.finance_delivery_drivers (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

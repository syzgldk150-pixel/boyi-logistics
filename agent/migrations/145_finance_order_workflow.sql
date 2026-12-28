-- A dispatch, a customer's price and an accountant's entries have different lifetimes.
-- Pre-existing rows with reviewed amounts remain usable, without inventing a review date.
ALTER TABLE {{finance_db}}.finance_business_orders
    ADD COLUMN dispatch_status VARCHAR(12) NOT NULL DEFAULT 'pending',
    ADD COLUMN confirmed_at DATETIME(6) NULL,
    ADD COLUMN service_day DATE NULL,
    ADD COLUMN settlement_type VARCHAR(12) NOT NULL DEFAULT 'spot',
    ADD COLUMN price_basis VARCHAR(16) NULL,
    ADD COLUMN quoted_price DECIMAL(20,4) NULL,
    ADD COLUMN price_agreed BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN customer_party_id BIGINT UNSIGNED NULL,
    ADD COLUMN cost_party_id BIGINT UNSIGNED NULL,
    ADD COLUMN carrier VARCHAR(160) NOT NULL DEFAULT '',
    ADD COLUMN order_note VARCHAR(500) NOT NULL DEFAULT '',
    ADD COLUMN exclude_reason VARCHAR(255) NOT NULL DEFAULT '',
    ADD COLUMN cost_mode VARCHAR(12) NULL,
    ADD COLUMN revenue_date DATE NULL,
    ADD COLUMN cost_date DATE NULL,
    ADD COLUMN merged_into BIGINT UNSIGNED NULL,
    ADD COLUMN capture_batch CHAR(36) NULL,
    ADD COLUMN source_alert VARCHAR(255) NOT NULL DEFAULT '',
    ADD KEY idx_order_capture (book_id,capture_batch),
    ADD KEY idx_dispatch_day (book_id,dispatch_status,open_date),
    ADD FOREIGN KEY (book_id,customer_party_id) REFERENCES {{finance_db}}.finance_parties(book_id,id),
    ADD FOREIGN KEY (book_id,cost_party_id) REFERENCES {{finance_db}}.finance_parties(book_id,id),
    ADD FOREIGN KEY (book_id,merged_into) REFERENCES {{finance_db}}.finance_business_orders(book_id,id),
    ADD CHECK (dispatch_status IN ('pending','confirmed','excluded','merged')),
    ADD CHECK (settlement_type IN ('spot','monthly'));
UPDATE {{finance_db}}.finance_business_orders SET dispatch_status='confirmed'
    WHERE book_id IS NOT NULL AND (revenue IS NOT NULL OR cost IS NOT NULL);
ALTER TABLE {{finance_db}}.finance_cash_registrations ADD UNIQUE KEY uq_registration_owner(book_id,id);

CREATE TABLE {{finance_db}}.finance_order_statements (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    book_id BIGINT UNSIGNED NOT NULL,
    party_id BIGINT UNSIGNED NOT NULL,
    business_month CHAR(7) NOT NULL,
    settlement_date DATE NOT NULL,
    price_total DECIMAL(20,2) NOT NULL,
    discount DECIMAL(20,2) NOT NULL,
    total DECIMAL(20,2) NOT NULL,
    reason VARCHAR(255) NOT NULL,
    actor VARCHAR(128) NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    UNIQUE KEY uq_statement_owner (book_id,id),
    KEY idx_order_customer_month(book_id,party_id,business_month),
    FOREIGN KEY (book_id,party_id) REFERENCES {{finance_db}}.finance_parties(book_id,id),
    CHECK (price_total>=0 AND discount>=0 AND total=price_total-discount AND total>=0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE {{finance_db}}.finance_order_prices (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    book_id BIGINT UNSIGNED NOT NULL,
    order_id BIGINT UNSIGNED NOT NULL,
    statement_id BIGINT UNSIGNED NOT NULL,
    original DECIMAL(20,2) NOT NULL,
    agreed DECIMAL(20,2) NOT NULL,
    special BOOLEAN NOT NULL,
    included BOOLEAN NOT NULL,
    discount DECIMAL(20,2) NOT NULL,
    settled DECIMAL(20,2) NOT NULL,
    active BOOLEAN NOT NULL DEFAULT TRUE,
    active_order BIGINT UNSIGNED GENERATED ALWAYS AS (IF(active,order_id,NULL)) STORED,
    UNIQUE KEY uq_active_order_price(book_id,active_order),
    UNIQUE KEY uq_order_statement_line(book_id,statement_id,order_id),
    FOREIGN KEY (book_id,order_id) REFERENCES {{finance_db}}.finance_business_orders(book_id,id),
    FOREIGN KEY (book_id,statement_id) REFERENCES {{finance_db}}.finance_order_statements(book_id,id),
    CHECK (agreed>=0 AND discount>=0 AND settled=agreed-discount AND settled>=0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE {{finance_db}}.finance_order_receipts (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    book_id BIGINT UNSIGNED NOT NULL,
    order_id BIGINT UNSIGNED NOT NULL,
    registration_id BIGINT UNSIGNED NOT NULL,
    original_receipt BIGINT UNSIGNED NULL,
    amount DECIMAL(20,2) NOT NULL,
    actor VARCHAR(128) NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    UNIQUE KEY uq_receipt_owner(book_id,id),
    UNIQUE KEY uq_order_registration(book_id,registration_id,order_id),
    FOREIGN KEY (book_id,order_id) REFERENCES {{finance_db}}.finance_business_orders(book_id,id),
    FOREIGN KEY (book_id,registration_id) REFERENCES {{finance_db}}.finance_cash_registrations(book_id,id),
    FOREIGN KEY (book_id,original_receipt) REFERENCES {{finance_db}}.finance_order_receipts(book_id,id),
    CHECK (amount>0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE {{finance_db}}.finance_order_adjustments (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    book_id BIGINT UNSIGNED NOT NULL,
    order_id BIGINT UNSIGNED NOT NULL,
    kind VARCHAR(12) NOT NULL,
    posting_date DATE NOT NULL,
    original_voucher BIGINT UNSIGNED NOT NULL,
    amount DECIMAL(20,4) NOT NULL,
    target DECIMAL(20,4) NOT NULL,
    revision INT NOT NULL,
    reason VARCHAR(255) NOT NULL,
    actor VARCHAR(128) NOT NULL,
    superseded BOOLEAN NOT NULL DEFAULT FALSE,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    UNIQUE KEY uq_order_adjustment_book (book_id,id),
    UNIQUE KEY uq_order_adjustment_revision (book_id,order_id,kind,revision),
    KEY idx_order_adjustment_day (book_id,posting_date),
    FOREIGN KEY (book_id,order_id) REFERENCES {{finance_db}}.finance_business_orders(book_id,id),
    FOREIGN KEY (book_id,original_voucher) REFERENCES {{finance_db}}.finance_vouchers(book_id,id),
    CHECK (kind IN ('revenue','cost') AND amount<>0 AND target>=0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE {{finance_db}}.finance_carrier_parties (
    book_id BIGINT UNSIGNED NOT NULL,
    channel VARCHAR(32) NOT NULL,
    carrier_key VARCHAR(160) NOT NULL,
    party_id BIGINT UNSIGNED NOT NULL,
    actor VARCHAR(128) NOT NULL,
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (book_id,channel,carrier_key),
    FOREIGN KEY (book_id,party_id) REFERENCES {{finance_db}}.finance_parties(book_id,id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

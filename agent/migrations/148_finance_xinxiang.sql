-- One lock per Yunda source key, shared across books like finance_business_links.
-- No ledger details or customer contacts are stored in this routing index.
CREATE TABLE {{finance_db}}.finance_yunda_routes (
    source_key VARCHAR(350) COLLATE utf8mb4_bin PRIMARY KEY,
    route VARCHAR(12) NOT NULL,
    CHECK (route IN ('unverified','ordinary','xinxiang','pending','conflict'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE {{finance_db}}.finance_xinxiang_statements (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    book_id BIGINT UNSIGNED NOT NULL,
    account VARCHAR(120) NOT NULL,
    date_from DATE NOT NULL, date_to DATE NOT NULL,
    origin VARCHAR(12) NOT NULL, digest CHAR(64) NOT NULL,
    snapshot JSON NOT NULL,
    actor VARCHAR(128) NOT NULL, created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6),
    UNIQUE KEY uq_xx_digest(book_id,digest),
    UNIQUE KEY uq_xx_statement(book_id,id),
    INDEX ix_xx_dates(book_id,date_to,date_from),
    FOREIGN KEY(book_id) REFERENCES {{finance_db}}.finance_books(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- Each confirmed posting has an immutable allocation, including the exact charge IDs.
CREATE TABLE {{finance_db}}.finance_xinxiang_postings (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    book_id BIGINT UNSIGNED NOT NULL,
    statement_id BIGINT UNSIGNED NOT NULL,
    -- A refund may be reviewed on an overlapping sheet. Round against the original period.
    basis_statement_id BIGINT UNSIGNED NOT NULL,
    voucher_id BIGINT UNSIGNED NOT NULL,
    snapshot JSON NOT NULL,
    UNIQUE KEY uq_xx_posting(book_id,id),
    UNIQUE KEY uq_xx_voucher(book_id,voucher_id),
    FOREIGN KEY(book_id,statement_id) REFERENCES {{finance_db}}.finance_xinxiang_statements(book_id,id),
    FOREIGN KEY(book_id,basis_statement_id) REFERENCES {{finance_db}}.finance_xinxiang_statements(book_id,id),
    FOREIGN KEY(book_id,voucher_id) REFERENCES {{finance_db}}.finance_vouchers(book_id,id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

ALTER TABLE {{finance_db}}.finance_order_charges
    ADD COLUMN xinxiang_posting_id BIGINT UNSIGNED NULL,
    ADD CONSTRAINT fk_xx_charge FOREIGN KEY(book_id,xinxiang_posting_id)
        REFERENCES {{finance_db}}.finance_xinxiang_postings(book_id,id),
    ADD CHECK (xinxiang_posting_id IS NULL OR (provider='yunda' AND inactive=0 AND selected_order IS NULL));

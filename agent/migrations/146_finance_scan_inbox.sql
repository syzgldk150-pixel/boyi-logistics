-- A scanned page has a private owner until an explicit, book-scoped filing.
-- Immutable NAS content is shared only via a checked document reference.
ALTER TABLE {{finance_db}}.finance_payrolls ADD UNIQUE KEY uq_payroll_scan_owner (book_id,id);
ALTER TABLE {{finance_db}}.finance_assets ADD UNIQUE KEY uq_asset_scan_owner (book_id,id);

CREATE TABLE {{finance_db}}.finance_scan_pages (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    book_id BIGINT UNSIGNED NOT NULL,
    owner_id VARCHAR(128) NOT NULL,
    uploaded_by VARCHAR(128) NOT NULL,
    file_name VARCHAR(180) NOT NULL,
    mime_type VARCHAR(48) NOT NULL,
    file_size INT UNSIGNED NOT NULL,
    pages SMALLINT UNSIGNED NOT NULL,
    content_sha256 CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    nas_path VARCHAR(255) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    area VARCHAR(16) NOT NULL,
    batch CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    group_name VARCHAR(120) NOT NULL DEFAULT '',
    position_no INT UNSIGNED NOT NULL,
    transform_json JSON NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    revision INT UNSIGNED NOT NULL DEFAULT 1,
    filed_at DATETIME(6) NULL,
    filed_by VARCHAR(128) NULL,
    discarded BOOLEAN NOT NULL DEFAULT FALSE,
    voucher_scan_id BIGINT UNSIGNED NULL,
    order_id BIGINT UNSIGNED NULL,
    registration_id BIGINT UNSIGNED NULL,
    payroll_id BIGINT UNSIGNED NULL,
    asset_id BIGINT UNSIGNED NULL,
    pickup_id BIGINT UNSIGNED NULL,
    statement_id BIGINT UNSIGNED NULL,
    inbox_hash CHAR(64) CHARACTER SET ascii COLLATE ascii_bin GENERATED ALWAYS AS
        (IF(filed_at IS NULL AND discarded=0,content_sha256,NULL)) STORED,
    UNIQUE KEY uq_scan_page_owner(book_id,id),
    UNIQUE KEY uq_inbox_digest(book_id,owner_id,area,inbox_hash),
    UNIQUE KEY uq_scan_voucher(book_id,voucher_scan_id),
    UNIQUE KEY uq_scan_order(book_id,order_id,content_sha256),
    UNIQUE KEY uq_scan_registration(book_id,registration_id,content_sha256),
    UNIQUE KEY uq_scan_payroll(book_id,payroll_id,content_sha256),
    UNIQUE KEY uq_scan_asset(book_id,asset_id,content_sha256),
    UNIQUE KEY uq_scan_pickup(book_id,pickup_id,content_sha256),
    UNIQUE KEY uq_scan_statement(book_id,statement_id,content_sha256),
    KEY idx_scan_inbox(book_id,owner_id,filed_at,discarded,batch,position_no),
    FOREIGN KEY(book_id) REFERENCES {{finance_db}}.finance_books(id),
    FOREIGN KEY(book_id,voucher_scan_id) REFERENCES {{finance_db}}.finance_voucher_scans(book_id,id),
    FOREIGN KEY(book_id,order_id) REFERENCES {{finance_db}}.finance_business_orders(book_id,id),
    FOREIGN KEY(book_id,registration_id) REFERENCES {{finance_db}}.finance_cash_registrations(book_id,id),
    FOREIGN KEY(book_id,payroll_id) REFERENCES {{finance_db}}.finance_payrolls(book_id,id),
    FOREIGN KEY(book_id,asset_id) REFERENCES {{finance_db}}.finance_assets(book_id,id),
    FOREIGN KEY(book_id,pickup_id) REFERENCES {{finance_db}}.finance_driver_pickups(book_id,id),
    FOREIGN KEY(book_id,statement_id) REFERENCES {{finance_db}}.finance_order_statements(book_id,id),
    CHECK (pages BETWEEN 1 AND 100 AND file_size BETWEEN 1 AND 20971520),
    CHECK (mime_type IN ('image/jpeg','image/png','application/pdf')),
    CHECK (area IN ('voucher','order','cash','payroll','asset','pickup','statement')),
    CHECK ((filed_at IS NOT NULL) = ((voucher_scan_id IS NOT NULL)+(order_id IS NOT NULL)+
        (registration_id IS NOT NULL)+(payroll_id IS NOT NULL)+(asset_id IS NOT NULL)+
        (pickup_id IS NOT NULL)+(statement_id IS NOT NULL))),
    CHECK (filed_at IS NULL OR discarded=0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE {{finance_db}}.finance_scan_history (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    book_id BIGINT UNSIGNED NOT NULL,
    page_id BIGINT UNSIGNED NOT NULL,
    action VARCHAR(24) NOT NULL,
    actor_id VARCHAR(128) NOT NULL,
    actor_name VARCHAR(160) NOT NULL,
    owner_before VARCHAR(128) NOT NULL,
    owner_after VARCHAR(128) NOT NULL,
    reason VARCHAR(255) NOT NULL DEFAULT '',
    detail JSON NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    FOREIGN KEY(book_id,page_id) REFERENCES {{finance_db}}.finance_scan_pages(book_id,id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

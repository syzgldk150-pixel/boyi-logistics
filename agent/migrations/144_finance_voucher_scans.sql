-- The voucher remains the owner if an edit replaces all of its line rows.
-- Files are immutable NAS objects. Keep the binding snapshot, never a public URL.
CREATE TABLE IF NOT EXISTS {{finance_db}}.finance_voucher_scans (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    book_id BIGINT UNSIGNED NOT NULL,
    voucher_id BIGINT UNSIGNED NOT NULL,
    line_no INT UNSIGNED NULL,
    line_snapshot JSON NULL,
    file_name VARCHAR(180) NOT NULL,
    mime_type VARCHAR(48) NOT NULL,
    file_size INT UNSIGNED NOT NULL,
    content_sha256 CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    nas_path VARCHAR(255) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    created_by_id VARCHAR(128) NOT NULL,
    created_by VARCHAR(160) NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    revision INT UNSIGNED NOT NULL DEFAULT 1,
    PRIMARY KEY (id),
    UNIQUE KEY uq_finance_scan_book (book_id,id),
    UNIQUE KEY uq_finance_scan_file (book_id,voucher_id,content_sha256),
    CONSTRAINT fk_finance_scan_voucher FOREIGN KEY (book_id,voucher_id)
        REFERENCES {{finance_db}}.finance_vouchers (book_id,id),
    CONSTRAINT chk_finance_scan_type CHECK (mime_type IN ('image/jpeg','image/png','application/pdf')),
    CONSTRAINT chk_finance_scan_line CHECK ((line_no IS NULL AND line_snapshot IS NULL)
        OR (line_no IS NOT NULL AND line_no>0 AND line_snapshot IS NOT NULL))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

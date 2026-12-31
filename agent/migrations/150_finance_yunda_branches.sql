-- A pull is an immutable reconciliation snapshot. No platform, voucher or wallet write.
CREATE TABLE {{finance_db}}.finance_yunda_statements (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    book_id BIGINT UNSIGNED NOT NULL,
    period_month CHAR(7) NOT NULL,
    digest CHAR(64) NOT NULL,
    snapshot JSON NOT NULL,
    actor VARCHAR(128) NOT NULL,
    created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6),
    UNIQUE KEY uq_yd_statement(book_id,id),
    INDEX ix_yd_snapshot(book_id,period_month,id),
    FOREIGN KEY(book_id) REFERENCES {{finance_db}}.finance_books(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- The same line may reappear on a refreshed statement; its decisions survive the refresh.
CREATE TABLE {{finance_db}}.finance_yunda_decisions (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    book_id BIGINT UNSIGNED NOT NULL,
    statement_id BIGINT UNSIGNED NOT NULL,
    period_month CHAR(7) NOT NULL,
    line_key CHAR(64) NOT NULL,
    decision_kind VARCHAR(12) NOT NULL,
    evidence JSON NOT NULL,
    original_id BIGINT UNSIGNED NULL,
    actor VARCHAR(128) NOT NULL,
    created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6),
    UNIQUE KEY uq_yd_decision_id(book_id,id),
    UNIQUE KEY uq_yd_original(book_id,original_id),
    UNIQUE KEY uq_yd_decision(book_id,line_key,decision_kind),
    INDEX ix_yd_month(book_id,period_month),
    FOREIGN KEY(book_id,statement_id) REFERENCES {{finance_db}}.finance_yunda_statements(book_id,id),
    FOREIGN KEY(book_id,original_id) REFERENCES {{finance_db}}.finance_yunda_decisions(book_id,id),
    CHECK (decision_kind IN ('claim','collect','resolve')),
    CHECK (original_id IS NULL OR decision_kind='resolve')
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- Cross-book duplicate guard: retain only origin identifiers from already posted documents.
CREATE TABLE {{finance_db}}.finance_legacy_order_keys (
 source_key VARCHAR(350) COLLATE utf8mb4_bin PRIMARY KEY
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
INSERT INTO {{finance_db}}.finance_legacy_order_keys(source_key)
 SELECT CONCAT('boyi-id:',doc_id) FROM {{finance_db}}.finance_doc_postings WHERE status IN ('posted','zero')
 UNION SELECT CONCAT('boyi::',waybill_no) FROM {{finance_db}}.finance_doc_postings WHERE status IN ('posted','zero') AND waybill_no<>'';
-- A transport movement can have many original documents but only one current owner.
CREATE TABLE {{finance_db}}.finance_business_orders (
 id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
 book_id BIGINT UNSIGNED NULL, open_date DATE NOT NULL, origin VARCHAR(32) NOT NULL,
 own_no VARCHAR(100) NOT NULL, channel VARCHAR(32) NOT NULL, downstream VARCHAR(128) NOT NULL DEFAULT '',
 provider_account VARCHAR(120) NOT NULL DEFAULT '', customer VARCHAR(160) NOT NULL DEFAULT '',
 raw_json JSON NOT NULL, revenue DECIMAL(20,4), cost DECIMAL(20,4), cost_basis VARCHAR(255),
 charge_digest CHAR(64), issue VARCHAR(255) NOT NULL DEFAULT '', revision INT NOT NULL DEFAULT 1,
 created_by VARCHAR(128) NOT NULL, updated_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
 FOREIGN KEY(book_id) REFERENCES {{finance_db}}.finance_books(id),
 INDEX idx_owner_day(book_id,open_date), INDEX idx_channel(channel,provider_account,downstream)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE TABLE {{finance_db}}.finance_business_links (
 source_key VARCHAR(350) COLLATE utf8mb4_bin PRIMARY KEY, order_id BIGINT UNSIGNED NOT NULL,
 original JSON NOT NULL, FOREIGN KEY(order_id) REFERENCES {{finance_db}}.finance_business_orders(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
CREATE TABLE {{finance_db}}.finance_order_charges (
 id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY, book_id BIGINT UNSIGNED NOT NULL,
 FOREIGN KEY(book_id) REFERENCES {{finance_db}}.finance_books(id), provider VARCHAR(20) NOT NULL, account VARCHAR(120) NOT NULL,
 waybill VARCHAR(128) NOT NULL, line_key VARCHAR(180) NOT NULL, business_date DATE NOT NULL,
 label VARCHAR(180) NOT NULL, amount DECIMAL(20,4) NOT NULL, raw_json JSON NOT NULL, batch CHAR(36) NOT NULL,
 selected_order BIGINT UNSIGNED NULL, revision INT NOT NULL DEFAULT 1, inactive BOOLEAN DEFAULT FALSE,
 FOREIGN KEY(selected_order) REFERENCES {{finance_db}}.finance_business_orders(id),
 UNIQUE KEY uq_actual_charge(provider,account,line_key), INDEX idx_platform_order(provider,account,waybill)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE TABLE {{finance_db}}.finance_order_changes (
 id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY, order_id BIGINT UNSIGNED NOT NULL, actor VARCHAR(128) NOT NULL,
 action VARCHAR(40) NOT NULL, snapshot JSON NOT NULL, created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6),
 INDEX idx_order(order_id,id)
) ENGINE=InnoDB;
CREATE TABLE {{finance_db}}.finance_import_templates (
 book_id BIGINT UNSIGNED NOT NULL, signature CHAR(64) NOT NULL, mapping JSON NOT NULL,
 PRIMARY KEY(book_id,signature), FOREIGN KEY(book_id) REFERENCES {{finance_db}}.finance_books(id)
) ENGINE=InnoDB;
CREATE TABLE {{finance_db}}.finance_cash_registrations (
 id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY, book_id BIGINT UNSIGNED NOT NULL, posting_date DATE NOT NULL,
 account_code VARCHAR(20) NOT NULL, direction VARCHAR(8) NOT NULL, amount DECIMAL(20,4) NOT NULL,
 payload JSON NOT NULL, statement_id BIGINT UNSIGNED NULL, revision INT NOT NULL DEFAULT 1,
 returned VARCHAR(255) NOT NULL DEFAULT '', actor VARCHAR(128) NOT NULL, created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6),
 UNIQUE KEY uq_statement(book_id,statement_id), INDEX idx_register(book_id,posting_date),
 FOREIGN KEY(book_id) REFERENCES {{finance_db}}.finance_books(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
CREATE TABLE {{finance_db}}.finance_import_jobs (
 id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY, book_id BIGINT UNSIGNED NOT NULL,
 voucher_id BIGINT UNSIGNED NOT NULL, digest CHAR(64) NOT NULL, actor VARCHAR(128) NOT NULL,
 created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6),
 FOREIGN KEY(book_id,voucher_id) REFERENCES {{finance_db}}.finance_vouchers(book_id,id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
CREATE TABLE {{finance_db}}.finance_voucher_sources (
 id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY, book_id BIGINT UNSIGNED NOT NULL,
 voucher_id BIGINT UNSIGNED NOT NULL, line_no INT NOT NULL, kind VARCHAR(30) NOT NULL,
 source_id BIGINT UNSIGNED NOT NULL, amount DECIMAL(20,4) NOT NULL, source_revision INT NOT NULL,
 active BOOLEAN NOT NULL DEFAULT TRUE, active_id BIGINT UNSIGNED GENERATED ALWAYS AS (IF(active,source_id,NULL)) STORED,
 FOREIGN KEY(book_id,voucher_id) REFERENCES {{finance_db}}.finance_vouchers(book_id,id),
 UNIQUE KEY uq_posted_source(kind,active_id), INDEX idx_voucher(book_id,voucher_id)
) ENGINE=InnoDB;

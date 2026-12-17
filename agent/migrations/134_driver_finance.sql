-- Shared operational facts are attributed only on explicit payment / posting.
ALTER TABLE {{finance_db}}.finance_delivery_driver_settlements
 ADD COLUMN book_id BIGINT UNSIGNED NULL,
 ADD COLUMN payment_date DATE NULL,
 ADD INDEX ix_delivery_payment (book_id,status,payment_date),
 ADD CONSTRAINT fk_delivery_paid_book FOREIGN KEY(book_id) REFERENCES {{finance_db}}.finance_books(id);

CREATE TABLE {{finance_db}}.finance_driver_payments (
 id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
 book_id BIGINT UNSIGNED NOT NULL,
 kind ENUM('delivery','adjustment','pickup') NOT NULL,
 source_id BIGINT UNSIGNED NOT NULL,
 account_code VARCHAR(32) NOT NULL,
 reference VARCHAR(128) NOT NULL,
 attachment MEDIUMTEXT NULL,
 UNIQUE KEY uq_driver_payment_source(kind,source_id),
 UNIQUE KEY uq_driver_payment_ref(book_id,account_code,reference),
 FOREIGN KEY(book_id) REFERENCES {{finance_db}}.finance_books(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE {{finance_db}}.finance_delivery_income (
 id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
 tracking_number VARCHAR(64) NOT NULL,
 balance_order VARCHAR(128) NOT NULL,
 balance_type VARCHAR(128) NOT NULL,
 balance_date DATETIME(6) NOT NULL,
 amount DECIMAL(20,4) NOT NULL,
 included BOOLEAN NOT NULL,
 book_id BIGINT UNSIGNED NULL,
 revision INT UNSIGNED NOT NULL DEFAULT 1,
 UNIQUE KEY uq_delivery_balance_order(balance_order),
 INDEX ix_delivery_income_ticket(tracking_number),
 INDEX ix_delivery_income_month(book_id,included,balance_date),
 FOREIGN KEY(book_id) REFERENCES {{finance_db}}.finance_books(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE {{finance_db}}.finance_delivery_income_checks (
 tracking_number VARCHAR(64) PRIMARY KEY,
 checked_at DATETIME(6) NOT NULL,
 issue VARCHAR(128) NOT NULL,
 updated_by VARCHAR(128) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

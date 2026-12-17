-- 接货等发货费用只归属一个公司，绝不写入派件费或覆盖开单运输成本。
ALTER TABLE {{finance_db}}.finance_business_orders
    ADD UNIQUE KEY uq_business_order_owner (book_id,id);

CREATE TABLE {{finance_db}}.finance_driver_pickup_settlements (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    book_id BIGINT UNSIGNED NOT NULL,
    driver_id BIGINT UNSIGNED NOT NULL,
    driver_name VARCHAR(40) NOT NULL,
    settlement_date DATE NOT NULL,
    payable_total DECIMAL(20,2) NOT NULL,
    status ENUM('settled','paid') NOT NULL DEFAULT 'settled',
    revision INT UNSIGNED NOT NULL DEFAULT 1,
    created_by VARCHAR(128) NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    UNIQUE KEY uq_pickup_settlement (book_id,id),
    UNIQUE KEY uq_pickup_settlement_driver (book_id,id,driver_id),
    INDEX idx_pickup_settlement_day (book_id,settlement_date),
    FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books (id),
    FOREIGN KEY (driver_id) REFERENCES {{finance_db}}.finance_delivery_drivers (id),
    CHECK (payable_total > 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE {{finance_db}}.finance_driver_pickups (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    book_id BIGINT UNSIGNED NOT NULL,
    driver_id BIGINT UNSIGNED NOT NULL,
    business_date DATE NOT NULL,
    fee_name VARCHAR(50) NOT NULL,
    amount DECIMAL(20,2) NOT NULL,
    reference VARCHAR(100) NOT NULL,
    note VARCHAR(255) NOT NULL DEFAULT '',
    status ENUM('draft','confirmed','settled','paid','void') NOT NULL DEFAULT 'draft',
    active_reference VARCHAR(100) GENERATED ALWAYS AS (IF(status='void',NULL,reference)) STORED,
    settlement_id BIGINT UNSIGNED NULL,
    allocated_at DATETIME(6) NULL,
    revision INT UNSIGNED NOT NULL DEFAULT 1,
    created_by VARCHAR(128) NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    UNIQUE KEY uq_pickup_owner (book_id,id),
    UNIQUE KEY uq_pickup_trip (book_id,driver_id,active_reference,fee_name),
    INDEX idx_pickup_day (book_id,business_date),
    INDEX idx_pickup_driver_day (driver_id,business_date),
    FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books (id),
    FOREIGN KEY (driver_id) REFERENCES {{finance_db}}.finance_delivery_drivers (id),
    FOREIGN KEY (book_id,settlement_id,driver_id) REFERENCES {{finance_db}}.finance_driver_pickup_settlements (book_id,id,driver_id),
    CHECK (amount > 0),
    CHECK ((status IN ('settled','paid')) = (settlement_id IS NOT NULL))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE {{finance_db}}.finance_driver_pickup_allocations (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    book_id BIGINT UNSIGNED NOT NULL,
    pickup_id BIGINT UNSIGNED NOT NULL,
    order_id BIGINT UNSIGNED NOT NULL,
    amount DECIMAL(20,2) NOT NULL,
    created_by VARCHAR(128) NOT NULL,
    UNIQUE KEY uq_pickup_order (book_id,pickup_id,order_id),
    FOREIGN KEY (book_id,pickup_id) REFERENCES {{finance_db}}.finance_driver_pickups (book_id,id),
    FOREIGN KEY (book_id,order_id) REFERENCES {{finance_db}}.finance_business_orders (book_id,id),
    CHECK (amount > 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE {{finance_db}}.finance_driver_pickup_payments (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    book_id BIGINT UNSIGNED NOT NULL,
    settlement_id BIGINT UNSIGNED NOT NULL,
    payment_date DATE NOT NULL,
    account_code VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    amount DECIMAL(20,2) NOT NULL,
    reference VARCHAR(128) NOT NULL,
    attachment VARCHAR(255) NOT NULL DEFAULT '',
    revision INT UNSIGNED NOT NULL DEFAULT 1,
    created_by VARCHAR(128) NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    UNIQUE KEY uq_pickup_pay (book_id,settlement_id),
    UNIQUE KEY uq_pickup_payment_reference (book_id,account_code,reference),
    INDEX idx_pickup_paid_day (book_id,payment_date),
    FOREIGN KEY (book_id,settlement_id) REFERENCES {{finance_db}}.finance_driver_pickup_settlements (book_id,id),
    FOREIGN KEY (book_id,account_code) REFERENCES {{finance_db}}.finance_fund_accounts (book_id,account_code),
    CHECK (amount > 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

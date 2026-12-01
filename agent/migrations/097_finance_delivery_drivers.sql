-- 派件账单：分给司机与司机结算单（2026-12-01 用户定）。
-- 司机只登记名字（可停用、不删除）；派件账单里的单（没确认的也可以）分给一个司机；每个司机可以单独设一套
-- 派送费规则，没设就用默认那套（driver_id 为空）。结算只算已确认的单，金额用确认时记下的应付合计；
-- 生成结算单后这些单锁定（不能改分配、不能撤销确认），作废结算单才解锁。结算单另存当时每单的快照，
-- 作废后历史仍可查。本期不记总账。
-- {{finance_db}} is bound by the deployment runner, which then re-projects the agent_db views.

CREATE TABLE IF NOT EXISTS {{finance_db}}.finance_delivery_drivers (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    name VARCHAR(40) NOT NULL,
    status ENUM('active','disabled') NOT NULL DEFAULT 'active',
    created_by VARCHAR(128) NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    updated_by VARCHAR(128) NULL,
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    revision INT UNSIGNED NOT NULL DEFAULT 1,
    PRIMARY KEY (id),
    UNIQUE KEY uq_finance_delivery_drivers_name (name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 结算单：status settled（已结算，单锁定）/ paid（已付款）/ void（已作废，单解锁）。
CREATE TABLE IF NOT EXISTS {{finance_db}}.finance_delivery_driver_settlements (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    driver_id BIGINT UNSIGNED NOT NULL,
    status ENUM('settled','paid','void') NOT NULL DEFAULT 'settled',
    item_count INT UNSIGNED NOT NULL,
    delivery_total DECIMAL(20,4) NOT NULL,
    value_added_total DECIMAL(20,4) NOT NULL,
    payable_total DECIMAL(20,4) NOT NULL,
    arrival_from DATE NOT NULL,
    arrival_to DATE NOT NULL,
    note VARCHAR(200) NULL,
    created_by VARCHAR(128) NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    paid_by VARCHAR(128) NULL,
    paid_at DATETIME(6) NULL,
    voided_by VARCHAR(128) NULL,
    voided_at DATETIME(6) NULL,
    revision INT UNSIGNED NOT NULL DEFAULT 1,
    PRIMARY KEY (id),
    KEY idx_finance_delivery_driver_settlements_driver (driver_id, created_at),
    CONSTRAINT fk_finance_delivery_driver_settlements_driver FOREIGN KEY (driver_id)
        REFERENCES {{finance_db}}.finance_delivery_drivers (id),
    CONSTRAINT ck_finance_delivery_driver_settlements_count CHECK (item_count > 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 结算单明细：结算当时每单的快照，作废后保留。
CREATE TABLE IF NOT EXISTS {{finance_db}}.finance_delivery_driver_settlement_lines (
    settlement_id BIGINT UNSIGNED NOT NULL,
    tracking_number VARCHAR(64) NOT NULL,
    arrival_date DATE NOT NULL,
    pieces INT NULL,
    settlement_weight DECIMAL(20,4) NULL,
    delivery_fee DECIMAL(20,4) NULL,
    value_added_total DECIMAL(20,4) NOT NULL,
    payable_total DECIMAL(20,4) NOT NULL,
    confirmed_by VARCHAR(128) NULL,
    confirmed_at DATETIME(6) NULL,
    PRIMARY KEY (settlement_id, tracking_number),
    KEY idx_finance_delivery_driver_settlement_lines_code (tracking_number),
    CONSTRAINT fk_finance_delivery_driver_settlement_lines_settlement FOREIGN KEY (settlement_id)
        REFERENCES {{finance_db}}.finance_delivery_driver_settlements (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 每单分给哪个司机、在哪张结算单里。
ALTER TABLE {{finance_db}}.finance_delivery_bill_items
    ADD COLUMN driver_id BIGINT UNSIGNED NULL AFTER status,
    ADD COLUMN assigned_by VARCHAR(128) NULL AFTER driver_id,
    ADD COLUMN assigned_at DATETIME(6) NULL AFTER assigned_by,
    ADD COLUMN settlement_id BIGINT UNSIGNED NULL AFTER assigned_at,
    ADD KEY idx_finance_delivery_bill_items_driver (driver_id, status),
    ADD KEY idx_finance_delivery_bill_items_settlement (settlement_id),
    ADD CONSTRAINT fk_finance_delivery_bill_items_driver FOREIGN KEY (driver_id)
        REFERENCES {{finance_db}}.finance_delivery_drivers (id),
    ADD CONSTRAINT fk_finance_delivery_bill_items_settlement FOREIGN KEY (settlement_id)
        REFERENCES {{finance_db}}.finance_delivery_driver_settlements (id);

-- 司机单独的派送费规则：driver_id 为空是默认规则；同一司机（或默认）同一执行日期只有一版在用。
ALTER TABLE {{finance_db}}.finance_delivery_fee_rules
    ADD COLUMN driver_id BIGINT UNSIGNED NULL AFTER id,
    ADD CONSTRAINT fk_finance_delivery_fee_rules_driver FOREIGN KEY (driver_id)
        REFERENCES {{finance_db}}.finance_delivery_drivers (id);

ALTER TABLE {{finance_db}}.finance_delivery_fee_rules
    ADD COLUMN driver_scope BIGINT UNSIGNED AS (IFNULL(driver_id, 0)) STORED AFTER driver_id;

ALTER TABLE {{finance_db}}.finance_delivery_fee_rules
    DROP INDEX uq_finance_delivery_fee_rules_active,
    ADD UNIQUE KEY uq_finance_delivery_fee_rules_active (driver_scope, active_from);

-- 派件账单：其他增值费（2026-12-03 用户定）。
-- 每单可人工录入一笔“其他增值费”（金额≥0，大于 0 时必须写原因），默认 0；算进应付司机
-- （应付＝派送费＋增值费＋其他增值费）。确认前可改，确认后随确认锁定（要改先撤销确认，已进结算单的先作废结算单）；
-- 撤销确认不清掉它。结算单与明细另存其他增值费合计与每单的金额、原因。
-- {{finance_db}} is bound by the deployment runner, which then re-projects the agent_db views.

ALTER TABLE {{finance_db}}.finance_delivery_bill_items
    ADD COLUMN extra_fee DECIMAL(20,4) NOT NULL DEFAULT 0 AFTER value_added_total,
    ADD COLUMN extra_fee_reason VARCHAR(200) NOT NULL DEFAULT '' AFTER extra_fee,
    ADD COLUMN extra_fee_by VARCHAR(128) NULL AFTER extra_fee_reason,
    ADD COLUMN extra_fee_at DATETIME(6) NULL AFTER extra_fee_by,
    ADD CONSTRAINT ck_finance_delivery_bill_items_extra_fee CHECK (extra_fee >= 0 AND (extra_fee = 0 OR extra_fee_reason <> ''));

ALTER TABLE {{finance_db}}.finance_delivery_driver_settlements
    ADD COLUMN extra_fee_total DECIMAL(20,4) NOT NULL DEFAULT 0 AFTER value_added_total;

ALTER TABLE {{finance_db}}.finance_delivery_driver_settlement_lines
    ADD COLUMN extra_fee DECIMAL(20,4) NOT NULL DEFAULT 0 AFTER value_added_total,
    ADD COLUMN extra_fee_reason VARCHAR(200) NOT NULL DEFAULT '' AFTER extra_fee;

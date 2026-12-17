-- arrival_date retains the pricing day. Do not infer a source for existing snapshots or rewrite their amounts.
ALTER TABLE {{finance_db}}.finance_delivery_bill_items
    ADD COLUMN date_source ENUM('arrival','settlement','manual') NULL;

ALTER TABLE {{finance_db}}.finance_delivery_driver_settlement_lines
    ADD COLUMN date_source ENUM('arrival','settlement','manual') NULL;

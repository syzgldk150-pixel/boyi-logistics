-- Driver-only manual entries never imply a Ronghui receipt. Existing rows retain their source and amounts.
ALTER TABLE {{finance_db}}.finance_delivery_bill_items
    ADD COLUMN entry_source ENUM('ronghui','manual') NOT NULL DEFAULT 'ronghui',
    ADD COLUMN driver_to_pay DECIMAL(20,4) NULL,
    ADD COLUMN driver_edited BOOLEAN NOT NULL DEFAULT FALSE,
    DROP CHECK ck_finance_delivery_bill_items_confirmed,
    ADD CONSTRAINT ck_delivery_confirmation_source CHECK (
        status = 'open' OR (payable_total IS NOT NULL AND confirmed_at IS NOT NULL AND
          ((entry_source = 'ronghui' AND ronghui_amount IS NOT NULL AND
            (driver_edited OR (delivery_fee IS NULL) = (delivery_rule_id IS NULL)))
           OR (entry_source = 'manual' AND ronghui_amount IS NULL AND delivery_rule_id IS NULL
               AND driver_to_pay IS NOT NULL AND delivery_fee IS NOT NULL AND settlement_weight IS NOT NULL))));

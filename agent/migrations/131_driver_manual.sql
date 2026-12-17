-- 司机档案共用于派件与接货。原司机两项业务均可选，不改变既有归属。
ALTER TABLE {{finance_db}}.finance_delivery_drivers
    ADD COLUMN driver_type ENUM('fixed','temporary') NOT NULL DEFAULT 'fixed',
    ADD COLUMN service_role ENUM('delivery','pickup','both') NOT NULL DEFAULT 'both';

-- 人工草稿允许日期、派费、增值费待填。实结快照与司机手填费用独立，确认后金额必须完整。
ALTER TABLE {{finance_db}}.finance_delivery_bill_items
    MODIFY COLUMN arrival_date DATE NULL,
    MODIFY COLUMN value_added_total DECIMAL(20,4) NULL DEFAULT 0,
    DROP CHECK ck_delivery_confirmation_source,
    ADD CONSTRAINT ck_delivery_manual_confirmation CHECK (
        (entry_source='manual' AND status='open' AND payable_total IS NULL)
        OR (arrival_date IS NOT NULL AND value_added_total IS NOT NULL AND
            (status='open' OR (payable_total IS NOT NULL AND confirmed_at IS NOT NULL AND
              ((entry_source='ronghui' AND ronghui_amount IS NOT NULL AND
                (driver_edited OR (delivery_fee IS NULL) = (delivery_rule_id IS NULL)))
               OR (entry_source='manual' AND delivery_rule_id IS NULL AND delivery_fee IS NOT NULL
                   AND (ronghui_amount IS NULL OR ronghui_detail_json IS NOT NULL)))))));

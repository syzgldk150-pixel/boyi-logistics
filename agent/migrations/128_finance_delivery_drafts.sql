-- Named driver settlement drafts. No backfill or changes to existing scans or monetary rows.
CREATE TABLE IF NOT EXISTS {{finance_db}}.finance_delivery_drafts (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    driver_id BIGINT UNSIGNED NOT NULL,
    name VARCHAR(60) NOT NULL,
    source_settlement_id BIGINT UNSIGNED NULL,
    revision INT UNSIGNED NOT NULL DEFAULT 1,
    created_by VARCHAR(128) NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    updated_by VARCHAR(128) NOT NULL,
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (id),
    UNIQUE KEY uq_delivery_draft_name (driver_id, name),
    UNIQUE KEY uq_delivery_draft_source (source_settlement_id),
    CONSTRAINT fk_delivery_draft_source FOREIGN KEY (source_settlement_id)
        REFERENCES {{finance_db}}.finance_delivery_driver_settlements (id),
    CONSTRAINT fk_delivery_draft_driver FOREIGN KEY (driver_id)
        REFERENCES {{finance_db}}.finance_delivery_drivers (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS {{finance_db}}.finance_delivery_draft_items (
    tracking_number VARCHAR(64) NOT NULL,
    draft_id BIGINT UNSIGNED NOT NULL,
    PRIMARY KEY (tracking_number),
    KEY idx_delivery_draft_items (draft_id),
    CONSTRAINT fk_delivery_draft_item_draft FOREIGN KEY (draft_id)
        REFERENCES {{finance_db}}.finance_delivery_drafts (id) ON DELETE CASCADE,
    CONSTRAINT fk_delivery_draft_item_bill FOREIGN KEY (tracking_number)
        REFERENCES {{finance_db}}.finance_delivery_bill_items (tracking_number)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

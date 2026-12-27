-- The public reader still sees only receipt_share_items. Private uploads
-- and exclusions are link-local, even when two links match the same waybill.
CREATE TABLE IF NOT EXISTS {{waybill_db}}.receipt_share_overrides (
    share_id BIGINT UNSIGNED NOT NULL,
    image_id BIGINT UNSIGNED NOT NULL,
    platform VARCHAR(16) NOT NULL,
    waybill_no VARCHAR(128) NOT NULL,
    shipment_no VARCHAR(500) NOT NULL DEFAULT '',
    kind VARCHAR(16) NOT NULL,
    doc_date DATE NULL,
    is_upload TINYINT(1) NOT NULL DEFAULT 0,
    is_hidden TINYINT(1) NOT NULL DEFAULT 0,
    request_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    request_sha256 CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    actor_id VARCHAR(128) NOT NULL,
    changed_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (share_id, image_id),
    UNIQUE KEY uq_share_change_request (share_id, request_id),
    KEY ix_share_upload (image_id, is_upload),
    KEY ix_share_hidden (share_id, is_hidden, doc_date),
    KEY ix_share_overrides_order (share_id, platform, waybill_no)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- One bounded request per link. Consumed by the existing serialized Agent job.
CREATE TABLE IF NOT EXISTS {{waybill_db}}.receipt_share_rechecks (
    share_id BIGINT UNSIGNED NOT NULL,
    platform VARCHAR(16) NOT NULL,
    waybill_no VARCHAR(128) NOT NULL,
    request_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    requested_at DATETIME(6) NOT NULL,
    completed_at DATETIME(6) NULL,
    PRIMARY KEY (share_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

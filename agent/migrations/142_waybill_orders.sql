-- Human decisions and platform receipts belong to the order workflow.
-- These are not local waybills, transport scans or entries in the finance ledger.
CREATE TABLE waybill_order_sessions (
    order_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    person_id VARCHAR(80) NOT NULL,
    revision INT UNSIGNED NOT NULL,
    phase VARCHAR(24) NOT NULL,
    state_json JSON NOT NULL,
    creation_hash CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    manual_id BIGINT NULL,
    platform VARCHAR(16) NULL,
    platform_account VARCHAR(128) NULL,
    platform_number VARCHAR(40) NULL,
    updated_utc DATETIME(6) NOT NULL,
    PRIMARY KEY (order_id),
    UNIQUE KEY uq_platform_number (platform, platform_account, platform_number),
    UNIQUE KEY uq_order_manual (manual_id),
    KEY ix_order_owner (person_id, updated_utc)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE waybill_order_events (
    order_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    revision INT UNSIGNED NOT NULL,
    channel VARCHAR(12) NOT NULL,
    actor_hash CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    request_hash CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    action VARCHAR(28) NOT NULL,
    phase VARCHAR(24) NOT NULL,
    observed_utc DATETIME(6) NOT NULL,
    PRIMARY KEY (order_id, revision),
    UNIQUE KEY uq_order_action (order_id, request_hash, action)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE waybill_order_cards (
    message_hash CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    bindings_hash CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    order_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    created_utc DATETIME(6) NOT NULL,
    purpose VARCHAR(12) NOT NULL,
    delivery_json JSON NULL,
    PRIMARY KEY (message_hash, order_id),
    KEY ix_card_order (order_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE waybill_order_settings (
    setting_name VARCHAR(32) NOT NULL,
    setting_value VARCHAR(64) NOT NULL,
    updated_by VARCHAR(80) NOT NULL,
    updated_utc DATETIME(6) NOT NULL,
    PRIMARY KEY (setting_name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

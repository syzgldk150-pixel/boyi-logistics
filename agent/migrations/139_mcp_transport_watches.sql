-- MCP watches are evidence, not runnable jobs. No customer name, address, phone or order text.
CREATE TABLE mcp_transport_watches (
    owner_hash CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    order_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    platform VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    business_day DATE NOT NULL,
    identity_hash CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    evidence_hash CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    fields_json JSON NOT NULL,
    scope_hash CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    before_json JSON NOT NULL,
    waybill_no VARCHAR(40) CHARACTER SET ascii COLLATE ascii_bin NULL,
    account_hash CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NULL,
    state VARCHAR(24) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    revision BIGINT UNSIGNED NOT NULL DEFAULT 1,
    registered_utc DATETIME(6) NOT NULL,
    updated_utc DATETIME(6) NOT NULL,
    PRIMARY KEY (owner_hash, order_id),
    UNIQUE KEY uq_watch_order (platform, business_day, identity_hash),
    UNIQUE KEY uq_watch_waybill (platform, waybill_no),
    KEY ix_watch_day (owner_hash, platform, business_day, state)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE mcp_transport_observations (
    owner_hash CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    order_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    revision BIGINT UNSIGNED NOT NULL,
    state VARCHAR(24) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    reason VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    observed_utc DATETIME(6) NOT NULL,
    PRIMARY KEY (owner_hash, order_id, revision),
    CONSTRAINT fk_watch_seen FOREIGN KEY (owner_hash, order_id)
        REFERENCES mcp_transport_watches (owner_hash, order_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

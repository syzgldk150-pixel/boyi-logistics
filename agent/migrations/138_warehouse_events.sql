-- Append-only observation metadata. No image, file path, operator identity or video URL.
-- Event time is the original Beijing wall clock, normalized to milliseconds.
CREATE TABLE warehouse_observations (
    seq BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    event_id VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    track_id VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    pallet_id VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin NULL,
    code VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NULL,
    observed_local DATETIME(3) NOT NULL,
    camera TINYINT UNSIGNED NOT NULL,
    kind VARCHAR(16) CHARACTER SET ascii NOT NULL,
    payload JSON NOT NULL,
    content_hash BINARY(32) NOT NULL,
    received_utc DATETIME(3) NOT NULL,
    PRIMARY KEY (seq),
    UNIQUE KEY uq_warehouse_event_id (event_id),
    KEY ix_warehouse_time (observed_local, seq),
    KEY ix_warehouse_waybill (code, observed_local),
    KEY ix_warehouse_track (track_id, observed_local),
    KEY ix_warehouse_pallet (pallet_id, observed_local)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- A heartbeat is evidence of sync connectivity only, never camera coverage.
CREATE TABLE warehouse_sync_status (
    station TINYINT UNSIGNED NOT NULL,
    last_contact_utc DATETIME(3) NOT NULL,
    PRIMARY KEY (station)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

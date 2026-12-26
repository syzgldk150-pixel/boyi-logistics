-- A client ID remains suspended across credential rotations and slot changes.
CREATE TABLE mcp_client_controls (
    client_id VARCHAR(40) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    suspended TINYINT UNSIGNED NOT NULL,
    revision BIGINT UNSIGNED NOT NULL,
    changed_by BIGINT UNSIGNED NOT NULL,
    changed_utc DATETIME(6) NOT NULL,
    PRIMARY KEY (client_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE mcp_client_control_events (
    client_id VARCHAR(40) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    revision BIGINT UNSIGNED NOT NULL,
    suspended TINYINT UNSIGNED NOT NULL,
    changed_by BIGINT UNSIGNED NOT NULL,
    account_id BIGINT UNSIGNED NOT NULL,
    person_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    changed_utc DATETIME(6) NOT NULL,
    PRIMARY KEY (client_id,revision),
    CONSTRAINT fk_mcp_client_control FOREIGN KEY (client_id)
        REFERENCES mcp_client_controls (client_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

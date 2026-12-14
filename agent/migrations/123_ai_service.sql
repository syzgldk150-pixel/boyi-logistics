-- Single self-pickup line. Timelines refer to calls, never to copies of the media.
CREATE TABLE IF NOT EXISTS voice_settings (
 id INT PRIMARY KEY, revision INT NOT NULL, settings JSON NOT NULL, published CHAR(32) NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
INSERT IGNORE INTO voice_settings (id,revision,settings) VALUES (1,0,JSON_OBJECT());

CREATE TABLE IF NOT EXISTS voice_versions (
 id CHAR(32) PRIMARY KEY, body JSON NOT NULL, author VARCHAR(128) NOT NULL,
 created DATETIME(6) NOT NULL, reviewer VARCHAR(128), reviewed DATETIME(6)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS voice_devices (
 id VARCHAR(64) PRIMARY KEY, last_seen DATETIME(6), connected BOOLEAN NOT NULL,
 bluetooth BOOLEAN NOT NULL, busy BOOLEAN NOT NULL, sample_rate INT NOT NULL, sms_ready BOOLEAN NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS voice_batches (
 id CHAR(32) PRIMARY KEY, created DATETIME(6) NOT NULL, creator VARCHAR(128) NOT NULL,
 state VARCHAR(24) NOT NULL, approved_by VARCHAR(128), revision INT NOT NULL, reason VARCHAR(240),
 KEY by_created(created)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS voice_items (
 id CHAR(32) PRIMARY KEY, batch_id CHAR(32) NOT NULL, bills JSON NOT NULL,
 phone VARCHAR(16) NOT NULL, recipient_hash CHAR(64) NOT NULL, state VARCHAR(24) NOT NULL,
 reason VARCHAR(240) NOT NULL, KEY by_batch(batch_id,state), KEY by_number(phone)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS voice_calls (
 id CHAR(32) PRIMARY KEY, item_id CHAR(32), direction VARCHAR(12) NOT NULL, phone VARCHAR(24) NOT NULL,
 state VARCHAR(24) NOT NULL, started DATETIME(6) NOT NULL, answered DATETIME(6), ended DATETIME(6),
 handover DATETIME(6), version_id CHAR(32), notified BOOLEAN NOT NULL DEFAULT 0,
 media_state VARCHAR(32) NOT NULL DEFAULT 'NONE', transcript JSON NOT NULL,
 KEY by_date(started), KEY by_phone(phone,started), KEY by_item(item_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS voice_links (
 call_id CHAR(32) NOT NULL, provider VARCHAR(24) NOT NULL, waybill VARCHAR(64) NOT NULL,
 PRIMARY KEY(call_id,provider,waybill), KEY by_bill(provider,waybill)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS voice_recordings (
 id CHAR(32) PRIMARY KEY, call_id CHAR(32) NOT NULL, kind VARCHAR(16) NOT NULL, mime VARCHAR(48) NOT NULL,
 created DATETIME(6) NOT NULL, expires DATETIME(6) NOT NULL, hold BOOLEAN NOT NULL DEFAULT 0,
 deleted DATETIME(6), KEY by_call(call_id), KEY by_expiry(hold,expires)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS voice_sms (
 id CHAR(32) PRIMARY KEY, call_id CHAR(32) NOT NULL UNIQUE, created DATETIME(6) NOT NULL,
 state VARCHAR(20) NOT NULL, content VARCHAR(300) NOT NULL, actor VARCHAR(128) NOT NULL,
 updated DATETIME(6) NOT NULL, KEY by_date(created)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS voice_followups (
 call_id CHAR(32) PRIMARY KEY, reason VARCHAR(160) NOT NULL, state VARCHAR(24) NOT NULL,
 created DATETIME(6) NOT NULL, owner_id VARCHAR(128), result_text VARCHAR(500),
 alert_state VARCHAR(16), KEY by_state(state,created)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS voice_blocklist (
 phone VARCHAR(16) PRIMARY KEY, reason VARCHAR(128) NOT NULL, created DATETIME(6) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS voice_audit (
 id CHAR(32) PRIMARY KEY, created DATETIME(6) NOT NULL, actor VARCHAR(128) NOT NULL,
 action_name VARCHAR(64) NOT NULL, subject VARCHAR(128) NOT NULL, KEY by_subject(subject,created)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- One mobile event id per dial attempt or delivery exception. Keep the full call log off the server.
ALTER TABLE driver_events
    ADD COLUMN task_driver_id BIGINT UNSIGNED NULL,
    ADD COLUMN task_revision INT UNSIGNED NULL,
    ADD COLUMN client_id CHAR(32) NULL,
    ADD COLUMN tapped_at DATETIME(3) NULL,
    ADD COLUMN dial_id CHAR(32) NULL,
    ADD UNIQUE KEY uq_driver_client_event (client_id),
    ADD INDEX ix_driver_contact (action, tracking_number, task_driver_id, task_revision);

CREATE TABLE IF NOT EXISTS driver_event_images (
    event_id BIGINT UNSIGNED PRIMARY KEY,
    jpeg MEDIUMBLOB NOT NULL,
    CONSTRAINT fk_driver_event_image FOREIGN KEY (event_id) REFERENCES driver_events (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

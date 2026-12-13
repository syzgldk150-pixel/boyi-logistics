-- Delivery settlement is a shared business source. Its audit log has no ledger owner.
CREATE TABLE {{finance_db}}.finance_delivery_events (
 id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
 request_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL UNIQUE,
 request_sha256 CHAR(64) NOT NULL, action VARCHAR(48) NOT NULL,
 target_type VARCHAR(32) NOT NULL, target_id VARCHAR(64) NOT NULL,
 actor_id VARCHAR(128) NOT NULL, actor_name VARCHAR(128) NOT NULL,
 result_json JSON NOT NULL, created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
INSERT INTO {{finance_db}}.finance_delivery_events(request_id,request_sha256,action,target_type,target_id,actor_id,actor_name,result_json,created_at)
SELECT request_id,request_sha256,action,target_type,target_id,actor_id,actor_name,result_json,created_at
FROM {{finance_db}}.finance_events WHERE book_id=1 AND LEFT(action,9)='delivery_';

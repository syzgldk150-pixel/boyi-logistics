CREATE TABLE IF NOT EXISTS {{finance_db}}.finance_query_presets (
 id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
 owner_id VARCHAR(128) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
 name VARCHAR(48) NOT NULL, filters JSON NOT NULL,
 is_default TINYINT UNSIGNED NULL,
 UNIQUE KEY uq_finance_preset_owner (owner_id,name),
 UNIQUE KEY uq_finance_preset_default (owner_id,is_default)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

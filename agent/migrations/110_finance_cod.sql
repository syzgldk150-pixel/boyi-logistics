-- Immutable references to the original active payable entry.
CREATE TABLE IF NOT EXISTS {{finance_db}}.finance_cod_refs (
 entry_id BIGINT UNSIGNED PRIMARY KEY,
 channel ENUM('platform','offline') NOT NULL,
 trade_ref VARCHAR(128) NOT NULL,
 KEY idx_cod_ref(trade_ref)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- COD categories
INSERT IGNORE INTO {{finance_db}}.finance_cash_categories
 (name,direction,counter_account,is_transfer,keywords,sort_order,updated_by)
 SELECT '返代收货款','out','224101',0,'代收返款',155,'migration_110'
 WHERE NOT EXISTS (SELECT 1 FROM {{finance_db}}.finance_cash_categories WHERE direction='out' AND counter_account='224101');

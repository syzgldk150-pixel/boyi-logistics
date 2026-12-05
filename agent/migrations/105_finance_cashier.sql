-- 财务第③期出纳（2026-12-05 用户对照好会计“资金管理”实拍后定）：
-- 1. 日记账就是总账里资金科目（现金、银行、微信、支付宝、融辉预付款）的明细：在日记账录一笔，
--    当即按收支类型生成一张 journal 凭证（需审核）；凭证行记下收支类型和对方户名。
-- 2. 资金账户：每个资金科目一行，记开户行、账号、银行对账单期初、Excel 列对应和融辉账号；
--    每个资金账户有一个“页面导入”来源（finance_sources.kind='import'，没有连接器生产者），
--    导入的银行对账单与连接器交来的流水都存在 finance_source_lines。
-- 3. 对账单不再自动记账：先与日记账核对（自动按方向＋金额＋日期容差，或手工多对多），
--    没对上的行由人勾选、确认收支类型后“生成日记账”并自动核对。原“流水记账规则 / 暂记待审 /
--    待审 AI 建议”整套停用（finance_line_rules、finance_reviews 两表保留不再读写，线上无数据）。
-- 4. 收支类型（名称、方向、对方科目、关键字）预置物流常用，超级管理员增改停用；
--    内部转账类型不带对方科目，录入时选另一资金账户。
-- 5. 银行存款 1002 原为末级：只在没用过时改为上级，开户行账户由超级管理员在资金账户里新增（100201 起）。
-- {{finance_db}} is bound by the deployment runner, which then re-projects the agent_db views.

ALTER TABLE {{finance_db}}.finance_vouchers
    MODIFY COLUMN voucher_type ENUM('manual','opening','business_doc','source_line','settlement','reversal','closing','transfer','journal') NOT NULL;

ALTER TABLE {{finance_db}}.finance_sources
    MODIFY COLUMN kind ENUM('online','file','import') NOT NULL;

ALTER TABLE {{finance_db}}.finance_source_batches
    MODIFY COLUMN evidence_kind ENUM('http_observation','file','import') NOT NULL;

CREATE TABLE IF NOT EXISTS {{finance_db}}.finance_cash_categories (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    name VARCHAR(32) NOT NULL,
    direction ENUM('in','out') NOT NULL,
    counter_account VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NULL,
    is_transfer TINYINT(1) NOT NULL DEFAULT 0,
    keywords VARCHAR(500) NOT NULL DEFAULT '',
    sort_order INT NOT NULL DEFAULT 0,
    is_active TINYINT(1) NOT NULL DEFAULT 1,
    revision INT UNSIGNED NOT NULL DEFAULT 1,
    updated_by VARCHAR(128) NOT NULL,
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (id),
    UNIQUE KEY uq_finance_cash_categories_name (name),
    CONSTRAINT fk_finance_cash_categories_account FOREIGN KEY (counter_account) REFERENCES {{finance_db}}.finance_accounts (code),
    CONSTRAINT ck_finance_cash_categories_target CHECK ((is_transfer = 1) = (counter_account IS NULL))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

ALTER TABLE {{finance_db}}.finance_voucher_lines
    ADD COLUMN cash_category_id BIGINT UNSIGNED NULL AFTER source_line_id,
    ADD COLUMN counterparty_name VARCHAR(255) NULL AFTER cash_category_id;

CREATE TABLE IF NOT EXISTS {{finance_db}}.finance_fund_accounts (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    account_code VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    kind ENUM('cash','bank','wechat','alipay','platform') NOT NULL,
    display_name VARCHAR(64) NOT NULL,
    bank_name VARCHAR(64) NOT NULL DEFAULT '',
    account_no VARCHAR(64) NOT NULL DEFAULT '',
    import_source_id BIGINT UNSIGNED NOT NULL,
    statement_opening_date DATE NULL,
    statement_opening_balance DECIMAL(20,4) NULL,
    import_mapping_json JSON NULL,
    platform_account_id VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NULL,
    sort_order INT NOT NULL DEFAULT 0,
    is_enabled TINYINT(1) NOT NULL DEFAULT 1,
    revision INT UNSIGNED NOT NULL DEFAULT 1,
    updated_by VARCHAR(128) NOT NULL,
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (id),
    UNIQUE KEY uq_finance_fund_accounts_code (account_code),
    UNIQUE KEY uq_finance_fund_accounts_source (import_source_id),
    CONSTRAINT fk_finance_fund_accounts_account FOREIGN KEY (account_code) REFERENCES {{finance_db}}.finance_accounts (code),
    CONSTRAINT fk_finance_fund_accounts_source FOREIGN KEY (import_source_id) REFERENCES {{finance_db}}.finance_sources (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 一次核对：若干对账单行对若干总账分录（资金科目一侧），两边合计相等。
CREATE TABLE IF NOT EXISTS {{finance_db}}.finance_reconciliations (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    account_code VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    method ENUM('auto','manual','generated') NOT NULL,
    amount DECIMAL(20,4) NOT NULL,
    status ENUM('active','cancelled') NOT NULL DEFAULT 'active',
    created_by VARCHAR(128) NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    cancelled_by VARCHAR(128) NULL,
    cancelled_at DATETIME(6) NULL,
    PRIMARY KEY (id),
    KEY idx_finance_reconciliations_account (account_code, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS {{finance_db}}.finance_reconciliation_items (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    reconciliation_id BIGINT UNSIGNED NOT NULL,
    statement_line_id BIGINT UNSIGNED NULL,
    gl_entry_id BIGINT UNSIGNED NULL,
    is_active TINYINT(1) NOT NULL DEFAULT 1,
    active_statement_line_id BIGINT UNSIGNED GENERATED ALWAYS AS (IF(is_active = 1, statement_line_id, NULL)) STORED,
    active_gl_entry_id BIGINT UNSIGNED GENERATED ALWAYS AS (IF(is_active = 1, gl_entry_id, NULL)) STORED,
    PRIMARY KEY (id),
    UNIQUE KEY uq_finance_reconciliation_items_line (active_statement_line_id),
    UNIQUE KEY uq_finance_reconciliation_items_gl (active_gl_entry_id),
    KEY idx_finance_reconciliation_items_recon (reconciliation_id),
    KEY idx_finance_reconciliation_items_statement (statement_line_id),
    KEY idx_finance_reconciliation_items_entry (gl_entry_id),
    CONSTRAINT fk_finance_reconciliation_items_recon FOREIGN KEY (reconciliation_id) REFERENCES {{finance_db}}.finance_reconciliations (id),
    CONSTRAINT fk_finance_reconciliation_items_line FOREIGN KEY (statement_line_id) REFERENCES {{finance_db}}.finance_source_lines (id),
    CONSTRAINT fk_finance_reconciliation_items_gl FOREIGN KEY (gl_entry_id) REFERENCES {{finance_db}}.finance_gl_entries (id),
    CONSTRAINT ck_finance_reconciliation_items_side CHECK ((statement_line_id IS NULL) <> (gl_entry_id IS NULL))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS {{finance_db}}.finance_cash_settings (
    id TINYINT UNSIGNED NOT NULL,
    content_json JSON NOT NULL,
    revision INT UNSIGNED NOT NULL DEFAULT 1,
    updated_by VARCHAR(128) NOT NULL,
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (id),
    CONSTRAINT ck_finance_cash_settings_singleton CHECK (id = 1)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---------- 银行存款改为上级（没用过时） ----------
UPDATE {{finance_db}}.finance_accounts a SET a.is_group=1, a.revision=a.revision+1
 WHERE a.code='1002' AND a.is_group=0
   AND NOT EXISTS (SELECT 1 FROM {{finance_db}}.finance_gl_entries g WHERE g.account_code=a.code)
   AND NOT EXISTS (SELECT 1 FROM {{finance_db}}.finance_voucher_lines l WHERE l.account_code=a.code)
   AND NOT EXISTS (SELECT 1 FROM {{finance_db}}.finance_opening_balances o WHERE o.account_code=a.code)
   AND NOT EXISTS (SELECT 1 FROM {{finance_db}}.finance_sources s WHERE s.fund_account=a.code);

-- ---------- 出纳预置（测试重放的标记，勿改） ----------
INSERT IGNORE INTO {{finance_db}}.finance_cash_settings (id, content_json, updated_by) VALUES
    (1, JSON_OBJECT('date_window_days', 3, 'require_counterparty', FALSE), 'migration_105');

INSERT IGNORE INTO {{finance_db}}.finance_sources (source_key, display_name, kind, provider, fund_account, created_by)
SELECT CONCAT('import_', a.code), CONCAT(a.name, ' 对账单导入'), 'import', 'import', a.code, 'migration_105'
  FROM {{finance_db}}.finance_accounts a
 WHERE a.code IN ('1001', '101201', '101202', '101203', '101204', '101205') AND a.is_group=0;

INSERT IGNORE INTO {{finance_db}}.finance_fund_accounts (account_code, kind, display_name, import_source_id, sort_order, updated_by)
SELECT a.code,
       CASE a.code WHEN '1001' THEN 'cash' WHEN '101201' THEN 'wechat' WHEN '101202' THEN 'alipay' ELSE 'platform' END,
       a.name, s.id,
       CASE a.code WHEN '1001' THEN 10 WHEN '101201' THEN 30 WHEN '101202' THEN 40 ELSE 50 END,
       'migration_105'
  FROM {{finance_db}}.finance_accounts a
  JOIN {{finance_db}}.finance_sources s ON s.source_key=CONCAT('import_', a.code)
 WHERE a.code IN ('1001', '101201', '101202', '101203', '101204', '101205') AND a.is_group=0;

INSERT IGNORE INTO {{finance_db}}.finance_cash_categories
    (name, direction, counter_account, is_transfer, keywords, sort_order, updated_by)
SELECT c.name, c.direction, IF(c.is_transfer, NULL, IF(leaf.code IS NULL, c.fallback, c.counter)), c.is_transfer, c.keywords, c.sort_order, 'migration_105'
  FROM (SELECT '收运费' AS name, 'in' AS direction, '500101' AS counter, '500101' AS fallback, 0 AS is_transfer,
               '运费,寄件费,现付,现结' AS keywords, 10 AS sort_order
        UNION ALL SELECT '收月结款', 'in', '112201', '112201', 0, '月结,回款,结算款', 20
        UNION ALL SELECT '收到付款', 'in', '112202', '112202', 0, '到付', 30
        UNION ALL SELECT '收代收货款', 'in', '224101', '224101', 0, '代收', 40
        UNION ALL SELECT '收平台补贴', 'in', '505102', '505102', 0, '补贴,返利,奖励', 50
        UNION ALL SELECT '收回押金', 'in', '122101', '122101', 0, '退押金,押金退还,保证金退还', 60
        UNION ALL SELECT '利息收入', 'in', '560302', '560302', 0, '利息,结息', 70
        UNION ALL SELECT '付派送费', 'out', '540102', '540102', 0, '派送费,派费', 110
        UNION ALL SELECT '付干线运费', 'out', '540101', '540101', 0, '中转费,干线,运输费', 120
        UNION ALL SELECT '平台充值', 'out', '112301', '112301', 0, '充值,预存', 130
        UNION ALL SELECT '付供应商款', 'out', '220202', '220202', 0, '货款,供应商', 140
        UNION ALL SELECT '报销', 'out', '560205', '560205', 0, '报销,办公', 150
        UNION ALL SELECT '发工资', 'out', '2211', '2211', 0, '工资,薪资,代发', 160
        UNION ALL SELECT '交税', 'out', '222101', '2221', 0, '税,缴税,税款', 170
        UNION ALL SELECT '银行手续费', 'out', '560301', '560301', 0, '手续费,服务费,工本费,年费', 180
        UNION ALL SELECT '付房租', 'out', '560202', '560202', 0, '房租,租金', 190
        UNION ALL SELECT '车辆费用', 'out', '560203', '560203', 0, '油费,加油,过路,ETC,维修', 200
        UNION ALL SELECT '付押金', 'out', '122101', '122101', 0, '押金,保证金', 210
        UNION ALL SELECT '员工借款', 'out', '122102', '122102', 0, '借款,备用金', 220
        UNION ALL SELECT '罚款赔款', 'out', '571101', '571101', 0, '罚款,赔款,赔偿', 230
        UNION ALL SELECT '内部转入', 'in', NULL, NULL, 1, '转入,提现', 300
        UNION ALL SELECT '内部转出', 'out', NULL, NULL, 1, '转出,转账至', 310) c
  LEFT JOIN {{finance_db}}.finance_accounts leaf ON leaf.code=c.counter AND leaf.is_group=0
 WHERE c.is_transfer=1 OR IF(leaf.code IS NULL, c.fallback, c.counter) IN (SELECT code FROM {{finance_db}}.finance_accounts WHERE is_group=0);

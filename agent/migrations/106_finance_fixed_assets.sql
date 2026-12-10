-- 财务第④期固定资产（2026-12-10 用户对照好会计“固定资产”实拍后定）：
-- 1. 折旧方法：年限平均法、双倍余额递减法（最后两年改直线）、不提折旧；按《小企业会计准则》
--    当月增加当月不提、下月起提，当月减少当月照提、下月起不提；提足不再提，提前报废不补提；不做减值。
-- 2. 资产卡片（finance_assets）记原值、预计使用月份、残值率、折旧科目等；开始使用月早于录入月的为
--    原始卡片，期初累计折旧手填，不生成购入凭证；其余为新增卡片，可在“变动·生成凭证”生成购入凭证
--    （借 1601，贷方科目当时选），卡片标了“已在日记账/凭证里记过”的不生成。
-- 3. 计提折旧是期末结转的系统模板（kind='depreciation'，S05）：按卡片算本月应提，按费用科目×累计折旧科目
--    合并成一张凭证；生成时把每张卡片本次计提写入 finance_asset_depreciation（以凭证有效为准，凭证删除或
--    作废后这些记录自动不算）。清理（处置）要先生成当月折旧凭证，再生成清理凭证（借 1606、借 1602，贷 1601）；
--    处置收入与清理费用经日记账记入 1606；“结转固定资产清理”（S06）把 1606 余额转入营业外收入/支出。
-- 4. 变动（finance_asset_changes）：新增、清理、原值调整（生成凭证）、部门/人员/地点、折旧参数，记前后值。
-- 5. 补科目 1601 固定资产、1602 累计折旧、1606 固定资产清理、560209 折旧费（管理费用下）、
--    571102 非流动资产处置净损失（营业外支出下）；资产负债表补“固定资产”“固定资产清理”两行。
-- 6. 资产类别预置五类（房屋、机器、器具家具、运输工具、电子设备），年限按税法最低年限，残值率 5%。
-- {{finance_db}} is bound by the deployment runner, which then re-projects the agent_db views.

ALTER TABLE {{finance_db}}.finance_vouchers
    MODIFY COLUMN voucher_type ENUM('manual','opening','business_doc','source_line','settlement','reversal','closing','transfer','journal','asset') NOT NULL;

ALTER TABLE {{finance_db}}.finance_transfer_templates
    MODIFY COLUMN kind ENUM('mapping','formula','profit_loss','year_end','vat','surtax','income_tax','depreciation','asset_clearing') NOT NULL;

-- ---------- 科目 ----------
INSERT IGNORE INTO {{finance_db}}.finance_accounts
    (code, name, parent_code, root_type, account_type, normal_balance, is_group, cash_flow_category) VALUES
    ('1601', '固定资产', NULL, 'asset', 'other', 'debit', 0, 'investing'),
    ('1602', '累计折旧', NULL, 'asset', 'other', 'credit', 0, 'investing'),
    ('1606', '固定资产清理', NULL, 'asset', 'other', 'debit', 0, 'investing');

INSERT IGNORE INTO {{finance_db}}.finance_accounts
    (code, name, parent_code, root_type, account_type, normal_balance, is_group, cash_flow_category)
SELECT c.code, c.name, p.code, p.root_type, p.account_type, p.normal_balance, 0, p.cash_flow_category
  FROM {{finance_db}}.finance_accounts p
  JOIN (SELECT '560209' AS code, '折旧费' AS name, '5602' AS parent
        UNION ALL SELECT '571102', '非流动资产处置净损失', '5711') c ON c.parent=p.code
 WHERE p.is_group=1;

INSERT IGNORE INTO {{finance_db}}.finance_report_lines (account_code, statement, line_key) VALUES
    ('1601', 'balance_sheet', 'fixed_assets'),
    ('1602', 'balance_sheet', 'fixed_assets'),
    ('1606', 'balance_sheet', 'fixed_assets_clearing');

-- ---------- 资产类别 ----------
CREATE TABLE IF NOT EXISTS {{finance_db}}.finance_asset_categories (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    code VARCHAR(16) NOT NULL,
    name VARCHAR(32) NOT NULL,
    method ENUM('straight_line','double_declining','none') NOT NULL DEFAULT 'straight_line',
    months INT UNSIGNED NOT NULL,
    residual_rate DECIMAL(7,4) NOT NULL DEFAULT 5,
    expense_account VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    accum_account VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    sort_order INT NOT NULL DEFAULT 0,
    is_active TINYINT(1) NOT NULL DEFAULT 1,
    revision INT UNSIGNED NOT NULL DEFAULT 1,
    updated_by VARCHAR(128) NOT NULL,
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (id),
    UNIQUE KEY uq_finance_asset_categories_code (code),
    UNIQUE KEY uq_finance_asset_categories_name (name),
    CONSTRAINT fk_finance_asset_categories_expense FOREIGN KEY (expense_account) REFERENCES {{finance_db}}.finance_accounts (code),
    CONSTRAINT fk_finance_asset_categories_accum FOREIGN KEY (accum_account) REFERENCES {{finance_db}}.finance_accounts (code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---------- 资产卡片 ----------
CREATE TABLE IF NOT EXISTS {{finance_db}}.finance_assets (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    code VARCHAR(16) NOT NULL,
    name VARCHAR(64) NOT NULL,
    category_id BIGINT UNSIGNED NOT NULL,
    spec VARCHAR(64) NOT NULL DEFAULT '',
    quantity VARCHAR(16) NOT NULL DEFAULT '1',
    department VARCHAR(64) NOT NULL DEFAULT '',
    user_name VARCHAR(64) NOT NULL DEFAULT '',
    location VARCHAR(64) NOT NULL DEFAULT '',
    start_date DATE NOT NULL,
    entry_month CHAR(7) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    method ENUM('straight_line','double_declining','none') NOT NULL,
    original_value DECIMAL(20,4) NOT NULL,
    months INT UNSIGNED NOT NULL,
    residual_rate DECIMAL(7,4) NOT NULL,
    opening_accumulated DECIMAL(20,4) NOT NULL DEFAULT 0,
    expense_account VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    accum_account VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    purchase_recorded TINYINT(1) NOT NULL DEFAULT 0,
    note VARCHAR(255) NOT NULL DEFAULT '',
    status ENUM('in_use','disposed') NOT NULL DEFAULT 'in_use',
    disposed_month CHAR(7) CHARACTER SET ascii COLLATE ascii_bin NULL,
    revision INT UNSIGNED NOT NULL DEFAULT 1,
    created_by VARCHAR(128) NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    updated_by VARCHAR(128) NOT NULL,
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (id),
    UNIQUE KEY uq_finance_assets_code (code),
    KEY idx_finance_assets_entry (entry_month),
    CONSTRAINT fk_finance_assets_category FOREIGN KEY (category_id) REFERENCES {{finance_db}}.finance_asset_categories (id),
    CONSTRAINT fk_finance_assets_expense FOREIGN KEY (expense_account) REFERENCES {{finance_db}}.finance_accounts (code),
    CONSTRAINT fk_finance_assets_accum FOREIGN KEY (accum_account) REFERENCES {{finance_db}}.finance_accounts (code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---------- 变动 ----------
CREATE TABLE IF NOT EXISTS {{finance_db}}.finance_asset_changes (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    asset_id BIGINT UNSIGNED NOT NULL,
    period_month CHAR(7) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    change_type ENUM('add','dispose','value','transfer','params') NOT NULL,
    before_json JSON NULL,
    after_json JSON NOT NULL,
    note VARCHAR(255) NOT NULL DEFAULT '',
    voucher_id BIGINT UNSIGNED NULL,
    created_by VARCHAR(128) NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    PRIMARY KEY (id),
    KEY idx_finance_asset_changes_asset (asset_id, id),
    KEY idx_finance_asset_changes_month (period_month),
    CONSTRAINT fk_finance_asset_changes_asset FOREIGN KEY (asset_id) REFERENCES {{finance_db}}.finance_assets (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---------- 每张卡片每次计提（凭证有效才算） ----------
CREATE TABLE IF NOT EXISTS {{finance_db}}.finance_asset_depreciation (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    asset_id BIGINT UNSIGNED NOT NULL,
    period_month CHAR(7) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    amount DECIMAL(20,4) NOT NULL,
    voucher_id BIGINT UNSIGNED NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    PRIMARY KEY (id),
    UNIQUE KEY uq_finance_asset_depreciation (asset_id, period_month, voucher_id),
    KEY idx_finance_asset_depreciation_month (period_month),
    KEY idx_finance_asset_depreciation_voucher (voucher_id),
    CONSTRAINT fk_finance_asset_depreciation_asset FOREIGN KEY (asset_id) REFERENCES {{finance_db}}.finance_assets (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---------- 固定资产预置（测试重放的标记，勿改） ----------
-- ---------- 预置类别（年限按企业所得税法最低折旧年限） ----------
INSERT IGNORE INTO {{finance_db}}.finance_asset_categories
    (code, name, method, months, residual_rate, expense_account, accum_account, sort_order, updated_by)
SELECT c.code, c.name, 'straight_line', c.months, 5, '560209', '1602', c.sort_order, 'migration_106'
  FROM (SELECT '01' AS code, '房屋、建筑物' AS name, 240 AS months, 10 AS sort_order
        UNION ALL SELECT '02', '机器、机械和其他生产设备', 120, 20
        UNION ALL SELECT '03', '器具、工具、家具', 60, 30
        UNION ALL SELECT '04', '运输工具', 48, 40
        UNION ALL SELECT '05', '电子设备', 36, 50) c
 WHERE EXISTS (SELECT 1 FROM {{finance_db}}.finance_accounts WHERE code='560209');

-- ---------- 期末结转系统模板 ----------
INSERT IGNORE INTO {{finance_db}}.finance_transfer_templates
    (code, name, kind, is_builtin, sort_order, is_active, summary, content_json, updated_by) VALUES
    ('S05', '计提折旧', 'depreciation', 1, 50, 1, '计提{月份}折旧', JSON_OBJECT(), 'migration_106'),
    ('S06', '结转固定资产清理', 'asset_clearing', 1, 60, 1, '结转{月份}固定资产清理净损益',
     JSON_OBJECT('clearing_account', '1606', 'gain_account', '5301', 'loss_account', '571102'), 'migration_106');

-- ---------- 日记账收支类型 ----------
INSERT IGNORE INTO {{finance_db}}.finance_cash_categories
    (name, direction, counter_account, is_transfer, keywords, sort_order, updated_by) VALUES
    ('处置资产收入', 'in', '1606', 0, '卖车,处置,变卖,残值', 80, 'migration_106'),
    ('资产清理费用', 'out', '1606', 0, '清理费,拆除', 240, 'migration_106');

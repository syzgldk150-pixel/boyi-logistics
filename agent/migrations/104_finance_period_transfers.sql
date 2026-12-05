-- 财务第②期期末结转与结账（2026-12-05 用户对照好会计实拍后定）：
-- 1. 结转损益、税金计提、自定义结转都由人在“期末结转”页勾选、测算金额后点“生成凭证”，
--    生成的是普通凭证（要审核）；封账不再自动生成结转凭证，只检查损益科目已转平
--    （12 月另查本年利润已转入未分配利润）。
-- 2. 结转模板（都有模版编码＋名称）：对应结转、公式结转（超级管理员自己建），以及系统模板：
--    计提增值税（小规模 1%，从含税收入中拆出）、计提附加税（六税两费减半）、
--    计提所得税（小微企业标准，按季）、结转损益、结转本年利润到未分配利润。
-- 3. 结转损益与年末结转为 closing 凭证（不计入利润表）；其余为 transfer 凭证（计入利润表）。
--    结转凭证以 ref_type='transfer_template'、ref_id='{模板id}:{月份}' 关联模板，用来算“本月已转”。
-- 4. 标错凭证：审核人标记有错并写原因，改好后取消；本月有未处理的标错凭证不能结账。
-- 5. 结账检查的提醒阈值（资产赤字科目、往来挂账天数、费用限额）存 finance_close_rules，超级管理员可改。
-- 6. 补科目：5403 税金及附加、5801 所得税费用、5602 下的业务招待费/职工福利费/职工教育经费；
--    应交税费 2221、销售费用 5601 原为末级，只有在没用过时才改为上级并补明细（用过的保持原样，
--    由超级管理员在规则设置里另选科目）。
-- {{finance_db}} is bound by the deployment runner, which then re-projects the agent_db views.

ALTER TABLE {{finance_db}}.finance_vouchers
    MODIFY COLUMN voucher_type ENUM('manual','opening','business_doc','source_line','settlement','reversal','closing','transfer') NOT NULL,
    ADD COLUMN error_note VARCHAR(255) NULL AFTER deleted_at,
    ADD COLUMN error_flagged_by VARCHAR(128) NULL AFTER error_note,
    ADD COLUMN error_flagged_at DATETIME(6) NULL AFTER error_flagged_by,
    ADD KEY idx_finance_vouchers_error (period_month, error_flagged_at);

CREATE TABLE IF NOT EXISTS {{finance_db}}.finance_transfer_templates (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    code VARCHAR(32) NOT NULL,
    name VARCHAR(64) NOT NULL,
    kind ENUM('mapping','formula','profit_loss','year_end','vat','surtax','income_tax') NOT NULL,
    is_builtin TINYINT(1) NOT NULL DEFAULT 0,
    sort_order INT NOT NULL DEFAULT 0,
    is_active TINYINT(1) NOT NULL DEFAULT 1,
    summary VARCHAR(255) NOT NULL DEFAULT '',
    content_json JSON NOT NULL,
    revision INT UNSIGNED NOT NULL DEFAULT 1,
    updated_by VARCHAR(128) NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (id),
    UNIQUE KEY uq_finance_transfer_templates_code (code),
    UNIQUE KEY uq_finance_transfer_templates_name (name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS {{finance_db}}.finance_close_rules (
    id TINYINT UNSIGNED NOT NULL,
    content_json JSON NOT NULL,
    revision INT UNSIGNED NOT NULL DEFAULT 1,
    updated_by VARCHAR(128) NOT NULL,
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (id),
    CONSTRAINT ck_finance_close_rules_singleton CHECK (id = 1)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---------- 科目 ----------
INSERT IGNORE INTO {{finance_db}}.finance_accounts
    (code, name, parent_code, root_type, account_type, normal_balance, is_group, cash_flow_category) VALUES
    ('5403', '税金及附加', NULL, 'profit_loss', 'expense', 'debit', 0, 'operating'),
    ('5801', '所得税费用', NULL, 'profit_loss', 'expense', 'debit', 0, 'operating'),
    ('560206', '业务招待费', '5602', 'profit_loss', 'expense', 'debit', 0, 'operating'),
    ('560207', '职工福利费', '5602', 'profit_loss', 'expense', 'debit', 0, 'operating'),
    ('560208', '职工教育经费', '5602', 'profit_loss', 'expense', 'debit', 0, 'operating');

INSERT IGNORE INTO {{finance_db}}.finance_report_lines (account_code, statement, line_key) VALUES
    ('5403', 'profit_loss', 'taxes'),
    ('5801', 'profit_loss', 'income_tax');

UPDATE {{finance_db}}.finance_accounts a SET a.is_group=1, a.revision=a.revision+1
 WHERE a.code IN ('2221', '5601') AND a.is_group=0
   AND NOT EXISTS (SELECT 1 FROM {{finance_db}}.finance_gl_entries g WHERE g.account_code=a.code)
   AND NOT EXISTS (SELECT 1 FROM {{finance_db}}.finance_voucher_lines l WHERE l.account_code=a.code)
   AND NOT EXISTS (SELECT 1 FROM {{finance_db}}.finance_opening_balances o WHERE o.account_code=a.code);

INSERT IGNORE INTO {{finance_db}}.finance_accounts
    (code, name, parent_code, root_type, account_type, normal_balance, is_group, cash_flow_category)
SELECT c.code, c.name, p.code, p.root_type, p.account_type, p.normal_balance, 0, p.cash_flow_category
  FROM {{finance_db}}.finance_accounts p
  JOIN (SELECT '222101' AS code, '应交增值税' AS name, '2221' AS parent
        UNION ALL SELECT '222102', '应交城市维护建设税', '2221'
        UNION ALL SELECT '222103', '应交教育费附加', '2221'
        UNION ALL SELECT '222104', '应交地方教育附加', '2221'
        UNION ALL SELECT '222105', '应交所得税', '2221'
        UNION ALL SELECT '560101', '广告费', '5601') c ON c.parent=p.code
 WHERE p.is_group=1;

-- ---------- 结转模板 ----------
INSERT IGNORE INTO {{finance_db}}.finance_transfer_templates
    (code, name, kind, is_builtin, sort_order, is_active, summary, content_json, updated_by) VALUES
    ('S01', '计提增值税', 'vat', 1, 100, 1, '计提{月份}增值税',
     JSON_OBJECT('rate', '1', 'income_accounts', JSON_ARRAY('5001', '5051'), 'payable_account', '222101'), 'migration_104'),
    ('S02', '计提附加税', 'surtax', 1, 110, 1, '计提{月份}附加税',
     JSON_OBJECT('frequency', 'month', 'base_accounts', JSON_ARRAY('222101'), 'expense_account', '5403',
                 'items', JSON_ARRAY(JSON_OBJECT('name', '城市维护建设税', 'account_code', '222102', 'rate', '0.5'),
                                     JSON_OBJECT('name', '教育费附加', 'account_code', '222103', 'rate', '1.5'),
                                     JSON_OBJECT('name', '地方教育附加', 'account_code', '222104', 'rate', '1'))), 'migration_104'),
    ('S03', '计提所得税', 'income_tax', 1, 120, 1, '计提{月份}所得税',
     JSON_OBJECT('method', 'small', 'fixed_rate', '25', 'expense_account', '5801', 'payable_account', '222105',
                 'brackets', JSON_ARRAY(JSON_OBJECT('upto', '3000000', 'ratio', '25', 'rate', '20')),
                 'over_ratio', '100', 'over_rate', '25'), 'migration_104'),
    ('S09', '结转损益', 'profit_loss', 1, 900, 1, '期末结转损益 {月份}', JSON_OBJECT('separate', FALSE), 'migration_104'),
    ('S10', '结转本年利润到未分配利润', 'year_end', 1, 950, 1, '年末结转本年利润 {年份}', JSON_OBJECT(), 'migration_104');

-- ---------- 结账检查的提醒阈值 ----------
INSERT IGNORE INTO {{finance_db}}.finance_close_rules (id, content_json, updated_by) VALUES
    (1, JSON_OBJECT('asset_accounts', JSON_ARRAY('1001', '1002', '1012', '1123'), 'aging_days', 365,
                    'revenue_accounts', JSON_ARRAY('5001', '5051'), 'wage_accounts', JSON_ARRAY('560201'),
                    'entertainment_account', '560206', 'entertainment_ratio', '60', 'entertainment_revenue_permille', '5',
                    'advertising_account', '560101', 'advertising_percent', '15',
                    'welfare_account', '560207', 'welfare_percent', '14',
                    'education_account', '560208', 'education_percent', '8'), 'migration_104');

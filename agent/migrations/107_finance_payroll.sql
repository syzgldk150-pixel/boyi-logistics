-- 财务第⑤期工资（2026-12-10 用户对照好会计“工资管理”实拍后定）：
-- 1. 员工（finance_employees）按部门（finance_departments，超级管理员维护，每个部门选工资费用科目、社保费用科目，
--    可挂一个网点）。派件司机不进工资表（走派件账单的司机结算单）。不存身份证号、银行账号（不报税、不代发）。
-- 2. 工资项目（finance_payroll_items）分税前加项、税前减项、税后减项，只照好会计预置基本工资、津贴、绩效、扣款。
-- 3. 社保公积金（finance_social_items）预置七项名称，基数和公司/个人比例留空由超级管理员照缴费通知填，
--    没填比例的不计算；员工可单独设社保基数、公积金基数或不缴。
-- 4. 工资表（finance_payrolls 每月一张，finance_payroll_lines 一人一行）：服务端算应发、社保公积金、
--    个税（累计预扣法，参考值与最终值分存，最终值可改成申报数）、实发。
-- 5. 当月计提、次月发放：计提是期末结转系统模板 S07（kind='payroll_accrual'，按部门借费用、贷应付职工薪酬）；
--    发放在工资表上生成（voucher_type='payroll'）：借应付职工薪酬，贷资金账户（实发）、代扣社保公积金、应交个税、税后减项科目。
-- 6. 科目：2211 没用过时改为上级并建 221101 工资、221102 社会保险费、221103 住房公积金；用过就整笔记 2211。
--    224102 代扣个人社保公积金、222106 应交个人所得税（222101–222105 已被增值税、附加税、所得税占用）。
--    这些科目记在 finance_payroll_settings，超级管理员可改。
-- {{finance_db}} is bound by the deployment runner, which then re-projects the agent_db views.

ALTER TABLE {{finance_db}}.finance_vouchers
    MODIFY COLUMN voucher_type ENUM('manual','opening','business_doc','source_line','settlement','reversal','closing','transfer','journal','asset','payroll') NOT NULL;

ALTER TABLE {{finance_db}}.finance_transfer_templates
    MODIFY COLUMN kind ENUM('mapping','formula','profit_loss','year_end','vat','surtax','income_tax','depreciation','asset_clearing','payroll_accrual') NOT NULL;

-- ---------- 科目 ----------
UPDATE {{finance_db}}.finance_accounts a SET a.is_group=1, a.revision=a.revision+1
 WHERE a.code='2211' AND a.is_group=0
   AND NOT EXISTS (SELECT 1 FROM {{finance_db}}.finance_gl_entries g WHERE g.account_code=a.code)
   AND NOT EXISTS (SELECT 1 FROM {{finance_db}}.finance_voucher_lines l WHERE l.account_code=a.code)
   AND NOT EXISTS (SELECT 1 FROM {{finance_db}}.finance_opening_balances o WHERE o.account_code=a.code);

INSERT IGNORE INTO {{finance_db}}.finance_accounts
    (code, name, parent_code, root_type, account_type, normal_balance, is_group, cash_flow_category)
SELECT c.code, c.name, p.code, p.root_type, p.account_type, p.normal_balance, 0, p.cash_flow_category
  FROM {{finance_db}}.finance_accounts p
  JOIN (SELECT '221101' AS code, '工资' AS name, '2211' AS parent
        UNION ALL SELECT '221102', '社会保险费', '2211'
        UNION ALL SELECT '221103', '住房公积金', '2211'
        UNION ALL SELECT '224102', '代扣个人社保公积金', '2241'
        UNION ALL SELECT '222106', '应交个人所得税', '2221') c ON c.parent=p.code
 WHERE p.is_group=1;

-- 2211 改为上级后，“发工资”收支类型改记 221101。
UPDATE {{finance_db}}.finance_cash_categories SET counter_account='221101', revision=revision+1, updated_by='migration_107'
 WHERE counter_account='2211' AND EXISTS (SELECT 1 FROM (SELECT code FROM {{finance_db}}.finance_accounts WHERE code='221101') x);

-- ---------- 部门 ----------
CREATE TABLE IF NOT EXISTS {{finance_db}}.finance_departments (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    code VARCHAR(16) NOT NULL,
    name VARCHAR(32) NOT NULL,
    wage_account VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    social_account VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    site_code VARCHAR(64) NULL,
    sort_order INT NOT NULL DEFAULT 0,
    is_active TINYINT(1) NOT NULL DEFAULT 1,
    revision INT UNSIGNED NOT NULL DEFAULT 1,
    updated_by VARCHAR(128) NOT NULL,
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (id),
    UNIQUE KEY uq_finance_departments_code (code),
    UNIQUE KEY uq_finance_departments_name (name),
    CONSTRAINT fk_finance_departments_wage FOREIGN KEY (wage_account) REFERENCES {{finance_db}}.finance_accounts (code),
    CONSTRAINT fk_finance_departments_social FOREIGN KEY (social_account) REFERENCES {{finance_db}}.finance_accounts (code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---------- 员工 ----------
CREATE TABLE IF NOT EXISTS {{finance_db}}.finance_employees (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    code VARCHAR(16) NOT NULL,
    name VARCHAR(32) NOT NULL,
    department_id BIGINT UNSIGNED NOT NULL,
    join_month CHAR(7) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    leave_month CHAR(7) CHARACTER SET ascii COLLATE ascii_bin NULL,
    social_enabled TINYINT(1) NOT NULL DEFAULT 1,
    social_base DECIMAL(20,4) NULL,
    fund_base DECIMAL(20,4) NULL,
    special_deduction DECIMAL(20,4) NOT NULL DEFAULT 0,
    opening_json JSON NULL,
    note VARCHAR(255) NOT NULL DEFAULT '',
    revision INT UNSIGNED NOT NULL DEFAULT 1,
    created_by VARCHAR(128) NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    updated_by VARCHAR(128) NOT NULL,
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (id),
    UNIQUE KEY uq_finance_employees_code (code),
    KEY idx_finance_employees_department (department_id),
    CONSTRAINT fk_finance_employees_department FOREIGN KEY (department_id) REFERENCES {{finance_db}}.finance_departments (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---------- 工资项目 ----------
CREATE TABLE IF NOT EXISTS {{finance_db}}.finance_payroll_items (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    name VARCHAR(32) NOT NULL,
    kind ENUM('add','deduct','after_tax') NOT NULL,
    account_code VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NULL,
    sort_order INT NOT NULL DEFAULT 0,
    is_active TINYINT(1) NOT NULL DEFAULT 1,
    revision INT UNSIGNED NOT NULL DEFAULT 1,
    updated_by VARCHAR(128) NOT NULL,
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (id),
    UNIQUE KEY uq_finance_payroll_items_name (name),
    CONSTRAINT fk_finance_payroll_items_account FOREIGN KEY (account_code) REFERENCES {{finance_db}}.finance_accounts (code),
    CONSTRAINT ck_finance_payroll_items_account CHECK ((kind = 'after_tax') = (account_code IS NOT NULL))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---------- 社保公积金项目（统一基数与比例；比例为空不计算） ----------
CREATE TABLE IF NOT EXISTS {{finance_db}}.finance_social_items (
    code VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    name VARCHAR(16) NOT NULL,
    is_fund TINYINT(1) NOT NULL DEFAULT 0,
    has_personal TINYINT(1) NOT NULL DEFAULT 1,
    base DECIMAL(20,4) NULL,
    company_rate DECIMAL(7,4) NULL,
    personal_rate DECIMAL(7,4) NULL,
    is_active TINYINT(1) NOT NULL DEFAULT 1,
    sort_order INT NOT NULL DEFAULT 0,
    revision INT UNSIGNED NOT NULL DEFAULT 1,
    updated_by VARCHAR(128) NOT NULL,
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---------- 工资科目设置（单行） ----------
CREATE TABLE IF NOT EXISTS {{finance_db}}.finance_payroll_settings (
    id TINYINT UNSIGNED NOT NULL,
    content_json JSON NOT NULL,
    revision INT UNSIGNED NOT NULL DEFAULT 1,
    updated_by VARCHAR(128) NOT NULL,
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (id),
    CONSTRAINT ck_finance_payroll_settings_singleton CHECK (id = 1)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---------- 工资表 ----------
CREATE TABLE IF NOT EXISTS {{finance_db}}.finance_payrolls (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    period_month CHAR(7) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    payment_voucher_id BIGINT UNSIGNED NULL,
    revision INT UNSIGNED NOT NULL DEFAULT 1,
    created_by VARCHAR(128) NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    updated_by VARCHAR(128) NOT NULL,
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (id),
    UNIQUE KEY uq_finance_payrolls_month (period_month)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS {{finance_db}}.finance_payroll_lines (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    payroll_id BIGINT UNSIGNED NOT NULL,
    employee_id BIGINT UNSIGNED NOT NULL,
    department_id BIGINT UNSIGNED NOT NULL,
    items_json JSON NOT NULL,
    gross DECIMAL(20,4) NOT NULL,
    social_personal_json JSON NOT NULL,
    social_company_json JSON NOT NULL,
    personal_total DECIMAL(20,4) NOT NULL,
    company_social DECIMAL(20,4) NOT NULL,
    company_fund DECIMAL(20,4) NOT NULL,
    special_deduction DECIMAL(20,4) NOT NULL DEFAULT 0,
    tax_json JSON NOT NULL,
    tax_reference DECIMAL(20,4) NOT NULL,
    tax_final DECIMAL(20,4) NOT NULL,
    tax_overridden TINYINT(1) NOT NULL DEFAULT 0,
    after_tax DECIMAL(20,4) NOT NULL DEFAULT 0,
    net DECIMAL(20,4) NOT NULL,
    PRIMARY KEY (id),
    UNIQUE KEY uq_finance_payroll_lines (payroll_id, employee_id),
    KEY idx_finance_payroll_lines_employee (employee_id),
    CONSTRAINT fk_finance_payroll_lines_payroll FOREIGN KEY (payroll_id) REFERENCES {{finance_db}}.finance_payrolls (id),
    CONSTRAINT fk_finance_payroll_lines_employee FOREIGN KEY (employee_id) REFERENCES {{finance_db}}.finance_employees (id),
    CONSTRAINT fk_finance_payroll_lines_department FOREIGN KEY (department_id) REFERENCES {{finance_db}}.finance_departments (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---------- 工资预置（测试重放的标记，勿改） ----------
INSERT IGNORE INTO {{finance_db}}.finance_payroll_settings (id, content_json, updated_by)
SELECT 1, JSON_OBJECT(
           'wage_payable', IF(EXISTS (SELECT 1 FROM {{finance_db}}.finance_accounts WHERE code='221101'), '221101', '2211'),
           'social_payable', IF(EXISTS (SELECT 1 FROM {{finance_db}}.finance_accounts WHERE code='221102'), '221102', '2211'),
           'fund_payable', IF(EXISTS (SELECT 1 FROM {{finance_db}}.finance_accounts WHERE code='221103'), '221103', '2211'),
           'withheld_account', IF(EXISTS (SELECT 1 FROM {{finance_db}}.finance_accounts WHERE code='224102'), '224102', '2241'),
           'tax_account', IF(EXISTS (SELECT 1 FROM {{finance_db}}.finance_accounts WHERE code='222106'), '222106', '2221')),
       'migration_107';

INSERT IGNORE INTO {{finance_db}}.finance_departments (code, name, wage_account, social_account, sort_order, updated_by)
SELECT '01', '办公室', '560201', '560201', 10, 'migration_107'
 WHERE EXISTS (SELECT 1 FROM {{finance_db}}.finance_accounts WHERE code='560201' AND is_group=0);

INSERT IGNORE INTO {{finance_db}}.finance_payroll_items (name, kind, account_code, sort_order, updated_by) VALUES
    ('基本工资', 'add', NULL, 10, 'migration_107'),
    ('津贴', 'add', NULL, 20, 'migration_107'),
    ('绩效', 'add', NULL, 30, 'migration_107'),
    ('扣款', 'deduct', NULL, 40, 'migration_107');

INSERT IGNORE INTO {{finance_db}}.finance_social_items (code, name, is_fund, has_personal, sort_order, updated_by) VALUES
    ('pension', '养老保险', 0, 1, 10, 'migration_107'),
    ('medical', '医疗保险', 0, 1, 20, 'migration_107'),
    ('unemployment', '失业保险', 0, 1, 30, 'migration_107'),
    ('injury', '工伤保险', 0, 0, 40, 'migration_107'),
    ('maternity', '生育保险', 0, 0, 50, 'migration_107'),
    ('serious', '大额医疗', 0, 1, 60, 'migration_107'),
    ('housing_fund', '住房公积金', 1, 1, 70, 'migration_107');

-- ---------- 期末结转系统模板 ----------
INSERT IGNORE INTO {{finance_db}}.finance_transfer_templates
    (code, name, kind, is_builtin, sort_order, is_active, summary, content_json, updated_by) VALUES
    ('S07', '计提工资', 'payroll_accrual', 1, 45, 1, '计提{月份}工资', JSON_OBJECT(), 'migration_107');

-- ---------- 日记账收支类型 ----------
INSERT IGNORE INTO {{finance_db}}.finance_cash_categories
    (name, direction, counter_account, is_transfer, keywords, sort_order, updated_by)
SELECT c.name, 'out', IF(leaf.code IS NULL, c.fallback, c.counter), 0, c.keywords, c.sort_order, 'migration_107'
  FROM (SELECT '缴纳社保（公司部分）' AS name, '221102' AS counter, '2211' AS fallback, '社保,社会保险' AS keywords, 161 AS sort_order
        UNION ALL SELECT '缴纳公积金（公司部分）', '221103', '2211', '公积金', 162
        UNION ALL SELECT '缴纳社保公积金（个人部分）', '224102', '2241', '个人部分,代扣', 163
        UNION ALL SELECT '缴纳个人所得税', '222106', '2221', '个税,个人所得税', 164) c
  LEFT JOIN {{finance_db}}.finance_accounts leaf ON leaf.code=c.counter AND leaf.is_group=0
 WHERE IF(leaf.code IS NULL, c.fallback, c.counter) IN (SELECT code FROM {{finance_db}}.finance_accounts WHERE is_group=0);

-- 财务第⑥期辅助核算（2026-12-10 用户对照好会计“辅助账簿”“多栏账”实拍后定）：
-- 1. 辅助类别：往来单位（已有）、网点、业务线（分录上已有的文字字段，不建档案，报表按实际写过的值分组），新增“项目”。
--    不做部门、存货；项目不分类。
-- 2. 项目档案 finance_projects：编码（空着自动编号 000001 起）、名称、备注、停用；进过分录的项目不能删，只能停用。
-- 3. 凭证分录与总账分录加 project_id。
-- 4. 科目加“必填网点 / 必填业务线 / 必填项目”（超级管理员在科目弹窗勾选，下级科目跟着上级走）；
--    只对之后保存的手工凭证生效，以前的凭证不补。
-- {{finance_db}} is bound by the deployment runner, which then re-projects the agent_db views.

CREATE TABLE IF NOT EXISTS {{finance_db}}.finance_projects (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    code VARCHAR(16) NOT NULL,
    name VARCHAR(64) NOT NULL,
    note VARCHAR(255) NOT NULL DEFAULT '',
    is_active TINYINT(1) NOT NULL DEFAULT 1,
    revision INT UNSIGNED NOT NULL DEFAULT 1,
    created_by VARCHAR(128) NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    updated_by VARCHAR(128) NOT NULL,
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (id),
    UNIQUE KEY uq_finance_projects_code (code),
    UNIQUE KEY uq_finance_projects_name (name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

ALTER TABLE {{finance_db}}.finance_voucher_lines
    ADD COLUMN project_id BIGINT UNSIGNED NULL AFTER party_id,
    ADD KEY idx_finance_voucher_lines_project (project_id),
    ADD CONSTRAINT fk_finance_voucher_lines_project FOREIGN KEY (project_id) REFERENCES {{finance_db}}.finance_projects (id);

ALTER TABLE {{finance_db}}.finance_gl_entries
    ADD COLUMN project_id BIGINT UNSIGNED NULL AFTER party_id,
    ADD KEY idx_finance_gl_project (project_id, account_code, posting_date),
    ADD CONSTRAINT fk_finance_gl_project FOREIGN KEY (project_id) REFERENCES {{finance_db}}.finance_projects (id);

ALTER TABLE {{finance_db}}.finance_accounts
    ADD COLUMN requires_site TINYINT(1) NOT NULL DEFAULT 0 AFTER requires_waybill,
    ADD COLUMN requires_business_line TINYINT(1) NOT NULL DEFAULT 0 AFTER requires_site,
    ADD COLUMN requires_project TINYINT(1) NOT NULL DEFAULT 0 AFTER requires_business_line;

-- 财务第①期凭证日常（2026-12-05 用户定，参考好会计/精斗云）：
-- 1. 凭证审核：提交（保存）后为“未审核”，审核人与审核时间另记；制单人不能审自己的凭证，
--    只有超级管理员可以自审；系统自动凭证也要审；封账前当月凭证必须全部审核。
-- 2. 未审核的手工凭证可直接修改或删除；删除后状态为 deleted、释放凭证号（断号可整理）。
--    总账仍只插入：修改/删除时原分录写入镜像行并双双标记 is_cancelled。
-- 3. 附单据张数；制单人的后台账号编号（判断能否自审，显示名可能重名）。
-- 4. 凭证模板与期初余额表（含年中启用的本年累计借贷方）。
-- {{finance_db}} is bound by the deployment runner, which then re-projects the agent_db views.

ALTER TABLE {{finance_db}}.finance_vouchers
    MODIFY COLUMN status ENUM('draft','submitted','cancelled','deleted') NOT NULL DEFAULT 'draft',
    ADD COLUMN attachment_count SMALLINT UNSIGNED NOT NULL DEFAULT 0 AFTER summary,
    ADD COLUMN created_by_id VARCHAR(64) NULL AFTER created_by,
    ADD COLUMN reviewed_by VARCHAR(128) NULL AFTER cancel_reason,
    ADD COLUMN reviewed_by_id VARCHAR(64) NULL AFTER reviewed_by,
    ADD COLUMN reviewed_at DATETIME(6) NULL AFTER reviewed_by_id,
    ADD COLUMN deleted_by VARCHAR(128) NULL AFTER reviewed_at,
    ADD COLUMN deleted_at DATETIME(6) NULL AFTER deleted_by;

CREATE TABLE IF NOT EXISTS {{finance_db}}.finance_voucher_templates (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    name VARCHAR(64) NOT NULL,
    content_json JSON NOT NULL,
    created_by VARCHAR(128) NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (id),
    UNIQUE KEY uq_finance_voucher_templates_name (name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- One row per leaf account (and per party for accounts that require one).
-- balance is in the account's normal direction (negative = opposite side);
-- ytd_debit / ytd_credit are the amounts from January to the month before the
-- start month (zero when the ledger starts in January).
CREATE TABLE IF NOT EXISTS {{finance_db}}.finance_opening_balances (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    account_code VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    party_id BIGINT UNSIGNED NULL,
    party_key BIGINT UNSIGNED AS (COALESCE(party_id, 0)) STORED,
    balance DECIMAL(20,4) NOT NULL DEFAULT 0,
    ytd_debit DECIMAL(20,4) NOT NULL DEFAULT 0,
    ytd_credit DECIMAL(20,4) NOT NULL DEFAULT 0,
    updated_by VARCHAR(128) NOT NULL,
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (id),
    UNIQUE KEY uq_finance_opening_balances (account_code, party_key),
    CONSTRAINT fk_finance_opening_account FOREIGN KEY (account_code) REFERENCES {{finance_db}}.finance_accounts (code),
    CONSTRAINT fk_finance_opening_party FOREIGN KEY (party_id) REFERENCES {{finance_db}}.finance_parties (id),
    CONSTRAINT ck_finance_opening_ytd CHECK (ytd_debit >= 0 AND ytd_credit >= 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

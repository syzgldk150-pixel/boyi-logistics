-- A fund account is never presumed to be an exclusively business account.
ALTER TABLE {{finance_db}}.finance_fund_accounts
 ADD COLUMN daily_scope ENUM('unconfirmed','business','excluded') NOT NULL DEFAULT 'unconfirmed',
 ADD COLUMN daily_owner VARCHAR(64) NULL;

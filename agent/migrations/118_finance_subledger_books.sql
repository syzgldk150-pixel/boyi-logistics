ALTER TABLE {{finance_db}}.finance_anomalies
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  ADD UNIQUE KEY uq_book_row (book_id,id);
ALTER TABLE {{finance_db}}.finance_asset_categories
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  ADD UNIQUE KEY uq_book_row (book_id,id),
  DROP INDEX uq_finance_asset_categories_code,
  ADD UNIQUE KEY uq_finance_asset_categories_code (book_id,code),
  DROP INDEX uq_finance_asset_categories_name,
  ADD UNIQUE KEY uq_finance_asset_categories_name (book_id,name);
ALTER TABLE {{finance_db}}.finance_asset_changes
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  ADD UNIQUE KEY uq_book_row (book_id,id);
ALTER TABLE {{finance_db}}.finance_asset_depreciation
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  ADD UNIQUE KEY uq_book_row (book_id,id),
  DROP INDEX uq_finance_asset_depreciation,
  ADD UNIQUE KEY uq_finance_asset_depreciation (book_id,asset_id,period_month,voucher_id);
ALTER TABLE {{finance_db}}.finance_assets
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  ADD UNIQUE KEY uq_book_row (book_id,id),
  DROP INDEX uq_finance_assets_code,
  ADD UNIQUE KEY uq_finance_assets_code (book_id,code);
ALTER TABLE {{finance_db}}.finance_cash_categories
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  ADD UNIQUE KEY uq_book_row (book_id,id),
  DROP INDEX uq_finance_cash_categories_name,
  ADD UNIQUE KEY uq_finance_cash_categories_name (book_id,name);
ALTER TABLE {{finance_db}}.finance_cash_settings
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  DROP PRIMARY KEY,
  ADD PRIMARY KEY (book_id,id);
ALTER TABLE {{finance_db}}.finance_cod_refs
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  DROP PRIMARY KEY,
  ADD PRIMARY KEY (book_id,entry_id);
ALTER TABLE {{finance_db}}.finance_daily_checks
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  ADD UNIQUE KEY uq_book_row (book_id,id),
  DROP INDEX uq_finance_scheduled,
  ADD UNIQUE KEY uq_finance_scheduled (book_id,scheduled_day);
ALTER TABLE {{finance_db}}.finance_daily_notes
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  ADD UNIQUE KEY uq_book_row (book_id,id);
ALTER TABLE {{finance_db}}.finance_departments
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  ADD UNIQUE KEY uq_book_row (book_id,id),
  DROP INDEX uq_finance_departments_code,
  ADD UNIQUE KEY uq_finance_departments_code (book_id,code),
  DROP INDEX uq_finance_departments_name,
  ADD UNIQUE KEY uq_finance_departments_name (book_id,name);
ALTER TABLE {{finance_db}}.finance_employees
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  ADD UNIQUE KEY uq_book_row (book_id,id),
  DROP INDEX uq_finance_employees_code,
  ADD UNIQUE KEY uq_finance_employees_code (book_id,code);
ALTER TABLE {{finance_db}}.finance_flow_allocations
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  ADD UNIQUE KEY uq_book_row (book_id,id);
ALTER TABLE {{finance_db}}.finance_fund_accounts
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  ADD UNIQUE KEY uq_book_row (book_id,id),
  DROP INDEX uq_finance_fund_accounts_code,
  ADD UNIQUE KEY uq_finance_fund_accounts_code (book_id,account_code),
  DROP INDEX uq_finance_fund_accounts_source,
  ADD UNIQUE KEY uq_finance_fund_accounts_source (book_id,import_source_id);
ALTER TABLE {{finance_db}}.finance_line_rules
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  ADD UNIQUE KEY uq_book_row (book_id,id),
  DROP INDEX uq_finance_line_rules_key,
  ADD UNIQUE KEY uq_finance_line_rules_key (book_id,provider,item_l1,item_l2,direction);
ALTER TABLE {{finance_db}}.finance_payroll_items
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  ADD UNIQUE KEY uq_book_row (book_id,id),
  DROP INDEX uq_finance_payroll_items_name,
  ADD UNIQUE KEY uq_finance_payroll_items_name (book_id,name);
ALTER TABLE {{finance_db}}.finance_payroll_lines
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  ADD UNIQUE KEY uq_book_row (book_id,id),
  DROP INDEX uq_finance_payroll_lines,
  ADD UNIQUE KEY uq_finance_payroll_lines (book_id,payroll_id,employee_id);
ALTER TABLE {{finance_db}}.finance_payroll_settings
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  DROP PRIMARY KEY,
  ADD PRIMARY KEY (book_id,id);
ALTER TABLE {{finance_db}}.finance_payrolls
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  ADD UNIQUE KEY uq_book_row (book_id,id),
  DROP INDEX uq_finance_payrolls_month,
  ADD UNIQUE KEY uq_finance_payrolls_month (book_id,period_month);
ALTER TABLE {{finance_db}}.finance_reconciliation_items
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  ADD UNIQUE KEY uq_book_row (book_id,id),
  DROP INDEX uq_finance_reconciliation_items_line,
  ADD UNIQUE KEY uq_finance_reconciliation_items_line (book_id,active_statement_line_id),
  DROP INDEX uq_finance_reconciliation_items_gl,
  ADD UNIQUE KEY uq_finance_reconciliation_items_gl (book_id,active_gl_entry_id);
ALTER TABLE {{finance_db}}.finance_reconciliations
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  ADD UNIQUE KEY uq_book_row (book_id,id);
ALTER TABLE {{finance_db}}.finance_reviews
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  ADD UNIQUE KEY uq_book_row (book_id,id),
  DROP INDEX uq_finance_reviews_key,
  ADD UNIQUE KEY uq_finance_reviews_key (book_id,source_id,item_l1,item_l2,direction);
ALTER TABLE {{finance_db}}.finance_social_items
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  DROP PRIMARY KEY,
  ADD PRIMARY KEY (book_id,code);
ALTER TABLE {{finance_db}}.finance_source_batches
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  ADD UNIQUE KEY uq_book_row (book_id,id);
ALTER TABLE {{finance_db}}.finance_source_file_chunks
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  DROP PRIMARY KEY,
  ADD PRIMARY KEY (book_id,file_id,chunk_no);
ALTER TABLE {{finance_db}}.finance_source_files
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  ADD UNIQUE KEY uq_book_row (book_id,id),
  DROP INDEX uq_finance_source_files_request,
  ADD UNIQUE KEY uq_finance_source_files_request (book_id,request_id);
ALTER TABLE {{finance_db}}.finance_source_lines
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  ADD UNIQUE KEY uq_book_row (book_id,id),
  DROP INDEX uq_finance_source_lines_batch_key,
  ADD UNIQUE KEY uq_finance_source_lines_batch_key (book_id,batch_id,source_key);
ALTER TABLE {{finance_db}}.finance_sources
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  ADD UNIQUE KEY uq_book_row (book_id,id),
  DROP INDEX uq_finance_sources_key,
  ADD UNIQUE KEY uq_finance_sources_key (book_id,source_key);
ALTER TABLE {{finance_db}}.finance_account_balances ADD CONSTRAINT fk_book_account_balances_account FOREIGN KEY (book_id,account_code) REFERENCES {{finance_db}}.finance_accounts (book_id,code) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_account_balances ADD CONSTRAINT fk_book_account_balances_close FOREIGN KEY (book_id,close_id) REFERENCES {{finance_db}}.finance_period_closes (book_id,id) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_accounts ADD CONSTRAINT fk_book_accounts_parent FOREIGN KEY (book_id,parent_code) REFERENCES {{finance_db}}.finance_accounts (book_id,code) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_allocations ADD CONSTRAINT fk_book_allocations_account FOREIGN KEY (book_id,account_code) REFERENCES {{finance_db}}.finance_accounts (book_id,code) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_allocations ADD CONSTRAINT fk_book_allocations_party FOREIGN KEY (book_id,party_id) REFERENCES {{finance_db}}.finance_parties (book_id,id) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_asset_categories ADD CONSTRAINT fk_book_asset_categories_accum FOREIGN KEY (book_id,accum_account) REFERENCES {{finance_db}}.finance_accounts (book_id,code) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_asset_categories ADD CONSTRAINT fk_book_asset_categories_expense FOREIGN KEY (book_id,expense_account) REFERENCES {{finance_db}}.finance_accounts (book_id,code) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_asset_changes ADD CONSTRAINT fk_book_asset_changes_asset FOREIGN KEY (book_id,asset_id) REFERENCES {{finance_db}}.finance_assets (book_id,id) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_asset_depreciation ADD CONSTRAINT fk_book_asset_depreciation_asset FOREIGN KEY (book_id,asset_id) REFERENCES {{finance_db}}.finance_assets (book_id,id) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_assets ADD CONSTRAINT fk_book_assets_accum FOREIGN KEY (book_id,accum_account) REFERENCES {{finance_db}}.finance_accounts (book_id,code) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_assets ADD CONSTRAINT fk_book_assets_category FOREIGN KEY (book_id,category_id) REFERENCES {{finance_db}}.finance_asset_categories (book_id,id) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_assets ADD CONSTRAINT fk_book_assets_expense FOREIGN KEY (book_id,expense_account) REFERENCES {{finance_db}}.finance_accounts (book_id,code) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_cash_categories ADD CONSTRAINT fk_book_cash_categories_account FOREIGN KEY (book_id,counter_account) REFERENCES {{finance_db}}.finance_accounts (book_id,code) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_departments ADD CONSTRAINT fk_book_departments_social FOREIGN KEY (book_id,social_account) REFERENCES {{finance_db}}.finance_accounts (book_id,code) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_departments ADD CONSTRAINT fk_book_departments_wage FOREIGN KEY (book_id,wage_account) REFERENCES {{finance_db}}.finance_accounts (book_id,code) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_doc_posting_rules ADD CONSTRAINT fk_book_doc_rules_freight FOREIGN KEY (book_id,freight_income_account) REFERENCES {{finance_db}}.finance_accounts (book_id,code) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_doc_posting_rules ADD CONSTRAINT fk_book_doc_rules_party FOREIGN KEY (book_id,fixed_party_id) REFERENCES {{finance_db}}.finance_parties (book_id,id) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_doc_posting_rules ADD CONSTRAINT fk_book_doc_rules_receivable FOREIGN KEY (book_id,receivable_account) REFERENCES {{finance_db}}.finance_accounts (book_id,code) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_doc_posting_rules ADD CONSTRAINT fk_book_doc_rules_transfer FOREIGN KEY (book_id,transfer_income_account) REFERENCES {{finance_db}}.finance_accounts (book_id,code) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_doc_postings ADD CONSTRAINT fk_book_doc_postings_party FOREIGN KEY (book_id,party_id) REFERENCES {{finance_db}}.finance_parties (book_id,id) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_doc_postings ADD CONSTRAINT fk_book_doc_postings_voucher FOREIGN KEY (book_id,voucher_id) REFERENCES {{finance_db}}.finance_vouchers (book_id,id) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_employees ADD CONSTRAINT fk_book_employees_department FOREIGN KEY (book_id,department_id) REFERENCES {{finance_db}}.finance_departments (book_id,id) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_fund_accounts ADD CONSTRAINT fk_book_fund_accounts_account FOREIGN KEY (book_id,account_code) REFERENCES {{finance_db}}.finance_accounts (book_id,code) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_fund_accounts ADD CONSTRAINT fk_book_fund_accounts_source FOREIGN KEY (book_id,import_source_id) REFERENCES {{finance_db}}.finance_sources (book_id,id) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_gl_entries ADD CONSTRAINT fk_book_gl_account FOREIGN KEY (book_id,account_code) REFERENCES {{finance_db}}.finance_accounts (book_id,code) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_gl_entries ADD CONSTRAINT fk_book_gl_party FOREIGN KEY (book_id,party_id) REFERENCES {{finance_db}}.finance_parties (book_id,id) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_gl_entries ADD CONSTRAINT fk_book_gl_project FOREIGN KEY (book_id,project_id) REFERENCES {{finance_db}}.finance_projects (book_id,id) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_gl_entries ADD CONSTRAINT fk_book_gl_voucher FOREIGN KEY (book_id,voucher_id) REFERENCES {{finance_db}}.finance_vouchers (book_id,id) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_line_rules ADD CONSTRAINT fk_book_line_rules_account FOREIGN KEY (book_id,counter_account) REFERENCES {{finance_db}}.finance_accounts (book_id,code) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_line_rules ADD CONSTRAINT fk_book_line_rules_party FOREIGN KEY (book_id,party_id) REFERENCES {{finance_db}}.finance_parties (book_id,id) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_opening_balances ADD CONSTRAINT fk_book_opening_account FOREIGN KEY (book_id,account_code) REFERENCES {{finance_db}}.finance_accounts (book_id,code) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_opening_balances ADD CONSTRAINT fk_book_opening_party FOREIGN KEY (book_id,party_id) REFERENCES {{finance_db}}.finance_parties (book_id,id) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_party_ledger ADD CONSTRAINT fk_book_party_ledger_account FOREIGN KEY (book_id,account_code) REFERENCES {{finance_db}}.finance_accounts (book_id,code) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_party_ledger ADD CONSTRAINT fk_book_party_ledger_against FOREIGN KEY (book_id,against_item_id) REFERENCES {{finance_db}}.finance_party_ledger (book_id,id) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_party_ledger ADD CONSTRAINT fk_book_party_ledger_allocation FOREIGN KEY (book_id,allocation_id) REFERENCES {{finance_db}}.finance_allocations (book_id,id) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_party_ledger ADD CONSTRAINT fk_book_party_ledger_gl FOREIGN KEY (book_id,gl_entry_id) REFERENCES {{finance_db}}.finance_gl_entries (book_id,id) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_party_ledger ADD CONSTRAINT fk_book_party_ledger_party FOREIGN KEY (book_id,party_id) REFERENCES {{finance_db}}.finance_parties (book_id,id) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_party_ledger ADD CONSTRAINT fk_book_party_ledger_voucher FOREIGN KEY (book_id,voucher_id) REFERENCES {{finance_db}}.finance_vouchers (book_id,id) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_payroll_items ADD CONSTRAINT fk_book_payroll_items_account FOREIGN KEY (book_id,account_code) REFERENCES {{finance_db}}.finance_accounts (book_id,code) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_payroll_lines ADD CONSTRAINT fk_book_payroll_lines_department FOREIGN KEY (book_id,department_id) REFERENCES {{finance_db}}.finance_departments (book_id,id) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_payroll_lines ADD CONSTRAINT fk_book_payroll_lines_employee FOREIGN KEY (book_id,employee_id) REFERENCES {{finance_db}}.finance_employees (book_id,id) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_payroll_lines ADD CONSTRAINT fk_book_payroll_lines_payroll FOREIGN KEY (book_id,payroll_id) REFERENCES {{finance_db}}.finance_payrolls (book_id,id) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_period_closes ADD CONSTRAINT fk_book_period_closes_voucher FOREIGN KEY (book_id,closing_voucher_id) REFERENCES {{finance_db}}.finance_vouchers (book_id,id) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_period_closes ADD CONSTRAINT fk_book_period_closes_year_end FOREIGN KEY (book_id,year_end_voucher_id) REFERENCES {{finance_db}}.finance_vouchers (book_id,id) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_reconciliation_items ADD CONSTRAINT fk_book_reconciliation_items_gl FOREIGN KEY (book_id,gl_entry_id) REFERENCES {{finance_db}}.finance_gl_entries (book_id,id) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_reconciliation_items ADD CONSTRAINT fk_book_reconciliation_items_line FOREIGN KEY (book_id,statement_line_id) REFERENCES {{finance_db}}.finance_source_lines (book_id,id) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_reconciliation_items ADD CONSTRAINT fk_book_reconciliation_items_recon FOREIGN KEY (book_id,reconciliation_id) REFERENCES {{finance_db}}.finance_reconciliations (book_id,id) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_report_lines ADD CONSTRAINT fk_book_report_lines_account FOREIGN KEY (book_id,account_code) REFERENCES {{finance_db}}.finance_accounts (book_id,code) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_reviews ADD CONSTRAINT fk_book_reviews_source FOREIGN KEY (book_id,source_id) REFERENCES {{finance_db}}.finance_sources (book_id,id) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_settings ADD CONSTRAINT fk_book_settings_profit FOREIGN KEY (book_id,current_profit_account) REFERENCES {{finance_db}}.finance_accounts (book_id,code) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_settings ADD CONSTRAINT fk_book_settings_retained FOREIGN KEY (book_id,retained_earnings_account) REFERENCES {{finance_db}}.finance_accounts (book_id,code) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_settings ADD CONSTRAINT fk_book_settings_suspense FOREIGN KEY (book_id,suspense_account) REFERENCES {{finance_db}}.finance_accounts (book_id,code) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_settings ADD CONSTRAINT fk_book_settings_transit FOREIGN KEY (book_id,transit_account) REFERENCES {{finance_db}}.finance_accounts (book_id,code) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_source_batches ADD CONSTRAINT fk_book_source_batches_file FOREIGN KEY (book_id,file_id) REFERENCES {{finance_db}}.finance_source_files (book_id,id) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_source_batches ADD CONSTRAINT fk_book_source_batches_source FOREIGN KEY (book_id,source_id) REFERENCES {{finance_db}}.finance_sources (book_id,id) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_source_file_chunks ADD CONSTRAINT fk_book_source_file_chunks_file FOREIGN KEY (book_id,file_id) REFERENCES {{finance_db}}.finance_source_files (book_id,id) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_source_files ADD CONSTRAINT fk_book_source_files_source FOREIGN KEY (book_id,source_id) REFERENCES {{finance_db}}.finance_sources (book_id,id) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_source_lines ADD CONSTRAINT fk_book_source_lines_batch FOREIGN KEY (book_id,batch_id) REFERENCES {{finance_db}}.finance_source_batches (book_id,id) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_source_lines ADD CONSTRAINT fk_book_source_lines_voucher FOREIGN KEY (book_id,voucher_id) REFERENCES {{finance_db}}.finance_vouchers (book_id,id) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_sources ADD CONSTRAINT fk_book_sources_fund FOREIGN KEY (book_id,fund_account) REFERENCES {{finance_db}}.finance_accounts (book_id,code) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_voucher_lines ADD CONSTRAINT fk_book_voucher_lines_account FOREIGN KEY (book_id,account_code) REFERENCES {{finance_db}}.finance_accounts (book_id,code) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_voucher_lines ADD CONSTRAINT fk_book_voucher_lines_party FOREIGN KEY (book_id,party_id) REFERENCES {{finance_db}}.finance_parties (book_id,id) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_voucher_lines ADD CONSTRAINT fk_book_voucher_lines_project FOREIGN KEY (book_id,project_id) REFERENCES {{finance_db}}.finance_projects (book_id,id) ON DELETE NO ACTION;
ALTER TABLE {{finance_db}}.finance_voucher_lines ADD CONSTRAINT fk_book_voucher_lines_voucher FOREIGN KEY (book_id,voucher_id) REFERENCES {{finance_db}}.finance_vouchers (book_id,id) ON DELETE CASCADE;
ALTER TABLE {{finance_db}}.finance_vouchers ADD CONSTRAINT fk_book_vouchers_reversal FOREIGN KEY (book_id,reversal_of) REFERENCES {{finance_db}}.finance_vouchers (book_id,id) ON DELETE NO ACTION;

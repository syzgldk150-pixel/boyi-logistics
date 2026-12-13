-- Apply 117 and 118 together with finance writes quiesced.
ALTER TABLE {{finance_db}}.finance_account_balances DROP FOREIGN KEY fk_finance_account_balances_account;
ALTER TABLE {{finance_db}}.finance_account_balances DROP FOREIGN KEY fk_finance_account_balances_close;
ALTER TABLE {{finance_db}}.finance_accounts DROP FOREIGN KEY fk_finance_accounts_parent;
ALTER TABLE {{finance_db}}.finance_allocations DROP FOREIGN KEY fk_finance_allocations_account;
ALTER TABLE {{finance_db}}.finance_allocations DROP FOREIGN KEY fk_finance_allocations_party;
ALTER TABLE {{finance_db}}.finance_asset_categories DROP FOREIGN KEY fk_finance_asset_categories_accum;
ALTER TABLE {{finance_db}}.finance_asset_categories DROP FOREIGN KEY fk_finance_asset_categories_expense;
ALTER TABLE {{finance_db}}.finance_asset_changes DROP FOREIGN KEY fk_finance_asset_changes_asset;
ALTER TABLE {{finance_db}}.finance_asset_depreciation DROP FOREIGN KEY fk_finance_asset_depreciation_asset;
ALTER TABLE {{finance_db}}.finance_assets DROP FOREIGN KEY fk_finance_assets_accum;
ALTER TABLE {{finance_db}}.finance_assets DROP FOREIGN KEY fk_finance_assets_category;
ALTER TABLE {{finance_db}}.finance_assets DROP FOREIGN KEY fk_finance_assets_expense;
ALTER TABLE {{finance_db}}.finance_cash_categories DROP FOREIGN KEY fk_finance_cash_categories_account;
ALTER TABLE {{finance_db}}.finance_departments DROP FOREIGN KEY fk_finance_departments_social;
ALTER TABLE {{finance_db}}.finance_departments DROP FOREIGN KEY fk_finance_departments_wage;
ALTER TABLE {{finance_db}}.finance_doc_posting_rules DROP FOREIGN KEY fk_finance_doc_rules_freight;
ALTER TABLE {{finance_db}}.finance_doc_posting_rules DROP FOREIGN KEY fk_finance_doc_rules_party;
ALTER TABLE {{finance_db}}.finance_doc_posting_rules DROP FOREIGN KEY fk_finance_doc_rules_receivable;
ALTER TABLE {{finance_db}}.finance_doc_posting_rules DROP FOREIGN KEY fk_finance_doc_rules_transfer;
ALTER TABLE {{finance_db}}.finance_doc_postings DROP FOREIGN KEY fk_finance_doc_postings_party;
ALTER TABLE {{finance_db}}.finance_doc_postings DROP FOREIGN KEY fk_finance_doc_postings_voucher;
ALTER TABLE {{finance_db}}.finance_employees DROP FOREIGN KEY fk_finance_employees_department;
ALTER TABLE {{finance_db}}.finance_fund_accounts DROP FOREIGN KEY fk_finance_fund_accounts_account;
ALTER TABLE {{finance_db}}.finance_fund_accounts DROP FOREIGN KEY fk_finance_fund_accounts_source;
ALTER TABLE {{finance_db}}.finance_gl_entries DROP FOREIGN KEY fk_finance_gl_account;
ALTER TABLE {{finance_db}}.finance_gl_entries DROP FOREIGN KEY fk_finance_gl_party;
ALTER TABLE {{finance_db}}.finance_gl_entries DROP FOREIGN KEY fk_finance_gl_project;
ALTER TABLE {{finance_db}}.finance_gl_entries DROP FOREIGN KEY fk_finance_gl_voucher;
ALTER TABLE {{finance_db}}.finance_line_rules DROP FOREIGN KEY fk_finance_line_rules_account;
ALTER TABLE {{finance_db}}.finance_line_rules DROP FOREIGN KEY fk_finance_line_rules_party;
ALTER TABLE {{finance_db}}.finance_opening_balances DROP FOREIGN KEY fk_finance_opening_account;
ALTER TABLE {{finance_db}}.finance_opening_balances DROP FOREIGN KEY fk_finance_opening_party;
ALTER TABLE {{finance_db}}.finance_party_ledger DROP FOREIGN KEY fk_finance_party_ledger_account;
ALTER TABLE {{finance_db}}.finance_party_ledger DROP FOREIGN KEY fk_finance_party_ledger_against;
ALTER TABLE {{finance_db}}.finance_party_ledger DROP FOREIGN KEY fk_finance_party_ledger_allocation;
ALTER TABLE {{finance_db}}.finance_party_ledger DROP FOREIGN KEY fk_finance_party_ledger_gl;
ALTER TABLE {{finance_db}}.finance_party_ledger DROP FOREIGN KEY fk_finance_party_ledger_party;
ALTER TABLE {{finance_db}}.finance_party_ledger DROP FOREIGN KEY fk_finance_party_ledger_voucher;
ALTER TABLE {{finance_db}}.finance_payroll_items DROP FOREIGN KEY fk_finance_payroll_items_account;
ALTER TABLE {{finance_db}}.finance_payroll_lines DROP FOREIGN KEY fk_finance_payroll_lines_department;
ALTER TABLE {{finance_db}}.finance_payroll_lines DROP FOREIGN KEY fk_finance_payroll_lines_employee;
ALTER TABLE {{finance_db}}.finance_payroll_lines DROP FOREIGN KEY fk_finance_payroll_lines_payroll;
ALTER TABLE {{finance_db}}.finance_period_closes DROP FOREIGN KEY fk_finance_period_closes_voucher;
ALTER TABLE {{finance_db}}.finance_period_closes DROP FOREIGN KEY fk_finance_period_closes_year_end;
ALTER TABLE {{finance_db}}.finance_reconciliation_items DROP FOREIGN KEY fk_finance_reconciliation_items_gl;
ALTER TABLE {{finance_db}}.finance_reconciliation_items DROP FOREIGN KEY fk_finance_reconciliation_items_line;
ALTER TABLE {{finance_db}}.finance_reconciliation_items DROP FOREIGN KEY fk_finance_reconciliation_items_recon;
ALTER TABLE {{finance_db}}.finance_report_lines DROP FOREIGN KEY fk_finance_report_lines_account;
ALTER TABLE {{finance_db}}.finance_reviews DROP FOREIGN KEY fk_finance_reviews_source;
ALTER TABLE {{finance_db}}.finance_settings DROP FOREIGN KEY fk_finance_settings_profit;
ALTER TABLE {{finance_db}}.finance_settings DROP FOREIGN KEY fk_finance_settings_retained;
ALTER TABLE {{finance_db}}.finance_settings DROP FOREIGN KEY fk_finance_settings_suspense;
ALTER TABLE {{finance_db}}.finance_settings DROP FOREIGN KEY fk_finance_settings_transit;
ALTER TABLE {{finance_db}}.finance_source_batches DROP FOREIGN KEY fk_finance_source_batches_file;
ALTER TABLE {{finance_db}}.finance_source_batches DROP FOREIGN KEY fk_finance_source_batches_source;
ALTER TABLE {{finance_db}}.finance_source_file_chunks DROP FOREIGN KEY fk_finance_source_file_chunks_file;
ALTER TABLE {{finance_db}}.finance_source_files DROP FOREIGN KEY fk_finance_source_files_source;
ALTER TABLE {{finance_db}}.finance_source_lines DROP FOREIGN KEY fk_finance_source_lines_batch;
ALTER TABLE {{finance_db}}.finance_source_lines DROP FOREIGN KEY fk_finance_source_lines_voucher;
ALTER TABLE {{finance_db}}.finance_sources DROP FOREIGN KEY fk_finance_sources_fund;
ALTER TABLE {{finance_db}}.finance_voucher_lines DROP FOREIGN KEY fk_finance_voucher_lines_account;
ALTER TABLE {{finance_db}}.finance_voucher_lines DROP FOREIGN KEY fk_finance_voucher_lines_party;
ALTER TABLE {{finance_db}}.finance_voucher_lines DROP FOREIGN KEY fk_finance_voucher_lines_project;
ALTER TABLE {{finance_db}}.finance_voucher_lines DROP FOREIGN KEY fk_finance_voucher_lines_voucher;
ALTER TABLE {{finance_db}}.finance_vouchers DROP FOREIGN KEY fk_finance_vouchers_reversal;
ALTER TABLE {{finance_db}}.finance_account_balances
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  DROP PRIMARY KEY,
  ADD PRIMARY KEY (book_id,close_id,account_code);
ALTER TABLE {{finance_db}}.finance_accounts
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  DROP PRIMARY KEY,
  ADD PRIMARY KEY (book_id,code);
ALTER TABLE {{finance_db}}.finance_allocations
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  ADD UNIQUE KEY uq_book_row (book_id,id),
  DROP INDEX uq_finance_allocations_request,
  ADD UNIQUE KEY uq_finance_allocations_request (book_id,request_id);
ALTER TABLE {{finance_db}}.finance_close_rules
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  DROP PRIMARY KEY,
  ADD PRIMARY KEY (book_id,id);
ALTER TABLE {{finance_db}}.finance_dimension_snapshots
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  DROP PRIMARY KEY,
  ADD PRIMARY KEY (book_id,close_id,row_no);
ALTER TABLE {{finance_db}}.finance_doc_posting_rules
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  DROP PRIMARY KEY,
  ADD PRIMARY KEY (book_id,payment_method);
ALTER TABLE {{finance_db}}.finance_doc_postings
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  ADD UNIQUE KEY uq_book_row (book_id,id),
  DROP INDEX uq_finance_doc_postings_doc,
  ADD UNIQUE KEY uq_finance_doc_postings_doc (book_id,doc_type,doc_id);
ALTER TABLE {{finance_db}}.finance_events
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  ADD UNIQUE KEY uq_book_row (book_id,id),
  DROP INDEX uq_finance_events_request,
  ADD UNIQUE KEY uq_finance_events_request (book_id,request_id);
ALTER TABLE {{finance_db}}.finance_gl_entries
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  ADD UNIQUE KEY uq_book_row (book_id,id);
ALTER TABLE {{finance_db}}.finance_opening_balances
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  ADD UNIQUE KEY uq_book_row (book_id,id),
  DROP INDEX uq_finance_opening_balances,
  ADD UNIQUE KEY uq_finance_opening_balances (book_id,account_code,party_key);
ALTER TABLE {{finance_db}}.finance_parties
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  ADD UNIQUE KEY uq_book_row (book_id,id),
  DROP INDEX uq_finance_parties_name,
  ADD UNIQUE KEY uq_finance_parties_name (book_id,party_type,name),
  DROP INDEX uq_finance_parties_sender,
  ADD UNIQUE KEY uq_finance_parties_sender (book_id,boyi_sender_name,boyi_sender_phone),
  DROP INDEX uq_finance_parties_platform,
  ADD UNIQUE KEY uq_finance_parties_platform (book_id,platform_code);
ALTER TABLE {{finance_db}}.finance_party_ledger
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  ADD UNIQUE KEY uq_book_row (book_id,id),
  DROP INDEX uq_finance_party_ledger_gl,
  ADD UNIQUE KEY uq_finance_party_ledger_gl (book_id,gl_entry_id);
ALTER TABLE {{finance_db}}.finance_period_closes
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  ADD UNIQUE KEY uq_book_row (book_id,id),
  DROP INDEX uq_finance_period_closes_version,
  ADD UNIQUE KEY uq_finance_period_closes_version (book_id,period_month,version);
ALTER TABLE {{finance_db}}.finance_periods
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  DROP PRIMARY KEY,
  ADD PRIMARY KEY (book_id,period_month);
ALTER TABLE {{finance_db}}.finance_projects
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  ADD UNIQUE KEY uq_book_row (book_id,id),
  DROP INDEX uq_finance_projects_code,
  ADD UNIQUE KEY uq_finance_projects_code (book_id,code),
  DROP INDEX uq_finance_projects_name,
  ADD UNIQUE KEY uq_finance_projects_name (book_id,name);
ALTER TABLE {{finance_db}}.finance_query_presets
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  ADD UNIQUE KEY uq_book_row (book_id,id),
  DROP INDEX uq_finance_preset_owner,
  ADD UNIQUE KEY uq_finance_preset_owner (book_id,owner_id,name),
  DROP INDEX uq_finance_preset_default,
  ADD UNIQUE KEY uq_finance_preset_default (book_id,owner_id,is_default);
ALTER TABLE {{finance_db}}.finance_report_lines
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  DROP PRIMARY KEY,
  ADD PRIMARY KEY (book_id,account_code);
ALTER TABLE {{finance_db}}.finance_settings
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  DROP PRIMARY KEY,
  ADD PRIMARY KEY (book_id,id);
ALTER TABLE {{finance_db}}.finance_transfer_templates
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  ADD UNIQUE KEY uq_book_row (book_id,id),
  DROP INDEX uq_finance_transfer_templates_code,
  ADD UNIQUE KEY uq_finance_transfer_templates_code (book_id,code),
  DROP INDEX uq_finance_transfer_templates_name,
  ADD UNIQUE KEY uq_finance_transfer_templates_name (book_id,name);
ALTER TABLE {{finance_db}}.finance_voucher_lines
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  ADD UNIQUE KEY uq_book_row (book_id,id),
  DROP INDEX uq_finance_voucher_lines_no,
  ADD UNIQUE KEY uq_finance_voucher_lines_no (book_id,voucher_id,line_no);
ALTER TABLE {{finance_db}}.finance_voucher_sequences
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  DROP PRIMARY KEY,
  ADD PRIMARY KEY (book_id,word,period_month);
ALTER TABLE {{finance_db}}.finance_voucher_templates
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  ADD UNIQUE KEY uq_book_row (book_id,id),
  DROP INDEX uq_finance_voucher_templates_name,
  ADD UNIQUE KEY uq_finance_voucher_templates_name (book_id,name);
ALTER TABLE {{finance_db}}.finance_vouchers
  ADD COLUMN book_id BIGINT UNSIGNED NOT NULL DEFAULT 1,
  ADD FOREIGN KEY (book_id) REFERENCES {{finance_db}}.finance_books(id),
  ADD UNIQUE KEY uq_book_row (book_id,id),
  DROP INDEX uq_finance_vouchers_request,
  ADD UNIQUE KEY uq_finance_vouchers_request (book_id,request_id),
  DROP INDEX uq_finance_vouchers_no,
  ADD UNIQUE KEY uq_finance_vouchers_no (book_id,voucher_no);

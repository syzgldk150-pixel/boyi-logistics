-- Keep the original rows, all drafts, attachments and postings under the original id.
SET @fresh_book = IF(
 EXISTS(SELECT 1 FROM {{finance_db}}.finance_events) OR EXISTS(SELECT 1 FROM {{finance_db}}.finance_vouchers)
 OR EXISTS(SELECT 1 FROM {{finance_db}}.finance_gl_entries) OR EXISTS(SELECT 1 FROM {{finance_db}}.finance_period_closes)
 OR EXISTS(SELECT 1 FROM {{finance_db}}.finance_settings WHERE start_month IS NOT NULL)
 OR NOT EXISTS(SELECT 1 FROM {{finance_db}}.finance_accounts WHERE code='560208'),2,NULL);
INSERT INTO {{finance_db}}.finance_book_archives(book_id,summary)
 SELECT 1,JSON_OBJECT('accounts',(SELECT COUNT(*) FROM {{finance_db}}.finance_accounts),
 'entries',(SELECT COUNT(*) FROM {{finance_db}}.finance_gl_entries),'vouchers',(SELECT COUNT(*) FROM {{finance_db}}.finance_vouchers),
 'start_month',(SELECT start_month FROM {{finance_db}}.finance_settings WHERE id=1))
 WHERE @fresh_book IS NOT NULL;
UPDATE {{finance_db}}.finance_books SET archived=1,name='博益物流（原配置及历史）' WHERE id=1 AND @fresh_book IS NOT NULL;
INSERT INTO {{finance_db}}.finance_books(id,company,name,created_by)
 SELECT @fresh_book,'博益物流','博益物流','migration_120' WHERE @fresh_book IS NOT NULL;
INSERT INTO {{finance_db}}.finance_accounts (book_id,`code`,`name`,`frozen`,`is_group`,`revision`,`is_active`,`root_type`,`parent_code`,`account_type`,`requires_site`,`normal_balance`,`requires_party`,`requires_project`,`requires_waybill`,`cash_flow_category`,`requires_business_line`)
 SELECT @fresh_book,
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.code')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.name')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.frozen')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.is_group')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.revision')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.is_active')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.root_type')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.parent_code')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.account_type')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.requires_site')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.normal_balance')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.requires_party')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.requires_project')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.requires_waybill')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.cash_flow_category')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.requires_business_line')),'null')
 FROM {{finance_db}}.finance_book_defaults d
 WHERE d.entity='finance_accounts' AND @fresh_book IS NOT NULL ORDER BY d.position_no;
INSERT INTO {{finance_db}}.finance_parties (book_id,`name`,`phone`,`remark`,`revision`,`is_active`,`created_by`,`party_type`,`platform_code`,`boyi_sender_name`,`boyi_sender_phone`)
 SELECT @fresh_book,
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.name')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.phone')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.remark')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.revision')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.is_active')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.created_by')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.party_type')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.platform_code')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.boyi_sender_name')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.boyi_sender_phone')),'null')
 FROM {{finance_db}}.finance_book_defaults d
 WHERE d.entity='finance_parties' AND @fresh_book IS NOT NULL ORDER BY d.position_no;
INSERT INTO {{finance_db}}.finance_settings (book_id,`id`,`revision`,`updated_by`,`start_month`,`daily_notify`,`transit_account`,`suspense_account`,`current_profit_account`,`retained_earnings_account`)
 SELECT @fresh_book,
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.id')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.revision')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.updated_by')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.start_month')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.daily_notify')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.transit_account')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.suspense_account')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.current_profit_account')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.retained_earnings_account')),'null')
 FROM {{finance_db}}.finance_book_defaults d
 WHERE d.entity='finance_settings' AND @fresh_book IS NOT NULL ORDER BY d.position_no;
INSERT INTO {{finance_db}}.finance_sources (book_id,`kind`,`remark`,`provider`,`revision`,`site_code`,`created_by`,`is_enabled`,`source_key`,`display_name`,`fund_account`,`business_line`,`producer_instance_id`)
 SELECT @fresh_book,
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.kind')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.remark')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.provider')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.revision')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.site_code')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.created_by')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.is_enabled')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.source_key')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.display_name')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.fund_account')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.business_line')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.producer_instance_id')),'null')
 FROM {{finance_db}}.finance_book_defaults d
 WHERE d.entity='finance_sources' AND @fresh_book IS NOT NULL ORDER BY d.position_no;
INSERT INTO {{finance_db}}.finance_doc_posting_rules (book_id,`revision`,`site_code`,`party_mode`,`updated_by`,`business_line`,`fixed_party_id`,`payment_method`,`receivable_account`,`freight_income_account`,`transfer_income_account`)
 SELECT @fresh_book,
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.revision')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.site_code')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.party_mode')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.updated_by')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.business_line')),'null'),
  m.id,
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.payment_method')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.receivable_account')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.freight_income_account')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.transfer_income_account')),'null')
 FROM {{finance_db}}.finance_book_defaults d LEFT JOIN {{finance_db}}.finance_book_defaults z ON z.entity='finance_parties' AND NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.fixed_party_id')),'null')=JSON_UNQUOTE(JSON_EXTRACT(z.seed,'$._ref')) LEFT JOIN {{finance_db}}.finance_parties m ON m.book_id=@fresh_book AND m.name=JSON_UNQUOTE(JSON_EXTRACT(z.seed,'$.name'))
 WHERE d.entity='finance_doc_posting_rules' AND @fresh_book IS NOT NULL ORDER BY d.position_no;
INSERT INTO {{finance_db}}.finance_report_lines (book_id,`line_key`,`statement`,`account_code`)
 SELECT @fresh_book,
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.line_key')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.statement')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.account_code')),'null')
 FROM {{finance_db}}.finance_book_defaults d
 WHERE d.entity='finance_report_lines' AND @fresh_book IS NOT NULL ORDER BY d.position_no;
INSERT INTO {{finance_db}}.finance_cash_categories (book_id,`name`,`keywords`,`revision`,`direction`,`is_active`,`sort_order`,`updated_by`,`is_transfer`,`counter_account`)
 SELECT @fresh_book,
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.name')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.keywords')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.revision')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.direction')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.is_active')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.sort_order')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.updated_by')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.is_transfer')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.counter_account')),'null')
 FROM {{finance_db}}.finance_book_defaults d
 WHERE d.entity='finance_cash_categories' AND @fresh_book IS NOT NULL ORDER BY d.position_no;
INSERT INTO {{finance_db}}.finance_cash_settings (book_id,`id`,`revision`,`updated_by`,`content_json`)
 SELECT @fresh_book,
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.id')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.revision')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.updated_by')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.content_json')),'null')
 FROM {{finance_db}}.finance_book_defaults d
 WHERE d.entity='finance_cash_settings' AND @fresh_book IS NOT NULL ORDER BY d.position_no;
INSERT INTO {{finance_db}}.finance_fund_accounts (book_id,`kind`,`revision`,`bank_name`,`account_no`,`is_enabled`,`sort_order`,`updated_by`,`daily_owner`,`daily_scope`,`account_code`,`display_name`,`import_source_id`,`import_mapping_json`,`platform_account_id`,`statement_opening_date`,`statement_opening_balance`)
 SELECT @fresh_book,
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.kind')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.revision')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.bank_name')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.account_no')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.is_enabled')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.sort_order')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.updated_by')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.daily_owner')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.daily_scope')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.account_code')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.display_name')),'null'),
  m.id,
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.import_mapping_json')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.platform_account_id')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.statement_opening_date')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.statement_opening_balance')),'null')
 FROM {{finance_db}}.finance_book_defaults d LEFT JOIN {{finance_db}}.finance_book_defaults z ON z.entity='finance_sources' AND NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.import_source_id')),'null')=JSON_UNQUOTE(JSON_EXTRACT(z.seed,'$._ref')) LEFT JOIN {{finance_db}}.finance_sources m ON m.book_id=@fresh_book AND m.source_key=JSON_UNQUOTE(JSON_EXTRACT(z.seed,'$.source_key'))
 WHERE d.entity='finance_fund_accounts' AND @fresh_book IS NOT NULL ORDER BY d.position_no;
INSERT INTO {{finance_db}}.finance_transfer_templates (book_id,`code`,`kind`,`name`,`summary`,`revision`,`is_active`,`is_builtin`,`sort_order`,`updated_by`,`content_json`)
 SELECT @fresh_book,
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.code')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.kind')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.name')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.summary')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.revision')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.is_active')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.is_builtin')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.sort_order')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.updated_by')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.content_json')),'null')
 FROM {{finance_db}}.finance_book_defaults d
 WHERE d.entity='finance_transfer_templates' AND @fresh_book IS NOT NULL ORDER BY d.position_no;
INSERT INTO {{finance_db}}.finance_close_rules (book_id,`id`,`revision`,`updated_by`,`content_json`)
 SELECT @fresh_book,
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.id')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.revision')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.updated_by')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.content_json')),'null')
 FROM {{finance_db}}.finance_book_defaults d
 WHERE d.entity='finance_close_rules' AND @fresh_book IS NOT NULL ORDER BY d.position_no;
INSERT INTO {{finance_db}}.finance_asset_categories (book_id,`code`,`name`,`method`,`months`,`revision`,`is_active`,`sort_order`,`updated_by`,`accum_account`,`residual_rate`,`expense_account`)
 SELECT @fresh_book,
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.code')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.name')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.method')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.months')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.revision')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.is_active')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.sort_order')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.updated_by')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.accum_account')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.residual_rate')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.expense_account')),'null')
 FROM {{finance_db}}.finance_book_defaults d
 WHERE d.entity='finance_asset_categories' AND @fresh_book IS NOT NULL ORDER BY d.position_no;
INSERT INTO {{finance_db}}.finance_departments (book_id,`code`,`name`,`revision`,`is_active`,`site_code`,`sort_order`,`updated_by`,`wage_account`,`social_account`)
 SELECT @fresh_book,
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.code')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.name')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.revision')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.is_active')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.site_code')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.sort_order')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.updated_by')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.wage_account')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.social_account')),'null')
 FROM {{finance_db}}.finance_book_defaults d
 WHERE d.entity='finance_departments' AND @fresh_book IS NOT NULL ORDER BY d.position_no;
INSERT INTO {{finance_db}}.finance_payroll_items (book_id,`kind`,`name`,`revision`,`is_active`,`sort_order`,`updated_by`,`account_code`)
 SELECT @fresh_book,
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.kind')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.name')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.revision')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.is_active')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.sort_order')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.updated_by')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.account_code')),'null')
 FROM {{finance_db}}.finance_book_defaults d
 WHERE d.entity='finance_payroll_items' AND @fresh_book IS NOT NULL ORDER BY d.position_no;
INSERT INTO {{finance_db}}.finance_payroll_settings (book_id,`id`,`revision`,`updated_by`,`content_json`)
 SELECT @fresh_book,
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.id')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.revision')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.updated_by')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.content_json')),'null')
 FROM {{finance_db}}.finance_book_defaults d
 WHERE d.entity='finance_payroll_settings' AND @fresh_book IS NOT NULL ORDER BY d.position_no;
INSERT INTO {{finance_db}}.finance_social_items (book_id,`base`,`code`,`name`,`is_fund`,`revision`,`is_active`,`sort_order`,`updated_by`,`company_rate`,`has_personal`,`personal_rate`)
 SELECT @fresh_book,
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.base')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.code')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.name')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.is_fund')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.revision')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.is_active')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.sort_order')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.updated_by')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.company_rate')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.has_personal')),'null'),
  NULLIF(JSON_UNQUOTE(JSON_EXTRACT(d.seed,'$.personal_rate')),'null')
 FROM {{finance_db}}.finance_book_defaults d
 WHERE d.entity='finance_social_items' AND @fresh_book IS NOT NULL ORDER BY d.position_no;

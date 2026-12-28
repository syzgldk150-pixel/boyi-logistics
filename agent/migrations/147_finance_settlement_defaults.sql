-- Preferences are opt-in per customer. Never infer an agreement from a name.
ALTER TABLE {{finance_db}}.finance_parties
    ADD COLUMN order_terms VARCHAR(12) NULL,
    ADD COLUMN order_price_basis VARCHAR(16) NULL,
    ADD CHECK (order_terms IS NULL OR order_terms IN ('spot','monthly')),
    ADD CHECK (order_price_basis IS NULL OR order_price_basis IN ('contract','estimate','negotiation'));

-- In an active book, mirror its existing, verified freight receivable account.
-- Do not alter user-defined categories or introduce a new ledger account.
INSERT INTO {{finance_db}}.finance_cash_categories
    (book_id,name,direction,counter_account,is_transfer,keywords,sort_order,is_active,revision,updated_by)
SELECT c.book_id,'退客户运费','out',c.counter_account,0,'',11,1,1,'migration_147'
  FROM {{finance_db}}.finance_cash_categories c
  JOIN {{finance_db}}.finance_books b ON b.id=c.book_id AND b.archived=0
  JOIN {{finance_db}}.finance_accounts a ON a.book_id=c.book_id AND a.code=c.counter_account
  LEFT JOIN {{finance_db}}.finance_cash_categories x ON x.book_id=c.book_id AND x.name='退客户运费'
 WHERE c.name='收运费' AND c.direction='in' AND c.is_active=1 AND c.is_transfer=0
   AND a.account_type='receivable' AND a.is_active=1 AND a.is_group=0 AND a.frozen=0 AND x.id IS NULL;

INSERT INTO {{finance_db}}.finance_book_defaults(position_no,entity,seed)
VALUES(185,'finance_cash_categories',JSON_OBJECT('name','退客户运费','direction','out','counter_account','112203',
    'is_transfer',0,'keywords','','sort_order',11,'is_active',1,'revision',1,'updated_by','migration_147'));

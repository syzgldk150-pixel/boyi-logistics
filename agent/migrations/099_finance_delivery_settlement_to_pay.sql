-- 派件账单：司机结算单列出到付（2026-12-03 用户定）。
-- 到付取确认时存下的融辉结算明细里“派到付款”的相反数（司机代收的到付款）；只列出来、不进应付，
-- 是否从应付里抵扣由人工决定。生成结算单时每单与合计一起存进快照；本迁移之前生成的结算单为 NULL（显示“未记录”）。
-- {{finance_db}} is bound by the deployment runner, which then re-projects the agent_db views.

ALTER TABLE {{finance_db}}.finance_delivery_driver_settlements
    ADD COLUMN to_pay_total DECIMAL(20,4) NULL AFTER payable_total;

ALTER TABLE {{finance_db}}.finance_delivery_driver_settlement_lines
    ADD COLUMN to_pay_amount DECIMAL(20,4) NULL AFTER payable_total;

-- 派件账单：每版派送费规则自己勾选“算给司机的增值费”（2026-12-04 用户定）。
-- 从业务手册“计算规则”里勾选费用，每项对应一个融辉结算类型，金额仍取融辉结算明细。
-- value_added_json 为 NULL 时沿用设置里的“增值费结算类型”（本迁移之前的规则都是这样）；
-- 为 [] 时这一版不算任何增值费。勾选可在在用的版本上修改（revision 加 1），已确认的单不受影响。
-- {{finance_db}} is bound by the deployment runner, which then re-projects the agent_db views.

ALTER TABLE {{finance_db}}.finance_delivery_fee_rules
    ADD COLUMN value_added_json JSON NULL AFTER content_json;

"""韵达财务模板。查询只展示以下字段与原站本次可见列的交集。
"""

TEMPLATES = (
    dict(
        kind="primary_waybill", menu="财务管理/账户钱包/一级交易明细(运单号)", name="一级交易明细(运单号)", basis="交易时间",
        date_field="trade_time", required="shipment_id setlm_exp trade_time", menu_code="trade_bill_es",
        application="KY_YFK",
        fields=(
            "branch_code shipment_id trade_time account_type_name serial_no setlm_exp project_parent_name "
            "project_sub_name super_branch_code department_name data_source_name buz_date trade_type_name"
        ),
    ),
    dict(
        kind="primary_cash", menu="财务管理/账户钱包/交易明细及汇总查询", name="交易明细及汇总查询", basis="交易时间",
        date_field="trade_time", required="trade_time income expend old_amount new_amount",
        menu_code="ac_trade_sum_query", application="KY_YFK",
        fields=(
            "branch_code trade_time old_amount income expend new_amount project_name sub_project_name "
            "department_name account_type_name serial_no data_source_name"
        ),
    ),
    dict(
        kind="secondary_cash", menu="财务管理/账户钱包/交易明细及汇总查询", name="交易明细及汇总查询（分部）", basis="交易时间",
        date_field="trade_time", required="trade_time income expend old_amount new_amount",
        menu_code="ac_trade_sum_query", application="KY_YFK",
        fields=(
            "branch_code trade_time old_amount income expend new_amount project_name sub_project_name "
            "department_name account_type_name serial_no data_source_name"
        ),
    ),
    dict(
        kind="secondary_waybill", menu="财务管理/对账报表/单号交易明细及汇总", name="单号交易明细及汇总（分部）", basis="交易时间",
        date_field="trade_time", required="shipment_id shou_ru zhi_chu trade_time",
        menu_code="langbenli_mx_all", application="KY_YFK",
        fields=(
            "branch_code shipment_id trade_time project_name shou_ru zhi_chu project_parent_name project_sub_name "
            "lbl_type_name lbl_project_name fee_belong send_time publish_site send_site_name lanjie_site "
            "sign_time dispatch_site_name buz_date department_name data_source_name"
        ),
    ),
    dict(
        kind="secondary_bill", menu="财务管理/对账报表/二级对账单(新)", name="二级对账单(新)", basis="结算时间",
        date_field="setlm_date", required="shipment_id setlm_date setlm_exp setlm_exp_main",
        menu_code="rpt_sec_payment", application="DYNAMIC_EXPORT",
        fields=(
            "shipment_id setlm_date setlm_wt setlm_exp setlm_exp_main setlm_exp_marketing setlm_exp_diff "
            "bill_type"
        ),
    ),
    dict(
        kind="branches", menu="财务管理/账户钱包/账户余额", name="账户余额", required="branch_code amount uses_amount",
        menu_code="account_bal_rebuild", application="KY_YFK",
        fields=(
            "branch_code branch_status account_status account_type uses_amount freezing_amount close_amount "
            "amount uses_amount_market disable_amount amount_market"
        ),
    ),
    dict(
        kind="dispatch", menu="财务管理/对账报表/(单号级)寄派件账单报表", name="(单号级)寄派件账单报表（派件）", basis="签收日期",
        date_field="sign_date", required="shipment_id sign_date A", menu_code="jpjydfyb1",
        application="KYSETL_RPT",
        fields=(
            "shipment_id sign_date piece calc_weight arrive_amount cod_amount pfjl_sum_new D A B C "
            "trade_amount_67 trade_amount_66 trade_amount_77 trade_amount_72 trade_amount_139 trade_amount_138 "
            "trade_amount_69 trade_amount_75 trade_amount_74 trade_amount_87 trade_amount_140 trade_amount_73 "
            "trade_amount_141 trade_amount_68 trade_amount_71 trade_amount_80 trade_amount_142 trade_amount_171 "
            "trade_amount_76 qtqssr trade_amount_88 trade_amount_39 trade_amount_40 trade_amount_37 "
            "trade_amount_41 trade_amount_83 trade_amount_42 trade_amount_43 trade_amount_46 trade_amount_143 "
            "trade_amount_144 trade_amount_44 qtfsr trade_amount_99 trade_amount_96 trade_amount_97 "
            "trade_amount_93 trade_amount_98 trade_amount_134 pay_type_name org_name sign_site_id sign_site_name "
            "sign_parent_site_name sign_center_site_name send_parent_site_id send_parent_site_name "
            "send_center_site_name data_status_name sign_time"
        ),
        waybill=True,
    ),
    dict(
        kind="send", menu="财务管理/对账报表/(单号级)寄派件账单报表", name="(单号级)寄派件账单报表（寄件）", basis="寄件日期",
        date_field="send_time", required="shipment_id send_time A", menu_code="jpjydfyb1",
        application="KYSETL_RPT",
        fields=(
            "shipment_id send_time sign_status piece calc_weight vol arrive_amount cod_amount er_js_hj_amount A B "
            "C trade_amount_1 trade_amount_4 trade_amount_7 trade_amount_8 trade_amount_9 trade_amount_137 "
            "trade_amount_133 trade_amount_85 trade_amount_86 trade_amount_3_one trade_amount_5 trade_amount_6 "
            "trade_amount_10 trade_amount_11 trade_amount_12 trade_amount_13 trade_amount_14 trade_amount_15 "
            "trade_amount_16 trade_amount_17 trade_amount_18 trade_amount_19 trade_amount_81 trade_amount_20 "
            "trade_amount_22 trade_amount_23 trade_amount_24 trade_amount_25 trade_amounts_26 trade_amount_27 "
            "trade_amount_28 trade_amount_29 trade_amount_30 trade_amount_31 trade_amount_32 trade_amount_82 "
            "trade_amount_84 trade_amount_34 trade_amount_170 trade_amount_172 trade_amount_49 trade_amount_39 "
            "trade_amount_40 trade_amount_37 trade_amount_48 trade_amount_53 trade_amount_41 trade_amount_56 "
            "trade_amount_38 trade_amount_59 trade_amount_50 trade_amount_47 trade_amount_57 trade_amount_58 "
            "trade_amount_42 trade_amount_145 trade_amount_46 trade_amount_43 trade_amount_44 qtcb "
            "trade_amount_55 trade_amount_62 trade_amount_61 trade_amount_60 trade_amount_65 zzffb psffb czffb "
            "ykj pay_type_name org_name send_site_id send_site_name send_parent_site_name send_center_site_name "
            "dispatch_site_id dispatch_site_name dispatch_center_site_id dispatch_center_site_name "
            "data_status_name"
        ),
        waybill=True,
    ),
    dict(
        kind="template", name="导出服务（任务记录）", menu="基础数据/导出服务", menu_code="export_service_001",
        application="DYNAMIC_EXPORT", tab="export_service_01", basis="创建时间", date_field="created_time",
        required="task_status_name created_time",
        fields=(
            "application_name model_name task_status_name exec_start_time exec_end_time created_time "
            "download_count"
        ),
        blank="application_code model_code file_name taskId",
        constants=(("task_status", " "), ("im_file", "0"), ("initSearch", "1")),
        start=(("start_date", " 00:00:00"),), end=(("end_date", " 23:59:59"),),
    ),
    dict(
        kind="template", name="自动充值记录", menu="财务管理/账户钱包/自动充值记录", menu_code="autorecharge_record",
        application="DYNAMIC_EXPORT", tab="autorecharge_record", basis="充值时间", date_field="tradeTime",
        required="amount tradeTime",
        fields=(
            "branchName rechargeFirstBranchName branchCode rechargeFirstBranchCode branch_belong bankType amount "
            "resultValue recBranchName tradeTime tradeSuccessTime dataSource"
        ),
        blank="branchCode firstBranchCode resultCode branch_type",
        constants=(("bankType", " "), ("recBranchCode", " "), ("dataSource", " ")),
        start=(("start_time", " 00:00:00"),), end=(("end_time", " 23:59:59"),),
    ),
    dict(
        kind="template", name="交易明细及汇总查询（按天汇总）", menu="财务管理/账户钱包/交易明细及汇总查询", menu_code="ac_trade_sum_query",
        application="KY_YFK", tab="ac_trade_sum_day", skip=1, basis="交易日期", date_field="trade_date",
        required="trade_date income expend",
        fields=(
            "trade_date income expend balance_inc_exp parent_project_name project_name_sub department_name "
            "account account_type_name operation_sec"
        ),
        blank="tradeType centerCode siteCode project_id project_er sub_data_display origin",
        constants=(("initSearch", "1"),), start=(("start_time", ""),), end=(("end_time", ""),),
    ),
    dict(
        kind="template", name="交易明细及汇总查询（按项目汇总）", menu="财务管理/账户钱包/交易明细及汇总查询", menu_code="ac_trade_sum_query",
        application="KY_YFK", tab="ac_trade_sum_query", skip=1, basis="交易日期", required="income expend",
        fields=(
            "trade_time_zones income expend balance_inc_exp parent_project_name project_name_sub department_name "
            "account account_type_name operation_first operation_sec"
        ),
        blank="tradeType centerCode siteCode project_id project_er sub_data_display origin",
        constants=(("initSearch", "1"),), start=(("start_time", ""),), end=(("end_time", ""),),
    ),
    dict(
        kind="template", name="二级对账单(新)（汇总）", menu="财务管理/对账报表/二级对账单(新)", menu_code="rpt_sec_payment",
        application="DYNAMIC_EXPORT", tab="rpt_sec_payment_hz", skip=1, basis="结算时间",
        required="setlm_exp setlm_exp_main",
        fields=(
            "shipment_id setlm_wt setlm_exp setlm_exp_main setlm_exp_marketing setlm_exp_diff "
            "single_kilogram_difference"
        ),
        blank="bill_type prpmt_name dbct setlm_exp_diff_start setlm_exp_diff_end secOrgNet",
        constants=(("date_type", "0"),), start=(("start_enter_time", " 00:00:00"),),
        end=(("end_enter_time", " 23:59:59"),),
    ),
    dict(
        kind="template", name="二级对账单(新)（单号明细汇总）", menu="财务管理/对账报表/二级对账单(新)", menu_code="rpt_sec_payment",
        application="DYNAMIC_EXPORT", tab="rpt_sec_payment_shz", skip=1, basis="结算时间", date_field="setlm_date",
        required="shipment_id setlm_date setlm_exp",
        fields=(
            "shipment_id setlm_date setlm_wt setlm_exp setlm_exp_main setlm_exp_marketing setlm_exp_diff "
            "single_kilogram_difference bill_type"
        ),
        blank="bill_type exp_type_name dbct_send dbct_dest pay_org_id setlm_exp_diff_wy",
        constants=(("date_type", "0"),), start=(("start_enter_time", " 00:00:00"),),
        end=(("end_enter_time", " 23:59:59"),),
    ),
    dict(
        kind="template", name="寄件成本月趋势表", menu="财务管理/对账报表/寄件成本月趋势表", menu_code="ship_cost_month",
        application="DYNAMIC_EXPORT", tab="ship_cost_month", basis="寄件日期", required="item_name total_amount",
        fields=(
            "item_name total_amount d31 d30 d29 d28 d27 d26 d25 d24 d23 d22 d21 d20 d19 d18 d17 d16 d15 d14 d13 "
            "d12 d11 d10 d9 d8 d7 d6 d5 d4 d3 d2 d1"
        ),
        start=(("start_date", ""),), end=(("end_date", ""),),
    ),
    dict(
        kind="template", name="派件收入月趋势表", menu="财务管理/对账报表/派件收入月趋势表", menu_code="dispatch_in_month",
        application="DYNAMIC_EXPORT", tab="dispatch_in_month", basis="签收日期", required="item_name total_amount",
        fields=(
            "item_name total_amount d31 d30 d29 d28 d27 d26 d25 d24 d23 d22 d21 d20 d19 d18 d17 d16 d15 d14 d13 "
            "d12 d11 d10 d9 d8 d7 d6 d5 d4 d3 d2 d1"
        ),
        start=(("start_date", ""),), end=(("end_date", ""),),
    ),
    dict(
        kind="template", name="单号交易明细及汇总（单号汇总）", menu="财务管理/对账报表/单号交易明细及汇总", menu_code="langbenli_mx_all",
        application="KY_YFK", tab="liangbenli_zb", basis="交易日期", date_field="trade_date",
        required="shipment_id trade_date income_amount expense_amount",
        fields=(
            "shipment_id trade_date income_amount expense_amount net_amount project_name send_date send_site_name "
            "sign_date dispatch_site_name fee_belong lbl_type_name lbl_project_name"
        ),
        blank="shipment_ids branch_code super_branch_code lbl_type_name lbl_project_code project_id",
        constants=(("fee_belong_code", "0"), ("branch_code_lb", "2"), ("all", "1")),
        start=(("start_time", ""),), end=(("end_time", ""),),
    ),
    dict(
        kind="template", name="单号交易明细及汇总（按日汇总）", menu="财务管理/对账报表/单号交易明细及汇总", menu_code="langbenli_mx_all",
        application="KY_YFK", tab="liangbenli_day", basis="交易日期", date_field="trade_date",
        required="trade_date shou_ru_cha zhi_chu_cha",
        fields=(
            "trade_date lbl_type_name lbl_project_name fee_belong shou_ru_cha zhi_chu_cha net_amount "
            "project_parent_name project_sub_name"
        ),
        blank="branch_code super_branch_code lbl_project_code project_parent_id project_sub_id",
        constants=(("fee_belong_code", "0"), ("branch_code_lb", "2"), ("all", "1")),
        start=(("start_time", " 00:00:00"),), end=(("end_time", " 23:59:59"),),
    ),
    dict(
        kind="template", name="单号交易明细及汇总", menu="财务管理/对账报表/单号交易明细及汇总", menu_code="langbenli_mx_all",
        application="KY_YFK", tab="liangbenli_mx", basis="交易时间", date_field="trade_time",
        required="shipment_id trade_time shou_ru zhi_chu",
        fields=(
            "shipment_id trade_time project_name shou_ru zhi_chu project_parent_name project_sub_name "
            "lbl_type_name lbl_project_name fee_belong send_time publish_site send_site_name lanjie_site "
            "sign_time dispatch_site_name buz_date department_name data_source_name"
        ),
        blank=(
            "shipment_ids super_branch_code branch_code lbl_project_code project_id project_parent_id "
            "project_sub_id remark"
        ),
        constants=(("fee_belong", "0"), ("branch_code_lb", "2"), ("all", "1")),
        start=(("start_time", " 00:00:00"),), end=(("end_time", " 23:59:59"),),
    ),
    dict(
        kind="template", name="量本利月趋势表", menu="财务管理/对账报表/量本利月趋势表", menu_code="lbl_month_trend",
        application="DYNAMIC_EXPORT", tab="lbl_month_trend", basis="统计日期", required="item_name total_amount",
        fields=(
            "section item_name total_amount d31 d30 d29 d28 d27 d26 d25 d24 d23 d22 d21 d20 d19 d18 d17 d16 d15 "
            "d14 d13 d12 d11 d10 d9 d8 d7 d6 d5 d4 d3 d2 d1"
        ),
        start=(("start_date", ""),), end=(("end_date", ""),),
    ),
    dict(
        kind="template", name="量本利月趋势表（分部网点收入成本配置）", menu="财务管理/对账报表/量本利月趋势表", menu_code="lbl_month_trend",
        application="DYNAMIC_EXPORT", tab="branch_cost_cfg", required="branch_code branch_name",
        fields=(
            "branch_code branch_name first_branch_name first_branch_code branch_status is_belong "
            "audit_status_name audit_time created_time modified_time"
        ),
        blank="branch_code first_branch_code branch_status audit_status is_belong_first",
    ),
    dict(
        kind="template", name="乡镇签收报表(网点)", menu="财务管理/对账报表/乡镇签收报表(网点)", menu_code="xzqsbb_wd",
        application="DYNAMIC_EXPORT", tab="xzqsbb_wd", basis="签收时间", required="shipment_id",
        fields=(
            "shipment_id sendTime signTime setlm_date rcvr_prov_name rcvr_city_name rcvr_county_name "
            "rcvr_townships_id rcvr_townships_name fee_3178 setlm_Wt send_site_id send_site_name send_main_id "
            "send_main_name send_dstn_name sign_site_id sign_site_name sign_main_id sign_main_name sign_dstn_id "
            "sign_dstn_name setlmInd"
        ),
        waybill=True, blank="shipment_id sign_dstn_id sign_main_id rcvr_townships_id",
        constants=(("date_type", "0"),), start=(("start_time", " 00:00:00"),), end=(("end_time", " 23:59:59"),),
    ),
    dict(
        kind="template", name="定周期调账（查询）", menu="财务管理/费用申请及分部调账&定价/定周期调账", menu_code="auto_transfer",
        application="DYNAMIC_EXPORT", tab="auto_transfer", required="project_name transfer_amount",
        fields=(
            "check_status_name transfer_status_name project_name sub_project_name transfer_amount department_name "
            "adjust_period adjust_times weekly monthly begin_date end_date exclude_dates_display transfer_id "
            "super_group_name data_source created_time check_time modified_time"
        ),
        blank="transfer_status check_status transfer_type branch_code project_id remark",
        constants=(("network_type", "0"),),
    ),
    dict(
        kind="template", name="分部网点货量指标维护（查询）", menu="财务管理/费用申请及分部调账&定价/分部网点货量指标维护",
        menu_code="kyfee_check_site", application="DYNAMIC_EXPORT", tab="kyfee_check_site",
        basis="考核月份（按所选日所在月）", required="site_code check_month",
        fields=(
            "site_name site_code check_month check_mode_name daily_target_kg monthly_target_kg rebate_unit_price "
            "include_fill_wh_capacity_name created_time modified_time"
        ),
        max_days=1, blank="site_code check_mode include_fill_wh_capacity", start=(("check_month", "month"),),
    ),
    dict(
        kind="template", name="分部网点货量考核达成明细", menu="财务管理/费用申请及分部调账&定价/分部网点货量考核达成明细",
        menu_code="setl_vam_site_main", application="DYNAMIC_EXPORT", tab="setl_vam_site_main", basis="考核日期",
        date_field="check_end_dt", required="check_end_dt send_data_id",
        fields=(
            "check_end_dt send_data_name send_data_id check_month check_mode first_weight theory_first_weight "
            "setl_weight complete_rate setl_fee theory_fee price"
        ),
        blank="send_data_id check_mode", start=(("start_date", ""),), end=(("end_date", ""),),
    ),
    dict(
        kind="template", name="(单号级)寄派件账单报表（寄件年度表）", menu="财务管理/对账报表/(单号级)寄派件账单报表", menu_code="jpjydfyb1",
        application="KYSETL_RPT", tab="ship_cost_year", basis="寄件年度（按所选日所在年）",
        required="item_name total_amount",
        fields=(
            "send_site_name item_name total_amount m1 m2 m3 m4 m5 m6 m7 m8 m9 m10 m11 m12 send_site_id "
            "send_parent_site_name"
        ),
        max_days=1, blank="send_site_id type", constants=(("all", "1"),), start=(("send_time", "year"),),
    ),
    dict(
        kind="template", name="(单号级)寄派件账单报表（派件年度表）", menu="财务管理/对账报表/(单号级)寄派件账单报表", menu_code="jpjydfyb1",
        application="KYSETL_RPT", tab="dispatch_in_year", basis="派件年度（按所选日所在年）",
        required="item_name total_amount",
        fields=(
            "sign_site_name item_name total_amount m1 m2 m3 m4 m5 m6 m7 m8 m9 m10 m11 m12 sign_site_id "
            "sign_parent_site_name"
        ),
        max_days=1, blank="sign_site_id", constants=(("type", " "), ("all", "1")),
        start=(("sign_time", "year"),),
    ),
    dict(
        kind="template", name="一次性调账（审批记录）", menu="财务管理/费用申请及分部调账&定价/一次性调账", menu_code="acc_transfer_new",
        application="DYNAMIC_EXPORT", tab="acc_transfer_new", basis="创建时间",
        required="check_status trade_amount",
        fields=(
            "check_status branch_name branch project_name transfer_type trade_amount trede_code department_name "
            "belong_month account_type serial_no data_source check_time shipment_id"
        ),
        waybill=True,
        blank="project_id project_id_text branch_code departmentId create_man remark trede_code shipment_id",
        constants=(
            ("timeType", "t.create_time"),
            ("check_status", "0"),
            ("tradeType", " "),
            ("branch_code_lb", "99"),
        ),
        start=(("start_time", " 00:00:00"),), end=(("end_time", " 23:59:59"),),
    ),
)

"""逐项核对的融辉只读表单。只维护菜单、列表调用、筛选条件及可返回的业务列。

字段常量对应原页查询。网点和人员来自当前会话，单号与日期仅填入已核实的筛选项。
打印、调拨、审核和财务页面只读取列表，不提交操作。
"""

FORMS = (
    dict(
        name="网点管理", menu="基础资料/网点管理", call="FIND_MAG_SITE_PAGE",
        columns=(
            "BL_NOT_SST SITE_CODE SITE_NAME SUPERIOR_SITE REC_SITE_NAME RANGE_COMPANY SUPERIOR_FINANCE_CENTER "
            "SUPERIOR_FINANCE_CENTER_CODE TYPE SITE_ATTRIBUTE BUSINESS_TYPE DEFAULT_PLACE_OF_ORIGIN "
            "AREA_NAME_TEXT RANGENEW_NAME_TEXT CITY_OART_NAME_TEXT RANGE_NAME_TEXT OPERATE_ATTR "
            "BL_LEVEL_DIST_NAME"
        ),
        bind=(("LONGIN_SITE", "loginSiteCode"),),
        blank=(
            "SITE_CODE SITE_NAME_QUERY SUPERIOR_SITE_CODE COUNTRY COUNTRY_NAME PROVINCE PROVINCE_NAME CITY "
            "CITY_NAME COUNTY COUNTY_NAME SUPERIOR_FINANCE_CENTER_CODE BL_NOT_SST TYPE RANGE_COMPANY LEVELS"
        ),
    ),
    dict(
        name="员工管理", menu="基础资料/员工管理", call="MANAGE_TAB_EMPLOYEE",
        columns="OWNER_SITE OWNER_SITE_CODE DEPT_NAME OWNER_RANGE OWNER_RANGE_CODE BL_OPEN EMPLOYEE_TYPE",
        constants=(("subSite", "0"),), bind=(("TYPE2", "loginSiteCode"),),
        blank=(
            "EMPLOYEE_CODE EMPLOYEE_NAME OWNER_SITE_CODE SITE_NAME PHONE BL_OPEN EMPLOYEE_TYPE DEPT_NAME "
            "OWNER_RANGE_CODE SUPERIOR_FINANCE_CENTER_CODE IS_REAL_NAME"
        ),
    ),
    dict(
        name="全国区域表查询", menu="基础资料/全国区域表查询", call="FIND_AREA_SITE_DATA", size=100,
        columns=(
            "SITE_CODE SITE_NAME SUPERIOR_FINANCE_CENTER SUPERIOR_SITE SITE_ATTRIBUTE PROVINCE CITY COUNTY "
            "TIME_LIMIT_FOR_SIGNING REACH_OR_LEAVE_PORT_DATE BL_DISPATCH_ZT_TEXT BL_ALLOW_TOPAYMENT_TEXT "
            "BL_NOT_INPUT_TEXT"
        ),
        blank="SITE_CODE CITY_CODE",
    ),
    dict(
        name="分拨库位维护", menu="基础资料/分拨库位维护", call="FIND_TAB_STORAGE_LOCATION", basis="创建日期",
        columns=(
            "USER_SITE USER_SITE_CODE NEXT_SITE NEXT_SITE_CODE LOCATION_CODE BL_STARTUP CREATE_DATE CREATE_SITE "
            "MODIFY_DATE MODIFY_SITE"
        ),
        bind=(("SITE_TYPE", "loginSiteType"),), span=("CREATE_DATE",),
    ),
    dict(
        name="寄件运单查询", menu="运单管理/寄件运单查询", call="FIND_BILL_SEND", basis="发货日期",
        columns=(
            "BL_SIGNS_MARKING STATE_NAME BILL_CODE ORDER_TYPE IS_1688_XX WAITNOTIFY_SEND WAITNOTIFY_SEND_STATUS "
            "BL_VIP_TEXT SCAN_SITE3 CODE_1688 REGISTER_DATE CREATE_1688_XX_DATE BL_APPOINTMENT "
            "APPOINTMENT_TIME_TEXT SIGN_DATE COLLECTING_IS_NOT_TEXT"
        ),
        constants=(
            ("CODE_TYPE", "BILL_CODE"),
            ("searchDateType", "REGISTER_DATE"),
            ("ORDER_BY_CREATE_DATE", "ORDER_BY_DATE"),
            ("IS_SORT", "1"),
        ),
        bind=(("SEND_SITE_CODE", "loginSiteCode"),),
        span=("SEARCH_DATE_RANGE1", "SEARCH_DATE_RANGE2", "SEARCH_DATE_RANGE", "REGISTER_DATE"),
        blank=(
            "searchOrderInput BL_SIGNS_MARKING SEND_AREA_CODE CUSTOMER_NAME TAKE_PIECE_EMPLOYEE_CODE "
            "REGISTER_SITE_CODE SEND_PROVINCE ORDER_TYPE IS_XX IS_LOAN BL_VIP DISPATCH_SITE_CODE WAITNOTIFY_SEND "
            "ACCEPT_AREA_CODE WAITNOTIFY_SEND_STATUS DISPATCH_MODE SEND_MAN PAYMENT_TYPE ACCEPT_MAN "
            "DESTINATION_CENTER_CODE DISPATCH_PROVINCE PRODUCT_CODE DESTINATION_TYPE isSort SEND_BUSINESS_TYPE "
            "DISP_BUSINESS_TYPE ORDER_TYPE_TEXT"
        ),
        by_number="BILL_CODE", waybill=True,
    ),
    dict(
        name="中心运单查询", menu="运单管理/中心运单查询", call="FIND_BILL_CENTER", basis="寄件日期",
        columns=(
            "BL_SIGNS_MARKING BILL_CODE ORDER_TYPE IS_1688_XX WAITNOTIFY_SEND BL_VIP_TEXT COLLECTING_IS_NOT_TEXT "
            "SCAN_SITE3 WAITNOTIFY_SEND_STATUS CODE_1688 CREATE_1688_XX_DATE REGISTER_DATE BL_APPOINTMENT "
            "APPOINTMENT_TIME_TEXT SIGN_DATE STATISTICAL_DATE"
        ),
        constants=(
            ("CODE_TYPE", "BILL_CODE"),
            ("searchDateType", "SEND_DATE"),
            ("ORDER_BY_CREATE_DATE", "ORDER_BY_DATE"),
            ("IS_SORT", "1"),
        ),
        span=("SEARCH_DATE_RANGE1", "SEARCH_DATE_RANGE2", "SEARCH_DATE_RANGE", "SEND_DATE"),
        blank=(
            "searchOrderInput BL_SIGNS_MARKING SEND_MAN CLASS_TYPE PRODUCT_CODE SEND_SITE_CODE SEND_CENTER_CODE "
            "SEND_AREA_CODE TAKE_PIECE_EMPLOYEE_CODE DISPATCH_MODE SEND_PROVINCE ORDER_TYPE DISPATCH_SITE_CODE "
            "WAITNOTIFY_SEND DESTINATION_CENTER_CODE WAITNOTIFY_SEND_STATUS ACCEPT_AREA_CODE SEND_BUSINESS_TYPE "
            "CUSTOMER_NAME DISP_BUSINESS_TYPE PAYMENT_TYPE DESTINATION_TYPE ACCEPT_PROVINCE BL_VIP IS_1688_XX "
            "isSort IS_LOAN ORDER_TYPE_TEXT"
        ),
        by_number="BILL_CODE", waybill=True,
    ),
    dict(
        name="派件运单查询", menu="运单管理/派件运单查询", call="FIND_BILL_DISP_NEW", basis="寄件日期",
        columns=(
            "BL_SIGNS_MARKING BILL_CODE ORDER_TYPE IS_1688_XX WAITNOTIFY_SEND WAITNOTIFY_SEND_STATUS BL_VIP_TEXT "
            "SCAN_SITE3 COLLECTING_IS_NOT_TEXT CODE_1688 CREATE_1688_XX_DATE REGISTER_DATE BL_APPOINTMENT "
            "APPOINTMENT_TIME_TEXT SIGN_DATE PRODUCT_TYPE PACK_TYPE PIECE_NUMBER BILL_WEIGHT REGISTER_SITE "
            "SEND_SITE SEND_DATE SEND_CITY SEND_COUNTY DISPATCH_UNDERLING_SITE DESTINATION "
            "DISPATCH_FINANCE_CENTER DISPATCH_SITE DISPATCH_SITE_CODE"
        ),
        constants=(
            ("CODE_TYPE", "BILL_CODE"),
            ("searchDateType", "SEND_DATE"),
            ("ORDER_BY_CREATE_DATE", "ORDER_BY_DATE"),
        ),
        span=("SEARCH_DATE_RANGE1", "SEARCH_DATE_RANGE2", "SEARCH_DATE_RANGE", "SEND_DATE"),
        bind=(("DISPATCH_SITE_CODE", "loginSiteCode"),),
        blank=(
            "searchOrderInput SEND_MAN BL_SIGNS_MARKING PRODUCT_CODE SEND_SITE_CODE CUSTOMER_NAME "
            "DISPATCH_MAN_CODE DISPATCH_UNDERLING_SITE_CODE CLASS_TYPE SEND_PROVINCE ORDER_TYPE WAITNOTIFY_SEND "
            "SEND_AREA_CODE WAITNOTIFY_SEND_STATUS DISPATCH_MODE SEND_BUSINESS_TYPE PAYMENT_TYPE "
            "DISP_BUSINESS_TYPE SEND_CENTER_CODE DESTINATION_TYPE DISPATCH_PROVINCE LEVELS IS_1688_XX BL_VIP "
            "IS_LOAN ORDER_TYPE_TEXT"
        ),
    ),
    dict(
        name="中心主面单打印", menu="运单管理/中心主面单打印", call="FIDN_FACE_SINGLE_PRINT_ONE3", basis="寄件日期",
        columns=(
            "BILL_CODE ORIGINATING_PLACE DESTINATION GOODS_COUNT PIECE_NUMBER BILL_WEIGHT PRINT_TEXT PRINT_NUM "
            "DISPATCH_MODE TOPAYMENT OVER_WEIGHT_NUMBER DESTINATION_CENTER_NAME R_BILLCODE INSURANCE FREIGHT"
        ),
        constants=(
            ("PRINT_TYPE_VIEW", "62"),
            ("searchDateType", "SEND_DATE"),
            ("PRINT_TYPE_VIEW2", "客户联"),
            ("freight_type", "0"),
            ("encryption", "0"),
            ("isViewLogo", "0"),
            ("recipientmd5", "0"),
            ("ORDER_BY_CREATE_DATE", "ORDER_BY_DATE"),
        ),
        span=("SEARCH_DATE_RANGE", "SEND_DATE"), blank="searchOrderInput",
    ),
    dict(
        name="电子标签打印", menu="运单管理/电子标签打印", call="FIDN_FACE_SINGLE_PRINT", basis="寄件日期",
        columns=(
            "BILL_CODE ORIGINATING_PLACE DESTINATION DESTINATION_CENTER PIECE_NUMBER SEND_DATE BILL_WEIGHT "
            "PRINT_TEXT PRINT_NUM"
        ),
        constants=(
            ("PRINT_TYPE_VIEW", "69"),
            ("CODE_TYPE", "BILL_CODE"),
            ("searchDateType", "SEND_DATE"),
            ("isViewLogo", "0"),
            ("ORDER_BY_CREATE_DATE", "ORDER_BY_DATE"),
        ),
        span=("SEARCH_DATE_RANGE", "SEND_DATE", "COME_DATE"), blank="searchOrderInput", by_number="BILL_CODE",
        waybill=True,
    ),
    dict(
        name="中心电子标签补打", menu="运单管理/中心电子标签补打", call="FIDN_FACE_SINGLE_PRINT_BD", basis="寄件日期",
        columns=(
            "BILL_CODE ORIGINATING_PLACE DESTINATION DESTINATION_CENTER PIECE_NUMBER SEND_DATE BILL_WEIGHT "
            "PRINT_TEXT PRINT_NUM"
        ),
        constants=(
            ("PRINT_TYPE_VIEW", "69"),
            ("CODE_TYPE", "BILL_CODE"),
            ("searchDateType", "SEND_DATE"),
            ("isViewLogo", "0"),
            ("ORDER_BY_CREATE_DATE", "ORDER_BY_DATE"),
        ),
        span=("SEARCH_DATE_RANGE", "SEND_DATE"), blank="searchOrderInput", by_number="BILL_CODE", waybill=True,
    ),
    dict(
        name="回单打印", menu="运单管理/回单打印", call="FIDN_FACE_SINGLE_PRINT_RETURN", basis="寄件日期",
        columns=(
            "BILL_CODE R_BILLCODE ORIGINATING_PLACE DESTINATION DESTINATION_CENTER PIECE_NUMBER SEND_DATE "
            "BILL_WEIGHT"
        ),
        constants=(
            ("CODE_TYPE", "BILL_CODE"),
            ("searchDateType", "SEND_DATE"),
            ("PRINT_TYPE_VIEW", "31"),
            ("isViewLogo", "0"),
            ("ORDER_BY_CREATE_DATE", "ORDER_BY_DATE"),
        ),
        span=("SEARCH_DATE_RANGE", "SEND_DATE"), blank="searchOrderInput", by_number="BILL_CODE", waybill=True,
    ),
    dict(
        name="扫描记录查询（到件）", menu="扫描管理/扫描记录查询", call="FIND_COME_SCAN_RECORD", basis="扫描日期（本站，逐条核对扫描类型）",
        columns=(
            "BILL_CODE SCAN_DATE SCAN_TYPE SCAN_SITE PRE_OR_NEXT_STATION OWNER_BAG_NO FAST_TYPE DATA_FROM "
            "SEND_SITE DESTINATION DISPATCH_SITE PIECE_NUMBER TOPAYMENT GOODS_PAYMENT CLASS_NAME"
        ),
        constants=(("searchOrderType", "BILL_CODE"), ("SCAN_TYPE", "到件"), ("searchDateType", "SCAN_DATE")),
        span=("SEARCH_DATE_RANGE", "SCAN_DATE"),
        bind=(("SCAN_SITE_CODE", "loginSiteCode"), ("LOGIN_SITE_CODE", "loginSiteCode")),
        blank=(
            "searchOrderInput REMARK BL_SUB_RECEIPT PRE_OR_NEXT_STATION_CODE CLASSTYPE DESTINATION_CODE "
            "DISPATCH_OR_SEND_MAN_CODE SCAN_MAN_CODE SEND_SITE_CODE AREA_NAME_SEND AREA_NAME_DISP "
            "SEND_CENTER_CODE DISP_CENTER_CODE"
        ),
        waybill=True, by_number="BILL_CODE", local_number=True,
    ),
    dict(
        name="派件预报", menu="扫描管理/派件预报", call="FIND_DISPATCH_FORECAST_CENTER", basis="扫描日期",
        columns=(
            "BILL_CODE BL_SIGN_TEXT ORDER_TYPE SEND_DATE SCAN_DATE SIGN_DATE WAITNOTIFY_SEND "
            "WAITNOTIFY_SEND_STATUS BL_VIP_TEXT SCAN_SITE3 PACK_TYPE DISPATCH_MODE CLASS_TYPE PIECE_NUMBER "
            "BL_OVER_WEIGHT"
        ),
        constants=(
            ("PRINT_TYPE_VIEW", "62"),
            ("CODE_TYPE", "BILL_CODE"),
            ("searchDateType", "SCAN_DATE"),
            ("PRINT_TYPE_VIEW2", "客户联"),
            ("FORECAST", "1"),
            ("EXCLUDE_RETURNBILL", "2"),
            ("isViewLogo", "0"),
            ("encryption", "0"),
        ),
        bind=(("LOGIN_SITE_CODE", "loginSiteCode"),), span=("SEARCH_DATE_RANGE", "SCAN_DATE"),
        blank=(
            "searchOrderInput PRE_OR_NEXT_STATION_CODE SCAN_SITE_CODE ORDER_TYPE WAITNOTIFY_SEND "
            "WAITNOTIFY_SEND_STATUS BL_VIP freight_type"
        ),
        by_number="BILL_CODE", waybill=True,
    ),
    dict(
        name="发件清单", menu="扫描管理/发件清单", call="FIND_SCAN_SEND_LIST_NEW", basis="扫描日期",
        columns=(
            "BL_REGISTER_TEXT BL_SIGNS_MARKING_TEXT BILL_CODE TRANSFER_CODE LISTING_CODE REGISTER_SITE "
            "DISPATCH_UNDERLING_SITE DESTINATION SOON_PIECE_TYPE PRODUCT_TYPE PIECE_NUMBER SETTLEMENT_WEIGHT "
            "BILL_WEIGHT AVERAGE_SETTLEMENT_WEIGHT AVERAGE_BILL_WEIGHT VOLUME AVERAGE_VOLUME TOPAYMENT"
        ),
        constants=(
            ("searchOrderType", "BILL_CODE"),
            ("searchDateType", "SCAN_DATE"),
            ("BL_REGISTER", "0"),
            ("CLASS", "汽运"),
        ),
        bind=(("LOGIN_SITE_CODE", "loginSiteCode"),), span=("SEARCH_DATE_RANGE", "SCAN_DATE"),
        blank=(
            "searchOrderInput BL_MAIN_BILL BL_REPEAT BL_NOT_REPEAT SUM_PIC SCAN_MAN_CODE PRE_OR_NEXT_STATION_CODE "
            "R_BILLCODE BL_SUB_BILL SUM_W PRODUCT_CODE OPERATE_CODE SCAN_SITE_CODE LISTING_CODE BL_SIGNS_MARKING "
            "SUM_SUB_W"
        ),
        by_number="BILL_CODE", waybill=True,
    ),
    dict(
        name="分拣清单", menu="扫描管理/分拣清单", call="FIND_SCAN_OTHER_LIST_EXCEL", grid="datagridnew", basis="扫描日期（本站）",
        columns="PALLET_CODE SCAN_SITE SCAN_DATE NUMBER_OF_VOTES PIECE_NUMBER BILL_WEIGHT SETTLEMENT_WEIGHT",
        constants=(("searchOrderType", "BILL_CODE"), ("searchDateType", "SCAN_DATE")),
        bind=(("LOGIN_SITE_CODE", "loginSiteCode"), ("SCAN_SITE_CODE", "loginSiteCode")),
        span=("SEARCH_DATE_RANGE", "SCAN_DATE"), blank="searchOrderInput SCAN_MAN",
    ),
    dict(
        name="到件清单", menu="扫描管理/到件清单", call="FIND_SCAN_COME_LIST_NEW", basis="扫描日期",
        columns=(
            "BL_REGISTER_TEXT BILL_CODE TRANSFER_CODE LISTING_CODE REGISTER_SITE DISPATCH_UNDERLING_SITE "
            "DESTINATION SOON_PIECE_TYPE PRODUCT_TYPE BL_VIP_TEXT SCAN_SITE3 PIECE_NUMBER SETTLEMENT_WEIGHT "
            "BILL_WEIGHT AVERAGE_SETTLEMENT_WEIGHT AVERAGE_BILL_WEIGHT VOLUME"
        ),
        constants=(("searchOrderType", "BILL_CODE"), ("searchDateType", "SCAN_DATE"), ("BL_REGISTER", "0")),
        bind=(("LOGIN_SITE_CODE", "loginSiteCode"),), span=("SEARCH_DATE_RANGE", "SCAN_DATE"),
        blank=(
            "searchOrderInput BL_MAIN_BILL BL_REPEAT SUM_PIC SCAN_SITE_CODE PRE_OR_NEXT_STATION_CODE CLASS "
            "R_BILLCODE BL_SUB_BILL SUM_W SCAN_MAN_CODE OPERATE_CODE LISTING_CODE SUM_SUB_W PRODUCT_CODE BL_VIP"
        ),
        by_number="BILL_CODE", waybill=True,
    ),
    dict(
        name="留仓件清单", menu="扫描管理/留仓件清单", call="FIND_SCAN_LEAVE_LIST_NEW", basis="扫描日期",
        columns=(
            "BL_REGISTER_TEXT BILL_CODE TRANSFER_CODE SEND_SITE REGISTER_SITE DISPATCH_UNDERLING_SITE DESTINATION "
            "SOON_PIECE_TYPE PIECE_NUMBER DATA_FROM SETTLEMENT_WEIGHT BILL_WEIGHT AVERAGE_WEIGHT "
            "AVERAGE_BILL_WEIGHT TOPAYMENT GOODS_PAYMENT R_BILLCODE"
        ),
        constants=(("searchOrderType", "BILL_CODE"), ("searchDateType", "SCAN_DATE"), ("BL_REGISTER", "0")),
        bind=(("LOGIN_SITE_CODE", "loginSiteCode"),), span=("SEARCH_DATE_RANGE", "SCAN_DATE"),
        blank=(
            "searchOrderInput SUM_PIC SCAN_SITE_CODE CLASS R_BILLCODE BL_SUB_BILL SUM_W SCAN_MAN_CODE "
            "BL_MAIN_BILL BL_REPEAT SUM_SUB_W"
        ),
        by_number="BILL_CODE", waybill=True,
    ),
    dict(
        name="有发未到查询", menu="扫描管理/对比监控/有发未到查询", call="FIND_SCAN_SEND_NO_COME_LOGIN", basis="扫描日期（本站扫描，汽运）",
        columns=(
            "BILL_CODE_Z BILL_CODE OWNER_BAG_NO PACK_TYPE SCAN_TYPE SCAN_SITE SCAN_DATE REGISTER_DATE SEND_SITE "
            "PRE_OR_NEXT_STATION DESTINATION PIECE_NUMBER SETTLEMENT_WEIGHT CLASSTYPE GOODS_TYPE_TEXT"
        ),
        constants=(("searchOrderType", "BILL_CODE"), ("searchDateType", "SCAN_DATE"), ("FAST_TYPE", "汽运")),
        bind=(("PRE_OR_NEXT_STATION_CODE", "loginSiteCode"),), span=("SEARCH_DATE_RANGE", "SCAN_DATE"),
        blank=(
            "searchOrderInput SCAN_SITE_CODE GOODS_TYPE SEND_SITE_CODE CLASSTYPE DESTINATION_CODE BL_BILL_TYPE "
            "DIS_BILL"
        ),
        by_number="BILL_CODE", waybill=True,
    ),
    dict(
        name="有到未发查询", menu="扫描管理/对比监控/有到未发查询", call="FIND_SCAN_COME_NO_SEND", basis="扫描日期",
        columns=(
            "BILL_CODE_Z BILL_CODE OWNER_BAG_NO PACK_TYPE SCAN_TYPE SCAN_SITE SCAN_DATE REGISTER_DATE SEND_SITE "
            "DESTINATION PRE_OR_NEXT_STATION PIECE_NUMBER SETTLEMENT_WEIGHT CLASSTYPE GOODS_TYPE_TEXT"
        ),
        constants=(("searchOrderType", "BILL_CODE"), ("searchDateType", "SCAN_DATE")),
        bind=(("SCAN_SITE_CODE", "loginSiteCode"),), span=("SEARCH_DATE_RANGE", "SCAN_DATE"),
        blank=(
            "searchOrderInput GOODS_TYPE SEND_SITE_CODE PRE_OR_NEXT_STATION_CODE CLASSTYPE FAST_TYPE "
            "DESTINATION_CODE BL_BILL_TYPE DIS_BILL"
        ),
        by_number="BILL_CODE", waybill=True, local_number=True,
    ),
    dict(
        name="应到件查询", menu="扫描管理/对比监控/应到件查询", call="FIND_SHOULD_COME_TOTAL", basis="扫描日期",
        columns="AREA_NAME SCAN_SITE BILL_COUNT PIECE WEIGHT",
        constants=(("searchOrderType", "BILL_CODE"), ("searchDateType", "SCAN_DATE")),
        bind=(("COME_SITE_CODE", "loginSiteCode"), ("LOGIN_SITE_CODE", "loginSiteCode")),
        span=("SEARCH_DATE_RANGE", "SCAN_DATE"),
        blank=(
            "searchOrderInput BL_SAME BL_BILL_TYPE SENT_SITE_CODE GOODS_TYPE SEND_SITE_CODE FAST_TYPE "
            "DESTINATION_CODE"
        ),
    ),
    dict(
        name="货物库存查询", menu="扫描管理/货物库存查询", call="FIND_BILL_ROUTE_STOCK_TATOL", basis="登记日期",
        columns=(
            "MAIN_BILL_CODE PRODUCT_TYPE SCAN_SITE PIECE_NUMBER INVENTORY_STATUS STOCK_HOURS STATUS_1_COUNT "
            "BILL_WEIGHT SETTLEMENT_WEIGHT VOLUME PACK_TYPE PRE_STATION NEXT_STATION REGISTER_SITE SEND_SITE "
            "SEND_CENTER DESTINATION"
        ),
        constants=(
            ("CENTER_TYPE", "1"),
            ("searchDateType", "REGISTER_DATE"),
            ("INVENTORY_STATUS", "在库"),
            ("CENTER_TYPE1", "1"),
        ),
        bind=(("SCAN_SITE_CODE", "loginSiteCode"),), span=("SEARCH_DATE_RANGE", "REGISTER_DATE"),
        blank="BL_STOCK MAIN_BILL_CODE STOCK_HOURS",
    ),
    dict(
        name="发车清单查询", menu="扫描管理/发车清单查询", call="FIND_SCAN_LOAD_OUT_SEND", basis="扫描日期",
        columns=(
            "LOAD_OUT_CODE SCAN_SITE SCAN_DATE PRE_OR_NEXT_STATION STATUS BILL_COUNT PIECE_NUMBER WEIGHT VOLUME "
            "REGISTER_SITE REGISTER_DATE LOAD_TYPE LOAD_WAY CLASS DEPARTURE_TIME ARRIVE_TIME"
        ),
        constants=(("CODE_TYPE", "LOAD_OUT_CODE"),), span=("SCAN_DATE",),
        blank="searchOrderInput STATUS SCAN_SITE_CODE PRE_OR_NEXT_STATION_CODE SITE_TYPE",
    ),
    dict(
        name="卸车清单查询", menu="扫描管理/卸车清单查询", call="FIND_SCAN_LOAD_OUT_SEND_TWO", basis="扫描日期",
        columns=(
            "LOAD_OUT_CODE SCAN_SITE SCAN_DATE PRE_OR_NEXT_STATION STATUS BILL_COUNT PIECE_NUMBER WEIGHT VOLUME "
            "REGISTER_SITE REGISTER_DATE LOAD_TYPE LOAD_WAY CLASS DEPARTURE_TIME ARRIVE_TIME"
        ),
        constants=(("CODE_TYPE", "LOAD_OUT_CODE"),), span=("SCAN_DATE",),
        blank="searchOrderInput STATUS SCAN_SITE_CODE PRE_OR_NEXT_STATION_CODE SITE_TYPE",
    ),
    dict(
        name="交接班次管理", menu="扫描管理/交接班次管理", call="FIND_TAB_SHIFT_HANDOVER",
        columns=(
            "SITE_FB_NAME SITE_NAME HANDOVER_TYPE DELIVER_ARR_PORT_TIME_TEXT RECEIVE_ARR_PORT_TIME_TEXT "
            "RECEIVE_LEAVE_PORT_TIME_TEXT STATUS_TEXT SITE_TYPE SHIFT_NO_TEXT CREATE_DATE"
        ),
        constants=(("STATUS", "0"), ("BL_BAOHANXIAJI", "1")), bind=(("SITE_CODE_ALL", "loginSiteCode"),),
        blank="CENTER_CODE L2_SITE_CODE L1_SITE_CODE SITE_CODE SITE_FB_CODE HANDOVER_TYPE",
    ),
    dict(
        name="交接任务管理", menu="扫描管理/交接任务管理", call="FIND_TAB_SHIFT_HANDOVER_TASK", basis="交接日期",
        columns=(
            "TASK_STATUS_TEXT CHECK_RESULT SITE_NAME SITE_FB_NAME HANDOVER_TYPE PLAN_ARRIVAL_TIME "
            "ACTUAL_ARRIVAL_TIME SHIFT_NAME SITE_TYPE HANDOVER_TASK_NO LOADING_TASK_NO CREATE_TIME"
        ),
        bind=(("L1_SITE_CODE", "loginSiteCode"),), span=("PLAN_ARRIVAL_TIME",),
        blank=(
            "L2_SITE_CODE SITE_CODE SITE_FB_CODE HANDOVER_TYPE TASK_STATUS_TEXT CHECK_RESULT HANDOVER_TASK_NO "
            "LOADING_TASK_NO SHIFT_TYPE CHECKER_TYPE"
        ),
    ),
    dict(
        name="装车任务管理", menu="扫描管理/装车任务管理", call="FIND_TAB_LOADING_TASK", basis="创建时间",
        columns=(
            "TASK_STATUS_TEXT LOADING_FB_SITE_NAME RECEIVE_SITE_NAME LOADING_QTY_TEXT TICKET_QTY_TEXT "
            "LOADING_VOLUME_TEXT ACTUAL_WEIGHT_TEXT PLATFORM_NO VEHICLE_TYPE LOAD_OUT_CODE HANDOVER_TASK_NO "
            "CREATE_TIME FIRST_SCAN_TIME_TEXT LAST_SCAN_TIME_TEXT PLAN_DEPARTURE_TIME"
        ),
        constants=(("FIRST_SCAN_TIME", "{}"), ("TYPE", "1")), bind=(("LOADING_FB_SITE_CODE", "loginSiteCode"),),
        span=("CREATE_TIME",), blank="RECEIVE_SITE_CODE LOAD_OUT_CODE HANDOVER_TASK_NO TASK_STATUS",
    ),
    dict(
        name="卸车任务管理", menu="扫描管理/卸车任务管理", call="FIND_TAB_LOADING_TASK", basis="创建时间",
        columns=(
            "TASK_STATUS_TEXT LOADING_FB_SITE_NAME RECEIVE_SITE_NAME LOADING_QTY_TEXT TICKET_QTY_TEXT "
            "LOADING_VOLUME_TEXT ACTUAL_WEIGHT_TEXT PLATFORM_NO VEHICLE_TYPE LOAD_OUT_CODE HANDOVER_TASK_NO "
            "CREATE_TIME FIRST_SCAN_TIME_TEXT LAST_SCAN_TIME_TEXT"
        ),
        constants=(("FIRST_SCAN_TIME", "{}"), ("TYPE", "2")), bind=(("LOADING_FB_SITE_CODE", "loginSiteCode"),),
        span=("CREATE_TIME",), blank="RECEIVE_SITE_CODE LOAD_OUT_CODE HANDOVER_TASK_NO TASK_STATUS",
    ),
    dict(
        name="签收查询", menu="签收管理/签收查询", call="FIND_SIGNED_TOTAL_PARAENT", grid="datagridP", basis="签收日期",
        columns="AREA_NAME SIGN_SITE TOTAL_NUM",
        constants=(("searchOrderType", "BILL_CODE"), ("searchDateType", "SIGN_DATE")),
        bind=(("RECORD_SITE_CODE", "loginSiteCode"), ("LOGIN_SITE_CODE", "loginSiteCode")),
        span=("SEARCH_DATE_RANGE", "SIGN_DATE"),
        blank=(
            "searchOrderInput PAYMENT_TYPE BL_DISP_SIGN AREA_NAME DISPATCH_NAME_CODE BL_REPLACE STATE_NAME "
            "EXCEPTION_TYPE"
        ),
    ),
    dict(
        name="是否签收查询", menu="签收管理/是否签收查询", call="FIND_SEND_SIGN_RATE_TOTAL", basis="扫描日期",
        columns="AREA_NAME SCAN_SITE SIGN_NUM NOT_SIGN_NUM COUNT_NUM SIGN_RATE",
        constants=(("searchDateType", "SCAN_DATE"), ("SCAN_TYPE", "发件")),
        bind=(("SCAN_SITE_CODE", "loginSiteCode"), ("LOGIN_SITE_CODE", "loginSiteCode")),
        span=("SEARCH_DATE_RANGE", "SCAN_DATE"),
        blank=(
            "PRE_OR_NEXT_STATION_CODE SCAN_MAN_CODE AREA_NAME_SEND AREA_NAME_DISP SEND_CENTER_CODE "
            "DISP_CENTER_CODE BL_DISP_SIGN"
        ),
    ),
    dict(
        name="工单查询", menu="客服管理/工单管理/工单查询", call="FIND_TAB_WORK_ORDER_REGISTER", grid="regDatagrid",
        basis="登记日期",
        columns=(
            "IS_DEL_TEXT BILL_CODE URGENCY_LEVEL WORK_ORDER_CODE WORK_TYPE WORK_NAME URGE_COUNT ADD_COUNT "
            "ADD_VIEW_STATUS_TEXT PRODUCT_TYPE DESTINATION TIME_LIMIT_FOR_SIGNING BL_VIP_TEXT SCAN_SITE3 "
            "PLATFORM_STATUS"
        ),
        constants=(
            ("CODE_TYPE", "BILL_CODE"),
            ("searchDateType", "REGISTER_DATE"),
            ("IS_DEL", "0"),
            ("ORDER_BY_CREATE_DATE", "ORDER_BY_DATE"),
            ("DJF", "1"),
        ),
        span=("REGISTER_DATE",),
        blank=(
            "searchOrderInput1 WORK_TYPE SUPERIOR_SITE_CODE REGISTER_SITE WORK_STATE BL_RESPONSE_OVERTIME "
            "WORK_NAME IS_SOLVE COMPLAINT_PHONE RESPONSIBLE_PARTY COST_TYPE BL_OVER_OVERTIME URGE_COUNT BL_VIP"
        ),
    ),
    dict(
        name="工单接收方查询-工单裁定申诉", menu="客服管理/工单管理/工单接收方查询-工单裁定申诉", call="FIND_TAB_WORK_ORDER_VERDICT",
        basis="完结时间",
        columns=(
            "BILL_CODE WORK_ORDER_CODE WORK_TYPE WORK_NAME URGE_COUNT BL_VIP_TEXT SCAN_SITE3 WORK_VERDICT_STATE "
            "VERDICT_DATE VERDICT_SITE VERDICT_COMP_SITE VERDICT_COMP_AMOUNT VERDICT_DEDUCT_SITE1 "
            "VERDICT_DEDUCT_AMOUNT1 VERDICT_DEDUCT_SITE2 VERDICT_DEDUCT_AMOUNT2"
        ),
        constants=(
            ("CODE_TYPE", "BILL_CODE"),
            ("searchDateType", "OVER_TIME"),
            ("ORDER_BY_CREATE_DATE", "ORDER_BY_DATE"),
            ("ZRF", "1"),
            ("IS_DEL1", "1"),
        ),
        bind=(("RESPONSIBLE_PARTY", "loginSiteName"),), span=("SEARCH_DATE_RANGE", "OVER_TIME"),
        blank="searchOrderInput", by_number="BILL_CODE", waybill=True,
    ),
    dict(
        name="公告查询", menu="客服管理/公告查询", call="FIND_TAB_NOTICE_NOT_SEE", grid="notSeeDatagrid",
        columns="SEND_SITE NOTICE_DATETIME BL_MUST_SEE BL_MUST_REPLY",
    ),
    dict(
        name="无头件认领", menu="客服管理/无头件认领", call="FIND_TAB_NOBILL", basis="申报日期",
        columns=(
            "BILL_NUMBER OLD_BILL_CODE DECLARE_SITE DECLARE_DATE DIRECTION ANASTIGMATIC BL_CLAIM_NAME CLAIM_DATE "
            "NEW_BILL_CODE CLAIM_SITE"
        ),
        constants=(("searchDateType", "DECLARE_DATE"), ("BL_CLAIM", "0")), span=("DECLARE_DATE",),
        blank="DECLARE_SITE_CODE BILL_NUMBER",
    ),
    dict(
        name="无头件认领确认", menu="客服管理/无头件认领确认", call="FIND_TAB_NOBILL_CENTER", basis="申报日期",
        columns=(
            "BILL_NUMBER OLD_BILL_CODE DECLARE_SITE DECLARE_DATE DIRECTION ANASTIGMATIC BL_CENTER_CONFIRM_NAME "
            "BL_CLAIM_NAME NEW_BILL_CODE CENTER_CONFIRM_SITE CENTER_CONFIRM_TIME"
        ),
        constants=(
            ("searchOrderType", "BILL_NUMBER"),
            ("searchDateType", "DECLARE_DATE"),
            ("BL_CLAIM", "1"),
            ("ORDER_BY_CREATE_DATE", "ORDER_BY_CREATE_DATE"),
        ),
        span=("DECLARE_DATE",), blank="searchOrderInput",
    ),
    dict(
        name="客服记录查询", menu="客服管理/客服记录查询", call="FIND_TAB_SERVICE_LOG_PAGE", basis="登记日期（本站登记）",
        columns=(
            "BILL_CODE BILL_SEND_SITE BILL_DISPATCH_SITE REGISTER_DATE REGISTER_SITE ACCEPTANCE_SOURCE "
            "ACCEPTANCE_CANAL SEND_SUPERIOR_SITE_CODE RESP_SUPERIOR_SITE_CODE BL_OVER DEAL_RESULT DEAL_DATE"
        ),
        constants=(
            ("CODE_TYPE", "BILL_CODE"),
            ("searchDateType", "REGISTER_DATE"),
            ("ACCEPTANCE_SOURCE", "网点"),
            ("ORDER_BY_CREATE_DATE", "ORDER_BY_DATE"),
        ),
        span=("SEARCH_DATE_RANGE", "REGISTER_DATE"), bind=(("REGISTER_SITE_CODE", "loginSiteCode"),),
        blank=(
            "searchOrderInput BL_OVER DEAL_RESULT SEND_SUPERIOR_SITE_CODE RESP_SITE_CODE ACCEPTANCE_NAME "
            "SEND_SITE_CODE SEND_SITE PHONE_CODE RESP_SUPERIOR_SITE_CODE REGISTER_MAN_CODE ACCEPTANCE_TYPE"
        ),
    ),
    dict(
        name="登记问题件查询", menu="问题件管理/登记问题件查询", call="FIND_PROBLEM_REGISTER_LIST", basis="登记日期",
        columns=(
            "BILL_CODE SEND_SITE REVERSION_DATE TYPE OWNER_PROBELM_TYPE REGISTER_SITE REGISTER_SAVE_DATE "
            "BL_CHECKOK_STR BL_SEE_STR BL_SIGN_STR SEND_SITE2 DESTINATION"
        ),
        constants=(("searchBillType", "BILL_CODE"), ("searchDateType", "REGISTER_DATE"), ("BL_REPLY", "0")),
        bind=(("LOGIN_SITE_CODE", "loginSiteCode"), ("REGISTER_SITE_CODE", "loginSiteCode"),
              ("REGISTER_SITE", "loginSiteName")),
        span=("SEARCH_DATE_RANGE", "REGISTER_DATE"),
        blank="searchOrderInput BL_RETURN SEND_SITE_CODE SEND_SITE REGISTER_MAN_CODE",
        by_number="BILL_CODE", waybill=True,
    ),
    dict(
        name="收到问题件查询", menu="问题件管理/收到问题件查询", call="FIND_PROBLEM_REC_LIST", basis="登记日期",
        columns=(
            "BILL_CODE SEND_SITE SEND_OWNER_RANGE IS_TONGYI_TEXT REVERSION_DATE TYPE OWNER_PROBELM_TYPE "
            "REGISTER_SITE REGISTER_DATE BL_SEE_STR BL_CHECKOK_STR SEND_SITE2"
        ),
        constants=(("searchBillType", "BILL_CODE"), ("searchDateType", "REGISTER_DATE")),
        bind=(("SEND_SITE_CODE", "loginSiteCode"), ("SEND_SITE", "loginSiteName")),
        span=("SEARCH_DATE_RANGE", "REGISTER_DATE"),
        blank="searchOrderInput BL_RETURN REGISTER_SITE_CODE REGISTER_SITE IS_REPLY BL_CHECKOK",
        by_number="BILL_CODE", waybill=True,
    ),
    dict(
        name="中心问题件查询", menu="问题件管理/中心问题件查询", call="FIND_PROBLEM_CENTRE_LIST", basis="登记日期",
        columns=(
            "BILL_CODE SEND_SITE REVERSION_DATE TYPE OWNER_PROBELM_TYPE REGISTER_SITE REGISTER_DATE BL_SIGN_STR "
            "BL_CHECKOK_STR BL_SEE_STR SIGN_DATE SEND_SUPERIOR_SITE SEND_SITE2"
        ),
        constants=(("searchBillType", "BILL_CODE"), ("searchDateType", "REGISTER_DATE")),
        span=("SEARCH_DATE_RANGE", "REGISTER_DATE"),
        blank=(
            "searchOrderInput BL_RETURN REGISTER_SITE_CODE REGISTER_SITE SEND_SITE_CODE SEND_SITE PROBLEM_CAUSE "
            "TYPE SUPERIOR_SITE_CODE SEND_SUPERIOR_SITE_CODE OWNER_PROBELM_TYPE"
        ),
        by_number="BILL_CODE", waybill=True,
    ),
    dict(
        name="投诉方登记", menu="投诉管理/投诉方登记", call="FIND_TAB_EXCEPTION_REGISTER_CS", basis="投诉日期",
        columns=(
            "BILL_CODE SEND_DATE_BILL STATUS OP_AUDIT_STATUS_TEXT IS_OVERTIME_RED1 APPEAL_STATUS ARBITRATE_STATUS "
            "EXCEPTION_DATE PRODUCT_TYPE APPEAL_TYPE EXCEPTION_TYPE_DATA_FROM EXCEPTION_SITE CATEGORY"
        ),
        constants=(("CODE_TYPE", "BILL_CODE"), ("searchDateType", "EXCEPTION_DATE")),
        bind=(("LOGIN_SITE_CODE", "loginSiteCode"),), span=("SEARCH_DATE_RANGE", "EXCEPTION_DATE"),
        blank="searchOrderInput", by_number="BILL_CODE", waybill=True,
    ),
    dict(
        name="被投诉方查询", menu="投诉管理/被投诉方查询", call="FIND_TAB_EXCEPTION_SIDE", basis="投诉日期",
        columns=(
            "BILL_CODE SEND_DATE_BILL STATUS APPEAL_STATUS ARBITRATE_STATUS EXCEPTION_DATE PRODUCT_TYPE "
            "APPEAL_TYPE EXCEPTION_TYPE_DATA_FROM EXCEPTION_SITE CATEGORY EXCEPTION_TYPE EXCEPTION_DEPT_SIDE "
            "EXCEPTIONSITE_SIDE"
        ),
        constants=(("CODE_TYPE", "BILL_CODE"), ("searchDateType", "EXCEPTION_DATE")),
        bind=(("LOGIN_SITE_CODE", "loginSiteCode"), ("CURRENT_LOGIN_SITE", "loginSiteCode")),
        span=("SEARCH_DATE_RANGE", "EXCEPTION_DATE"),
        blank=(
            "searchOrderInput SUPERIOR_SITE_CODE EXCEPTION_TYPE ARBITRATE_STATUS CATEGORY "
            "EXCEPTION_DEPT_SIDE_CODE EXCEPTIONSITE_SIDE_CODE STATUS APPEAL_STATUS APPEAL_TYPE BL_SETTLEMENT"
        ),
        by_number="BILL_CODE", waybill=True,
    ),
    dict(
        name="申诉登记", menu="投诉管理/申诉登记", call="FIND_TAB_EXCEPTION_APPEAL", basis="登记日期",
        columns=(
            "BILL_CODE PRODUCT_TYPE APPEAL_TYPE APPEAL_TYPE_LB APPEAL_SITE PROCESS_TYPE CLAIM_AMOUNT "
            "REGISTER_DATE COMPLAINT_STATUS REFUND_SIDE REFUND_AMOUNT DEDUCTION_SIDE DEDUCTION_AMOUNT"
        ),
        constants=(("searchOrderType", "BILL_CODE"), ("searchDateType", "REGISTER_DATE")),
        bind=(("LOGIN_SITE_CODE", "loginSiteCode"),), span=("SEARCH_DATE_RANGE", "REGISTER_DATE"),
        blank="searchOrderInput", by_number="BILL_CODE", waybill=True,
    ),
    dict(
        name="回单查询", menu="回单管理/回单查询", call="FIND_TAB_RETURNBILL", basis="登记日期（本站寄出或派送）",
        columns=(
            "BILL_CODE R_BILLCODE SEND_DATE RECORD_DATE SEND_SITE SEND_CENTER DISPATCH_SITE SUPERIOR_SITE STATE "
            "BL_PROBLEM_FLAG"
        ),
        constants=(("searchBillType", "BILL_CODE"), ("searchDateType", "REGISTER_DATE")),
        bind=(("LOGIN_SITE_CODE", "loginSiteCode"),), span=("SEARCH_DATE_RANGE", "REGISTER_DATE"),
        blank="searchOrderInput SEND_SITE_CODE DISPATCH_SITE_CODE STATE CENTER_NAME_CODE",
        by_number="BILL_CODE", waybill=True,
    ),
    dict(
        name="中心回单查询", menu="回单管理/中心回单查询", call="FIND_TAB_RETURNBILL_CENTER_SUM", basis="登记日期",
        columns="SEND_SITE STATE COUNT_NUM",
        constants=(("searchDateType", "REGISTER_DATE"), ("ORDER_BY_CREATE_DATE", "ORDER_BY_CREATE_DATE")),
        span=("SEARCH_DATE_RANGE", "REGISTER_DATE"), blank="SEND_SITE_CODE DISPATCH_SITE_CODE STATE",
    ),
    dict(
        name="寄方回单跟踪", menu="回单管理/寄方回单跟踪", call="FIND_SEND_RETURN_PROCESS", basis="寄件日期",
        columns=(
            "BILL_CODE R_BILLCODE RH_BILL_CODE RETURNBILL_STATUS REGISTER_SITE SEND_SITE SEND_DATE DESTINATION "
            "SIGN_DATE AUDIT_TIME RH_SEND_DATE RH_SIGN_DATE"
        ),
        constants=(("CODE_TYPE", "R_BILLCODE"), ("searchDateType", "SEND_DATE")),
        bind=(("LOGIN_SITE_CODE", "loginSiteCode"),), span=("SEARCH_DATE_RANGE", "SEND_DATE"),
        blank="searchOrderInput DESTINATION_CODE RETURNBILL_STATUS",
    ),
    dict(
        name="派方回单处理", menu="回单管理/派方回单处理", call="FIND_DISP_RETURN_PROCESS", basis="寄件日期",
        columns=(
            "BILL_CODE R_BILLCODE RH_BILL_CODE RETURNBILL_STATUS REGISTER_SITE SEND_SITE SEND_DATE DESTINATION "
            "SIGN_DATE RH_SEND_DATE RH_SIGN_DATE"
        ),
        constants=(("CODE_TYPE", "R_BILLCODE"), ("searchDateType", "SEND_DATE")),
        bind=(("LOGIN_SITE_CODE", "loginSiteCode"),), span=("SEARCH_DATE_RANGE", "SEND_DATE"),
        blank="searchOrderInput SEND_SITE_CODE RETURNBILL_STATUS",
    ),
    dict(
        name="异常报备审核查询", menu="申报管理/异常申报/异常报备审核查询", call="FIND_TAB_EXCEPTION_REPORT_AUDIT", basis="登记日期",
        columns=(
            "ATTRIBUTION_TYPE REPORT_TYPE FILINGS_NO EXCEPTION_TYPE REGISTER_SITE REGISTER_DATE BL_AUDIT "
            "AUDIT_SITE AUDIT_DATE AUDIT_RESULT"
        ),
        constants=(("searchDateType", "REGISTER_DATE"), ("BL_AUDIT", "1")),
        span=("SEARCH_DATE_RANGE", "REGISTER_DATE"),
        blank="REGISTER_SITE_CODE ATTRIBUTION_TYPE REPORT_TYPE EXCEPTION_TYPE EXCEPTION_CAUSE",
    ),
    dict(
        name="异常报备登记查询", menu="申报管理/异常申报/异常报备登记查询", call="FIND_TAB_EXCEPTION_REPORT", basis="登记日期",
        columns=(
            "ATTRIBUTION_TYPE REPORT_TYPE FILINGS_NO EXCEPTION_TYPE REGISTER_SITE REGISTER_DATE BL_AUDIT "
            "AUDIT_SITE AUDIT_DATE AUDIT_RESULT"
        ),
        constants=(("searchDateType", "REGISTER_DATE"),), bind=(("REGISTER_MAN", "loginUserName"),),
        span=("SEARCH_DATE_RANGE", "REGISTER_DATE"),
        blank="REGISTER_SITE_CODE ATTRIBUTION_TYPE REPORT_TYPE EXCEPTION_TYPE EXCEPTION_CAUSE BL_AUDIT",
    ),
    dict(
        name="车辆信息查询", menu="运营管理/车辆信息查询", call="FIND_TAB_VEHICLE_CAR", size=500,
        columns="CAR_TYPE CAR_ATTR CAR_STATUS NUCLEAR_LOAD REGISTER_SITE REGISTER_DATE MODIFY_SITE MODIFY_DATE",
        blank="CAR_NO CAR_TYPE CONTACT_NUMBER",
    ),
    dict(
        name="分拨货量统计", menu="报表统计/分拨货量统计", call="FIND_CENTER_CARGO_VOLUME_SUM2", basis="扫描日期",
        columns=(
            "SITE_NAME CENTER_LEVEL TRANSFER__WEIGHT TRANSFER_BILL_WEIGHT SEND_SETTLEMENT_WEIGHT SEND_BILL_WEIGHT "
            "SEND_MC DISP_SETTLEMENT_WEIGHT DISP_BILL_WEIGHT DISP_MC"
        ),
        constants=(("searchDateType", "SCAN_DATE"),), bind=(("LOGIN_SITE_CODE", "loginSiteCode"),),
        span=("SEARCH_DATE_RANGE", "SCAN_DATE"), max_days=1,
    ),
    dict(
        name="分拨货量分布表", menu="报表统计/分拨货量分布表", call="FIND_CENTER_CARGO_VOLUME_DISTRIBUTION", basis="寄件日期",
        columns=(
            "PROVINCE SEND_CENTER SEND_AREA_NAME PROVINCES DESTINATION_CENTER DISP_AREA_NAME SETTLEMENT_WEIGHT PS "
            "PIECE_NUMBER A1 A2 A3 A4 A5 A6 A7"
        ),
        constants=(("searchDateType", "SEND_DATE"),),
        bind=(("LOGIN_SITE_CODE", "loginSiteCode"), ("DISP_OR_AREA_NAME", "loginSiteCode")),
        span=("SEARCH_DATE_RANGE", "SEND_DATE"),
        blank="SEND_CENTER_CODE DESTINATION_CENTER_CODE SEND_AREA_NAME DISP_AREA_NAME",
    ),
    dict(
        name="客户资料", menu="基础资料/客户资料", call="FIND_TAB_CUSTOMER",
        columns=(
            "CUSTOMER_OWNER_SITE CUSTOMER_BALANCE_MODE COUNTRY PROVINCE CITY COUNTY TOWN BL_OPEN_NAME "
            "ACCOUNT_TYPE_TEXT CREATE_DATE MODIFY_DATE"
        ),
        blank="CUSTOMER_CODE CUSTOMER_NAME CUSTOMER_OWNER_SITE BL_OPEN BL_SMS SALESMEN CUSTOMER_PHONE1",
    ),
    dict(
        name="寄件客户管理", menu="基础资料/寄件客户管理", call="FIND_CUSTOMER_SEND_LIST",
        columns=(
            "OWNER_SITE SUPERIOR_SITE SUPERIOR_FINANCE_CENTER IS_VIP_CLIENT_TEXT SEND_COUNTRY SEND_PROVINCE "
            "SEND_CITY SEND_COUNTY SEND_TOWN REGISTER_DATE MODIFY_DATE"
        ),
        constants=(("IS_DELETE", "0"),), blank="OWNER_SITE_CODE SEND_MAN SEND_MAN_COMPANY SEND_MAN_PHONE",
    ),
    dict(
        name="收件客户管理", menu="基础资料/收件客户管理", call="FIND_CUSTOMER_DISP_LIST", size=100,
        columns=(
            "OWNER_SITE SUPERIOR_SITE SUPERIOR_FINANCE_CENTER ACCEPT_COUNTRY ACCEPT_PROVINCE ACCEPT_CITY "
            "ACCEPT_COUNTY ACCEPT_TOWN REGISTER_DATE MODIFY_DATE"
        ),
        bind=(("LOGIN_SITE_CODE", "loginSiteCode"), ("OWNER_SITE_CODE", "loginSiteCode")),
        blank="ACCEPT_MAN ACCEPT_MAN_COMPANY ACCEPT_MAN_PHONE",
    ),
    dict(
        name="派送区域查询", menu="基础资料/派送区域查询", call="FIND_ALL_TAB_SITE_PAGE",
        columns=(
            "SITE_CODE SITE_NAME SUPERIOR_FINANCE_CENTER SUPERIOR_SITE SITE_ATTRIBUTE AREA_NAME PROVINCE CITY "
            "COUNTY BL_NOT_SST BL_ALLOW_AGENT_MONEY GOODS_PAYMENT_LIMITED BL_ALLOW_TOPAYMENT TOPAYMENT_LIMITED"
        ),
        constants=(("BL_NOT_SST", "0"),),
        bind=(("SITE_CODE", "loginSiteCode"), ("LOGIN_SITE_CODE", "loginSiteCode")),
        blank="PROVINCE CITY COUNTY COUNTY_NAME DISPATCH_RANGE NOT_DISPATCH_RANGE SUPERIOR_SITE_CODE",
    ),
    dict(
        name="代收额度管理", menu="基础资料/代收额度管理", call="FIND_TAB_INVOICING_ACCOUNT_PAGE",
        columns=(
            "CENTER_NAME SITE_NAME TYPE SEND_INVOICING DISP_INVOICING ACTUAL_DISP_INVOICING EARNEST_MONEY "
            "BL_OPEN_TEXT START_DATE MODIFY_DATE INVOICING_SOURCE"
        ),
        blank="CENTER_NAME_CODE SITE_NAME_CODE BL_OPEN",
    ),
    dict(
        name="网点收干线费", menu="报价设置/网点报价维护/网点收干线费", call="FIND_TAB_QUOTE_PRICE_SGX_WD",
        columns=(
            "QUOTE_NAME FEE_TYPE USE_SITE USE_SITE_CODE GOODS_TYPE OTHER_TYPE1 SEND_AREA_NAME DISP_AREA_NAME "
            "WEIGHT_TYPE SOON_PIECE_TYPE LEAST_PRICE PRICE_TYPE BL_STARTUP START_DATE END_DATE"
        ),
        blank="QUOTE_NAME USE_DATE BL_STARTUP SEND_SITE_CODE DISP_SITE_CODE USE_SITE_CODE_NEW",
    ),
    dict(
        name="客户审核", menu="平台电子面单/客户审核", call="FIND_TAB_CN_CUSTOMER_CHECK", basis="创建日期",
        columns=(
            "AREA OPERATION CITY_DEPT REGION SITE_NAME SITE_CODE CREATE_DATE IS_CANCEL CHECK_STATUS CHECK_RESULT "
            "COOPERATE CANCEL_TYPE"
        ),
        constants=(("CHECK_DATE", "{}"),), bind=(("SITE_NAME", "loginSiteName"),), span=("CREATE_DATE",),
    ),
    dict(
        name="平台取号详情", menu="平台电子面单/平台取号详情", call="FIND_TAB_CN_GET_BIL_CODE_DETAIL", basis="创建日期",
        columns="SITE_NAME SITE_CODE SERIAL_CODE BILL_CODE ORDER_CODE CREATE_DATE STATUS IS_RECYCLE",
        bind=(("SITE_NAME", "loginSiteName"),), span=("CREATE_DATE",), blank="BILL_CODE CUSTOMER_FROM",
    ),
    dict(
        name="客户面单库存", menu="平台电子面单/客户面单库存", call="FIND_TAB_CN_CUSTOMER_STOCK",
        columns="SITE_NAME SITE_CODE USABLE_STOCK TOTAL_STOCK", bind=(("SITE_NAME", "loginSiteName"),),
        blank="CUSTOMER_FROM CUSTOMER_NAME BUSINESS_NAME",
    ),
    dict(
        name="订单推送查询", menu="运单管理/订单推送查询", call="FIND_TAB_BILL_PUSH_SJA", basis="推送时间",
        columns=(
            "PUSH_STATUS_NAME BILL_CODE PUSH_TIME ORDER_CHANNEL_NAME PUSH_NUM ORDER_NO BILL_DEPT_NAME "
            "DISC_DEPT_NAME SHIPPER_X_LONG SHIPPER_Y_LATI CONSIGNEE_X_LONG CONSIGNEE_Y_LATI ITEM_DESC ITEM_QTY"
        ),
        constants=(("CODE_TYPE", "BILL_CODE"), ("searchDateType", "PUSH_TIME")),
        bind=(("PREPARE_SITE_CODE", "loginSiteCode"),), span=("SEARCH_DATE_RANGE", "PUSH_TIME"),
        blank=(
            "searchOrderInput SEND_SITE_CODE DISPATCH_SITE_CODE SEND_MAN ACCEPT_MAN CUSTOMER_CODE ACCEPT_PROVINCE "
            "PUSH_STATUS SEND_PROVINCE ORDER_CHANNEL"
        ),
        by_number="BILL_CODE", waybill=True,
    ),
    dict(
        name="网点代取件业务", menu="运单管理/网点代取件业务", call="FIND_TAB_UNITE_ORDERS_DQJ", basis="创建日期",
        columns=(
            "BILL_CODE STATUS ORDER_SITE TOTAL_PICKUP PICKUP_FEE ERRAND_FEE PICKUP_DISTANCE_FEE PREPARE_SITE "
            "SEND_SITE SEND_PROV SEND_CITY SEND_COUNTY DESTINATION DISPATCH_SITE PROV CITY COUNTY"
        ),
        constants=(("CODE_TYPE", "ORDER_BILL"), ("searchDateType", "CREATE_DATE"), ("PRINT_TYPE_VIEW2", "客户联")),
        bind=(("LOGIN_SITE_CODE", "loginSiteCode"),), span=("SEARCH_DATE_RANGE", "CREATE_DATE"),
        blank=(
            "searchOrderInput STATUS SEND_SITE_CODE ORDER_SITE_CODE PREPARE_SITE_CODE DESTINATION_CODE "
            "DISPATCH_SITE_CODE"
        ),
    ),
    dict(
        name="订单管理", menu="运单管理/订单管理", call="FIND_TAB_UNITE_ORDERS", basis="创建日期",
        columns=(
            "CREATE_DATE BILL_CODE ORDER_TYPE STATUS PREPARE_SITE ORDER_SITE PREPARE_DEADLINE_DATE "
            "COLLECTING_DEADLINE_DATE MEMBER_TYPE TOTAL_PICKUP SERVE_FEE INSURANCE_VALUE BL_UPSTAIRS BL_ELVATOR"
        ),
        constants=(("CODE_TYPE", "ORDER_BILL"), ("searchDateType", "CREATE_DATE")),
        bind=(("LOGIN_SITE_CODE", "loginSiteCode"),), span=("SEARCH_DATE_RANGE", "CREATE_DATE"),
        blank=(
            "queryOrderType searchOrderInput BL_SIGN CUSTOMER_CODE SEND_SITE_CODE PAYMENT_TYPE DISPATCH_SITE_CODE "
            "CLASS_TYPE STATUS DISPATCH_MODE ORDER_TYPE"
        ),
    ),
    dict(
        name="延迟扣款申请", menu="运单管理/延迟扣款管理/延迟扣款申请", call="FIND_TAB_BILL_EXTENSION_PAGE", grid="Datagrid",
        basis="创建时间",
        columns=(
            "BILL_CODE DELAY_DATE DELAY_DAYS DELAY_TYPE APPLY_SITE APPLICATION_STATUS_TEXT APPLICATION_TIME "
            "REVIEW_SITE REVIEW_STATUS_TEXT REVIEW_TIME"
        ),
        constants=(("searchOrderType", "BILL_CODE"), ("DATE_TYPE", "CREATE_TIME")),
        bind=(("LOGIN_SITE_CODE", "loginSiteCode"),), span=("DATE", "CREATE_TIME"), blank="searchOrderInput",
        by_number="BILL_CODE", waybill=True,
    ),
    dict(
        name="延迟扣款确认", menu="运单管理/延迟扣款管理/延迟扣款确认", call="FIND_TAB_BILL_EXTENSION_CONFIRM", grid="Datagrid",
        basis="创建时间",
        columns=(
            "BILL_CODE DELAY_DATE DELAY_DAYS DELAY_TYPE APPLY_SITE APPLICATION_STATUS_TEXT APPLICATION_TIME "
            "REVIEW_SITE REVIEW_STATUS_TEXT REVIEW_TIME"
        ),
        constants=(("searchOrderType", "BILL_CODE"), ("DATE_TYPE", "CREATE_TIME")),
        bind=(("LOGIN_SITE_CODE", "loginSiteCode"),), span=("DATE", "CREATE_TIME"), blank="searchOrderInput",
        by_number="BILL_CODE", waybill=True,
    ),
    dict(
        name="主面单打印", menu="运单管理/主面单打印", call="FIDN_FACE_SINGLE_PRINT_ONE3", basis="寄件日期",
        columns=(
            "BILL_CODE ORIGINATING_PLACE DESTINATION GOODS_COUNT PIECE_NUMBER BILL_WEIGHT PRINT_TEXT PRINT_NUM "
            "DISPATCH_MODE TOPAYMENT OVER_WEIGHT_NUMBER DESTINATION_CENTER_NAME R_BILLCODE INSURANCE FREIGHT"
        ),
        constants=(
            ("PRINT_TYPE_VIEW", "62"),
            ("searchDateType", "SEND_DATE"),
            ("PRINT_TYPE_VIEW2", "客户联"),
            ("freight_type", "0"),
            ("encryption", "0"),
            ("isViewLogo", "0"),
            ("recipientmd5", "0"),
            ("ORDER_BY_CREATE_DATE", "ORDER_BY_DATE"),
        ),
        span=("SEARCH_DATE_RANGE", "SEND_DATE"), blank="searchOrderInput",
    ),
    dict(
        name="子单绑定主单查询", menu="运单管理/子单绑定主单查询", call="FIND_BILL_SUB_BY_CODE", columns="BILL_CODE BILL_CODE_SUB",
        by_number="BILL_CODE", waybill=True, required_number=True,
    ),
    dict(
        name="打印日志查询", menu="运单管理/打印日志查询", call="FIND_TAB_PRINT_COUNT", basis="创建日期（本站创建）",
        columns="BILL_CODE MAIN_BILL_CODE CREATE_SITE PRINT_NUM CREATE_DATE BILL_TYPE DATA_FROM PRINT_TYPE",
        constants=(("CODE_TYPE", "BILL_CODE"), ("searchDateType", "CREATE_DATE")),
        span=("SEARCH_DATE_RANGE", "CREATE_DATE"),
        blank="searchOrderInput DATA_FROM BILL_TYPE PRINT_TYPE", by_number="BILL_CODE",
        bind=(("CREATE_SITE_CODE", "loginSiteCode"),),
        waybill=True,
    ),
    dict(
        name="运单数据修改记录", menu="运单管理/运单数据修改记录", call="FIND_TAB_MODIFY_BILL", basis="修改时间",
        columns="BILL_CODE MODIFY_TABLE_NAME OPERATION_DATE OPERATION_TYPE FIELD_NAME MODIFY_SITE",
        constants=(("searchOrderType", "BILL_CODE"),), span=("OPERATION_DATE",),
        blank="searchOrderInput OPERATION_TYPE MODIFY_SITE_CODE MODIFIER", by_number="BILL_CODE", waybill=True,
    ),
    dict(
        name="网点申请修改运单记录", menu="运单管理/网点申请修改运单记录", call="FIND_WAYBILL_AUDUIT_SITE_PAGE", basis="登记日期",
        columns=(
            "APPROVAL_NUMBER BILL_CODE SEND_SITE ROUTE_NAME DISP_SITE REGISTER_SITE APPROVAL_SITE AUDIT_STATUS "
            "CANCEL_TIME BL_PRINT REGISTER_DATE APPROVAL_DATE"
        ),
        constants=(("DATE_TYPE", "REGISTER_DATE"), ("searchOrderType", "BILL_CODE")),
        bind=(("LOGIN_SITE_CODE", "loginSiteCode"),), span=("DATE", "REGISTER_DATE"),
        blank="BL_PRINT AUDIT_STATUS searchOrderInput REGISTER_SITE_CODE RETRIAL_SITE_CODE",
        by_number="BILL_CODE", waybill=True,
    ),
    dict(
        name="到件预报查询", menu="扫描管理/到件预报查询", call="FIND_SCAN_SEND_NO_COME", basis="扫描日期",
        columns=(
            "BILL_CODE PRE_OR_NEXT_STATION ORDER_TYPE SCAN_DATE SEND_DATE SEND_SITE DESTINATION DISPATCH_SITE "
            "BILL_WEIGHT_SUB SETTLEMENT_WEIGHT_SUB"
        ),
        constants=(("searchDateType", "SCAN_DATE"),),
        bind=(("PRE_OR_NEXT_STATION_CODE", "loginSiteCode"), ("LOGIN_SITE_CODE", "loginSiteCode")),
        span=("SEARCH_DATE_RANGE", "SCAN_DATE"),
        blank="SEND_SITE_CODE ORDER_TYPE DESTINATION_CODE BL_REPEAT SITE_TYPE",
    ),
    dict(
        name="收件清单", menu="扫描管理/收件清单", call="FIND_SCAN_REC_LIST", basis="扫描日期",
        columns=(
            "BILL_CODE BILL_CODES SEND_SITE DESTINATION DISPATCH_SITE PIECE_NUMBER SETTLEMENT_WEIGHT "
            "AVERAGE_WEIGHT TOPAYMENT GOODS_PAYMENT SCAN_DATE SCAN_SITE SEND_CENTER DISP_CENTER BL_VIP_TEXT"
        ),
        constants=(("searchOrderType", "BILL_CODE"), ("searchDateType", "SCAN_DATE"), ("FAST_TYPE", "汽运")),
        bind=(("LOGIN_SITE_CODE", "loginSiteCode"),), span=("SEARCH_DATE_RANGE", "SCAN_DATE"),
        blank="searchOrderInput SUM_PIC SCAN_SITE_CODE PRE_OR_NEXT_STATION_CODE SUM_W BL_SUB_BILL SUM_SUB_W",
        by_number="BILL_CODE", waybill=True,
    ),
    dict(
        name="派件清单", menu="扫描管理/派件清单", call="FIND_SCAN_DISP_LIST", basis="扫描日期",
        columns=(
            "BILL_CODE SCAN_SITE BILL_CODES SEND_SITE DISPATCH_SITE DESTINATION BL_VIP_TEXT SCAN_SITE3 "
            "PIECE_NUMBER SETTLEMENT_WEIGHT AVERAGE_WEIGHT TOPAYMENT GOODS_PAYMENT SCAN_DATE"
        ),
        constants=(("searchOrderType", "BILL_CODE"), ("searchDateType", "SCAN_DATE")),
        bind=(("LOGIN_SITE_CODE", "loginSiteCode"),), span=("SEARCH_DATE_RANGE", "SCAN_DATE"),
        blank="searchOrderInput SUM_PIC SCAN_MAN_CODE CLASS BL_SUB_BILL SUM_W BL_VIP SUM_SUB_W",
        by_number="BILL_CODE", waybill=True,
    ),
    dict(
        name="网点到离港时间", menu="扫描管理/网点到离港时间", call="FIND_TAB_REACH_OR_LEAVE_PORT_DATE",
        columns=(
            "SITE_NAME SITE_FB_NAME CLOCK_IN_TYPE REACH_OR_LEAVE_PORT_DATE_TEXT CREATE_SITE CREATE_DATE "
            "UPDATE_SITE UPDATE_DATE"
        ),
        bind=(("L1_SITE_CODE", "loginSiteCode"),),
        blank="CENTER_CODE L2_SITE_CODE SITE_CODE CLOCK_IN_TYPE SITE_FB_CODE",
    ),
    dict(
        name="网点到离港记录-新", menu="扫描管理/网点到离港记录-新", call="FIND_REACH_OR_LEAVE_PORT_DETNEW_ONE", grid="datagrid1",
        basis="交接日期",
        columns=(
            "SITE_NAME TYPE SITE_FB_NAME REACH_OR_LEAVE_PORT_TYPE HD_DATE_TEXT PLAN_DATE REALITY_DATE "
            "CLOCK_IN_TYPE DATA_FROM"
        ),
        constants=(("searchDateType", "HD_DATE"),), bind=(("L1_SITE_CODE", "loginSiteCode"),),
        span=("SEARCH_DATE_RANGE", "HD_DATE"),
        blank="CENTER_CODE L2_SITE_CODE SITE_CODE REACH_OR_LEAVE_PORT_TYPE CLOCK_IN_TYPE SITE_TYPE SITE_FB_CODE",
    ),
    dict(
        name="预付款账户管理", menu="预付款管理/预付款账户管理", call="FIND_BALANCE_ACCOUNT_INFO",
        columns=(
            "CENTER_NAME SITE_NAME CUR_MONEY CONFIRM_MONEY WATCH_MONEY CLOSE_MONEY EARNEST_MONEY FRANCHISE_MONEY "
            "BL_FREEZE BL_WITHDRAW_FREEZE BL_OPEN BL_LOCK START_DATE MODIFY_SITE MODIFY_DATE"
        ),
        constants=(("START_DATE", "{}"), ("CURRENCY", "人民币")), bind=(("PARENT_NAME_CODE", "loginSiteCode"),),
        blank=(
            "BL_LOCK CENTER_NAME_CODE SITE_NAME_CODE SUPERIOR_SITE_CODE AREA_NAME CONFIRM_MONEY BL_OPEN "
            "SITE_CODE_ONE SUPERIOR_DIRECTLY"
        ),
    ),
    dict(
        name="预付款余额查询", menu="预付款管理/预付款余额查询", call="FIND_BALANCE_ACCOUNT_INFO_C",
        columns=(
            "CENTER_NAME SITE_NAME SUP_CENTER_NAME BL_NOT_SST TOTAL_BALANCE CUR_MONEY CONFIRM_MONEY "
            "CONFIRM_MONEY_HIS WATCH_MONEY CLOSE_MONEY BL_OPEN BL_FREEZE START_DATE MODIFY_SITE MODIFY_DATE"
        ),
        constants=(("searchDateType", "BALANCE_DATE"),),
    ),
    dict(
        name="固定费用设置", menu="预付款管理/固定费用设置", call="FIND_BALANCE_STATICFEE",
        columns=(
            "CENTER_NAME DEDUCTION_SITE_NAME BL_NOT_SST DISTRIBUTION_CENTER_NAME FEETYPE FEE1 "
            "ACTUAL_DEDUCTION_AMOUNT DEDUCTION_SITE_NUM FREQUENCY DEDUCTION_NODE ACCOUNT_TYPE BL_OPEN "
            "BL_EFFECTIVE START_DATE END_DATE REGISTER_DATE REGISTER_SITE"
        ),
    ),
    dict(
        name="预付款充值申请", menu="预付款管理/预付款充值申请", call="FIND_TAB_ADVANCE_RECHARGE", basis="申请日期",
        columns=(
            "SEQ_NO APPLY_SITE APPLY_DATE APPLY_MONEY CHARGE_FEE ACCOUNT_TYPE BL_AUDIT BL_VERIFICATION "
            "REMITTANCE_DATE AUDIT_SITE AUDIT_DATE VERIFICATION_SITE VERIFICATION_DATE"
        ),
        span=("APPLY_DATE",),
    ),
    dict(
        name="预付款提现申请", menu="预付款管理/预付款提现申请", call="FIND_TAB_ADVANCE_WITHDRAWALS", basis="申请时间",
        columns=(
            "SEQ_NO APPLY_WITHDRAWALS_SITE APPLY_WITHDRAWALS_DATE APPLY_WITHDRAWALS_MONEY BANK_CODE BL_CONFIRM "
            "CONFIRM_COMMENT BL_AUDITING APPROVAL_COMMENT AUDITING_DATE AUDITING_SITE BL_VERIFY"
        ),
        bind=(("APPLY_WITH_SITE_CODE", "loginSiteCode"),), span=("APPLY_WITHDRAWALS_DATE",),
    ),
    dict(
        name="网商结算账户维护", menu="预付款管理/网商结算账户维护", call="FIND_TAB_MERCHANT_SETTLE_ACCOUNT",
        columns="SITE_NAME ACCOUNT_TYPE OPEN_SUBACCOUNT_DATE ACTIVE_STATUS CREATE_DATE",
    ),
    dict(
        name="代收货款查询结果", menu="预付款管理/代收货款查询结果", call="FIND_TAB_GOODS_PAGE_NEW", grid="sumDatagrid",
        basis="寄件日期",
        columns=(
            "BILL_CODE REGISTER_SITE SEND_DATE DESTINATION SIGN_DATE BL_SIGN_TEXT BL_REC_GOODS_PAYMENT_TEXT "
            "GOODS_PAYMENT1 REBATE_CYCLE GOODS_PAYMENT GOODS_PAYMENT2 BL_PAY_TEXT REFUND_STATUS_TEXT REFUND_DATE "
            "PAY_TYPE_TEXT PAY_DATE REFUND_CONFIRM_DATE"
        ),
        constants=(("searchOrderType", "BILL_CODE"), ("DATE_TYPE", "SEND_DATE")),
        bind=(("LOGIN_SITE_CODE", "loginSiteCode"),), span=("DATE", "SEND_DATE"),
        blank="SEND_SITE_CODE DISPATCH_SITE_CODE BL_PAY PAY_TYPE searchOrderInput REFUND_STATUS REBATE_CYCLE",
        by_number="BILL_CODE", waybill=True,
    ),
    dict(
        name="代收额度明细查询", menu="预付款管理/代收额度明细查询", call="FIND_TAB_INVOICING_ACCOUNT_DETAIL_PAGE",
        columns=(
            "BILL_CODE TRANSACTION_TYPE TRANSACTION_AMOUNT BEFORE_BALANCE AFTER_BALANCE TRANSACTION_DATE "
            "SITE_NAME SITE_CODE UPDATE_TIME USING_TYPE_TEXT USING_REGISTER_SITE_NAME"
        ),
        constants=(("searchOrderType", "BILL_CODE"),),
        blank="TRANSACTION_TYPE ACCOUNT_CODE SITE_CODE BILL_CODE",
    ),
    dict(
        name="一级网点对账编辑（寄件列表）", menu="对账管理/一级网点对账编辑", call="FIND_TAB_ACCOUNT_LIST_SITE_SEND", basis="寄件日期",
        grid="sendDatagrid",
        columns=(
            "BILL_CODE SEND_SITE SEND_DIRECTLY SEND_SUPORT_DIRECTLY SEND_DATE DISP_DIRECTLY DISP_SUPORT_DIRECTLY "
            "SIGN_DIRECTLY SIGN_SUPORT_DIRECTLY ORDER_TYPE ORDER_SITE CREATE_DATE REGISTER_SITE DESTINATION "
            "ACCEPT_PROVINCE"
        ),
        constants=(("searchOrderType", "BILL_CODE"), ("searchDateType", "SEND_DATE")),
        span=("SEARCH_DATE_RANGE", "SEND_DATE"),
        bind=(("SEND_SITE_CODE", "loginSiteCode"), ("SEND_SITE", "loginSiteName")),
        blank="searchOrderInput SEND_SITE2 DESTINATION DISPATCH_MODE TWO_SITE_CODE TEMP1",
    ),
    dict(
        name="发放查询", menu="物料管理/发放查询", call="FIND_TAB_BILL_PROVIDE", basis="发放日期",
        columns=(
            "PROVIDE_SITE_CODE BILL_NUMBER GOODS_CODE START_NO END_NO USE_SITE_CODE PROVIDE_DATE OUT_STOCK_NO "
            "BILL_CODE APPLY_SEQ MONEY PROVIDE_TYPE"
        ),
        constants=(("CODE_TYPE", "BILL_CODE"), ("searchDateType", "PROVIDE_DATE")),
        span=("SEARCH_DATE_RANGE", "PROVIDE_DATE"),
        blank="searchOrderInput USE_SITE_CODE PROVIDE_SITE_CODE GOODS_NAME", by_number="BILL_CODE",
        waybill=True,
    ),
    dict(
        name="物料申请", menu="物料管理/物料申请", call="FIND_TAB_STOCK_APPLY_PAGE_CHECK", basis="申请日期",
        columns=(
            "APPLY_SEQ APPLY_COUNT UNIT_MONEY SUM_MONEY START_NO END_NO BL_AUDITING BL_CANCEL BL_SEND "
            "APPLY_BILL_CODE SUPERIOR_FINANCE_CENTER APPLY_SITE SUPERIOR_SITE APPLY_DATE"
        ),
        constants=(("CODE_TYPE", "BILL_CODE"), ("searchDateType", "APPLY_DATE")),
        bind=(("LOGIN_SITE_CODE", "loginSiteCode"),), span=("SEARCH_DATE_RANGE", "APPLY_DATE"),
        blank="searchOrderInput",
    ),
    dict(
        name="电子物料申请", menu="物料管理/电子物料申请", call="FIND_ELECTRONIC_APPLY", basis="申请日期",
        columns=(
            "APPLY_SEQ DEVICE_TYPE APPLY_SITE SUPERIOR_FINANCE_CENTER SUPERIOR_SITE TYPE APPLY_DATE APPLY_COUNT "
            "UNIT_MONEY SUM_MONEY AUDITING_SITE BL_AUDITING AUDITING_DATE CANCEL_SITE"
        ),
        span=("APPLY_DATE",),
    ),
    dict(
        name="电子物料查询", menu="物料管理/电子物料查询", call="FIND_ELECTRONIC_STOCK_TWO", grid="datagridTotal",
        columns=(
            "USER_SITE USER_SITE_CODE SUPERIOR_SITE SUPERIOR_FINANCE_CENTER SUPERIOR_FINANCE_CENTER_CODE "
            "APPLY_COUNT PROVIDE_COUNT USE_COUNT RECOVERY_COUNT QUANTITY USED_COUNT USED_DIS_COUNT DEDUCT_COUNT"
        ),
        bind=(("USE_SITE_CODE", "loginSiteCode"),), blank="USER_SITE_CODE",
    ),
    dict(
        name="发放面单", menu="物料管理/发放面单", call="FIND_TAB_BILL_PROVIDE", basis="发放日期",
        columns="PROVIDE_SITE BILL_NUMBER START_NO END_NO USE_SITE PROVIDE_DATE MONEY",
        constants=(("CODE_TYPE", "BILL_CODE"), ("searchDateType", "PROVIDE_DATE")),
        span=("SEARCH_DATE_RANGE", "PROVIDE_DATE"), blank="searchOrderInput",
    ),
    dict(
        name="费用调整登记", menu="客服管理/费用调整/费用调整登记", call="FIND_TAB_FEE_APPLY", basis="申请日期",
        columns=(
            "BILL_CODE BILL_SEND_SITE BILL_DISP_UNDERLING_SITE APPLY_SITE APPLY_DATE TRIM_TYPE APPLY_TYPE OLD_FEE "
            "NEW_FEE DEST_SITE BL_DEST_AUDIT"
        ),
        constants=(("CODE_TYPE", "BILL_CODE"), ("searchDateType", "APPLY_DATE")),
        span=("SEARCH_DATE_RANGE", "APPLY_DATE"), blank="searchOrderInput", by_number="BILL_CODE", waybill=True,
    ),
    dict(
        name="费用调整接收方查询", menu="客服管理/费用调整/费用调整接收方查询", call="FIND_TAB_FEE_APPLY_DEST", basis="申请日期",
        columns=(
            "BILL_CODE SETTLEMENT_WEIGHT BILL_SEND_SITE BILL_DISP_UNDERLING_SITE APPLY_SITE APPLY_DATE TRIM_TYPE "
            "APPLY_TYPE OLD_FEE NEW_FEE DEST_SITE BL_DEST_AUDIT"
        ),
        constants=(("CODE_TYPE", "BILL_CODE"), ("searchDateType", "APPLY_DATE")),
        span=("SEARCH_DATE_RANGE", "APPLY_DATE"),
        blank="searchOrderInput TRIM_TYPE APPLY_SITE_CODE APPLY_TYPE BL_DEST_AUDIT DEST_SITE_CODE",
        by_number="BILL_CODE", waybill=True,
    ),
    dict(
        name="云呼263通话记录", menu="客服管理/云呼263通话记录", call="FIND_TAB_CALL_DETAIL_RECORDS", basis="通话开始时间",
        columns="START_AT ANSWER_AT END_AT CDR_TYPE DURATION", span=("START_AT",), size=100,
    ),
    dict(
        name="寄方回单查询", menu="回单管理/寄方回单查询", call="FIND_TAB_RETURNBILL_SEND", basis="登记日期",
        columns=(
            "R_BILLCODE SEND_SITE DISPATCH_SITE BILL_CODE SEND_DATE REGISTER_DATE REGISTER_SITE BL_PROBLEM_FLAG "
            "STATE DISPATCH_SITE_ACCEPT_DATE SEND_SITE_ACCEPT_DATE"
        ),
        constants=(
            ("CODE_TYPE", "R_BILLCODE"),
            ("searchDateType", "REGISTER_DATE"),
            ("ORDER_BY_CREATE_DATE", "ORDER_BY_CREATE_DATE"),
        ),
        span=("SEARCH_DATE_RANGE", "REGISTER_DATE"),
        blank="searchOrderInput DISPATCH_SITE_CODE STATE SIGN_MAN_CODE SEND_MAN_CODE",
    ),
    dict(
        name="派方回单查询", menu="回单管理/派方回单查询", call="FIND_TAB_RETURNBILL_DISP", basis="登记日期",
        columns=(
            "R_BILLCODE SEND_SITE DISPATCH_SITE BILL_CODE SEND_DATE REGISTER_DATE REGISTER_SITE BL_PROBLEM_FLAG "
            "STATE DISPATCH_SITE_ACCEPT_DATE SEND_SITE_ACCEPT_DATE DISPATCH_SITE_SEND_DATE"
        ),
        constants=(
            ("CODE_TYPE", "R_BILLCODE"),
            ("searchDateType", "REGISTER_DATE"),
            ("ORDER_BY_CREATE_DATE", "ORDER_BY_CREATE_DATE"),
        ),
        span=("SEARCH_DATE_RANGE", "REGISTER_DATE"),
        blank="searchOrderInput SEND_SITE_CODE STATE DISPATCH_MAN_CODE",
    ),
    dict(
        name="围板箱管理", menu="回单管理/围板箱管理", call="FIND_TAB_COLLAR", grid="datagrid1",
        columns=(
            "COLLAR_NUMBER BELONG_SITE_NAME VOLUME VOLUME_ZD WEIGHT VERDOR LEASE_METHOD COLLAR_STATUS BILL_CODE "
            "PRODUCT_TYPE BILL_CODE_R RETURN_BOX_STATUS RUKU_DATE SIGN_DATE TIMEOUT_DATE TIMEOUT_DAY DESTINATION "
            "TIMEOUT_FEE_ALL"
        ),
        bind=(("CURRENT_LOGIN_SITE", "loginSiteCode"),),
        blank="COLLAR_NUMBER_LIST BELONG_SITE_CODE RETURN_BOX_STATUS COLLAR_STATUS",
    ),
    dict(
        name="围板箱调拨发起", menu="回单管理/围板箱调拨发起", call="TAB_COLLAR_ALLOCATE", grid="datagrid1",
        columns=(
            "ORDER_CODE ORDER_TYPE ORDER_STATIS ALLOCATE_TYPE ALLOCATE_OUT_SITE_NAME ALLOCATE_IN_SITE_NAME "
            "BILL_CODE ORDER_NUMBER ALLOCATE_FORM CONFIRM_SITE_NAME CONFIRM_DATE CREATE_SITE_NAME CREATE_DATE"
        ),
        constants=(("CODE_TYPE", "ORDER_CODE_LIST"),), blank="searchOrderInput",
    ),
    dict(
        name="围板箱调拨确认", menu="回单管理/围板箱调拨确认", call="TAB_COLLAR_ALLOCATE_SH", grid="datagrid1",
        columns=(
            "ORDER_CODE ORDER_TYPE ORDER_STATIS ALLOCATE_TYPE ALLOCATE_OUT_SITE_NAME ALLOCATE_IN_SITE_NAME "
            "BILL_CODE ORDER_NUMBER ALLOCATE_FORM CONFIRM_SITE_NAME CONFIRM_DATE CREATE_SITE_NAME CREATE_DATE"
        ),
        bind=(("ALLOCATE_IN_SITE_CODE", "loginSiteCode"),),
    ),
    dict(
        name="寄方回箱跟踪", menu="回单管理/寄方回箱跟踪", call="FIND_SEND_RETURN_PROCESS_HX", basis="寄件日期",
        columns=(
            "BILL_CODE COLLAR_NUMBER RH_BILL_CODE RETURNBILL_STATUS REGISTER_SITE SEND_SITE DESTINATION SEND_DATE "
            "SIGN_DATE RH_REGISTER_SITE RH_SEND_SITE RH_DESTINATION RH_SEND_DATE RH_SIGN_DATE"
        ),
        constants=(("CODE_TYPE", "BILL_CODE"), ("searchDateType", "SEND_DATE")),
        bind=(("LOGIN_SITE_CODE", "loginSiteCode"),), span=("SEARCH_DATE_RANGE", "SEND_DATE"),
        blank="searchOrderInput DESTINATION_CODE RETURNBILL_STATUS", by_number="BILL_CODE", waybill=True,
    ),
    dict(
        name="派方回箱处理", menu="回单管理/派方回箱处理", call="FIND_DISP_RETURN_PROCESS_HX", basis="寄件日期",
        columns=(
            "BILL_CODE COLLAR_NUMBER RH_BILL_CODE RETURNBILL_STATUS REGISTER_SITE SEND_SITE DESTINATION SEND_DATE "
            "SIGN_DATE RH_REGISTER_SITE RH_SEND_SITE RH_DESTINATION RH_SEND_DATE RH_SIGN_DATE"
        ),
        constants=(("CODE_TYPE", "BILL_CODE"), ("searchDateType", "SEND_DATE")),
        bind=(("LOGIN_SITE_CODE", "loginSiteCode"),), span=("SEARCH_DATE_RANGE", "SEND_DATE"),
        blank="searchOrderInput SEND_SITE_CODE RETURNBILL_STATUS", by_number="BILL_CODE", waybill=True,
    ),
    dict(
        name="网点异常报备", menu="申报管理/异常申报/网点异常报备", call="FIND_TAB_SITE_RECORD_PAGE",
        columns="EXCEOTION_NUMBER SITE_NAME EXCEPTION_TYPE STATUS START_TIME END_TIME MODIFY_TIME",
        bind=(("SITE_CODE", "loginSiteCode"),), size=100,
        constants=(("CODE_TYPE", "EXCEOTION_NUMBER"),), blank="searchOrderInput",
    ),
    dict(
        name="网点到件率统计", menu="报表统计/网点到件率统计", call="FIND_SITE_COME_DATA", basis="扫描日期（本站）", grid="datagridTotal",
        columns="AREA_NAME PRE_OR_NEXT_STATION SUPERIOR_SITE UNCOME_COUNT COME_COUNT SUM_COUNT COME_RADIO",
        span=("SCAN_DATE",), bind=(("PRE_OR_NEXT_STATION", "loginSiteCode"),), blank="SUPERIOR_SITE",
    ),
    dict(
        name="网点签收率统计", menu="报表统计/网点签收率统计", call="FIND_SIGN_SITE_DATA_COME", grid="datagridTotal",
        basis="扫描日期",
        columns="AREA_NAME PRE_OR_NEXT_STATION SUPERIOR_SITE UNSIGN_COUNT SIGN_COUNT SUM_COUNT TIMELY_SIGN",
        constants=(("TYPE_ONE", "1"), ("TYPE_TWO", "2")), span=("SCAN_DATE",),
        blank="PRE_OR_NEXT_STATION SUPERIOR_SITE",
    ),
    dict(
        name="超时到件罚款查询", menu="报表统计/超时到件罚款查询", call="FIND_COME_RATE_DETAIL_SUM", grid="sumDatagrid",
        basis="统计日期", columns="SITE_NAME STATISTICAL_DATE BILL_COUNT SUM_MONEY", span=("STATISTICAL_DATE",),
        blank="AGING_NAME SITE_NAME_CODE SITE_NAME PROVINCE SUPERIOR_FINANCE_CENTER_CODE",
    ),
    dict(
        name="超时签收罚款查询", menu="报表统计/超时签收罚款查询", call="FIND_SIGN_RATE_DETAIL_SUM", grid="sumDatagrid",
        basis="统计日期", columns="SITE_NAME STATISTICAL_DATE BILL_COUNT SUM_MONEY", span=("STATISTICAL_DATE",),
        blank="AGING_NAME SITE_NAME_CODE SITE_NAME PROVINCE SUPERIOR_FINANCE_CENTER_CODE",
    ),
    dict(
        name="到付款查询结果", menu="预付款管理/到付款查询结果", call="FIND_TAB_TO_PAYMENT_PAGE", basis="寄件日期",
        columns=(
            "BILL_CODE BL_SIGN REGISTER_SITE SEND_DATE DESTINATION SIGN_DATE TO_PAYMENT BL_PAYABLE PAY_TYPE "
            "PAY_DATE"
        ),
        constants=(("searchOrderType", "BILL_CODE"), ("DATE_TYPE", "SEND_DATE")),
        bind=(("LOGIN_SITE_CODE", "loginSiteCode"),), span=("DATE", "SEND_DATE"),
        blank="SEND_SITE_CODE DISPATCH_SITE_CODE BL_PAYABLE PAY_TYPE searchOrderInput", by_number="BILL_CODE",
        waybill=True,
    ),
    dict(
        name="数据修改记录查询", menu="客服管理/数据修改记录查询", call="FIND_TAB_MODIFY", basis="修改时间",
        columns="BILL_CODE MODIFY_TABLE_NAME OPERATION_DATE OPERATION_TYPE FIELD_NAME MODIFY_SITE",
        constants=(("searchOrderType", "BILL_CODE"), ("dataSource", "主库")),
        bind=(("MODIFY_SITE_CODE", "loginSiteCode"),), span=("OPERATION_DATE",),
        blank="OPERATION_TYPE MODIFY_TABLE_NAME MODIFIER searchOrderInput", by_number="BILL_CODE", waybill=True,
    ),
)

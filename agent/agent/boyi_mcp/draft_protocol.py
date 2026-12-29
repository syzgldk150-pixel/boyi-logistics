"""Closed, dependency-free wire contract shared with the dedicated desktop client."""
CREATE = "stage_order_draft"
STATUS = "inspect_order_draft"
NAMES = frozenset({CREATE, STATUS})
_ID = {"type": "string", "minLength": 36, "maxLength": 36,
       "pattern": "^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"}
TOOLS = [
    {"name": STATUS, "description": "只读核对本客户端向本人草稿箱交接的一票。使用原 transfer_id。"
     "不返回客户资料、系统价或正式开单状态。结果不明时只查询，禁止换号重传。",
     "inputSchema": {"type": "object", "additionalProperties": False,
                     "required": ["transfer_id"], "properties": {"transfer_id": _ID}}},
    {"name": CREATE, "description": "把一票客户微信原文传到本人博益开单记录。为每票生成且只使用一个独立小写 UUID v4 作为 transfer_id。"
     "只接收收发及货物文字，不选承运商、不询价、不领号、不提交。仅在明确要求传草稿时调用。"
     "传输中断只用原 transfer_id 核对，不要重传。成功后向本人提供后台草稿链接核价，也可在绑定飞书私聊发「开单记录」。",
     "inputSchema": {"type": "object", "additionalProperties": False, "required": ["transfer_id", "message"],
                     "properties": {"transfer_id": _ID, "message": {"type": "string", "minLength": 1, "maxLength": 4000}}}},
]

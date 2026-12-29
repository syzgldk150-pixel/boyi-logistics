"""Shared field labels. Importable by the desktop client without server configuration."""

LABELS = {
    "sender_name": "发货人", "sender_phone": "发货电话", "sender_address": "发货地址",
    "receiver_name": "收货人", "receiver_phone": "收货电话", "receiver_address": "收件地址",
    "goods_name_lines": "品名", "package_type_lines": "包装", "quantity_lines": "件数",
    "weight_kg": "重量（公斤）", "volume_m3": "体积（立方米）",
    "delivery_method": "送货方式", "payment_method": "结算方式", "remark": "备注",
    "destination_site": "目的网点", "receipt_required": "需要回单",
}
REQUIRED = ("sender_name", "sender_phone", "receiver_name", "receiver_phone", "receiver_address",
            "goods_name_lines", "package_type_lines", "quantity_lines", "weight_kg", "volume_m3")

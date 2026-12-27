---
module: OCR识别
type: 模块文档
tags: [OCR, 单据录入, Qwen-OCR, 模板配置, MySQL, boyi_waybills]
related: [../project_overview.md, ../code_navigation_index.md]
status: active
updated: 2026-12-27
---

# OCR 识别模块概述

## 当前结论

原托运单复核队列在 `console/`，使用千问、OpenCV 预处理、后台任务队列和人工复核。只有明确提交复核才按原流程写入运单。

[统一开单的图片识别和手机扫描](../../../docs/unified_waybill_order.md)使用独立的 `agent/agent/waybill_order/ocr.py`。开单识别默认千问，可选 PaddleOCR-VL-1.8。后台超级管理员可分别配置、切换和同图复测。飞书私聊先走单图询价，转为开单后才提取完整开单资料。识别建议只补草稿空白字段。

仓库有训练相关表结构和配置占位，尚未启用训练样本采集、训练管线或自动模型激活。当前能力与未实现边界以本页及实际代码为准。

## 已实现能力

- `/ocr?mode=ocr` 支持多图/文件夹上传、任务排队和处理状态展示
- 原始图片与中间产物保存到 Console 运行目录，不进入源码仓库
- OpenCV 负责方向纠正、文档区域裁切、轻度增强/降噪和质量检测
- Qwen-OCR 执行整页识别、分块追问与必要字段定向提取
- `/documents/{id}` 提供整张单据与字段表单的人工复核
- 复核页支持置信度提示、填写人和键盘操作
- 确认成功后更新 `documents`，并在 `boyi_waybills` 创建 `source=ocr` 的运单行
- 从 `/ocr` 进入博益手工录单，表单通过 `POST /waybills/manual` 保存运单。
- 模板可在 `/templates/new` 与 `/templates/{template_name}/edit` 管理

## 数据库存量

迁移 `agent/migrations/003_console_runtime_tables.sql` 建立 OCR 现行表和预留表；运单存储经迁移 051、055 调整：

| 表名 | 当前用途 |
|------|----------|
| `documents` | OCR 文档、字段结果与复核状态 |
| `waybill_db.boyi_waybills` | OCR 确认（`source=ocr`）与博益手工录单（`source=manual`）的结构化运单；Console 经运行库同名视图读写 |
| `waybills` | 运行库只读 UNION ALL 视图，汇总韵达、融辉、博益三张平台表供查询，不能写入 |
| `writers` | 填写人/复核员选项 |
| `training_samples` | 已建表，当前没有自动采集链路 |
| `model_versions` | 已建表，当前没有训练或激活链路 |
| `accuracy_log` | 已建表，当前没有准确率记录/看板链路 |

写入表名按来源由 `shared/logistics_tables.py` 唯一映射，分库与视图说明见[分库说明](../../../docs/database_domains.md)。运行时不得由 `console/database.py` 或请求路径执行 DDL；结构只由 `agent/migrations/` 和部署期迁移器维护。

## 关键文件

- `console/services/documents.py`：OCR 页面和复核请求处理
- `console/app_support.py`：OCR 服务、队列与 `apply_review()` / 手工录单逻辑
- `console/task_queue.py`：后台任务队列
- `console/ocr_providers.py` 维护托运单复核的千问识别
- `agent/agent/waybill_order/benchmark.py` 供后台与 `devices/order_ocr/evaluate.py` 共用评测口径
- `devices/order_ocr/serve.py` 提供可选的本机回环推理服务
- `console/database.py`：只读写现有 MySQL 结构
- `console/template_store.py`、`console/config/templates/`：模板管理
- `console/templates/document.html`：复核页
- `console/runtime/originals/`、`console/runtime/artifacts/`：不跟踪的运行时文件

## 未实现能力

- 从人工修正自动生成字段裁剪训练样本
- 旧托运单批量复核队列切换 Paddle 引擎
- 本地 GPU 微调、数据集划分、模型版本评估和热加载
- 基于历史生产单据自动汇总的准确率趋势看板
- 自动以准确率阈值跳过 Qwen

这些能力在真实实现、迁移、测试和验收完成前必须保持未启用；不得仅凭预留表或配置字段宣称已上线。

## 运行方式

从仓库根目录执行 Console 的受管启动脚本：

```bash
cd /home/deng/projects/boyi-logistics/console
./start_backend.sh
```

页面入口为 `/ocr` 和 `/documents/{id}`。`/waybills/manual` 仅接收 POST 表单，不提供独立录单页面。

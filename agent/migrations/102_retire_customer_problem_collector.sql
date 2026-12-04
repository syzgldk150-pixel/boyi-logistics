-- 问题件只认原平台一个来源，第二步（2026-12-04 用户定）：问题件采集插件已在后台卸载，
-- 删除采集写入的表和“数据源”登记。问题件状态一律实时读原平台；客服 AI 的建议、案例、
-- 模板和自动回复记录在迁移 101 已改按“业务账号＋原平台编号＋方向”认问题件，不受影响
-- （cs_* 表里的 source_id 只是历史字段，没有外键指向这里删的表）。
--
-- 部署脚本经 agent/scripts/migration_row_export.py 执行本文件：每条 DROP TABLE / DELETE
-- 先把要删的行导出到迁移备份目录的 JSON-lines 文件再执行，作为回退材料。破坏性语句须保持
-- "DROP TABLE IF EXISTS <table>" 和 "DELETE <alias> FROM <table> <alias> ..." 的写法。
-- 每一步可重复执行。

-- 采集插件（及更早退役的财务采集器）的实例必须已卸载：还有实例就拒绝。
SET @cp102_left = (
    SELECT COUNT(*) FROM automation_projects project
    JOIN automation_plugin_versions version
      ON version.plugin_id=project.plugin_id AND version.version=project.plugin_version
    WHERE JSON_UNQUOTE(JSON_EXTRACT(version.manifest_json, '$.management.purpose'))='collector'
);
SET @cp102_guard_sql = IF(@cp102_left=0, 'SELECT 1',
    'SELECT * FROM information_schema.cp102_collector_instance_still_installed');
PREPARE cp102_guard FROM @cp102_guard_sql;
EXECUTE cp102_guard;
DEALLOCATE PREPARE cp102_guard;

-- 卸载后仍留着的采集器安装包版本：主程序已不再接受“采集器”类插件，留着会让插件目录读不出来。
-- 建表时照抄 plugin_id 列定义，排序规则与原表一致（生产库不同表的排序规则可能不同）。
CREATE TEMPORARY TABLE cp102_plugins AS
SELECT DISTINCT version.plugin_id FROM automation_plugin_versions version
WHERE JSON_UNQUOTE(JSON_EXTRACT(version.manifest_json, '$.management.purpose'))='collector';

DELETE version FROM automation_plugin_versions version
WHERE JSON_UNQUOTE(JSON_EXTRACT(version.manifest_json, '$.management.purpose'))='collector';
DELETE package_event FROM automation_plugin_package_events package_event
WHERE package_event.plugin_id IN (SELECT plugin_id FROM cp102_plugins)
  AND NOT EXISTS (SELECT 1 FROM automation_plugin_versions kept WHERE kept.plugin_id=package_event.plugin_id);
DELETE package FROM automation_plugin_packages package
WHERE package.plugin_id IN (SELECT plugin_id FROM cp102_plugins)
  AND NOT EXISTS (SELECT 1 FROM automation_plugin_versions kept WHERE kept.plugin_id=package.plugin_id);

DROP TEMPORARY TABLE cp102_plugins;

-- 采集结果与人工字段，先删引用来源表的子表。
DROP TABLE IF EXISTS customer_problem_manual_fields;
DROP TABLE IF EXISTS customer_problem_records;
DROP TABLE IF EXISTS customer_problem_publications;
DROP TABLE IF EXISTS module_data_source_accounts;
DROP TABLE IF EXISTS module_data_sources;

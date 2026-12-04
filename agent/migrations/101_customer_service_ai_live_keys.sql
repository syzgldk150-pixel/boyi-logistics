-- 问题件只认原平台一个来源（2026-12-04 用户定）：客服 AI 的建议、案例与自动回复记录不再挂在
-- 问题件采集来源 source_id 上，改按“业务账号 account_id＋原平台编号＋方向”认问题件，与问题件处理页、
-- 消息中心实时读到的同一条对上。旧记录按采集来源唯一绑定的业务账号补上账号；来源没有唯一账号的
-- 记为 source:<source_id>，记录保留、只是不再和实时问题件对上。source_id 保留为可空的历史字段。
-- 新增 suggestion_use='platform'：学习扫描收进来的原站人工回复（不计入 AI 建议采用率）。

CREATE TEMPORARY TABLE cs_source_account_map (
    source_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL PRIMARY KEY,
    account_id VARCHAR(191) COLLATE utf8mb4_bin NOT NULL,
    provider VARCHAR(32) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT INTO cs_source_account_map (source_id, account_id, provider)
SELECT source_id, MIN(account_id), MIN(provider) FROM module_data_source_accounts
WHERE module='customer_service' GROUP BY source_id HAVING COUNT(*) = 1;

ALTER TABLE cs_suggestions
    ADD COLUMN account_id VARCHAR(191) COLLATE utf8mb4_bin NOT NULL DEFAULT '' AFTER source_id,
    ADD COLUMN platform VARCHAR(16) NOT NULL DEFAULT '' AFTER account_id,
    MODIFY source_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NULL;

UPDATE cs_suggestions g LEFT JOIN cs_source_account_map m ON m.source_id=g.source_id
SET g.account_id=COALESCE(m.account_id, CONCAT('source:', g.source_id)), g.platform=COALESCE(m.provider, '');

ALTER TABLE cs_suggestions
    DROP INDEX idx_cs_suggestions_problem,
    ADD KEY idx_cs_suggestions_problem (account_id, external_id, source_direction, created_at);

ALTER TABLE cs_cases
    ADD COLUMN account_id VARCHAR(191) COLLATE utf8mb4_bin NOT NULL DEFAULT '' AFTER source_id,
    MODIFY source_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NULL;

UPDATE cs_cases c LEFT JOIN cs_source_account_map m ON m.source_id=c.source_id
SET c.account_id=COALESCE(m.account_id, CONCAT('source:', c.source_id));

ALTER TABLE cs_cases
    DROP INDEX idx_cs_cases_problem,
    ADD KEY idx_cs_cases_problem (account_id, external_id, source_direction);

ALTER TABLE cs_auto_replies
    DROP PRIMARY KEY,
    ADD COLUMN account_id VARCHAR(191) COLLATE utf8mb4_bin NOT NULL DEFAULT '' AFTER source_id,
    MODIFY source_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NULL;

UPDATE cs_auto_replies a LEFT JOIN cs_source_account_map m ON m.source_id=a.source_id
SET a.account_id=COALESCE(m.account_id, CONCAT('source:', a.source_id));

ALTER TABLE cs_auto_replies
    ADD PRIMARY KEY (account_id, external_id, source_direction);

DROP TEMPORARY TABLE cs_source_account_map;

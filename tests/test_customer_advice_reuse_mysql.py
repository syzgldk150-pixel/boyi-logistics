"""Real MySQL, separate Agent processes, simulated platform and model only."""

import asyncio
from concurrent.futures import ProcessPoolExecutor
import json
import multiprocessing
import os

import pytest

from tests.mysql_migrated_database import database  # noqa: F401

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_MYSQL_INTEGRATION") != "1" or os.getenv("AGENT_DB_HOST") != "127.0.0.1",
    reason="explicit isolated loopback MySQL required",
)


def _worker(name, barrier=None):
    import pymysql
    from agent.ai_tasks import AITaskGateway
    from agent.customer_service_ai import CustomerServiceAIService, ProblemSource
    from shared.ai_tasks.audit import AITaskAuditRepository
    from shared.customer_service_ai import CustomerServiceAIRepository

    def connect():
        return pymysql.connect(host=os.environ["AGENT_DB_HOST"], port=int(os.environ["AGENT_DB_PORT"]),
                               user=os.environ["AGENT_DB_USER"], password=os.environ["AGENT_DB_PASS"],
                               database=name, charset="utf8mb4", autocommit=True)

    class Model:
        calls = 0

        def public_status(self):
            return {"configured": True, "provider": "test", "model": "synthetic", "config_version_id": 1}

        async def chat(self, messages, **kwargs):
            self.calls += 1
            await asyncio.sleep(0.25)
            return {"content": json.dumps({"scenario": "urge", "confidence": 0.95, "reason": "催查",
                                           "reply": "已收到催查。", "evidence_refs": ["E1"], "case_refs": ["C1"]})}

    async def read(ref, fresh):
        return {**ref, "platform": "yunda", "status": "待处理", "problem_type": "催件",
                "problem_text": "模拟问题", "reply_text": ""}

    llm = Model()
    service = CustomerServiceAIService(
        CustomerServiceAIRepository(connect), AITaskGateway(llm, AITaskAuditRepository(connect)),
        problems=ProblemSource(read=read, open_problems=None, own_replies=None, default_accounts=()))
    if barrier is not None:
        barrier.wait(timeout=15)
    advice = asyncio.run(service.suggest("synthetic", "issue", "received", waybill_no="synthetic-waybill"))
    assert advice["cases"] and advice["cases"][0]["cited"]
    return advice["suggestion_id"], llm.calls


def test_advice_is_shared_between_processes_and_survives_restart(database):
    with database._connection(autocommit=True) as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO cs_cases (request_id,account_id,external_id,source_direction,platform,waybill_no,"
            "problem_type,problem_text,scenario_id,suggestion_use,reply_text,prob_status,actor_id) "
            "VALUES (UUID(),'synthetic','previous','received','yunda','previous','催件','模拟问题',"
            "'urge','none','已收到催查。','已处理','test')")
    # WSL and the production service are both Linux. The children must use independent connections.
    context = multiprocessing.get_context("fork")
    with context.Manager() as manager, ProcessPoolExecutor(2, mp_context=context) as pool:
        barrier = manager.Barrier(2)
        futures = [pool.submit(_worker, database.database, barrier) for _ in range(2)]
        first, second = [job.result(timeout=30) for job in futures]
    assert first[0] == second[0] and first[1] + second[1] == 1
    assert _worker(database.database) == (first[0], 0)
    with database._connection(autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) AS n FROM ai_task_runs WHERE task_id='customer_service.classify_and_draft'")
        assert cur.fetchone()["n"] == 1
        cur.execute("SELECT COUNT(*) AS n FROM cs_suggestions WHERE reuse_json IS NOT NULL")
        assert cur.fetchone()["n"] == 1
        # Simulate an old writer. A fully matching historical task can be verified and upgraded in place.
        cur.execute("UPDATE cs_suggestions SET reuse_json=NULL WHERE suggestion_id=%s", (first[0],))
        assert _worker(database.database) == (first[0], 0)
        cur.execute("SELECT JSON_EXTRACT(reuse_json,'$.version') AS v FROM cs_suggestions WHERE suggestion_id=%s", (first[0],))
        assert int(cur.fetchone()["v"]) == 1
        cur.execute("SELECT COUNT(*) AS n FROM cs_cases")
        assert cur.fetchone()["n"] == 1
        cur.execute(
            "INSERT INTO cs_cases (request_id,account_id,external_id,source_direction,platform,waybill_no,"
            "problem_type,problem_text,scenario_id,suggestion_use,reply_text,prob_status,actor_id) "
            "VALUES (UUID(),'synthetic','another','received','yunda','another','催件','模拟问题',"
            "'urge','none','另一条合成示例','已处理','test')")
        assert _worker(database.database) == (first[0], 0)
        cur.execute("UPDATE cs_cases SET reply_text='新的合成示例' WHERE external_id='previous'")
        replacement = _worker(database.database)
        assert replacement[0] != first[0] and replacement[1] == 1
        assert _worker(database.database) == (replacement[0], 0)

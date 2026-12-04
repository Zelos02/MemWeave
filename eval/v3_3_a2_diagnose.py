"""Replay the observed A2 assistant texts against fixed local model replies."""

import argparse
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from memweave.config import Settings
from memweave.core.budget import TokenCounter
from memweave.core.compactor import Compactor
from memweave.core.memory import MemoryService
from memweave.llm import FakeEmbedding, ModelReply, json_text
from memweave.profiles import ProfileCatalog
from memweave.schemas import MemoryWrite, Scope, TokenUsage
from memweave.storage.qdrant_store import QdrantVectorStore
from memweave.storage.sqlite_store import SQLiteRepository
from memweave.worker.consolidation import ConsolidationWorker

from .qa_cross_domain import ACADEMIC


def stored_case(report, case_id):
    return next(row for row in report["cases"] if row["id"] == case_id)


def observe(path):
    report = json.loads(path.read_text(encoding="utf-8"))
    a2 = stored_case(report, "A2")
    details = a2["details"]
    exchange = details["synonym_correction"]
    return {
        "report": str(path), "suite_passed": report["passed"], "suite_failed": report["failed"],
        "reported_case_status": a2["status"], "failure": a2["failure"],
        "question": exchange["question"], "answer": exchange["answer"],
        "question_turn_id": exchange["user_turn_id"], "reserved": exchange["telemetry"]["reserved"],
        "slot_chain": details["slot_observation"]["chain"],
        "consolidation_usage": a2["provider_routes"]["consolidation"],
        "stored_model_responses": False,
    }


class ScriptedConsolidation:
    def __init__(self, extraction):
        self.extraction = extraction
        self.requests = []

    async def complete(self, messages, *, operation):
        payload = json.loads(messages[-1]["content"])
        self.requests.append({"operation": operation, "input": payload})
        if operation == "extract":
            value, quote = ACADEMIC.latest_value, ACADEMIC.correction
            if self.extraction == "unsupported_quote":
                quote = f"助手已确认{value}。"
            if self.extraction == "tentative_quote":
                value, quote = ACADEMIC.tentative_value, ACADEMIC.tentative
            candidates = [{
                "memory_type": "task_state", "visibility": "task", "slot_key": ACADEMIC.alias,
                "content": f"实验基线是 {value}", "value": value, "confidence": 0.95, "intent": "assert",
                "source_turn_id": payload["source_turn_id"], "source_turn_seq": payload["source_turn_seq"],
                "source_quote": quote,
            }]
            response = {"candidates": [] if self.extraction == "empty" else candidates}
        elif operation == "decide":
            baseline = next(item for item in payload["similar"] if item["slot_key"] == "baseline")
            response = {"action": "UPDATE", "target_memory_id": baseline["memory_id"],
                        "reason": "离线固定决策将候选别名指向已有基线槽。"}
        else:
            raise AssertionError(f"Unexpected local operation {operation}")
        return ModelReply(json_text(response), TokenUsage())


async def run_assistant_arm(path, source_rows, assistant, extraction, question):
    repo = SQLiteRepository(path / "diagnosis.db")
    repo.initialize()
    vectors = QdrantVectorStore(path / "qdrant")
    scope = Scope(**ACADEMIC.scope())
    model = ScriptedConsolidation(extraction)
    memory = MemoryService(repo, vectors, FakeEmbedding())
    count = TokenCounter()
    compactor = Compactor(repo, model, count, Settings(), 0)
    worker = ConsolidationWorker(memory, model, compactor, automatic=False, batch_size=6, idle_seconds=1)
    trace = []
    try:
        initial = repo.append_user_turn(scope, ACADEMIC.initial, count(ACADEMIC.initial))
        repo.finish_turn(scope, initial, "收到。", count("收到。"), enqueue=False)
        for row in source_rows:
            fields = {key: row[key] for key in ("slot_key", "visibility", "memory_type", "content", "value")}
            guard = repo.get_write_guard(scope, row["visibility"], row["memory_type"], row["slot_key"])
            await memory.write(scope, MemoryWrite(**fields, expected_version=guard.expected_version,
                                                  source_turn_id=initial.turn_id, source_turn_seq=initial.turn_seq),
                               task_state=True, created_by="sleep_worker")
        done_before = repo.job_counts()["done"]
        user = repo.append_user_turn(scope, question, count(question))
        repo.finish_turn(scope, user, assistant, count(assistant), profile_id=ACADEMIC.profile_id)
        state = await worker.drain(compact=False, trace=trace)
        assert state["done"] - done_before == state["processed"] == 1 and not state["failed"], state
        chain = [{key: getattr(row, key) for key in ("slot_key", "value", "status", "version", "source_turn_id")}
                 for row in repo.list_memories(scope, "history", slot_key="baseline")]
        updated = len(chain) == 2 and chain[-1]["source_turn_id"] == user.turn_id
        assert updated == (extraction == "explicit_candidate"), chain
        assert not repo.list_memories(scope, "history", slot_key=ACADEMIC.alias)
        return {"scripted_extraction": extraction, "persisted_update": updated, "slot_chain": chain,
                "requests": model.requests, "trace": trace}
    finally:
        vectors.close()
        repo.close()


async def run(output):
    report_dir = Path(__file__).parent
    first_path = report_dir / "qa_cross_domain_results_v3_2_release.json"
    retry_path = report_dir / "qa_cross_domain_results_v3_2_release_retry.json"
    first, retry = observe(first_path), observe(retry_path)
    assert first["question"] == retry["question"] == ACADEMIC.correction
    assert first["reserved"] == retry["reserved"]
    a1 = stored_case(json.loads(first_path.read_text(encoding="utf-8")), "A1")
    source_rows = a1["details"]["initial_state"]["data"]["memories"]
    profile = ProfileCatalog().resolve(ACADEMIC.profile_id)
    assistants = {"first_run": first["answer"], "retry": retry["answer"], "neutral_acknowledgment": "收到。"}
    configurations = [(name, response, ACADEMIC.correction) for name in assistants
                      for response in ("explicit_candidate", "empty")]
    configurations.extend([
        ("retry", "unsupported_quote", ACADEMIC.correction),
        ("neutral_acknowledgment", "tentative_quote", ACADEMIC.tentative),
    ])
    rows = []
    with TemporaryDirectory(prefix="memweave-v33-a2-") as folder:
        for index, (name, extraction, question) in enumerate(configurations):
            path = Path(folder) / str(index)
            path.mkdir()
            row = await run_assistant_arm(path, source_rows, assistants[name], extraction, question)
            rows.append({"assistant_variant": name, **row})
    report = {
        "case_id": "A2", "step": 0, "remote_requests": 0,
        "release_verdict": "BLOCK_STATE_WRITE_RELEASE_PENDING_CONSISTENCY",
        "historical_runs": {"first": first, "retry": retry},
        "frontend": {
            "finding": "验收用只读前台，聊天工具无法写入。后台从已完成的用户轮次独立入队，不把助手承诺当作写入事务的控制信号。",
            "known_canonical_slot": "baseline", "queried_alias": ACADEMIC.alias,
            "profile_canonical_alias": profile.canonical_slot(ACADEMIC.alias),
            "profile_declares_alias": profile.canonical_slot(ACADEMIC.alias) == "baseline",
            "prompt_boundary": "只读前台得到场景 instructions 和当前证据，完整场景键提示用于允许显式写入的前台和后台抽取。",
            "inference_limit": "两次回复都看到 baseline 而查不到同名独立键，并据此发起澄清。未保存模型内部原因，不能证明特定提示或词触发了澄清。",
            "confirmed_mismatch": "复跑前台明确承诺确认前不改，后台却把 baseline v1 置为 superseded 并写入 v2。现有 A2 断言只验证后台版本链。",
        },
        "backend": {
            "status": "live_assistant_text_causal_effect_unresolved",
            "finding": "助手自由文本被送入抽取请求用于消解指代，因而可能影响真实模型输出。抽取后验证读取的是用户原话。同一固定候选或空候选跨三种助手文本得到相同结果。",
            "historical_limit": "首跑的一次整理调用仅返回 6 个输出 Token，空候选和本地拒绝均未被历史日志排除。复跑的两个调用和真实版本链只能证明该次发生写入。",
            "offline_effect": "固定明确候选的三臂均经后台同槽更新，固定空候选的三臂均保留 v1。伪造原话与未确定提议两个负控均未写入。",
            "causal_limit": "离线模型回复由实验脚本固定，不测试真实抽取器对助手措辞的生成敏感性。",
        },
        "local_replay": {"model": "scripted replies; fake embeddings; no external services", "runs": rows},
        "patch_scope": "保留可选追踪。状态写入上线前需将前台展示与后台提交状态绑定并补一致性验收，此项独立于检索实验。",
    }
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("eval/v3_3_a2_diagnosis.json"))
    args = parser.parse_args()
    report = asyncio.run(run(args.output))
    print(f"A2 local controls: {len(report['local_replay']['runs'])}, remote requests: {report['remote_requests']}")


if __name__ == "__main__":
    main()

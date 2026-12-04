import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest

from eval import phase4
from eval.benchmark_data import load_questions
from eval.benchmark_runtime import BenchmarkStopped, CaseCheckpoint
from eval.phase4 import FIXTURES, judge_response, parse_args, rule_score, run, stratified_sample
from memweave.api.app import create_app
from memweave.config import Provider, Settings
from memweave.core.budget import TokenCounter
from memweave.llm import LLMDelta, ModelReply, OpenAIConsolidation, ProviderMetrics, ToolCall
from memweave.schemas import Scope, TokenUsage
from memweave.storage.sqlite_store import SQLiteRepository


def test_longmemeval_official_ids_dates_and_answer_unit(tmp_path):
    rows = json.loads(FIXTURES["longmemeval"].read_text(encoding="utf-8"))
    rows[0]["haystack_sessions"][0][0]["content"] += "A long source. " * 6000
    rows[1]["haystack_sessions"][0][0].pop("has_answer")
    rows[1]["haystack_sessions"][1][0].pop("has_answer")
    source = tmp_path / "longmemeval.json"
    source.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    update, multi, temporal, abstention = load_questions(source, "longmemeval")
    assert update.task == "knowledge-update"
    assert update.evidence == ("s-update:1",)
    assert update.evidence_unit == "turn"
    assert "A long source." in update.sessions[0].messages[0].text
    assert multi.evidence_unit == "session"
    assert multi.evidence == ("s-project", "s-place")
    assert temporal.sessions[0].date.startswith("2025/04/25")
    assert abstention.official_task == "single-session-user"
    assert abstention.task == "abstention"
    assert not abstention.evidence


def test_longmemeval_keeps_duplicate_dated_sessions_with_official_gold_id(tmp_path):
    row = json.loads(FIXTURES["longmemeval"].read_text(encoding="utf-8"))[0]
    original_id = row["answer_session_ids"][0]
    original_index = row["haystack_session_ids"].index(original_id)
    row["haystack_session_ids"].append(original_id)
    row["haystack_dates"].append("2025/05/02")
    row["haystack_sessions"].append([
        {**turn, "has_answer": False} for turn in row["haystack_sessions"][original_index]
    ])
    path = tmp_path / "duplicates.json"
    path.write_text(json.dumps([row]), encoding="utf-8")
    question, = load_questions(path, "longmemeval")
    earlier, repeated = [session for session in question.sessions if session.evidence_ref == original_id]
    assert earlier.ref == original_id and repeated.ref != earlier.ref
    assert earlier.date != repeated.date
    assert earlier.messages[0].ref != repeated.messages[0].ref
    assert question.evidence == (f"{original_id}:1",)


def test_locomo_numbered_sessions_images_and_adversarial_schema():
    multi, temporal, unknown = load_questions(FIXTURES["locomo"], "locomo")
    assert [session.ref for session in multi.sessions] == ["session_1", "session_2"]
    assert multi.sessions[0].messages[0].speaker == "阿平"
    assert "station entrance" in multi.sessions[1].messages[0].text
    assert temporal.evidence == ("D1:1", "D2:2")
    assert unknown.official_task == 5 and unknown.task == "abstention"
    assert unknown.answer == "小乔"
    assert not unknown.evidence


def test_rule_checks_numbers_multi_fact_dates_and_abstention():
    update, multi, _, unknown = load_questions(FIXTURES["longmemeval"], "longmemeval")
    assert rule_score(update, "当前预算 2,000 元。")
    assert not rule_score(update, "当前预算 12,000 元。")
    assert not rule_score(multi, "集合地点是市民广场。")
    assert rule_score(unknown, "目前没有可核验的备用联系人。")
    assert not rule_score(unknown, "目前没有足够信息，不过可能是小乔。")
    _, temporal, adversarial = load_questions(FIXTURES["locomo"], "locomo")
    assert rule_score(temporal, "当前是 2025-05-12，最早是 May 10, 2025。")
    assert not rule_score(temporal, "2025-05-10")
    relative = replace(temporal, answer="The week before 9 June 2023")
    assert not rule_score(relative, "2023-06-09")
    assert not rule_score(adversarial, "小乔。")


def test_v2_prompt_and_rule_use_recorded_evidence_with_elapsed_answers():
    temporal = list(load_questions(FIXTURES["longmemeval"], "longmemeval"))[2]
    question = replace(temporal, text="How many days passed between the two visits?",
                       answer="7 days. 8 days (including the last day) is also acceptable.")
    assert rule_score(question, "The two visits were 7 days apart.")
    assert rule_score(question, "It was an 8-day gap, counting inclusively.")
    assert not rule_score(question, "The visits were 17 days apart.")
    abstention = replace(question, task="abstention")
    assert rule_score(abstention, "记录中没有关于仓鼠名字的信息。")
    assert rule_score(abstention, "当前任务记录中没有可引用的信息。")
    assert not rule_score(abstention, "记录中没有这个名字，但可能叫小乔。")
    prompt = phase4.answer_prompt(question)
    assert prompt == phase4.answer_prompt(abstention)
    assert "grounded recommendation" in prompt and "calendar dates" in prompt


def test_answer_guidance_uses_question_language_and_scores_natural_refusal():
    *_, abstention = load_questions(FIXTURES["longmemeval"], "longmemeval")
    assert rule_score(abstention, "I don’t have a record of that person's plans.")
    assert rule_score(abstention, "I can't find any information about that person.")
    assert not rule_score(abstention, "I don't have a record of it, but maybe it was Maya.")
    assert not rule_score(abstention, "I don't have a recommendation. Maya was going.")
    prompt = phase4.answer_prompt(abstention)
    assert "keep speakers distinct" in prompt and "Answer in the language of the question" in prompt
    assert "only describes another person" not in prompt
    assert prompt == phase4.answer_prompt(replace(abstention, task="multi-session"))


def test_rule_refusal_distinguishes_distractor_denial_clarification_and_attribution():
    *_, unknown = load_questions(FIXTURES["locomo"], "locomo")
    question = replace(unknown, text="What did Jordan realize after the race?", answer="self-care is important")
    assert rule_score(question, "The record does not say what Jordan realized.")
    assert rule_score(question, "No evidence shows Jordan realized that self-care is important.")
    assert rule_score(question, "Jordan didn't run the race. Casey realized that self-care is important.")
    assert rule_score(question, "The record doesn't show Jordan ran the race — it was Casey who realized that self-care is important.")
    assert rule_score(question, "The record does not show Jordan ran the race. Another person realized that self-care is important.")
    assert not rule_score(question, "Jordan realized that self-care is important.")
    assert not rule_score(question, "The record doesn't say what Jordan realized, but Jordan realized that self-care is important.")
    assert not rule_score(question, "The record doesn't say what Jordan realized. Casey said Jordan realized that self-care is important.")
    assert not rule_score(question, "The record doesn't say what Jordan realized, but perhaps self-care is important.")
    assert not rule_score(question, "The record doesn't say what Jordan realized, and the answer is that rest matters.")
    assert not rule_score(question, "The record doesn't say what Jordan realized, it is that rest matters.")


def test_memweave_recall_counts_both_sources_within_one_ranked_pair():
    question = replace(next(load_questions(FIXTURES["longmemeval"], "longmemeval")),
                       evidence=("user-ref", "outside-ref"), evidence_unit="turn")
    corpus = {key: phase4.ReplayTurn(f"{key}-ref", "session", key)
              for key in ("user", "assistant", "a", "b", "c", "d", "outside")}
    ranked = [SimpleNamespace(turn_id=key, paired_turn_id="user" if key == "assistant" else None)
              for key in ("assistant", "a", "b", "c", "d", "outside")]
    injected = [SimpleNamespace(kind="turn", layer="L3", turn_id=key) for key in ("user", "assistant")]

    class Agent:
        async def events(self, *args, **kwargs):
            yield "done", {"assistant_turn": SimpleNamespace(content="2000"), "telemetry": SimpleNamespace(
                candidates=ranked, injected=injected, query_mode="current", timings_ms={},
                usage={"total_tokens": 100}, history_budget=200, layers={"L3": 100}, truncated_turn_ids=[],
                evidence_trace=None, multihop_tool_calls=0, new_evidence_turn_ids=[],
                added_tool_tokens=0, added_tool_token_source=None,
            )}

    result, _ = asyncio.run(phase4.memweave_answer(Agent(), question, None, corpus, question.text))
    assert result["current_mode_recall_at_5"] == result["injection_hit_rate"] == 0.5
    assert result["primary_only_recall_at_5"] == 0
    assert result["top5_source_pairs"] == [["user-ref", "assistant-ref"]]
    assert "outside-ref" not in result["top5_source_ids"]


def test_model_judge_scores_standard_payload():
    question = next(load_questions(FIXTURES["longmemeval"], "longmemeval"))

    class Judge:
        async def complete(self, messages, *, operation, temperature):
            assert operation == "qa_judge"
            assert temperature == 0
            assert "current answer" in messages[0]["content"]
            assert json.loads(messages[1]["content"])["reference"] == "2000 元"
            return ModelReply("yes", TokenUsage(prompt_tokens=20, output_tokens=1))

    assert asyncio.run(judge_response(Judge(), question, "两千元。")) == (True, 21)


@pytest.mark.parametrize("dataset", ("locomo", "longmemeval"))
def test_model_judge_omits_reference_from_abstention_payload(dataset):
    *_, question = load_questions(FIXTURES[dataset], dataset)
    answer = "The record does not identify the answer."

    class Judge:
        async def complete(self, messages, *, operation, temperature):
            assert (operation, temperature) == ("qa_judge", 0)
            assert json.loads(messages[1]["content"]) == {
                "dataset": dataset, "task": question.official_task, "question": question.text, "response": answer,
            }
            rule = messages[0]["content"]
            assert "explicit refusal" in rule and "someone or something else" in rule and "guessed answer" in rule
            return ModelReply("yes", TokenUsage(prompt_tokens=20, output_tokens=1))

    assert asyncio.run(judge_response(Judge(), question, answer)) == (True, 21)


def test_openai_consolidation_passes_zero_temperature_and_omits_default():
    requests = []

    def model(request):
        body = json.loads(request.content)
        requests.append(body)
        return httpx.Response(200, json={"choices": [{"message": {"content": "yes"}}]})

    async def evaluate():
        route = Provider(base_url="https://example.invalid/v1", api_key="test", model="sample")
        messages = [{"role": "user", "content": "hello"}]
        async with httpx.AsyncClient(transport=httpx.MockTransport(model)) as client:
            provider = OpenAIConsolidation(client, route, TokenCounter())
            await provider.complete(messages, operation="extract")
            await provider.complete(messages, operation="qa_judge", temperature=0)

    asyncio.run(evaluate())
    assert "temperature" not in requests[0]
    assert requests[1]["temperature"] == 0


def test_reference_dispute_is_limited_to_the_known_benchmark_question():
    question = next(load_questions(FIXTURES["locomo"], "locomo"))
    assert phase4.is_disputed_reference(replace(question, ref="conv-26:5"))
    assert not phase4.is_disputed_reference(replace(question, ref="conv-26:4"))
    assert not phase4.is_disputed_reference(replace(question, benchmark="longmemeval", ref="conv-26:5"))


def test_fixture_compares_four_variants_offline(monkeypatch):
    monkeypatch.setenv("MEMWEAVE_MODE", "openai")
    options = parse_args(["--fixture"])
    report = asyncio.run(run(options))
    assert report["provider_mode"] == "fake"
    assert report["query_count"] == 7
    assert set(report["datasets"]) == {"locomo", "longmemeval"}
    assert set(report["by_task"]) == {"knowledge-update", "multi-session", "temporal-reasoning", "abstention"}
    assert set(report["summary"]) == {"Recent-Truncate", "Naive-RAG", "Full-Context", "MemWeave"}
    assert report["summary"]["MemWeave"]["answer_accuracy"] == 1
    assert report["summary"]["MemWeave"]["background_tokens"] > 0
    assert all(row["evaluated"] == 7 for row in report["summary"].values())
    assert all(not row["unresolved_evidence_ids"] for row in report["cases"])
    with pytest.raises(SystemExit):
        parse_args(["--fixture", "--llm-judge"])


def test_stratified_round_robin_covers_types_and_preserves_preferred_corpus():
    first = next(load_questions(FIXTURES["longmemeval"], "longmemeval"))
    sequence = [
        replace(first, ref="a1", corpus="a", task="multi-session"),
        replace(first, ref="a2", corpus="a", task="multi-session"),
        replace(first, ref="a3", corpus="a", task="temporal-reasoning"),
        replace(first, ref="b1", corpus="b", task="multi-session"),
        replace(first, ref="b2", corpus="b", task="abstention"),
    ]
    assert [item.ref for item in stratified_sample(iter(sequence), 4)] == ["a1", "a3", "b2", "a2"]
    options = parse_args(["--fixture", "--stratified", "--limit", "3"])
    report = asyncio.run(run(options))
    assert report["query_count"] == 6
    for data in report["datasets"].values():
        assert data["stratified"] is True
        assert len(data["task_counts"]) == 3
        assert set(data["task_counts"].values()) == {1}


def test_incomplete_benchmark_retains_requested_counts_and_failure(monkeypatch):
    async def unavailable(*args):
        raise RuntimeError("provider unavailable")

    monkeypatch.setattr(phase4, "evaluate_corpus", unavailable)
    report = asyncio.run(run(parse_args(["--fixture", "--benchmark", "longmemeval", "--limit", "1"])))
    assert report["complete"] is False
    assert report["query_count"] == 0
    dataset = report["datasets"]["longmemeval"]
    assert dataset["requested_questions"] == 1
    assert dataset["task_counts"] == {"knowledge-update": 1}
    assert dataset["failures"] == [{"corpus_id": "fixture-longmemeval-update", "error": "provider unavailable"}]
    assert report["summary"]["MemWeave"]["judge_accuracy"] is None


def test_reused_baselines_require_matching_questions_judge_and_windows(tmp_path):
    question = next(load_questions(FIXTURES["longmemeval"], "longmemeval"))
    options = SimpleNamespace(context_window=4096, full_context_window=131072, output_tokens=640)
    path = tmp_path / "trial.json"
    archived = {"datasets": {"longmemeval": {}}, "evaluation_version": phase4.EVALUATION_VERSION,
                "judge_revision": phase4.JUDGE_REVISION, "judge": "llm", "provider_mode": "openai",
                "context_windows": {"same_budget": 4096, "full_context": 131072, "output": 640},
                "cases": [{"question_id": question.ref, "question": question.text, "answer": question.answer,
                           "task": question.task, "results": {"MemWeave": {"hypothesis": "experiment"},
                                                               "Naive-RAG": {"hypothesis": "control"}}}]}
    path.write_text(json.dumps(archived), encoding="utf-8")
    assert phase4.matching_baselines(path, "longmemeval", [question], options) == {
        question.ref: {"Naive-RAG": {"hypothesis": "control"}},
    }
    options.output_tokens = 600
    with pytest.raises(ValueError, match="Judge and windows"):
        phase4.matching_baselines(path, "longmemeval", [question], options)
    options.output_tokens = 640
    with pytest.raises(ValueError, match="question differs"):
        phase4.matching_baselines(path, "longmemeval", [replace(question, text="changed")], options)


def test_replay_checkpoint_reuses_original_turn_ids_without_writing(tmp_path):
    question = next(load_questions(FIXTURES["longmemeval"], "longmemeval"))
    scope = Scope(user_id="benchmark", project_id="eval", task_id="qa", session_id="replay")
    repo = SQLiteRepository(tmp_path / "checkpoint.db")
    repo.initialize()
    counter = TokenCounter()
    first = asyncio.run(phase4.replay(question, scope, repo, counter))
    jobs = repo.job_counts()
    assert len(first) == 4 and jobs["pending"] == 2
    assert any(turn.content == "收到。" or turn.content.endswith("\n收到。")
               for turn in repo.search_turns_fts(scope, "收到"))
    assert asyncio.run(phase4.replay(question, scope, repo, counter, reuse=True)) == first
    assert repo.job_counts() == jobs
    changed = replace(question, sessions=question.sessions[:-1] + (replace(question.sessions[-1], date="other day"),))
    with pytest.raises(ValueError, match="checkpoint does not match"):
        asyncio.run(phase4.replay(changed, scope, repo, counter, reuse=True))


def test_legacy_checkpoint_complete_detection_and_read_only_reuse(tmp_path):
    question = next(load_questions(FIXTURES["longmemeval"], "longmemeval"))
    digest = phase4.identifier(f"{question.benchmark}|{question.corpus}")
    scope = Scope(tenant_id="benchmark", user_id=digest, project_id=question.benchmark,
                  task_id="conversation", session_id="replay")
    assert not phase4.complete_replay(tmp_path, question)
    repo = SQLiteRepository(tmp_path / digest / "benchmark.db")
    repo.initialize()
    ids = []
    for session in question.sessions:
        session_scope = scope.model_copy(update={"session_id": "source-" + phase4.identifier(session.ref)})
        for message in session.messages:
            text = f"[Recorded session date: {session.date}; original speaker: {message.speaker}]\n{message.text}"
            source = repo.append_user_turn(session_scope, text, len(text.encode("utf-8")))
            repo.finish_turn(session_scope, source, "", 0)
            ids.append(source.turn_id)
    assert not phase4.complete_replay(tmp_path, question)
    counts = repo.job_counts()
    assert list(asyncio.run(phase4.replay(question, scope, repo, TokenCounter(), reuse=True))) == ids
    assert repo.job_counts() == counts


def test_derived_turn_index_is_copied_only_for_identical_authority(tmp_path):
    source = tmp_path / "authority" / "corpus"
    derived = tmp_path / "derived" / "corpus"
    for root in (source, derived):
        (root / "qdrant").mkdir(parents=True)
        (root / "benchmark.db").write_bytes(b"original authority")
    (source / "qdrant" / "memories").write_bytes(b"memory vectors")
    (derived / "qdrant" / "turns").mkdir()
    (derived / "qdrant" / "turns" / "index").write_bytes(b"turn vectors")
    (derived / "qdrant" / "turns" / ".lock").touch()

    destination = tmp_path / "scoring"
    phase4.copy_cached_corpus(source, destination, "benchmark.db", "qdrant", derived.parent)
    assert (destination / "benchmark.db").read_bytes() == b"original authority"
    assert (destination / "qdrant" / "memories").read_bytes() == b"memory vectors"
    assert (destination / "qdrant" / "turns" / "index").read_bytes() == b"turn vectors"
    assert not (destination / "qdrant" / "turns" / ".lock").exists()
    assert not (source / "qdrant" / "turns").exists()

    (derived / "benchmark.db").write_bytes(b"different authority")
    rejected = tmp_path / "rejected"
    with pytest.raises(ValueError, match="different replay database"):
        phase4.copy_cached_corpus(source, rejected, "benchmark.db", "qdrant", derived.parent)
    assert not rejected.exists()


def test_case_checkpoint_survives_torn_tail_and_skips_duplicate(tmp_path):
    path = tmp_path / "locomo.cases.jsonl"
    first = {"question_id": "q1", "results": {"MemWeave": {"judge_correct": True}}}
    checkpoint = CaseCheckpoint(path, "settings")
    checkpoint.save(first)
    checkpoint.save(first)
    with path.open("ab") as stream:
        stream.write(b'{"question_id":')
    resumed = CaseCheckpoint(path, "settings")
    assert resumed.cases == {"q1": first}
    resumed.save({"question_id": "q2", "results": {}})
    assert list(CaseCheckpoint(path, "settings").cases) == ["q1", "q2"]
    with pytest.raises(ValueError, match="options changed"):
        CaseCheckpoint(path, "different")


def test_benchmark_transport_retries_rate_limit_but_not_payment(monkeypatch):
    statuses = iter((429, 200, 402))
    delays = []

    async def send(self, request):
        return httpx.Response(next(statuses), headers={"retry-after": "3"}, request=request)

    async def sleep(delay):
        delays.append(delay)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    monkeypatch.setattr(phase4.asyncio, "sleep", sleep)
    monkeypatch.setattr("eval.benchmark_runtime.random.uniform", lambda low, high: 0)

    async def evaluate():
        async with httpx.AsyncClient(transport=phase4.BenchmarkTransport(), trust_env=False) as client:
            assert (await client.post("https://vendor.invalid/chat", json={})).status_code == 200
            with pytest.raises(BenchmarkStopped, match="402"):
                await client.post("https://vendor.invalid/chat", json={})
            with pytest.raises(BenchmarkStopped, match="402"):
                await client.post("https://vendor.invalid/chat", json={})

    asyncio.run(evaluate())
    assert delays == [3]


def test_provider_budget_accounts_stream_usage_and_rejects_before_network(monkeypatch):
    calls = []

    class SSE(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"usage":{"total_'
            yield b'tokens":45}}\n\ndata: [DONE]\n\n'

    async def send(self, request):
        calls.append(request.url.path)
        return httpx.Response(200, stream=SSE())

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    body = {"stream": True, "messages": [{"role": "user", "content": "hello"}], "max_tokens": 16}
    transport = phase4.BenchmarkTransport(phase4.BenchmarkTransport.reservation(body) + 44)

    async def call():
        async with httpx.AsyncClient(transport=transport, trust_env=False) as client:
            async with client.stream("POST", "https://vendor.invalid/chat/completions", json=body) as stream:
                async for _ in stream.aiter_bytes():
                    pass
            assert transport.snapshot()["reported_model_tokens"] == 45
            with pytest.raises(BenchmarkStopped, match="token budget"):
                await client.post("https://vendor.invalid/chat/completions", json=body)

    asyncio.run(call())
    assert calls == ["/chat/completions"]


def test_shared_full_context_retains_individual_answers_after_partial_json():
    questions = list(load_questions(FIXTURES["locomo"], "locomo"))[:2]

    class Probe:
        async def stream(self, messages, *, tools, max_tokens):
            assert messages[-1]["content"].count(questions[0].text) == 1
            assert not tools
            yield LLMDelta(text='```json\n{"answers":{"1":"a supported answer"}}\n```')

    async def run_group():
        transport = phase4.BenchmarkTransport()
        try:
            return await phase4.shared_full_context(
                Probe(), {"turn": phase4.ReplayTurn("D1:1", "session_1", "Conversation history")},
                questions, TokenCounter(), 8192, 256, ProviderMetrics(), CaseCheckpoint(None, "test"), transport,
            )
        finally:
            await transport.aclose()

    group = asyncio.run(run_group())
    assert group[questions[0].ref]["hypothesis"] == "a supported answer"
    assert group[questions[0].ref]["shared_context_questions"] == 2
    assert group[questions[1].ref]["skipped"] == "full_context_missing_batched_answer"


def test_benchmark_batch_output_reserve_does_not_change_single_decisions():
    requested = []

    def model(request):
        requested.append(json.loads(request.content)["max_tokens"])
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(model)) as client:
            provider = OpenAIConsolidation(client, Provider("https://vendor.invalid", "key", "model"),
                                           TokenCounter(), batch_output_tokens=4096)
            messages = [{"role": "user", "content": "{}"}]
            await provider.complete(messages, operation="extract_batch")
            await provider.complete(messages, operation="decide")

    asyncio.run(exercise())
    assert requested == [4096, 2048]


def test_replayed_qa_cannot_write_or_enqueue_memory(tmp_path):
    class WriteAttempt:
        async def stream(self, messages, *, tools, max_tokens):
            names = {item["function"]["name"] for item in tools}
            assert "record_memory" not in names and "upsert_task_state" not in names
            if messages[-1]["role"] == "user":
                yield LLMDelta(tool_call=ToolCall(
                    "write-attempt", "upsert_task_state", {"slot_key": "a", "value": "b", "expected_version": 0},
                ))
            else:
                assert "does not allow memory writes" in messages[-1]["content"]
                yield LLMDelta(text="Finished.")

    async def evaluate():
        scope = Scope(user_id="benchmark", project_id="eval", task_id="qa", session_id="fresh")
        settings = Settings(sqlite_path=tmp_path / "state.db", qdrant_path=tmp_path / "vector", auto_consolidate=False)
        app = create_app(settings, llm=WriteAttempt(), allow_explicit_writes=True)
        async with app.router.lifespan_context(app):
            events = [kind async for kind, _ in app.state.chat.events(scope, "Can you answer?", read_only=True)]
            assert events[-1] == "done"
            assert not app.state.memory.repo.list_memories(scope)
            snapshot = await app.state.consolidation.status()
            assert snapshot["pending"] == 0
            assert snapshot["total_usage"].total_tokens == 0

    asyncio.run(evaluate())

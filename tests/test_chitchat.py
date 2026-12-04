import asyncio
import json

from memweave.api.app import create_app
from memweave.config import Settings
from memweave.core.write_policy import is_chitchat_turn
from memweave.llm import FakeConsolidator
from memweave.schemas import Scope


def test_chitchat_allowlist_preserves_short_assertions_questions_and_identifiers():
    for content in (
        "好的。", "收到！", "谢谢", "不客气", "哈哈哈", "晚安", "再见",
        "OK.", "Thank you!", "Sounds good...", "Got it!", "Good morning",
        "[Recorded session date: 5 May, 2023; original speaker: Melanie]\nAwesome!",
    ):
        assert is_chitchat_turn(content), content

    for content in (
        "预算 2000", "不用脚注", "改用 Go", "撤销约束", "不要脚注", "决定用 PostgreSQL", "不再喝咖啡",
        "Thanks, prefer Go", "Sounds good, deadline Friday", "OK, change it", "OK?", "Can I?",
        "Thanks $20", "cool_001", "OK.md", ".ok", "ok;", "`ok`", "./ok", "OK /tmp", "ok()",
        "[Recorded session date: 5 May, 2023; original speaker: user]\n好的，预算 2000。",
    ):
        assert not is_chitchat_turn(content), content


def test_compound_greetings_only_skip_if_the_entire_short_turn_is_social():
    for content in (
        "Hey! How have you been?", "That sounds awesome, thanks!", "Hi, good to see you!",
        "你好呀！最近好吗？", "太棒了，谢谢。", "Thanks, Melanie! Your kind words mean a lot.",
        "[Recorded session date: 5 May, 2023; original speaker: Caroline]\nHey Mel! Good to see you! How have you been?",
    ):
        assert is_chitchat_turn(content), content

    for content in (
        "Hey Mel! How's your adoption going?", "That sounds awesome, Mel graduated.", "Hi! Shall we meet on Friday?",
        "Hey! How have you been? Call Pat.", "Cool! Got any fav tunes?", "谢谢。她已到家。", "太棒了，改用 Go。",
        "Hey Build_2! Good to see you!", "Hey! 2025", "谢谢！￥100", "Good to see you! " * 3,
    ):
        assert not is_chitchat_turn(content), content


def test_all_chitchat_and_mixed_worker_batches_preserve_raw_search(tmp_path):
    class ConsolidationProbe(FakeConsolidator):
        def __init__(self):
            super().__init__()
            self.calls = []

        async def complete(self, messages, *, operation):
            result = await super().complete(messages, operation=operation)
            self.calls.append((operation, json.loads(messages[-1]["content"]), result.usage.total_tokens))
            return result

    scope = Scope(user_id="u", project_id="p", task_id="t", session_id="s")
    model = ConsolidationProbe()
    setup = Settings(sqlite_path=tmp_path / "worker.db", qdrant_path=tmp_path / "vectors", batch_max_turns=8)
    app = create_app(setup, consolidation=model, start_worker=False)

    async def run():
        async with app.router.lifespan_context(app):
            repo = app.state.memory.repo

            def queue(text, answer):
                user = repo.append_user_turn(scope, text, len(text))
                assistant = repo.finish_turn(scope, user, answer, len(answer))
                return user, assistant

            greetings = [*queue("你好呀！最近好吗？", "嗯"), *queue("That sounds awesome, thanks!", "不客气。")]
            idle_status = await app.state.consolidation.drain(compact=False)
            assert (idle_status["done"], idle_status["failed"], idle_status["usage"].total_tokens) == (2, 0, 0)
            assert model.calls == []
            assert repo.get_visible_turns(scope, [turn.turn_id for turn in greetings]) == greetings
            assert repo.search_turns_fts(scope, "Thanks") == [greetings[2]]
            vectors = app.state.memory.vectors.get_turn_vectors(scope, [turn.turn_id for turn in greetings])
            assert set(vectors) == {turn.turn_id for turn in greetings}

            queue("好的。", "收到。")
            budget, _ = queue("预算 2000。", "收到。")
            queue("晚安。", "再见！")
            deadline, _ = queue("项目代号是 BUILD-77。", "收到。")
            mixed_status = await app.state.consolidation.drain(compact=False)
            assert (mixed_status["done"], mixed_status["failed"]) == (6, 0)
            extraction = [payload for operation, payload, _ in model.calls if operation.startswith("extract")]
            assert len(extraction) == 1
            assert [item["source_turn_id"] for item in extraction[0]["turns"]] == [budget.turn_id, deadline.turn_id]
            assert mixed_status["usage"].total_tokens == sum(tokens for _, _, tokens in model.calls)
            assert repo.list_memories(scope, slot_key="budget")[0].value == 2000

    asyncio.run(run())

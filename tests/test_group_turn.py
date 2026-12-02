"""一轮群消息的各段可以单独驱动：收件 → 分诊 → 计划 → 生成与投递 → 落账。

整条路的行为由别的测试钉着（都走真实的 handle_group_msg）；这里只钉段与段之间的约定 ——
收件时冻结的现场之后不变、每段把结论写回 GroupTurn、哪一段说「到此为止」后面就不再跑。
"""
import os
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import archive as archive_mod
import bot
import config
import delivery
import interactions
import naming
import runtime
import storage
from regular import decisions
from test_triage import body_for

G = "GID_TURN_STAGES"
A = "USER_TURN_A"
B = "USER_TURN_B"
ROBOT = SimpleNamespace(id="BOT_TURN_STAGES", name="regular")


def _message(text, *, sender=A):
    return SimpleNamespace(
        id="msg-" + os.urandom(5).hex(), content=text, group_openid=G,
        author=SimpleNamespace(member_openid=sender), mentions=[], timestamp=None, attachments=[],
        reply=AsyncMock(return_value={"id": "rcpt-" + os.urandom(3).hex()}))


class BackgroundSelectionTest(unittest.TestCase):
    """挑背景行、渲染成 context_hint：两个不依赖闭包的函数。"""

    def setUp(self):
        self.now = time.time()

    def _row(self, sender, text, ago):
        return {"sender": sender, "text": text, "time": self.now - ago, "message_id": text}

    def test_keeps_the_latest_rows_and_drops_stale_and_current(self):
        history = [self._row(B, "十二天前", config.GROUP_BUFFER_TTL_SECONDS + 60),
                   self._row(B, "一", 40), self._row(B, "二", 30),
                   self._row(A, "眼前这句", 20), self._row(B, "三", 10)]
        picked = bot._pick_background(history, "眼前这句", 2, self.now)
        self.assertEqual([row["text"] for row in picked], ["二", "三"])

    def test_every_speaker_sees_the_same_recent_rows(self):
        """2026-11-16：背景条数不看交情，谁来问都看同样的最近几句（生人发的图也就不会被挤出去）。"""
        history = [self._row(A, "[图片：一只橘猫]", 50), self._row(B, "一", 40), self._row(B, "二", 30)]
        picked = bot._pick_background(history, "这张怎么样", config.GROUP_BUFFER_SIZE, self.now)
        self.assertEqual([row["text"] for row in picked], ["[图片：一只橘猫]", "一", "二"])

    def test_render_labels_speakers_and_interleaves_its_own_lines(self):
        rows = [self._row(A, "我先说", 30), self._row(B, "我接一句", 10)]
        own = [{"time": self.now - 20, "text": "它夹在中间说的"},
               {"time": self.now + 5, "text": "收件以后才说的"}]
        hint = bot._render_background(G, A, rows, own, until=self.now, now=self.now)
        self.assertEqual(hint.splitlines(), [
            bot._BG_PREAMBLE, "- 当前说话人：我先说", "- 你：它夹在中间说的",
            "- 其他群友（一位群友）：我接一句"])

    def test_render_shows_delivery_medium_and_recipient_of_recent_replies(self):
        rows = [self._row(A, "给报站加点气势", 30), self._row(A, "可以", 5)]
        own = [
            {"time": self.now - 25, "text": "列车到站！", "medium": "voice", "user": B},
            {"time": self.now - 10, "text": "我来个广播腔？", "user": A},
            {"time": self.now - 8, "text": "各位旅客", "medium": "voice", "user": A,
             "status": "unconfirmed"},
        ]
        hint = bot._render_background(G, A, rows, own, until=self.now, now=self.now)
        self.assertEqual(hint.splitlines()[1:], [
            "- 当前说话人：给报站加点气势",
            "- 你（回另一位群友）：语音已送达：列车到站！",
            "- 你（文字已送达，回当前说话人）：我来个广播腔？",
            "- 你：语音送达未确认，勿重复发送：各位旅客",
            "- 当前说话人：可以",
        ])
        self.assertNotIn(A, hint)
        self.assertNotIn(B, hint)

    def test_render_without_rows_is_empty(self):
        self.assertEqual(bot._render_background(G, A, [], [{"time": self.now, "text": "它说过话"}],
                                                until=self.now, now=self.now), "")


class GroupTurnStagesTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.archive = archive_mod.MessageArchive(self._tmp.name, keep_days=0)
        self.addCleanup(self.archive.close)
        self.log = interactions.InteractionLog(
            os.path.join(self._tmp.name, "ix"), enabled=True, keep_days=0)
        self.addCleanup(self.log.close)
        self.model = AsyncMock(return_value="（模型应答）")
        for target, name, value in (
                (runtime, "STATE", storage.StateStore(os.path.join(self._tmp.name, "state.json"))),
                (runtime, "INTERACTIONS", self.log),
                (runtime, "ARCHIVE", self.archive),
                (runtime, "FEEDBACK", decisions.FeedbackTracker(120.0, 180.0)),
                (runtime, "SESSIONS", storage.SessionStore(
                    max_turns=config.CONTEXT_MAX_TURNS, max_chars=config.CONTEXT_MAX_CHARS,
                    ttl=config.CONTEXT_TTL_SECONDS)),
                (decisions.providers, "call_decision", AsyncMock(return_value=None)),
                (bot, "SENDER", delivery.Sender(fallback=bot._blocked_reply)),
                (runtime, "GROUP_BUCKET", storage.TokenBucket(
                    config.GROUP_RATE_CAPACITY, config.GROUP_RATE_REFILL_SECONDS)),
                (runtime.KNOWLEDGE, "render", lambda *a, **k: ""),
                (bot, "call_model", self.model),
                (config, "SEARCH_ENABLED", False),
                (config, "DECISION_ENABLED", True),
                (config, "BANTER_BURST_SECONDS", 0.0)):
            ctx = patch.object(target, name, value)
            ctx.start()
            self.addCleanup(ctx.stop)
        self.addCleanup(lambda: bot.group_buffers.pop(G, None))
        self.addCleanup(lambda: bot.own_lines.pop(G, None))
        self.addCleanup(lambda: bot.group_last_random_reply.pop(G, None))
        self.addCleanup(bot.processed_msg_ids.clear)
        for member in (A, B):
            self.addCleanup(lambda m=member: runtime.RELATIONS.records.pop(f"{G}|{m}", None))

    async def _through_plan(self, message, *, is_at=False):
        turn = bot._receive(message, is_at, ROBOT)
        self.assertTrue(await bot._admit(turn))
        self.assertFalse(await bot._local_command(turn))
        await bot._triage(turn)
        return turn, await bot._plan(turn)

    def test_stage_table_lists_the_stages_in_order(self):
        self.assertEqual([stage.__name__ for stage in bot.GROUP_TURN_STAGES], [
            "_receive", "_admit", "_assess", "_local_command", "_triage", "_claim_floor",
            "_plan_lookup", "_plan_scene", "_plan_notes", "_plan", "_respond", "_settle"])

    def test_receive_drops_duplicates_and_unreadable_messages(self):
        message = _message("在吗")
        self.assertIsNotNone(bot._receive(message, False, ROBOT))
        self.assertIsNone(bot._receive(message, False, ROBOT), "同一条消息投递两次只算一轮")
        self.assertIsNone(bot._receive(_message(""), False, ROBOT), "读不出人话又没叫它：这一轮不存在")

    def test_receive_reads_how_it_was_called(self):
        name = naming.bot_name()
        named = bot._receive(_message(f"{name} 今天吃什么"), False, ROBOT)
        self.assertEqual((named.at_bot, named.named, named.is_at), (False, True, True))
        at = bot._receive(_message("今天吃什么"), True, ROBOT)
        self.assertEqual((at.at_bot, at.named, at.is_at), (True, False, True))
        plain = bot._receive(_message("今天吃什么"), False, ROBOT)
        self.assertEqual((plain.at_bot, plain.named, plain.is_at), (False, False, False))
        self.assertEqual(plain.session_id, f"{G}_{A}")

    async def test_scene_frozen_at_receipt_ignores_what_arrives_later(self):
        first = bot._receive(_message("早上好", sender=B), False, ROBOT)
        await bot._admit(first)
        turn = bot._receive(_message("今天吃什么"), True, ROBOT)
        self.assertEqual([row["text"] for row in turn.history_at_receipt], ["早上好"])
        await bot._admit(turn)
        await bot._admit(bot._receive(_message("我先插一句", sender=B), False, ROBOT))
        self.assertEqual([row["text"] for row in bot.group_buffers[G]],
                         ["早上好", "今天吃什么", "我先插一句"])
        self.assertEqual([row["text"] for row in turn.history_at_receipt], ["早上好"],
                         "收件以后进群的话不改写它当时面对的现场")

    async def test_cancel_all_reminders_ends_the_turn_before_it_reaches_the_scene(self):
        turn = bot._receive(_message("停止所有定时任务"), True, ROBOT)
        self.assertTrue(bot.is_cancel_all_reminders(turn.user_input))
        self.assertFalse(await bot._admit(turn))
        self.assertNotIn(G, bot.group_buffers, "命令留痕在归档里，不进群聊背景")

    async def test_direct_address_plans_a_reply_from_the_frozen_scene(self):
        await bot._admit(bot._receive(_message("早上好", sender=B), False, ROBOT))
        turn, planned = await self._through_plan(_message("今天吃什么"), is_at=True)
        self.assertTrue(planned)
        self.assertEqual((turn.should_reply, turn.unprompted), (True, False))
        self.assertEqual(turn.user_text, "今天吃什么")
        self.assertIn("- 其他群友（一位群友）：早上好", turn.context_hint)
        kwargs = turn.reply_kwargs
        self.assertEqual(kwargs["context_hint"], turn.context_hint)
        self.assertEqual(kwargs["received_at"], turn.receipt_time)
        self.assertIs(kwargs["history_snapshot"], turn.session_at_receipt)
        self.assertEqual([row["text"] for row in kwargs["history"]], ["早上好", "今天吃什么"])
        self.assertFalse(kwargs["unprompted"])
        self.model.assert_not_awaited()   # 到计划为止一次模型都没调

    async def test_provocation_overrides_playful_and_carries_residual_only_to_provoker(self):
        call_decision = decisions.providers.call_decision
        call_decision.return_value = {"answers": [
            {"name": "toward_bot", "type": "choice", "choice": "hostile"},
            {"name": "request_kind", "type": "choice", "choice": "playful",
             "confidence": 0.95,
             "probabilities": [
                 {"value": "playful", "probability": 0.95},
                 {"value": "sincere", "probability": 0.02},
                 {"value": "not_request", "probability": 0.03},
             ]},
        ]}
        runtime.RELATIONS.get(G, A)["score"] = 90
        runtime.RELATIONS.get(G, A)["interactions"] = 20
        with patch.dict(bot.activation._mood_state, {"v": 0.6, "ts": time.time()}):
            first, planned = await self._through_plan(_message("你真是个废物，写篇检讨书呗"), is_at=True)
            self.assertTrue(planned)
            self.assertFalse(first.history_at_receipt)
            self.assertFalse(first.reply_kwargs["playful_request"])
            self.assertNotIn("心情不错", first.reply_kwargs["state_note"])
            self.assertIn("这轮态度", first.reply_kwargs["attitude_note"])
            self.assertNotIn("说话的分寸", first.reply_kwargs["relation_note"])
            outcome = await bot._respond(first)
            prompts = self.model.await_args.args[0]
            self.assertNotIn("这轮态度", str(prompts[0]))
            tail = str(prompts[-1])
            self.assertIn("这轮态度", tail)
            self.assertLess(tail.index("称呼与分寸"), tail.index("这轮态度"))
            self.assertNotIn("让你陪着玩", tail)
            bot._settle(first, outcome)

            # 同一位惹事者紧接着发中性话：仍有余气，不切回“心情不错”
            call_decision.side_effect = lambda text, questions: body_for(
                questions, toward_bot="neutral", request_kind="playful")
            followup, planned = await self._through_plan(_message("对了刚才那局咋看？", sender=A), is_at=True)
            self.assertTrue(planned)
            self.assertIn("余气", followup.reply_kwargs["attitude_note"])
            self.assertNotIn("心情不错", followup.reply_kwargs["state_note"])
            self.assertNotIn("说话的分寸", followup.reply_kwargs["relation_note"])
            self.assertFalse(followup.reply_kwargs["playful_request"])

            # 无辜群友提问：完全不受全局负心情或前一位惹事者影响
            with patch.dict(bot.activation._mood_state, {"v": -0.6, "ts": time.time()}):
                other, planned = await self._through_plan(
                    _message("今天几号？", sender=B), is_at=True)
                self.assertTrue(planned)
                self.assertEqual(other.reply_kwargs["attitude_note"], "")
                self.assertNotIn("冒犯", other.reply_kwargs["state_note"])
                self.assertNotIn("今天有点烦", other.reply_kwargs["state_note"])
                self.assertNotIn("今天烦透了", other.reply_kwargs["state_note"])

    async def test_hostile_reply_to_the_bot_overrides_playful_at_the_group_entry(self):
        entry = SimpleNamespace(robot=ROBOT)
        call_decision = decisions.providers.call_decision
        runtime.RELATIONS.get(G, A).update(
            score=90, interactions=20, last_seen=time.time(), nick="阿岚")
        call_decision.side_effect = lambda text, questions: body_for(
            questions, toward_bot="neutral", request_kind="sincere", reminder_request="none")
        await bot.GroupBot.handle_group_msg(entry, _message("三乘四是多少？"), is_at=True)
        prior = runtime.FEEDBACK.reply_snapshot(G)
        self.assertIsNotNone(prior)
        self.assertIn("笑着认怂或自嘲", self.model.await_args.args[0][-1]["content"])
        runtime.FEEDBACK.remember(G, A, prior["text"], route="banter", outgoing_id=prior["outgoing_id"])

        call_decision.reset_mock()
        call_decision.side_effect = lambda text, questions: body_for(
            questions, toward_bot="hostile", request_kind="playful",
            feedback_target="bot_response", next_move="keep_playful", reminder_request="none")
        last = _message("你这答得蠢，写篇承认自己没脑子的检讨吧。")
        with patch.dict(bot.activation._mood_state, {"v": 0.0, "ts": time.time()}), \
                patch.object(runtime.INTERACTIONS, "append", wraps=runtime.INTERACTIONS.append) as append, \
                patch.object(config, "RECEPTIVE_ENABLED", True), \
                patch.object(runtime.RECEPTIVE, "record", wraps=runtime.RECEPTIVE.record) as record:
            await bot.GroupBot.handle_group_msg(entry, last, is_at=True)
            append.assert_any_call("provoked", G, source_message_id=last.id)
            record.assert_called_once_with(G, A, "no_adjustment", route="banter")
        call_decision.assert_awaited_once()
        tail = self.model.await_args.args[0][-1]["content"]
        self.assertIn("【这轮态度】", tail)
        self.assertIn("当前称呼：阿岚", tail)
        self.assertNotIn("跟 TA 说话的分寸", tail)
        self.assertNotIn("笑着认怂或自嘲", tail)
        self.assertNotIn("【本轮语气线索】", tail)
        self.assertNotIn("【眼前的互动反馈】", tail)

    async def test_hostile_reply_can_still_answer_a_sincere_question(self):
        entry = SimpleNamespace(robot=ROBOT)
        call_decision = decisions.providers.call_decision
        call_decision.side_effect = lambda text, questions: body_for(
            questions, toward_bot="neutral", request_kind="sincere", reminder_request="none")
        await bot.GroupBot.handle_group_msg(entry, _message("三乘四是多少？"), is_at=True)
        self.assertIsNotNone(runtime.FEEDBACK.reply_snapshot(G))

        call_decision.side_effect = lambda text, questions: body_for(
            questions, toward_bot="hostile", request_kind="sincere",
            feedback_target="bot_response", next_move="continue_normally", reminder_request="none")
        with patch.dict(bot.activation._mood_state, {"v": 0.0, "ts": time.time()}):
            await bot.GroupBot.handle_group_msg(
                entry, _message("刚才答得跟傻子似的。再问一句，十三的平方是多少？"), is_at=True)
        tail = self.model.await_args.args[0][-1]["content"]
        self.assertLess(tail.index("【这轮态度】"), tail.index("【本轮请求类型】"))
        self.assertNotIn("【本轮语气线索】", tail)

    async def test_hostile_clause_is_independent_of_feedback_target_at_the_group_entry(self):
        entry = SimpleNamespace(robot=ROBOT)
        call_decision = decisions.providers.call_decision
        call_decision.side_effect = lambda text, questions: body_for(
            questions, toward_bot="neutral", request_kind="sincere", reminder_request="none")
        await bot.GroupBot.handle_group_msg(entry, _message("墙面用深蓝还是浅灰？"), is_at=True)
        self.assertIsNotNone(runtime.FEEDBACK.reply_snapshot(G))

        for speaker, target, text in (
                (A, "another_person", "阿岚说的深蓝我同意。小王，我骂的就是你这个废物。"),
                (B, "unclear", "前面那部分就算了。你这破机器人只会添乱，我就是来骂你的。")):
            with self.subTest(target=target):
                call_decision.reset_mock()
                call_decision.side_effect = lambda payload, questions: body_for(
                    questions, toward_bot="hostile", request_kind="playful", feedback_target=target,
                    next_move="keep_playful", reminder_request="none")
                message = _message(text, sender=speaker)
                with patch.dict(bot.activation._mood_state, {"v": 0.0, "ts": time.time()}), \
                        patch.object(runtime.INTERACTIONS, "append", wraps=runtime.INTERACTIONS.append) as append:
                    await bot.GroupBot.handle_group_msg(entry, message, is_at=True)
                    append.assert_any_call("provoked", G, source_message_id=message.id)
                    feedback = next(call.kwargs for call in append.call_args_list
                                    if call.args[0] == "natural_feedback")
                    self.assertEqual((feedback["target"], feedback["suggested_move"], feedback["action"]),
                                     (target, "keep_playful", "no_adjustment"))
                    self.assertLess(bot.activation.current_mood(), -0.3)
                call_decision.assert_awaited_once()
                message.reply.assert_awaited_once()
                self.assertEqual(runtime.RELATIONS.get(G, speaker, create=False)["recent_attitude"], "hostile")
                tail = self.model.await_args.args[0][-1]["content"]
                self.assertIn("【这轮态度】", tail)
                self.assertNotIn("【本轮语气线索】", tail)
                self.assertNotIn("【眼前的互动反馈】", tail)

    async def test_correction_does_not_get_a_provoked_tone(self):
        await bot._admit(bot._receive(_message("答案是多少？"), True, ROBOT))
        runtime.FEEDBACK.remember(G, A, "是五。", route="reply", outgoing_id="prior-answer")
        decisions.providers.call_decision.return_value = {"answers": [
            {"name": "toward_bot", "type": "choice", "choice": "hostile"},
            {"name": "feedback_target", "type": "choice", "choice": "bot_response"},
            {"name": "next_move", "type": "choice", "choice": "repair_briefly"},
        ]}
        turn, planned = await self._through_plan(_message("你上一句算错了，是六。"), is_at=True)
        self.assertTrue(planned)
        self.assertEqual(turn.feedback["target"], "bot_response")
        self.assertEqual(turn.reply_kwargs["attitude_note"], "")
        self.assertIn("眼前的互动反馈", turn.reply_kwargs["feedback_note"])
        self.assertNotIn("冒犯", turn.reply_kwargs["state_note"])

    async def test_repair_bystander_and_explicit_back_off_keep_their_tone_at_the_group_entry(self):
        entry = SimpleNamespace(robot=ROBOT)
        call_decision = decisions.providers.call_decision
        call_decision.side_effect = lambda text, questions: body_for(
            questions, toward_bot="neutral", request_kind="sincere", reminder_request="none")
        await bot.GroupBot.handle_group_msg(entry, _message("答案是多少？"), is_at=True)
        self.assertIsNotNone(runtime.FEEDBACK.reply_snapshot(G))

        for sender, target, move, attitude, text in (
                (A, "bot_response", "repair_briefly", "hostile", "你上一句算错了，是六。"),
                (B, "another_person", "no_adjustment", "neutral", "阿岚说的日程我同意。明天是几号？"),
                (A, "bot_response", "back_off", "hostile", "别再这样说我了。")):
            with self.subTest(move=move):
                call_decision.reset_mock()
                call_decision.side_effect = lambda payload, questions: body_for(
                    questions, toward_bot=attitude, request_kind="sincere", feedback_target=target,
                    next_move=move, reminder_request="none")
                message = _message(text, sender=sender)
                with patch.object(bot.activation, "note_mood") as note_mood, \
                        patch.object(runtime.INTERACTIONS, "append", wraps=runtime.INTERACTIONS.append) as append:
                    await bot.GroupBot.handle_group_msg(entry, message, is_at=True)
                    note_mood.assert_not_called()
                    self.assertFalse(any(call.args[0] == "provoked" for call in append.call_args_list))
                call_decision.assert_awaited_once()
                message.reply.assert_awaited_once()
                self.assertNotIn("recent_attitude", runtime.RELATIONS.get(G, sender, create=False))
                tail = self.model.await_args.args[0][-1]["content"]
                self.assertNotIn("【这轮态度】", tail)
                self.assertEqual("【眼前的互动反馈】" in tail, target == "bot_response")
        self.assertTrue(runtime.FEEDBACK.quiet(G))

    async def test_unaddressed_line_is_left_to_the_model_and_only_delivery_is_settled(self):
        turn, planned = await self._through_plan(_message("今天天气不错"))
        self.assertTrue(planned)
        self.assertEqual((turn.should_reply, turn.unprompted), (True, True))
        self.assertTrue(turn.reply_kwargs["unprompted"])
        self.model.return_value = "〔不接〕"
        outcome = await bot._respond(turn)
        self.assertIsNone(outcome[2], "它写了〔不接〕：没有投递结果")
        with patch.object(bot, "apply_affinity_delta_capped") as settle:
            bot._settle(turn, outcome)
            settle.assert_not_called()
            bot._settle(turn, None)
            settle.assert_not_called()

    async def test_quiet_window_stops_the_turn_at_plan(self):
        runtime.FEEDBACK._groups.setdefault(G, {})["quiet_until"] = time.time() + 60
        turn, planned = await self._through_plan(_message("今天天气不错"))
        self.assertFalse(turn.should_reply)
        self.assertFalse(planned)
        self.assertEqual(turn.reply_kwargs, {})


class ReplyTurnStagesTest(unittest.IsolatedAsyncioTestCase):
    """reply_in_session 的各段：开场写下本轮能做什么，草稿读出它想做什么。"""

    def _turn(self, **fields):
        rt = bot.ReplyTurn(message=_message("今天吃什么"), session_id="SESSION_TURN_STAGES",
                           user_text="今天吃什么", context={}, **fields)
        self.addCleanup(lambda: runtime.SESSIONS._sessions.pop(rt.session_id, None))
        bot._reply_begin(rt)
        return rt

    def test_begin_states_what_this_turn_cannot_do(self):
        rt = self._turn()
        self.assertIn("这轮不执行画图〔画〕、动图〔动图〕、发语音〔语音〕", rt.context["media_note"])
        self.assertIn("message_id", rt.trace)
        self.assertFalse(rt.lookup_used)

    async def test_prepared_line_is_not_generated(self):
        rt = self._turn(prepared=("我去查查，等我一会儿。", None), prepared_local=True)
        with patch.object(bot, "get_ai_reply", AsyncMock()) as model:
            self.assertIsNone(await bot._reply_draft(rt))
        model.assert_not_awaited()
        self.assertEqual((rt.body, rt.generated, rt.said.kind), ("我去查查，等我一会儿。", False, None))

    async def test_draft_that_declines_ends_the_turn(self):
        rt = self._turn()
        with patch.object(bot, "get_ai_reply", AsyncMock(return_value=("〔不接〕", 1))):
            self.assertEqual(await bot._reply_draft(rt), ("", 1, None))

    async def test_stale_draft_is_not_sent(self):
        rt = self._turn(is_stale=lambda: True)
        with patch.object(bot, "get_ai_reply", AsyncMock(return_value=("接一句", 0))):
            self.assertEqual(await bot._reply_draft(rt), ("", 0, None))


if __name__ == "__main__":
    unittest.main(verbosity=2)

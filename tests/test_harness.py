"""极简 harness 回归测试：提示词前缀顺序 + 压缩结算好感度。

真正要钉住的不变量只有一条：
    **system 块里不许出现随「谁在说 / 说到第几句」变化的内容。**

破了这条不会有任何报错，只会让前缀缓存从那一句起全部作废 —— 悄悄变慢变贵，
所以必须靠测试守住。缓存命中率实测：重排前 85%，重排后 98%。
"""
import inspect
import sys
import time
import unittest

sys.path.insert(0, "..")
import nicking
import providers
import runtime

import config  # noqa: E402
import digest  # noqa: E402
import knowledge  # noqa: E402
import prompts  # noqa: E402
import recall  # noqa: E402
import search  # noqa: E402

ENVELOPE_MARK = "（以下是系统给你的即时提示"
# 插嘴指令的锚点从提示词模块取，不在测试里抄一份文案 —— 改措辞不该让这条测试挂掉
BANTER_MARK = prompts.BANTER_MARK


class HarnessOrderTest(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        global bot, prompts
        import bot as _bot
        import prompts as _prompts
        cls.bot = _bot
        cls.prompts = _prompts

    def setUp(self):
        self.captured = {}
        self._orig_call = self.bot.call_model

        async def fake_call(messages, max_tokens, tier="chat"):
            self.captured["messages"] = messages
            self.captured["max_tokens"] = max_tokens
            self.captured["tier"] = tier
            return "行，记下了。"

        self.bot.call_model = fake_call

    def tearDown(self):
        self.bot.call_model = self._orig_call

    async def grab(self, session_id, user_text="在吗", **kw):
        await self.bot.get_ai_reply(session_id, user_text, **kw)
        return self.captured["messages"]

    # ── 顺序 ──

    async def test_block_order_is_stable_first(self):
        """稳定头 → 每日记忆 → 历史 → 本轮动态，顺序不能乱。"""
        msgs = await self.grab(
            "th_order_1", "老张今天来了吗",
            is_owner=True,
            context_hint="【群聊最近背景】- 阿强：今天天气不错",
            relation_note="【你对这位群友的记忆】很熟",
            group_memory="【这个群最近发生的事】上周在聊黑猴",
        )
        self.assertEqual([m["role"] for m in msgs], ["system", "system", "user"])
        self.assertIn("上周在聊黑猴", msgs[1]["content"])
        # 群长期记忆是「一天才变一次」的，必须紧跟稳定头、排在历史之前
        self.assertNotIn("今天天气不错", msgs[1]["content"])

    async def test_volatile_content_only_in_tail(self):
        """群主身份、群聊背景、关系档案、插嘴指令都只能在最后那条 user 里。"""
        msgs = await self.grab(
            "th_order_2", "老张今天来了吗",
            is_owner=True, unprompted=True,
            context_hint="- 阿强：今天天气不错",
            relation_note="【你对这位群友的记忆】很熟",
        )
        # 认这两个块只看锚点，不绑死整段文案 —— 改措辞不该让这条测试挂掉
        owner_mark = self.prompts.PROMPT_OWNER_NOTE.strip()[:12]
        banter_mark = BANTER_MARK
        head = "\n".join(m["content"] for m in msgs[:-1])
        for piece in ("【群聊最近背景】", "阿强：今天天气不错", "很熟",
                      owner_mark, banter_mark):
            self.assertNotIn(piece, head, f"易变内容 {piece!r} 混进了稳定块")

        tail = msgs[-1]["content"]
        self.assertTrue(tail.startswith(ENVELOPE_MARK))
        for piece in ("阿强：今天天气不错", "很熟", banter_mark):
            self.assertIn(piece, tail)
        self.assertTrue(tail.rstrip().endswith("老张今天来了吗"))

    async def test_attitude_note_only_in_tail_after_relation_note(self):
        """按人限定的【这轮态度】只能进动态尾层，且必须排在【称呼与分寸】之后。"""
        msgs = await self.grab(
            "th_attitude_order", "你这话什么意思",
            state_note="【小王当前状态】夜很深了",
            relation_note="【称呼与分寸】熟人",
            attitude_note="【这轮态度】这句是冲你来的冒犯")
        head = "\n".join(m["content"] for m in msgs[:-1])
        tail = msgs[-1]["content"]
        self.assertNotIn("这轮态度", head)
        self.assertLess(tail.index("小王当前状态"), tail.index("称呼与分寸"))
        self.assertLess(tail.index("称呼与分寸"), tail.index("这轮态度"))

    async def test_knowledge_and_search_notes_only_in_tail(self):
        """知识库与联网搜索都是随问题变化的外部材料，只能进本轮信封。"""
        msgs = await self.grab(
            "th_local_notes", "群规是什么，帮我搜一下",
            knowledge_note=knowledge.KNOWLEDGE_MARK + "（测试）】\n- 群规：不发广告",
            search_note=search.SEARCH_MARK + "（测试）】\n[1] 示例 — 摘要（https://example.com）")
        head = "\n".join(m["content"] for m in msgs[:-1])
        tail = msgs[-1]["content"]
        for mark in (knowledge.KNOWLEDGE_MARK, search.SEARCH_MARK):
            self.assertNotIn(mark, head)
            self.assertIn(mark, tail)

    async def test_recall_note_only_in_tail(self):
        """旧账召回是随轮次变化的内容，只能进本轮信封，绝不能碰稳定头/每日记忆。"""
        note = recall.RECALL_MARK + "（测试）】\n- 10-01 老王：上次说的奶茶"
        msgs = await self.grab("th_recall_1", "上次说的奶茶呢", recall_note=note)
        self.assertNotIn(recall.RECALL_MARK, msgs[0]["content"])
        self.assertIn(recall.RECALL_MARK, msgs[-1]["content"])

    async def test_recall_is_suppressed_when_user_calls_back_off(self):
        """对方正在喊停时不许翻旧账，哪怕调用方已经算好了召回块。"""
        note = recall.RECALL_MARK + "（测试）】\n- 10-01 老王：上次说的奶茶"
        msgs = await self.grab("th_recall_bo", "别这么损我，上次也这样",
                               recall_note=note)
        self.assertNotIn(recall.RECALL_MARK, msgs[-1]["content"])

    # ── 个人原话：只进本轮动态层 ──

    async def test_personal_note_only_in_tail(self):
        """个人原话随说话人/话题每轮变化，只能进最末信封，绝不碰稳定头/每日记忆。"""
        note = prompts.MEMORY_MARK + "（测试）】\n- 阿青（01-01 08:00）说过：\"喝咖啡\""
        msgs = await self.grab("th_personal_1", "咖啡喝什么", personal_note=note)
        head = "\n".join(m["content"] for m in msgs[:-1])
        self.assertNotIn(prompts.MEMORY_MARK, head)
        self.assertIn(prompts.MEMORY_MARK, msgs[-1]["content"])
        self.assertIn("喝咖啡", msgs[-1]["content"])

    async def test_personal_note_does_not_shift_the_earlier_prefix(self):
        """两次调用只差 personal_note：之前的消息逐字节一致 —— 前缀缓存不陪它失效。"""
        note = prompts.MEMORY_MARK + "（测试）】\n- 阿青说过：\"喝咖啡\""
        sid_a, sid_b = "th_p_same_a", "th_p_same_b"
        for sid in (sid_a, sid_b):
            runtime.SESSIONS.record(sid, "上一轮原话", "上一轮回复")
        self.addCleanup(lambda: runtime.SESSIONS.drop_session(sid_a))
        self.addCleanup(lambda: runtime.SESSIONS.drop_session(sid_b))
        with_note = await self.grab(sid_a, "在吗", personal_note=note,
                                    group_memory="共享群表达")
        without = await self.grab(sid_b, "在吗", group_memory="共享群表达")
        self.assertEqual(with_note[:-1], without[:-1])
        head = "\n".join(m["content"] for m in with_note[:-1])
        self.assertIn("共享群表达", head)
        self.assertIn("上一轮原话", head)
        self.assertIn("上一轮回复", head)
        self.assertNotIn(prompts.MEMORY_MARK, head)
        self.assertIn(prompts.MEMORY_MARK, with_note[-1]["content"])
        self.assertNotIn(prompts.MEMORY_MARK, without[-1]["content"])

    async def test_personal_memory_switch_blocks_even_explicit_notes(self):
        """PERSONAL_MEMORY_ENABLED=false：直接调用方塞进来的个人材料也要被挡。"""
        note = prompts.MEMORY_MARK + "（测试）】\n- 阿青说过：\"喝咖啡\""
        from unittest.mock import patch
        with patch.object(config, "PERSONAL_MEMORY_ENABLED", False):
            msgs = await self.grab("th_pswitch", "咖啡喝什么", personal_note=note,
                                   relation_note="【称呼】\n- 当前称呼：阿青",
                                   group_memory="共享群表达")
        self.assertNotIn(prompts.MEMORY_MARK, msgs[-1]["content"])
        self.assertIn("阿青", msgs[-1]["content"])
        self.assertIn("共享群表达", msgs[1]["content"])

    async def test_personal_note_is_suppressed_for_banter_backoff_and_existing_material(self):
        """随机插嘴、对方喊停、或知识库/旧账/搜索已给了材料：调用方塞了也一律不拼。"""
        note = prompts.MEMORY_MARK + "（测试）】\n- 阿青说过：\"喝咖啡\""
        cases = [
            ("banter", "咖啡喝什么", dict(unprompted=True)),
            ("knowledge", "咖啡喝什么",
             dict(knowledge_note=knowledge.KNOWLEDGE_MARK + "（测试）】\n- 群规：不发广告")),
            ("recall", "咖啡喝什么",
             dict(recall_note=recall.RECALL_MARK + "（测试）】\n- 10-01 老王：上次")),
            ("search", "咖啡喝什么",
             dict(search_note=search.SEARCH_MARK + "（测试）】\n[1] 示例 — 摘要（https://example.com）")),
            ("backoff", "别这么损我，很过分", {}),
        ]
        for tag, text, extra in cases:
            with self.subTest(tag=tag):
                msgs = await self.grab(f"th_psup_{tag}", text,
                                       personal_note=note, **extra)
                self.assertNotIn(prompts.MEMORY_MARK, msgs[-1]["content"])

    async def test_names_survive_when_affinity_is_off(self):
        """AFFINITY_ENABLED=false：游戏部分退场，称呼行必须还在 —— 名字不是游戏的附属品。"""
        orig = config.AFFINITY_ENABLED
        config.AFFINITY_ENABLED = False
        try:
            msgs = await self.grab("th_aff_off", "在吗",
                                   relation_note="【称呼与游戏关系】\n- 当前称呼：阿青")
            self.assertIn("阿青", msgs[-1]["content"])
        finally:
            config.AFFINITY_ENABLED = orig

    async def test_output_rules_sit_in_stable_head(self):
        """排版约束要在稳定头里。

        它防的是「换个供应商就带 Markdown」：同一个请求，Gemini 会输出
        「那必须是**某位群友请客**啊！」，星号原样发进 QQ 群只会显示成符号；智谱则不会。
        所以要跟模型无关地钉在稳定头里，而不是塞进某一次的即时指令。
        """
        first = await self.grab("th_out_normal", "在吗")
        self.assertIn(self.prompts.PROMPT_OUTPUT_RULES, first[0]["content"])

        # 稳定头每轮必须是同一份，否则前缀缓存整段作废
        again = await self.grab("th_out_normal2", "吃饭了吗")
        self.assertEqual(again[0]["content"], first[0]["content"])

    async def test_shared_rules_sit_in_stable_head(self):
        """防幻觉的身份/关系硬规则要在稳定头里。

        它防的是「机器人自己编关系」：实测群友拿「我是你爹」开涮，机器人被问
        「我是谁」时顺着编了一段辈分关系。关系只能来自系统档案，所以这条跟人设无关，
        必须钉在稳定头里。
        """
        msgs = await self.grab("th_rules_normal", "在吗")
        self.assertIn(self.prompts.PROMPT_SHARED_RULES, msgs[0]["content"])

    # ── 缓存命中的核心断言 ──

    async def test_head_identical_across_speakers(self):
        """群主和普通群友各触发一次，稳定头必须逐字节相同 —— 缓存能否共享全看这条。"""
        m_owner = await self.grab("th_spk_owner", "来了", is_owner=True,
                                  context_hint="- 阿强：早", relation_note="【记忆】群主档案")
        m_member = await self.grab("th_spk_member", "早", is_owner=False,
                                   context_hint="- 阿远：早上好", relation_note="【记忆】阿远档案")
        self.assertEqual(m_owner[0]["content"], m_member[0]["content"])

    async def test_head_stable_across_turns(self):
        """同一个人的连续两轮，稳定头也不能变（否则每轮都要重新 prefill）。"""
        sid = "th_turn_x"
        first = await self.grab(sid, "第一句", relation_note="【记忆】甲",
                                context_hint="- 甲：一")
        second = await self.grab(sid, "第二句", relation_note="【记忆】甲",
                                 context_hint="- 甲：二")
        self.assertEqual(first[0]["content"], second[0]["content"])

    # ── 协议与历史 ──

    async def test_reply_prompt_no_longer_asks_for_a_ledger_tag(self):
        """2026-11-16 起这句对它的态度由分诊那一题判（toward_bot），回复只管说话，不再写 <CMD> 记账。"""
        msgs = await self.grab("th_cmd_1", "你好", is_owner=True,
                               relation_note="【记忆】x")
        blob = "\n".join(m["content"] for m in msgs)
        self.assertNotIn("<CMD>", blob)
        self.assertNotIn("-1、0、1", blob)

    async def test_envelope_never_stored_in_history(self):
        """信封只贴在发出去的请求上，历史里存的是原话，否则会一轮轮堆成雪球。"""
        sid = "th_hist_1"
        runtime.SESSIONS.drop_session(sid)
        self.addCleanup(lambda: runtime.SESSIONS.drop_session(sid))
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        message = SimpleNamespace(id="history-first", reply=AsyncMock(return_value={"id": "ok"}))
        await self.bot.reply_in_session(message, sid, "第一句", context_hint="- 甲：背景一句话",
                                        relation_note="【记忆】甲")
        msgs = await self.grab(sid, "第二句", context_hint="- 甲：又一句",
                               relation_note="【记忆】甲")
        body = [m for m in msgs if m["role"] == "user"]
        self.assertEqual(len(body), 2)
        self.assertEqual(body[0]["content"], "第一句")
        self.assertNotIn(ENVELOPE_MARK, body[0]["content"])
        self.assertTrue(body[1]["content"].startswith(ENVELOPE_MARK))
        self.assertTrue(body[1]["content"].rstrip().endswith("第二句"))

    async def test_skewed_cmd_tag_reaches_neither_group_nor_history(self):
        """2026-11-03 写歪的记账标签发进群后，又留在会话历史和群聊背景里，后面几条照着抄
        （14:27、14:50 是一模一样的「换行 + < CMD>」）。发出去的、记进会话的都得是干净正文。"""
        sid = "th_hist_cmd"
        runtime.SESSIONS.drop_session(sid)
        self.addCleanup(lambda: runtime.SESSIONS.drop_session(sid))
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        fake = self.bot.call_model

        async def skewed(messages, max_tokens, tier="chat"):
            return '好，这版只留四张侧脸，脖子往下直接裁掉\n< CMD>{"aff":0}'

        self.bot.call_model = skewed
        message = SimpleNamespace(id="cmd-skewed", reply=AsyncMock(return_value={"id": "ok"}))
        body, delta, _ = await self.bot.reply_in_session(message, sid, "小王，衣领以下都不要")
        self.assertEqual(body, "好，这版只留四张侧脸，脖子往下直接裁掉")
        self.assertEqual(delta, 0)
        self.assertNotIn("CMD", message.reply.await_args.kwargs["content"])
        self.bot.call_model = fake
        msgs = await self.grab(sid, "下一句")
        said = [m["content"] for m in msgs if m["role"] == "assistant"]
        self.assertEqual(said, ["好，这版只留四张侧脸，脖子往下直接裁掉"])


    async def test_chat_uses_chat_tier(self):
        """对话一律走对话梯队。"""
        await self.grab("th_tier_chat", "帮我看看这个", relation_note="【记忆】甲")
        self.assertEqual(self.captured["tier"], "chat")

    async def test_banter_shares_the_same_tier(self):
        """插嘴必须和正经对话同一条梯队。

        按「插嘴/正经」切会让同一个角色忽聪明忽笨；而且实测插嘴一天 0 次
        （归档消息长度中位数 7 字，够不着 10 字门槛），为它单独换模型纯属白搭。
        """
        await self.grab("th_tier_banter", "哈哈", unprompted=True,
                        relation_note="【记忆】甲")
        self.assertEqual(self.captured["tier"], "chat")

    async def test_ask_digest_uses_digest_tier(self):
        """压缩走压缩梯队：与聊天不共享前缀，换模型零缓存损失。"""
        await self.bot.ask_digest("sys", "user")
        self.assertEqual(self.captured["tier"], "digest")


class ModelTierTest(unittest.TestCase):
    """梯队分工切在「任务」上：对话走对话梯队，压缩走压缩梯队。"""

    @classmethod
    def setUpClass(cls):
        global bot
        import bot as _bot
        cls.bot = _bot

    def test_chat_chain_puts_quality_first(self):
        # 梯队快照必须与 config preset 逐字同步（.env 可以覆盖模型名，
        # 但快照绝不能和 preset 各说各话 —— 否则配置改了线上不生效）。
        self.assertEqual(providers.MODEL_CHAINS["zhipu"],
                         list(config.PROVIDER_PRESETS["zhipu"]["models"]))

    def test_digest_chain_is_cheap(self):
        chain = providers.MODEL_CHAINS_DIGEST["zhipu"]
        # 同上：digest 快照跟随 preset；默认语境下首选必须是便宜的 air
        # （fresh clone 无 .env 时这条就是真正的质量断言）。
        self.assertEqual(chain, list(config.PROVIDER_PRESETS["zhipu"]["models_digest"]))
        if config.PROVIDER_PRESETS["zhipu"]["models"] != ["glm-4.7", "glm-4.5-air", "glm-4-flash"]:
            return  # 生产 .env 已覆盖默认梯队，价格排序断言只对默认值有意义
        self.assertEqual(chain[0], "glm-4.5-air")

    def test_digest_chain_never_falls_back_to_chat_models(self):
        """两个压缩模型都挂了就该等下一轮，不能悄悄退到对话梯队去烧 4.7 的额度。"""
        chain = providers.MODEL_CHAINS_DIGEST["zhipu"]
        self.assertNotIn("glm-4.7", chain)

    def test_digest_chain_follows_preset_or_falls_back(self):
        """digest 梯队 = 配了就用配的，没配就整条照抄对话梯队（不能是空的）。

        这条以前是拿 Gemini 当样本写死的（它当时没配 models_digest）。后来给 Gemini
        也补上压缩梯队，断言就跟着过时了 —— 规则稳定，样本会变，所以直接测规则。
        """
        for name, chain in providers.MODEL_CHAINS_DIGEST.items():
            preset = config.PROVIDER_PRESETS[name]
            expected = list(preset.get("models_digest") or preset["models"])
            self.assertEqual(chain, expected, name)
            if preset["models"]:
                self.assertTrue(chain, "%s 的 digest 梯队不能为空" % name)

    def test_judge_chain_follows_preset_or_falls_back(self):
        """judge 梯队同理：审核这种活宁可只留一档，也不能静默退到弱档去。"""
        for name, chain in providers.MODEL_CHAINS_JUDGE.items():
            preset = config.PROVIDER_PRESETS[name]
            expected = list(preset.get("models_judge") or preset["models"])
            self.assertEqual(chain, expected, name)
            if preset["models"]:
                self.assertTrue(chain, "%s 的 judge 梯队不能为空" % name)


class DigestTriggerTest(unittest.TestCase):
    """压缩触发：攒够条数就压；冷清的群每天兜底一次。"""

    def setUp(self):
        self.store = digest.GroupDigest()
        self.store.groups["G"] = {"summary": None, "last_run": time.time()}

    def test_count_trigger_fires_without_waiting(self):
        self.assertTrue(self.store.needs_compress(
            "G", interval_hours=24.0, min_entries=15,
            pending_count=120, count_trigger=120))

    def test_below_count_still_waits_for_interval(self):
        self.assertFalse(self.store.needs_compress(
            "G", 24.0, 15, pending_count=50, count_trigger=120))

    def test_daily_fallback_fires_for_quiet_group(self):
        self.store.groups["G"]["last_run"] = time.time() - 25 * 3600
        self.assertTrue(self.store.needs_compress(
            "G", 24.0, 15, pending_count=20, count_trigger=120))

    def test_too_few_messages_never_fires(self):
        self.store.groups["G"]["last_run"] = time.time() - 100 * 3600
        self.assertFalse(self.store.needs_compress(
            "G", 24.0, 15, pending_count=3, count_trigger=120))

    def test_full_queue_fires_immediately(self):
        self.assertTrue(self.store.needs_compress(
            "G", 24.0, 15, pending_count=self.store.max_entries + 1, count_trigger=120))

    def test_reason_says_why(self):
        self.assertIn("攒够", self.store.compress_reason("G", 24.0, 200, count_trigger=120))
        self.assertIn("每日兜底", self.store.compress_reason("G", 24.0, 20, count_trigger=120))


class BuildMessagesTest(unittest.TestCase):
    """storage 层的拼装规则，直接测，不绕模型。"""

    @classmethod
    def setUpClass(cls):
        global bot
        import bot as _bot
        cls.bot = _bot

    def test_blocks_land_in_place(self):
        msgs = runtime.SESSIONS.build_messages(
            "th_build_1", "HEAD", "原话", memory_block="MEM", turn_context="CTX")
        self.assertEqual([m["role"] for m in msgs], ["system", "system", "user"])
        self.assertEqual(msgs[0]["content"], "HEAD")
        self.assertEqual(msgs[1]["content"], "MEM")
        self.assertEqual(msgs[2]["content"], "CTX\n\n原话")

    def test_optional_blocks_omitted_when_empty(self):
        msgs = runtime.SESSIONS.build_messages("th_build_2", "HEAD", "原话")
        self.assertEqual([m["role"] for m in msgs], ["system", "user"])
        self.assertEqual(msgs[1]["content"], "原话")

    def test_full_window_drops_in_chunks_so_the_prefix_holds(self):
        """2026-11-01 线上：luna 每条聊天都只命中 3496 个 token（稳定头），会话历史一次没命中过
        —— 窗口满了以后每轮丢最老一轮，历史开头每轮都变。现在满了一次裁到一半，之后只往后追加。"""
        import storage
        store = storage.SessionStore(max_turns=4, max_chars=10000, ttl=3600)
        for i in range(5):
            store.record("s", f"问{i}", f"答{i}")
        hist = lambda: [m["content"] for m in store._sessions["s"]["messages"]]
        self.assertEqual(hist(), ["问3", "答3", "问4", "答4"])
        before = hist()
        store.record("s", "问5", "答5")
        self.assertEqual(hist()[:4], before, "没超上限时历史只许往后追加")
        store.record("s", "问6", "答6")
        store.record("s", "问7", "答7")       # 第 9 轮再超，又裁一次
        self.assertEqual(hist(), ["问6", "答6", "问7", "答7"])


class DigestAffinityTest(unittest.TestCase):
    """摘要要把 affinity 传下来，脏数据不许进档案。"""

    def test_normalize_keeps_affinity(self):
        out = digest.normalize({"topics": [], "affinity": [{"who": "阿强", "delta": 2}]})
        self.assertEqual(len(out["affinity"]), 1)
        for key in ("topics", "memes", "promises", "people", "affinity"):
            self.assertIn(key, out)

    def test_normalize_drops_non_dict_rows(self):
        out = digest.normalize({"affinity": ["阿强", 3, None, {"who": "乙", "delta": 1}]})
        self.assertEqual(out["affinity"], [{"who": "乙", "delta": 1}])

    def test_affinity_not_fed_back_to_model(self):
        """已结算过的好感度不能回喂，否则同一批互动会被反复加减分。"""
        store = digest.GroupDigest()
        slot = {"summary": {"brief": "简报", "data": {"affinity": [{"who": "阿强", "delta": 3}]}}}
        self.assertNotIn("阿强", store.old_summary_text(slot))


class ApplyDigestAffinityTest(unittest.TestCase):
    """压缩结算落库：昵称要能反查回 openid，幅度要夹住，别虚增搭话次数。"""

    GID = "TESTGID_CACHE_HARNESS"

    @classmethod
    def setUpClass(cls):
        global bot, relations
        import bot as _bot
        import relations as _relations
        cls.bot = _bot
        cls.relations = _relations

    def setUp(self):
        table = runtime.STATE.data.setdefault("affinity_daily", {})
        for key in list(table):
            if key.startswith(f"{self.GID}|"):
                del table[key]
        runtime.RELATIONS.set_nick(self.GID, "OPENID_STRONG", "阿强")
        runtime.RELATIONS.set_nick(self.GID, "OPENID_QUIET", "阿远")

    def tearDown(self):
        prefix = f"{self.GID}|"
        for k in [k for k in list(runtime.RELATIONS.records) if k.startswith(prefix)]:
            runtime.RELATIONS.records.pop(k, None)
        table = runtime.STATE.data.setdefault("affinity_daily", {})
        for key in list(table):
            if key.startswith(prefix):
                del table[key]

    def test_maps_nick_and_clamps_span(self):
        n, detail = self.bot.apply_digest_affinity(self.GID, [
            {"who": "阿强", "delta": 9},        # 超过日上限，应被夹到 +6
            {"who": "阿远", "delta": -2},
            {"who": "查无此人", "delta": 5},     # 名字对不上：宁可不记，也不能记错人
        ])
        self.assertEqual(n, 2)
        strong = runtime.RELATIONS.get(self.GID, "OPENID_STRONG", create=False)
        quiet = runtime.RELATIONS.get(self.GID, "OPENID_QUIET", create=False)
        self.assertEqual(strong["score"], config.AFFINITY_DIGEST_SPAN)
        self.assertEqual(quiet["score"], -2)
        self.assertIn("阿强", detail)

    def test_does_not_inflate_interactions(self):
        before = runtime.RELATIONS.get(self.GID, "OPENID_STRONG")["interactions"]
        self.bot.apply_digest_affinity(self.GID, [{"who": "阿强", "delta": 2}])
        after = runtime.RELATIONS.get(self.GID, "OPENID_STRONG", create=False)
        self.assertEqual(after["interactions"], before)

    def test_bad_rows_are_skipped(self):
        n, _ = self.bot.apply_digest_affinity(self.GID, [
            {"who": "阿强", "delta": "不是数字"},
            {"who": "阿强"},
            "阿强",
            None,
            {"who": "阿强", "delta": 0},        # 没变化就别写档案
        ])
        self.assertEqual(n, 0)

    def test_disabled_flag_is_a_noop(self):
        n, detail = self.bot.apply_digest_affinity(self.GID, [])
        self.assertEqual((n, detail), (0, ""))


class CompressAffinityIntegrationTest(unittest.IsolatedAsyncioTestCase):
    """端到端：压缩产出 affinity → 落进关系档案（不打网络，用假模型）。"""

    GID = "TESTGID_COMPRESS_AFF"

    @classmethod
    def setUpClass(cls):
        global bot
        import bot as _bot
        cls.bot = _bot

    def tearDown(self):
        prefix = f"{self.GID}|"
        for k in [k for k in list(runtime.RELATIONS.records) if k.startswith(prefix)]:
            runtime.RELATIONS.records.pop(k, None)

    async def test_compress_then_land_in_store(self):
        runtime.RELATIONS.set_nick(self.GID, "OPENID_STRONG", "阿强")

        raw = ('这阵子群里天天在聊黑猴。\n'
               '<DIGEST>{"affinity":[{"who":"阿强","delta":2,"why":"一直在接梗"}],'
               '"topics":[]}</DIGEST>')

        async def ask(system, user):
            return raw

        store = digest.GroupDigest()
        entries = [{"sender": "OPENID_STRONG", "text": "机器人在吗", "ts": time.time()}]
        out = await digest.compress_group(store, self.GID, entries, ask)

        self.assertIsNotNone(out)
        self.assertIn("黑猴", out["brief"])
        self.assertEqual(out["data"]["affinity"][0]["who"], "阿强")

        n, _ = self.bot.apply_digest_affinity(self.GID, out["data"]["affinity"])
        self.assertEqual(n, 1)
        rec = runtime.RELATIONS.get(self.GID, "OPENID_STRONG", create=False)
        self.assertEqual(rec["score"], 2)

    async def test_compress_survives_missing_affinity(self):
        """模型没给 affinity（老格式）也不能炸，其他字段照常入库。"""
        async def ask(system, user):
            return '简报正文\n<DIGEST>{"topics":[{"topic":"黑猴","heat":3}]}</DIGEST>'

        store = digest.GroupDigest()
        entries = [{"sender": "OPENID_X", "text": "聊聊", "ts": time.time()}]
        out = await digest.compress_group(store, self.GID, entries, ask)
        self.assertEqual(out["data"]["affinity"], [])
        n, _ = self.bot.apply_digest_affinity(self.GID, out["data"]["affinity"])
        self.assertEqual(n, 0)


class NameRefreshTest(unittest.TestCase):
    """喂给模型的文本里，一个人只许有**当前**这一个称呼。

    旧名一旦漏进 prompt，模型就会拿它叫人，或者把旧名和新名当成两个人开始编往事
    （「明明改了名它还在叫」「容易弄混」的根因就在这）。
    """

    GID = "TESTGID_NAME_REFRESH"
    OPENID = "OPENID_RENAME_CASE"
    OTHER = "OPENID_RENAME_OTHER"

    @classmethod
    def setUpClass(cls):
        global bot
        import bot as _bot
        cls.bot = _bot

    def setUp(self):
        runtime.RELATIONS.set_nick(self.GID, self.OPENID, "小满")
        runtime.RENAMES.note(self.GID, "阿龙", self.OPENID)

    def tearDown(self):
        for oid in (self.OPENID, self.OTHER):
            runtime.RELATIONS.records.pop(f"{self.GID}|{oid}", None)
        runtime.RENAMES.groups.pop(self.GID, None)

    def test_old_name_is_translated_to_current(self):
        out = self.bot.refresh_names(self.GID, "阿龙昨天迟到，阿龙还欠我一杯奶茶")
        self.assertNotIn("阿龙", out)
        self.assertEqual(out.count("小满"), 2)

    def test_revoked_name_becomes_placeholder(self):
        runtime.RELATIONS.set_nick(self.GID, self.OPENID, None)
        out = self.bot.refresh_names(self.GID, "阿龙来了")
        self.assertNotIn("阿龙", out)
        self.assertIn("未留名", out)

    def test_name_now_held_by_someone_else_is_left_alone(self):
        runtime.RELATIONS.set_nick(self.GID, self.OTHER, "阿龙")
        self.assertEqual(self.bot.refresh_names(self.GID, "阿龙在吗"), "阿龙在吗")

    def test_text_without_old_names_is_untouched(self):
        text = "【群史记】这阵子群里安静得离谱"
        self.assertEqual(self.bot.refresh_names(self.GID, text), text)


class PrimaryNameTest(unittest.TestCase):
    """称呼分主副：主名只认「本人认领」和「群主授权」两个来源。

    副名（改名前留下的旧叫法）归台账管，它只能把旧字面改写成**当前**称呼，
    反过来一个字都动不了主名。

    这条不变量以前只是「碰巧没有别的调用点」—— 没有任何东西拦着。真实风险是
    「我自己设的名字被总结出来的名字顶掉了」：一旦发生，当事人立刻会觉得这机器人
    不可信，比「没记住名字」严重得多。所以要用测试钉住，而不是靠没写别的调用点。
    """

    GID = "TESTGID_PRIMARY_NAME"
    OTHER_GID = "TESTGID_PRIMARY_NAME_B"
    A = "OPENID_PRIMARY_A"
    B = "OPENID_PRIMARY_B"

    @classmethod
    def setUpClass(cls):
        global bot
        import bot as _bot
        cls.bot = _bot

    def tearDown(self):
        for gid in (self.GID, self.OTHER_GID):
            prefix = f"{gid}|"
            for k in [k for k in list(runtime.RELATIONS.records) if k.startswith(prefix)]:
                runtime.RELATIONS.records.pop(k, None)
            runtime.RENAMES.groups.pop(gid, None)

    # ── 写权限：只有两个来源 ──

    def test_claim_and_owner_are_the_only_writers(self):
        self.assertEqual(
            runtime.RELATIONS.set_nick(self.GID, self.A, "阿强", source="claim"), "阿强")
        self.assertEqual(
            runtime.RELATIONS.set_nick(self.GID, self.B, "阿远", source="owner"), "阿远")

    def test_any_other_source_is_refused(self):
        """摘要、模型推断、任何自动同步来的名字，一个都写不进来。"""
        runtime.RELATIONS.set_nick(self.GID, self.A, "阿强", source="claim")
        for bad in ("digest", "model", "summary", "auto", "guess", "", None):
            with self.subTest(source=bad):
                self.assertIsNone(
                    runtime.RELATIONS.set_nick(self.GID, self.A, "阿龙", source=bad))
                rec = runtime.RELATIONS.get(self.GID, self.A, create=False)
                self.assertEqual(rec["nick"], "阿强")

    def test_refusal_does_not_even_clear(self):
        """挡就挡干净：非法来源连「清空」都做不到。

        留个「不能改、但能被抹掉」的半开门没有意义 —— 抹掉之后模型再顺手补一个，
        等于绕过去了。
        """
        runtime.RELATIONS.set_nick(self.GID, self.A, "阿强", source="claim")
        self.assertIsNone(
            runtime.RELATIONS.set_nick(self.GID, self.A, None, source="digest"))
        self.assertEqual(
            runtime.RELATIONS.get(self.GID, self.A, create=False)["nick"], "阿强")

    def test_refusal_leaves_no_empty_record(self):
        """守卫在取档案之前就返回，不该顺手建出一条空记录。"""
        runtime.RELATIONS.set_nick(self.GID, "OPENID_NEVER_SEEN", "阿龙", source="digest")
        self.assertIsNone(
            runtime.RELATIONS.get(self.GID, "OPENID_NEVER_SEEN", create=False))

    # ── 豁免名单：主名不许被自动逻辑改写 ──

    def test_main_names_are_scoped_per_group(self):
        runtime.RELATIONS.set_nick(self.GID, self.A, "阿强", source="claim")
        runtime.RELATIONS.set_nick(self.OTHER_GID, self.B, "阿远", source="claim")
        self.assertEqual(runtime.RELATIONS.main_names(self.GID), {"阿强"})
        self.assertEqual(runtime.RELATIONS.main_names(self.OTHER_GID), {"阿远"})

    def test_refresh_leaves_a_name_held_by_someone_else(self):
        """台账里「阿龙」记的是 A，可 B 现在正拿它当主名 —— 一个字都不许改。"""
        runtime.RELATIONS.set_nick(self.GID, self.A, "小满", source="claim")
        runtime.RENAMES.note(self.GID, "阿龙", self.A)
        runtime.RELATIONS.set_nick(self.GID, self.B, "阿龙", source="claim")
        self.assertEqual(self.bot.refresh_names(self.GID, "阿龙在吗"), "阿龙在吗")

    def test_sync_rename_spares_a_name_held_by_someone_else(self):
        """A 改名了，但旧名现在归 B —— 会话和长期记忆里那些字面不能跟着改。

        调用顺序就是真实顺序：set_nick 先跑（A 已经叫新名了），再同步历史文本。
        此刻旧名还在主名名单里，只可能是别人正用着。
        """
        runtime.RELATIONS.set_nick(self.GID, self.A, "阿远", source="claim")
        runtime.RELATIONS.set_nick(self.GID, self.B, "阿强", source="claim")
        self.assertFalse(nicking.sync_rename(self.GID, "阿强", "阿远"))

    def test_sync_clear_spares_a_name_held_by_someone_else(self):
        """A 撤销了自己的称呼，B 还叫这个 —— 撤销的是「我不用了」，不是名字作废。"""
        runtime.RELATIONS.set_nick(self.GID, self.A, "阿强", source="claim")
        runtime.RELATIONS.set_nick(self.GID, self.B, "阿强", source="claim")
        self.assertFalse(nicking.sync_clear(self.GID, self.A, "阿强"))

    # ── 模型那条路：只读，不回写 ──

    def test_digest_rows_never_write_a_name(self):
        """摘要里的名字只用来反查 openid，永远不回写主名。

        这是「模型总结出来的名字把主名顶掉」唯一可能存在的那条路，单独钉一道。
        """
        runtime.RELATIONS.set_nick(self.GID, self.A, "阿强", source="claim")
        self.bot.apply_digest_affinity(
            self.GID, [{"who": "阿强", "delta": 2}, {"who": "阿龙", "delta": 3}])
        self.assertEqual(
            runtime.RELATIONS.get(self.GID, self.A, create=False)["nick"], "阿强")
        # 摘要里冒出来的「阿龙」没人认领过：不建档案，也不会变成谁的称呼
        self.assertEqual(runtime.RELATIONS.main_names(self.GID), {"阿强"})


class NickCollisionEndToEndTest(unittest.IsolatedAsyncioTestCase):
    """端到端：重名真的被挡在写入之前，而不只是判断函数自己正确。

    单元测试盯的是判断逻辑（`test_nick.NameCollisionTest`），这条盯的是**调用点接上了** ——
    这个项目吃过「逻辑写了、没接到调用点」的亏（`MAIN_NAME_SOURCES` 那次就是），
    所以两条都要有。同时钉住「随时可以覆盖自己的名字」不被这条规则误伤。
    """

    GID = "TESTGID_NICK_COLLISION"
    OWNER = "OPENID_NC_OWNER"
    A = "OPENID_NC_A"
    B = "OPENID_NC_B"

    @classmethod
    def setUpClass(cls):
        global bot
        import bot as _bot
        cls.bot = _bot
        cls.saved_owner = runtime.OWNER_OPENID

    def setUp(self):
        # 改名节流是按群记流水账的模块级状态，测试之间不清理会互相串味。
        self.bot.reset_nick_flood()
        runtime.OWNER_OPENID = self.OWNER
        self.sent = []
        self._orig_reply = self.bot.safe_reply
        self._orig_judge = self.bot.judge_nick

        async def fake_reply(message, text):
            self.sent.append(text)

        async def fake_judge(nick):
            return None          # None = 放行，不因审核不可用而堵死本条测试

        self.bot.safe_reply = fake_reply
        self.bot.judge_nick = fake_judge
        runtime.RELATIONS.set_nick(self.GID, self.A, "阿强", source="claim")
        runtime.RELATIONS.set_nick(self.GID, self.B, "阿远", source="claim")

    def tearDown(self):
        self.bot.safe_reply = self._orig_reply
        self.bot.judge_nick = self._orig_judge
        runtime.OWNER_OPENID = self.saved_owner
        prefix = f"{self.GID}|"
        for k in [k for k in list(runtime.RELATIONS.records) if k.startswith(prefix)]:
            runtime.RELATIONS.records.pop(k, None)
        runtime.RENAMES.groups.pop(self.GID, None)

    def _nick_of(self, oid):
        return (runtime.RELATIONS.get(self.GID, oid, create=False) or {}).get("nick")

    async def test_member_claiming_a_taken_name_is_refused(self):
        await self.bot.handle_nick_command(
            object(), {"scope": "self", "nick": "阿强"}, self.GID, self.B, False, [])
        self.assertEqual(self._nick_of(self.B), "阿远", "重名被挡了，但档案被动过了")
        self.assertIn("已经有人叫这个", self.sent[-1])

    async def test_owner_cannot_assign_a_taken_name(self):
        """群主的改名权也不能造出两个同名的人。"""
        await self.bot.handle_nick_command(
            object(), {"scope": "other", "nick": "阿强"}, self.GID, self.OWNER, True, [self.B])
        self.assertEqual(self._nick_of(self.B), "阿远")
        self.assertIn("已经有人叫这个", self.sent[-1])

    async def test_member_can_still_overwrite_his_own_name(self):
        """「随时可以覆盖」：本人改自己的名字一路放行，不能被自己的旧名挡住。"""
        await self.bot.handle_nick_command(
            object(), {"scope": "self", "nick": "阿强"}, self.GID, self.A, False, [])
        self.assertEqual(self._nick_of(self.A), "阿强")

    async def test_owner_can_still_rename_to_a_free_name(self):
        await self.bot.handle_nick_command(
            object(), {"scope": "other", "nick": "小满"}, self.GID, self.OWNER, True, [self.B])
        self.assertEqual(self._nick_of(self.B), "小满")


class PersonalQuoteWiringTest(unittest.IsolatedAsyncioTestCase):
    """端到端接线（全 mock、内存档案）：个人原话必须真的走到本轮信封里。

    钉三件事：
      1. group_memory（每日层）只剩共享表达参考，个人材料一律在 personal_note（本轮层）；
      2. 渲染认的是**当前说话人的 sender**，别人的原话绝不串进来；
      3. 全程零模型调用 —— 渲染是纯本地代码路径。
    """

    GID = "TESTGID_PERSONAL_WIRE"
    ALICE = "OPENID_PW_ALICE"
    BOB = "OPENID_PW_BOB"
    QUOTE = "喝咖啡时我不要糖，喜欢黑咖啡"

    @classmethod
    def setUpClass(cls):
        global bot
        import bot as _bot
        cls.bot = _bot

    def setUp(self):
        import tempfile
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        import archive as archive_mod
        import runtime as _runtime

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

        self._orig = {
            "archive": _runtime.ARCHIVE,
            "reply_in_session": self.bot.reply_in_session,
            "call_model": self.bot.call_model,
            "knowledge_render": _runtime.KNOWLEDGE.render,
        }

        def _restore():
            _runtime.ARCHIVE = self._orig["archive"]
            self.bot.reply_in_session = self._orig["reply_in_session"]
            self.bot.call_model = self._orig["call_model"]
            _runtime.KNOWLEDGE.render = self._orig["knowledge_render"]
        self.addCleanup(_restore)

        _runtime.ARCHIVE = archive_mod.MessageArchive(self._tmp.name, keep_days=0)
        self.addCleanup(_runtime.ARCHIVE.close)
        _runtime.KNOWLEDGE.render = lambda *a, **k: ""

        self.calls = []
        self.model_calls = []

        async def fake_reply_in_session(message, session_id, user_text, **kwargs):
            self.calls.append(kwargs)
            return "（测试回复）", None, None          # delivery=None → 本轮到此为止

        async def fake_call_model(*a, **k):
            self.model_calls.append((a, k))
            return "（不该走到这里）"

        self.bot.reply_in_session = fake_reply_in_session
        self.bot.call_model = fake_call_model

        # 摘要：共享表达 + 一条来源核实的阿青原话（时间戳贴着现在，保证「新鲜」）
        src_ts = time.time() - 60
        _runtime.DIGESTS.groups[self.GID] = {"summary": {
            "brief": "",
            "data": {
                "style": [{"phrase": "绷不住了", "when": "看到离谱操作"}],
                "people": [{
                    "who": "阿青", "note": self.QUOTE, "quote": self.QUOTE,
                    "keywords": ["咖啡"], "ts": src_ts,
                    "evidence": {"group": self.GID, "sender": self.ALICE,
                                 "message_id": "pw-msg-1", "ts": src_ts,
                                 "quote": self.QUOTE},
                }],
            },
        }}
        self.addCleanup(lambda: _runtime.DIGESTS.groups.pop(self.GID, None))

        _runtime.RELATIONS.set_nick(self.GID, self.ALICE, "阿青", source="claim")
        _runtime.RELATIONS.set_nick(self.GID, self.BOB, "小白", source="claim")

        def _cleanup_records():
            for oid in (self.ALICE, self.BOB):
                _runtime.RELATIONS.records.pop(f"{self.GID}|{oid}", None)
            _runtime.RENAMES.groups.pop(self.GID, None)
        self.addCleanup(_cleanup_records)

        self.SimpleNamespace = SimpleNamespace
        self.AsyncMock = AsyncMock

    def _message(self, sender, text):
        import uuid
        return self.SimpleNamespace(
            id=f"pw-ev-{uuid.uuid4().hex}", content=text, group_openid=self.GID,
            author=self.SimpleNamespace(member_openid=sender),
            attachments=[], mentions=[])

    async def _drive(self, sender, text):
        fake_self = self.SimpleNamespace(
            robot=self.SimpleNamespace(id="BOTPWID", name="regular"))
        await self.bot.GroupBot.handle_group_msg(fake_self, self._message(sender, text),
                                                 is_at=True)

    async def test_personal_quote_reaches_the_turn_envelope(self):
        await self._drive(self.ALICE, "咖啡怎么选")
        self.assertEqual(len(self.calls), 1, "没走到 reply_in_session")
        ctx = self.calls[0]
        personal = ctx.get("personal_note") or ""
        daily = ctx.get("group_memory") or ""
        # 本轮层：本人、来源核实、话题命中 → 原话进信封，名字显示为当前称呼
        self.assertIn(prompts.MEMORY_MARK, personal)
        self.assertIn("阿青", personal)
        self.assertIn(self.QUOTE, personal)
        for identifier in (self.GID, self.ALICE, "pw-msg-1"):
            self.assertNotIn(identifier, personal, "来源标识不许进模型")
        # 每日层：只剩共享表达参考，个人材料一律不许混进来
        self.assertIn("绷不住了", daily)
        self.assertNotIn(self.QUOTE, daily)
        self.assertNotIn(prompts.MEMORY_MARK, daily)
        self.assertNotIn("说过", daily)
        # 称呼与游戏关系照常给到（与好感开关无关）
        self.assertIn("阿青", ctx.get("relation_note") or "")
        # 渲染全程本地：一次模型都没叫
        self.assertEqual(self.model_calls, [])

    async def test_other_speaker_gets_no_personal_material(self):
        """小白没有来源条目 —— 同一句话问出来，personal_note 必须是空。"""
        await self._drive(self.BOB, "咖啡怎么选")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0].get("personal_note") or "", "")
        # 小白的称呼行照常 —— 个人材料缺席不影响叫对人
        self.assertIn("小白", self.calls[0].get("relation_note") or "")


if __name__ == "__main__":
    unittest.main()

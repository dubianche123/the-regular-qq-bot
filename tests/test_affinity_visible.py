# -*- coding: utf-8 -*-
"""好感度要「看得见」：档位决定语气分寸，体现在怎么说上，不体现在嘴上说。

2026-09-21 群主反馈：好感度系统没任何体现。当时两处太软：LEVEL_HINTS 每档只有一句抽象描述，
模型基本不看，八档一个味儿；里程碑那段「自然地流露一下」也常常一句不提，于是改成每档写具体做法、
跨台阶时要求当场说出来。
2026-11-16 起后一条撤了：档位名和「要当场说出来」都不再给，前面又跟着一句「不许复述关系状态」，
是先摆出来再禁止。现在模型只看得到「跟 TA 说话的分寸」，交情只体现在语气上。
"""
import sys
import unittest

sys.path.insert(0, "..")

import relations


class LevelHintsAreActionableTest(unittest.TestCase):
    def test_every_level_has_a_concrete_instruction(self):
        """每档至少带一条具体行为（能做什么 / 不许做什么），不能只是抽象形容词。"""
        for key, hint in relations.LEVEL_HINTS.items():
            self.assertTrue(len(hint) >= 12, f"{key} 档的提示太短，模型不会当回事：{hint}")

    def test_close_levels_may_tease_openly(self):
        """熟到一定程度就该敢损敢护 —— 这是「熟」最直观的体感。"""
        for key in ("friend", "buddy"):
            self.assertIn("损", relations.LEVEL_HINTS[key])
        self.assertIn("偏心护短", relations.LEVEL_HINTS["soulmate"])

    def test_distant_levels_keep_distance(self):
        self.assertIn("别套近乎", relations.LEVEL_HINTS["distant"])
        self.assertIn("老相识", relations.LEVEL_HINTS["familiar"])

    def test_hints_are_not_all_the_same(self):
        """八档要是写出八句差不多的话，等于没分档。"""
        self.assertEqual(len(set(relations.LEVEL_HINTS.values())), len(relations.LEVEL_HINTS))


class InsultIsJudgedAsHostileTest(unittest.TestCase):
    """「小王我操你妈」连着说，好感度一分没掉（09-21）。现在由分诊那一题判，不靠词表。"""

    def test_attacks_count_jests_do_not(self):
        from regular import decision_prompts
        (q,) = decision_prompts.toward_bot_questions()
        self.assertIn("personal insults meant to hurt, harassment, crude sexual pestering", q["instructions"])
        self.assertIn("swearing in jest", q["instructions"])


class AttitudeNoteTest(unittest.TestCase):
    def test_hostility_distinguishes_close_and_distant_speakers_without_preaching(self):
        close = relations.build_attitude_note({"score": 60}, -1, mood_v=0.0, now=1000)
        self.assertIn("这轮态度", close)
        self.assertIn("别按平时那样认怂", close)
        self.assertIn("熟人", close)
        close_upset = relations.build_attitude_note(
            {"score": 60, "recent_attitude": "hostile", "recent_attitude_at": 900},
            -1, mood_v=-0.4, now=1000)
        self.assertIn("本来就烦", close_upset)

        distant = relations.build_attitude_note({}, -1, mood_v=0.0, now=1000)
        self.assertIn("不用陪着接梗", distant)
        self.assertNotIn("熟人", distant)

    def test_low_global_mood_does_not_change_first_time_hostility(self):
        for score in (0, 60):
            with self.subTest(score=score):
                rec = {"score": score}
                first = relations.build_attitude_note(rec, -1, now=1000)
                self.assertEqual(relations.build_attitude_note(rec, -1, mood_v=-0.75, now=1000), first)

                rec.update(recent_attitude="hostile", recent_attitude_at=900)
                repeated = relations.build_attitude_note(rec, -1, now=1000)
                self.assertIn("又来", repeated)
                self.assertNotIn("本来就烦", repeated)
                self.assertIn("本来就烦", relations.build_attitude_note(rec, -1, mood_v=-0.75, now=1000))
                expired = 900 + 2 * 3600 + 1
                self.assertEqual(relations.build_attitude_note(rec, -1, mood_v=-0.75, now=expired), first)

    def test_recent_hostility_gives_person_scoped_residual_chill_and_reconciles_on_warmth(self):
        rec = {"recent_attitude": "hostile", "recent_attitude_at": 900}
        chill = relations.build_attitude_note(rec, 0, mood_v=0.0, now=1000)
        self.assertIn("余气", chill)
        self.assertIn("问正事就正常答", chill)
        self.assertIn("别主动翻旧账", chill)
        stronger = relations.build_attitude_note(rec, 0, mood_v=-0.4, now=1000)
        self.assertIn("火气还没全消", stronger)

        repaired = relations.build_attitude_note(rec, 1, mood_v=-0.4, now=1000)
        self.assertIn("示好给台阶", repaired)
        self.assertEqual(relations.build_attitude_note(
            rec, 0, mood_v=-0.4, now=900 + relations.ATTITUDE_MEMORY + 1), "")

    def test_innocent_bystander_gets_no_attitude_note_even_when_global_mood_is_low(self):
        self.assertEqual(relations.build_attitude_note({}, 0, mood_v=-0.75, now=1000), "")
        self.assertEqual(relations.build_attitude_note({}, 1, mood_v=-0.75, now=1000), "")
        warm_rec = {"recent_attitude": "warm", "recent_attitude_at": 900}
        self.assertEqual(relations.build_attitude_note(warm_rec, 0, mood_v=-0.75, now=1000), "")

    def test_attitude_memory_and_mood_penalty_window_are_code_owned_and_bounded(self):
        store = relations.RelationStore()
        rec = store.remember_attitude("g", "u", "hostile", now=100)
        self.assertEqual((rec["recent_attitude"], rec["recent_attitude_at"]), ("hostile", 100))
        with self.assertRaises(ValueError):
            store.remember_attitude("g", "u", "arbitrary", now=101)

        self.assertTrue(store.consume_mood_penalty("g", "u", now=100))
        self.assertFalse(store.consume_mood_penalty("g", "u", now=100 + relations.MOOD_PENALTY_WINDOW - 1))
        self.assertTrue(store.consume_mood_penalty("g", "other", now=120))
        self.assertTrue(store.consume_mood_penalty("g", "u", now=100 + relations.MOOD_PENALTY_WINDOW))

        restored = relations.RelationStore()
        restored.hydrate({"g|bad": {"score": 0, "recent_attitude": "invalid",
                                    "recent_attitude_at": "bad", "recent_mood_penalty_at": float("nan")}})
        bad = restored.get("g", "bad", create=False)
        self.assertNotIn("recent_attitude", bad)
        self.assertNotIn("recent_mood_penalty_at", bad)


class TierShowsUpAsToneTest(unittest.TestCase):
    REC = {"score": 12, "nick": "阿强", "interactions": 20, "last_seen": 0, "first_seen": 0}

    def test_note_gives_the_tone_not_the_tier(self):
        note = relations.build_relation_note(self.REC, "some-openid")
        self.assertIn("跟 TA 说话的分寸：" + relations.LEVEL_HINTS["acquaintance"], note)
        for _, _, label in relations.LEVELS:
            self.assertNotIn(label, note)
        self.assertFalse(any(c.isdigit() for c in note), note)

    def test_names_remain_when_the_current_turn_supplies_its_own_style(self):
        rec = dict(self.REC, mode="护短")
        self.assertIn("相处风格：" + relations.PERSONA_MODES["护短"],
                      relations.build_relation_note(rec, "some-openid"))
        for interactions in (0, 20):
            with self.subTest(interactions=interactions):
                note = relations.build_relation_note(
                    dict(rec, interactions=interactions), "some-openid",
                    other_names=["小林"], include_style=False)
                self.assertIn("【称呼与分寸】", note)
                self.assertIn("当前称呼：阿强", note)
                self.assertIn("群里其他人的称呼：小林", note)
                self.assertNotIn("友善地接话", note)
                self.assertNotIn("跟 TA 说话的分寸", note)
                self.assertNotIn("相处风格", note)

    def test_hints_carry_no_relationship_words_to_repeat(self):
        for key, hint in relations.LEVEL_HINTS.items():
            for word in ("不太熟", "有印象而已", "经常见到", "关系不错", "铁得很", "最亲近的人"):
                self.assertNotIn(word, hint, key)

    def test_old_pending_milestones_are_not_announced(self):
        """老档里可能还留着一条待播报的里程碑：照常读，不再要它说出来。"""
        rec = dict(self.REC, pending_milestone={"from": "familiar", "to": "acquaintance", "ts": 0})
        note = relations.build_relation_note(rec, "some-openid")
        self.assertNotIn("刚刚的变化", note)
        self.assertNotIn("当场说出来", note)
        self.assertNotIn("不许向 TA 复述", note, "没摆出关系状态，也就不用再禁止它复述")


class ToneTierOverridesPersonaTest(unittest.TestCase):
    def test_the_head_tells_model_the_tone_wins(self):
        import prompts
        self.assertIn("「称呼与分寸」是你跟 TA 说话的分寸，优先级高于人设里的默认语气", prompts.PROMPT_SHARED_RULES)


if __name__ == "__main__":
    unittest.main(verbosity=2)

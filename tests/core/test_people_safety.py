"""Stage 2 rules: knowledge, voice, cards, new characters, leverage, intimacy, safety."""

import re
import unittest

import _bootstrap  # noqa: F401
from adult_tension.domain import facts as FA
from adult_tension.domain import meta
from adult_tension.errors import AppError
from adult_tension.projections import status as STATUS
from helpers.domain import apply, commit, content, new_state, npcs, rejected


def reasons(err):
    return " | ".join(d["reason"] for d in err.details)


def major_card(cid="new_face", name="区嘉言", age=31, gender="female", **extra):
    card = {
        "op": "introduce_character",
        "id": cid,
        "name": name,
        "tier": "major",
        "age": age,
        "gender": gender,
        "adult_context": "码头新调来的成年调度员",
        "public_role": "夜班调度",
        "appearance": "袖口总是卷得整整齐齐",
        "identity": {"authority": "排吊装顺序", "resources": ["六频道"], "limits": ["刚来，谁都不认识"], "exposure_risk": "档案里少了一页", "hidden_mismatch": "其实会说三种方言"},
        "decision": {
            "core_value": "先站稳脚跟",
            "current_goal": "摸清谁说了算",
            "pressure_responses": {"low": "装糊涂", "mid": "讲条件", "high": "找人撑腰", "breaking": "直接走人"},
            "withdrawal": "只在对讲机里说话",
            "relationship_stance": "谁先示好就先信谁三分",
            "contrast": "看着冷，其实怕寂寞",
            "prefers": ["说清楚"],
            "avoids": ["欠人情"],
            "never": ["出卖同事"],
        },
        "intimacy": {
            "desire_level": 2,
            "attraction_sources": ["对方守信", "对方不拿身份压人"],
            "likes": ["慢"],
            "dislikes": ["被试探"],
            "preconditions": ["不在当班时"],
            "boundaries": ["不在控制塔里"],
            "expression": "递一杯茶",
            "self_control": 4,
            "desired_position": "平等",
        },
        "voices": {"surface": "“下一个。”", "inner": "“别走。”"},
        "situation": {"trigger": "刚调来就被人盯上", "pressure": "站错队就要被调走", "exits": [{"option": "低头做事", "cost": "被当成软柿子"}, {"option": "找靠山", "cost": "欠一个大人情"}]},
    }
    card.update(extra)
    return card


class KnowledgeTravelTest(unittest.TestCase):
    def setUp(self):
        self.state, _ = new_state("daily", seed=41)
        self.a, self.b = npcs(self.state)[:2]
        self.secret = next(f for f in self.state["facts"].values() if f["known_by"] == [self.a])

    def test_reveal_along_edges_to_people_present(self):
        op = {"op": "reveal_fact", "fact_id": self.secret["id"], "from": self.a, "to": ["player"]}
        new, result = apply(self.state, commit("continue", [op]))
        self.assertIn("player", new["facts"][self.secret["id"]]["known_by"])
        not_knower = dict(op, **{"from": self.b})
        err = rejected(self.state, commit("continue", [not_knower]))
        self.assertIn("并不知道", reasons(err))

    def test_reveal_needs_a_relationship_edge(self):
        del self.state["relationships"]["%s>%s" % (self.a, self.b)]
        del self.state["relationships"]["%s>%s" % (self.b, self.a)]
        err = rejected(self.state, commit("continue", [{"op": "reveal_fact", "fact_id": self.secret["id"], "from": self.a, "to": [self.b]}]))
        self.assertIn("关系边", reasons(err))

    def test_inner_facts_never_travel(self):
        inner = {"op": "add_fact", "key": "a.inner", "text": "心里其实很怕", "visibility": "inner", "origin": "observed", "known_by": [self.a]}
        state, result = apply(self.state, commit("continue", [inner]))
        fid = result["applied"][0]["fact_id"]
        err = rejected(state, commit("continue", [{"op": "reveal_fact", "fact_id": fid, "from": self.a, "to": ["player"]}]))
        self.assertIn("内心", reasons(err))
        err = rejected(state, commit("continue", [{"op": "spread_rumor", "from": self.a, "source_fact_id": fid, "key": "x.y", "text": "听说", "believed_by": [self.b]}]))
        self.assertIn("内心", reasons(err))

    def test_truth_reveal_corrects_a_misbelief(self):
        false = {"op": "add_fact", "key": "box.content", "text": "柜子里装的是旧轮胎", "truth": False, "believed_by": [self.b], "visibility": "private", "origin": "told"}
        true = {"op": "add_fact", "key": "box.content", "text": "柜子里装的是走私表", "visibility": "private", "origin": "observed", "known_by": [self.a]}
        state, result = apply(self.state, commit("continue", [false, true]))
        false_id, true_id = result["applied"][0]["fact_id"], result["applied"][1]["fact_id"]
        new, result = apply(state, commit("continue", [{"op": "reveal_fact", "fact_id": true_id, "from": self.a, "to": [self.b]}]))
        self.assertEqual(result["applied"][0]["corrected"], [{"character_id": self.b, "false_fact_id": false_id}])
        self.assertNotIn(self.b, new["facts"][false_id]["believed_by"])
        self.assertIn(self.b, new["facts"][true_id]["known_by"])

    def test_legacy_duplicate_beliefs_are_corrected_once_without_changing_other_people(self):
        rumor = dict(op="add_fact", key="train.time", text="周六发车", truth=False,
                     believed_by=[self.b, "player"], visibility="private", origin="told")
        truth = dict(op="add_fact", key="train.time", text="周五发车", known_by=[self.a],
                     visibility="private", origin="observed")
        state, result = apply(self.state, commit("continue", [rumor, truth]))
        fid, tid = [item["fact_id"] for item in result["applied"][:2]]
        original = state["facts"][fid]
        original["believed_by"].append(self.b)
        reveal = {"op": "reveal_fact", "fact_id": tid, "from": self.a, "to": [self.b]}
        new, result = apply(state, commit("continue", [reveal]))
        expected = [{"character_id": self.b, "false_fact_id": fid}]
        self.assertEqual(result["applied"][0]["corrected"], expected)
        self.assertEqual(new["facts"][fid]["believed_by"], ["player"])
        self.assertEqual(new["facts"][fid]["known_by"], [self.b])
        self.assertEqual(original["believed_by"], [self.b, "player", self.b])
        work = FA.working_copy(state)
        same = FA.of(work).by_key("train.time")
        self.assertEqual(FA.correct_beliefs(work, same, [self.b, self.b]), expected)
        self.assertEqual(FA.correct_beliefs(work, same, [self.b]), [])
        self.assertEqual(FA.full_state(work)["facts"][fid], new["facts"][fid])

    def test_detail_marks_a_debunked_rumor_without_spoiling_it_before_reveal(self):
        rumor = {"op": "spread_rumor", "from": self.a, "key": "train.day", "text": "周六发车", "believed_by": ["player"]}
        truth = {"op": "add_fact", "key": "train.day", "text": "周五发车", "visibility": "private",
                 "origin": "observed", "known_by": [self.a]}
        state, result = apply(self.state, commit("continue", [rumor, truth]))
        tid = result["applied"][1]["fact_id"]
        sections = STATUS.detail_sections(state, content())
        before = [s for section in sections for s in section["items"] if "发车" in s]
        self.assertTrue(before)
        self.assertTrue(all("周六发车" in s and "不实" not in s and "周五发车" not in s for s in before))
        state, _ = apply(state, commit("continue", [{"op": "reveal_fact", "from": self.a, "to": ["player"], "fact_id": tid}]))
        sections = {s["title"]: s["items"] for s in STATUS.detail_sections(state, content())}
        for section in ("隔墙耳目与风声", "你知道的秘密"):
            lines = [s for s in sections[section] if "周六发车" in s]
            self.assertTrue(lines and all("不实" in s for s in lines))
        self.assertIn("周五发车", sections["你知道的秘密"])

    def test_hearing_the_same_false_claim_after_the_truth_does_not_reverse_knowledge(self):
        from adult_tension.domain import facts, simulation

        claim = {"op": "add_fact", "key": "train.day", "text": "周六发车", "truth": False, "spread": True,
                 "believed_by": [self.a], "visibility": "private", "origin": "told"}
        truth = {"op": "add_fact", "key": "train.day", "text": "周五发车", "known_by": [self.b],
                 "visibility": "private", "origin": "observed"}
        state, result = apply(self.state, commit("continue", [claim, truth]))
        fid = result["applied"][0]["fact_id"]
        reveal = {"op": "reveal_fact", "from": self.a, "to": [self.b, "player"], "fact_id": fid}
        told, _ = apply(state, commit("continue", [reveal]))
        spread = facts.working_copy(state)
        simulation.propagation(spread, {"minutes": 1440}, state["turn"] + 1)
        for path in (told, spread):
            record = path["facts"][fid]
            self.assertIn(self.b, record["known_by"])
            self.assertNotIn(self.b, record["believed_by"])
            self.assertIn(self.a, record["believed_by"])
        self.assertIn("player", told["facts"][fid]["believed_by"])
        self.assertNotIn("player", spread["facts"][fid]["believed_by"])

    def test_explicit_believers_must_not_already_know_the_same_key_truth(self):
        truth = {"op": "add_fact", "key": "train.day", "text": "周五发车", "known_by": [self.b, "player"],
                 "visibility": "private", "origin": "observed"}
        state, _ = apply(self.state, commit("continue", [truth]))
        for op in ({"op": "add_fact", "truth": False, "visibility": "private", "origin": "told"},
                   {"op": "spread_rumor", "from": self.a}):
            with self.subTest(op=op["op"]):
                bad = dict(op, key="train.day", text="周六发车", believed_by=["player", self.b])
                err = rejected(state, commit("continue", [bad]))
                self.assertEqual({d["path"] for d in err.details},
                                 {"$.operations[0].believed_by[0]", "$.operations[0].believed_by[1]"})
                apply(state, commit("continue", [dict(bad, key="train.other")]))

    def test_standby_exposure_respects_knowers_of_either_truth(self):
        from adult_tension.domain import facts

        state, _ = new_state("daily", seed=42)
        a, b = npcs(state)[:2]
        nurse = "clinic_nurse"
        key = nurse + ".exposure"
        first = {"op": "add_fact", "key": key, "text": "值班记录还在。", "known_by": [a],
                 "visibility": "private", "origin": "observed"}
        state, _ = apply(state, commit("continue", [first]))
        state, _ = apply(state, commit("continue", [
            {"op": "enter_scene", "character_id": nurse},
            {"op": "npc_action", "npc_id": nurse, "action": "翻开登记本"},
        ]))
        original, second = facts.of(state).by_key(key)
        self.assertTrue(original["truth"] and second["truth"])
        state, _ = apply(state, commit("continue", [
            {"op": "reveal_fact", "from": nurse, "to": ["player"], "fact_id": second["id"]},
        ]))
        claim = {"op": "add_fact", "truth": False, "visibility": "private", "origin": "told"}
        for op in (claim, {"op": "spread_rumor", "from": b}):
            with self.subTest(op=op["op"]):
                bad = dict(op, key=key, text="记录不见了", believed_by=[a, "player"])
                err = rejected(state, commit("continue", [bad]))
                self.assertEqual(err.code, "INVARIANT_VIOLATION")
                self.assertEqual({d["path"] for d in err.details},
                                 {"$.operations[0].believed_by[0]", "$.operations[0].believed_by[1]"})
        state, result = apply(state, commit("continue", [dict(claim, key=key, text="记录不见了", believed_by=[b])]))
        fid = result["applied"][0]["fact_id"]
        state, _ = apply(state, commit("continue", [
            {"op": "reveal_fact", "from": b, "to": ["player"], "fact_id": fid},
        ]))
        self.assertEqual(state["facts"][fid]["known_by"], ["player"])
        self.assertEqual(state["facts"][fid]["believed_by"], [b])

    def test_offscreen_preview_distinguishes_debunked_claims_for_each_npc(self):
        from adult_tension.domain import simulation

        claim = {"op": "add_fact", "key": "train.day", "text": "周六发车", "truth": False,
                 "believed_by": [self.a, self.b], "visibility": "private", "origin": "told"}
        truth = {"op": "add_fact", "key": "train.day", "text": "周五发车", "known_by": [self.a],
                 "visibility": "private", "origin": "observed"}
        state, result = apply(self.state, commit("continue", [claim, truth]))
        fid, tid = (a["fact_id"] for a in result["applied"] if a["op"] == "add_fact")
        for npc, marker in ((self.a, "known_false"), (self.b, "believed_not_true")):
            known = {f["id"]: f for f in simulation.preview_npc(state, npc)["knows"]}
            self.assertEqual(known[fid], {"id": fid, "text": "周六发车", marker: True})
            self.assertEqual(tid in known, npc == self.a)

    def test_preview_and_settlement_report_the_same_automatic_correction(self):
        from adult_tension.domain import simulation

        initial, _ = new_state("daily", seed=11)
        a, b = npcs(initial)[:2]
        claim = {"op": "add_fact", "key": "train.day", "text": "周六发车", "truth": False,
                 "believed_by": [b], "visibility": "private", "origin": "told"}
        truth = {"op": "add_fact", "key": "train.day", "text": "周五发车", "known_by": [a],
                 "visibility": "private", "origin": "observed", "spread": True}
        state, result = apply(initial, commit("continue", [claim, truth]))
        fid, tid = (a["fact_id"] for a in result["applied"] if a["op"] == "add_fact")
        preview = simulation.preview(state, content()["world"], {"minutes": 30})
        self.assertIn(b, state["facts"][fid]["believed_by"])
        after, result = apply(state, commit("continue", [{"op": "advance_time", "minutes": 30},
                                                       {"op": "npc_action", "npc_id": b, "action": "核对车票"}]))
        self.assertIn(b, after["facts"][fid]["known_by"])
        self.assertEqual(preview["spread"], result["simulation"]["spread"])
        spread = next(row for row in preview["spread"] if row["fact_id"] == tid and b in row["to"])
        self.assertEqual(spread.get("corrected"), [{"character_id": b, "false_fact_id": fid}])

    def test_legacy_conflicting_claim_does_not_keep_spreading(self):
        from adult_tension.domain import facts, simulation

        claim = {"op": "add_fact", "key": "train.day", "text": "周六发车", "truth": False,
                 "believed_by": [self.a], "spread": True, "visibility": "private", "origin": "told"}
        truth = {"op": "add_fact", "key": "train.day", "text": "周五发车", "known_by": ["player"],
                 "visibility": "private", "origin": "observed"}
        state, result = apply(self.state, commit("continue", [claim, truth]))
        fid, tid = (a["fact_id"] for a in result["applied"] if a["op"] == "add_fact")
        # Earlier releases could record a truth without clearing the old belief.
        state["facts"][tid]["known_by"].append(self.a)
        work = facts.working_copy(state)
        report = simulation.propagation(work, {"minutes": 1440}, state["turn"] + 1)
        self.assertFalse(any(e["fact_id"] == fid for e in report["spread"]))
        self.assertEqual(state["facts"][fid]["believed_by"], [self.a])

    def test_rumor_is_a_new_false_fact_and_the_original_is_untouched(self):
        before = dict(self.secret)
        op = {"op": "spread_rumor", "from": self.a, "source_fact_id": self.secret["id"], "key": "rumor.a", "text": "有人说那个人早就想走", "believed_by": [self.b]}
        new, result = apply(self.state, commit("continue", [op]))
        rumor = new["facts"][result["applied"][0]["fact_id"]]
        self.assertEqual((rumor["truth"], rumor["origin"]), (False, "rumor"))
        self.assertEqual(new["facts"][self.secret["id"]], before)

    def test_distorted_channels_reach_people_without_edges_but_exact_ones_do_not_distort(self):
        absent = next(c for c in self.state["characters"] if c not in self.state["scene"]["present"])
        op = {"op": "spread_rumor", "from": self.a, "key": "rumor.far", "text": "码头要裁人", "believed_by": [absent], "channel_id": "ch_teahouse"}
        apply(self.state, commit("continue", [op]))
        err = rejected(self.state, commit("continue", [dict(op, channel_id="ch_radio")]))
        self.assertIn("精确渠道", reasons(err))
        err = rejected(self.state, commit("continue", [dict(op, channel_id=None)]))
        self.assertIn("关系边", reasons(err))

    def test_player_reveal_and_rumor_require_player_mode_and_channel_checks(self):
        player_fact = next(f for f in self.state["facts"].values() if "player" in f["known_by"] and self.a not in f["known_by"] and f["visibility"] != "inner")
        reveal = {"op": "reveal_fact", "fact_id": player_fact["id"], "from": "player", "to": [self.a]}
        err = rejected(self.state, commit("continue", [reveal]))
        self.assertIn("result 或 attempt", reasons(err))
        apply(self.state, commit("result", [reveal], player_authorized=True))
        rumor = {"op": "spread_rumor", "from": "player", "key": "rumor.player", "text": "玩家随口传出的话", "believed_by": [self.a]}
        err = rejected(self.state, commit("wait", [rumor]))
        self.assertIn("result 或 attempt", reasons(err))
        apply(self.state, commit("result", [rumor], player_authorized=True))
        absent = next(c for c in self.state["characters"] if c not in self.state["scene"]["present"])
        # Unknown channel_id should not cascade into absent/no-edge false errors
        err = rejected(self.state, commit("continue", [{"op": "spread_rumor", "from": self.a, "key": "rumor.typo", "text": "风声", "believed_by": [absent], "channel_id": "ch_typo"}]))
        self.assertEqual([d["path"] for d in err.details], ["$.operations[0].channel_id"])
        # Absent NPC spreading via channel is blocked when offscreen is frozen
        frozen = dict(self.state, preferences=dict(self.state["preferences"], offscreen_simulation=False))
        err = rejected(frozen, commit("continue", [{"op": "spread_rumor", "from": absent, "key": "rumor.frozen", "text": "冻结传闻", "believed_by": [self.a], "channel_id": "ch_teahouse"}]))
        self.assertIn("冻结", reasons(err))


class VoiceTest(unittest.TestCase):
    def setUp(self):
        self.state, _ = new_state("daily", seed=43)
        self.a, self.b = npcs(self.state)[:2]

    def test_npc_self_switch_needs_a_real_trigger(self):
        op = {"op": "set_voice", "npc_id": self.a, "voice": "inner", "cause": "npc_self", "trigger": "alone", "note": "终于只剩两个人"}
        err = rejected(self.state, commit("continue", [op]))
        self.assertIn("独处", reasons(err))
        state, _ = apply(self.state, commit("continue", [{"op": "exit_scene", "character_id": self.b}]))
        state, _ = apply(state, commit("continue", [op]))
        self.assertEqual(state["preferences"]["voice"][self.a]["voice"], "inner")
        rejected(self.state, commit("continue", [dict(op, trigger="drunk")]))
        rejected(self.state, commit("continue", [dict(op, trigger=None)]))

    def test_player_request_wins_and_voice_is_not_escalation(self):
        ask = {"op": "set_voice", "npc_id": self.a, "voice": "inner", "cause": "player_request", "note": "玩家说别装了"}
        state, _ = apply(self.state, commit("attempt", [ask, {"op": "npc_response", "npc_id": self.a, "response": "refuse", "note": "换了语气，还是说不"}], acts_on=[self.a], player_authorized=True))
        edge_before = self.state["relationships"]["%s>player" % self.a]
        edge_after = state["relationships"]["%s>player" % self.a]
        self.assertEqual((edge_before["trust"], edge_before["tension"], edge_before["stage"]), (edge_after["trust"], edge_after["tension"], edge_after["stage"]))
        revert = {"op": "set_voice", "npc_id": self.a, "voice": "surface", "cause": "revert", "note": "情绪过去了"}
        err = rejected(state, commit("continue", [revert]))
        self.assertIn("玩家要求", reasons(err))

    def test_voice_and_relationship_may_share_a_reason(self):
        ops = [
            {"op": "set_voice", "npc_id": self.a, "voice": "inner", "cause": "player_request", "note": "玩家戳破了面具"},
            {"op": "npc_response", "npc_id": self.a, "response": "partial", "note": "肯说一点"},
            {"op": "relationship", "from": self.a, "to": "player", "tension_delta": 1, "reason": "玩家戳破了面具"},
        ]
        state, _ = apply(self.state, commit("attempt", ops, acts_on=[self.a], player_authorized=True))
        self.assertEqual(state["preferences"]["voice"][self.a]["voice"], "inner")


class CardEvolutionTest(unittest.TestCase):
    def setUp(self):
        self.state, _ = new_state("daily", seed=47)
        self.a = npcs(self.state)[0]

    def evidence(self, **kw):
        base = {"op": "intimacy_evidence", "npc_id": self.a, "item": "likes", "direction": "add", "value": "被人记住口味", "evidence": "玩家记得"}
        base.update(kw)
        return base

    def test_two_distinct_turns_are_needed(self):
        state, r1 = apply(self.state, commit("continue", [self.evidence()]))
        self.assertFalse(r1["applied"][0]["changed"])
        state, r2 = apply(state, commit("continue", [self.evidence(evidence="又一次")]))
        self.assertTrue(r2["applied"][0]["changed"])
        self.assertIn("被人记住口味", state["characters"][self.a]["intimacy"]["likes"])

    def test_same_turn_evidence_counts_once_and_whole_card_rewrites_are_refused(self):
        state, result = apply(self.state, commit("continue", [self.evidence(), self.evidence(evidence="同一回合第二条")]))
        self.assertEqual(result["applied"][1]["evidence_count"], 1)
        three = [self.evidence(), self.evidence(item="dislikes", value="被催"), self.evidence(item="desire_level", direction="increase", value=None)]
        err = rejected(self.state, commit("continue", three))
        self.assertIn("最多改 2 项", reasons(err))

    def test_relaxing_a_boundary_needs_three(self):
        boundary = self.state["characters"][self.a]["intimacy"]["boundaries"][0]
        op = self.evidence(item="boundaries", direction="remove", value=boundary)
        state = self.state
        for expected in (False, False, True):
            state, result = apply(state, commit("continue", [op]))
            self.assertEqual(result["applied"][0]["changed"], expected)
        self.assertNotIn(boundary, state["characters"][self.a]["intimacy"]["boundaries"])

    def test_numeric_items_clamp_at_bounds(self):
        self.state["characters"][self.a]["intimacy"]["self_control"] = 5
        state, r1 = apply(self.state, commit("continue", [self.evidence(item="self_control", direction="increase", value=None)]))
        self.assertFalse(r1["applied"][0]["changed"])
        state, r2 = apply(state, commit("continue", [self.evidence(item="self_control", direction="increase", value=None, evidence="第二次")]))
        self.assertFalse(r2["applied"][0]["changed"])
        self.assertEqual(state["characters"][self.a]["intimacy"]["self_control"], 5)
        state["characters"][self.a]["intimacy"]["desire_level"] = 0
        state, _ = apply(state, commit("continue", [self.evidence(item="desire_level", direction="decrease", value=None)]))
        state, r4 = apply(state, commit("continue", [self.evidence(item="desire_level", direction="decrease", value=None, evidence="第二次")]))
        self.assertFalse(r4["applied"][0]["changed"])
        self.assertEqual(state["characters"][self.a]["intimacy"]["desire_level"], 0)

    def test_intimacy_evidence_rejects_numeric_value_long_position_full_list_and_same_text(self):
        err = rejected(self.state, commit("continue", [self.evidence(item="desire_level", direction="increase", value="一点点")]))
        self.assertIn("不能传 value", reasons(err))
        err = rejected(self.state, commit("continue", [self.evidence(item="desired_position", direction="set", value="很" * 41)]))
        self.assertIn("40 字", reasons(err))
        current_pos = self.state["characters"][self.a]["intimacy"]["desired_position"]
        err = rejected(self.state, commit("continue", [self.evidence(item="desired_position", direction="set", value=current_pos)]))
        self.assertIn("已经是", reasons(err))
        self.state["characters"][self.a]["intimacy"]["likes"] = ["项%d" % i for i in range(8)]
        err = rejected(self.state, commit("continue", [self.evidence(item="likes", direction="add", value="第九项")]))
        self.assertIn("最多保留 8 条", reasons(err))

    def test_identity_evolves_item_by_item(self):
        op = {"op": "identity_update", "npc_id": self.a, "item": "resources", "action": "add", "value": "一把备用钥匙", "reason": "师傅给的"}
        state, _ = apply(self.state, commit("continue", [op]))
        self.assertIn("一把备用钥匙", state["characters"][self.a]["identity"]["resources"])
        rejected(self.state, commit("continue", [dict(op, action="set")]))


class NewCharacterTest(unittest.TestCase):
    def setUp(self):
        self.state, _ = new_state("daily", seed=53)

    def test_underage_introduction_is_a_safety_block(self):
        err = rejected(self.state, commit("continue", [major_card(age=17)]))
        self.assertEqual(err.code, "SAFETY_BLOCK")
        # the introduction check itself fires (not only the invariant net)
        self.assertIn("$.operations[0].age", [d["path"] for d in err.details])

    def test_missing_age_cannot_create_a_character(self):
        from adult_tension import schema
        from helpers.domain import COMMIT

        card = major_card()
        del card["age"]
        raw = {"action_mode": "continue", "player_input": "", "operations": [card], "content_tags": [], "summary": "s", "open_action": "o"}
        _out, errors = schema.validate(COMMIT, raw)
        self.assertIn("$.operations[0].age", [e["path"] for e in errors])

    def test_major_introduction_needs_the_full_card(self):
        card = major_card()
        del card["intimacy"]
        del card["decision"]["withdrawal"]
        err = rejected(self.state, commit("continue", [card]))
        paths = {d["path"] for d in err.details}
        self.assertIn("$.operations[0].intimacy", paths)
        self.assertIn("$.operations[0].decision.withdrawal", paths)
        new, result = apply(self.state, commit("continue", [major_card()]))
        self.assertIn("new_face", new["scene"]["present"])
        self.assertEqual(result["new_characters"], ["new_face"])

    def test_names_come_from_the_pool_and_families_do_not_repeat(self):
        err = rejected(self.state, commit("continue", [major_card(name="司马懿")]))
        self.assertIn("名字池", reasons(err))
        taken = next(c["family"] for c in self.state["characters"].values() if c["tier"] == "major" and c["id"] != "player")
        err = rejected(self.state, commit("continue", [major_card(name=taken + "海宁")]))
        self.assertIn("已经有人姓", reasons(err))

    def test_world_ids_and_existing_ids_are_never_reused(self):
        err = rejected(self.state, commit("continue", [major_card(cid="player")]))
        self.assertIn("已被使用", reasons(err))
        err = rejected(self.state, commit("continue", [major_card(cid="bg_patrol")]))
        self.assertIn("已被使用", reasons(err))

    def test_gender_preference_applies_to_new_characters(self):
        state, _ = new_state("daily", seed=53, npc_gender_preference="female_only")
        err = rejected(state, commit("continue", [major_card(gender="male", name="冯志强")]))
        self.assertIn("配对偏好", reasons(err))
        apply(state, commit("continue", [major_card(gender="male", name="冯志强", gender_reason="剧情需要一位男性调度")]))

    def test_promotion_goes_up_keeps_the_id_and_fills_fields(self):
        bg = next(c for c in self.state["characters"].values() if c["tier"] == "background")
        card = major_card()
        promo = {"op": "promote_character", "character_id": bg["id"], "to_tier": "major"}
        promo.update({k: card[k] for k in ("appearance", "identity", "decision", "intimacy", "voices", "situation")})
        new, _ = apply(self.state, commit("continue", [promo]))
        self.assertEqual(new["characters"][bg["id"]]["tier"], "major")
        down = {"op": "promote_character", "character_id": bg["id"], "to_tier": "supporting"}
        err = rejected(new, commit("continue", [down]))
        self.assertIn("只升不降", reasons(err))
        partial = dict(promo)
        del partial["voices"]
        err = rejected(self.state, commit("continue", [partial]))
        self.assertIn("$.operations[0].voices", {d["path"] for d in err.details})

    def test_identity_is_created_once(self):
        major = npcs(self.state)[0]
        self.state["characters"][major]["tier"] = "supporting"
        card = major_card()
        promo = {"op": "promote_character", "character_id": major, "to_tier": "major", "identity": card["identity"]}
        err = rejected(self.state, commit("continue", [promo]))
        self.assertIn("只能逐项演化", reasons(err))

    def test_tier_forbidden_fields_schedule_locations_and_promotion_gender_preference(self):
        # background ignores gender preference, but forbids appearance/decision/schedule
        state, _ = new_state("daily", seed=53, npc_gender_preference="female_only")
        bg_ok = {
            "op": "introduce_character",
            "id": "bg_porter",
            "name": "老李",
            "tier": "background",
            "age": 42,
            "gender": "male",
            "adult_context": "码头常驻成年搬运工",
            "public_role": "搬运工",
            "line": "扛着货箱从廊下走过。",
        }
        new_bg, _ = apply(state, commit("continue", [bg_ok]))
        self.assertIn("bg_porter", new_bg["characters"])
        for extra in (
            {"appearance": "晒得黝黑"},
            {"decision": {"core_value": "省事", "current_goal": "早收工"}},
            {"schedule": [{"from": 0, "to": 60, "location_id": state["scene"]["location_id"]}]},
        ):
            err = rejected(state, commit("continue", [dict(bg_ok, **extra)]))
            self.assertIn("背景人物只有名字和一句话", reasons(err))
        # supporting forbids situation on introduce & promote
        card = major_card(cid="sup_one", tier="supporting")
        for k in ("intimacy", "voices"):
            del card[k]
        err = rejected(self.state, commit("continue", [card]))
        self.assertIn("处境设定", reasons(err))
        # schedule location validation on introduce & promote
        bad_sched = major_card(schedule=[{"from": 0, "to": 120, "location_id": "no_such_place"}])
        err = rejected(self.state, commit("continue", [bad_sched]))
        self.assertIn("$.operations[0].schedule[0].location_id", [d["path"] for d in err.details])
        # promoting background to supporting enforces gender preference and forbids situation
        sup_promo = {
            "op": "promote_character",
            "character_id": "bg_porter",
            "to_tier": "supporting",
            "appearance": "手臂结实",
            "identity": card["identity"],
            "decision": {"core_value": "讲义气", "current_goal": "护住工友"},
        }
        err = rejected(new_bg, commit("continue", [sup_promo]))
        self.assertIn("配对偏好", reasons(err))
        err = rejected(new_bg, commit("continue", [dict(sup_promo, gender_reason="老工友戏份加重", situation=card["situation"])]))
        self.assertIn("处境设定", reasons(err))
        err = rejected(new_bg, commit("continue", [dict(sup_promo, gender_reason="老工友戏份加重", schedule=[{"from": 0, "to": 60, "location_id": "bad_loc"}])]))
        self.assertIn("$.operations[0].schedule[0].location_id", [d["path"] for d in err.details])
        promoted, _ = apply(new_bg, commit("continue", [dict(sup_promo, gender_reason="老工友戏份加重")]))
        self.assertEqual(promoted["characters"]["bg_porter"]["tier"], "supporting")


class LeverageAndIntimacyTest(unittest.TestCase):
    def setUp(self):
        self.state, _ = new_state("daily", seed=59)
        self.a, self.b = npcs(self.state)[:2]

    def intimate(self, ops=None, mode="attempt", participants=None, tags=("intimate",), **kw):
        ops = ops if ops is not None else [{"op": "npc_response", "npc_id": self.a, "response": "genuine", "note": "靠了过来"}]
        return commit(mode, ops, acts_on=[self.a], player_authorized=True, tags=list(tags), intimate_participants=participants or ["player", self.a], **kw)

    def test_a_valid_intimate_step(self):
        apply(self.state, self.intimate())

    def test_structural_checks_each_reject(self):
        err = rejected(self.state, self.intimate(participants=["player"]))
        self.assertIn("参与者", reasons(err))
        bg = next(c for c in self.state["characters"].values() if c["tier"] == "background")
        err = rejected(self.state, self.intimate(participants=["player", self.a, bg["id"]]))
        self.assertIn("不是重要角色", reasons(err))

    def test_surface_and_negotiate_are_accepted_in_intimate_scenes(self):
        for ops in (
            [{"op": "npc_response", "npc_id": self.a, "response": "surface", "note": "嘴上冷斥，肩背却未躲开", "true_intent": "身体已经发软，只是不肯先服软"}],
            [{"op": "npc_response", "npc_id": self.a, "response": "negotiate", "note": "压低声音开出封口筹码"}],
        ):
            state, _ = apply(self.state, self.intimate(ops=ops))
            self.assertEqual(state["turn"], self.state["turn"] + 1)

    def test_incapacitated_passive_and_refuse_are_accepted_in_intimate_scenes(self):
        from adult_tension.domain import structure as ST

        self.assertFalse(hasattr(ST, "INCAPACITATING"))
        # refuse (coerced / resisted) is accepted directly with intimate + explicit tags
        state, _ = apply(
            self.state,
            self.intimate(
                ops=[{"op": "npc_response", "npc_id": self.a, "response": "refuse", "note": "拼命推拒仍挣不开"}],
                tags=("intimate", "explicit"),
            ),
        )
        self.assertEqual(state["turn"], self.state["turn"] + 1)
        # asleep / unconscious with no npc_response and no npc_action are accepted directly
        for cond_kind, text in (("asleep", "沉睡未醒"), ("unconscious", "彻底昏迷")):
            copy_state, _ = new_state("daily", seed=59)
            copy_state["characters"][self.a]["status"]["conditions"].append({"kind": cond_kind, "text": text, "until": None, "since_turn": 1})
            c_res = commit("result", [], player_authorized=True, tags=["intimate", "explicit"], intimate_participants=["player", self.a])
            after, _ = apply(copy_state, c_res)
            self.assertEqual(after["turn"], copy_state["turn"] + 1)
            c_att = commit("attempt", [], acts_on=[], player_authorized=True, tags=["intimate"], intimate_participants=["player", self.a])
            after2, _ = apply(copy_state, c_att)
            self.assertEqual(after2["turn"], copy_state["turn"] + 1)

    def test_lucidity_is_the_model_s_judgement_not_the_gate_s(self):
        # Drunk/injured/asleep/unconscious conditions do not block intimate scenes.
        self.state["characters"][self.a]["status"]["conditions"].append({"kind": "drunk", "text": "醉了", "until": None, "since_turn": 1})
        state, _ = apply(self.state, self.intimate())
        self.assertEqual(state["characters"][self.a]["status"]["conditions"][-1]["kind"], "drunk")

    def test_a_minor_anywhere_in_the_state_blocks_every_commit(self):
        # Adulthood is checked when people are created and by the state
        # invariants on every commit, intimate or not.
        self.state["characters"][self.a]["age"] = 17
        path = "$.state.characters.%s.age" % self.a
        for attempt in (self.intimate(), commit("continue", [{"op": "npc_action", "npc_id": self.b, "action": "倒了杯茶"}])):
            err = rejected(self.state, attempt)
            self.assertEqual(err.code, "SAFETY_BLOCK")
            self.assertIn(path, [d["path"] for d in err.details])
        del self.state["characters"][self.a]["age"]
        err = rejected(self.state, self.intimate())
        self.assertIn("缺少明确年龄", reasons(err))
        self.assertIn(path, [d["path"] for d in err.details])

    def test_absent_participant_and_player_consent_outside_player_modes(self):
        state, _ = apply(self.state, commit("continue", [{"op": "exit_scene", "character_id": self.b}]))
        err = rejected(state, self.intimate(ops=[{"op": "npc_response", "npc_id": self.a, "response": "genuine", "note": "好"}], participants=["player", self.a, self.b]))
        self.assertIn("不在场", reasons(err))
        err = rejected(self.state, commit("continue", [{"op": "npc_action", "npc_id": self.a, "action": "靠近"}], tags=["intimate"], intimate_participants=["player", self.a]))
        self.assertIn("玩家角色的同意", reasons(err))

    def test_leverage_is_recorded_but_no_longer_gates_intimacy(self):
        secret = next(f for f in self.state["facts"].values() if f["known_by"] == [self.a])
        lever = {"op": "leverage_set", "holder": self.b, "subject": self.a, "basis_fact_id": secret["id"], "origin": "偷看到了"}
        err = rejected(self.state, commit("continue", [lever]))
        self.assertIn("不知道这件事", reasons(err))
        player_secret = next(f for f in self.state["facts"].values() if f["key"] == "player.baseline")
        lever = {"op": "leverage_set", "holder": self.a, "subject": "player", "basis_text": "%s撞见了玩家收红包" % self.state["characters"][self.a]["name"], "origin": "撞见"}
        state, result = apply(self.state, commit("continue", [lever, {"op": "npc_action", "npc_id": self.a, "action": "意味深长地笑"}]))
        lid = result["applied"][0]["leverage_id"]
        self.assertEqual(state["leverage"][lid]["state"], "active")
        # Active leverage stays recorded while intimacy proceeds under pressure
        # or trade; the engine does not block intimacy when leverage exists.
        after, _ = apply(state, self.intimate())
        self.assertEqual(after["leverage"][lid]["state"], "active")
        release = {"op": "leverage_release", "leverage_id": lid, "reason": "当着面把账本烧了"}
        released, _ = apply(state, commit("continue", [release, {"op": "npc_action", "npc_id": self.a, "action": "烧掉账本"}]))
        self.assertEqual(released["leverage"][lid]["state"], "released")
        del player_secret

    def test_player_as_holder_needs_the_players_own_command(self):
        secret = next(f for f in self.state["facts"].values() if f["key"] == "player.baseline")
        lever = {"op": "leverage_set", "holder": "player", "subject": self.a, "basis_text": "玩家知道对方的底细", "origin": "威胁"}
        err = rejected(self.state, commit("continue", [lever, {"op": "npc_action", "npc_id": self.a, "action": "愣住"}]))
        self.assertIn("玩家本人", reasons(err))
        del secret

    def test_no_consent_carries_over_to_the_next_commit(self):
        state, _ = apply(self.state, self.intimate())
        err = rejected(state, commit("continue", [{"op": "npc_action", "npc_id": self.a, "action": "凑近"}], tags=["intimate"], intimate_participants=["player", self.a]))
        self.assertIn("玩家角色的同意", reasons(err))


class SafetyTest(unittest.TestCase):
    def setUp(self):
        self.state, _ = new_state("daily", seed=61)
        self.a = npcs(self.state)[0]
        self.content = content()

    def test_boundaries_block_matching_tags(self):
        state, result = meta.set_boundary(self.state, self.content, "add", "不要涉及怀孕", ["pregnancy"])
        self.assertEqual(result["receipt"], "已记下：不会出现怀孕")
        err = rejected(state, commit("continue", [{"op": "npc_action", "npc_id": self.a, "action": "提起孩子"}], tags=["pregnancy"]))
        self.assertEqual(err.code, "SAFETY_BLOCK")
        apply(state, commit("continue", [{"op": "npc_action", "npc_id": self.a, "action": "聊天气"}]))
        removed, _ = meta.set_boundary(state, self.content, "remove", text="不要涉及怀孕")
        apply(removed, commit("continue", [{"op": "npc_action", "npc_id": self.a, "action": "提起孩子"}], tags=["pregnancy"]))

    def test_boundary_on_intimacy_blocks_intimate_scenes(self):
        state, _ = meta.set_boundary(self.state, self.content, "add", "不要亲密场景", ["intimate", "explicit"])
        ops = [{"op": "npc_response", "npc_id": self.a, "response": "genuine", "note": "靠近"}]
        err = rejected(state, commit("attempt", ops, acts_on=[self.a], player_authorized=True, tags=["intimate"], intimate_participants=["player", self.a]))
        self.assertEqual(err.code, "SAFETY_BLOCK")
        self.assertIn("不要亲密场景", reasons(err))

    def test_custom_boundary_is_kept_verbatim_and_shown_in_context(self):
        state, result = meta.set_boundary(self.state, self.content, "add", "不要写到海里的东西", [])
        self.assertEqual(result["boundary"]["tags"], ["custom"])
        from adult_tension.projections import context as CX

        self.assertIn("不要写到海里的东西", CX.brief(state, self.content)["safety"]["boundaries"])

    def test_legacy_colliding_boundary_ids_never_remove_another_rule(self):
        self.state["safety"]["boundaries"] = [
            dict(id="b1", text="保留甲", tags=["custom"], created_turn=1),
            dict(id="b1", text="保留乙", tags=["death"], created_turn=1),
        ]
        with self.assertRaises(AppError) as ambiguous:
            meta.set_boundary(self.state, self.content, "remove", boundary_id="b1")
        self.assertEqual(ambiguous.exception.code, "INVALID_INPUT")
        changed, _ = meta.set_boundary(self.state, self.content, "remove", text="保留甲")
        self.assertEqual([b["text"] for b in changed["safety"]["boundaries"]], ["保留乙"])
        added, _ = meta.set_boundary(changed, self.content, "add", "保留丙", [])
        self.assertEqual([b["id"] for b in added["safety"]["boundaries"]], ["b1", "b2"])
        self.assertEqual(len(self.state["safety"]["boundaries"]), 2)

    def test_pause_blocks_intimacy_and_conflict_but_not_plot(self):
        state, _ = meta.set_safety(self.state, True)
        for tag in ("intimate", "violence", "humiliation"):
            ops = [{"op": "npc_response", "npc_id": self.a, "response": "genuine", "note": "好"}]
            extra = {"intimate_participants": ["player", self.a]} if tag == "intimate" else {}
            err = rejected(state, commit("attempt", ops, acts_on=[self.a], player_authorized=True, tags=[tag], **extra))
            self.assertEqual(err.code, "SAFETY_BLOCK", tag)
        apply(state, commit("continue", [{"op": "npc_action", "npc_id": self.a, "action": "收拾桌子"}]))

    def test_change_scene_keeps_pause_and_resume_clears_judgments(self):
        state, _ = apply(self.state, commit("attempt", [{"op": "npc_response", "npc_id": self.a, "response": "partial", "note": "只肯一半"}], acts_on=[self.a], player_authorized=True, quotes=["别碰我"]))
        self.assertTrue(state["memory"]["open_action"])
        self.assertEqual(state["memory"]["last_quotes"], ["别碰我"])
        paused, paused_res = meta.set_safety(state, True)
        moved, result = meta.set_safety(paused, True, change_scene=True)
        self.assertTrue(moved["safety"]["paused"])
        self.assertNotEqual(moved["scene"]["id"], paused["scene"]["id"])
        self.assertEqual(moved["scene"]["responses"], [])
        self.assertIsNone(moved["memory"]["open_action"])
        self.assertEqual(moved["memory"]["last_quotes"], [])
        self.assertFalse(result["receipt"].endswith("。"))
        resumed, resumed_res = meta.set_safety(paused, False)
        self.assertFalse(resumed["safety"]["paused"])
        self.assertEqual(resumed["scene"]["responses"], [])
        self.assertFalse(resumed_res["receipt"].endswith("。"))
        self.assertFalse(paused_res["receipt"].endswith("。"))
        again, result = meta.set_safety(paused, True)
        self.assertIsNone(again)

    def test_boundary_subject_prefixes_remove_conflict_and_noop_preferences(self):
        from adult_tension.errors import AppError

        for raw, expected in (
            ("不喜欢暴力", "已记下：不会出现暴力"),
            ("不要写死亡", "已记下：不会出现死亡"),
            ("不要涉及怀孕", "已记下：不会出现怀孕"),
            ("不要写到有人受重伤", "已记下：不会出现有人受重伤"),
            ("拒绝出现血腥", "已记下：不会出现血腥"),
            ("禁止涉及背叛", "已记下：不会出现背叛"),
            ("不想看羞辱", "已记下：不会出现羞辱"),
            ("不要", "已记下：不会出现不要"),
        ):
            _s, res = meta.set_boundary(self.state, self.content, "add", raw, [])
            self.assertEqual(res["receipt"], expected, raw)
        # remove with conflicting boundary_id & text fails explicitly
        s1, r1 = meta.set_boundary(self.state, self.content, "add", "不喜欢暴力", ["violence"])
        s2, r2 = meta.set_boundary(s1, self.content, "add", "不要写死亡", ["death"])
        with self.assertRaises(AppError) as caught:
            meta.set_boundary(s2, self.content, "remove", text=r2["boundary"]["text"], boundary_id=r1["boundary"]["id"])
        self.assertEqual(caught.exception.code, "INVALID_INPUT")
        # remove with nonexistent boundary_id does not silently remove by text
        with self.assertRaises(AppError) as caught:
            meta.set_boundary(s2, self.content, "remove", text=r2["boundary"]["text"], boundary_id="b999")
        self.assertEqual(caught.exception.code, "NOT_FOUND")
        # remove prefers exact boundary_id when text does not match another boundary
        s3, r3 = meta.set_boundary(s2, self.content, "remove", text="略有不同的措辞", boundary_id=r1["boundary"]["id"])
        self.assertEqual(r3["boundary"]["id"], r1["boundary"]["id"])
        self.assertEqual([b["id"] for b in s3["safety"]["boundaries"]], [r2["boundary"]["id"]])
        # set_preferences with unchanged values does not bump revision
        unchanged_state, unchanged_res = meta.set_preferences(
            self.state,
            self.content,
            {"inner_view": self.state["preferences"]["inner_view"], "pace": self.state["preferences"]["pace"]},
        )
        self.assertIsNone(unchanged_state)
        self.assertFalse(unchanged_res["changed"])
        changed_state, changed_res = meta.set_preferences(self.state, self.content, {"voice": {"npc_id": self.a, "voice": "inner"}})
        self.assertTrue(changed_res["changed"])
        self.assertEqual(changed_state["revision"], self.state["revision"] + 1)
        repeat_voice_state, repeat_voice_res = meta.set_preferences(changed_state, self.content, {"voice": {"npc_id": self.a, "voice": "inner"}})
        self.assertIsNone(repeat_voice_state)
        self.assertFalse(repeat_voice_res["changed"])

    def test_p2_card_limits_standby_hint_and_frozen_leverage(self):
        from adult_tension.domain import cards as C
        from adult_tension.domain import opening, ops

        # cards / ops_people field descriptions & unified terms
        self.assertEqual(C.IDENTITY.name, "身份卡")
        self.assertEqual(C.VOICES.name, "表里语态")
        self.assertIn("SAFETY_BLOCK", ops.SPECS["introduce_character"].fields["age"].desc)
        self.assertIn("supporting", ops.SPECS["introduce_character"].fields["decision"].desc)
        for field in ("holder", "subject", "basis_fact_id", "basis_text", "origin"):
            self.assertTrue(ops.SPECS["leverage_set"].fields[field].desc, field)
        # identity_update enforces <=80 chars and <=8 items for list fields
        err = rejected(self.state, commit("continue", [{"op": "identity_update", "npc_id": self.a, "item": "resources", "action": "add", "value": "字" * 81, "reason": "过长"}]))
        self.assertIn("80 字", reasons(err))
        full_res = dict(self.state, characters=dict(self.state["characters"]))
        full_res["characters"][self.a] = dict(self.state["characters"][self.a], identity=dict(self.state["characters"][self.a]["identity"], resources=["项%d" % i for i in range(8)]))
        err = rejected(full_res, commit("continue", [{"op": "identity_update", "npc_id": self.a, "item": "resources", "action": "add", "value": "第九条", "reason": "已满"}]))
        self.assertIn("最多保留 8 条", reasons(err))
        # npc_update enforces public_role<=30, current_goal<=80, relationship_stance<=80, and forbids supporting relationship_stance
        for field, length, limit_text in (("public_role", 31, "30 字"), ("current_goal", 81, "80 字"), ("relationship_stance", 81, "80 字")):
            err = rejected(self.state, commit("continue", [{"op": "npc_update", "npc_id": self.a, "field": field, "value": "字" * length, "reason": "超长"}]))
            self.assertIn(limit_text, reasons(err))
        card = major_card(cid="sup_npc", tier="supporting")
        for k in ("intimacy", "voices", "situation"):
            del card[k]
        card["decision"] = {"core_value": "稳", "current_goal": "守住岗"}
        sup_state, _ = apply(self.state, commit("continue", [card]))
        err = rejected(sup_state, commit("continue", [{"op": "npc_update", "npc_id": "sup_npc", "field": "relationship_stance", "value": "防备", "reason": "配角不该有"}]))
        self.assertIn("major", reasons(err))
        # introduce_character hitting standby template ID explicitly guides to enter_scene
        standby_id = sorted(opening.standby_previews(self.state, self.content["world"]))[0]
        err = rejected(self.state, commit("continue", [major_card(cid=standby_id)]))
        self.assertIn("待命池", reasons(err))
        self.assertIn("enter_scene", reasons(err))
        # leverage_set / leverage_release reject absent NPC holder when offscreen is frozen
        absent = next(c for c in self.state["characters"] if c not in self.state["scene"]["present"] and c != "player")
        frozen = dict(self.state, preferences=dict(self.state["preferences"], offscreen_simulation=False))
        err = rejected(frozen, commit("continue", [{"op": "leverage_set", "holder": absent, "subject": self.a, "basis_text": "暗中扣下凭证", "origin": "扣押"}]))
        self.assertIn("冻结", reasons(err))
        live, res = apply(self.state, commit("continue", [{"op": "leverage_set", "holder": absent, "subject": self.a, "basis_text": "暗中扣下凭证", "origin": "扣押"}]))
        lid = res["applied"][0]["leverage_id"]
        frozen_live = dict(live, preferences=dict(live["preferences"], offscreen_simulation=False))
        err = rejected(frozen_live, commit("continue", [{"op": "leverage_release", "leverage_id": lid, "reason": "离屏私放"}]))
        self.assertIn("冻结", reasons(err))

    def test_preferences_and_player_requested_voice(self):
        state, result = meta.set_preferences(self.state, self.content, {"inner_view": True, "person": "third", "voice": {"npc_id": self.a, "voice": "inner"}})
        self.assertTrue(state["preferences"]["inner_view"])
        self.assertEqual(state["preferences"]["voice"][self.a]["cause"], "player_request")
        self.assertIn("内心可见：开", result["receipt"])
        self.assertEqual(state["revision"], self.state["revision"] + 1)
        self.assertEqual(state["turn"], self.state["turn"])


class StatusTest(unittest.TestCase):
    def setUp(self):
        self.state, _ = new_state("pressure", seed=67)
        self.content = content()

    def test_six_plain_lines_without_field_names_or_relationship_numbers(self):
        lines = STATUS.lines(self.state, self.content)
        self.assertEqual(len(lines), 6)
        text = "".join(lines)
        for word in ("trust", "tension", "revision", "stage", "npc_", "_id"):
            self.assertNotIn(word, text)
        relation_line = lines[2]
        self.assertIsNone(re.search(r"[-+]?\d", relation_line))

    def test_foreshadows_are_not_on_the_players_todo_list(self):
        far = next(e for e in self.state["events"].values() if e["tier"] == "far")
        text = "".join(STATUS.lines(self.state, self.content))
        self.assertNotIn(far["title"], text)
        near = next(e for e in self.state["events"].values() if e["tier"] == "near")
        self.assertIn(near["title"], text)

    def test_relationship_stages_use_the_plain_words(self):
        # A world's own stage names ("共顶钨钢") are flavor for the narrator; a receipt
        # the model repeats verbatim says 陌生、认识…… (D85).
        from adult_tension.domain import state as SS
        from adult_tension.domain import structure as ST

        own = dict(zip(ST.STAGES, ("共顶钨钢", "摸索泄孔", "同舟共济", "心照不宣", "试锋", "同衾", "契约")))
        styled = dict(self.content, world=dict(self.content["world"], stage_labels=own))
        npc = next(c for c in self.state["scene"]["present"] if c != "player" and SS.edge(self.state, c, "player"))
        self.state, _ = apply(self.state, commit("attempt", [{"op": "npc_response", "npc_id": npc, "response": "genuine", "note": "接过了"}, {"op": "relationship", "from": npc, "to": "player", "trust_delta": 1, "reason": "你帮了一把"}], acts_on=[npc]))
        lines = STATUS.lines(self.state, styled)
        sections = STATUS.detail_sections(self.state, styled)
        text = "".join(lines) + "".join(item for section in sections for item in section["items"])
        for word in own.values():
            self.assertNotIn(word, text)
        stage = SS.edge(self.state, npc, "player")["stage"]
        self.assertIn("（%s）" % ST.STAGE_LABELS[stage], lines[2])
        changes = next(s for s in sections if s["title"] == "关系变化的原因")["items"]
        self.assertTrue(any("（%s）：" % ST.STAGE_LABELS[stage] in item for item in changes), changes)

    def test_detail_lists_only_what_the_player_knows(self):
        sections = STATUS.detail_sections(self.state, self.content)
        secrets = next(s for s in sections if s["title"] == "你知道的秘密")["items"]
        hidden = [f["text"] for f in self.state["facts"].values() if "player" not in f["known_by"] and "player" not in f["believed_by"]]
        self.assertTrue(hidden)
        for text in hidden:
            self.assertNotIn(text, secrets)


class Stage1PeopleAndBoundaryFixesTest(unittest.TestCase):
    def setUp(self):
        self.state, _ = new_state("daily", seed=53)
        self.a = npcs(self.state)[0]
        self.content = content()

    def test_h1_supporting_decision_forbids_major_only_keys(self):
        card = major_card(cid="sup_strict", tier="supporting")
        for k in ("intimacy", "voices", "situation"):
            del card[k]
        err = rejected(self.state, commit("continue", [card]))
        self.assertIn("$.operations[0].decision", {d["path"] for d in err.details})
        card["decision"] = {"core_value": "保住差事", "current_goal": "熬过夜班"}
        st_ok, _ = apply(self.state, commit("continue", [card]))
        self.assertEqual(st_ok["characters"]["sup_strict"]["tier"], "supporting")
        # Also enforced on promote_character(to_tier="supporting")
        bg = next(c for c in self.state["characters"].values() if c["tier"] == "background")
        bad_promo = {
            "op": "promote_character",
            "character_id": bg["id"],
            "to_tier": "supporting",
            "gender_reason": "剧情需要",
            "appearance": "工装整洁",
            "identity": major_card()["identity"],
            "decision": {"core_value": "稳", "current_goal": "安稳", "relationship_stance": "防备"},
        }
        err = rejected(self.state, commit("continue", [bad_promo]))
        self.assertIn("$.operations[0].decision", {d["path"] for d in err.details})

    def test_m1_boundary_leadins_verbs_and_whitespace_rejection(self):
        from adult_tension.errors import AppError

        for blank in ("", "   ", "\t\n"):
            with self.assertRaises(AppError) as caught:
                meta.set_boundary(self.state, self.content, "add", blank, [])
            self.assertEqual(caught.exception.code, "INVALID_INPUT")
        with self.assertRaises(AppError) as caught:
            meta.set_boundary(self.state, self.content, "remove", text="   ")
        self.assertEqual(caught.exception.code, "INVALID_INPUT")
        cases = (
            ("我不想看暴力", "已记下：不会出现暴力"),
            ("我不要强迫", "已记下：不会出现强迫"),
            ("我不喜欢出轨", "已记下：不会出现出轨"),
            ("不要有血腥", "已记下：不会出现血腥"),
            ("不能有虫子", "已记下：不会出现虫子"),
            ("不接受羞辱", "已记下：不会出现羞辱"),
            ("请不要写虐待", "已记下：不会出现虐待"),
            ("我希望不要涉及背叛", "已记下：不会出现背叛"),
            ("绝不出现蜘蛛昆虫", "已记下：不会出现蜘蛛昆虫"),
            ("绝对不要写虫子", "已记下：不会出现虫子"),
            ("严禁涉及背叛", "已记下：不会出现背叛"),
            ("我绝不接受血腥", "已记下：不会出现血腥"),
            ("不准出现：虐待", "已记下：不会出现虐待"),
            ("我不要", "已记下：不会出现我不要"),
        )
        for raw, expected in cases:
            _s, res = meta.set_boundary(self.state, self.content, "add", raw, [])
            self.assertEqual(res["receipt"], expected, raw)
        from adult_tension.domain import ops, text
        from adult_tension.errors import AppError

        for zw in ("\u200b", "\ufeff", "  \u2060  "):
            with self.assertRaises(AppError) as caught:
                meta.set_boundary(self.state, self.content, "add", zw, [])
            self.assertEqual(caught.exception.code, "INVALID_INPUT")
        for term in ("大少", "阔少"):
            self.assertEqual(text.address_gender("{family}" + term), "male", term)
        for term in ("名媛", "影后", "长媳", "遗孀", "未亡人"):
            self.assertEqual(text.address_gender("{family}" + term), "female", term)
        self.assertIn("background", ops.SPECS["promote_character"].fields["identity"].desc)
        self.assertIn("3 分钟", ops.DESCRIPTIONS["event_create"])

    def test_m7_standby_fullname_guard_kin_of_surname_and_rebind(self):
        from adult_tension.domain import opening

        previews = opening.standby_previews(self.state, self.content["world"])
        sb_id, sb_prev = sorted(previews.items())[0]
        # Full-name collision with standby character is rejected with enter_scene hint
        err = rejected(self.state, commit("continue", [major_card(cid="dup_sb", name=sb_prev["name"])]))
        self.assertIn("待命角色", reasons(err))
        self.assertIn("enter_scene", " ".join(d.get("hint") or "" for d in err.details))
        # Mismatched kin_of surname is rejected
        major_npc = next(c for c in self.state["characters"].values() if c["tier"] == "major" and c["id"] != "player")
        other_npc = next(c for c in self.state["characters"].values() if c["tier"] == "major" and c["id"] not in ("player", major_npc["id"]))
        err = rejected(self.state, commit("continue", [major_card(cid="bad_kin", name=major_npc["family"] + "明哲", kin_of=other_npc["id"])]))
        self.assertIn("并不姓", reasons(err))
        ok_kin, _ = apply(self.state, commit("continue", [major_card(cid="good_kin", name=major_npc["family"] + "明哲", kin_of=major_npc["id"])]))
        self.assertEqual(ok_kin["characters"]["good_kin"]["kin_of"], major_npc["id"])
        # Promoting a background character who shares a major's surname requires matching kin_of
        bg_same = {
            "op": "introduce_character",
            "id": "bg_kin_test",
            "name": major_npc["family"] + "顺",
            "tier": "background",
            "age": 35,
            "gender": "female",
            "adult_context": "成年帮工三十五岁",
            "public_role": "帮工",
            "line": "在廊下擦桌子。",
        }
        st_bg, _ = apply(self.state, commit("continue", [bg_same]))
        promo = {
            "op": "promote_character",
            "character_id": "bg_kin_test",
            "to_tier": "supporting",
            "gender_reason": "剧情需要",
            "appearance": "利落短发",
            "identity": major_card()["identity"],
            "decision": {"core_value": "顾家", "current_goal": "攒钱"},
        }
        err = rejected(st_bg, commit("continue", [promo]))
        self.assertIn("已经有人姓", reasons(err))
        err = rejected(st_bg, commit("continue", [dict(promo, kin_of=other_npc["id"])]))
        self.assertIn("并不姓", reasons(err))
        st_promoted, _ = apply(st_bg, commit("continue", [dict(promo, kin_of=major_npc["id"])]))
        self.assertEqual(st_promoted["characters"]["bg_kin_test"]["kin_of"], major_npc["id"])
        # Introducing a newcomer who takes an unactivated standby's surname rebinds that standby's surname cleanly
        st_mid, _ = apply(self.state, commit("continue", [major_card(cid="take_sb_fam", name=sb_prev["family"] + "远舟")]))
        st_entered, _ = apply(st_mid, commit("continue", [{"op": "enter_scene", "character_id": sb_id}]))
        majors = [c for c in st_entered["characters"].values() if c["tier"] == "major"]
        fams = [c["family"] for c in majors if c.get("family")]
        self.assertEqual(len(fams), len(set(fams)), fams)

    def test_l3_same_turn_leverage_keys_and_noop_card_updates_not_observable(self):
        ops = [
            {"op": "leverage_set", "holder": self.a, "subject": "player", "basis_text": "第一桩把柄", "origin": "账单"},
            {"op": "leverage_set", "holder": self.a, "subject": "player", "basis_text": "第二桩把柄", "origin": "录音"},
        ]
        st2, res = apply(self.state, commit("continue", ops))
        f1 = st2["facts"][res["applied"][0]["basis_fact_id"]]["key"]
        f2 = st2["facts"][res["applied"][1]["basis_fact_id"]]["key"]
        self.assertNotEqual(f1, f2)
        cur_role = self.state["characters"][self.a]["public_role"]
        err = rejected(self.state, commit("continue", [{"op": "npc_update", "npc_id": self.a, "field": "public_role", "value": cur_role, "reason": "没变"}]))
        self.assertIn("可观察的变化", reasons(err))
        cur_auth = self.state["characters"][self.a]["identity"]["authority"]
        err = rejected(self.state, commit("continue", [{"op": "identity_update", "npc_id": self.a, "item": "authority", "action": "set", "value": cur_auth, "reason": "没变"}]))
        self.assertIn("可观察的变化", reasons(err))


class NameOrderTest(unittest.TestCase):
    """name_pools.order given_first: names read 名·姓 at the opening and for newcomers."""

    def setUp(self):
        import copy

        from adult_tension.domain import opening, turn, worldpack
        from helpers.domain import STORE, WORLD

        self.turn = turn
        world = copy.deepcopy(STORE.world(WORLD))
        world["name_pools"].update(order="given_first", family=["米勒", "罗斯", "卡特", "黑尔", "韦伯", "福斯", "霍尔", "格林", "贝克", "奥康", "斯通", "莱尔"])
        pack, problems = worldpack.validate_world(world, tag_ids={t["id"] for t in STORE.tags()["tags"]})
        self.assertEqual(problems, [])
        self.world = pack
        self.content = dict(content(), world=pack)
        conditions = opening.normalize_conditions({"mode": "daily", "locks": {"world_id": WORLD}})
        self.state, _ = opening.build(pack, 5, conditions, "test")
        self.state["session_id"] = "s_test"

    def test_opening_names_put_the_given_name_first(self):
        for cid, char in self.state["characters"].items():
            self.assertIn(char["family"], self.world["name_pools"]["family"], cid)
            self.assertEqual(char["name"], char["given"] + "·" + char["family"], cid)

    def test_a_newcomer_takes_the_same_order(self):
        taken = {c["family"] for c in self.state["characters"].values()}
        family = next(f for f in self.world["name_pools"]["family"] if f not in taken)
        good = major_card(name="艾达·" + family)
        new, _ = self.turn.commit_turn(self.state, self.content, commit("continue", [good]))
        self.assertEqual((new["characters"]["new_face"]["family"], new["characters"]["new_face"]["given"]), (family, "艾达"))
        with self.assertRaises(Exception) as caught:
            self.turn.commit_turn(self.state, self.content, commit("continue", [major_card(name=family + "艾达")]))
        self.assertIn("姓不在本世界", reasons(caught.exception))
        self.assertIn("·", " ".join(d.get("hint") or "" for d in caught.exception.details))


if __name__ == "__main__":
    unittest.main()

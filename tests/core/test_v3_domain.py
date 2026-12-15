"""Unit tests for v3 core domain & projection upgrades (Tasks 1-5)."""

import json
import re
import unittest
from pathlib import Path

import _bootstrap  # noqa: F401
from adult_tension import schema as S
from adult_tension.domain import (
    director,
    facts as FA,
    meta,
    opening,
    ops as OPS,
    remix,
    simulation,
    state as SS,
    state_check,
    structure as ST,
    turn,
    worldpack,
)
from adult_tension.errors import AppError
from adult_tension.projections import context as CX
from adult_tension.projections import status as STATUS
from helpers.domain import COMMIT, STORE, apply, commit, content, new_state, npcs, rejected


class SlimBookkeepingTest(unittest.TestCase):
    def setUp(self):
        self.state, _ = new_state("pressure", seed=17)
        self.content = content()
        self.a = npcs(self.state)[0]

    def test_player_input_is_optional_and_defaults_to_empty_string(self):
        raw = {
            "action_mode": "continue",
            "operations": [{"op": "npc_action", "npc_id": self.a, "action": "抬眼打量门口"}],
            "content_tags": [],
            "summary": "短暂对视",
            "open_action": "等对方先开口",
        }
        normalized, errors = S.validate(COMMIT, raw)
        self.assertEqual(errors, [])
        self.assertEqual(normalized["player_input"], "")
        after, res = turn.commit_turn(self.state, self.content, normalized)
        self.assertEqual(after["turn"], 2)
        self.assertTrue(res["default_time_advance"])

    def test_micro_midnight_crossing_requests_chapter_without_demanding_offscreen_beats(self):
        state, _ = new_state("daily", seed=29)
        present_npc = [c for c in state["scene"]["present"] if c != "player"][0]
        absent_majors = [
            cid
            for cid, ch in state["characters"].items()
            if cid != "player" and cid not in state["scene"]["present"] and ch["tier"] == "major"
        ]
        if not absent_majors:
            standby_id = next(iter(opening.standby_previews(state, self.content["world"])))
            opening.instantiate_standby(state, self.content["world"], standby_id)
            absent_majors = [standby_id]
        state["clock"] = {"day": 1, "minute": 23 * 60 + 58}
        state["scene"]["since"] = {"day": 1, "minute": 23 * 60 + 30}
        # Default +3m crosses midnight smoothly without requiring offscreen_beat
        after, res = apply(state, commit("continue", [{"op": "npc_action", "npc_id": present_npc, "action": "挑亮灯芯"}]))
        self.assertTrue(res["crossed_day"])
        self.assertEqual(after["clock"], {"day": 2, "minute": 1})
        turn.close_record(after, self.content["world"], [res])
        self.assertTrue(after["requests"]["chapter_summary"])

        # Explicit >=60m skip still enforces offscreen_beat for absent majors
        err = rejected(
            state,
            commit("continue", [{"op": "advance_time", "minutes": 90}, {"op": "npc_action", "npc_id": present_npc, "action": "等天亮"}]),
        )
        self.assertIn("离屏片段", err.message)

    def test_record_end_outcomes_allows_plain_deadlines_mid_batch(self):
        deadline_res = {
            "applied": [{"op": "advance_time"}],
            "resolved_events": [{"event_id": "e1", "kind": "deadline", "outcome": "expired"}],
            "twist": None,
        }
        self.assertEqual(turn.record_end_outcomes(deadline_res), [])
        promise_res = {
            "applied": [{"op": "advance_time"}],
            "resolved_events": [{"event_id": "e4", "kind": "promise", "outcome": "expired"}],
            "twist": None,
        }
        self.assertIn("到期事件", turn.record_end_outcomes(promise_res))
        roll_res = {"applied": [{"op": "roll"}], "resolved_events": [], "twist": None}
        self.assertEqual(turn.record_end_outcomes(roll_res), ["即时掷骰（roll）"])
        twist_res = {"applied": [], "resolved_events": [], "twist": {"category": "人事", "text": "有人推门"}}
        self.assertEqual(turn.record_end_outcomes(twist_res), ["接受转折（twist_accept）"])

    def test_commit_template_channels_rumor_hint_fact_key_hint_and_dedupe_reuse(self):
        tmpl = CX.commit_template(self.state)
        op_names = [o["op"] for o in tmpl["turns"][0]["operations"]]
        self.assertNotIn("advance_time", op_names)

        full = CX.full(self.state, self.content)
        self.assertTrue(full["world"]["channels"])
        self.assertTrue(all({"id", "text", "fidelity"} <= set(ch) for ch in full["world"]["channels"]))

        # spread_rumor hint lists all world channel_ids on bad channel_id
        all_ch_ids = [ch["id"] for ch in self.content["world"]["channels"]]
        other_id = next(cid for cid in self.state["characters"] if cid not in ("player", self.a))
        err = rejected(
            self.state,
            commit(
                "result",
                [
                    {
                        "op": "spread_rumor",
                        "from": "player",
                        "key": "rumor.test",
                        "text": "夜班账目不对",
                        "believed_by": [other_id],
                        "channel_id": "nonexistent_ch",
                    }
                ],
                player_authorized=True,
            ),
        )
        hint_text = " ".join(d.get("hint") or "" for d in err.details)
        for ch_id in all_ch_ids:
            self.assertIn(ch_id, hint_text)

        # add_fact duplicate key suggests a valid numbered alternative key, and context exposes fact_keys
        s1, _ = apply(
            self.state,
            commit("continue", [{"op": "add_fact", "key": "clue.lockbox", "text": "暗格锁芯有新划痕", "visibility": "public", "origin": "observed"}]),
        )
        brief_s1 = CX.brief(s1, self.content)
        self.assertIn("clue.lockbox", brief_s1.get("fact_keys", []))
        dup_err = rejected(
            s1,
            commit("continue", [{"op": "add_fact", "key": "clue.lockbox", "text": "锁芯里还卡着铜屑", "visibility": "public", "origin": "observed"}]),
        )
        self.assertIn("同键的真事实", dup_err.message)
        self.assertIn("clue.lockbox.v2", dup_err.details[0]["hint"])
        s2, _ = apply(
            s1,
            commit("continue", [{"op": "add_fact", "key": "clue.lockbox.v2", "text": "锁芯里还卡着铜屑", "visibility": "public", "origin": "observed"}]),
        )
        self.assertIsNotNone(SS.true_fact_by_key(s2, "clue.lockbox.v2"))

        # event_create reuses resolved/cancelled dedupe_key without repeat: true
        s3, r3 = apply(
            s2,
            commit("continue", [{"op": "event_create", "kind": "opportunity", "title": "盘查空档", "participants": [self.a], "in_minutes": 30, "dedupe_key": "patrol.gap"}]),
        )
        ev_id = r3["applied"][0]["event_id"]
        s4, _ = apply(s3, commit("continue", [{"op": "event_cancel", "event_id": ev_id, "reason": "巡逻改道"}]))
        s5, r5 = apply(
            s4,
            commit("continue", [{"op": "event_create", "kind": "opportunity", "title": "二次空档", "participants": [self.a], "in_minutes": 40, "dedupe_key": "patrol.gap"}]),
        )
        ev2_id = r5["applied"][0]["event_id"]
        self.assertEqual(s5["events"][ev2_id]["dedupe_key"], "patrol.gap#2")


class CompactMemoryAndMilestoneTest(unittest.TestCase):
    def setUp(self):
        self.state, _ = new_state("daily", seed=31)
        self.content = content()
        self.a = [c for c in self.state["scene"]["present"] if c != "player"][0]

    def test_recent_micro_beats_iconic_quotes_milestone_pinning_and_flashback(self):
        state = self.state
        # Legacy save compatibility: remove new keys first
        state["memory"].pop("recent_micro_beats", None)
        state["memory"].pop("milestone_fact_ids", None)

        # Create 11 milestone facts via intimate / leverage / explicit milestone turns
        for idx in range(11):
            c = commit(
                "attempt",
                [
                    {"op": "npc_response", "npc_id": self.a, "response": "partial", "note": "攥紧衣角未退开"},
                    {
                        "op": "add_fact",
                        "key": "vow.mark.m%d" % idx,
                        "text": "%s在第%d次贴身对峙时失守留下了银扣烙印" % (state["characters"][self.a]["name"], idx + 1),
                        "visibility": "public",
                        "origin": "observed",
                    },
                ],
                acts_on=[self.a],
                player_authorized=True,
                tags=["intimate"],
                intimate_participants=["player", self.a],
                quotes=["%s咬牙低声道：“今夜的事不许往外说第%d遍。”" % (state["characters"][self.a]["name"], idx + 1)],
            )
            state, _ = apply(state, c)

        # Verify iconic_quotes capped at 2 on the major NPC and projected in full context
        iq = state["characters"][self.a].get("iconic_quotes", [])
        self.assertEqual(len(iq), 2)
        self.assertIn("第11遍", iq[-1])

        # Move away to another location and flood 65 mundane facts across 14 turns
        other_loc = next(loc["id"] for loc in self.content["world"]["locations"] if loc["id"] != state["scene"]["location_id"])
        origin_loc = state["scene"]["location_id"]
        state, _ = apply(
            state,
            commit("result", [{"op": "move", "character_id": "player", "location_id": other_loc}], player_authorized=True),
        )
        for t_idx in range(14):
            ops = [
                {
                    "op": "add_fact",
                    "key": "mundane.log.t%d_%d" % (t_idx, j),
                    "text": "日常杂务清点流水记录_%d_%d" % (t_idx, j),
                    "visibility": "private",
                    "known_by": ["player"],
                    "origin": "observed",
                }
                for j in range(5)
            ]
            extra = {"quotes": ["路人闲话_%d" % t_idx]}
            if state["requests"].get("chapter_summary"):
                extra["chapter_summary"] = "第一章：众人几番试探，局势暗流涌动。"
            state, _ = apply(state, commit("continue", ops, **extra))

        # Rolling 10 recent_micro_beats preserved even though last_quotes only keeps latest turn
        self.assertEqual(len(state["memory"]["recent_micro_beats"]), 10)
        brief = CX.brief(state, self.content)
        full = CX.full(state, self.content)
        self.assertEqual(len(full["recent_micro_beats"]), 10)
        self.assertEqual(full["player_facts"][: len(brief["known_facts"])], brief["known_facts"])

        brief_milestones = [f for f in brief["known_facts"] if f.get("milestone")]
        full_milestones = [f for f in full["player_facts"] if f.get("milestone")]
        self.assertGreaterEqual(len(brief_milestones), 3)
        self.assertGreaterEqual(len(full_milestones), 10)

        # Return to origin_loc (>=10 turns after milestone creation) -> triggers Proustian flashback_cue
        state, _ = apply(
            state,
            commit("result", [{"op": "move", "character_id": "player", "location_id": origin_loc}], player_authorized=True),
        )
        brief_back = CX.brief(state, self.content)
        self.assertIn("感官闪回", brief_back.get("flashback_cue", ""))
        self.assertEqual(state_check.check_state(FA.full_state(state), self.content["world"]), [])


class ShurajangAndPersistentConditionsTest(unittest.TestCase):
    def test_standby_enter_scene_imports_cast_combo_relations_and_cross_currents(self):
        pack = STORE.world("harbor_night_shift")
        base_combo = pack["cast_combos"][0]
        lead_slot = base_combo["slots"][0]
        overlap_combo = next(
            c
            for c in pack["cast_combos"][1:]
            if lead_slot in c["slots"] and any(s not in base_combo["slots"] for s in c["slots"])
        )
        standby_slot = next(s for s in overlap_combo["slots"] if s not in base_combo["slots"])

        conds = opening.normalize_conditions({"mode": "pressure", "locks": {"combo_id": base_combo["id"]}})
        state, _ = opening.build(pack, 23, conds, "test")
        self.assertNotIn(standby_slot, state["characters"])

        after, _ = turn.commit_turn(
            state,
            {"world": pack, "tags": STORE.tags()["tags"]},
            commit("continue", [{"op": "enter_scene", "character_id": standby_slot}]),
        )
        self.assertIn(standby_slot, after["characters"])
        self.assertTrue(SS.has_edge_either(after, standby_slot, "player"))
        self.assertTrue(SS.has_edge_either(after, standby_slot, lead_slot))
        self.assertIsNotNone(SS.true_fact_by_key(after, "combo.standby.%s" % standby_slot))

        brief = CX.brief(after, {"world": pack, "tags": STORE.tags()["tags"]})
        self.assertTrue(brief.get("cross_currents"))
        self.assertIn("visibility", brief["scene"])
        self.assertIn("witnesses", brief["scene"])

    def test_player_and_npc_multi_other_conditions_exposure_cue_and_pure_chinese_status(self):
        state, _ = new_state("pressure", seed=41)
        pack = content()["world"]
        npc = [c for c in state["scene"]["present"] if c != "player"][0]
        pub_loc = next(loc["id"] for loc in pack["locations"] if loc["privacy"] in ("public", "semi"))
        if state["scene"]["location_id"] != pub_loc:
            state, _ = apply(state, commit("result", [{"op": "move", "character_id": "player", "location_id": pub_loc}], player_authorized=True))
            if npc not in state["scene"]["present"]:
                state, _ = apply(state, commit("continue", [{"op": "enter_scene", "character_id": npc}]))

        # Record player state + 3 distinct 'other' conditions on NPC + overwrite 1 matching prefix
        state, _ = apply(
            state,
            commit(
                "continue",
                [
                    {
                        "op": "npc_state",
                        "character_id": "player",
                        "mood": "微醺",
                        "add_conditions": [{"kind": "other", "text": "腕间红痕：袖口掩着缚痕"}],
                    },
                    {
                        "op": "npc_state",
                        "npc_id": npc,
                        "add_conditions": [
                            {"kind": "other", "text": "衣冠：领口暗扣崩开"},
                            {"kind": "other", "text": "颈侧：锁骨残留深红吻痕"},
                            {"kind": "other", "text": "器具：裙下贴身微震未停"},
                        ],
                    },
                ],
            ),
        )
        state, _ = apply(
            state,
            commit(
                "continue",
                [{"op": "npc_state", "npc_id": npc, "add_conditions": [{"kind": "other", "text": "衣冠：外衫半敞遮住领口"}]}],
            ),
        )
        npc_conds = [c["text"] for c in state["characters"][npc]["status"]["conditions"]]
        self.assertEqual(len(npc_conds), 3)
        self.assertIn("衣冠：外衫半敞遮住领口", npc_conds)
        self.assertIn("颈侧：锁骨残留深红吻痕", npc_conds)
        self.assertIn("器具：裙下贴身微震未停", npc_conds)

        brief = CX.brief(state, content())
        self.assertEqual(brief["player"]["mood"], "微醺")
        self.assertTrue(brief["player"]["conditions"])
        self.assertIn("破绽暴露警报", brief["scene"].get("exposure_cue", ""))

        sections = STATUS.detail_sections(state, content())
        by_title = {s["title"]: s["items"] for s in sections}
        self.assertIn("暗流与身边人关系", by_title)
        self.assertIn("隔墙耳目与风声", by_title)
        joined_new = "\n".join(by_title["暗流与身边人关系"] + by_title["隔墙耳目与风声"])
        for banned in ("trust", "tension", "stage", "npc_id", "public", "semi", "private", "exact", "distorted"):
            self.assertNotIn(banned, joined_new)
        self.assertIsNone(re.search(r"\d", joined_new))


class PsychologicalDirectorAndPacingTest(unittest.TestCase):
    def test_anti_puppet_cue_shame_hysteresis_grudge_and_zero_hard_blocks(self):
        state, _ = new_state("pressure", seed=51)
        npc = [c for c in state["scene"]["present"] if c != "player"][0]
        state["characters"][npc]["intimacy"]["self_control"] = 4
        SS.edge(state, npc, "player")["trust"] = -2

        # Coerced / resisted intimate turn passes with 0 hard block, triggers anti-puppet cue, shame hysteresis & grudge
        after, _ = apply(
            state,
            commit(
                "attempt",
                [{"op": "npc_response", "npc_id": npc, "response": "refuse", "note": "咬紧牙关偏过头冷斥"}],
                acts_on=[npc],
                player_authorized=True,
                tags=["intimate", "explicit", "coercion_theme"],
                intimate_participants=["player", npc],
            ),
        )
        self.assertEqual(after["characters"][npc]["status"]["shame_aftermath"], 3)
        self.assertGreaterEqual(after["characters"][npc]["status"]["grudge_level"], 1)

        brief = CX.brief(after, content())
        cues_text = "\n".join(brief.get("director_cue", []))
        self.assertIn("防顺从木偶", cues_text)
        self.assertIn("油腻套话", cues_text)
        self.assertIn("生理性泪水", cues_text)
        self.assertEqual(len(brief.get("plot_hooks", [])), 3)

        # Next non-intimate turn surfaces shame aftermath & grudge cues and decays countdown
        after2, _ = apply(after, commit("continue", [{"op": "npc_action", "npc_id": npc, "action": "背过身拢紧衣领"}]))
        self.assertEqual(after2["characters"][npc]["status"]["shame_aftermath"], 2)
        cues_after2 = "\n".join(CX.brief(after2, content()).get("director_cue", []))
        self.assertTrue("羞愤回弹" in cues_after2 or "暗仇潜伏" in cues_after2)

    def test_three_act_pressure_relay_epilogue_plaque_and_smart_pacing(self):
        state, _ = new_state("pressure", seed=19)
        world = content()["world"]
        npc = [c for c in state["scene"]["present"] if c != "player"][0]

        # Clear Act 1 pressure events -> relays Act 2 pressure + twist_offer
        for eid in list(state["events"]):
            state["events"][eid]["state"] = "resolved"
            state["events"][eid]["outcome"] = "fulfilled"
            state["events"][eid]["resolved_turn"] = state["turn"]
        simulation.finalize_requests(state, world, crossed_day=False, accepted_twist=None)
        self.assertEqual(state["counters"]["pressure_arc"]["act"], 2)
        self.assertTrue(any(e["state"] == "pending" for e in state["events"].values()))
        self.assertTrue(state["requests"]["twist_offer"])

        # Clear Act 2 -> relays Act 3
        state["requests"]["twist_offer"] = None
        for eid in list(state["events"]):
            state["events"][eid]["state"] = "resolved"
            state["events"][eid]["outcome"] = "fulfilled"
            state["events"][eid]["resolved_turn"] = state["turn"]
        simulation.finalize_requests(state, world, crossed_day=False, accepted_twist=None)
        self.assertEqual(state["counters"]["pressure_arc"]["act"], 3)

        # Clear Act 3 -> writes epilogue_plaque and transitions into countdown-free daily afterstory
        for eid in list(state["events"]):
            state["events"][eid]["state"] = "resolved"
            state["events"][eid]["outcome"] = "fulfilled"
            state["events"][eid]["resolved_turn"] = state["turn"]
        simulation.finalize_requests(state, world, crossed_day=False, accepted_twist=None)
        self.assertIsNotNone(state.get("epilogue_plaque"))
        self.assertEqual(state["mode"], "daily")
        self.assertIsNone(state["pressure"])
        epilogue_sections = {s["title"]: s["items"] for s in STATUS.detail_sections(state, content())}
        self.assertIn("终局铭牌", epilogue_sections)
        self.assertEqual(state_check.check_state(FA.full_state(state), world), [])

        # Smart pacing toggle via meta.set_preferences offers spark twist after 5 quiet turns
        daily_st, _ = new_state("daily", seed=25)
        d_npc = [c for c in daily_st["scene"]["present"] if c != "player"][0]
        daily_st, pref_res = meta.set_preferences(daily_st, content(), {"smart_pacing": True})
        self.assertIn("智能松紧：开", pref_res["receipt"])
        self.assertTrue(CX.brief(daily_st, content())["preferences"].get("smart_pacing"))
        for _ in range(5):
            daily_st, _ = apply(daily_st, commit("continue", [{"op": "npc_action", "npc_id": d_npc, "action": "整理台面"}]))
        self.assertTrue(daily_st["requests"]["twist_offer"])


class AudienceAndRemixWorldTest(unittest.TestCase):
    def test_infer_world_audience_and_diverse_sampling(self):
        male_pack = {"id": "test_f_lead", "character_templates": [{"id": "c1", "gender": "female"}]}
        female_pack = {"id": "test_m_lead", "character_templates": [{"id": "c1", "gender": "male"}]}
        any_pack = {"id": "test_any_lead", "character_templates": [{"id": "c1", "gender": "any"}]}
        self.assertEqual(remix.infer_world_audience(male_pack), "male")
        self.assertEqual(remix.infer_world_audience(female_pack), "female")
        self.assertEqual(remix.infer_world_audience(any_pack), "any")

        pool = [
            {"id": "f1", "era": "唐代长安", "region": "大理寺", "lead_gender": "male", "content_tags": ["intimate"]},
            {"id": "f2", "era": "近未来赛博", "region": "地下城", "lead_gender": "male", "content_tags": ["intimate"]},
            {"id": "a1", "era": "民国上海", "region": "法租界", "lead_gender": "any", "content_tags": ["intimate"]},
            {"id": "m1", "era": "现代都市", "region": "海滨", "lead_gender": "female", "content_tags": ["intimate"]},
            {"id": "m2", "era": "高魔迷宫", "region": "圣坛", "lead_gender": "female", "content_tags": ["intimate"]},
        ]
        male_sampled = remix.sample_worlds_for_audience(pool, audience="male", count=3, seed=9)
        self.assertTrue(all(w["id"] not in ("f1", "f2") for w in male_sampled))

        female_sampled = remix.sample_worlds_for_audience(pool, audience="female", count=3, seed=9)
        self.assertEqual({w["id"] for w in female_sampled[:2]}, {"f1", "f2"})
        self.assertEqual(female_sampled[2]["id"], "a1")

    def test_build_remix_world_validates_and_opens_for_both_modes(self):
        tag_ids = [t["id"] for t in STORE.tags()["tags"]]
        for mode_type in ("same_era", "liminal_mansion"):
            for cnt in (2, 3, 4):
                pack = remix.build_remix_world(
                    STORE,
                    mode_type=mode_type,
                    audience="male",
                    character_queries=("大提琴", "女骑士") if cnt == 2 else (),
                    count=cnt,
                    seed=100 + cnt,
                )
                validated, problems = worldpack.validate_world(pack, custom=True, tag_ids=tag_ids)
                self.assertEqual(problems, [])
                self.assertIsNotNone(validated)
                self.assertEqual(len(pack["cast_combos"][0]["slots"]), cnt)
                conds = opening.normalize_conditions({"mode": "pressure", "locks": {"combo_id": pack["cast_combos"][0]["id"]}})
                st, _ = opening.build(pack, 7, conds, "test")
                self.assertEqual(len(st["scene"]["present"]), cnt + 1)

        with self.assertRaises(AppError):
            remix.build_remix_world(STORE, mode_type="invalid_mode")

    def test_compiled_menu_respects_per_field_overrides_for_every_world(self):
        path = Path(_bootstrap.REPO_ROOT) / "content-src" / "menu.json"
        overrides = json.loads(path.read_bytes()) if path.exists() else {}
        entries = STORE.index()["worlds"]
        self.assertTrue(set(overrides) <= {w["id"] for w in entries})
        for entry in entries:
            wid = entry["id"]
            with self.subTest(world=wid):
                raw = STORE.world_raw(wid)
                override = overrides.get(wid, {})
                themes = override.get("themes", remix.classify_world_themes(raw))
                audience = override.get("audience", remix.infer_world_audience(raw))
                self.assertEqual(entry["themes"], themes)
                self.assertEqual(entry["audience"], audience)
                self.assertEqual(remix.classify_world_themes(entry, store=STORE), themes)
                self.assertEqual(remix.infer_world_audience(entry, store=STORE), audience)

    def test_theme_catalog_zero_orphan_coverage_and_funnel_sampling(self):
        self.assertEqual(len(remix.THEME_CATALOG), 12)
        self.assertEqual(len(set(remix.THEME_IDS)), 12)
        for item in remix.THEME_CATALOG:
            self.assertNotIn("修仙", item["title"] + item["summary"])
            self.assertTrue(item["title"] and item["summary"])

        all_worlds = STORE.index()["worlds"]
        self.assertGreaterEqual(len(all_worlds), 239)
        for w in all_worlds:
            themes = remix.classify_world_themes(w, store=STORE)
            self.assertGreaterEqual(len(themes), 1, w["id"])
            self.assertTrue(all(tid in remix.THEME_BY_ID for tid in themes), w["id"])

        # Guard the automatic rules independently of editorial menu choices.
        by_id = {w["id"]: remix.classify_world_themes(STORE.world_raw(w["id"])) for w in all_worlds}
        anti_bleed = (
            ("frontier_tavern_exiled_paladin", "republic_noir", "western_gothic"),
            ("librarian_atrium_ladder_choker_jam", "republic_noir", "chaebol_workplace"),
            ("dual_cultivation_jade_spring_pavilion", "western_gothic", "xianmen_cultivation"),
            ("immortal_auction_velvet_cage_palace", "western_gothic", "xianmen_cultivation"),
            ("misty_miao_gu_altar_silver_bell_rite", "western_gothic", "folk_occult"),
            ("dragonsfall_blood_banner", "stage_salon", "western_gothic"),
            ("tsundere_maid_locker_overturn_trap", "scifi_bunker", "velvet_training"),
            ("fencing_hall_rehab_duel", "tokyo_onsen", "chaebol_workplace"),
            ("timestop_laboratory_blindzone", "tokyo_onsen", "loop_hypnosis"),
            ("timestop_laboratory_blindzone", "chaebol_workplace", "scifi_bunker"),
            ("opera_house_understage_mechanism", "velvet_training", "stage_salon"),
            ("top_idol_van_wardrobe_breakout", "velvet_training", "stage_salon"),
            ("guild_receptionist_vault_anchor_lock", "chaebol_workplace", "western_gothic"),
            ("guild_receptionist_vault_anchor_lock", "scifi_bunker", "western_gothic"),
            ("miko_mountain_curse_ritual", "chaebol_workplace", "tokyo_onsen"),
            ("neon_bunker_hound_collar_override", "chaebol_workplace", "scifi_bunker"),
            ("officer_trench_last_bullet_vow", "chaebol_workplace", "scifi_bunker"),
            ("combat_surgeon_bunker_cavein_vigil", "chaebol_workplace", "scifi_bunker"),
            ("kyoto_monastery_widow_forbidden", "folk_occult", "tokyo_onsen"),
            ("sword_shrine_maiden_submerged_crypt_gate", "tokyo_onsen", "folk_occult"),
        )
        for wid, forbidden_theme, expected_theme in anti_bleed:
            self.assertNotIn(forbidden_theme, by_id[wid], "%s bled into %s" % (wid, forbidden_theme))
            self.assertIn(expected_theme, by_id[wid], "%s missing %s" % (wid, expected_theme))

        for aud, min_non_empty in (("male", 12), ("female", 8)):
            t1 = remix.sample_themes_for_audience(STORE, audience=aud, count=5, seed=11)
            self.assertGreaterEqual(t1["total_themes"], min_non_empty)
            self.assertEqual(len(t1["themes"]), 5)
            self.assertTrue(t1["can_reroll"])
            self.assertFalse(t1["wrapped"])
            ids_1 = [t["id"] for t in t1["themes"]]
            self.assertEqual(len(set(ids_1)), 5)
            self.assertTrue(all(t["world_count"] > 0 for t in t1["themes"]))

            # Deterministic seed reproduction
            t1_again = remix.sample_themes_for_audience(STORE, audience=aud, count=5, seed=11)
            self.assertEqual([t["id"] for t in t1_again["themes"]], ids_1)

            # Reroll excludes previously shown themes without overlap
            t2 = remix.sample_themes_for_audience(STORE, audience=aud, count=5, exclude_themes=ids_1, seed=12)
            ids_2 = [t["id"] for t in t2["themes"]]
            self.assertEqual(len(ids_2), 5)
            self.assertFalse(set(ids_1) & set(ids_2))
            self.assertFalse(t2["wrapped"])

            # Exhausting all non-empty themes wraps around cleanly without error or empty list
            t_wrap = remix.sample_themes_for_audience(
                STORE,
                audience=aud,
                count=5,
                exclude_themes=list(remix.THEME_IDS),
                seed=13,
            )
            self.assertEqual(len(t_wrap["themes"]), 5)
            self.assertTrue(t_wrap["wrapped"])
            self.assertTrue(t_wrap["can_reroll"])

        # Theme-scoped 5-world draw (large pool vs <5 pool + exhaustion wrap-around + bad theme error)
        m_draw = remix.sample_worlds_for_audience(STORE, audience="male", count=5, seed=21, theme="chaebol_workplace")
        self.assertEqual(len(m_draw["worlds"]), 5)
        self.assertGreaterEqual(m_draw["theme_matched"], 5)
        self.assertTrue(m_draw["can_reroll"])
        self.assertFalse(m_draw["wrapped"])
        for w in m_draw["worlds"]:
            self.assertIn("chaebol_workplace", remix.classify_world_themes(w, store=STORE))
            self.assertNotEqual(remix.infer_world_audience(w, store=STORE), "female")

        f_small = remix.sample_worlds_for_audience(STORE, audience="female", count=5, seed=22, theme="loop_hypnosis")
        self.assertGreater(len(f_small["worlds"]), 0)
        self.assertLess(f_small["theme_matched"], 5)
        self.assertEqual(len(f_small["worlds"]), f_small["theme_matched"])
        self.assertFalse(f_small["can_reroll"])
        self.assertFalse(f_small["wrapped"])

        f_wrapped = remix.sample_worlds_for_audience(
            STORE,
            audience="female",
            count=5,
            exclude_ids=[w["id"] for w in f_small["worlds"]],
            seed=23,
            theme="loop_hypnosis",
        )
        self.assertEqual(len(f_wrapped["worlds"]), f_small["theme_matched"])
        self.assertTrue(f_wrapped["wrapped"])

        with self.assertRaises(AppError) as caught:
            remix.sample_worlds_for_audience(STORE, audience="male", count=5, theme="no_such_theme")
        self.assertEqual(caught.exception.code, "INVALID_INPUT")
        hint = caught.exception.details[0]["hint"]
        for tid in remix.THEME_IDS:
            self.assertIn(tid, hint)


if __name__ == "__main__":
    unittest.main()

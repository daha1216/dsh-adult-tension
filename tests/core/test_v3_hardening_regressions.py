"""Regression tests for v3.1 hardening: 15 verified bug fixes, index fast-path, and diversity cache."""

import os
import sqlite3
import unittest
from unittest import mock

import _bootstrap  # noqa: F401
from adult_tension.application import service
from adult_tension.content.store import ContentStore
from adult_tension.domain import director, opening, opening_checks, remix, state as SS
from adult_tension.errors import AppError
from adult_tension.jsonio import copy
from adult_tension.persistence import db, repo
from adult_tension.projections import report_html as RH
from helpers.domain import STORE, apply, commit, new_state, npcs
from helpers.fs import temp_dir
from helpers.service import Ids, app, open_game, record, session


def _turn_body(npc, text="轻叩桌面", mode="continue", **extra):
    body = {
        "action_mode": mode,
        "player_input": "继续",
        "operations": [{"op": "npc_action", "npc_id": npc, "action": text}],
        "content_tags": [],
        "summary": "场内微动：%s" % text[:20],
        "open_action": "视线停留",
    }
    body.update(extra)
    return body


class IndexFastPathAndDiversityCacheTest(unittest.TestCase):
    def test_index_precomputes_audience_and_themes_with_zero_world_raw_reads(self):
        with app() as ctx:
            idx = ctx.content().index()
            self.assertEqual(idx["content_version"], "2026.12.04")
            self.assertEqual(len(idx["worlds"]), 239)
            for entry in idx["worlds"]:
                self.assertIn(entry.get("audience"), ("male", "female", "any"))
                self.assertTrue(isinstance(entry.get("themes"), list) and len(entry["themes"]) >= 1)

            with mock.patch.object(ContentStore, "world_raw", side_effect=AssertionError("world_raw should not be called")) as spy:
                t_res = service.list_worlds(ctx, {"audience": "male", "sample_themes": 5, "seed": 11})
                self.assertEqual(len(t_res["themes"]), 5)
                w_res = service.list_worlds(ctx, {"audience": "female", "theme": "chaebol_workplace", "sample": 5, "seed": 12})
                self.assertGreater(len(w_res["worlds"]), 0)
                self.assertEqual(spy.call_count, 0)

    def test_diversity_cached_plan_matches_uncached_plan_exactly(self):
        pack = STORE.world("harbor_night_shift")
        for mode in ("daily", "pressure"):
            cached_out = opening_checks.diversity(pack, mode, base=2, count=12)
            # Compare against direct opening.plan evaluation
            conditions = opening.normalize_conditions({"mode": mode, "locks": {"world_id": pack["id"]}})
            history = []
            stream = opening_checks.seed_stream(2 * 1000 + (1 if mode == "daily" else 2))
            direct_sigs = set()
            for _ in range(12):
                _seed, res = opening.choose_seed(lambda s: opening.plan(pack, s, conditions)[0], stream, history)
                history.insert(0, dict(res))
                direct_sigs.add(res["signature"])
            self.assertEqual(cached_out["checks"]["signatures"]["value"], len(direct_sigs))


class P0RegressionTest(unittest.TestCase):
    def test_p0_1_hydrator_malformed_shorthand_returns_content_error_not_crash(self):
        malformed_cases = [
            {"title": "测试", "characters": ["女总裁", "女秘书", "女保镖"]},
            {"title": "测试", "era": 2077, "character_templates": ["甲", "乙", "丙"], "hooks": ["她走近一步"]},
            {"title": "测试", "cast_combos": [{"slots": [{"id": "c1"}]}]},
            {"title": "测试", "hooks": [{"location_ids": [{"id": "loc1"}]}]},
            {"title": "测试", "cast_combos": [{"slots": ["npc_1"], "relations": [{"a": ["bad"], "b": "player"}]}]},
            {"title": "测试", "character_templates": ["A", "B", "C"], "cast_combos": [{"slots": []}]},
        ]
        with app() as ctx:
            ids = Ids()
            for bad_world in malformed_cases:
                with self.assertRaises(AppError, msg=repr(bad_world)) as caught:
                    service.new_game(ctx, {"request_id": ids(), "mode": "random", "seed": 3, "custom_world": bad_world})
                self.assertEqual(caught.exception.code, "CONTENT_ERROR")

    def test_p0_2_timeline_fork_syncs_boundary_counter_preventing_b1_collision(self):
        with app() as ctx:
            ids = Ids()
            opened = open_game(ctx, ids, mode="daily", seed=15)
            sid = opened["session_id"]
            st0 = session(ctx, sid)["state"]
            npc = next(c for c in st0["scene"]["present"] if c != "player")

            # Turn 2 creates milestone m_t2 (while next.boundary == 1)
            t2 = _turn_body(
                npc,
                mode="result",
                player_authorized=True,
                operations=[{"op": "leverage_set", "holder": "player", "subject": npc, "basis_text": "暗格账页", "origin": "搜获"}],
            )
            r2 = service.commit_turn(ctx, record(sid, ids(), opened["revision"], t2))

            # Add boundary b1 on mainline after m_t2
            b_add_1 = service.set_boundary(
                ctx,
                {"session_id": sid, "request_id": ids(), "expected_revision": r2["revision"], "action": "add", "text": "不要暴力", "tags": ["violence"]},
            )
            self.assertEqual([b["id"] for b in session(ctx, sid)["state"]["safety"]["boundaries"]], ["b1"])

            # Fork from m_t2: inherits b1 AND must advance next.boundary >= 2
            forked = service.timeline(ctx, {"session_id": sid, "action": "fork", "request_id": ids(), "milestone_id": "m_t2"})
            bsid = forked["session_id"]
            b_add_2 = service.set_boundary(
                ctx,
                {"session_id": bsid, "request_id": ids(), "expected_revision": forked["revision"], "action": "add", "text": "不要赌博", "tags": ["custom"]},
            )
            b_ids = [b["id"] for b in session(ctx, bsid)["state"]["safety"]["boundaries"]]
            self.assertEqual(b_ids, ["b1", "b2"])

            # Removing b2 leaves b1 intact
            service.set_boundary(
                ctx,
                {"session_id": bsid, "request_id": ids(), "expected_revision": b_add_2["revision"], "action": "remove", "boundary_id": "b2"},
            )
            self.assertEqual([b["id"] for b in session(ctx, bsid)["state"]["safety"]["boundaries"]], ["b1"])

    def test_p0_3_instantiate_standby_never_leaks_unintroduced_third_slot(self):
        pack = STORE.world("abyss_collapsed_refuge")
        # Find a seed that opens with a single major NPC so >= 2 standby characters remain
        chosen_state = None
        for seed in range(1, 40):
            cond = opening.normalize_conditions({"mode": "daily", "locks": {"world_id": "abyss_collapsed_refuge"}})
            st, _ = opening.build(pack, seed, cond, "2026.12.04")
            majors = [cid for cid, c in st["characters"].items() if cid != "player" and c["tier"] == "major"]
            if len(majors) == 1:
                chosen_state = st
                break
        self.assertIsNotNone(chosen_state)
        previews = opening.standby_previews(chosen_state, pack)
        self.assertGreaterEqual(len(previews), 2)
        slots = sorted(previews)
        entering_slot, unintroduced_slot = slots[0], slots[1]
        ghost_name = previews[unintroduced_slot]["name"]

        opening.instantiate_standby(chosen_state, pack, entering_slot, chosen_state["scene"]["location_id"], turn=2)
        self.assertNotIn(unintroduced_slot, chosen_state["characters"])
        for fact in chosen_state["facts"].values():
            self.assertNotIn(ghost_name, fact["text"])

    def test_p0_4_remix_era_buckets_and_western_name_pools(self):
        self.assertEqual(remix._era_bucket("古典哥特神权历四一八年深秋"), "fantasy")
        self.assertEqual(remix._era_bucket("教廷与夜族对峙的哥特纪元"), "fantasy")
        self.assertEqual(remix._era_bucket("玄门历三千八百载，季秋借灵秘期"), "ancient")
        self.assertEqual(remix._era_bucket("大雍元和年间大内文华殿"), "ancient")
        self.assertEqual(remix._era_bucket("红雾降临后的无限流规则公馆"), "scifi")
        self.assertEqual(remix._era_bucket("当代江南古风影视城水上夜演季"), "contemporary")

        with app() as ctx:
            store = ctx.content()
            west_rmx = remix.build_remix_world(
                store,
                mode_type="same_era",
                audience="female",
                world_ids=["cathedral_inquisitor_vow_break", "obsidian_manor_archduke_blood_contract"],
                count=3,
                seed=7,
            )
            self.assertEqual(west_rmx["name_pools"]["order"], "given_first")
            for pat in west_rmx["name_pools"]["nickname_patterns"]:
                self.assertNotIn("小{family}", pat["pattern"])

            cn_rmx = remix.build_remix_world(
                store,
                mode_type="liminal_mansion",
                audience="male",
                world_ids=["harbor_night_shift", "cathedral_inquisitor_vow_break"],
                count=3,
                seed=9,
            )
            self.assertEqual(cn_rmx["name_pools"]["order"], "family_first")
            for fam in cn_rmx["name_pools"]["family"]:
                self.assertLessEqual(len(fam), 2, fam)


class P1AndP2RegressionTest(unittest.TestCase):
    def test_p1_1_pressure_arc_prefers_current_location_and_present_cast(self):
        state, _ = new_state("pressure", seed=17)
        pack = copy(STORE.world("harbor_night_shift"))
        here_id = state["scene"]["location_id"]
        other_loc = next(loc["id"] for loc in pack["locations"] if loc["id"] != here_id)
        base_p = copy(pack["pressures"][0])
        wrong_room_p = dict(copy(base_p), id="p_wrong_room", title="异地错位危机", location_ids=[other_loc])
        right_room_p = dict(copy(base_p), id="p_right_room", title="本室精准危机", location_ids=[here_id])
        pack["pressures"] = [state["pressure"]] + [wrong_room_p, right_room_p]

        work = copy(state)
        for ev in work["events"].values():
            ev["state"] = "resolved"
        work["counters"]["pressure_arc"] = {"act": 1, "used_ids": [state["pressure"]["id"]], "completed": False, "last_twist_turn": 0, "relayed_turn": 0}
        relayed = director.advance_pressure_arc(work, pack, turn_no=3)
        self.assertTrue(relayed)
        self.assertEqual(work["pressure"]["id"], "p_right_room")

    def test_p1_2_mid_batch_pressure_relay_preserves_director_cue_and_twist_offer(self):
        with app() as ctx:
            ids = Ids()
            opened = open_game(ctx, ids, mode="pressure", seed=17)
            sid = opened["session_id"]
            st = session(ctx, sid)["state"]
            npc = next(c for c in st["scene"]["present"] if c != "player")
            p_events = [(eid, ev["kind"]) for eid, ev in st["events"].items() if ev["dedupe_key"].startswith("pressure.")]

            # Turn 1 of batch resolves all Act 1 pressure events -> triggers Act 2 relay at turn=2;
            # Turn 2 of batch advances normally -> batch ends at turn=3 and MUST still surface cue & twist_offer!
            ops_clear = [
                {"op": "event_resolve", "event_id": eid, "outcome": "surfaced" if kind == "foreshadow" else "fulfilled", "note": "当场化解"}
                for eid, kind in p_events
            ]
            ops_clear.append({"op": "npc_action", "npc_id": npc, "action": "松开门把"})
            t_clear = _turn_body(npc, mode="result", player_authorized=True, operations=ops_clear)
            t_after = _turn_body(npc, "侧耳倾听走廊动静")
            out = service.commit_turn(ctx, record(sid, ids(), opened["revision"], t_clear, t_after))
            self.assertEqual(out["turn"], 3)
            cues = out["context"].get("director_cue") or []
            self.assertTrue(any("变局接力" in c for c in cues), cues)
            self.assertTrue(out["context"]["requests"].get("twist_offer"))

    def test_p1_3_plot_hooks_never_leak_unknown_or_npc_only_leverage(self):
        state, _ = new_state("daily", seed=21)
        pack = STORE.world("harbor_night_shift")
        work = copy(state)
        work["pressure"] = None
        work["events"] = {}
        npc = npcs(work)[0]
        # Secret leverage held by NPC against player, unknown to player
        work["facts"]["f99"] = {
            "id": "f99",
            "key": "secret.trap",
            "text": "暗藏未公开的监控底片",
            "truth": True,
            "known_by": [npc],
            "believed_by": [],
            "visibility": "private",
            "origin": "observed",
            "turn": 1,
            "spreading": False,
            "coord": [1, 1],
        }
        work["leverage"]["lv99"] = {
            "id": "lv99",
            "holder": npc,
            "subject": "player",
            "basis_fact_id": "f99",
            "origin": "偷拍",
            "state": "active",
            "created_turn": 1,
            "released_turn": None,
            "release_reason": None,
        }
        hooks_hidden = director.build_plot_hooks(work, pack)
        self.assertNotIn("把柄筹码", hooks_hidden[2])

        # Once player learns f99, hook_3 may surface it
        work["facts"]["f99"]["known_by"].append("player")
        hooks_known = director.build_plot_hooks(work, pack)
        self.assertIn("把柄筹码", hooks_known[2])

    def test_p1_4_load_slot_and_import_preserve_timeline_tree(self):
        with app() as ctx:
            ids = Ids()
            opened = open_game(ctx, ids, mode="daily", seed=25)
            sid = opened["session_id"]
            npc = next(c for c in session(ctx, sid)["state"]["scene"]["present"] if c != "player")
            r2 = service.commit_turn(
                ctx,
                record(
                    sid,
                    ids(),
                    opened["revision"],
                    _turn_body(
                        npc,
                        mode="result",
                        player_authorized=True,
                        operations=[{"op": "leverage_set", "holder": "player", "subject": npc, "basis_text": "值班记录", "origin": "桌上"}],
                    ),
                ),
            )
            forked = service.timeline(ctx, {"session_id": sid, "action": "fork", "request_id": ids(), "milestone_id": "m_t2", "label": "夜航分支"})
            bsid = forked["session_id"]
            service.save_slot(ctx, {"session_id": bsid, "request_id": ids(), "expected_revision": forked["revision"], "name": "分支进度"})

            loaded = service.load_slot(ctx, {"request_id": ids(), "name": "分支进度"})
            compared = service.timeline(ctx, {"session_id": loaded["session_id"], "action": "compare"})
            self.assertIn("平行故事线对照", compared["text"])

            exported = service.export_save(ctx, {"session_id": bsid})
            imported = service.import_save(ctx, {"request_id": ids(), "path": exported["path"]})
            compared_imp = service.timeline(ctx, {"session_id": imported["session_id"], "action": "compare"})
            self.assertIn("平行故事线对照", compared_imp["text"])

    def test_p1_5_replaces_turn_keeps_first_intimacy_and_eviction_does_not_retrigger(self):
        with app() as ctx:
            ids = Ids()
            opened = open_game(ctx, ids, mode="daily", seed=31)
            sid = opened["session_id"]
            npc = next(c for c in session(ctx, sid)["state"]["scene"]["present"] if c != "player" and session(ctx, sid)["state"]["characters"][c]["tier"] == "major")

            intimate_turn = _turn_body(
                npc,
                mode="attempt",
                player_authorized=True,
                acts_on=[npc],
                content_tags=["intimate"],
                intimate_participants=["player", npc],
                operations=[{"op": "npc_response", "npc_id": npc, "response": "partial", "note": "呼吸急促"}],
            )
            r2 = service.commit_turn(ctx, record(sid, ids(), opened["revision"], intimate_turn))
            ms_initial = repo.list_milestones(ctx.db(), sid)
            self.assertTrue(any("首度亲密越界" in m["title"] for m in ms_initial))

            # Rewrite Turn 2 with replaces_turn=2: first-intimacy milestone MUST still be recorded!
            rewritten = dict(intimate_turn, replaces_turn=2, summary="重演暗室贴近越界。")
            r2_rep = service.commit_turn(ctx, record(sid, ids(), r2["revision"], rewritten))
            ms_after_replace = repo.list_milestones(ctx.db(), sid)
            self.assertTrue(any("首度亲密越界" in m["title"] for m in ms_after_replace), ms_after_replace)

            # Push > 20 leverage milestones so m_t2 rolls off MILESTONE_KEEP
            rev = r2_rep["revision"]
            for idx in range(22):
                info = session(ctx, sid)
                extra = {"chapter_summary": "章节收束。"} if info["state"]["requests"].get("chapter_summary") else {}
                step = _turn_body(
                    npc,
                    mode="result",
                    player_authorized=True,
                    operations=[{"op": "leverage_set", "holder": "player", "subject": npc, "basis_text": "记录%d" % idx, "origin": "抽屉"}],
                    **extra,
                )
                rev = service.commit_turn(ctx, record(sid, ids(), rev, step))["revision"]

            # Another intimate turn with same NPC must NOT re-trigger "首度亲密越界"
            info_late = session(ctx, sid)
            extra_late = {"chapter_summary": "再归档。"} if info_late["state"]["requests"].get("chapter_summary") else {}
            r_late = service.commit_turn(ctx, record(sid, ids(), rev, dict(intimate_turn, **extra_late)))
            ms_late = [m for m in repo.list_milestones(ctx.db(), sid) if m["turn"] == r_late["turn"]]
            self.assertEqual(ms_late, [])

    def test_p1_6_report_redaction_single_pass_and_card_alias_lexicon(self):
        state, _ = new_state("daily", seed=12)
        work = copy(state)
        work["characters"]["player"]["name"] = "林夜色"
        work["characters"]["player"]["family"] = "林"
        work["characters"]["player"]["given"] = "夜色"
        work["characters"]["player"]["title"] = "总监"
        npc_ids = npcs(work)
        work["characters"][npc_ids[0]]["name"] = "陈斯年"
        work["characters"][npc_ids[0]]["public_role"] = "首席调教师"
        if len(npc_ids) > 1:
            work["characters"][npc_ids[1]]["name"] = "苏绾晴"
            work["characters"][npc_ids[1]]["public_role"] = "艺术总监"

        sample = "陈斯年与苏绾晴看着林夜色总监走进画室。"
        redacted = RH.redact_text(sample, work)
        self.assertNotIn("陈斯年", redacted)
        self.assertNotIn("林夜色", redacted)
        self.assertNotIn("调教", redacted)
        self.assertNotIn("某艺术某甲", redacted)
        self.assertNotIn("某甲某甲", redacted)

        html_doc = RH.render_report_html(work, kind="all")
        import re as _re

        card_aliases = _re.findall(r'data-card-alias="([^"]*)"', html_doc)
        self.assertTrue(card_aliases)
        for alias in card_aliases:
            self.assertNotIn("调教", alias)

    def test_p1_7_female_audience_with_tag_filter_funnel_consistency(self):
        with app() as ctx:
            ids = Ids()
            step1 = service.list_worlds(ctx, {"audience": "female", "tags": ["infidelity"], "sample_themes": 5, "seed": 5})
            self.assertGreater(len(step1["themes"]), 0)
            chosen_theme = step1["themes"][0]["id"]
            step2 = service.list_worlds(ctx, {"audience": "female", "tags": ["infidelity"], "theme": chosen_theme, "sample": 5, "seed": 6})
            self.assertGreater(len(step2["worlds"]), 0)
            step3 = service.new_game(ctx, {"request_id": ids(), "mode": "random", "audience": "female", "theme": chosen_theme, "seed": 7})
            self.assertEqual(step3["turn"], 1)

    def test_p2_2_to_p2_5_edge_cases(self):
        # P2-2a: English titles/loanwords preserved while technical tokens & digits stripped
        self.assertEqual(service._strip_digits_for_prose("登台前的Coser"), "登台前的Coser")
        self.assertEqual(service._strip_digits_for_prose("湿透舞台女团C位"), "湿透舞台女团C位")
        self.assertEqual(service._strip_digits_for_prose("VIP包厢302室的U盘 lv1 f2 npc_id"), "VIP包厢数室的U盘")

        with app() as ctx:
            ids = Ids()
            # P2-2b: unrelated sessions of the same world rejected in timeline compare
            g1 = open_game(ctx, ids, mode="daily", seed=41)
            g2 = open_game(ctx, ids, mode="daily", seed=42)
            with self.assertRaises(AppError) as cmp_err:
                service.timeline(ctx, {"session_id": g1["session_id"], "action": "compare", "other_session_id": g2["session_id"]})
            self.assertEqual(cmp_err.exception.code, "INVALID_INPUT")

            # P2-4: C1 control chars & bidi override in world_title auto-slot naming
            slot_name = service._auto_slot_name("暗夜\u202e古堡\x85密约", 3)
            self.assertIn("第3回合", slot_name)

            # P2-3: sessions.mode column updates when pressure transitions to daily epilogue
            gp = open_game(ctx, ids, mode="pressure", seed=17)
            psid = gp["session_id"]
            p_info = session(ctx, psid)
            p_state = p_info["state"]
            p_state["mode"] = "daily"
            repo.update_session(ctx.db(), p_state, "2026-12-04T00:00:00+08:00")
            ctx.db().execute("COMMIT") if ctx.db().in_transaction else None
            listed = service.list_sessions(ctx, {"limit": 5})["sessions"]
            matched = next(s for s in listed if s["session_id"] == psid)
            self.assertEqual(matched["mode"], "daily")

        # P2-5: legacy DELETE-mode DB gets promoted to WAL on ensure_schema
        with temp_dir() as tmp:
            db_path = os.path.join(tmp, "legacy.db")
            raw_conn = sqlite3.connect(db_path)
            try:
                db.ensure_schema(raw_conn, os.path.join(tmp, "backups"))
                raw_conn.execute("PRAGMA journal_mode=DELETE").fetchone()
                self.assertEqual(str(raw_conn.execute("PRAGMA journal_mode").fetchone()[0]).lower(), "delete")
                db.ensure_schema(raw_conn, os.path.join(tmp, "backups"))
                self.assertEqual(str(raw_conn.execute("PRAGMA journal_mode").fetchone()[0]).lower(), "wal")
            finally:
                raw_conn.close()


if __name__ == "__main__":
    unittest.main()

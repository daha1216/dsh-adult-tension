"""Tests for v3 application layer, fast I/O, JSON fence tolerance, and parallel timeline tree."""

import io
import json
import os
import re
import sys
import time
import unittest
from unittest import mock

import _bootstrap  # noqa: F401
from adult_tension import DB_SCHEMA_VERSION, jsonio
from adult_tension.adapters import cli
from adult_tension.application import context as app_ctx
from adult_tension.application import doctor, service
from adult_tension.domain import state as SS
from adult_tension.errors import AppError
from adult_tension.persistence import repo
from helpers.cli import SKILL_ROOT, clean_env
from helpers.fs import temp_dir
from helpers.service import Ids, app, open_game, record, session


def _turn(npc, text="看了一眼窗外", mode="continue", **extra):
    body = {
        "action_mode": mode,
        "player_input": "继续",
        "operations": [{"op": "npc_action", "npc_id": npc, "action": text}],
        "content_tags": [],
        "summary": "场内微动：%s" % text[:20],
        "open_action": "对方停在原处",
    }
    body.update(extra)
    return body


class FastIoAndJsonFenceTest(unittest.TestCase):
    def test_wal_pragmas_and_schema_v4_preserved(self):
        with app() as ctx:
            conn = ctx.db()
            self.assertEqual(DB_SCHEMA_VERSION, 4)
            journal = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
            sync_val = conn.execute("PRAGMA synchronous").fetchone()[0]
            temp_val = conn.execute("PRAGMA temp_store").fetchone()[0]
            self.assertEqual(journal, "wal")
            self.assertEqual(sync_val, 1)  # NORMAL = 1
            self.assertEqual(temp_val, 2)  # MEMORY = 2

    def test_context_skips_write_probe_once_initialized(self):
        with temp_dir() as tmp:
            data_dir = os.path.join(tmp, "data")
            ctx1 = app_ctx.Context(SKILL_ROOT, data_dir, clean_env(), {}, False)
            try:
                res = doctor.run(ctx1, {})
                self.assertEqual(res["python_exe"], os.path.abspath(sys.executable))
            finally:
                ctx1.close()

            with mock.patch.object(app_ctx, "_write_probe", wraps=app_ctx._write_probe) as spy:
                ctx2 = app_ctx.Context(SKILL_ROOT, data_dir, clean_env(), {}, False)
                try:
                    ctx2.prepare_data_dir()
                    res2 = doctor.run(ctx2, {})
                    self.assertTrue(res2["fast_path"])
                    self.assertEqual(res2["python_exe"], os.path.abspath(sys.executable))
                finally:
                    ctx2.close()
                self.assertEqual(spy.call_count, 0)

    def test_jsonio_strips_outer_markdown_fence_while_keeping_strict_checks(self):
        fenced = '```json\n{"encoding_check": "汉字", "limit": 5}\n```'
        parsed = jsonio.loads_strict(fenced)
        self.assertEqual(parsed, {"encoding_check": "汉字", "limit": 5})

        bare_fenced = '```\n{"a": [1, 2]}\n```'
        self.assertEqual(jsonio.loads_strict(bare_fenced), {"a": [1, 2]})

        # Duplicate keys inside fenced JSON must still raise INVALID_INPUT
        with self.assertRaises(AppError) as caught:
            jsonio.loads_strict('```json\n{"a": 1, "a": 2}\n```')
        self.assertEqual(caught.exception.code, "INVALID_INPUT")
        self.assertEqual([d["path"] for d in caught.exception.details], ["$.a"])

        # CLI adapter accepts fenced payload and still enforces encoding_check
        with temp_dir() as tmp:
            data_dir = os.path.join(tmp, "cli")
            good_raw = '```json\n{"encoding_check": "汉字", "limit": 3}\n```'.encode("utf-8")
            env, code, _opt, _txt, _in = cli.execute(
                ["list-sessions", "--json", "--data-dir", data_dir, "--input-file", "-"],
                SKILL_ROOT,
                io.BytesIO(good_raw),
                clean_env(),
            )
            self.assertEqual(code, 0, env)
            self.assertEqual(env["data"]["sessions"], [])

            bad_enc = '```json\n{"encoding_check": "??", "limit": 3}\n```'.encode("utf-8")
            env2, code2, _opt2, _txt2, _in2 = cli.execute(
                ["list-sessions", "--json", "--data-dir", data_dir, "--input-file", "-"],
                SKILL_ROOT,
                io.BytesIO(bad_enc),
                clean_env(),
            )
            self.assertEqual(code2, 10)
            self.assertEqual(env2["error"]["details"][0]["path"], "$.encoding_check")

        # Save import files do NOT strip fences
        with self.assertRaises(AppError):
            jsonio.loads_strict('```json\n{"a": 1}\n```', source="导入文件")

    def test_batch_commit_updates_session_once_and_rolls_back_atomically(self):
        with app() as ctx:
            ids = Ids()
            opened = open_game(ctx, ids, mode="daily", seed=17)
            sid = opened["session_id"]
            st = session(ctx, sid)["state"]
            npc = next(c for c in st["scene"]["present"] if c != "player")

            batch = [_turn(npc, "动作一"), _turn(npc, "动作二"), _turn(npc, "动作三"), _turn(npc, "动作四")]
            with mock.patch.object(repo, "update_session", wraps=repo.update_session) as spy_upd:
                out = service.commit_turn(ctx, record(sid, ids(), opened["revision"], *batch))
                self.assertEqual(spy_upd.call_count, 1)
            self.assertEqual(out["turn"], 5)

            # Atomic rollback on bad 3rd turn
            before_digest = SS.digest(session(ctx, sid)["state"])
            bad_batch = [_turn(npc, "甲"), _turn(npc, "乙"), _turn("no_such_npc", "丙")]
            with self.assertRaises(AppError) as caught:
                service.commit_turn(ctx, record(sid, ids(), out["revision"], *bad_batch))
            self.assertTrue(caught.exception.message.startswith("第 3 项"))
            self.assertEqual(SS.digest(session(ctx, sid)["state"]), before_digest)

            # Undo points across all 4 batch turns remain intact
            u1 = service.undo_turn(ctx, {"session_id": sid, "request_id": ids(), "expected_revision": out["revision"]})
            self.assertEqual(u1["turn"], 4)
            u2 = service.undo_turn(ctx, {"session_id": sid, "request_id": ids(), "expected_revision": u1["revision"]})
            self.assertEqual(u2["turn"], 3)


class ParallelTimelineTreeTest(unittest.TestCase):
    def test_milestones_fork_immutability_and_zero_jargon_compare(self):
        with app() as ctx:
            ids = Ids()
            opened = open_game(ctx, ids, mode="pressure", seed=21)
            sid = opened["session_id"]
            st0 = session(ctx, sid)["state"]
            npc = next(c for c in st0["scene"]["present"] if c != "player" and st0["characters"][c]["tier"] == "major")

            # Turn 2: stage progression + leverage_set -> creates milestone m_t2
            t2 = _turn(
                npc,
                mode="attempt",
                player_input="我把旧账摊在桌上逼问她",
                player_authorized=True,
                acts_on=[npc],
                operations=[
                    {"op": "npc_response", "npc_id": npc, "response": "partial", "note": "咬唇松了口"},
                    {"op": "relationship", "from": npc, "to": "player", "trust_delta": 1, "stage_advance": True, "reason": "当面摊牌试探"},
                    {"op": "leverage_set", "holder": "player", "subject": npc, "basis_text": "截获了私调船期的签字底单", "origin": "抽屉搜获"},
                ],
                summary="当面亮出底单拿捏对方。",
            )
            r2 = service.commit_turn(ctx, record(sid, ids(), opened["revision"], t2))
            self.assertEqual(r2["turn"], 2)

            # Turn 3: first intimate breakthrough -> creates milestone m_t3
            t3 = _turn(
                npc,
                mode="attempt",
                player_input="我欺身扣住她的手腕贴近",
                player_authorized=True,
                acts_on=[npc],
                content_tags=["intimate"],
                intimate_participants=["player", npc],
                operations=[
                    {"op": "npc_response", "npc_id": npc, "response": "partial", "note": "呼吸紊乱未推开"},
                    {"op": "set_voice", "npc_id": npc, "voice": "inner", "cause": "player_request", "note": "防线松动"},
                ],
                summary="暗室近身试探越界。",
            )
            r3 = service.commit_turn(ctx, record(sid, ids(), r2["revision"], t3))
            self.assertEqual(r3["turn"], 3)

            # Push 35 more ordinary turns so Turn 2 falls outside the 30-turn undo_points window!
            rev = r3["revision"]
            for idx in range(35):
                cur_info = session(ctx, sid)
                extra = {}
                if cur_info["state"]["requests"].get("chapter_summary"):
                    extra["chapter_summary"] = "夜班风波未平。"
                step = _turn(
                    npc,
                    "翻看值班表",
                    operations=[
                        {"op": "npc_action", "npc_id": npc, "action": "低头核对班表"},
                        {
                            "op": "add_fact",
                            "key": "mainline.note.n%d" % idx,
                            "text": "主线里她独自锁好了铁皮柜门",
                            "known_by": ["player"],
                            "visibility": "private",
                            "origin": "observed",
                        },
                    ],
                    **extra,
                )
                res = service.commit_turn(ctx, record(sid, ids(), rev, step))
                rev = res["revision"]

            main_before = session(ctx, sid)
            main_digest_before = SS.digest(main_before["state"])
            self.assertEqual(main_before["turn"], 38)

            # List timeline: verify milestones m_t2 and m_t3 are present without state_zlib leak
            listed = service.timeline(ctx, {"session_id": sid, "action": "list"})
            m_ids = [m["id"] for m in listed["milestones"]]
            self.assertIn("m_t2", m_ids)
            self.assertIn("m_t3", m_ids)
            for m in listed["milestones"]:
                self.assertNotIn("state_zlib", m)

            # Fork from m_t2 (Turn 2, beyond undo_points!) and verify speed & parent immutability
            fork_rid = ids()
            t0 = time.perf_counter()
            forked = service.timeline(
                ctx,
                {
                    "session_id": sid,
                    "action": "fork",
                    "request_id": fork_rid,
                    "milestone_id": "m_t2",
                    "label": "温言安抚线",
                },
            )
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.assertLess(elapsed_ms, 80.0)
            self.assertNotEqual(forked["session_id"], sid)
            self.assertEqual(forked["turn"], 2)
            self.assertEqual(forked["parent_session_id"], sid)
            self.assertIn("resume", forked)
            self.assertEqual(forked["context"]["depth"], "full")

            # Replay fork with same request_id is idempotent
            replayed = service.timeline(
                ctx,
                {
                    "session_id": sid,
                    "action": "fork",
                    "request_id": fork_rid,
                    "milestone_id": "m_t2",
                    "label": "温言安抚线",
                },
            )
            self.assertTrue(replayed["replayed"])
            self.assertEqual(replayed["session_id"], forked["session_id"])

            # Parent session is 100% untouched
            main_after = session(ctx, sid)
            self.assertEqual(main_after["revision"], main_before["revision"])
            self.assertEqual(main_after["turn"], 38)
            self.assertEqual(SS.digest(main_after["state"]), main_digest_before)

            # Play a diverging turn on the forked branch (release leverage + warm trust)
            branch_sid = forked["session_id"]
            branch_st = session(ctx, branch_sid)["state"]
            lv_id = next(iter(branch_st["leverage"]))
            diverge_turn = _turn(
                npc,
                mode="result",
                player_input="我当面撕掉了那张签字底单",
                player_authorized=True,
                operations=[
                    {"op": "leverage_release", "leverage_id": lv_id, "reason": "当面销毁底单示好"},
                    {"op": "relationship", "from": npc, "to": "player", "trust_delta": 2, "reason": "销毁底单令她放下戒备"},
                    {
                        "op": "add_fact",
                        "key": "branch.destroyed_slip",
                        "text": "你在灯下亲手烧毁了那张签字底单",
                        "known_by": ["player", npc],
                        "visibility": "private",
                        "origin": "observed",
                    },
                ],
                summary="当面烧毁底单换取信任。",
                open_action="灰烬落在铁盘里",
            )
            service.commit_turn(ctx, record(branch_sid, ids(), forked["revision"], diverge_turn))

            # Compare main timeline and parallel branch: pure natural Chinese, zero digits/field names!
            compared = service.timeline(ctx, {"session_id": sid, "action": "compare"})
            prose = compared["text"]
            self.assertIn("人物态度与表里反差", prose)
            self.assertIn("把柄与筹码归属", prose)
            self.assertIn("关键经历分殊", prose)
            self.assertIn("烧毁了那张签字底单", prose)
            for forbidden in ("npc_id", "session_id", "trust", "tension", "stage", "leverage", "NPC", "schema", "surface", "inner", "lv1", "f1"):
                self.assertNotIn(forbidden, prose)
            self.assertIsNone(re.search(r"[0-9]", prose), prose)

            # Forking by recent turn number via undo_points + fact_journal also works cleanly
            fork_by_turn = service.timeline(
                ctx,
                {"session_id": sid, "action": "fork", "request_id": ids(), "turn": 36},
            )
            self.assertEqual(fork_by_turn["turn"], 36)
            tree = service.timeline(ctx, {"session_id": branch_sid, "action": "list"})
            self.assertEqual(len(tree["branches"]), 3)
            self.assertEqual(tree["root_session_id"], sid)

            # Export and import a session that holds milestones
            exported = service.export_save(ctx, {"session_id": sid})
            imported = service.import_save(ctx, {"request_id": ids(), "path": exported["path"]})
            imp_milestones = service.timeline(ctx, {"session_id": imported["session_id"], "action": "list"})["milestones"]
            self.assertEqual([m["id"] for m in imp_milestones], m_ids)

    def test_milestone_rolling_cap_and_undo_cleanup(self):
        with app() as ctx:
            ids = Ids()
            opened = open_game(ctx, ids, mode="daily", seed=9)
            sid = opened["session_id"]
            st = session(ctx, sid)["state"]
            npc = next(c for c in st["scene"]["present"] if c != "player")
            rev = opened["revision"]
            for i in range(24):
                info = session(ctx, sid)
                extra = {}
                if info["state"]["requests"].get("chapter_summary"):
                    extra["chapter_summary"] = "章节归档。"
                step = _turn(
                    npc,
                    mode="result",
                    player_input="拿捏筹码",
                    player_authorized=True,
                    operations=[
                        {"op": "leverage_set", "holder": "player", "subject": npc, "basis_text": "筹码记录%d" % i, "origin": "账目"}
                    ],
                    **extra,
                )
                rev = service.commit_turn(ctx, record(sid, ids(), rev, step))["revision"]

            milestones = repo.list_milestones(ctx.db(), sid)
            self.assertEqual(len(milestones), repo.MILESTONE_KEEP)
            self.assertEqual(milestones[-1]["turn"], 25)

            # Undoing Turn 25 removes m_t25
            service.undo_turn(ctx, {"session_id": sid, "request_id": ids(), "expected_revision": rev})
            after_undo = repo.list_milestones(ctx.db(), sid)
            self.assertNotIn(25, [m["turn"] for m in after_undo])


class ExportReportIntegrationTest(unittest.TestCase):
    def test_lazy_import_and_html_export_for_session_and_slot(self):
        import subprocess

        # Verify cold new-game + commit-turn never imports report_html
        probe = (
            "import sys\n"
            "sys.path.insert(0, %r)\n"
            "from adult_tension.application import service\n"
            "from adult_tension.application.context import Context\n"
            "import tempfile, shutil\n"
            "d = tempfile.mkdtemp()\n"
            "try:\n"
            "    ctx = Context(%r, d, {'ADULT_TENSION_INCLUDE_DRAFTS': '1'}, {}, False)\n"
            "    out = service.new_game(ctx, {'request_id': 'r_lazy_0001', 'mode': 'daily', 'seed': 3, 'include_drafts': True})\n"
            "    ctx.close()\n"
            "    assert 'adult_tension.projections.report_html' not in sys.modules\n"
            "finally:\n"
            "    shutil.rmtree(d, ignore_errors=True)\n"
        ) % (os.path.join(SKILL_ROOT, "runtime"), SKILL_ROOT)
        proc = subprocess.run([sys.executable, "-B", "-c", probe], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=clean_env(PYTHONDONTWRITEBYTECODE="1"), timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))

        with app() as ctx:
            ids = Ids()
            opened = open_game(ctx, ids, mode="pressure", seed=13)
            sid = opened["session_id"]
            st = session(ctx, sid)["state"]
            npc = next(c for c in st["scene"]["present"] if c != "player")
            r1 = service.commit_turn(ctx, record(sid, ids(), opened["revision"], _turn(npc, "低声交涉")))
            service.save_slot(ctx, {"session_id": sid, "request_id": ids(), "expected_revision": r1["revision"], "name": "战报档"})

            rep_all = service.export_report(ctx, {"session_id": sid, "kind": "all"})
            self.assertTrue(rep_all["path"].endswith(".html"))
            self.assertTrue(os.path.isfile(rep_all["path"]))
            with open(rep_all["path"], encoding="utf-8") as handle:
                html_doc = handle.read()
            self.assertIn("<svg", html_doc)
            self.assertNotIn("http://", html_doc)
            self.assertNotIn("https://", html_doc)

            rep_slot = service.export_report(ctx, {"slot": "战报档", "kind": "poster", "title": "夜航密档"})
            self.assertTrue(os.path.isfile(rep_slot["path"]))
            with open(rep_slot["path"], encoding="utf-8") as handle:
                poster_doc = handle.read()
            self.assertIn("夜航密档", poster_doc)

            with self.assertRaises(AppError) as caught:
                service.export_report(ctx, {"session_id": sid, "path": os.path.join(ctx.data_dir, "bad.json")})
            self.assertEqual(caught.exception.code, "INVALID_INPUT")


class HydratedCustomWorldServiceTest(unittest.TestCase):
    def test_minimal_seed_with_extends_opens_game_and_saves_world(self):
        seed_pack = {
            "extends": "base_republic_concession",
            "title": "霞飞路暗房微光",
            "premise": "梅雨夜公馆封锁，一卷底片牵出私密旧账。",
            "locations": [
                {"id": "salon_hall", "name": "公馆前厅", "privacy": "public", "description": "水晶灯影摇晃，留声机低回。"},
                {"id": "dark_room", "name": "阁楼暗房", "privacy": "private", "description": "红灯幽暗，显影水波微晃。"},
            ],
            "character_templates": [
                {"id": "madam", "gender": "female", "public_role": "公馆女主人", "appearance": "墨绿丝绒旗袍包裹修长身段，眼尾微挑。"},
                {"id": "steward", "gender": "female", "public_role": "内宅女管事", "appearance": "银边眼镜后目光冷静，腰束暗纹缎带。"},
            ],
            "hooks": [
                {"id": "h_film", "slot": "madam", "text": "{madam.name}反手落锁，把未干的底片按在你掌心。"},
            ],
        }
        with app() as ctx:
            ids = Ids()
            opened = service.new_game(ctx, {"request_id": ids(), "mode": "pressure", "seed": 5, "custom_world": seed_pack})
            self.assertEqual(opened["turn"], 1)
            self.assertEqual(opened["context"]["world"]["title"], "霞飞路暗房微光")
            saved = service.save_world(ctx, {"request_id": ids(), "session_id": opened["session_id"], "name": "霞飞路"})
            self.assertIn("霞飞路", saved["receipt"])
            reopened = service.new_game(ctx, {"request_id": ids(), "mode": "daily", "seed": 6, "my_world": "霞飞路"})
            self.assertEqual(reopened["context"]["world"]["title"], "霞飞路暗房微光")


class AudienceSampleRemixAndSmartPacingTest(unittest.TestCase):
    def test_seen_ids_grow_with_the_catalog_and_keep_input_bounds(self):
        with app() as ctx:
            index = ctx.content().index()
            example = next(w for w in index["worlds"] if w["status"] == "released")
            index["worlds"] = [dict(example, id="world_%03d" % i) for i in range(261)]
            seen = [w["id"] for w in index["worlds"][:-1]]
            req = {"sample": 5, "seed": 11, "exclude_world_ids": seen}
            last = service.list_worlds(ctx, req)
            self.assertEqual([w["id"] for w in last["worlds"]], ["world_260"])
            self.assertFalse(last["worlds_wrapped"])
            seen.append("world_260")
            wrapped = service.list_worlds(ctx, req)
            self.assertTrue(wrapped["worlds_wrapped"])
            self.assertEqual(len(wrapped["worlds"]), 5)
            for bad in (seen + ["one_too_many"], seen[:-1] + [seen[0]], seen[:-1] + ["INVALID"]):
                with self.assertRaises(AppError) as caught:
                    service.list_worlds(ctx, dict(req, exclude_world_ids=bad))
                self.assertEqual(caught.exception.code, "INVALID_INPUT")
                self.assertTrue(caught.exception.details[0]["path"].startswith("$.exclude_world_ids"))

    def test_list_worlds_audience_sampling_and_reroll_exclusion(self):
        with app() as ctx:
            s1 = service.list_worlds(ctx, {"audience": "male", "sample": 5, "seed": 42})
            self.assertEqual(s1["sampled"], 5)
            self.assertEqual(len(s1["worlds"]), 5)
            ids_first = [w["id"] for w in s1["worlds"]]
            self.assertEqual(len(set(ids_first)), 5)

            # Same seed reproduces exact 5-world draw
            s1_again = service.list_worlds(ctx, {"audience": "male", "sample": 5, "seed": 42})
            self.assertEqual([w["id"] for w in s1_again["worlds"]], ids_first)

            # Reroll ("换一批") excluding first 5 yields 5 completely different worlds
            s2 = service.list_worlds(ctx, {"audience": "male", "sample": 5, "exclude_world_ids": ids_first, "seed": 43})
            ids_second = [w["id"] for w in s2["worlds"]]
            self.assertEqual(len(ids_second), 5)
            self.assertFalse(set(ids_first) & set(ids_second))

            # Female audience draw works cleanly
            sf = service.list_worlds(ctx, {"audience": "female", "sample": 5, "seed": 7})
            self.assertEqual(len(sf["worlds"]), 5)

    def test_reroll_reaches_every_world_before_wrapping(self):
        with app() as ctx:
            for filters in ({"audience": "male", "theme": "chaebol_workplace"}, {}):
                with self.subTest(filters=filters):
                    expected = {w["id"] for w in service.list_worlds(ctx, filters)["worlds"]}
                    seen = []
                    for start in range(0, len(expected), 5):
                        page = service.list_worlds(ctx, dict(filters, sample=5, seed=101 + start // 5, exclude_world_ids=seen))
                        self.assertFalse(page["worlds_wrapped"])
                        seen.extend(w["id"] for w in page["worlds"])
                        self.assertEqual(page["can_reroll_worlds"], len(seen) < len(expected))
                    self.assertCountEqual(seen, expected)
                    wrapped = service.list_worlds(ctx, dict(filters, sample=5, seed=101, exclude_world_ids=seen))
                    self.assertTrue(wrapped["worlds_wrapped"])
                    self.assertEqual([w["id"] for w in wrapped["worlds"]], seen[:5])

    def test_query_sampling_respects_the_same_audience_as_search(self):
        with app() as ctx:
            for audience in ("male", "female"):
                with self.subTest(audience=audience):
                    query = {"audience": audience, "query": "寒山仙尊道心失守夜"}
                    plain = service.list_worlds(ctx, query)
                    sampled = service.list_worlds(ctx, dict(query, sample=5, seed=11))
                    self.assertEqual(sampled["matched"], plain["matched"])
                    self.assertCountEqual(sampled["worlds"], plain["worlds"])

    def test_three_step_theme_funnel_and_new_game_with_theme(self):
        from adult_tension.application import guide
        from adult_tension.domain import remix

        with app() as ctx:
            ids = Ids()
            guide_text = guide.run(ctx, {})["text"]
            self.assertIn("五个题材与五个世界", guide_text)
            menu_themes = {w["id"]: w["themes"] for w in ctx.content().index()["worlds"]}
            self.assertIn("换一批", guide_text)

            for aud in ("male", "female"):
                # Step 2: draw 5 themes, reroll, and exhaust wrap-around
                step2 = service.list_worlds(ctx, {"audience": aud, "sample_themes": 5, "seed": 31})
                self.assertEqual(len(step2["themes"]), 5)
                self.assertTrue(step2["can_reroll_themes"])
                self.assertFalse(step2["themes_wrapped"])
                self.assertEqual(step2["worlds"], [])
                shown_themes = [t["id"] for t in step2["themes"]]

                step2_reroll = service.list_worlds(
                    ctx,
                    {"audience": aud, "sample_themes": 5, "exclude_themes": shown_themes, "seed": 32},
                )
                self.assertEqual(len(step2_reroll["themes"]), 5)
                self.assertFalse(set(shown_themes) & {t["id"] for t in step2_reroll["themes"]})

                step2_wrap = service.list_worlds(
                    ctx,
                    {"audience": aud, "sample_themes": 5, "exclude_themes": list(remix.THEME_IDS), "seed": 33},
                )
                self.assertEqual(len(step2_wrap["themes"]), 5)
                self.assertTrue(step2_wrap["themes_wrapped"])

                # Step 3: draw up to 5 concrete worlds within chosen theme
                chosen_theme = shown_themes[0]
                step3 = service.list_worlds(
                    ctx,
                    {"audience": aud, "theme": chosen_theme, "sample": 5, "seed": 34},
                )
                self.assertGreater(len(step3["worlds"]), 0)
                self.assertLessEqual(len(step3["worlds"]), 5)
                self.assertEqual(step3["theme"], chosen_theme)
                self.assertIn("can_reroll_worlds", step3)
                for w in step3["worlds"]:
                    self.assertIn(chosen_theme, menu_themes[w["id"]])

                # Step 3 Option 7: direct random opening scoped to chosen theme + replay
                opened = service.new_game(
                    ctx,
                    {
                        "request_id": ids(),
                        "mode": "random",
                        "audience": aud,
                        "theme": chosen_theme,
                        "seed": 105 if aud == "male" else 205,
                    },
                )
                self.assertEqual(opened["turn"], 1)
                opened_wid = session(ctx, opened["session_id"])["world_id"]
                self.assertIn(chosen_theme, menu_themes[opened_wid])

                replayed = service.new_game(
                    ctx,
                    {"request_id": ids(), "seed": opened["seed"], "replay": True},
                )
                self.assertEqual(session(ctx, replayed["session_id"])["world_id"], opened_wid)

            # Small theme (<5 worlds) under female never raises NO_MATCH and wraps cleanly on reroll
            small = service.list_worlds(ctx, {"audience": "female", "theme": "loop_hypnosis", "sample": 5, "seed": 40})
            self.assertGreater(len(small["worlds"]), 0)
            self.assertFalse(small["can_reroll_worlds"])
            small_wrap = service.list_worlds(
                ctx,
                {
                    "audience": "female",
                    "theme": "loop_hypnosis",
                    "sample": 5,
                    "exclude_world_ids": [w["id"] for w in small["worlds"]],
                    "seed": 41,
                },
            )
            self.assertTrue(small_wrap["worlds_wrapped"])
            self.assertEqual(len(small_wrap["worlds"]), len(small["worlds"]))

            # Unknown theme and mutual-exclusion checks
            with self.assertRaises(AppError) as bad_list:
                service.list_worlds(ctx, {"theme": "unknown_theme_xyz", "sample": 5})
            self.assertEqual((bad_list.exception.code, bad_list.exception.details[0]["path"]), ("INVALID_INPUT", "$.theme"))

            for extra in (
                {"locks": {"world_id": "harbor_night_shift"}},
                {"world_query": "港口"},
                {"replay": True, "seed": 105},
                {"remix": {"mode_type": "same_era", "count": 2}},
            ):
                payload = dict({"request_id": ids(), "mode": "random", "theme": "chaebol_workplace"}, **extra)
                with self.assertRaises(AppError) as bad_ng:
                    service.new_game(ctx, payload)
                self.assertEqual(bad_ng.exception.code, "INVALID_INPUT")
                self.assertTrue(any(d["path"] == "$.theme" for d in bad_ng.exception.details))

            with self.assertRaises(AppError) as bad_theme_ng:
                service.new_game(ctx, {"request_id": ids(), "mode": "random", "theme": "bad_theme_id"})
            self.assertEqual((bad_theme_ng.exception.code, bad_theme_ng.exception.details[0]["path"]), ("INVALID_INPUT", "$.theme"))

    def test_remix_unavailable_requests_are_reported_together_without_starting_a_game(self):
        with app() as ctx:
            ids = Ids()
            payload = dict(request_id=ids(), mode="daily", seed=7, remix={
                "world_ids": ["harbor_night_shift", "echo_studio", "missing_world"],
                "character_queries": ["夜班塔吊司机", "查无此人XYZ701"],
            })
            with self.assertRaises(AppError) as failed:
                service.new_game(ctx, payload)
            self.assertEqual(failed.exception.code, "NOT_FOUND")
            self.assertEqual({p["path"] for p in failed.exception.details}, {
                "$.remix.world_ids[1]", "$.remix.world_ids[2]", "$.remix.character_queries[1]",
            })
            self.assertFalse(repo.has_sessions(ctx.db()))
            # A failed request must not consume the idempotency key.
            payload.update(remix={"world_ids": ["echo_studio"]}, include_drafts=True)
            game = service.new_game(ctx, payload)
            self.assertIn("戏团拟音师", [n["role"] for n in game["opening"]["npcs"]])

    def test_remix_invalid_or_excess_names_cannot_become_standbys(self):
        with app() as ctx:
            ids = Ids()
            for request, path in (
                ({"character_queries": ["  "]}, "character_queries[0]"),
                ({"character_queries": ["摄影师", " 摄影师 "]}, "character_queries[1]"),
                ({"character_queries": ["摄影师", "photographer"]}, "character_queries[1]"),
                ({"character_queries": ["夜班塔吊司机", "独立纪实摄影师", "排字房领班"]}, "count"),
                ({"world_ids": ["harbor_night_shift", "snowbound_onsen", "republic_press_street"]}, "count"),
                ({"character_queries": ["夜班塔吊司机"], "world_ids": ["snowbound_onsen", "republic_press_street"]}, "count"),
            ):
                with self.subTest(request=request):
                    with self.assertRaises(AppError) as failed:
                        service.new_game(ctx, dict(request_id=ids(), mode="daily", seed=7, remix=dict(count=2, **request)))
                    self.assertEqual(failed.exception.code, "INVALID_INPUT")
                    self.assertIn("$.remix." + path, [p["path"] for p in failed.exception.details])
            self.assertFalse(repo.has_sessions(ctx.db()))

    def test_remix_full_roles_outrank_background_title_and_partial_matches(self):
        with app() as ctx:
            ids = Ids()
            for role in ("摄影师", "中之人", "合租室友", "团主"):
                with self.subTest(role=role):
                    game = service.new_game(ctx, dict(request_id=ids(), mode="daily", seed=7, audience="male",
                                                      remix={"character_queries": [role]}))
                    self.assertIn(role, [n["role"] for n in game["opening"]["npcs"]])
            # An earlier broad query must leave the explicitly named template available.
            request = dict(count=2, world_ids=["harbor_night_shift"], character_queries=["夜班", "医务室夜班护士"])
            game = service.new_game(ctx, dict(request_id=ids(), mode="daily", seed=2, remix=request))
            self.assertIn("医务室夜班护士", [n["role"] for n in game["opening"]["npcs"]])

    def test_remix_shared_template_id_leaves_the_unique_role_available_in_either_order(self):
        with app() as ctx:
            ids = Ids()
            for queries in (["pawn_broker", "典当行老板"], ["典当行老板", "pawn_broker"]):
                with self.subTest(queries=queries):
                    request = dict(mode_type="liminal_mansion", count=2, character_queries=queries,
                                   world_ids=["registry_city", "neon_scrap_clinic"])
                    game = service.new_game(ctx, dict(request_id=ids(), mode="daily", seed=2, remix=request))
                    self.assertCountEqual([n["role"] for n in game["opening"]["npcs"]], ["典当行老板", "神经质押公证人"])

    def test_remix_named_cast_stays_onstage_without_overriding_locks(self):
        names = ["夜班塔吊司机", "独立纪实摄影师", "排字房领班", "歌剧院首席特级芭蕾女台柱"]
        with app() as ctx:
            ids = Ids()
            for seed, count, mode in ((2, 2, "daily"), (3, 2, "daily"), (4, 3, "pressure"), (3, 4, "random")):
                with self.subTest(seed=seed, count=count):
                    request = dict(count=count, character_queries=names[:count])
                    game = service.new_game(ctx, dict(request_id=ids(), mode=mode, seed=seed, remix=request))
                    self.assertCountEqual([n["role"] for n in game["opening"]["npcs"]], names[:count])
            request = dict(count=2, character_queries=names[:2])
            with self.assertRaises(AppError) as failed:
                service.new_game(ctx, dict(request_id=ids(), mode="daily", seed=2, remix=request,
                                           locks={"combo_id": "rmx_combo_npc_high"}))
            self.assertEqual(failed.exception.code, "NO_MATCH")
            self.assertIn("$.remix", [p["path"] for p in failed.exception.details])
            game = service.new_game(ctx, dict(request_id=ids(), mode="daily", seed=2, remix=request,
                                              locks={"combo_id": "rmx_combo_player_high"}))
            self.assertEqual(session(ctx, game["session_id"])["state"]["opening"]["combo_id"], "rmx_combo_player_high")

    def test_remix_character_covers_its_source_world_once(self):
        with app() as ctx:
            request = dict(count=2, character_queries=["夜班塔吊司机"], world_ids=["harbor_night_shift", "snowbound_onsen"])
            game = service.new_game(ctx, dict(request_id="req_shared_world", mode="daily", seed=2, remix=request))
            roles = {n["role"] for n in game["opening"]["npcs"]}
            self.assertIn("夜班塔吊司机", roles)
            self.assertTrue(roles & {t["public_role"] for t in ctx.content().world("snowbound_onsen")["character_templates"]})

    def test_new_game_all_star_remix_and_smart_pacing_toggle(self):
        with app() as ctx:
            ids = Ids()
            opened = service.new_game(
                ctx,
                {
                    "request_id": ids(),
                    "mode": "pressure",
                    "audience": "male",
                    "seed": 19,
                    "remix": {
                        "mode_type": "liminal_mansion",
                        "character_queries": ["秘书", "千金"],
                        "count": 3,
                    },
                    "preferences": {"smart_pacing": True},
                },
            )
            sid = opened["session_id"]
            st = session(ctx, sid)["state"]
            self.assertTrue(st["preferences"].get("smart_pacing"))
            toggled = service.set_preferences(
                ctx,
                {"session_id": sid, "request_id": ids(), "expected_revision": opened["revision"], "smart_pacing": False},
            )
            self.assertIn("智能松紧：关", toggled["receipt"])
            self.assertFalse(toggled["preferences"]["smart_pacing"])

    def test_optional_player_input_and_mid_batch_ordinary_deadline(self):
        with app() as ctx:
            ids = Ids()
            opened = open_game(ctx, ids, mode="pressure", seed=23)
            sid = opened["session_id"]
            st = session(ctx, sid)["state"]
            npc = next(c for c in st["scene"]["present"] if c != "player")

            # Create an ordinary deadline event in 10 minutes
            setup = {
                "action_mode": "continue",
                "operations": [
                    {
                        "op": "event_create",
                        "kind": "deadline",
                        "title": "巡检钟声敲响",
                        "in_minutes": 10,
                        "participants": [npc],
                        "dedupe_key": "patrol.bell",
                    }
                ],
                "content_tags": [],
                "summary": "远处钟楼将近报点。",
                "open_action": "等待钟响",
            }
            r1 = service.commit_turn(ctx, record(sid, ids(), opened["revision"], setup))

            # Ordinary deadline expiring in turn 1 of a 2-turn batch (with player_input omitted!) succeeds
            t_due = {
                "action_mode": "continue",
                "operations": [{"op": "advance_time", "minutes": 15}, {"op": "npc_action", "npc_id": npc, "action": "抬眼看向挂钟"}],
                "content_tags": [],
                "summary": "巡检时限已到。",
                "open_action": "钟声回荡",
            }
            t_follow = {
                "action_mode": "continue",
                "operations": [{"op": "npc_action", "npc_id": npc, "action": "合上值班簿"}],
                "content_tags": [],
                "summary": "合上簿册继续值守。",
                "open_action": "灯光微暗",
            }
            r2 = service.commit_turn(ctx, record(sid, ids(), r1["revision"], t_due, t_follow))
            self.assertEqual(r2["turn"], 4)
            self.assertTrue(r2["turns"][0]["resolved_events"])


if __name__ == "__main__":
    unittest.main()

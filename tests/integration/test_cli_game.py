"""Gameplay through the real entry script, one fresh process per call."""

import json
import os
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
import zlib

import _bootstrap  # noqa: F401
from adult_tension.application.fake_narrator import FakeNarrator, record
from helpers.cli import ENTRY, SKILL_ROOT, clean_env, run_cli
from helpers.domain import state_digest
from helpers.fs import temp_dir

ENV = clean_env(ADULT_TENSION_INCLUDE_DRAFTS="1")


def db_state(data_dir, session_id):
    conn = sqlite3.connect(os.path.join(data_dir, "adult_tension.db"))
    try:
        row = conn.execute("SELECT state, content, revision FROM sessions WHERE session_id=?", (session_id,)).fetchone()
        state = json.loads(zlib.decompress(row[0]))
        # facts are stored as rows, outside the per-turn state blob
        state["facts"] = {fid: json.loads(data) for fid, data in conn.execute("SELECT id, data FROM facts WHERE session_id=? ORDER BY n", (session_id,))}
        return state, json.loads(zlib.decompress(row[1])), row[2]
    finally:
        conn.close()


def counts(data_dir, session_id):
    conn = sqlite3.connect(os.path.join(data_dir, "adult_tension.db"))
    try:
        return (
            conn.execute("SELECT revision, turn FROM sessions WHERE session_id=?", (session_id,)).fetchone(),
            conn.execute("SELECT COUNT(*) FROM turn_log WHERE session_id=?", (session_id,)).fetchone()[0],
            conn.execute("SELECT COUNT(*) FROM idempotency WHERE scope=?", (session_id,)).fetchone()[0],
        )
    finally:
        conn.close()


def new_game(data_dir, seed=5, mode="daily", rid="req_new_000001", **extra):
    payload = dict({"request_id": rid, "mode": mode, "seed": seed}, **extra)
    payload["locks"] = dict({"world_id": "harbor_night_shift"}, **payload.get("locks", {}))
    code, env, _raw = run_cli(["new-game"], data_dir, payload=payload, env=ENV)
    assert code == 0, env
    return env["data"]


def fill_template(value, data):
    """A commit_template filled in mechanically: every placeholder gets a plain
    value and "a|b" its first choice."""
    if isinstance(value, dict):
        return {k: fill_template(v, data) for k, v in value.items()}
    if isinstance(value, list):
        return [fill_template(v, data) for v in value]
    if isinstance(value, str):
        if value.startswith("<上一次返回的 next_request_id"):
            return data["next_request_id"]
        if value.startswith("<上一次返回的 revision"):
            return data["revision"]
        if value.startswith("<小写点分键"):
            return "template.first.detail"
        if value.startswith("<-2..2"):
            return 1
        if value.startswith("<"):
            return "照模板写的一句"
        if "|" in value:
            return value.split("|")[0]
    return value


class ConcurrencyAndCrashTest(unittest.TestCase):
    def test_blocked_save_round_trip_and_cli_retries_across_processes(self):
        from adult_tension.application import transfer

        with temp_dir() as tmp:
            data_dir = os.path.join(tmp, "data")
            state, content, rev = db_state(data_dir, new_game(data_dir)["session_id"])
            boundaries = [
                dict(id="b%d" % i, text=("第%d条" % i + "核对原文。" * 16)[:80], tags=["custom"], created_turn=1)
                for i in range(1, 141)
            ]
            state["safety"] = {"paused": True, "boundaries": boundaries}
            state["counters"]["next"]["boundary"] = len(boundaries) + 1
            doc = transfer.build(state, content, [], {}, "test")

            def call(command, payload, expected=0):
                code, env, raw = run_cli([command], data_dir, payload=payload, env=ENV)
                self.assertEqual(code, expected, env.get("error"))
                self.assertLessEqual(len(raw), 32768)
                out = env["error" if expected else "data"]
                self.assertTrue(out["context_blocked"]["paused"])
                self.assertEqual((out["context_bytes"], out["context_blocked"]["boundary_count"]), (0, 140))
                for key in ("context", "resume", "opening", "commit_template", "preview", "skip_template", "turns"):
                    self.assertNotIn(key, out)
                return out

            request = dict(request_id="req_import_large", data=doc, slot="完整备份")
            imported = call("import-save", request)
            self.assertEqual(call("import-save", request), dict(imported, replayed=True))
            loaded = call("load-slot", dict(request_id="req_load_large", name="完整备份"))
            sid = loaded["session_id"]
            call("get-context", dict(session_id=sid, depth="brief", preview_time={"minutes": 30}))
            before = counts(data_dir, sid)
            commit = FakeNarrator(7).commit(state, content, force_kind="continue")
            denied = call("commit-turn", record(sid, "req_turn_large", rev, commit), 10)
            self.assertEqual(denied["code"], "SAFETY_BLOCK")
            self.assertEqual(counts(data_dir, sid), before)
            offset, seen = 0, []
            while offset is not None:
                page = call("status", dict(session_id=sid, level="boundaries", offset=offset))
                self.assertTrue(page["items"])
                seen.extend(page["items"])
                offset = page["next_offset"]
                if offset is not None:
                    self.assertEqual(offset, len(seen))
            self.assertEqual(seen, boundaries)
            save = dict(request_id="req_backup_large", session_id=sid, expected_revision=rev)
            saved = call("save-slot", save)
            self.assertEqual(saved["slot"]["version"], 2)
            self.assertEqual(call("save-slot", save), dict(saved, replayed=True))
            restored = call("load-slot", dict(request_id="req_reload_large", name="完整备份"))
            self.assertEqual(db_state(data_dir, restored["session_id"])[0]["safety"], state["safety"])

    def test_two_processes_commit_the_same_revision(self):
        with temp_dir() as tmp:
            data_dir = os.path.join(tmp, "data")
            opened = new_game(data_dir)
            sid = opened["session_id"]
            narrator = FakeNarrator(1)
            outcomes = []
            for round_no in range(4):
                state, content, revision = db_state(data_dir, sid)
                results = [None, None]

                def worker(slot):
                    commit = narrator.commit(state, content, force_kind="continue")
                    payload = record(sid, "req_race_%d_%d" % (round_no, slot), revision, commit)
                    results[slot] = run_cli(["commit-turn"], data_dir, payload=payload, env=ENV)

                threads = [threading.Thread(target=worker, args=(slot,)) for slot in (0, 1)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join()
                ok = [r for r in results if r[1]["ok"]]
                failed = [r for r in results if not r[1]["ok"]]
                self.assertEqual(len(ok), 1, results)
                self.assertIn(failed[0][1]["error"]["code"], ("STALE_REVISION", "STORAGE_BUSY"))
                outcomes.append(failed[0][1]["error"]["code"])
                _state, _content, new_revision = db_state(data_dir, sid)
                self.assertEqual(new_revision, revision + 1)

    def test_process_killed_inside_the_write_transaction(self):
        with temp_dir() as tmp:
            data_dir = os.path.join(tmp, "data")
            sid = new_game(data_dir)["session_id"]
            state, content, revision = db_state(data_dir, sid)
            before = counts(data_dir, sid)
            commit = FakeNarrator(2).commit(state, content, force_kind="continue")
            payload = record(sid, "req_killed_0001", revision, commit)
            handle = tempfile.NamedTemporaryFile("wb", suffix=".json", delete=False)
            handle.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
            handle.close()
            try:
                proc = subprocess.run(
                    [sys.executable, ENTRY, "commit-turn", "--json", "--data-dir", data_dir, "--input-file", handle.name],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    stdin=subprocess.DEVNULL,
                    env=clean_env(ADULT_TENSION_INCLUDE_DRAFTS="1", ADULT_TENSION_FAULT="kill_in_commit"),
                    timeout=60,
                )
            finally:
                os.remove(handle.name)
            self.assertEqual(proc.returncode, 137)
            self.assertEqual(proc.stdout, b"")
            self.assertEqual(counts(data_dir, sid), before)
            # the same request now succeeds normally: nothing half-written blocks it
            code, env, _raw = run_cli(["commit-turn"], data_dir, payload=payload, env=ENV)
            self.assertEqual(code, 0, env)
            self.assertFalse(env["data"]["replayed"])
            self.assertEqual(env["data"]["revision"], revision + 1)

    def test_process_dies_after_commit_before_returning_the_receipt(self):
        with temp_dir() as tmp:
            data_dir = os.path.join(tmp, "data")
            sid = new_game(data_dir)["session_id"]
            state, content, revision = db_state(data_dir, sid)
            commit = FakeNarrator(2).commit(state, content, force_kind="continue")
            payload = record(sid, "req_lost_receipt", revision, commit)
            child = """
import json, os, sys
sys.path.insert(0, os.path.join(sys.argv[1], "runtime"))
from adult_tension.application import service
from adult_tension.application.context import Context
ctx = Context(sys.argv[1], sys.argv[2])
service.commit_turn(ctx, json.loads(sys.stdin.buffer.read()))
os._exit(137)
"""
            proc = subprocess.run(
                [sys.executable, "-B", "-c", child, SKILL_ROOT, data_dir],
                input=json.dumps(payload).encode("utf-8"), capture_output=True, env=ENV, timeout=60,
            )
            self.assertEqual(proc.returncode, 137, proc.stderr)
            self.assertEqual(proc.stdout, b"")
            after = counts(data_dir, sid)
            self.assertEqual(after[0], (revision + 1, state["turn"] + 1))
            code, env, _raw = run_cli(["commit-turn"], data_dir, payload=payload, env=ENV)
            self.assertEqual(code, 0, env)
            self.assertTrue(env["data"]["replayed"])
            self.assertEqual(env["data"]["revision"], revision + 1)
            self.assertEqual(counts(data_dir, sid), after)


class EncodingAndInputTest(unittest.TestCase):
    def test_pretty_output_does_not_expand_a_near_limit_context_over_32_kb(self):
        from adult_tension.application import transfer

        with temp_dir() as tmp:
            data_dir = os.path.join(tmp, "data")
            state, content, _ = db_state(data_dir, new_game(data_dir)["session_id"])
            state["safety"]["boundaries"] = [
                dict(id="b%d" % i, text=("第%d条" % i + "原话" * 40)[:80], tags=["custom"], created_turn=1)
                for i in range(1, 105)
            ]
            state["counters"]["next"]["boundary"] = 105
            doc = transfer.build(state, content, [], {}, "test")
            code, imported, _ = run_cli(["import-save"], data_dir, payload=dict(request_id="req_pretty_001", data=doc), env=ENV)
            self.assertEqual(code, 0, imported.get("error"))
            payload = dict(session_id=imported["data"]["session_id"], depth="full")
            code, env, raw = run_cli(["get-context", "--pretty"], data_dir, payload=payload, env=ENV)
            self.assertEqual(code, 0, env.get("error"))
            text = raw.decode("utf-8")
            body = text[text.index("{", text.index('"context"')):]
            actual, end = json.JSONDecoder().raw_decode(body)
            self.assertEqual(actual, imported["data"]["context"])
            self.assertEqual(actual["depth"], "full")
            self.assertEqual(len(actual["safety"]["boundaries"]), 104)
            self.assertLessEqual(len(body[:end].encode("utf-8")), 32768)

    def test_chinese_through_file_and_stdin_under_the_default_code_page(self):
        with temp_dir() as tmp:
            data_dir = os.path.join(tmp, "data")
            player = {"name": "罗秀英", "title": "罗师傅", "gender": "female", "age": 45}
            via_file = new_game(data_dir, player=player)
            self.assertEqual(via_file["context"]["player"]["name"], "罗秀英")
            payload = json.dumps({"request_id": "req_stdin_000001", "mode": "daily", "seed": 6, "player": player}, ensure_ascii=False).encode("utf-8")
            code, env, raw = run_cli(["new-game"], data_dir, stdin_bytes=payload, env=ENV)
            self.assertEqual(code, 0, env)
            self.assertIn("罗秀英".encode("utf-8"), raw)
            self.assertEqual(env["data"]["opening"]["player"]["title"], "罗师傅")
            bom = b"\xef\xbb\xbf" + json.dumps({"session_id": env["data"]["session_id"]}).encode("utf-8")
            code, env2, raw2 = run_cli(["get-context", "--input-file", "-"], data_dir, stdin_bytes=bom, env=ENV)
            self.assertEqual(code, 0, env2)
            self.assertIn("罗秀英".encode("utf-8"), raw2)

    def test_encoding_check_rejects_input_a_terminal_mangled(self):
        with temp_dir() as tmp:
            data_dir = os.path.join(tmp, "data")
            player = {"name": "罗秀英", "title": "罗师傅", "gender": "female", "age": 45}
            good = {"request_id": "req_check_00001", "mode": "daily", "seed": 6, "player": player, "encoding_check": "汉字"}
            code, env, _raw = run_cli(["new-game", "--input-file", "-"], data_dir, stdin_bytes=json.dumps(good, ensure_ascii=False).encode("utf-8"), env=ENV)
            self.assertEqual(code, 0, env)
            self.assertEqual(env["data"]["opening"]["player"]["title"], "罗师傅")
            # What a PowerShell 5.1 pipe makes of it: still valid JSON, every Chinese character a "?".
            mangled = json.dumps(dict(good, request_id="req_check_00002"), ensure_ascii=False)
            mangled = "".join("?" if ord(ch) > 127 else ch for ch in mangled).encode("ascii")
            code, env, _raw = run_cli(["new-game", "--input-file", "-"], data_dir, stdin_bytes=mangled, env=ENV)
            self.assertEqual((code, env["error"]["code"]), (10, "INVALID_INPUT"))
            self.assertEqual([d["path"] for d in env["error"]["details"]], ["$.encoding_check"])
            self.assertIn("--input-file", env["error"]["details"][0]["hint"])
            # Commands without input accept the field alone.
            code, env, _raw = run_cli(["version", "--input-file", "-"], data_dir, stdin_bytes='{"encoding_check": "汉字"}'.encode("utf-8"), env=ENV)
            self.assertEqual(code, 0, env)

    def test_input_no_output_can_carry_still_gets_one_envelope(self):
        # A lone surrogate escape used to crash the process with nothing on stdout,
        # and deep nesting came back as INTERNAL_ERROR.
        with temp_dir() as tmp:
            data_dir = os.path.join(tmp, "data")
            surrogate = b'{"request_id": "req_surr_000001", "mode": "daily", "world_query": "\\ud800"}'
            deep = b'{"request_id": "req_deep_000001", "mode": "daily", "x": ' + b"[" * 50000 + b"]" * 50000 + b"}"
            for body, path in ((surrogate, "$.world_query"), (deep, "$")):
                code, env, _raw = run_cli(["new-game", "--input-file", "-"], data_dir, stdin_bytes=body, env=ENV)
                self.assertEqual((code, env["error"]["code"]), (10, "INVALID_INPUT"), env)
                self.assertEqual(env["error"]["details"][0]["path"][: len(path)], path)

    def test_a_bash_here_document_carries_chinese_in_one_call(self):
        # SKILL.md: in bash the input follows the command as a quoted here-document.
        bash = shutil.which("bash")
        if os.name == "nt":
            # System32/bash.exe can be a WSL launcher without a distribution.
            # Prefer Git's native shell, which can invoke this Windows Python.
            git = shutil.which("git")
            if git:
                git_root = os.path.dirname(os.path.dirname(git))
                bash = shutil.which("bash", path=os.path.join(git_root, "bin")) or bash
        self.assertIsNotNone(bash, "bash is needed for the here-document path")
        with temp_dir() as tmp:
            data_dir = os.path.join(tmp, "data")
            body = json.dumps({"request_id": "req_heredoc_001", "mode": "daily", "seed": 6, "player": {"name": "罗秀英", "title": "罗师傅", "gender": "female", "age": 45}, "encoding_check": "汉字"}, ensure_ascii=False)
            script = "%s %s new-game --json --data-dir %s --input-file - <<'AT_JSON'\n%s\nAT_JSON\n" % (
                shlex.quote(sys.executable.replace("\\", "/")), shlex.quote(ENTRY.replace("\\", "/")), shlex.quote(data_dir.replace("\\", "/")), body)
            proc = subprocess.run([bash, "-c", script], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=ENV, timeout=60)
            self.assertEqual(proc.returncode, 0, (bash, proc.stderr[:300], proc.stdout[:300]))
            env = json.loads(proc.stdout.decode("utf-8"))
            self.assertEqual(env["data"]["context"]["player"]["name"], "罗秀英")
            self.assertEqual(env["data"]["opening"]["player"]["title"], "罗师傅")

    def test_first_game_with_long_player_fields_fits_the_wire_and_keeps_a_usable_template(self):
        for name, title in (("长谷川正宗御前立会人特派", "特派立会大人阁下御前使者"), ("𠀀" * 12, "𠮷" * 12)):
            with self.subTest(name=name):
                self.check_long_opening(dict(name=name, title=title))

    def check_long_opening(self, player):
        locks = dict(world_id="izu_autumn_villa_debt_contract", pressure_id="p_false_ledger_secret_leverage",
                     combo_id="combo_tea_pavilion_marriage_deed_reunion", location_id="villa_first_floor_grand_hearth_parlor",
                     identity_id="pc_expelled_chief_steward_creditor", hook_id="hk_aunt_whisper_approach")
        prefs = dict(pace="slow", explicitness="explicit", inner_view=True, assistant=True,
                     smart_pacing=True, person="third")
        payload = dict(mode="pressure", seed=123457, locks=locks, player=player, preferences=prefs,
                       request_id="first_game_long", encoding_check="汉字")
        with temp_dir() as tmp:
            initial = None
            for replayed in (False, True):
                args = ["new-game"] if not replayed else ["new-game", "--pretty"]
                code, env, raw = run_cli(args, tmp, payload=payload, env=ENV)
                self.assertEqual(code, 0, env.get("error"))
                self.assertLessEqual(len(raw), 32768)
                data = env["data"]
                if initial is None:
                    initial = data
                self.assertEqual(initial["context"], data["context"])
                self.assertEqual(initial["opening"], data["opening"])
                self.assertEqual(initial["commit_template"], data["commit_template"])
                self.assertEqual(data["context_bytes"],
                                 len(json.dumps(data["context"], ensure_ascii=False, separators=(",", ":")).encode("utf-8")))
                self.assertEqual(data["replayed"], replayed)
                self.assertIn("tip", data["opening"])
                self.assertEqual(data["context"]["depth"], "full")
                self.assertEqual(data["context"]["player"]["name"], player["name"])
                self.assertEqual(data["opening"]["player"]["title"], player["title"])
                self.assertEqual(len(data["context"]["plot_hooks"]), 3)
            code, env, _ = run_cli(["get-context"], tmp, payload=dict(session_id=data["session_id"], depth="full"), env=ENV)
            self.assertEqual(code, 0, env.get("error"))
            view = env["data"]["context"]
            for key, value in view.items():
                if key not in ("size_bytes", "name_pool"):
                    self.assertEqual(data["context"][key], value, key)
            for key, names in view["name_pool"].items():
                actual = data["context"]["name_pool"][key]
                self.assertEqual(bool(actual), bool(names))
                self.assertEqual(actual, names[:len(actual)])
            body = fill_template(data["commit_template"], data)
            code, env, _ = run_cli(["commit-turn"], tmp, payload=body, env=ENV)
            self.assertEqual(code, 0, env.get("error"))

    def test_the_commit_template_passes_once_filled_in(self):
        # new-game hands back a commit-turn input to fill in; filled mechanically it must pass,
        # so it can never drift from the operation schemas.
        with temp_dir() as tmp:
            data_dir = os.path.join(tmp, "data")
            opened = new_game(data_dir)
            template = opened["commit_template"]
            self.assertLessEqual(len(json.dumps(template, ensure_ascii=False).encode("utf-8")), 1200)
            self.assertEqual(template["session_id"], opened["session_id"])
            present = [cid for cid in opened["context"]["scene"]["present"] if cid != "player"]
            self.assertEqual(template["turns"][0]["acts_on"], present[:1])
            body = json.dumps(fill_template(template, opened), ensure_ascii=False).encode("utf-8")
            code, env, _raw = run_cli(["commit-turn", "--input-file", "-"], data_dir, stdin_bytes=body, env=ENV)
            self.assertEqual(code, 0, env)
            self.assertEqual([a["op"] for a in env["data"]["turns"][0]["applied"]][:5], ["npc_response", "npc_action", "add_fact", "relationship", "advance_time"])
            self.assertEqual(env["data"]["context"]["last_quotes"], ["照模板写的一句"])  # quotes are plain strings (D83)

    def test_input_errors_have_json_paths(self):
        with temp_dir() as tmp:
            data_dir = os.path.join(tmp, "data")
            sid = new_game(data_dir)["session_id"]
            turn = {
                "action_mode": "continue",
                "player_input": "继续",
                "operations": [{"op": "advance_time", "minutes": 999999}, {"op": "fly"}],
                "content_tags": [],
                "summary": "s",
                "open_action": "o",
                "extra_field": True,
            }
            bad = dict(record(sid, "req_bad_00000001", 1, turn), surprise=1)
            code, env, _raw = run_cli(["commit-turn"], data_dir, payload=bad, env=ENV)
            self.assertEqual(code, 10)
            paths = sorted(d["path"] for d in env["error"]["details"])
            self.assertIn("$.surprise", paths)
            self.assertIn("$.turns[0].extra_field", paths)
            self.assertIn("$.turns[0].operations[0].minutes", paths)
            self.assertIn("$.turns[0].operations[1].op", paths)
            handle = tempfile.NamedTemporaryFile("wb", suffix=".json", delete=False)
            handle.write(b'{"session_id": "s_1", "session_id": "s_2"}')
            handle.close()
            try:
                code, env, _raw = run_cli(["get-context", "--input-file", handle.name], data_dir, env=ENV)
            finally:
                os.remove(handle.name)
            self.assertEqual((code, env["error"]["code"]), (10, "INVALID_INPUT"))
            self.assertEqual(env["error"]["details"][0]["path"], "$.session_id")


class LongRouteTest(unittest.TestCase):
    """20 turns with cold processes; save at turn 10, load, continue; compare routes."""

    def play(self, data_dir, sid, narrator, turns, tag):
        for index in range(turns):
            state, content, revision = db_state(data_dir, sid)
            commit = narrator.commit(state, content)
            payload = record(sid, "req_%s_%04d" % (tag, index), revision, commit)
            code, env, _raw = run_cli(["commit-turn"], data_dir, payload=payload, env=ENV)
            self.assertEqual(code, 0, env)

    def test_save_load_route_matches_uninterrupted_route(self):
        with temp_dir() as tmp:
            straight = os.path.join(tmp, "straight")
            split = os.path.join(tmp, "split")
            a = new_game(straight, seed=99, mode="pressure", rid="req_new_straight")["session_id"]
            self.play(straight, a, FakeNarrator(99), 20, "a")
            b = new_game(split, seed=99, mode="pressure", rid="req_new_split01")["session_id"]
            self.play(split, b, FakeNarrator(99), 10, "b")
            state, _content, revision = db_state(split, b)
            code, env, _raw = run_cli(["save-slot"], split, payload={"session_id": b, "request_id": "req_save_000001", "expected_revision": revision, "name": "中途"}, env=ENV)
            self.assertEqual(code, 0, env)
            code, env, _raw = run_cli(["load-slot"], split, payload={"request_id": "req_load_000001", "name": "中途"}, env=ENV)
            self.assertEqual(code, 0, env)
            c = env["data"]["session_id"]
            self.assertNotEqual(c, b)
            self.play(split, c, FakeNarrator(99), 10, "c")
            final_a = db_state(straight, a)[0]
            final_c = db_state(split, c)[0]
            self.assertEqual(final_a["turn"], 21)
            self.assertEqual(state_digest(final_a), state_digest(final_c))

    def test_same_seed_and_commands_in_separate_processes_give_the_same_state(self):
        with temp_dir() as tmp:
            digests = []
            for name in ("one", "two"):
                data_dir = os.path.join(tmp, name)
                sid = new_game(data_dir, seed=4242, mode="pressure", rid="req_new_%s" % name)["session_id"]
                self.play(data_dir, sid, FakeNarrator(4242), 12, name)
                digests.append(state_digest(db_state(data_dir, sid)[0]))
            self.assertEqual(digests[0], digests[1])


class TimeCommandsTest(unittest.TestCase):
    """undo-turn and get-context's preview through the CLI."""

    def test_preview_then_fast_forward_then_undo(self):
        with temp_dir() as tmp:
            data_dir = os.path.join(tmp, "data")
            opened = new_game(data_dir, seed=11, mode="pressure", rid="req_new_time01")
            sid = opened["session_id"]
            code, env, _raw = run_cli(["get-context"], data_dir, payload={"session_id": sid, "preview_time": {"until": "next_morning"}}, env=ENV)
            self.assertEqual(code, 0, env)
            preview = env["data"]["preview"]
            self.assertTrue(preview["crossed_day"])
            beats = [
                {"op": "offscreen_beat", "npc_id": p["npc_id"], "summary": "在别处过了一夜", "operations": [{"op": "npc_action", "npc_id": p["npc_id"], "action": "睡了一觉"}]}
                for p in preview["required_beats"]
            ]
            state, _content, revision = db_state(data_dir, sid)
            npc = next(c for c in state["scene"]["present"] if c != "player")
            fast = record(sid, "req_fast_00001", revision, {
                "action_mode": "continue",
                "player_input": "快进到第二天早上",
                "operations": [{"op": "advance_time", "until": "next_morning"}] + beats + [{"op": "npc_action", "npc_id": npc, "action": "伸了个懒腰"}],
                "content_tags": [],
                "summary": "一夜过去。",
                "open_action": "天亮了，码头还没开工",
            })
            code, env, _raw = run_cli(["commit-turn"], data_dir, payload=fast, env=ENV)
            self.assertEqual(code, 0, env)
            self.assertEqual(env["data"]["turns"][0]["resolved_events"], preview["resolved_events"])
            self.assertEqual(env["data"]["context"]["depth"], "full")  # a new day
            self.assertTrue(env["data"]["context"]["requests"]["chapter_summary"])
            undo = {"session_id": sid, "request_id": "req_undo_00001", "expected_revision": env["data"]["revision"]}
            code, env, _raw = run_cli(["undo-turn"], data_dir, payload=undo, env=ENV)
            self.assertEqual(code, 0, env)
            self.assertEqual((env["data"]["turn"], env["data"]["receipt"]), (1, "已撤销第 2 回合"))
            code, again, _raw = run_cli(["undo-turn"], data_dir, payload=undo, env=ENV)
            self.assertTrue(again["data"]["replayed"])  # a retried undo does not undo twice
            code, env, _raw = run_cli(["undo-turn"], data_dir, payload=dict(undo, request_id="req_undo_00002", expected_revision=env["data"]["revision"]), env=ENV)
            self.assertEqual((code, env["error"]["code"]), (10, "INVARIANT_VIOLATION"))


    def test_the_fast_forward_template_passes_once_filled_in(self):
        # A preview comes with the commit for that skip: advance_time as previewed, then one
        # offscreen beat per required NPC (D86). Filled in mechanically it must pass.
        with temp_dir() as tmp:
            data_dir = os.path.join(tmp, "data")
            opened = new_game(data_dir, seed=11, mode="pressure", rid="req_new_time02")
            sid = opened["session_id"]
            state, content, revision = db_state(data_dir, sid)
            npc = next(c for c in state["scene"]["present"] if c != "player")
            away = next(loc["id"] for loc in content["world"]["locations"] if loc["id"] != state["scene"]["location_id"])
            leave = record(sid, opened["next_request_id"], revision, {
                "action_mode": "continue",
                "player_input": "继续",
                "operations": [{"op": "exit_scene", "character_id": npc, "to_location_id": away}],
                "content_tags": [],
                "summary": "有人先走了。",
                "open_action": "门还开着",
            })
            code, env, _raw = run_cli(["commit-turn"], data_dir, payload=leave, env=ENV)
            self.assertEqual(code, 0, env)
            left = env["data"]
            code, env, _raw = run_cli(["get-context"], data_dir, payload={"session_id": sid, "preview_time": {"days": 1}}, env=ENV)
            self.assertEqual(code, 0, env)
            preview, template = env["data"]["preview"], env["data"]["skip_template"]
            self.assertNotIn("requests", preview)  # they bind the commit after the skip, not this one
            self.assertNotIn("commit_template", env["data"])  # the ordinary turns keep theirs
            skip = template["turns"][0]
            self.assertEqual(skip["operations"][0], {"op": "advance_time", "days": 1})
            beats = [op for op in skip["operations"] if op["op"] == "offscreen_beat"]
            self.assertTrue(beats)
            self.assertEqual([b["npc_id"] for b in beats], [p["npc_id"] for p in preview["required_beats"]])
            self.assertEqual((skip["action_mode"], skip["acts_on"]), ("continue", []))
            self.assertNotIn("player_authorized", skip)
            self.assertNotIn("chapter_summary", skip)
            body = json.dumps(fill_template(template, left), ensure_ascii=False).encode("utf-8")
            code, env, _raw = run_cli(["commit-turn", "--input-file", "-"], data_dir, stdin_bytes=body, env=ENV)
            self.assertEqual(code, 0, env)
            self.assertEqual(env["data"]["turns"][0]["resolved_events"], preview["resolved_events"])
            self.assertTrue(env["data"]["context"]["requests"]["chapter_summary"])
            code, env, _raw = run_cli(["get-context"], data_dir, payload={"session_id": sid, "depth": "full"}, env=ENV)
            self.assertIn("chapter_summary", env["data"]["commit_template"]["turns"][0])  # asked of the next record


class CustomWorldTest(unittest.TestCase):
    """RUNTIME_PROTOCOL 4.3: a custom world goes in with new-game; problems come back with paths."""

    def test_open_a_custom_world_and_fix_it_after_a_content_error(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "content-src", "examples", "custom_world.json")
        with open(path, encoding="utf-8") as handle:
            world = json.load(handle)
        broken = json.loads(json.dumps(world))
        broken["character_templates"][1]["age_range"] = [17, 30]
        broken["locations"][0]["exits"] = ["attic"]
        with temp_dir() as tmp:
            data_dir = os.path.join(tmp, "data")
            payload = {"request_id": "req_custom_000001", "mode": "daily", "seed": 12, "custom_world": broken}
            code, env, _raw = run_cli(["new-game"], data_dir, payload=payload, env=clean_env())
            self.assertEqual((code, env["error"]["code"]), (10, "CONTENT_ERROR"))
            found = {d["path"] for d in env["error"]["details"]}
            self.assertTrue({"$.custom_world.character_templates[1].age_range", "$.custom_world.locations[0].exits[0]"} <= found, found)
            # The model fixes the draft and sends it again, with a new request id.
            payload = dict(payload, request_id="req_custom_000002", custom_world=world)
            code, env, _raw = run_cli(["new-game"], data_dir, payload=payload, env=clean_env())
            self.assertEqual(code, 0, env)
            state, content, _revision = db_state(data_dir, env["data"]["session_id"])
            self.assertEqual((state["world_id"], content["world"]["custom"]), ("custom_guesthouse", True))
            code, env, _raw = run_cli(["list-worlds"], data_dir, env=clean_env())
            self.assertNotIn("custom_guesthouse", {w["id"] for w in env["data"]["worlds"]})


if __name__ == "__main__":
    unittest.main()

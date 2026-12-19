"""Saves, sessions, export and import (ACCEPTANCE.md 2 "存档"; RUNTIME_PROTOCOL 9)."""

import base64
import io
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
import zlib

import _bootstrap  # noqa: F401
from adult_tension import STATE_SCHEMA_VERSION
from adult_tension.adapters import cli
from adult_tension.application import service, transfer
from adult_tension.application.context import Context
from adult_tension.domain import state as SS
from adult_tension.errors import AppError
from adult_tension.persistence import repo
from helpers.cli import REPO_ROOT, SKILL_ROOT, clean_env
from helpers.service import Ids, app, open_game, session

V1_FIXTURE = os.path.join(REPO_ROOT, "tests", "fixtures", "db_v1", "adult_tension.db")


def act(npc, text="看了一眼"):
    return {"op": "npc_action", "npc_id": npc, "action": text}


class Game:
    """A game played through the application layer."""

    def __init__(self, ctx, ids, mode="pressure", seed=11):
        self.ctx = ctx
        self.ids = ids
        self.sid = open_game(ctx, ids, mode=mode, seed=seed)["session_id"]

    def state(self, sid=None):
        return session(self.ctx, sid or self.sid)["state"]

    def npc(self):
        state = self.state()
        return sorted(c for c in state["scene"]["present"] if c != "player" and state["characters"][c]["tier"] == "major")[0]

    def write(self, func, extra, sid=None):
        state = self.state(sid)
        return func(self.ctx, dict(extra, session_id=state["session_id"], request_id=self.ids(), expected_revision=state["revision"]))

    def turn(self, ops, sid=None, mode="continue", **extra):
        body = {"action_mode": mode, "player_input": "……", "operations": ops, "content_tags": [], "summary": "测试回合", "open_action": "场面停住"}
        body.update(extra)
        return self.write(service.commit_turn, {"turns": [body]}, sid)

    def save(self, name=None, **extra):
        body = dict(extra)
        if name is not None:
            body["name"] = name
        return self.write(service.save_slot, body)


def counts(ctx):
    conn = ctx.db()
    return {t: conn.execute("SELECT COUNT(*) FROM %s" % t).fetchone()[0] for t in ("sessions", "slots", "facts", "slot_facts", "archive", "slot_archive", "turn_log")}


class SaveLoadRestoreTest(unittest.TestCase):
    def test_session_and_slot_writes_require_full_sync_and_preserve_stronger_settings(self):
        with app() as ctx:
            game = Game(ctx, Ids())
            conn = ctx.db()
            levels = []

            def observe():
                levels.append(conn.execute("PRAGMA main.synchronous").fetchone()[0])

            # Observe the real connection inside the transaction carrying the
            # receipt, before any settings are restored for the next command.
            conn.create_function("observe_sync", 0, observe)
            conn.execute("CREATE TEMP TRIGGER receipt_sync BEFORE INSERT ON main.idempotency BEGIN SELECT observe_sync(); END")
            game.save()
            game.save()
            game.save("另存", save_as=True)
            game.turn([act(game.npc())])
            game.write(service.undo_turn, {})
            game.write(service.set_boundary, {"action": "add", "text": "不写雨夜"})
            game.write(service.set_safety, {"paused": True})
            game.write(service.set_preferences, {"inner_view": True})
            path = service.export_save(ctx, {"session_id": game.sid})["path"]
            service.import_save(ctx, {"request_id": game.ids(), "path": path, "slot": "导入"})
            service.import_save(ctx, {"request_id": game.ids(), "path": path})
            self.assertEqual(levels, [2, 2, 2, 2, 2, 2, 2, 2, 2, 1])
            self.assertEqual(conn.execute("PRAGMA synchronous").fetchone(), (1,))
            conn.execute("PRAGMA synchronous=EXTRA")
            game.save()
            self.assertEqual(levels[-1], 3)
            self.assertEqual(conn.execute("PRAGMA synchronous").fetchone(), (3,))

    def test_refused_turn_sync_and_busy_replay_never_advance_twice(self):
        with app() as ctx:
            game = Game(ctx, Ids())
            conn = ctx.db()
            conn.execute("PRAGMA busy_timeout=20")
            before = game.state()
            turn = dict(action_mode="continue", player_input="……", operations=[act(game.npc())],
                        content_tags=[], summary="看了一眼", open_action="场面停住")
            req = dict(session_id=game.sid, request_id=game.ids(), expected_revision=before["revision"], turns=[turn])

            def ignore_sync(action, name, value, schema, source):
                if action == sqlite3.SQLITE_PRAGMA and name == "synchronous" and value:
                    return sqlite3.SQLITE_IGNORE
                return sqlite3.SQLITE_OK

            conn.set_authorizer(ignore_sync)
            try:
                with self.assertRaises(AppError) as caught:
                    service.commit_turn(ctx, req)
            finally:
                conn.set_authorizer(lambda *_: sqlite3.SQLITE_OK)
            self.assertEqual(caught.exception.code, "DATA_DIR_UNAVAILABLE")
            self.assertEqual(game.state(), before)
            self.assertIsNone(repo.idem_get(conn, game.sid, req["request_id"]))
            self.assertEqual(conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone(), (0, 0, 0))
            reader = sqlite3.connect(os.path.join(ctx.data_dir, "adult_tension.db"), isolation_level=None)
            try:
                reader.execute("BEGIN")
                reader.execute("SELECT COUNT(*) FROM sessions").fetchone()
                done = service.commit_turn(ctx, req)
                with self.assertRaises(AppError) as caught:
                    service.commit_turn(ctx, req)
                self.assertEqual(caught.exception.code, "STORAGE_BUSY")
                self.assertFalse(conn.in_transaction)
                self.assertEqual(conn.execute("PRAGMA synchronous").fetchone(), (1,))
            finally:
                reader.close()
            ctx.close()
            self.assertEqual(service.commit_turn(ctx, req), dict(done, replayed=True))
            self.assertEqual(game.state()["turn"], before["turn"] + 1)
            self.assertEqual(game.state()["revision"], before["revision"] + 1)

    def test_refused_full_sync_preserves_the_old_slot_and_allows_retry(self):
        with app() as ctx:
            game = Game(ctx, Ids())
            game.save("旧档")
            game.turn([act(game.npc())])
            conn = ctx.db()
            payload = dict(session_id=game.sid, expected_revision=game.state()["revision"], request_id=game.ids())

            def ignore_change(action, name, value, schema, source):
                if action == sqlite3.SQLITE_PRAGMA and name == "synchronous" and value:
                    return sqlite3.SQLITE_IGNORE
                return sqlite3.SQLITE_OK

            conn.set_authorizer(ignore_change)
            try:
                with self.assertRaises(AppError) as caught:
                    service.save_slot(ctx, payload)
            finally:
                conn.set_authorizer(lambda *_: sqlite3.SQLITE_OK)  # None requires Python 3.11+
            self.assertEqual(caught.exception.code, "DATA_DIR_UNAVAILABLE")
            self.assertFalse(conn.in_transaction)
            self.assertEqual(repo.get_slot(conn, "旧档")["turn"], 1)
            self.assertIsNone(repo.idem_get(conn, game.sid, payload["request_id"]))
            result = service.save_slot(ctx, payload)
            self.assertFalse(result["replayed"])
            self.assertEqual(result["slot"]["version"], 2)
            self.assertEqual(result["turn"], 2)

    def test_replayed_save_waits_for_a_complete_checkpoint_without_resaving(self):
        with app() as ctx:
            game = Game(ctx, Ids())
            conn = ctx.db()
            conn.execute("PRAGMA busy_timeout=20")
            self.assertEqual(conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone(), (0, 0, 0))
            reader = sqlite3.connect(os.path.join(ctx.data_dir, "adult_tension.db"), isolation_level=None)
            try:
                reader.execute("BEGIN")
                self.assertEqual(reader.execute("SELECT COUNT(*) FROM slots").fetchone(), (0,))
                payload = dict(session_id=game.sid, expected_revision=1, request_id=game.ids(), name="夜班")
                saved = service.save_slot(ctx, payload)
                game.turn([act(game.npc())])
                with self.assertRaises(AppError) as caught:
                    service.save_slot(ctx, payload)
                self.assertEqual(caught.exception.code, "STORAGE_BUSY")
                self.assertFalse(conn.in_transaction)
                self.assertEqual(conn.execute("PRAGMA synchronous").fetchone(), (1,))
            finally:
                reader.close()
            self.assertEqual(service.save_slot(ctx, payload), dict(saved, replayed=True))
            self.assertEqual(repo.get_slot(conn, "夜班")["version"], 1)
            self.assertEqual(game.state()["turn"], 2)
            self.assertEqual(conn.execute("PRAGMA synchronous").fetchone(), (1,))

    def test_load_restores_everything_as_saved_in_a_new_session(self):
        with app() as ctx:
            game = Game(ctx, Ids())
            npc = game.npc()
            game.turn([
                {"op": "npc_action", "npc_id": npc, "action": "主动递过来一支烟", "significant": True, "kind": "approach"},
                {"op": "event_create", "kind": "promise", "title": "明早再谈", "participants": [npc], "in_minutes": 600, "dedupe_key": "t.talk"},
                {"op": "npc_state", "npc_id": npc, "add_conditions": [{"kind": "busy", "text": "手上有活", "minutes": 120}]},
            ])
            game.write(service.set_boundary, {"action": "add", "text": "不要写到血", "tags": ["bodily_harm"]})
            game.write(service.set_safety, {"paused": True})
            game.write(service.set_preferences, {"inner_view": True, "person": "third", "voice": {"npc_id": npc, "voice": "inner"}})
            saved = game.save("全都记着")
            original = game.state()
            before_slot = repo.get_slot(ctx.db(), "全都记着")
            loaded = service.load_slot(ctx, {"request_id": game.ids(), "name": "全都记着"})
            self.assertNotEqual(loaded["session_id"], game.sid)
            copy = game.state(loaded["session_id"])
            self.assertEqual(SS.digest(copy), SS.digest(original))
            for key in ("safety", "events", "preferences", "memory", "facts", "relationships"):
                self.assertEqual(copy[key], original[key], key)
            self.assertEqual(copy["counters"]["major_action_turn"], original["counters"]["major_action_turn"])
            self.assertEqual(copy["characters"][npc]["status"], original["characters"][npc]["status"])
            self.assertEqual(copy["undo_floor"], copy["turn"])
            self.assertEqual(copy["preferences"]["voice"][npc]["voice"], "inner")
            self.assertEqual(copy["counters"]["major_action_turn"], {npc: 2})
            self.assertEqual([b["text"] for b in copy["safety"]["boundaries"]], ["不要写到血"])
            self.assertEqual(loaded["resume"]["open_action"], "场面停住")
            self.assertTrue(loaded["context"]["safety"]["paused"])
            # playing on the copy leaves the slot as it was
            game.turn([act(npc)], sid=loaded["session_id"])
            game.turn([act(npc, "又看了一眼")], sid=loaded["session_id"])
            after_slot = repo.get_slot(ctx.db(), "全都记着")
            self.assertEqual({k: after_slot[k] for k in ("revision", "turn", "version", "saved_at")}, {k: before_slot[k] for k in ("revision", "turn", "version", "saved_at")})
            self.assertEqual(repo.slot_facts(ctx.db(), "全都记着"), original["facts"])
            self.assertEqual(saved["slot"]["turn"], original["turn"])

    def test_a_slot_carries_the_archive_and_facts_as_rows(self):
        with app() as ctx:
            game = Game(ctx, Ids(), mode="daily")
            npc = game.npc()
            game.turn([{"op": "advance_time", "until": "next_morning"}, act(npc)])
            game.turn([act(npc), {"op": "add_fact", "key": "t.note", "text": "记下的事", "known_by": ["player"], "visibility": "private", "origin": "observed"}], chapter_summary="第一夜。")
            conn = ctx.db()
            archived = repo.count_archive(conn, game.sid)
            self.assertGreater(archived, 0)
            game.save("带归档")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM slot_archive WHERE slot=?", ("带归档",)).fetchone()[0], archived)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM slot_facts WHERE slot=?", ("带归档",)).fetchone()[0], repo.count_facts(conn, game.sid))
            loaded = service.load_slot(ctx, {"request_id": game.ids(), "name": "带归档"})
            self.assertEqual(repo.count_archive(conn, loaded["session_id"]), archived)
            self.assertEqual(repo.archive_items(conn, loaded["session_id"]), repo.archive_items(conn, game.sid))

    def test_overwrite_follows_reveals_undo_and_a_different_session(self):
        with app() as ctx:
            ids = Ids()
            game = Game(ctx, ids)
            npc = game.npc()
            note = {"op": "add_fact", "key": "t.note", "text": "第一张票", "known_by": [npc], "visibility": "private", "origin": "observed"}
            game.turn([act(npc), note])
            fid = next(fid for fid, f in game.state()["facts"].items() if f["key"] == note["key"])

            def check_slot(source, version):
                saved = source.save("车票", overwrite=True)
                self.assertEqual(saved["slot"]["version"], version)
                loaded = service.load_slot(ctx, {"request_id": ids(), "name": "车票"})["session_id"]
                self.assertEqual(SS.digest(source.state(loaded)), SS.digest(source.state()))
                self.assertEqual(repo.archive_items(ctx.db(), loaded), repo.archive_items(ctx.db(), source.sid))
                self.assertEqual(repo.slot_facts(ctx.db(), "车票"), source.state()["facts"])
                return loaded

            check_slot(game, 1)
            game.turn([act(npc), {"op": "reveal_fact", "fact_id": fid, "from": npc, "to": ["player"]},
                       dict(note, key="t.extra", text="退票凭证")])
            revealed = check_slot(game, 2)
            game.write(service.undo_turn, {})
            original = check_slot(game, 3)
            for sid, visible in ((revealed, True), (original, False)):
                facts = repo.load_session(ctx.db(), sid)["state"]["facts"]
                self.assertEqual(fid in {f["id"] for f in facts.known_to("player")}, visible)
                self.assertEqual(bool(facts.by_key("t.extra")), visible)
            other = Game(ctx, ids)
            other.turn([act(other.npc()), dict(note, known_by=["player"], text="另一张票")])
            self.assertEqual(other.state()["facts"][fid]["text"], "另一张票")
            check_slot(other, 4)
            self.assertEqual(game.state(revealed)["facts"][fid]["text"], "第一张票")

    def test_torn_wal_recovers_the_last_complete_turn_and_slot(self):
        from pathlib import Path

        with app() as ctx:
            game = Game(ctx, Ids(), mode="daily")
            npc = game.npc()
            game.turn([{"op": "advance_time", "until": "next_morning"}, act(npc)])
            game.save("夜班")
            old = game.state()
            old_archive = repo.archive_items(ctx.db(), game.sid)
            self.assertEqual(ctx.db().execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone(), (0, 0, 0))
            main = Path(ctx.data_dir, "adult_tension.db").read_bytes()
            game.turn([act(npc), {"op": "add_fact", "key": "t.ticket", "text": "一张票", "known_by": ["player"],
                                   "visibility": "private", "origin": "observed"}], chapter_summary="第一夜。")
            new = game.state()
            new_archive = repo.archive_items(ctx.db(), game.sid)
            self.assertNotEqual(old_archive, new_archive)
            payload = dict(session_id=game.sid, expected_revision=new["revision"], request_id=game.ids(), name="夜班")
            saved = service.save_slot(ctx, payload)
            wal = Path(ctx.data_dir, "adult_tension.db-wal").read_bytes()
            self.assertGreater(len(wal), 32)
            damaged = wal[:-1] + bytes([wal[-1] ^ 1])
            # The first transaction advances the game. The second replaces
            # the slot. Rebuild the WAL index from scratch in each copy.
            for label, tail, complete in (("short", wal[:-1], False), ("checksum", damaged, False), ("full", wal, True)):
                with self.subTest(label=label), app() as copy:
                    Path(copy.data_dir, "adult_tension.db").write_bytes(main)
                    Path(copy.data_dir, "adult_tension.db-wal").write_bytes(tail)
                    conn = copy.db()
                    self.assertEqual(conn.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
                    self.assertEqual(session(copy, game.sid)["state"], new)
                    self.assertEqual(repo.get_slot(conn, "夜班")["version"], 2 if complete else 1)
                    self.assertEqual(repo.slot_facts(conn, "夜班"), (new if complete else old)["facts"])
                    self.assertEqual(repo.slot_archive(conn, "夜班"), new_archive if complete else old_archive)
                    retry = service.save_slot(copy, payload)
                    self.assertEqual(retry["replayed"], complete)
                    self.assertEqual(retry["slot"]["version"], saved["slot"]["version"])
                    loaded = service.load_slot(copy, {"name": "夜班", "request_id": game.ids()})
                    self.assertEqual(SS.digest(session(copy, loaded["session_id"])["state"]), SS.digest(new))
                    self.assertEqual(repo.archive_items(conn, loaded["session_id"]), new_archive)

    def test_delete_slot_needs_confirmation(self):
        with app() as ctx:
            game = Game(ctx, Ids(), mode="daily")
            game.save("要删的")
            with self.assertRaises(AppError) as caught:
                game.write(service.delete_slot, {"name": "要删的"})
            self.assertEqual(caught.exception.details[0]["path"], "$.confirm")
            done = game.write(service.delete_slot, {"name": "要删的", "confirm": True})
            self.assertEqual(done["receipt"], "已删除「要删的」")
            self.assertEqual(service.list_slots(ctx, {})["slots"], [])
            self.assertEqual(counts(ctx)["slot_facts"], 0)
            self.assertIsNone(session(ctx, game.sid)["current_slot"])
            with self.assertRaises(AppError) as caught:
                game.write(service.delete_slot, {"name": "要删的", "confirm": True})
            self.assertEqual(caught.exception.code, "NOT_FOUND")


class SessionListTest(unittest.TestCase):
    def test_most_recent_first_with_what_resuming_needs(self):
        with app() as ctx:
            ids = Ids()
            first = Game(ctx, ids, mode="daily", seed=1)
            second = Game(ctx, ids, mode="pressure", seed=2)
            first.turn([act(first.npc())])
            first.write(service.set_safety, {"paused": True})
            listed = service.list_sessions(ctx, {})["sessions"]
            self.assertEqual([s["session_id"] for s in listed], [first.sid, second.sid])
            top = listed[0]
            self.assertEqual((top["turn"], top["paused"], top["open_action"], top["last_summary"]), (2, True, "场面停住", "测试回合"))
            self.assertTrue(top["clock_label"].startswith("第"))
            self.assertEqual(top["turns_since_save"], 1)
            self.assertEqual(service.list_sessions(ctx, {"limit": 1})["sessions"][0]["session_id"], first.sid)


class ExportImportTest(unittest.TestCase):
    def setUp(self):
        self._app = app()
        self.ctx = self._app.__enter__()
        self.game = Game(self.ctx, Ids())
        npc = self.game.npc()
        self.game.turn([act(npc), {"op": "add_fact", "key": "t.secret", "text": "一件事", "known_by": [npc], "visibility": "private", "origin": "observed"}])
        self.tmp = tempfile.mkdtemp(prefix="at-export-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)
        self._app.__exit__(None, None, None)

    def export(self, **payload):
        return service.export_save(self.ctx, dict({"session_id": self.game.sid}, **payload))

    def importing(self, **payload):
        return service.import_save(self.ctx, dict({"request_id": self.game.ids()}, **payload))

    def rejected(self, code, **payload):
        before = counts(self.ctx)
        with self.assertRaises(AppError) as caught:
            self.importing(**payload)
        self.assertEqual(caught.exception.code, code, caught.exception.details[:3])
        self.assertEqual(counts(self.ctx), before)
        return caught.exception

    def test_export_then_import_is_the_same_game_in_a_new_session(self):
        out = self.export()
        self.assertTrue(out["path"].startswith(os.path.join(self.ctx.data_dir, "exports")))
        with open(out["path"], encoding="utf-8") as handle:
            doc = json.load(handle)
        self.assertEqual((doc["format"], doc["schema_version"], doc["checksum"]), ("adult-tension-save", STATE_SCHEMA_VERSION, out["checksum"]))
        done = self.importing(path=out["path"], slot="导入的")
        self.assertNotEqual(done["session_id"], self.game.sid)
        self.assertEqual(done["receipt"], "已导入「港口夜班」·第 2 回合")
        original, copy = self.game.state(), self.game.state(done["session_id"])
        self.assertEqual(SS.digest(copy), SS.digest(original))
        self.assertEqual(copy["undo_floor"], copy["turn"])
        self.assertEqual(done["slot"], {"name": "导入的", "version": 1})
        self.game.turn([act(self.game.npc())], sid=done["session_id"])  # playable
        again = self.importing(data=doc)  # pasted JSON works the same
        self.assertEqual(SS.digest(self.game.state(again["session_id"])), SS.digest(original))

    def test_invalid_import_does_not_initialize_or_migrate_a_database(self):
        from pathlib import Path

        for legacy in (False, True):
            with self.subTest(legacy=legacy), app() as ctx:
                directory = Path(ctx.data_dir)
                if legacy:
                    shutil.copyfile(V1_FIXTURE, directory / "adult_tension.db")
                before = {p.name: p.read_bytes() for p in directory.iterdir()}
                with self.assertRaises(AppError) as caught:
                    service.import_save(ctx, dict(path=str(directory / "missing.json"), request_id="req_no_source"))
                self.assertEqual(caught.exception.code, "INVALID_INPUT")
                ctx.close()
                self.assertEqual(sorted(p.name for p in directory.iterdir()), sorted(before))
                self.assertEqual({p.name: p.read_bytes() for p in directory.iterdir()}, before)

    def test_import_retry_survives_a_moved_source_without_recreating_the_slot(self):
        path = self.export()["path"]
        plain = dict(request_id=self.game.ids(), path=path)
        slotted = dict(request_id=self.game.ids(), path=path, slot="找回回执")
        receipts = [service.import_save(self.ctx, req) for req in (plain, slotted)]
        os.rename(path, os.path.join(self.tmp, "已归档.json"))
        self.ctx.close()
        before = list(self.ctx.db().iterdump())
        for req, result in zip((plain, slotted), receipts):
            with self.subTest(slot=req.get("slot")):
                self.ctx.close()
                self.assertEqual(service.import_save(self.ctx, req), dict(result, replayed=True))
                with self.assertRaises(AppError) as conflict:
                    service.import_save(self.ctx, dict(req, slot="改名"))
                self.assertEqual(conflict.exception.code, "IDEMPOTENCY_CONFLICT")
        self.rejected("INVALID_INPUT", path=path)
        self.assertEqual(list(self.ctx.db().iterdump()), before)

    def test_a_slot_can_be_exported(self):
        self.game.save("出口")
        out = service.export_save(self.ctx, {"slot": "出口"})
        with open(out["path"], encoding="utf-8") as handle:
            doc = json.load(handle)
        self.assertEqual(doc["source"]["kind"], "slot")
        self.assertEqual(transfer.checksum(doc), doc["checksum"])
        self.assertEqual(len(doc["session"]["state"]["facts"]), repo.count_facts(self.ctx.db(), self.game.sid))

    def test_export_and_views_do_not_mix_revisions_during_a_concurrent_commit(self):
        # Pause at the first lazy fact query, after the header was read.
        # A second real WAL connection can finish writing during that pause.
        from contextlib import closing

        with closing(Context(SKILL_ROOT, self.ctx.data_dir, clean_env())) as reader:
            self._check_concurrent_reads(reader)

    def _check_concurrent_reads(self, reader):
        conn = reader.db()
        npc = self.game.npc()
        for kind in ("session", "slot", "full", "brief", "status"):
            with self.subTest(kind=kind):
                if kind == "slot":
                    self.game.save("交错写入")
                before = self.game.state()
                marker = "下一回合的线索" + kind
                changed = []

                def on_read(sql):
                    table = "slot_facts" if kind == "slot" else "facts"
                    if changed or " FROM %s " % table not in sql:
                        return
                    changed.append("started")
                    self.game.turn([act(npc), dict(op="add_fact", key="test." + kind, text=marker,
                                                  known_by=["player", npc], visibility="private", origin="observed")])
                    if kind == "slot":
                        self.game.save()
                    changed.append("committed")

                conn.set_trace_callback(on_read)
                try:
                    request = {"session_id": self.game.sid}
                    if kind in ("session", "slot"):
                        out = service.export_save(reader, {"slot": "交错写入"} if kind == "slot" else request)
                        with open(out["path"], encoding="utf-8") as handle:
                            doc = json.load(handle)
                        self.assertEqual(doc["session"]["state"]["facts"].keys(), before["facts"].keys())
                        self.assertEqual(transfer.check(doc)[0], before)
                    else:
                        out = (service.status(reader, dict(request, level="debug")) if kind == "status"
                               else service.get_context(reader, dict(request, depth=kind)))
                        self.assertEqual(out["revision"], before["revision"])
                        self.assertNotIn(marker, json.dumps(out, ensure_ascii=False))
                finally:
                    conn.set_trace_callback(None)
                self.assertEqual(changed, ["started", "committed"])
                self.assertFalse(conn.in_transaction)
                fresh = service.get_context(reader, {"session_id": self.game.sid, "depth": "full"})
                self.assertEqual(fresh["revision"], before["revision"] + 1)
                self.assertIn(marker, json.dumps(fresh, ensure_ascii=False))
        with self.assertRaises(AppError):
            service.export_save(reader, {"slot": "没有这个槽"})
        self.assertFalse(conn.in_transaction)

    def test_tampered_truncated_incomplete_and_newer_files_are_refused(self):
        out = self.export()
        with open(out["path"], "rb") as handle:
            raw = handle.read()
        doc = json.loads(raw.decode("utf-8"))
        tampered = os.path.join(self.tmp, "tampered.json")
        title = doc["session"]["content"]["world"]["title"]
        changed = raw.replace(title.encode("utf-8"), (title[:-1] + "改").encode("utf-8"), 1)
        self.assertNotEqual(changed, raw)
        with open(tampered, "wb") as handle:
            handle.write(changed)
        err = self.rejected("INVALID_INPUT", path=tampered)
        self.assertEqual(err.details[0]["path"], "$.checksum")
        truncated = os.path.join(self.tmp, "truncated.json")
        with open(truncated, "wb") as handle:
            handle.write(raw[: len(raw) // 2])
        self.rejected("INVALID_INPUT", path=truncated)
        # a missing field, with a checksum recomputed to match: the full check finds it
        missing = json.loads(json.dumps(doc))
        del missing["session"]["state"]["clock"]
        missing["checksum"] = transfer.checksum(missing)
        err = self.rejected("INVALID_INPUT", data=missing)
        self.assertIn("$.session.state.clock", [d["path"] for d in err.details])
        underage = json.loads(json.dumps(doc))
        npc = next(c for c in underage["session"]["state"]["characters"] if c != "player")
        underage["session"]["state"]["characters"][npc]["age"] = 16
        underage["checksum"] = transfer.checksum(underage)
        self.rejected("SAFETY_BLOCK", data=underage)
        newer = json.loads(json.dumps(doc))
        newer["schema_version"] = STATE_SCHEMA_VERSION + 1
        newer["checksum"] = transfer.checksum(newer)
        err = self.rejected("UNSUPPORTED_VERSION", data=newer)
        self.assertIn("升级 Skill", err.details[0]["hint"])
        unknown = json.loads(json.dumps(doc))
        unknown["session"]["state"]["characters"][npc]["secret_flag"] = True
        unknown["checksum"] = transfer.checksum(unknown)
        err = self.rejected("INVALID_INPUT", data=unknown)
        self.assertIn("$.session.state.characters.%s.secret_flag" % npc, [d["path"] for d in err.details])
        broken_world = json.loads(json.dumps(doc))
        broken_world["session"]["content"]["world"]["locations"] = broken_world["session"]["content"]["world"]["locations"][:1]
        broken_world["checksum"] = transfer.checksum(broken_world)
        self.rejected("CONTENT_ERROR", data=broken_world)
        self.rejected("INVALID_INPUT", path=os.path.join(self.tmp, "nope.json"))

    def test_import_validates_milestones_before_writing_or_forking(self):
        self.game.turn([{"op": "leverage_set", "holder": self.game.npc(), "subject": "player",
                         "basis_text": "周五的车票", "origin": "订票记录"}])
        with open(self.export()["path"], encoding="utf-8") as handle:
            doc = json.load(handle)
        archive = doc["session"]["archive"]
        idx = next(i for i, item in enumerate(archive) if item["kind"] == "milestone")
        payload = archive[idx]["payload"]
        path = "$.session.archive[%d].payload." % idx
        snapshot = repo.unpack(base64.b64decode(payload["state_zlib"]))
        for field, value, suffix in (
            ("title", None, "title"),
            ("turn", payload["turn"] + 1, "turn"),
            ("kinds", [{}], "kinds[0]"),
            ("state_zlib", None, "state_zlib"),
            ("state_zlib", payload["state_zlib"][:-8], "state_zlib"),
            ("state_zlib", "无效内容", "state_zlib"),
            ("state_zlib", base64.b64encode(repo.pack(dict(snapshot, world_id="other"))).decode("ascii"), "state_zlib.world_id"),
            ("state_zlib", base64.b64encode(repo.pack(dict(snapshot, seed=snapshot["seed"] + 1))).decode("ascii"), "state_zlib.seed"),
            ("state_zlib", base64.b64encode(repo.pack(dict(snapshot, player_id=[]))).decode("ascii"), "state_zlib.player_id"),
            ("state_zlib", base64.b64encode(repo.pack(dict(snapshot, pressure={"title": "缺少记录"}))).decode("ascii"), "state_zlib.pressure.id"),
        ):
            with self.subTest(field=field, suffix=suffix):
                bad = json.loads(json.dumps(doc))
                node = bad["session"]["archive"][idx]["payload"]
                if value is None:
                    del node[field]
                else:
                    node[field] = value
                bad["checksum"] = transfer.checksum(bad)
                err = self.rejected("INVALID_INPUT", data=bad, slot="受检" + self.game.ids())
                self.assertIn(path + suffix, [d["path"] for d in err.details])
        bad = json.loads(json.dumps(doc))
        records = bad["session"]["archive"]
        records.append(dict(records[idx], payload=dict(payload, id="another")))
        bad["checksum"] = transfer.checksum(bad)
        err = self.rejected("INVALID_INPUT", data=bad)
        self.assertIn("$.session.archive[%d].turn" % (len(records) - 1), [d["path"] for d in err.details])
        # Older entries may omit the duplicated turn and the optional kinds.
        del payload["turn"], payload["kinds"]
        doc["checksum"] = transfer.checksum(doc)
        loaded = self.importing(data=doc)
        branch = service.timeline(self.ctx, {"session_id": loaded["session_id"], "action": "fork",
                                             "request_id": self.game.ids(), "milestone_id": payload["id"]})
        self.assertEqual(branch["turn"], snapshot["turn"])
        self.game.turn([act(self.game.npc())], sid=branch["session_id"])

    def test_legacy_milestone_recovers_missing_counter_without_treating_titles_as_tags(self):
        npc = self.game.npc()
        self.game.turn([{"op": "leverage_set", "holder": npc, "subject": "player",
                         "basis_text": "周五的车票", "origin": "订票记录"}])
        with open(self.export()["path"], encoding="utf-8") as handle:
            doc = json.load(handle)
        payload = next(row["payload"] for row in doc["session"]["archive"] if row["kind"] == "milestone")
        payload.pop("turn")
        doc["session"]["state"]["counters"].pop("intimate_seen", None)
        tag = "intimate:" + npc
        for title, tags, expected in (("intimate:decoy", ["leverage"], []), ("车票", ["leverage", tag], [tag])):
            with self.subTest(tags=tags):
                payload["title"] = title
                payload["kinds"] = tags
                doc["checksum"] = transfer.checksum(doc)
                sid = self.importing(data=doc)["session_id"]
                self.game.turn([act(npc)], sid=sid)
                self.assertEqual(self.game.state(sid)["counters"].get("intimate_seen", []), expected)
                self.assertEqual(repo.list_milestones(self.ctx.db(), sid)[0]["title"], title)

    def test_broken_pressure_and_invalid_identifiers_are_rejected_before_play(self):
        with open(self.export()["path"], encoding="utf-8") as handle:
            doc = json.load(handle)
        state = doc["session"]["state"]
        del state["pressure"]["id"]
        state["counters"]["pressure_arc"].update(used_ids=None, act="二", relayed_turn=[])
        state["player_id"] = {}
        state["revision"] = 2**64
        fact = next(iter(state["facts"].values()))
        fact["turn"] = 2**64
        doc["checksum"] = transfer.checksum(doc)
        err = self.rejected("INVALID_INPUT", data=doc, slot="不会创建")
        paths = {d["path"] for d in err.details}
        for suffix in ("player_id", "revision", "facts.%s.turn" % fact["id"], "pressure.id",
                       "counters.pressure_arc.used_ids", "counters.pressure_arc.act", "counters.pressure_arc.relayed_turn"):
            self.assertIn("$.session.state." + suffix, paths)

    def test_invalid_world_locations_have_content_paths_on_import(self):
        with open(self.export()["path"], encoding="utf-8") as handle:
            doc = json.load(handle)
        locations = doc["session"]["content"]["world"]["locations"]
        del locations[0]["id"]
        for value, suffix in ((locations, "[0].id"), (None, "")):
            with self.subTest(suffix=suffix):
                doc["session"]["content"]["world"]["locations"] = value
                doc["checksum"] = transfer.checksum(doc)
                err = self.rejected("CONTENT_ERROR", data=doc)
                self.assertIn("$.session.content.world.locations" + suffix, [d["path"] for d in err.details])

    def test_import_checks_versions_inside_the_session(self):
        with open(self.export()["path"], encoding="utf-8") as handle:
            doc = json.load(handle)
        for key, value, code in (("schema_version", STATE_SCHEMA_VERSION + 1, "UNSUPPORTED_VERSION"),
                                 ("rng_version", doc["rng_version"] + 1, "UNSUPPORTED_VERSION"),
                                 ("content_version", "other", "INVALID_INPUT")):
            with self.subTest(field=key):
                bad = json.loads(json.dumps(doc))
                bad["session"]["state"][key] = value
                bad["checksum"] = transfer.checksum(bad)
                err = self.rejected(code, data=bad)
                self.assertIn("$.session.state." + key, [d["path"] for d in err.details])

    def test_import_reports_unsupported_version_alongside_other_errors(self):
        self.game.turn([{"op": "leverage_set", "holder": self.game.npc(), "subject": "player",
                         "basis_text": "周五的车票", "origin": "订票记录"}])
        with open(self.export()["path"], encoding="utf-8") as handle:
            doc = json.load(handle)
        with self.subTest(source="session"):
            bad = json.loads(json.dumps(doc))
            state = bad["session"]["state"]
            state["rng_version"] += 1
            state["v3_extra"] = True
            bad["checksum"] = transfer.checksum(bad)
            err = self.rejected("UNSUPPORTED_VERSION", data=bad)
            self.assertEqual({d["path"] for d in err.details}, {"$.session.state.rng_version", "$.session.state.v3_extra"})
        with self.subTest(source="milestone"):
            archive = doc["session"]["archive"]
            idx = next(i for i, item in enumerate(archive) if item["kind"] == "milestone")
            payload = archive[idx]["payload"]
            state = repo.unpack(base64.b64decode(payload["state_zlib"]))
            state["schema_version"] += 1
            state["turn"] += 1
            payload["state_zlib"] = base64.b64encode(repo.pack(state)).decode("ascii")
            doc["checksum"] = transfer.checksum(doc)
            err = self.rejected("UNSUPPORTED_VERSION", data=doc)
            path = "$.session.archive[%d].payload.state_zlib." % idx
            self.assertEqual({d["path"] for d in err.details}, {path + "schema_version", path + "turn"})

    def test_an_older_export_is_backed_up_then_upgraded(self):
        conn = sqlite3.connect("file:%s?immutable=1" % V1_FIXTURE.replace("\\", "/"), uri=True)
        try:
            state_blob, content_blob, archive_blob = conn.execute("SELECT state, content, archive FROM slots").fetchone()
        finally:
            conn.close()
        state = json.loads(zlib.decompress(state_blob))
        self.assertEqual(state["schema_version"], 1)
        doc = {
            "format": "adult-tension-save",
            "schema_version": 1,
            "content_version": state["content_version"],
            "rng_version": state["rng_version"],
            "skill_version": "0.1.0",
            "exported_at": "2026-09-01T00:00:00+08:00",
            "source": {"kind": "slot", "name": "旧版本的存档", "version": 1},
            "session": {"state": state, "content": json.loads(zlib.decompress(content_blob)), "archive": json.loads(zlib.decompress(archive_blob))},
        }
        doc["checksum"] = transfer.checksum(doc)
        body = json.dumps({"request_id": "import_old_cli", "data": doc}, ensure_ascii=False).encode("utf-8")
        done = self.importing(data=doc)
        self.assertEqual(done["upgraded_from"], 1)
        self.assertTrue(os.path.isfile(done["backup"]))
        self.assertEqual(self.game.state(done["session_id"])["schema_version"], STATE_SCHEMA_VERSION)
        npc = next(c for c in self.game.state(done["session_id"])["scene"]["present"] if c != "player")
        self.game.turn([act(npc)], sid=done["session_id"])
        # The import upgrades the state in place, on the command's own copy: the
        # input the command line hands back (the evaluation trace records it)
        # is still the one given.
        argv = ["import-save", "--json", "--data-dir", os.path.join(self.tmp, "cli-data"), "--input-file", "-"]
        envelope, _code, _options, _text, given = cli.execute(argv, SKILL_ROOT, io.BytesIO(body), clean_env())
        self.assertTrue(envelope["ok"], envelope)
        self.assertEqual(given["data"]["session"]["state"]["schema_version"], 1)

    def test_export_paths(self):
        for bad in ("relative.json", os.path.join(self.tmp, "..", "x.json"), os.path.join(self.tmp, "x.txt"), os.path.join(SKILL_ROOT, "x.json"), os.path.join(self.tmp, "no-such-dir", "x.json")):
            with self.assertRaises(AppError, msg=bad) as caught:
                self.export(path=bad)
            self.assertEqual(caught.exception.code, "INVALID_INPUT", bad)
        target = os.path.join(self.tmp, "我的存档.json")
        self.assertEqual(self.export(path=target)["path"], os.path.normpath(target))
        with self.assertRaises(AppError) as caught:
            self.export(path=target)
        self.assertIn("已存在", caught.exception.message)
        self.export(path=target, overwrite=True)
        self.assertFalse([n for n in os.listdir(self.tmp) if ".tmp-" in n])
        with self.assertRaises(AppError):
            service.export_save(self.ctx, {"session_id": self.game.sid, "slot": "x"})

    def test_oversized_export_keeps_the_last_recoverable_file_and_allows_inspection(self):
        from pathlib import Path
        from unittest import mock

        original = self.export()
        target = Path(original["path"])
        raw = target.read_bytes()
        self.game.turn([act(self.game.npc())])
        size = self.export()["bytes"]
        self.assertGreater(size, len(raw))
        with mock.patch.object(transfer, "MAX_IMPORT_BYTES", size - 1):
            with self.assertRaises(AppError) as caught:
                self.export(path=str(target), overwrite=True)
            self.assertEqual(caught.exception.code, "INVALID_INPUT")
            self.assertIn("save-slot", caught.exception.details[0]["hint"])
            self.assertEqual(target.read_bytes(), raw)
            self.assertEqual(self.importing(path=str(target))["turn"], original["turn"])
            for options in ({}, dict(path=os.path.join(self.tmp, "另查.json"), overwrite=True)):
                copy = self.export(**options)
                self.assertFalse(copy["importable"])
                self.assertIn("仅供查验", copy["receipt"])
                self.assertEqual(json.loads(Path(copy["path"]).read_bytes())["session"]["state"], self.game.state())
                self.rejected("INVALID_INPUT", path=copy["path"])
        with mock.patch.object(transfer, "MAX_IMPORT_BYTES", size):
            saved = self.export(path=str(target), overwrite=True)
            self.assertEqual(saved["bytes"], size)
            self.assertEqual(self.importing(path=str(target))["turn"], saved["turn"])

    def test_unimportable_legacy_snapshot_never_overwrites_a_good_export(self):
        from pathlib import Path

        target = Path(self.export()["path"])
        raw = target.read_bytes()
        # An old live database can carry a stale counter even if the file's
        # checksum would be correct. Exercise the same checks as import.
        state = self.game.state()
        state["counters"]["next"]["fact"] = 1
        repo.update_session(self.ctx.db(), state, "test")
        with self.assertRaises(AppError) as caught:
            self.export(path=str(target), overwrite=True)
        self.assertIn("$.session.state.counters.next.fact", [e["path"] for e in caught.exception.details])
        self.assertEqual(target.read_bytes(), raw)
        self.assertEqual(self.importing(path=str(target))["turn"], state["turn"])

    def test_concurrent_export_never_replaces_a_file_created_after_validation(self):
        from pathlib import Path
        from unittest import mock

        original_target = transfer.export_target
        occupied = []

        def another_export(*args, **kwargs):
            path = original_target(*args, **kwargs)
            with open(path, "xb") as handle:
                handle.write(b"first export")
            occupied.append(Path(path))
            return path

        # Both writers selected the same name before either one published.
        with mock.patch.object(transfer, "export_target", side_effect=another_export):
            for func, filename in ((self.export, "备份.json"), (service.export_report, "图表.html")):
                with self.subTest(filename=filename):
                    with self.assertRaises(AppError) as error:
                        path = os.path.join(self.tmp, filename)
                        if func == self.export:
                            func(path=path)
                        else:
                            func(self.ctx, dict(session_id=self.game.sid, path=path))
                    self.assertEqual(error.exception.code, "INVALID_INPUT")
                    self.assertEqual(occupied[-1].read_bytes(), b"first export")
            out = self.export()
            self.assertNotEqual(Path(out["path"]), occupied[-1])
            self.assertEqual(occupied[-1].read_bytes(), b"first export")
            self.assertEqual(transfer.check(json.loads(Path(out["path"]).read_bytes()))[0], self.game.state())

    def test_export_does_not_touch_preexisting_temporary_files(self):
        from pathlib import Path

        target = os.path.join(self.tmp, "导出.json")
        other = Path("%s.tmp-%d" % (target, os.getpid()))
        other.write_bytes(b"unrelated")
        self.export(path=target)
        self.assertTrue(other.exists())
        self.assertEqual(other.read_bytes(), b"unrelated")

    def test_failed_backup_sync_prevents_old_save_import_and_slot_overwrite(self):
        from unittest import mock

        self.game.save("冲突槽")
        doc = self._v1_export_doc()
        before = list(self.ctx.db().iterdump())
        directory = os.path.join(self.ctx.data_dir, "backups")
        files = sorted(os.listdir(directory))
        request = dict(data=doc, request_id=self.game.ids(), slot="冲突槽", overwrite=True)
        with mock.patch.object(transfer.os, "fsync", side_effect=OSError(28, "no space")):
            with self.assertRaises(AppError) as caught:
                service.import_save(self.ctx, request)
        self.assertEqual(caught.exception.code, "DATA_DIR_UNAVAILABLE")
        self.assertEqual(list(self.ctx.db().iterdump()), before)
        self.assertEqual(sorted(os.listdir(directory)), files)
        done = service.import_save(self.ctx, request)
        self.assertEqual(done["slot"]["version"], 2)
        with open(done["backup"], encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), doc)
        self.assertEqual(service.import_save(self.ctx, request), dict(done, replayed=True))
        self.assertEqual(len(os.listdir(directory)), len(files) + 1)

    def test_import_into_an_existing_slot_name_needs_overwrite(self):
        self.game.save("占用")
        out = self.export()
        with self.assertRaises(AppError) as caught:
            self.importing(path=out["path"], slot="占用")
        self.assertEqual((caught.exception.code, caught.exception.extra["reason"]), ("SLOT_CONFLICT", "exists"))
        self.assertEqual(set(caught.exception.extra["slot"]), {"name", "world_title", "turn", "clock_label", "saved_at"})
        self.assertEqual(caught.exception.extra["slot"]["name"], "占用")
        done = self.importing(path=out["path"], slot="占用", overwrite=True)
        self.assertEqual(done["slot"]["version"], 2)

    def _v1_export_doc(self):
        conn = sqlite3.connect("file:%s?immutable=1" % V1_FIXTURE.replace("\\", "/"), uri=True)
        try:
            state_blob, content_blob, archive_blob = conn.execute("SELECT state, content, archive FROM slots").fetchone()
        finally:
            conn.close()
        state = json.loads(zlib.decompress(state_blob))
        doc = {
            "format": "adult-tension-save",
            "schema_version": 1,
            "content_version": state["content_version"],
            "rng_version": state["rng_version"],
            "skill_version": "0.1.0",
            "exported_at": "2026-09-01T00:00:00+08:00",
            "source": {"kind": "slot", "name": "旧版本的存档", "version": 1},
            "session": {"state": state, "content": json.loads(zlib.decompress(content_blob)), "archive": json.loads(zlib.decompress(archive_blob))},
        }
        doc["checksum"] = transfer.checksum(doc)
        return doc

    def test_import_rejects_bool_rng_version_and_invalid_state_schema_version(self):
        out = self.export()
        with open(out["path"], encoding="utf-8") as handle:
            doc = json.load(handle)
        bad_rng = json.loads(json.dumps(doc))
        bad_rng["rng_version"] = True
        bad_rng["checksum"] = transfer.checksum(bad_rng)
        err = self.rejected("UNSUPPORTED_VERSION", data=bad_rng)
        self.assertEqual(err.details[0]["path"], "$.rng_version")
        for bad_sv in (0, False):
            bad = json.loads(json.dumps(doc))
            bad["schema_version"] = 1
            bad["session"]["state"]["schema_version"] = bad_sv
            bad["checksum"] = transfer.checksum(bad)
            err = self.rejected("INVALID_INPUT", data=bad)
            self.assertIn("$.session.state.schema_version", [d["path"] for d in err.details])

    def test_legacy_numeric_errors_are_localized_before_backup_or_overwrite(self):
        self.game.save("原档")
        self.importing(data=self._v1_export_doc())
        backups = os.path.join(self.ctx.data_dir, "backups")
        before = sorted(os.listdir(backups))
        slot = repo.get_slot(self.ctx.db(), "原档")
        for digits in ("9" * 5000, "²", "２", "01", str(2**63)):
            with self.subTest(prefix=digits[:3]):
                doc = self._v1_export_doc()
                state = doc["session"]["state"]
                state["facts"]["f1"]["id"] = "f" + digits
                state["events"]["e1"]["dedupe_key"] = "arrival#" + digits
                doc["checksum"] = transfer.checksum(doc)
                err = self.rejected("INVALID_INPUT", data=doc, slot="原档", overwrite=True)
                paths = {d["path"] for d in err.details}
                self.assertIn("$.session.state.facts.f1.id", paths)
                self.assertIn("$.session.state.events.e1.dedupe_key", paths)
                self.assertEqual(sorted(os.listdir(backups)), before)
                self.assertEqual(repo.get_slot(self.ctx.db(), "原档")["version"], slot["version"])
        good = self._v1_export_doc()
        good["session"]["state"]["events"]["e1"]["dedupe_key"] = "arrival#12"
        good["checksum"] = transfer.checksum(good)
        done = self.importing(data=good)
        self.assertEqual(self.game.state(done["session_id"])["counters"]["event_keys"]["arrival"], 12)

    def test_mismatched_versions_and_noncanonical_ids_do_not_create_saves(self):
        with open(self.export()["path"], encoding="utf-8") as handle:
            current = json.load(handle)
        for doc, outer in ((self._v1_export_doc(), STATE_SCHEMA_VERSION), (current, 1)):
            with self.subTest(outer=outer):
                changed = dict(doc, schema_version=outer)
                changed["checksum"] = transfer.checksum(changed)
                err = self.rejected("INVALID_INPUT", data=changed)
                self.assertIn("$.session.state.schema_version", {d["path"] for d in err.details})
        state = current["session"]["state"]
        state["facts"]["f01"] = dict(state["facts"].pop("f1"), id="f01")
        state["events"]["e01"] = dict(state["events"].pop("e1"), id="e01")
        current["checksum"] = transfer.checksum(current)
        err = self.rejected("INVALID_INPUT", data=current)
        self.assertTrue({"$.session.state.facts.f01", "$.session.state.events.e01"} <= {d["path"] for d in err.details})

    def test_import_cannot_overwrite_with_an_unaddressable_revision(self):
        self.game.save("保留")
        with open(self.export()["path"], encoding="utf-8") as handle:
            doc = json.load(handle)
        doc["session"]["state"]["revision"] = 10**9 + 1
        doc["checksum"] = transfer.checksum(doc)
        before = list(self.ctx.db().iterdump())
        err = self.rejected("INVALID_INPUT", data=doc, slot="保留", overwrite=True)
        self.assertIn("$.session.state.revision", {d["path"] for d in err.details})
        self.assertEqual(list(self.ctx.db().iterdump()), before)

    def test_counter_exhaustion_does_not_persist_an_unreadable_save(self):
        with open(self.export()["path"], encoding="utf-8") as handle:
            doc = json.load(handle)
        state = doc["session"]["state"]
        state["counters"]["next"]["boundary"] = 2**63 - 2
        doc["checksum"] = transfer.checksum(doc)
        imported = self.importing(data=doc)
        sid = imported["session_id"]
        added = self.game.write(service.set_boundary, {"action": "add", "text": "第一条"}, sid)
        self.assertEqual(added["boundary"]["id"], "b%d" % (2**63 - 2))
        before = list(self.ctx.db().iterdump())
        with self.assertRaises(AppError) as exhausted:
            self.game.write(service.set_boundary, {"action": "add", "text": "第二条"}, sid)
        self.assertEqual(exhausted.exception.code, "INVARIANT_VIOLATION")
        self.assertEqual(list(self.ctx.db().iterdump()), before)
        out = service.export_save(self.ctx, dict(session_id=sid))
        restored = self.importing(path=out["path"])
        self.assertEqual(self.game.state(restored["session_id"])["safety"], self.game.state(sid)["safety"])

    def test_import_cannot_make_one_removal_erase_two_boundaries(self):
        self.game.save("已有")
        with open(self.export()["path"], encoding="utf-8") as handle:
            doc = json.load(handle)
        state = doc["session"]["state"]
        state["safety"]["boundaries"] = [
            dict(id="b1", text="保留甲", tags=["custom"], created_turn=1),
            dict(id="b1", text="保留乙", tags=["death"], created_turn=1),
            dict(id="b01", text="\u200b", tags=["missing_tag"], created_turn=1),
        ]
        state["counters"]["next"]["boundary"] = 1
        doc["checksum"] = transfer.checksum(doc)
        before = list(self.ctx.db().iterdump())
        err = self.rejected("INVALID_INPUT", data=doc, slot="已有", overwrite=True)
        paths = {d["path"] for d in err.details}
        for suffix in ("[1].id", "[2].id", "[2].text", "[2].tags[0]"):
            self.assertIn("$.session.state.safety.boundaries" + suffix, paths)
        self.assertIn("$.session.state.counters.next.boundary", paths)
        self.assertEqual(list(self.ctx.db().iterdump()), before)
        # A stale counter alone would reuse b1 on the next addition.
        state["safety"]["boundaries"] = state["safety"]["boundaries"][:1]
        doc["checksum"] = transfer.checksum(doc)
        err = self.rejected("INVALID_INPUT", data=doc)
        self.assertEqual([d["path"] for d in err.details], ["$.session.state.counters.next.boundary"])
        state["counters"]["next"]["boundary"] = 2
        doc["checksum"] = transfer.checksum(doc)
        sid = self.importing(data=doc)["session_id"]
        self.game.write(service.set_boundary, dict(action="add", text="保留丙"), sid)
        self.game.write(service.set_boundary, dict(action="remove", boundary_id="b1"), sid)
        self.assertEqual([b["text"] for b in self.game.state(sid)["safety"]["boundaries"]], ["保留丙"])

    def test_archive_errors_accumulate_even_when_title_is_missing(self):
        self.game.turn([{"op": "leverage_set", "holder": self.game.npc(), "subject": "player",
                         "basis_text": "周五的车票", "origin": "订票记录"}])
        with open(self.export()["path"], encoding="utf-8") as handle:
            doc = json.load(handle)
        archive = doc["session"]["archive"]
        i = next(i for i, item in enumerate(archive) if item["kind"] == "milestone")
        node = archive[i]["payload"]
        del node["title"]
        node.update(id="!bad", kinds=[False], turn=999)
        snapshot = repo.unpack(base64.b64decode(node["state_zlib"]))
        snapshot["schema_version"] = 1
        snapshot["events"]["e1"]["dedupe_key"] = "arrival#" + "9" * 5000
        node["state_zlib"] = base64.b64encode(repo.pack(snapshot)).decode("ascii")
        doc["session"]["state"]["player_id"] = {}
        doc["checksum"] = transfer.checksum(doc)
        err = self.rejected("INVALID_INPUT", data=doc)
        paths = {d["path"] for d in err.details}
        base = "$.session.archive[%d].payload." % i
        for key in ("id", "title", "kinds[0]", "turn", "state_zlib.events.e1.dedupe_key"):
            self.assertIn(base + key, paths)
        self.assertIn("$.session.state.player_id", paths)
        self.assertFalse(any(p.startswith("$.session.state.characters.player.") for p in paths))

    def test_mixed_import_reports_age_before_version_and_other_shape_errors(self):
        with open(self.export()["path"], encoding="utf-8") as handle:
            doc = json.load(handle)
        state = doc["session"]["state"]
        state["rng_version"] += 1
        state["characters"]["player"].update(age=17, unexpected=True)
        doc["checksum"] = transfer.checksum(doc)
        err = self.rejected("SAFETY_BLOCK", data=doc)
        self.assertEqual({d["path"] for d in err.details}, {"$.session.state.characters.player.age",
                                                          "$.session.state.characters.player.unexpected",
                                                          "$.session.state.rng_version"})

    def test_import_checks_the_total_inflated_bytes_of_distinct_milestones(self):
        from unittest import mock

        for text in ("周五的车票", "周六的回执"):
            self.game.turn([{"op": "leverage_set", "holder": self.game.npc(), "subject": "player",
                             "basis_text": text, "origin": "订票记录"}])
        with open(self.export()["path"], encoding="utf-8") as handle:
            doc = json.load(handle)
        indices = [i for i, a in enumerate(doc["session"]["archive"]) if a["kind"] == "milestone"]
        self.assertEqual(len(indices), 2)
        total = sum(len(zlib.decompress(base64.b64decode(doc["session"]["archive"][i]["payload"]["state_zlib"]))) for i in indices)
        with mock.patch.object(transfer, "MAX_ARCHIVE_BYTES", total - 1):
            err = self.rejected("INVALID_INPUT", data=doc)
            self.assertIn("$.session.archive[%d].payload.state_zlib" % indices[-1], [d["path"] for d in err.details])
        with mock.patch.object(transfer, "MAX_ARCHIVE_BYTES", total):
            restored = self.importing(data=doc)
        self.assertEqual(len(repo.list_milestones(self.ctx.db(), restored["session_id"])), 2)

    def test_inline_older_import_backup_preserves_original_and_avoids_orphans(self):
        self.game.save("冲突槽")
        doc = self._v1_export_doc()
        backups_dir = os.path.join(self.ctx.data_dir, "backups")
        before_backups = os.listdir(backups_dir) if os.path.isdir(backups_dir) else []
        with self.assertRaises(AppError) as caught:
            self.importing(data=doc, slot="冲突槽")
        self.assertEqual((caught.exception.code, caught.exception.extra["reason"]), ("SLOT_CONFLICT", "exists"))
        self.assertEqual(caught.exception.extra["slot"]["name"], "冲突槽")
        after_conflict_backups = os.listdir(backups_dir) if os.path.isdir(backups_dir) else []
        self.assertEqual(after_conflict_backups, before_backups)
        self.assertEqual(doc["session"]["state"]["schema_version"], 1)
        first = self.importing(data=doc)
        second = self.importing(data=doc)
        self.assertEqual(doc["session"]["state"]["schema_version"], 1)
        self.assertNotEqual(first["backup"], second["backup"])
        for backup_path in (first["backup"], second["backup"]):
            self.assertTrue(os.path.isfile(backup_path))
            with open(backup_path, encoding="utf-8") as handle:
                backed_up = json.load(handle)
            self.assertEqual(backed_up["session"]["state"]["schema_version"], 1)
            self.assertEqual(transfer.checksum(backed_up), backed_up["checksum"])

    def test_transfer_oserror_handling_temp_cleanup_and_path_hint(self):
        from unittest import mock

        with self.assertRaises(AppError) as caught:
            self.export(path="relative.json")
        hint = caught.exception.details[0]["hint"]
        self.assertIn("D:\\备份\\港口.json", hint)
        self.assertNotIn("D:\\\\备份\\\\港口.json", hint)

        target = os.path.join(self.tmp, "fail_replace.json")
        with open(target, "xb") as handle:
            handle.write(b"last good export")
        with mock.patch("adult_tension.application.transfer.os.replace", side_effect=PermissionError(13, "denied")):
            with self.assertRaises(AppError) as caught:
                transfer.write_file(target, {"ok": True}, overwrite=True)
        self.assertEqual((caught.exception.code, caught.exception.details[0]["path"]), ("INVALID_INPUT", "$.path"))
        with open(target, "rb") as handle:
            self.assertEqual(handle.read(), b"last good export")
        self.assertFalse([n for n in os.listdir(self.tmp) if ".tmp-" in n])

        with mock.patch("builtins.open", side_effect=OSError(28, "No space left on device")):
            with self.assertRaises(AppError) as caught:
                transfer.write_file(target, {"ok": True})
        self.assertEqual((caught.exception.code, caught.exception.details[0]["path"]), ("INVALID_INPUT", "$.path"))

        unreadable = os.path.join(self.tmp, "unreadable.json")
        with open(unreadable, "w", encoding="utf-8") as handle:
            handle.write("{}")
        with mock.patch("builtins.open", side_effect=PermissionError(13, "denied")):
            with self.assertRaises(AppError) as caught:
                transfer.read_source({"path": unreadable, "data": None})
        self.assertEqual((caught.exception.code, caught.exception.details[0]["path"]), ("INVALID_INPUT", "$.path"))
        with mock.patch("adult_tension.application.transfer.os.path.getsize", side_effect=OSError(5, "io error")):
            with self.assertRaises(AppError) as caught:
                transfer.read_source({"path": unreadable, "data": None})
        self.assertEqual((caught.exception.code, caught.exception.details[0]["path"]), ("INVALID_INPUT", "$.path"))

    def test_export_blocks_reserved_names_and_driveless_roots_and_import_caps_inline_size(self):
        from unittest import mock

        bad_paths = [
            os.path.join(self.tmp, "CON.json"),
            os.path.join(self.tmp, "nul.backup.json"),
            os.path.join(self.tmp, "COM1.json"),
        ]
        if os.name == "nt":
            bad_paths.extend(["\\driveless.json", "/driveless.json"])
        for bad in bad_paths:
            with self.assertRaises(AppError, msg=bad) as caught:
                self.export(path=bad)
            self.assertEqual((caught.exception.code, caught.exception.details[0]["path"]), ("INVALID_INPUT", "$.path"))

        with mock.patch.object(transfer, "MAX_IMPORT_BYTES", 64):
            with self.assertRaises(AppError) as caught:
                transfer.read_source({"path": None, "data": {"pad": "x" * 128}})
        self.assertEqual((caught.exception.code, caught.exception.details[0]["path"]), ("INVALID_INPUT", "$.data"))


if __name__ == "__main__":
    unittest.main()

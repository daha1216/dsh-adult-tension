"""Context budget (DATA_CONTRACTS.md 7).

Whatever a world puts on stage and however long the game runs, the full
context stays within 32 KB and keeps every section the contract names: all
major and supporting NPCs (at least a summary), relationships with the
player, the player's facts, world rules, the location list, the latest
chapter, every pending event and active leverage, and a name pool.
"""

import copy
import json
import os
import unittest

import _bootstrap  # noqa: F401
from adult_tension.application import service, transfer
from adult_tension.application.fake_narrator import FakeNarrator
from adult_tension.domain import clock as CL
from adult_tension.domain import simulation
from adult_tension.domain import state as SS
from adult_tension.domain import structure as ST
from adult_tension.domain.text import full_name
from adult_tension.errors import AppError
from adult_tension.persistence import repo
from adult_tension.projections import context as CX
from helpers.domain import STORE, content, new_state
from helpers.service import Ids, app, open_game, record, session



def _cast_weight(pack, combo):
    cards = {t["id"]: t for t in pack["character_templates"]}
    return len(combo["slots"]), sum(len(json.dumps(cards[s], ensure_ascii=False)) for s in combo["slots"])


# Every opening cast, the heaviest first (most people, then the longest cards).
# Core plays the heaviest few; tools/context_sweep.py plays them all before a
# release (ACCEPTANCE.md 4 keeps core under a minute).
CASTS = [
    (pack["id"], combo["id"])
    for _, pack, combo in sorted(
        ((_cast_weight(pack, combo), pack, combo) for pack in (STORE.world(entry["id"]) for entry in STORE.index()["worlds"]) for combo in pack["cast_combos"]),
        key=lambda item: (-item[0][0], -item[0][1], item[1]["id"], item[2]["id"]),
    )
]
SWEPT = CASTS if os.environ.get("AT_CONTEXT_SWEEP") == "all" else CASTS[:4]
FILL = "灯火夜雨人声旧街长巷风里"


def fill(n, salt=0):
    text = "".join(FILL[(i + salt) % len(FILL)] for i in range(n))
    return text


def card(tier, n, salt):
    """A card with every text field n characters long (capped at the field's maximum)."""

    def t(cap):
        return fill(min(n, cap), salt)

    out = {
        "appearance": t(120),
        "identity": {"authority": t(120), "resources": [t(80)] * 3, "limits": [t(80)] * 3, "obligations": [t(80)] * 2, "exposure_risk": t(120), "hidden_mismatch": t(120)},
        "decision": {"core_value": t(60), "current_goal": t(80)},
    }
    if tier == "major":
        out["decision"].update(
            {
                "pressure_responses": {level: t(120) for level in ("low", "mid", "high", "breaking")},
                "withdrawal": t(120),
                "relationship_stance": t(80),
                "contrast": t(80),
                "prefers": [t(80)] * 3,
                "avoids": [t(80)] * 3,
                "never": [t(80)] * 3,
            }
        )
        out["intimacy"] = {
            "desire_level": 2,
            "attraction_sources": [t(80)] * 3,
            "likes": [t(80)] * 3,
            "dislikes": [t(80)] * 3,
            "preconditions": [t(80)] * 3,
            "boundaries": [t(80)] * 3,
            "expression": t(80),
            "self_control": 3,
            "desired_position": t(40),
        }
        out["voices"] = {"surface": t(120), "inner": t(120)}
        out["situation"] = {"trigger": t(120), "pressure": t(120), "exits": [{"option": t(80), "cost": t(120)}] * 4}
    return out


class Game:
    def __init__(self, ctx, world_id, combo_id, mode="pressure", seed=11, *, player_gender=None):
        self.ctx = ctx
        self.ids = Ids()
        payload = {"request_id": self.ids(), "mode": mode, "seed": seed, "include_drafts": True, "locks": {"world_id": world_id, "combo_id": combo_id}}
        if player_gender:
            payload["player"] = {"gender": player_gender}
        out = service.new_game(ctx, payload)
        self.sid = out["session_id"]
        self.narrator = FakeNarrator(seed)

    def state(self):
        return session(self.ctx, self.sid)

    def commit(self, ops, mode="continue", authorized=False, acts_on=None):
        info = repo.load_session(self.ctx.db(), self.sid)
        # Crossing midnight asks for a beat from every major who is away, as a
        # model would read it off the preview (RUNTIME_PROTOCOL 6.2).
        preview = simulation.preview(info["state"], info["content"]["world"], {"minutes": ST.DEFAULT_ADVANCE_MINUTES})
        beats = [{"op": "offscreen_beat", "npc_id": p["npc_id"], "summary": "在别处忙自己的事", "operations": []} for p in preview["required_beats"]]
        if beats:
            ops = [{"op": "advance_time", "minutes": ST.DEFAULT_ADVANCE_MINUTES}] + beats + ops
        body = {"action_mode": mode, "player_input": "……", "operations": ops, "content_tags": [], "summary": "有人来了", "open_action": "场面停住"}
        if authorized:
            body["player_authorized"] = True
        if acts_on is not None:
            body["acts_on"] = acts_on
        if info["state"]["requests"].get("chapter_summary"):
            # A world that opens just before midnight crosses the day early.
            body["chapter_summary"] = "第一夜：几个人先后到了这里。"
        return service.commit_turn(self.ctx, record(self.sid, self.ids(), info["revision"], body))

    def play(self, turns):
        for _ in range(turns):
            info = repo.load_session(self.ctx.db(), self.sid)
            payload = self.narrator.commit(info["state"], info["content"])
            service.commit_turn(self.ctx, record(self.sid, self.ids(), info["revision"], payload))

    def introduce(self, count, tier, present, length, salt=0):
        info = self.state()
        state, world = info["state"], info["content"]["world"]
        # Major and supporting people need surnames of their own (background ones may share).
        taken = {c.get("family") for cid, c in state["characters"].items() if cid == state["player_id"] or c["tier"] in ("major", "supporting")}
        families = [f for f in world["name_pools"]["family"] if f not in taken]
        elsewhere = next(loc["id"] for loc in world["locations"] if loc["id"] != state["scene"]["location_id"])
        ops = []
        for i in range(count):
            cid = "guest_%s_%d_%d" % (tier, salt, i)
            op = dict(
                {
                    "op": "introduce_character",
                    "id": cid,
                    "name": full_name(world["name_pools"], families[i], "客" + FILL[i]),
                    "tier": tier,
                    "age": 30 + i,
                    "gender": ("female", "male")[i % 2],
                    "adult_context": fill(min(length, 80), salt),
                    "public_role": fill(min(length, 30), salt),
                    "present": present,
                    "location_id": None if present else elsewhere,
                },
                **card(tier, length, salt + i)
            )
            ops.append(op)
        return self.commit(ops)


class SceneIdeasTest(unittest.TestCase):
    def setUp(self):
        self.wid = "mending_market"
        self.data = copy.deepcopy(content(self.wid))
        self.world = self.data["world"]
        self.state, _ = new_state("daily", 3, self.wid, locks={"hook_id": "h_river_slip"})
        self.here = SS.location(self.world, self.state["scene"]["location_id"])
        self.next = SS.location(self.world, self.here["exits"][0])
        self.remote = next(l for l in self.world["locations"]
                           if l != self.here and l["id"] not in self.here["exits"])
        self.original = next(a for a in self.world["daily_activities"] if a["id"] == self.state["opening"]["activity_id"])
        self.world["daily_activities"] = [self.original]

    def add(self, title, *places, minute=None, tags=(), beat="一阵脚步声。"):
        self.world["daily_activities"].append(dict(self.original, id="test%d" % len(self.world["daily_activities"]),
            location_ids=[p["id"] for p in places], title=title, start_minute=minute, tags=list(tags),
            beats=[beat, "不应提前出现的第二拍"]))

    def ideas(self):
        return CX.full(self.state, self.data)["world"]["scene_ideas"]

    def test_current_actions_before_transitions_and_no_duplicate_opening_or_remote_scenes(self):
        self.add("雨后收伞", self.next)
        self.add("隔街送信", self.remote)
        self.add("天边泛白", self.here, minute=310)
        self.add("查收件人", self.next, self.here, minute=self.state["clock"]["minute"], beat="{player.name}手边有一封信。")
        before = json.dumps([self.world, self.state])
        ideas = self.ideas()
        self.assertEqual(ideas, self.ideas())
        self.assertEqual(json.dumps([self.world, self.state]), before)
        self.assertEqual(sum("查收件人" in t for t in ideas), 1)
        self.assertIn("查收件人", ideas[0])
        self.assertIn(self.state["characters"]["player"]["name"], ideas[0])
        self.assertNotIn(self.original["title"], str(ideas))
        self.assertNotIn("隔街送信", str(ideas))
        self.assertNotIn("第二拍", str(ideas))
        self.assertTrue(any(self.next["name"] in t and "转" in t and "雨后收伞" in t for t in ideas))
        self.assertTrue(all("05:10" in t for t in ideas if "天边泛白" in t))
        self.assertLessEqual(len(ideas), 6)

    def test_overnight_duration_and_offstage_cast_with_blocked_or_missing_alternatives(self):
        self.state["clock"].update(day=2, minute=5)
        self.add("子夜访客", self.here, minute=1430, beat="钟摆摇晃。")
        self.add("远客到访", self.here, minute=5, beat="{mender.name}踏进门。")
        self.add("换班", self.next)
        self.add("交换物品", self.here, tags=["nightlife"])
        self.state["opening"]["conditions"]["excludes"].update(content_tags=["nightlife"], location_ids=[self.next["id"]])
        ideas = self.ideas()
        self.assertIn("子夜访客", ideas[0])
        self.assertIn("钟摆摇晃", ideas[0])
        for item in ("远客到访", "交换物品", "换班", "{", "第二拍"):
            self.assertNotIn(item, str(ideas))
        self.state["clock"]["minute"] = 10
        self.assertTrue(all("23:50" in t for t in self.ideas() if "子夜访客" in t))
        self.state["safety"]["paused"] = True
        self.assertFalse(self.ideas())

    def test_use_an_actual_local_alternative_without_filling_all_six_or_moving(self):
        ideas = self.ideas()
        self.assertLess(len(ideas), 6)
        self.assertTrue(any(a in t for t in ideas for a in self.here["affordances"]))
        self.state["memory"]["open_action"] = "桥上的墨迹还待辨认。"
        self.assertFalse(self.ideas())
        self.state["memory"]["open_action"] = None
        self.next["tags"] = ["nightlife"]
        self.add("跨街问话", self.next)
        self.state["safety"]["boundaries"] = [dict(tags=["nightlife"], text="避开夜间娱乐场所")]
        hints = self.ideas()
        self.assertNotIn("跨街问话", str(hints))
        self.assertEqual(self.here["id"], self.state["scene"]["location_id"])

    def test_an_activity_must_not_make_a_sleeping_or_unconscious_character_act(self):
        self.add("桥头对账", self.here, beat="{bridge_keeper.name}翻开账簿递给你看。")
        self.assertIn("邵芸翻开账簿", str(self.ideas()))
        for kind in ("asleep", "unconscious"):
            self.state["characters"]["bridge_keeper"]["status"]["conditions"] = [{"kind": kind, "text": "不能行动"}]
            self.assertNotIn("桥头对账", str(self.ideas()))

    def test_an_alternative_is_not_a_duplicate_just_because_its_text_is_a_substring(self):
        self.here["affordances"] = ["听雨", "听雨声辨方向", "看看河面"]
        ideas = CX._scene_ideas(self.state, self.world, ["① 从「听雨声辨方向」入手"], [])
        self.assertEqual(ideas[0], "本地可选·听雨")
        ideas = CX._scene_ideas(self.state, self.world, ["① 从「听雨」入手"], [])
        self.assertEqual(ideas[0], "本地可选·听雨声辨方向")
        self.here["affordances"] = ["撬开壁角夹板，取出账单", "看看河面"]
        ideas = CX._scene_ideas(self.state, self.world, ["① 顺着「壁角夹板」核实眼前的情况"], [])
        self.assertEqual(ideas[0], "本地可选·看看河面")


class ExtremeContextTest(unittest.TestCase):
    def test_commit_guard_agrees_with_full_across_the_last_fitting_boundary(self):
        state, _ = new_state("pressure", seed=14)
        data = content()
        # Find the actual transition rather than assuming constant card sizes.
        def projection(count):
            state["safety"]["boundaries"] = [
                {"text": ("第%d条" % i + "保持原有边界。" * 12)[:80]} for i in range(count)
            ]
            frozen = copy.deepcopy(state)
            view = CX.full(state, data)
            notice = CX.full_blocker(state, data)
            self.assertEqual(notice, view if view["depth"] == "blocked" else None, count)
            self.assertEqual(CX.brief(state, data)["depth"] == "blocked", bool(notice), count)
            self.assertEqual(state, frozen)
            return bool(notice)

        lo, hi = 0, 150
        self.assertFalse(projection(lo))
        self.assertTrue(projection(hi))
        while hi - lo > 1:
            middle = (lo + hi) // 2
            if projection(middle):
                hi = middle
            else:
                lo = middle
        self.assertFalse(projection(lo))
        self.assertTrue(projection(hi))

    def assert_blocked(self, response):
        self.assertTrue({"context", "opening", "resume", "commit_template", "preview", "skip_template", "twist_candidates"}.isdisjoint(response))
        self.assertEqual(response["context_blocked"]["limit_bytes"], CX.FULL_LIMIT)
        self.assertEqual(response["context_bytes"], 0)
        self.assertLessEqual(CX.size_of(response), CX.FULL_LIMIT)

    def test_boundaries_survive_full_upgrade_and_overflow_recovery(self):
        with app() as ctx:
            ids = Ids()
            result = open_game(ctx, ids)
            sid = result["session_id"]
            earlier_save = dict(session_id=sid, request_id=ids(), expected_revision=result["revision"], name="早期版本")
            saved_before = service.save_slot(ctx, earlier_save)
            texts = []
            for i in range(1, 141):
                texts.append(("第%d条" % i + "请保留我的选择。" * 12)[:80])
                change = dict(request_id=ids(), session_id=sid, expected_revision=result["revision"], action="add", text=texts[-1])
                result = service.set_boundary(ctx, change)
                if i == 1:
                    early = change
                if i in (101, 106):
                    full = service.get_context(ctx, {"session_id": sid, "depth": "full"})["context"]
                    self.assertLessEqual(CX.size_of(full), CX.FULL_LIMIT)
                    self.assertEqual(result["context"], full)
                    self.assertEqual(full["safety"]["boundaries"], texts)
                    self.assertEqual(result["context_bytes"], CX.size_of(full))
            self.assertGreater(CX.size_of(texts), CX.FULL_LIMIT)
            self.assert_blocked(result)
            self.assertEqual(result["context_blocked"]["boundary_count"], len(texts))
            old_save = service.save_slot(ctx, earlier_save)
            self.assert_blocked(old_save)
            self.assertTrue(old_save["replayed"])
            self.assertEqual(old_save["slot"], saved_before["slot"])
            for old in (early, change):
                replay = service.set_boundary(ctx, old)
                self.assertTrue(replay["replayed"])
                self.assert_blocked(replay)
            for depth in ("brief", "full"):
                self.assert_blocked(service.get_context(ctx, dict(session_id=sid, depth=depth, want_twist=True, preview_time={"minutes": 60})))
            for level in ("brief", "detail", "debug"):
                self.assert_blocked(service.status(ctx, dict(session_id=sid, level=level)))
            seen = []
            offset = 0
            while offset is not None:
                page = service.status(ctx, dict(session_id=sid, level="boundaries", offset=offset))
                self.assertLessEqual(CX.size_of(page), CX.FULL_LIMIT)
                seen.extend(b["text"] for b in page["items"])
                offset = page["next_offset"]
                if offset is not None:
                    self.assertEqual(offset, len(seen))
            self.assertEqual(seen, texts)
            with self.assertRaises(AppError) as missing:
                service.set_boundary(ctx, dict(request_id=ids(), session_id=sid, expected_revision=result["revision"],
                                               action="remove", boundary_id="b999"))
            self.assertEqual(missing.exception.code, "NOT_FOUND")
            self.assertLessEqual(CX.size_of(missing.exception.to_dict()), CX.FULL_LIMIT)
            self.assertIn("boundaries", missing.exception.details[0]["hint"])
            before = session(ctx, sid)
            turn = FakeNarrator(7).commit(before["state"], before["content"])
            request = record(sid, ids(), result["revision"], turn)
            with self.assertRaises(AppError) as caught:
                service.commit_turn(ctx, request)
            self.assertEqual(caught.exception.code, "SAFETY_BLOCK")
            self.assert_blocked(caught.exception.extra)
            self.assertEqual(session(ctx, sid), before)
            self.assertIsNone(repo.idem_get(ctx.db(), sid, request["request_id"]))
            with self.assertRaises(AppError) as stale:
                service.commit_turn(ctx, dict(request, expected_revision=1))
            self.assertEqual(stale.exception.code, "STALE_REVISION")
            self.assert_blocked(stale.exception.extra)
            self.assertIn("32 KB", stale.exception.details[0]["hint"])
            paused = service.set_safety(ctx, dict(session_id=sid, request_id=ids(), expected_revision=result["revision"], paused=True))
            self.assert_blocked(paused)
            with self.assertRaises(AppError) as resume:
                service.set_safety(ctx, dict(session_id=sid, request_id=ids(), expected_revision=paused["revision"], paused=False))
            self.assertEqual(resume.exception.code, "SAFETY_BLOCK")
            path = service.export_save(ctx, dict(session_id=sid))["path"]
            restored = service.import_save(ctx, dict(request_id=ids(), path=path, slot="导入边界"))
            self.assert_blocked(restored)
            self.assertEqual(session(ctx, restored["session_id"])["state"]["safety"]["boundaries"], before["state"]["safety"]["boundaries"])
            save = dict(session_id=sid, request_id=ids(), expected_revision=paused["revision"], name="完整边界")
            saved = service.save_slot(ctx, save)
            self.assert_blocked(saved)
            self.assertEqual(service.save_slot(ctx, save), dict(saved, replayed=True))
            for fn, kwargs in ((service.export_report, {"session_id": sid}),
                               (service.export_report, {"slot": "完整边界"}),
                               (service.timeline, {"session_id": sid, "action": "list"}),
                               (service.timeline, {"session_id": sid, "action": "fork", "request_id": ids()}),
                               (service.timeline, {"session_id": sid, "action": "compare"})):
                with self.assertRaises(AppError) as denied:
                    fn(ctx, kwargs)
                self.assertEqual(denied.exception.code, "SAFETY_BLOCK")
                self.assert_blocked(denied.exception.extra)
            for fn, kwargs in ((service.delete_slot, {"name": "完整边界", "confirm": True}),
                               (service.set_safety, {"paused": True, "change_scene": True})):
                with self.assertRaises(AppError) as denied:
                    fn(ctx, dict(request_id=ids(), session_id=sid, expected_revision=paused["revision"], **kwargs))
                self.assertEqual(denied.exception.code, "SAFETY_BLOCK")
                self.assert_blocked(denied.exception.extra)
            loaded = service.load_slot(ctx, dict(request_id=ids(), name="完整边界"))
            loaded_sid = loaded["session_id"]
            self.assert_blocked(loaded)
            self.assertTrue(loaded["context_blocked"]["paused"])
            self.assertEqual(session(ctx, loaded_sid)["state"]["safety"]["boundaries"], before["state"]["safety"]["boundaries"])
            for text in texts[106:]:
                loaded = service.set_boundary(ctx, dict(session_id=loaded_sid, request_id=ids(),
                                                        expected_revision=loaded["revision"], action="remove", text=text))
            self.assertNotIn("context_blocked", loaded)
            self.assertEqual(loaded["context"]["safety"]["boundaries"], texts[:106])
            self.assertLessEqual(loaded["context_bytes"], CX.FULL_LIMIT)
            self.assertTrue(loaded["context"]["safety"]["paused"])
            resumed = service.set_safety(ctx, dict(session_id=loaded_sid, request_id=ids(), expected_revision=loaded["revision"], paused=False))
            done = service.commit_turn(ctx, record(loaded_sid, ids(), resumed["revision"], turn))
            self.assertEqual(done["turn"], 2)
            self.assertEqual(done["context"]["safety"]["boundaries"], texts[:106])
            self.assertLessEqual(done["context_bytes"], CX.FULL_LIMIT)

    def test_full_overflow_cannot_be_bypassed_with_a_small_brief(self):
        with app() as ctx:
            ids = Ids()
            sid = open_game(ctx, ids)["session_id"]
            info = session(ctx, sid)
            state, content = info["state"], info["content"]
            sample = state["events"]["e2"]
            state["events"] = {"e%d" % i: dict(sample, id="e%d" % i, title="待办%d" % i, dedupe_key="e.%d" % i)
                               for i in range(1, 801)}
            state["counters"]["next"]["event"] = 801
            # This save has a compact brief, but a schedule too large to narrate.
            doc = transfer.build(state, content, [], {}, "test")
            restored = service.import_save(ctx, dict(request_id=ids(), data=doc))
            self.assert_blocked(restored)
            sid = restored["session_id"]
            self.assert_blocked(service.get_context(ctx, {"session_id": sid}))
            items = service.status(ctx, dict(session_id=sid, level="events", offset=795))
            self.assertEqual([e["id"] for e in items["items"]], ["e%d" % i for i in range(796, 801)])
            self.assertIsNone(items["next_offset"])
            with self.assertRaises(AppError) as err:
                service.timeline(ctx, dict(session_id=sid, request_id=ids(), action="fork", turn=1))
            self.assertEqual(err.exception.code, "SAFETY_BLOCK")

    def test_lists_identify_a_blocked_copy_without_its_narrative_cues(self):
        with app() as ctx:
            ids = Ids()
            sid = open_game(ctx, ids)["session_id"]
            info = session(ctx, sid)
            turn = FakeNarrator(7).commit(info["state"], info["content"], force_kind="continue")
            service.commit_turn(ctx, record(sid, ids(), info["revision"], turn))
            info = session(ctx, sid)
            state = info["state"]
            state["memory"]["turns"][-1]["summary"] = "属于超限副本的摘要"
            state["memory"]["open_action"] = "属于超限副本的动作"
            state["safety"]["boundaries"] = [dict(id="b1", text="核对旧档" * 3000, tags=["custom"], created_turn=1)]
            state["counters"]["next"]["boundary"] = 2
            doc = transfer.build(state, info["content"], [], dict(session_id=sid), "test")
            large = service.import_save(ctx, dict(request_id=ids(), data=doc, slot="查验副本"))
            self.assert_blocked(large)
            sessions = service.list_sessions(ctx, {})
            slots = service.list_slots(ctx, {})
            tree = service.timeline(ctx, dict(session_id=sid, action="list"))
            for listing, key in ((sessions, "sessions"), (slots, "slots"), (tree, "branches")):
                self.assertNotIn("属于超限副本", json.dumps(listing, ensure_ascii=False))
                item = next(s for s in listing[key] if s.get("session_id") == large["session_id"] or s.get("name") == "查验副本")
                self.assertTrue(item["context_blocked"])
            self.assertEqual(next(s for s in sessions["sessions"] if s["session_id"] == sid)["open_action"], turn["open_action"])
            self.assertEqual(session(ctx, large["session_id"])["state"]["memory"], state["memory"])

    def test_legacy_receipts_replay_without_adding_new_fields(self):
        with app() as ctx:
            ids = Ids()
            game = open_game(ctx, ids)
            sid = game["session_id"]
            info = session(ctx, sid)
            turn = FakeNarrator(7).commit(info["state"], info["content"])
            request = record(sid, ids(), game["revision"], turn)
            service.commit_turn(ctx, request)
            before = session(ctx, sid)
            for scope, key, retry in (
                (service.CREATE_SCOPE, "req_000001", lambda: open_game(ctx, Ids())),
                (sid, request["request_id"], lambda: service.commit_turn(ctx, request)),
            ):
                with self.subTest(scope=scope):
                    old = repo.idem_get(ctx.db(), scope, key)["response"]
                    del old["context_bytes"]
                    ctx.db().execute("UPDATE idempotency SET response=? WHERE scope=? AND request_id=?",
                                     (repo.pack(old), scope, key))
                    self.assertEqual(retry(), dict(old, replayed=True))
                    self.assertEqual(repo.idem_get(ctx.db(), scope, key)["response"], old)
                    self.assertEqual(session(ctx, sid), before)

    def test_legacy_replay_and_a_single_oversized_imported_boundary(self):
        with app() as ctx:
            ids = Ids()
            first = open_game(ctx, ids)
            sid = first["session_id"]
            # A receipt from a previous release may under-report its own size.
            row = repo.idem_get(ctx.db(), service.CREATE_SCOPE, "req_000001")["response"]
            row["context"]["safety"]["boundaries"] = ["旧边界" * 5000]
            ctx.db().execute("UPDATE idempotency SET response=? WHERE scope=? AND request_id=?",
                             (repo.pack(row), service.CREATE_SCOPE, "req_000001"))
            old = open_game(ctx, Ids())
            self.assert_blocked(old)
            self.assertTrue(old["replayed"])
            self.assertIn("context", service.get_context(ctx, dict(session_id=sid)))
            info = session(ctx, sid)
            state = info["state"]
            text = "核对旧档" * 3000
            state["safety"]["boundaries"] = [dict(id="b1", text=text, tags=["custom"], created_turn=1)]
            state["counters"]["next"]["boundary"] = 2
            doc = transfer.build(state, info["content"], [], {}, "test")
            restored = service.import_save(ctx, dict(request_id=ids(), data=doc))
            self.assert_blocked(restored)
            restored_sid = restored["session_id"]
            page = service.status(ctx, dict(session_id=restored_sid, level="boundaries"))
            self.assertEqual(page["oversized_index"], 0)
            self.assertEqual(page["oversized_id"], "b1")
            self.assertLessEqual(CX.size_of(page), CX.FULL_LIMIT)
            self.assertEqual(session(ctx, restored_sid)["state"]["safety"]["boundaries"][0]["text"], text)
            removed = service.set_boundary(ctx, dict(request_id=ids(), session_id=restored_sid, expected_revision=1,
                                                     action="remove", boundary_id="b1"))
            self.assertEqual(removed["context"]["safety"]["boundaries"], [])
            self.assertLessEqual(CX.size_of(removed), CX.FULL_LIMIT)

    def test_blocked_receipts_never_echo_oversized_legacy_metadata(self):
        with app() as ctx:
            ids = Ids()
            info = session(ctx, open_game(ctx, ids)["session_id"])
            state = info["state"]
            state["safety"]["boundaries"] = [
                dict(id="b1", text="核对重复项", tags=["custom"] * 5000, created_turn=1),
                dict(id="b2", text="另一条" * 5000, tags=["custom"], created_turn=1),
            ]
            state["counters"]["next"]["boundary"] = 3
            doc = transfer.build(state, info["content"], [], {}, "test")
            restored = service.import_save(ctx, dict(request_id=ids(), data=doc))
            self.assert_blocked(restored)
            sid = restored["session_id"]
            request = dict(session_id=sid, expected_revision=restored["revision"], request_id=ids(),
                           action="add", text="核对重复项")
            result = service.set_boundary(ctx, request)
            self.assert_blocked(result)
            self.assertFalse(result["changed"])
            self.assertEqual(result["boundary"]["id"], "b1")
            self.assertEqual(session(ctx, sid)["state"]["safety"], state["safety"])
            # Former versions could also cache the unabridged record and receipt.
            old = dict(result, boundary=state["safety"]["boundaries"][0], receipt="旧回执" * 5000)
            ctx.db().execute("UPDATE idempotency SET response=? WHERE scope=? AND request_id=?",
                             (repo.pack(old), sid, request["request_id"]))
            replay = service.set_boundary(ctx, request)
            self.assert_blocked(replay)
            self.assertTrue(replay["replayed"])
            self.assertFalse(replay["changed"])

    def test_exact_cap_and_rejected_record_leave_every_table_intact(self):
        with app() as ctx:
            ids = Ids()
            info = session(ctx, open_game(ctx, ids)["session_id"])
            state, content = info["state"], info["content"]
            boundaries = state["safety"]["boundaries"]
            for i in range(1, 107):
                boundaries.append(dict(id="b%d" % i, text=("%d" % i + fill(80, i))[:80], tags=["custom"], created_turn=1))
            # Grow in UTF-8 bytes up to the final possible compact projection.
            while True:
                entry = dict(id="b%d" % (len(boundaries) + 1), text="x" * 80, tags=["custom"], created_turn=1)
                boundaries.append(entry)
                if CX.full(state, content)["depth"] == "blocked":
                    break
                self.assertLess(len(boundaries), 205)
                entry["text"] = str(len(boundaries)).rjust(80, "x")
            for n in range(79, -1, -1):
                entry["text"] = "x" * n
                view = CX.full(state, content)
                if view["depth"] == "full":
                    break
            self.assertEqual(CX.size_of(view), CX.FULL_LIMIT)
            self.assertEqual(view["safety"]["boundaries"], [b["text"] for b in boundaries])
            entry["text"] += "x"
            self.assertEqual(CX.full(state, content)["depth"], "blocked")
            entry["text"] = entry["text"][:-1]
            state["counters"]["next"]["boundary"] = len(boundaries) + 1
            doc = transfer.build(state, content, [], {}, "test")
            imported = service.import_save(ctx, dict(request_id=ids(), data=doc))
            sid = imported["session_id"]
            self.assertEqual(imported["context_bytes"], CX.FULL_LIMIT)
            turn = FakeNarrator(7).commit(state, content, force_kind="continue")
            turn.update(summary=fill(100), open_action=fill(80))
            request = record(sid, ids(), imported["revision"], turn, turn)
            before = list(ctx.db().iterdump())
            with self.assertRaises(AppError) as err:
                service.commit_turn(ctx, request)
            self.assertEqual(err.exception.code, "SAFETY_BLOCK")
            self.assert_blocked(err.exception.extra)
            self.assertEqual(err.exception.extra["context_blocked"]["reason"], "proposed_record")
            self.assertEqual(list(ctx.db().iterdump()), before)
            self.assertEqual(service.get_context(ctx, dict(session_id=sid))["turn"], 1)
            # The new name can itself push a previously exact fit over budget.
            saved = service.save_slot(ctx, dict(request_id=ids(), session_id=sid, expected_revision=imported["revision"],
                                                name="核对临界点的存档名称"))
            self.assert_blocked(saved)
            self.assertEqual(saved["slot"]["version"], 1)
            self.assert_blocked(service.get_context(ctx, dict(session_id=sid)))
            self.assert_blocked(service.load_slot(ctx, dict(request_id=ids(), name=saved["slot"]["name"])))

            # Let a short first turn fit, then cross the limit on the last
            # item. The player needs to know which part to revise.
            state["safety"]["boundaries"] = boundaries[:-3]
            doc = transfer.build(state, content, [], {}, "test")
            other = service.import_save(ctx, dict(request_id=ids(), data=doc))
            short = dict(turn, summary="走", open_action="走")
            batch = record(other["session_id"], ids(), other["revision"], short, turn)
            before = list(ctx.db().iterdump())
            with self.assertRaises(AppError) as last:
                service.commit_turn(ctx, batch)
            self.assertEqual(last.exception.code, "SAFETY_BLOCK")
            self.assert_blocked(last.exception.extra)
            self.assertEqual(list(ctx.db().iterdump()), before)
            single = service.commit_turn(ctx, dict(batch, turns=[short]))
            self.assertEqual(single["turn"], other["turn"] + 1)
            self.assertEqual([e.details[0]["path"] for e in (err.exception, last.exception)], ["$.turns[0]", "$.turns[1]"])

    def test_crowded_merge_keeps_the_event_schedule_and_required_fields(self):
        with app() as ctx:
            game = Game(ctx, *CASTS[0])
            game.introduce(4, "major", True, 120, salt=5)
            game.introduce(4, "major", False, 120, salt=6)
            holders = [cid for cid in game.state()["state"]["characters"] if cid != "player"]
            for start in (0, 8):
                game.commit([dict(op="leverage_set", holder=holders[i % len(holders)], subject="player",
                                  basis_text=fill(120, i), origin=fill(60, 15 - i)) for i in range(start, start + 8)])
            for start in range(0, 120, 12):
                game.commit([dict(op="event_create", kind="opportunity", title=fill(40, i),
                                  participants=["player"], dedupe_key="test.%d" % i, in_minutes=4000)
                             for i in range(start, start + 12)])
            info = game.state()
            state, content = info["state"], info["content"]
            texts = [("%d" % i + fill(80, i))[:80] for i in range(24)]
            state["safety"]["boundaries"] = [dict(text=t) for t in texts]
            state["requests"]["prologue"] = True
            state["memory"]["prologue"] = fill(300, 9)
            state["memory"]["chapters"] = [dict(index=i, from_turn=20*i-19, to_turn=20*i, summary=fill(300, i)) for i in range(1, 9)]
            source = simulation.prologue_source(state)
            original = SS.digest(state)
            full = CX.full(state, content)
            self.assertLessEqual(CX.size_of(full), CX.FULL_LIMIT)
            self.assertEqual(CX.brief(state, content), full)
            self.assertEqual(full["safety"]["boundaries"], texts)
            self.assertEqual(full["prologue_merge"], source)
            self.assertEqual(full["chapters"][-1], state["memory"]["chapters"][-1]["summary"])
            self.assertEqual(full["world"]["rules"], [r["text"] for r in content["world"]["rules"]])
            self.assertEqual({lv["id"] for lv in full["leverage_all"]}, {lv["id"] for lv in SS.active_leverage(state)})
            self.assertTrue(full["player_facts"])
            now = CL.to_abs(state["clock"])
            pending = sorted((e for e in state["events"].values() if e["state"] == "pending"),
                             key=lambda e: (CL.to_abs(e["due"]), int(e["id"][1:])))
            self.assertEqual([(e["id"], e["in_minutes"], e["kind"], e.get("involves_player", False)) for e in full["events"]],
                             [(e["id"], CL.to_abs(e["due"])-now, e["kind"], "player" in e["participants"]) for e in pending])
            self.assertEqual(full["events"][0]["title"], pending[0]["title"])
            self.assertEqual(sum("title" not in e for e in full["events"]), full["event_titles_omitted"]["count"])
            self.assertEqual(SS.digest(state), original)

    def test_size_includes_its_field_and_due_ties_match_settlement(self):
        with app() as ctx:
            ids = Ids()
            result = open_game(ctx, ids)
            sid = result["session_id"]
            brief = service.get_context(ctx, {"session_id": sid})
            for response in (result, brief):
                context = response["context"]
                self.assertEqual(response["context_bytes"], CX.size_of(context))
                self.assertEqual(context["size_bytes"], CX.size_of({k: v for k, v in context.items() if k != "size_bytes"}))
            info = session(ctx, sid)
            state = info["state"]
            event = state["events"]["e2"]
            state["events"] = {eid: dict(event, id=eid, title=eid) for eid in ("e10", "e2")}
            self.assertEqual([e["id"] for e in CX.brief(state, info["content"])["due_soon"]], ["e2", "e10"])
            self.assertEqual([e["id"] for e in CX.full(state, info["content"])["events"]], ["e2", "e10"])


class FullContextBudgetTest(unittest.TestCase):
    def check(self, info, label):
        state, content = info["state"], info["content"]
        world = content["world"]
        full = CX.full(state, content)
        self.assertLessEqual(CX.size_of(full), CX.FULL_LIMIT, label)
        self.assertLessEqual(CX.size_of(CX.brief(state, content)), CX.BRIEF_LIMIT, label)
        player = state["player_id"]
        people = {cid for cid, c in state["characters"].items() if cid != player and c["tier"] in ("major", "supporting")}
        self.assertEqual({c["id"] for c in full["characters"]}, people, label)
        self.assertEqual(full["world"]["rules"], [r["text"] for r in world["rules"]], label)
        self.assertEqual([loc["id"] for loc in full["locations"]], [loc["id"] for loc in world["locations"]], label)
        pending = {e["id"] for e in state["events"].values() if e["state"] == "pending"}
        self.assertEqual({e["id"] for e in full["events"]}, pending, label)
        # Every active leverage is listed; only after every other step does what
        # touches no one on stage get cut, and the cut is counted.
        active = SS.active_leverage(state)
        listed = [lv["id"] for lv in full["leverage_all"]]
        omitted = full.get("leverage_omitted", {}).get("count", 0)
        self.assertLessEqual(set(listed), {lv["id"] for lv in active}, label)
        self.assertEqual(len(listed) + omitted, len(active), label)
        onstage = set(state["scene"]["present"])
        self.assertLessEqual({lv["id"] for lv in active if {lv["holder"], lv["subject"]} & onstage}, set(listed), label)
        with_player = {(e["from"], e["to"]) for e in state["relationships"].values() if player in (e["from"], e["to"]) and ({e["from"], e["to"]} - {player}) <= people}
        self.assertEqual({(e["from"], e["to"]) for e in full["relationships"] if player in (e["from"], e["to"])}, with_player, label)
        if state["memory"]["chapters"]:
            self.assertEqual(full["chapters"][-1], state["memory"]["chapters"][-1]["summary"], label)
        unused = [f for f in world["name_pools"]["family"] if f not in {c.get("family") for c in state["characters"].values()}]
        self.assertEqual(bool(full["name_pool"]["family_unused"]), bool(unused), label)
        on_stage = [c for c in full["characters"] if c["present"] and c["tier"] == "major"]
        if on_stage:
            # Someone on stage can always be played properly: pressure responses and boundaries.
            self.assertTrue(any("pressure_responses" in c.get("decision", {}) and "boundaries" in c.get("intimacy", {}) for c in on_stage), label)
        return full

    def _open_cast(self, ctx, world_id, combo_id, mode):
        # A locked cast can require a different player from the world's
        # default (DATA_CONTRACTS 3). Check that refusal before exercising
        # the same cast with its compatible player. Keep the seed and mode.
        pack = STORE.world(world_id)
        combo = next(c for c in pack["cast_combos"] if c["id"] == combo_id)
        men = [p for p in pack["player_identities"] if p["gender"] in ("male", "any")]
        male_fits = any(p["social_position"] in combo["player_positions"] and
                        (not combo.get("identity_ids") or p["id"] in combo["identity_ids"]) for p in men)
        all_male = all(t["gender"] == "male" for t in pack["character_templates"] if t["id"] in combo["slots"])
        if men and (all_male or not male_fits):
            with self.assertRaises(AppError) as caught:
                Game(ctx, world_id, combo_id, mode)
            self.assertEqual(caught.exception.code, "NO_MATCH")
            self.assertEqual(ctx.db().execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 0)
            return Game(ctx, world_id, combo_id, mode, player_gender="female")
        return Game(ctx, world_id, combo_id, mode)

    def test_the_heaviest_casts_with_newcomers_stay_within_budget(self):
        for world_id, combo_id in SWEPT:
            for mode in ("pressure", "daily"):
                with app() as ctx:
                    game = self._open_cast(ctx, world_id, combo_id, mode)
                    label = (world_id, combo_id, mode)
                    info = game.state()
                    self.assertEqual(info["state"]["opening"]["combo_id"], combo_id, label)
                    self.assertEqual(info["state"]["mode"], mode, label)
                    self.check(info, label + ("opening",))
                    game.introduce(2, "major", True, 30, salt=1)
                    game.introduce(3, "major", False, 30, salt=2)
                    game.introduce(3, "supporting", False, 30, salt=3)
                    for turn in range(40):
                        game.play(1)
                        self.check(game.state(), label + (turn,))

    def test_a_crowded_scene_of_long_cards_still_fits(self):
        world_id, combo_id = CASTS[0]
        with app() as ctx:
            game = Game(ctx, world_id, combo_id)
            game.introduce(4, "major", True, 120, salt=5)
            game.introduce(4, "major", False, 120, salt=6)
            full = self.check(game.state(), "crowd")
            details = [c.get("detail") for c in full["characters"]]
            self.assertIn("roster", details)
            game.play(10)
            self.check(game.state(), "crowd after play")

    def test_nothing_is_cut_while_there_is_room(self):
        with app() as ctx:
            game = Game(ctx, "harbor_night_shift", "combo_tower_night", "daily", 3)
            info = game.state()
            full = CX.full(info["state"], info["content"])
            self.assertLess(CX.size_of(full), CX.FULL_LIMIT)
            self.assertTrue(all("detail" not in c for c in full["characters"]))
            self.assertTrue(all("detail" in loc for loc in full["locations"]))
            self.assertTrue(all("name" in npc for npc in full["present_npcs"]))
            self.assertTrue(full["world"].get("scene_ideas"))
            self.assertTrue(full.get("standby_cast"))
            compact = CX._card_compact(full["characters"][0])
            self.assertIn("appearance", compact)
            self.assertIn("voices", compact)

    def test_side_details_go_before_the_cards_on_stage_shrink(self):
        # Long cards on stage: nearby, sample lines and edges between NPCs go
        # first; the people on stage are cut only after that.
        with app() as ctx:
            game = Game(ctx, CASTS[0][0], CASTS[0][1])
            game.introduce(2, "major", True, 120, salt=7)
            info = game.state()
            state = info["state"]
            full = self.check(info, "long cards on stage")
            on_stage = [c for c in full["characters"] if c["present"]]
            self.assertTrue(any("detail" in c for c in on_stage))
            # Before a card on stage shrinks, the brief line of everyone with a
            # card loses what the card already says; mood stays.
            carded = {c["id"] for c in full["characters"]}
            for npc in full["present_npcs"]:
                if npc["id"] in carded:
                    self.assertLessEqual(set(npc), {"id", "mood", "conditions"})
                    self.assertEqual(npc["mood"], state["characters"][npc["id"]]["status"]["mood"])
            self.assertNotIn("nearby", full)
            self.assertTrue(all("line" not in item for item in full["background"]))
            player = state["player_id"]
            self.assertTrue(all(player in (e["from"], e["to"]) for e in full["relationships"]))

    def test_many_people_holding_much_leverage_still_fit(self):
        # Found by fuzzing: many important people and active leverage overflow the
        # full-context budget. The leverage touching someone on stage stays and
        # offstage leverage is trimmed last with leverage_omitted counted.
        with app() as ctx:
            game = Game(ctx, CASTS[0][0], CASTS[0][1])
            game.introduce(4, "major", True, 40, salt=8)
            game.introduce(4, "major", False, 120, salt=9)
            state = game.state()["state"]
            player = state["player_id"]
            here = sorted(cid for cid in state["scene"]["present"] if cid != player)
            away = sorted(cid for cid in state["characters"] if cid not in state["scene"]["present"])
            # Like the game the fuzzer found: a dozen touching people on stage,
            # the rest held between people elsewhere.
            pairs = ([(a, b) for a in here for b in away][:12] + [(a, b) for a in away for b in away if a != b] * 10)[:280]
            for start in range(0, len(pairs), 12):
                ops = [{"op": "leverage_set", "holder": a, "subject": b, "basis_text": "%s欠着一笔说不得的账" % fill(6, start + i), "origin": "账本"} for i, (a, b) in enumerate(pairs[start : start + 12])]
                game.commit(ops + [{"op": "npc_action", "npc_id": here[0], "action": "翻了一页账本"}])
            info = game.state()
            self.assertGreaterEqual(len(SS.active_leverage(info["state"])), 60)
            full = self.check(info, "leverage")
            self.assertGreater(full["leverage_omitted"]["count"], 0)
            brief = CX.brief(info["state"], info["content"])
            self.assertTrue(brief["safety"]["leverage"])
            self.assertNotIn("leverage", full["safety"])
            onstage = [lv["id"] for lv in brief["safety"]["leverage"]]
            self.assertEqual([lv["id"] for lv in full["leverage_all"][: len(onstage)]], onstage)

    def test_the_full_context_does_not_repeat_the_brief_lists(self):
        # known_facts and due_soon are the head of player_facts and events.
        with app() as ctx:
            game = Game(ctx, "harbor_night_shift", "combo_tower_night", "pressure", 3)
            info = game.state()
            brief = CX.brief(info["state"], info["content"])
            full = CX.full(info["state"], info["content"])
            self.assertTrue(brief["known_facts"] and brief["due_soon"])
            self.assertNotIn("known_facts", full)
            self.assertNotIn("due_soon", full)
            self.assertEqual(full["player_facts"][: len(brief["known_facts"])], brief["known_facts"])
            self.assertEqual(full["events"][: len(brief["due_soon"])], brief["due_soon"])

    def test_preferences_include_npc_gender_preference(self):
        with app() as ctx:
            ids = Ids()
            opened = service.new_game(
                ctx,
                {
                    "request_id": ids(),
                    "mode": "daily",
                    "seed": 3,
                    "include_drafts": True,
                    "locks": {"world_id": "harbor_night_shift"},
                    "npc_gender_preference": "mostly_female",
                },
            )
            sid = opened["session_id"]
            self.assertEqual(opened["context"]["preferences"]["npc_gender_preference"], "mostly_female")
            brief = service.get_context(ctx, {"session_id": sid, "depth": "brief"})["context"]
            self.assertEqual(brief["preferences"]["npc_gender_preference"], "mostly_female")
            self.assertLessEqual(CX.size_of(brief), CX.BRIEF_LIMIT)
            updated = service.set_preferences(
                ctx,
                {"session_id": sid, "request_id": ids(), "expected_revision": opened["revision"], "npc_gender_preference": "mixed"},
            )
            self.assertEqual(updated["context"]["preferences"]["npc_gender_preference"], "mixed")
            full = service.get_context(ctx, {"session_id": sid, "depth": "full"})["context"]
            self.assertEqual(full["preferences"]["npc_gender_preference"], "mixed")
            self.assertLessEqual(CX.size_of(full), CX.FULL_LIMIT)

    def test_present_supporting_npc_projects_without_stance_key_error(self):
        with app() as ctx:
            game = Game(ctx, "harbor_night_shift", "combo_tower_night", "daily", 3)
            game.introduce(1, "supporting", True, 30, salt=11)
            info = game.state()
            state, content = info["state"], info["content"]
            brief = CX.brief(state, content)
            full = CX.full(state, content)
            sup_brief = next(n for n in brief["present_npcs"] if n["id"] == "guest_supporting_11_0")
            self.assertIn("goal", sup_brief)
            self.assertNotIn("stance", sup_brief)
            sup_full = next(c for c in full["characters"] if c["id"] == "guest_supporting_11_0")
            self.assertEqual(sup_full["tier"], "supporting")
            self.assertNotIn("relationship_stance", sup_full["decision"])
            self.assertEqual(full["size_bytes"], CX.size_of({k: v for k, v in full.items() if k != "size_bytes"}))
            for level in ("brief", "detail", "debug"):
                out = service.status(ctx, {"session_id": game.sid, "level": level})
                self.assertEqual(out["level"], level)

    def test_dead_drop_goal_removed_and_brief_fit_trims_lists_cleanly(self):
        self.assertFalse(hasattr(CX, "_drop_goal"))
        sample = {
            "known_facts": [{"id": "f%d" % i, "text": fill(30, i)} for i in range(6)],
            "recent": [fill(30, i) for i in range(4)],
            "keep": {"a": 1},
        }
        limit = 220
        CX._fit(sample, limit, ("known_facts", "recent"))
        self.assertLessEqual(CX.size_of(sample), limit)
        self.assertEqual(sample["size_bytes"], CX.size_of({k: v for k, v in sample.items() if k != "size_bytes"}))
        self.assertEqual(sample["keep"], {"a": 1})
        self.assertEqual(sample["known_facts"], [])

    def test_active_leverage_retains_basis_and_origin_without_player_status_leak(self):
        with app() as ctx:
            game = Game(ctx, "harbor_night_shift", "combo_tower_night", "pressure", 5)
            npc = next(cid for cid in game.state()["state"]["scene"]["present"] if cid != "player")
            game.commit(
                [
                    {"op": "leverage_set", "holder": "player", "subject": npc, "basis_text": "玩家握有私调库银的亲笔手谕", "origin": "暗格搜获"},
                    {"op": "leverage_set", "holder": npc, "subject": "player", "basis_text": "玩家曾深夜独自进出旧档案室", "origin": "监控誊抄"},
                ],
                mode="result",
                authorized=True,
            )
            # Push 36 unrelated player-known facts across 9 turns so the leverage fact falls out of player_facts(30).
            for turn_idx in range(9):
                ops = [
                    {
                        "op": "add_fact",
                        "key": "noise.%d.%d" % (turn_idx, j),
                        "text": "码头第%d批货单核验记录%d" % (turn_idx, j),
                        "visibility": "public",
                        "origin": "observed",
                    }
                    for j in range(4)
                ]
                game.commit(ops)
            info = game.state()
            full = CX.full(info["state"], info["content"])
            brief = CX.brief(info["state"], info["content"])
            pf_ids = {f["id"] for f in full["player_facts"]}
            by_holder = {lv["holder"]: lv for lv in full["leverage_all"] if {lv["holder"], lv["subject"]} == {"player", npc}}
            self.assertNotIn(by_holder["player"]["basis_fact_id"], pf_ids)
            self.assertEqual(by_holder["player"]["basis"], "玩家握有私调库银的亲笔手谕")
            self.assertEqual(by_holder["player"]["origin"], "暗格搜获")
            self.assertEqual(by_holder[npc]["basis"], "玩家曾深夜独自进出旧档案室")
            self.assertEqual(by_holder[npc]["origin"], "监控誊抄")
            brief_by_holder = {lv["holder"]: lv for lv in brief["safety"]["leverage"] if {lv["holder"], lv["subject"]} == {"player", npc}}
            self.assertEqual(brief_by_holder["player"]["basis"], "玩家握有私调库银的亲笔手谕")
            self.assertEqual(brief_by_holder[npc]["basis"], "玩家曾深夜独自进出旧档案室")
            # Player-facing status (brief & detail) must never spoil unknown dark leverage.
            st_brief = service.status(ctx, {"session_id": game.sid, "level": "brief"})
            self.assertNotIn("手里有你的把柄", "\n".join(st_brief["lines"]))
            st_detail = service.status(ctx, {"session_id": game.sid, "level": "detail"})
            flat_detail = "\n".join(item for sec in st_detail["sections"] for item in sec["items"])
            self.assertNotIn("旧档案室", flat_detail)
            self.assertNotIn("手里有你的把柄", flat_detail)

    def test_crowded_scene_over_32kb_preserves_voice_and_can_act_on_present_roster_majors(self):
        world_id, combo_id = CASTS[0]
        with app() as ctx:
            game = Game(ctx, world_id, combo_id)
            game.introduce(6, "major", True, 120, salt=21)
            game.introduce(2, "major", False, 120, salt=22)
            secondary = "guest_major_21_0"
            rev = game.state()["revision"]
            service.set_preferences(
                ctx,
                {"session_id": game.sid, "request_id": game.ids(), "expected_revision": rev, "voice": {"npc_id": secondary, "voice": "inner"}},
            )
            lead = next(cid for cid in game.state()["state"]["scene"]["present"] if cid not in ("player", secondary))
            extra_events = [
                {
                    "op": "event_create",
                    "kind": "rumor",
                    "title": fill(36, 40 + idx),
                    "text": fill(110, 60 + idx),
                    "participants": [lead],
                    "in_minutes": 60 + idx * 10,
                    "dedupe_key": "crowd.rumor.e%d" % idx,
                }
                for idx in range(14)
            ]
            game.commit(
                [
                    {"op": "npc_action", "npc_id": secondary, "action": "当众摔下账册封条", "significant": True, "kind": "provoke"},
                    {"op": "npc_response", "npc_id": lead, "response": "partial", "note": "伸手按住封条"},
                ]
                + extra_events,
                mode="attempt",
                acts_on=[lead],
            )
            full = self.check(game.state(), "crowded voice & can_act")
            sec_card = next(c for c in full["characters"] if c["id"] == secondary)
            self.assertEqual(sec_card.get("detail"), "roster")
            self.assertEqual(sec_card.get("voice"), "inner")
            self.assertIs(sec_card.get("can_act"), False)
            self.assertIn("age", sec_card)
            self.assertIn("gender", sec_card)
            absent_card = next(c for c in full["characters"] if not c["present"])
            self.assertEqual(absent_card.get("detail"), "roster")
            self.assertNotIn("voice", absent_card)
            self.assertNotIn("can_act", absent_card)


if __name__ == "__main__":
    unittest.main()

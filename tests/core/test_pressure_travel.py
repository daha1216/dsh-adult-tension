"""The next act cannot put the player in two places or reveal an unstarted crisis."""

from copy import deepcopy
import unittest

import _bootstrap  # noqa: F401
from adult_tension.application import service
from adult_tension.domain import clock, director, simulation
from adult_tension.projections import context, report_html, status
from helpers.domain import apply, commit, content, new_state, npcs
from helpers.service import Ids, app, open_game, record, session


def finish(state):
    return [dict(op="event_resolve", event_id=key, note="本幕处理完毕。",
                 outcome="surfaced" if ev["kind"] == "foreshadow" else "fulfilled")
            for key, ev in state["events"].items() if ev["state"] == "pending"] + [
        dict(op="npc_action", npc_id=npcs(state)[0], action="核对交接记录。")]


def move(state, lid):
    return [dict(op="move", character_id=k, location_id=lid) for k in npcs(state) + ["player"]]


class PressureTravelTest(unittest.TestCase):
    def setUp(self):
        self.data = content()
        self.world = self.data["world"]
        self.state, _ = new_state("pressure", seed=14)

    def assert_lead(self, state, lead):
        self.assertEqual(state["mode"], "pressure")
        self.assertIsNone(state["pressure"])
        arc = state["counters"]["pressure_arc"]
        self.assertEqual((arc["act"], arc["used_ids"]), (1, ["p_injury_coverup"]))
        self.assertFalse(state["requests"]["twist_offer"])
        self.assertFalse(any(e["state"] == "pending" for e in state["events"].values()))
        self.assertFalse(any(f["key"].startswith("pressure.p_typhoon.") for f in state["facts"].values()))
        for view in (context.full, context.brief):
            value = view(state, self.data)
            self.assertNotIn("pressure", value)
            self.assertIn(lead, value["plot_hooks"][1])
            self.assertIn(lead, str(value["director_cue"]))
            self.assertNotIn("台风", str(value["director_cue"]))
        self.assertIn(lead, str(status.lines(state, self.data)))
        self.assertIn(lead, str(status.detail_sections(state, self.data)))

    def test_travel_does_not_reroll_or_create_events_before_arrival(self):
        state, _ = apply(self.state, commit("result", finish(self.state), player_authorized=True))
        lead = "七号泊位"
        self.assert_lead(state, lead)
        later, _ = apply(state, commit("wait", [dict(op="advance_time", minutes=1441),
                                                dict(op="npc_action", npc_id=npcs(state)[0], action="看了看窗外。")]))
        self.assert_lead(later, lead)
        detour, _ = apply(later, commit("result", move(later, "container_yard"), player_authorized=True,
                                       chapter_summary="天已经亮了，几人仍在等消息。"))
        self.assert_lead(detour, lead)
        arrived, _ = apply(detour, commit("result", move(detour, "berth_7"), player_authorized=True))
        self.assertEqual(arrived["pressure"]["id"], "p_typhoon")
        self.assertEqual(arrived["counters"]["pressure_arc"]["act"], 2)
        p = next(x for x in self.world["pressures"] if x["id"] == "p_typhoon")
        pending = [e for e in arrived["events"].values() if e["state"] == "pending"]
        self.assertEqual(len(pending), 3)
        near = next(e for e in pending if e["tier"] == "near")
        self.assertEqual(near["due"], clock.add_minutes(arrived["clock"], p["near"]["deadline_minutes"]))
        self.assertTrue(all(e["created_turn"] == arrived["turn"] for e in pending))
        facts = [f for f in arrived["facts"].values() if f["key"] == "pressure.p_typhoon.trigger"]
        self.assertEqual([f["location_id"] for f in facts], ["berth_7"])
        self.assertEqual(set(facts[0]["known_by"]), set(arrived["scene"]["present"]))

    def test_report_keeps_the_deadline_when_the_next_act_starts_after_midnight(self):
        gap, _ = apply(self.state, commit("result", finish(self.state), player_authorized=True))
        self.assertNotIn("台风提前转向·近期", report_html.render_report_html(gap, kind="all"))
        for site in ("container_yard", "berth_7"):
            gap, _ = apply(gap, commit("result", move(gap, site), player_authorized=True))
        self.assertEqual(gap["clock"], {"day": 1, "minute": 69})
        before = deepcopy(gap)
        poster = report_html.render_report_html(gap, kind="all")
        self.assertIn("台风提前转向·近期（第一天 16:09 到期，余约 15 小时）", poster)
        self.assertNotIn("风眼预计明天中午", poster)
        self.assertEqual(gap, before)
        later, _ = apply(gap, commit("wait", [dict(op="advance_time", minutes=60),
                                             dict(op="npc_action", npc_id=npcs(gap)[0], action="关上窗。")]))
        poster = report_html.render_report_html(later, kind="all")
        self.assertIn("台风提前转向·近期（第一天 16:09 到期，余约 14 小时）", poster)
        self.assertIn("事发时的消息", poster)
        self.assertNotIn("台风提前转向·眼前（", poster)

    def test_gap_across_day_keeps_the_direction_under_budget_pressure(self):
        state, _ = apply(self.state, commit("result", finish(self.state), player_authorized=True))
        self.assertFalse(simulation.settlement_requests(state, {"crossed_day": True}, state["turn"] + 1)["twist_offer"])
        for n in (17, 95, 140):
            state["safety"]["boundaries"] = [
                dict(text=("第%d条" % i + "请保留选择。" * 17)[:80], tags=["bodily_harm"]) for i in range(n)
            ]
            for view in (context.brief, context.full):
                result = view(state, self.data)
                if n == 140:
                    self.assertEqual(result["depth"], "blocked")
                    self.assertNotIn("七号泊位", str(result))
                    continue
                self.assertIn("七号泊位", result["director_cue"][0])
                self.assertEqual(len(result["safety"]["boundaries"]), n)
                self.assertNotIn("台风", str(result["director_cue"]))
        state["safety"]["boundaries"] = [dict(text="不想谈码头", tags=["custom"])]
        self.assertIsNone(director.pressure_lead(state, self.world))
        self.assertNotIn("七号泊位", str(context.brief(state, self.data)["director_cue"]))

    def test_exclusions_and_missing_witness_do_not_disclose_or_move_anyone(self):
        world = deepcopy(self.world)
        p = next(item for item in world["pressures"] if item["id"] == "p_typhoon")
        who = npcs(self.state)[0]
        p["leverage"] = dict(holder=who, subject="player", basis="信封里有单独签的欠条。")
        world["pressures"] = [p]
        self.state["opening"]["conditions"]["excludes"]["location_ids"] = ["berth_7"]
        for event in self.state["events"].values():
            event.update(state="resolved", outcome="fulfilled", resolved_turn=1)
        start = deepcopy(self.state)
        simulation.finalize_requests(start, world, False, None)
        self.assertIn("控制", director.pressure_lead(start, world))
        self.assertNotIn("七号泊位", director.pressure_lead(start, world))
        self.assertNotIn("欠条", str(start))
        self.assertEqual(start["scene"], self.state["scene"])
        self.assertEqual(start["leverage"], self.state["leverage"])
        paused = deepcopy(start)
        paused["safety"]["paused"] = True
        self.assertIsNone(director.pressure_lead(paused, world))
        self.assertFalse(director.advance_pressure_arc(paused, world))
        start["scene"]["location_id"] = "control_tower"
        start["scene"]["present"] = ["player"]
        start["characters"]["player"]["status"]["location_id"] = "control_tower"
        self.assertFalse(director.advance_pressure_arc(start, world))
        self.assertIn("到场", director.pressure_lead(start, world))
        self.assertNotIn("欠条", str(start))
        start["scene"]["present"].append(who)
        start["characters"][who]["status"]["location_id"] = "control_tower"
        self.assertTrue(director.advance_pressure_arc(start, world))
        self.assertEqual(start["pressure"]["id"], p["id"])
        self.assertIn("欠条", str(start["facts"]))

    def test_save_import_retry_and_undo_restore_the_same_direction(self):
        with app() as ctx:
            ids = Ids()
            game = open_game(ctx, ids, seed=14)
            sid = game["session_id"]
            state = session(ctx, sid)["state"]
            end = commit("result", finish(state), player_authorized=True)
            packet = record(sid, ids(), game["revision"], end)
            done = service.commit_turn(ctx, packet)
            self.assertTrue(service.commit_turn(ctx, packet)["replayed"])
            self.assert_lead(session(ctx, sid)["state"], "七号泊位")
            service.save_slot(ctx, dict(session_id=sid, request_id=ids(), expected_revision=done["revision"], name="接班"))
            path = service.export_save(ctx, dict(slot="接班"))["path"]
            later = service.import_save(ctx, dict(request_id=ids(), path=path))
            copy_id = later["session_id"]
            previous = session(ctx, copy_id)["state"]
            self.assert_lead(previous, "七号泊位")
            travel = commit("result", move(previous, "berth_7"), player_authorized=True)
            after = service.commit_turn(ctx, record(copy_id, ids(), later["revision"], travel))
            self.assertEqual(session(ctx, copy_id)["state"]["pressure"]["id"], "p_typhoon")
            service.undo_turn(ctx, dict(session_id=copy_id, request_id=ids(), expected_revision=after["revision"]))
            self.assert_lead(session(ctx, copy_id)["state"], "七号泊位")
            self.assert_lead(session(ctx, sid)["state"], "七号泊位")

    def test_early_epilogue_uses_actual_count_including_previous_generated_plaques(self):
        for n, expected in ((1, "一幕"), (2, "两幕"), (3, "三幕")):
            state = deepcopy(self.state)
            world = dict(self.world, pressures=[])
            for e in state["events"].values():
                e.update(state="resolved", outcome="fulfilled", resolved_turn=state["turn"])
            state["counters"]["pressure_arc"] = dict(act=n, used_ids=[state["pressure"]["id"]])
            self.assertTrue(director.advance_pressure_arc(state, world))
            plaque = state["epilogue_plaque"]
            self.assertIn(expected, plaque["title"])
            self.assertIn(expected, plaque["summary"])
            self.assertIn(expected, str(director.build_cues(state, world)))
            brief = context.brief(state, self.data)["epilogue_plaque"]
            self.assertEqual(brief["bonds"], plaque["characters"])
            self.assertNotIn("characters", brief)
            self.assertEqual(context.full(state, self.data)["epilogue_plaque"], plaque)
            custom = dict(plaque, characters=[{"name": "独立的旧版评语"}])
            self.assertEqual(context.brief(dict(state, epilogue_plaque=custom), self.data)["epilogue_plaque"], custom)
            if n == 3:
                continue
            plaque.update(title="《港口夜班》三幕终局铭牌",
                          summary="连环三幕危机尽数渡过，悬顶的时限已然解除；此后昼夜流转，皆归自由日后谈。")
            frozen = deepcopy(state)
            self.assertIn(expected, context.full(state, self.data)["epilogue_plaque"]["title"])
            self.assertIn(expected, str(status.detail_sections(state, self.data)))
            self.assertIn("《港口夜班》" + expected + "终局铭牌", report_html.render_report_html(state, kind="all"))
            self.assertEqual(state, frozen)
            authored = dict(plaque, title="三幕戏的第一夜", summary="第一场。")
            self.assertEqual(director.visible_plaque(authored), authored)

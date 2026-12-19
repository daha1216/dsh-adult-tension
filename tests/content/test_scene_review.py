"""Real candidate planning, exact replay and false-positive controls for --scenes."""

import contextlib
import copy
import io
import json
from pathlib import Path
import unittest

import _bootstrap  # noqa: F401
from adult_tension.domain import opening, opening_checks
from helpers.domain import STORE
from helpers.fs import temp_dir
import review_world as review


class SceneReviewTest(unittest.TestCase):
    def setUp(self):
        self.pack = copy.deepcopy(STORE.world("mending_market"))

    def findings(self, *groups):
        return [f for f in review.scene_review(self.pack)["findings"] if f["group"] in groups]

    def replay(self, finding):
        request = finding["example"].copy()
        seed = request.pop("seed")
        state, result = opening.build(self.pack, seed, opening.normalize_conditions(request),
                                      STORE.index()["content_version"])
        self.assertFalse(opening_checks.check_opening(state, self.pack, result))
        self.assertEqual(state["opening"]["mode"], request["mode"])
        for key, value in request["locks"].items():
            self.assertEqual(state["opening"][key], value)
        self.assertIn(state["scene"]["location_id"], finding["places"])
        return state, result

    def test_shared_meetings_replay_at_each_site_and_skip_hidden_daily_meetings(self):
        report = review.scene_review(self.pack)
        rows = {row["path"]: row for row in report["shared_meetings"]}
        path = "$.cast_combos[0].stakes.meeting_reason"
        self.assertEqual(set(rows[path]["locations"]), {"greenhouse", "pharmacy"})
        self.assertLess(len(rows), len(self.pack["cast_combos"]))
        for row in rows.values():
            self.assertGreater(len(row["locations"]), 1)
            for place, sample in row["locations"].items():
                state, opened = self.replay(dict(example=sample["example"], places=[place]))
                bindings = {key: opening.binding(c) for key, c in state["characters"].items()}
                self.assertEqual(opened["tension"]["meeting_reason"], opening.render(row["text"], bindings))

        self.pack["cast_combos"][0]["meeting_pressure_only"] = True
        hidden = next(r for r in review.scene_review(self.pack)["shared_meetings"] if r["path"] == path)
        for place, sample in hidden["locations"].items():
            self.assertLess(sample["cases"], rows[path]["locations"][place]["cases"])
            state, _ = self.replay(dict(example=sample["example"], places=[place]))
            self.assertEqual(state["opening"]["mode"], "pressure")

    def test_background_lines_are_separate_from_public_meetings_and_can_be_remote(self):
        self.pack = copy.deepcopy(STORE.world("rocket_turbopump_valve_jam_crisis"))
        speaker = next(b for b in self.pack["background_cast"] if b["id"] == "bg_pad_control_officer")
        speaker["line"] = "{npc.name}按广播麦说还剩最后四十秒。"
        report = review.scene_review(self.pack)
        self.assertEqual(len(report["background_lines"]), len(self.pack["background_cast"]))
        cue = next(v for v in report["background_lines"] if v["id"] == speaker["id"])
        self.assertEqual(cue["text"], speaker["line"])
        self.assertEqual(cue["location_id"], speaker["location_ids"][0])
        self.assertEqual(cue["example"]["mode"], "daily")
        self.assertNotIn(cue["path"], {f["path"] for f in report["findings"]})
        local, _ = self.replay(dict(example=cue["example"], places=[cue["location_id"]]))
        self.assertIn("四十秒", local["characters"][speaker["id"]]["line"])
        remote, _ = opening.build(self.pack, 1, opening.normalize_conditions({"mode": "daily"}),
                                  STORE.index()["content_version"])
        person = remote["characters"][speaker["id"]]
        self.assertNotEqual(remote["scene"]["location_id"], person["status"]["location_id"])
        self.assertNotIn(speaker["id"], remote["scene"]["present"])
        self.assertIn("四十秒", person["line"])
        self.assertFalse(remote["events"])

    def test_daily_title_can_name_a_setting_or_just_a_destination(self):
        activity = next(a for a in self.pack["daily_activities"] if a["id"] == "a_trade_mended")
        activity["title"] = "药房核对药单"
        finding = next(f for f in self.findings("place") if f["text"] == activity["title"])
        self.assertEqual((finding["kind"], finding["places"]), ("daily.title", ["market_wall"]))
        self.assertEqual(self.replay(finding)[0]["opening"]["activity_id"], activity["id"])
        for title in ("给药房送药之前核对药单", "药房送来的旧药单", "去药房取药"):
            activity["title"] = title
            self.assertNotIn(title, [f["text"] for f in self.findings("place")])

    def test_wrong_site_and_unnecessary_entry_are_opposite_subsets(self):
        pressure = next(p for p in self.pack["pressures"] if p["id"] == "p_medicine")
        pressure["trigger"] = "你站在药房里，掌柜把药单拍上柜台。"
        pressure["choice"] = "赶往药房找掌柜，还是托人带话？"
        pressure["exits"][0]["option"] = "请掌柜进药房查账"
        saved = copy.deepcopy(self.pack)
        found = {f["text"]: f for f in self.findings("place", "return")}
        here, there = found[pressure["trigger"]], found[pressure["choice"]]
        self.assertEqual((here["group"], here["places"]), ("place", ["market_wall"]))
        self.assertEqual((there["group"], there["places"]), ("return", ["pharmacy"]))
        self.assertNotIn(pressure["exits"][0]["option"], found)
        self.assertEqual(self.pack, saved)
        for f in (here, there):
            self.assertEqual(self.replay(f)[0]["opening"]["pressure_id"], "p_medicine")

    def test_action_before_conditional_quote_is_current_but_observation_is_remote(self):
        beat = self.pack["daily_activities"][0]["beats"]
        beat[0] = "你站在药房里，拿着钥匙说：“要是下雨，就晚些走。”"
        self.assertIn(beat[0], [f["text"] for f in self.findings("place")])
        for text in ("昨日你站在药房里。", "隔着门看见药房里有人走动。", "如果被困在药房里，就敲门。",
                     "药房里传来轻轻的脚步声。"):
            beat[0] = text
            self.assertNotIn(text, [f["text"] for f in self.findings("place")])

    def test_daily_card_cues_and_pressure_only_material(self):
        pack = self.pack = copy.deepcopy(STORE.world("rocket_turbopump_valve_jam_crisis"))
        role = pack["character_templates"][0]
        role["situation"]["trigger"] = "阀门卡死，距离点火倒计时只剩四十秒。"
        engine = next(t for t in pack["tension_engines"] if t.get("pressure_only"))
        combo = next(c for c in pack["cast_combos"] if c.get("meeting_pressure_only"))
        engine["text"] = "油管已经爆裂，只剩三十秒。"
        combo["stakes"]["meeting_reason"] = "倒计时开始，只剩二十秒。"
        findings = self.findings("timer", "incident")
        marked = [f for f in findings if f["text"] == role["situation"]["trigger"]]
        self.assertEqual({f["group"] for f in marked}, {"timer", "incident"})
        for f in marked:
            state, _ = self.replay(f)
            self.assertEqual(f["cases"], f["daily"])
            self.assertIn(role["id"], state["scene"]["present"])
            self.assertFalse(state["events"])
        texts = [f["text"] for f in findings]
        self.assertNotIn(engine["text"], texts)
        self.assertNotIn(combo["stakes"]["meeting_reason"], texts)
        role["situation"]["trigger"] = "担心阀门卡死。模拟片长四十秒，每隔三分钟记一次读数。"
        self.assertNotIn(role["situation"]["trigger"], [f["text"] for f in self.findings("timer", "incident")])

    def test_fallback_rule_is_associated_only_with_the_combos_that_use_it(self):
        self.pack = copy.deepcopy(STORE.world("chaebol_heiress_vault_hostage"))
        combos = self.pack["cast_combos"]
        rule_id = next(c["daily_tension_rule_id"] for c in combos if c.get("daily_tension_rule_id"))
        rule = next(r for r in self.pack["rules"] if r["id"] == rule_id)
        rule["text"] = "卷闸门突然卡死，只剩三分钟。"
        clue = next(f for f in self.findings("timer") if f["text"] == rule["text"])
        allowed = {c["id"] for c in combos if c.get("daily_tension_rule_id") == rule_id}
        state, opened = self.replay(clue)
        self.assertIn(state["opening"]["combo_id"], allowed)
        self.assertEqual(opened["tension"]["engines"], [rule["text"]])
        self.assertEqual(state["opening"]["mode"], "daily")

    def test_shared_action_needs_a_common_hook_and_real_words(self):
        first, other = self.pack["daily_activities"][:2]
        hook = next(h for h in self.pack["hooks"] if h["id"] == "h_lift_help")
        first["beats"][0] = "摊主把那枚带着旧刀痕的铜烟嘴递到你手心。"
        other["beats"][0] = first["beats"][0]
        hook["text"] = "摊主把那枚带着旧刀痕的铜烟嘴，递到你手心！"
        pairs = self.findings("repeat", "fragment")
        common = next(f for f in pairs if f["text"] == first["beats"][0] and f["second_text"] == hook["text"])
        self.assertEqual(common["group"], "repeat")
        self.assertEqual(self.replay(common)[0]["opening"]["hook_id"], hook["id"])
        self.assertFalse(any(p["text"] == p["second_text"] == first["beats"][0] for p in pairs))
        hook["text"] = "那枚带着旧刀痕的铜烟嘴递到你手心后，他终于肯把当年的旧事重新讲一遍。"
        self.assertTrue(any(f["second_text"] == hook["text"] for f in self.findings("fragment")))
        hook["text"] = other["beats"][0] = first["beats"][0] = "{player.title}给{player.title}写信。"
        self.assertFalse(any(f["text"] == hook["text"] for f in self.findings("repeat", "fragment")))

    def test_cli_keeps_editorial_findings_advisory_and_rejects_invalid_input(self):
        def run(path):
            with contextlib.redirect_stdout(io.StringIO()) as stdout:
                status = review.main([str(path), "--scenes", "--json"])
            return status, json.loads(stdout.getvalue())

        with temp_dir() as tmp:
            path = Path(tmp, "mending_market.json")
            raw = review.compiler.read_json(str(review.source_path("mending_market")))
            raw["daily_activities"][0]["beats"][0] = "你站在药房里，听见铜铃声。"
            original = json.dumps(raw, ensure_ascii=False).encode()
            path.write_bytes(original)
            status, report = run(path)
            self.assertEqual(status, 0)
            self.assertGreater(report["counts"]["place"], 0)
            self.assertEqual(path.read_bytes(), original)
            raw["unknown_field"] = "bad"
            path.write_text(json.dumps(raw), encoding="utf-8")
            status, report = run(path)
            self.assertEqual(status, 1)
            self.assertTrue(any("unknown_field" in e["path"] for e in report["errors"]))
            self.assertEqual(list(Path(tmp).iterdir()), [path])

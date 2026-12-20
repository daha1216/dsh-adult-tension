"""Author-facing checks over real sources, candidate planning and offline reports."""

import base64
import contextlib
import copy
import gzip
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import _bootstrap  # noqa: F401
import compile_content as compiler
import new_world
import preview_openings as preview
import review_world as review
import world_authoring as author
import world_studio as studio
from helpers.domain import STORE, apply, commit, new_state, npcs
from helpers.fs import temp_dir


def run(main, argv):
    with contextlib.redirect_stdout(io.StringIO()) as stream:
        result = main(argv)
    return result, stream.getvalue()


def unpack(bundle, index=0):
    return json.loads(gzip.decompress(base64.b64decode(bundle["payload"][index])))


class GuidedWorldTest(unittest.TestCase):
    def test_portable_ids_and_tone_list(self):
        with temp_dir() as tmp:
            args = ["--guided", "--title", "航标", "--region", "江畔", "--era", "当代",
                    "--dir", tmp, "--tone", "潮湿、克制,轻快， 含蓄"]
            for key in ("con", "nul", "aux", "prn", "com1", "lpt9", "com9", "lpt1"):
                with self.subTest(key=key):
                    self.assertEqual(run(new_world.main, [key, *args, "--force"])[0], 2)
            self.assertEqual(list(Path(tmp).iterdir()), [])
            for key in ("console", "com10", "lpt0", "con_1"):
                self.assertEqual(run(new_world.main, [key, *args])[0], 0)
                raw = compiler.read_json(str(Path(tmp, key + ".json")))
                self.assertEqual(raw["tone"], ["潮湿", "克制", "轻快", "含蓄"])

    def test_new_world_cannot_make_an_ambiguous_id_even_with_force(self):
        with temp_dir() as tmp:
            worlds, drafts = Path(tmp, "worlds"), Path(tmp, "drafts")
            worlds.mkdir()
            drafts.mkdir()
            args = ["pier", "--title", "航标", "--region", "江畔", "--era", "当代"]
            with patch.multiple(new_world, DEFAULT_DIR=str(worlds), DRAFT_DIR=str(drafts)):
                self.assertEqual(run(new_world.main, args)[0], 0)
                original = (worlds / "pier.json").read_bytes()
                for flags in (["--draft"], ["--guided"], ["--dir", str(drafts / ".." / "drafts")]):
                    self.assertEqual(run(new_world.main, args + flags + ["--force"])[0], 2)
                self.assertEqual(list(drafts.iterdir()), [])
                self.assertEqual((worlds / "pier.json").read_bytes(), original)
                self.assertEqual(run(new_world.main, args + ["--dir", tmp])[0], 0)
                other = ["ferry", *args[1:]]
                self.assertEqual(run(new_world.main, other + ["--guided"])[0], 0)
                self.assertEqual(run(new_world.main, other + ["--force"])[0], 2)
                self.assertFalse((worlds / "ferry.json").exists())

    def test_expansion_wires_real_openings_without_publishing_filler(self):
        bases, problems = compiler.load_bases()
        self.assertFalse(problems)
        self.assertTrue(bases)
        for key, base in [(None, {})] + list(bases.items()):
            with self.subTest(base=key):
                raw = new_world.skeleton("pier_letters", "渡口来信", base.get("era", "当代"), "河岸")
                raw["extends"] = key
                new_world.guide(raw, base, "船工、信差", "茶馆，船舱", "掌柜,旅人")
                plan, compiled = author.inspect_draft(raw, "pier_letters.json")
                self.assertIsNone(compiled)
                self.assertFalse(plan["ready_for_preview"])
                self.assertGreater(plan["pending"], 0)
                self.assertEqual(plan["pending"], sum(len(x["pending"]) for x in plan["stages"]))
                unexpected = [e for s in plan["stages"] for e in s["issues"]
                              if not e["path"].startswith("$.name_pools.")]
                self.assertEqual(unexpected, [])
                effective, errors = compiler.expand_world(raw, bases, "pier_letters.json")
                self.assertFalse(errors)
                # Only the unwritten prose prevents publication. Both modes can
                # pair every character, activity and hook under real planning.
                pack, errors = review.S.validate(review.worldpack.WORLD, effective)
                self.assertFalse(errors)
                for mode, group in (("daily", "daily_activities"), ("pressure", "pressures")):
                    rows = review.planned_rows(pack, mode, None)
                    self.assertEqual({h["id"] for h in pack["hooks"]}, {r[3]["id"] for r in rows})
                    self.assertEqual({c["id"] for c in pack["cast_combos"]}, {r[0]["id"] for r in rows})
                    self.assertEqual({a["id"] for a in pack[group]}, {r[1]["id"] for r in rows})

    def test_isolated_by_default_and_invalid_input_cannot_overwrite(self):
        with temp_dir() as tmp, patch.object(new_world, "DRAFT_DIR", tmp):
            dst = Path(tmp, "pier_letters.json")
            args = ["pier_letters", "--guided", "--title", "渡口来信", "--region", "江畔",
                    "--base", "base_republic_concession", "--roles", "船工，信差、掌柜",
                    "--identities", "记者,旅客", "--places", "码头，茶铺，仓库，客栈，渡船，报馆"]
            self.assertEqual(run(new_world.main, args)[0], 0)
            data = dst.read_bytes()
            obj = json.loads(data)
            self.assertEqual(obj["status"], "draft")
            self.assertEqual(obj["character_templates"][1]["public_role"], "信差")
            self.assertEqual(obj["player_identities"][1]["role"], "旅客")
            self.assertEqual(obj["locations"][-1]["name"], "报馆")
            self.assertEqual(obj["era"], compiler.load_bases(only=obj["extends"])[0][obj["extends"]]["era"])
            self.assertEqual(run(new_world.main, args)[0], 2)
            for option in (["--roles", "重复,重复"], ["--places", "甲,,乙"], ["--title", "字" * 41],
                           ["--base", "no_such_base"], ["--roles", "一,二,三,四,五,六,七,八,九"]):
                self.assertEqual(run(new_world.main, args + ["--force"] + option)[0], 2)
                self.assertEqual(dst.read_bytes(), data)
            code, text = run(review.main, [str(dst), "--draft", "--json"])
            self.assertEqual(code, 1)
            plan = json.loads(text)
            self.assertIn("$.premise", plan["stages"][0]["pending"])
            self.assertIn("$.style_hint", plan["stages"][0]["pending"])
            self.assertTrue(all(f["count"] >= f["minimum"] for s in plan["stages"] for f in s["fields"]))
            self.assertEqual([e for s in plan["stages"] for e in s["issues"]], [])

    def test_structural_error_does_not_hide_unfinished_fields_or_dangling_links(self):
        raw = new_world.skeleton("example", "渡口来信", "民国", "大江")
        new_world.guide(raw, {})
        raw["hooks"][0].update(unknown=1, slot="lost")
        plan = author.draft_plan(raw, "example.json")
        self.assertFalse(plan["ready_for_preview"])
        section = plan["stages"][3]
        self.assertIn("$.hooks[0].unknown", [e["path"] for e in section["issues"]])
        self.assertIn("$.hooks[0].text", section["pending"])
        self.assertIn("$.hooks[].text", section["prompts"])
        result = review.impact(raw, "example.json", "lost")
        self.assertEqual(result["references"], ["$.hooks[0].slot"])
        self.assertEqual(result["linked"], ["hook_1"])
        self.assertIsNone(result["openings"])
        self.assertTrue(result["errors"])


class SourceImpactTest(unittest.TestCase):
    def test_literal_search_includes_unlinked_prose_and_preserves_every_source_path(self):
        wid = "open_pit_coal_excavator_fire"
        path = review.source_path(wid)
        before = path.read_bytes()
        status, out = run(review.main, [wid, "--find", "摇把", "--json"])
        self.assertEqual(status, 0)
        matches = json.loads(out)["matches"]
        # Compare the current world with every literal occurrence, including
        # unlinked text. The mechanic's card no longer describes a rescue in progress.
        raw = json.loads(before)
        expected = []

        def visit(node, field="$"):
            if isinstance(node, (list, dict)):
                for key, value in (enumerate(node) if isinstance(node, list) else node.items()):
                    visit(value, field + (f"[{key}]" if isinstance(key, int) else "." + key))
            elif isinstance(node, str) and "摇把" in node:
                expected.append(dict(path=field, text=node, count=node.count("摇把")))

        visit(raw)
        self.assertEqual(matches, expected)
        self.assertEqual(len({m["path"] for m in matches}), len(matches))
        self.assertTrue({"$.stage_labels.acquainted", "$.rules[0].text", "$.style_hint"} <=
                        {m["path"] for m in matches})
        self.assertTrue(all(m["count"] == m["text"].count("摇把") > 0 for m in matches))
        # Recreate both source passages from the 31-path draft. The live
        # choice now names the crank, while the old mechanic trigger did.
        raw["pressures"][0]["choice"] = "叠掌压死暗孔，还是抡大扳手硬砸齿牙卡死？"
        raw["character_templates"][1]["situation"]["trigger"] = "压摇把救受料臂当口，翻新刹车皮回扣单遭搜出。"
        with temp_dir() as tmp:
            draft = Path(tmp, wid + ".json")
            draft.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
            status, out = run(review.main, [str(draft), "--find", "摇把", "--json"])
            self.assertEqual(status, 0)
            found = json.loads(out)["matches"]
            self.assertEqual(len(found), 31)
            self.assertEqual(len({m["path"] for m in found}), 31)
            self.assertIn("$.character_templates[1].situation.trigger", {m["path"] for m in found})
            expected.clear()
            visit(raw)
            self.assertEqual(found, expected)
        self.assertEqual(author.find_text({"draft": ["未完[稿[", "无关"]}, "["),
                         [dict(path="$.draft[0]", text="未完[稿[", count=2)])
        self.assertEqual(path.read_bytes(), before)

    def test_example_can_be_replayed_when_default_gender_cannot_open_the_combination(self):
        pack = copy.deepcopy(STORE.world("cathedral_inquisitor_vow_break"))
        who = next(t for t in pack["character_templates"] if t["id"] == "templar_paladin_captain")
        who["situation"]["trigger"] = "他正站在阁楼里守着窗。"
        report = review.impact(pack, pack["id"] + ".json", "cb_3_switchable_paladin")
        row = next(c["example"] for c in report["clues"] if c["item"] == who["id"] and c["kind"] == "place")
        self.assertIn(row["gender"], ("female", "nonbinary"))
        actual = preview.preview(pack, "test", row["mode"], 1, combo=row["combo"], location=row["place"],
                                 item=row["item"], gender=row["gender"], identity=row.get("identity"))
        self.assertEqual(actual["combo_id"], "cb_3_switchable_paladin")

    def test_shared_checks_separate_background_habits_rumours_and_conditions_from_current_traps(self):
        pack = copy.deepcopy(STORE.world("villainess_greenhouse_barrier_collapse"))
        lady = pack["character_templates"][0]
        lady["identity"]["obligations"][0] = "每天打烊后核对花架的清单。"
        lady["identity"]["limits"][0] = "闭馆后不能进门。"
        def issues(text):
            lady["situation"]["trigger"] = text
            return [x for x in review.continuity(pack)["clues"] if x["item"] == lady["id"]
                    and "exits" not in x["path"] and x["kind"] in ("incident", "place", "hours")]
        for prefix in ("上回巡园时，", "去年冬天", "据传", "侍女低声转述，", "如果", "万一", "她生怕", "一旦地脉震动，"):
            with self.subTest(prefix=prefix):
                self.assertFalse(issues(prefix + "花架下的棘爪咬住紫缎拖尾。"))
        current = issues("昨夜她已休息。她正被困在底层排水狭道里，低处的棘爪勾住紫缎拖尾。")
        self.assertEqual({x["kind"] for x in current}, {"incident", "place"})
        self.assertFalse(issues("众宾客的目光死死锁死紫缎拖尾上的家徽。"))

    def test_immediate_place_conflicts_include_a_reproducible_opening_at_a_different_site(self):
        # Exercise the original active conflicts on copies; a released character
        # can now describe a conditional risk without moving to that location.
        restored = {
            "abyssal_dungeon_knightess_crest": (2, "军团长拎斧逼近刑具厅，嗅见门缝飘出的雪莲药雾与铁锈血气，挥手要撞门。"),
            "nun_confessional_snowbound_sanctuary": (1, "搜查逼近告解木格间门扉，随时破门发现藏人与密匙。"),
            "female_agent_cargo_hold_interrogation": (1, "全开水阀倒灌反把走廊隔断，自己被堵在锅炉暗门。"),
        }
        for wid, path, term in (
            ("abyssal_dungeon_knightess_crest", "$.character_templates[2].situation.trigger", "刑具厅"),
            ("female_agent_cargo_hold_interrogation", "$.character_templates[1].situation.trigger", "锅炉暗门"),
            ("nun_confessional_snowbound_sanctuary", "$.character_templates[1].situation.trigger", "告解木格间"),
            ("fallen_demon_empress_throne_pact", "$.character_templates[5].situation.pressure", "暗阁"),
            ("chaebol_heiress_vault_hostage", "$.cast_combos[0].stakes.meeting_reason", "气密室"),
        ):
            with self.subTest(wid=wid):
                pack = copy.deepcopy(STORE.world(wid))
                if wid in restored:
                    index, text = restored[wid]
                    if wid != "female_agent_cargo_hold_interrogation":
                        self.assertFalse(any(c["path"] == path and c["kind"] == "place" and term in c["reason"]
                                             for c in review.continuity(pack)["clues"]))
                    pack["character_templates"][index]["situation"]["trigger"] = text
                rows = [c for c in review.continuity(pack)["clues"]
                        if c["kind"] == "place" and c["path"] == path and term in c["reason"]]
                self.assertEqual(len(rows), 1, rows)
                row = rows[0]["example"]
                actual = preview.preview(pack, "test", row["mode"], 1, combo=row["combo"], location=row["place"],
                                         item=row["item"], gender=row["gender"], identity=row["identity"])
                location = next(p["name"] for p in pack["locations"] if p["id"] == actual["location_id"])
                self.assertIn(location, rows[0]["places"])
                self.assertNotIn(term, location)

    def test_an_immediate_approach_is_distinct_from_a_memory_or_a_possible_return(self):
        pack = copy.deepcopy(STORE.world("abyssal_dungeon_knightess_crest"))
        def conflicts(text):
            pack["character_templates"][2]["situation"]["trigger"] = text
            return [c for c in review.continuity(pack)["clues"]
                    if c["path"] == "$.character_templates[2].situation.trigger" and c["kind"] == "place"]
        for sentence in ("曾去过刑具厅，见过守卫撞门。", "若回到刑具厅，守卫会破门。",
                           "前夜守卫逼近刑具厅。", "她回忆交割前夜守卫逼近刑具厅的事。", "听说有人冲进刑具厅。",
                           "刑具厅风速逼近上限。", "守卫逼近时必须撬开刑具厅。", "她前夜闯入刑具厅。"):
            with self.subTest(text=sentence):
                self.assertFalse(conflicts(sentence))
        self.assertTrue(conflicts("昨夜传来脚步。守卫正在逼近刑具厅。"))
        self.assertTrue(conflicts("夜巡守卫闯入刑具厅。"))
        self.assertTrue(conflicts("刑具厅门外有人撞门。"))

    def test_shared_checks_include_daily_countdowns_meetings_and_exits_without_altering_story(self):
        pack = copy.deepcopy(STORE.world("villainess_greenhouse_barrier_collapse"))
        before = review.story_outline(pack)
        routed = review.continuity(pack)
        self.assertFalse(any(c["kind"] == "daily_incident" and "坍塌" in c["text"] for c in routed["clues"]))
        combo = next(c for c in pack["cast_combos"] if "坍塌" in c["stakes"]["meeting_reason"])
        self.assertNotIn(combo["id"], {r["item"] for r in routed["daily_public"]})
        # Remove only the opt-in in a copy. An unlabelled author draft still needs the original warning.
        self.assertTrue(combo.pop("meeting_pressure_only"))
        report = review.continuity(pack)
        self.assertEqual(before, review.story_outline(pack))
        self.assertTrue(any(c["path"].endswith(".stakes.meeting_reason") and "坍塌" in c["text"]
                            and c["example"]["mode"] == "daily" for c in report["clues"]))
        for i in (2, 6):
            path = "$.character_templates[%d].situation.exits[1].option" % i
            self.assertFalse(any(c["path"] == path and c["kind"] == "reentry" for c in report["clues"]))
            # The edited option still names the room. Only actual entry should
            # trigger the warning when the character starts inside it.
            branch = pack["character_templates"][i]["situation"]["exits"][1]
            self.assertTrue(branch["option"].startswith("在蒸馏室"))
            branch["option"] = "进" + branch["option"][1:]
            row = next(c for c in review.continuity(pack)["clues"] if c["path"] == path and c["kind"] == "reentry")
            self.assertEqual(row["example"]["place"], "loc_apothecary_still_room")
        pack["character_templates"][0]["situation"]["exits"][0]["option"] = "在花架下撬起铁梁割断压住的紫缎拖尾"
        rows = [c for c in review.continuity(pack)["clues"]
                if c["path"] == "$.character_templates[0].situation.exits[0].option"]
        self.assertTrue({"incident", "place"} <= {c["kind"] for c in rows})
        go = copy.deepcopy(STORE.world("go_master_tatami_corset_trap"))
        self.assertFalse(any(c["kind"] == "countdown" and "十秒" in c["text"] for c in review.continuity(go)["clues"]))
        self.assertTrue(next(e for e in go["tension_engines"] if "十秒" in e["text"]).pop("pressure_only"))
        clue = next(c for c in review.continuity(go)["clues"] if c["kind"] == "countdown" and "十秒" in c["text"])
        self.assertEqual(clue["example"]["mode"], "daily")

    def test_impact_and_locked_preview_agree_on_each_public_source(self):
        pack = STORE.world("neon_scrap_clinic")
        combo = next(c for c in pack["cast_combos"] if c["id"] == "combo_baroness_switch_solo")
        rule_id = combo["daily_tension_rule_id"]
        engine_id = "te_storm_lockdown"
        for key, mode in ((engine_id, "pressure"), (rule_id, "daily")):
            result = review.impact(pack, pack["id"] + ".json", key)
            self.assertFalse(result["errors"])
            self.assertEqual(set(result["openings"]), {mode})
            self.assertEqual({r["mode"] for r in result["scenes"]}, {mode})
            self.assertIn(combo["id"], result["shared"])
            self.assertTrue(result["references"])
            self.assertIn(key, result["tensions"])
            self.assertNotIn(rule_id if mode == "pressure" else engine_id, result["tensions"])
            row = next(r for r in result["scenes"] if r["combo"] == combo["id"])
            actual = preview.preview(pack, "test", mode, 1, combo=row["combo"], location=row["place"],
                                     item=row["item"], gender=row["gender"], identity=row["identity"])
            self.assertEqual(actual["engines"], [result["tensions"][i] for i in row["engines"]])
        original = review.impact(pack, pack["id"] + ".json", combo["id"])["shared"][combo["id"]]
        self.assertEqual(original["by_mode"]["daily"]["engines"], [rule_id])
        self.assertEqual(original["by_mode"]["pressure"]["engines"], combo["tension_engine_ids"])

    def test_daily_impact_does_not_attribute_a_pressure_meeting_to_the_activity(self):
        pack = STORE.world("villainess_greenhouse_barrier_collapse")
        combo = next(c for c in pack["cast_combos"] if c.get("meeting_pressure_only"))
        both = review.impact(pack, pack["id"] + ".json", combo["id"])
        for mode in ("daily", "pressure"):
            row = next(r for r in both["scenes"] if r["mode"] == mode)
            actual = preview.preview(pack, "test", mode, 1, combo=row["combo"], location=row["place"],
                                     item=row["item"], gender=row["gender"], identity=row["identity"])
            report = review.impact(pack, pack["id"] + ".json", row["item"])
            group = report["shared"][combo["id"]]
            if mode == "daily":
                self.assertNotIn("meeting_reason", group["stakes"])
                self.assertIn(actual["location"], actual["meeting_reason"])
                self.assertEqual(row["meeting_source"], "location")
            else:
                self.assertEqual(group["stakes"]["meeting_reason"], actual["meeting_reason"])
                self.assertEqual(row["meeting_source"], "stakes.meeting_reason")

    def test_editorial_incidents_cover_tensions_without_treating_a_routine_as_a_timer(self):
        pack = copy.deepcopy(STORE.world("harbor_night_shift"))
        engine = pack["tension_engines"][0]

        def check(text):
            engine["text"] = text
            report = review.continuity(pack)
            self.assertIn(text, [r["text"] for r in report["daily_public"]])
            return [c for c in report["clues"] if c["item"] == engine["id"] and c["kind"] in ("daily_incident", "countdown")]

        for text in ("每周二十分钟卫星通话。", "每十五分钟仅九十秒广告窗。", "仪表有零点四秒姿态延迟。",
                     "半小时前她提过警报。", "昨晚机房爆炸。", "如果阀门卡死就报修。", "每十分钟巡查一次。"):
            self.assertFalse(check(text), text)
        for text in ("阀门卡死，机房起火。", "门锁抱死，两人同困。", "昨晚没事。现在气瓶爆炸了。", "每十分钟巡查一次，此刻只剩十秒。"):
            issues = check(text)
            self.assertTrue(issues, text)
            self.assertEqual(issues[0]["example"]["mode"], "daily")

    def test_standby_risks_are_listed_separately_from_the_cast_already_on_stage(self):
        pack = copy.deepcopy(STORE.world("villainess_greenhouse_barrier_collapse"))
        maid = pack["character_templates"][4]
        maid["situation"]["trigger"] = "铸铁花架的棘爪咬住紫缎拖尾，她正瘫在花架下动弹不得。"
        report = review.impact(pack, pack["id"] + ".json", "p_train_pinned")
        self.assertNotIn(maid["id"], report["cards"])
        self.assertNotIn(maid["id"], {c["item"] for c in report["clues"]})
        late = [c for c in report["standby_clues"] if c["item"] == maid["id"]]
        self.assertTrue({"place", "incident"} <= {c["kind"] for c in late})
        for c in late:
            match = next(r for r in report["scenes"] if all(r[k] == v for k, v in c["example"].items()))
            self.assertIn(maid["id"], match["standby"])

    def test_continuity_compares_all_deadlines_across_midnight_without_changing_the_world(self):
        pack = copy.deepcopy(STORE.world("paramount_shanghai_secret_agent"))
        item = pack["pressures"][1]
        item.update(start_minute=23*60+50, title="零点三十分铁丝网通电",
                    trigger="距铁丝网通电仅剩两刻钟。", objective="在桥断开前把人接")
        item["immediate"].update(minutes=4, text="五分钟后拉响警报。")
        item["near"].update(deadline_minutes=15, text="破晓换防，铁丝网通电。")
        item["far"].update(due_days=1, trigger="子夜前没能离开")
        initial = copy.deepcopy(pack)
        report = review.continuity(pack)
        self.assertEqual(initial, pack)
        paths = {x["path"] for x in report["clues"]}
        for part in ("objective", "title", "trigger", "immediate.text", "near.text", "far.trigger"):
            self.assertIn("$.pressures[1]." + part, paths)
        row = report["pressure_times"][1]
        self.assertEqual((row["immediate_due"], row["near_due"], row["far_due"]),
                         ("第一天 23:54", "第二天 00:05", "第二天 23:50"))
        self.assertFalse(report["errors"])
        item.update(title="零点零五分铁丝网通电", trigger="一刻钟后通电。", objective="把桥上的人安全接回营地。")
        item["immediate"]["text"] = "四分钟后拉响警报。"
        item["near"]["text"] = "守卫每三分钟巡逻一次。"
        item["far"]["trigger"] = "翌日移交值班记录"
        self.assertFalse([x for x in review.continuity(pack)["clues"] if x["path"].startswith("$.pressures[1].")])

    def test_continuity_cross_checks_shared_history_against_reachable_roles_and_places(self):
        pack = copy.deepcopy(STORE.world("retired_hero"))
        combo = next(c for c in pack["cast_combos"] if c["id"] == "k_healer_mage")
        combo["stakes"]["meeting_reason"] = "闭馆后在阁楼里核对名册。"
        combo["relations"][0]["reason"] = "去冬在炉火旁帮忙修过灯。"
        result = review.continuity(pack)
        issues = [x for x in result["clues"] if x["item"] == combo["id"]]
        self.assertTrue({"place", "hours"} <= {x["kind"] for x in issues})
        self.assertTrue(all("阁楼" not in p for x in issues for p in x.get("places", [])))
        self.assertFalse(any("relations" in x["path"] for x in issues))
        shared = result["shared"][combo["id"]]
        self.assertEqual(shared["history"], ["去冬在炉火旁帮忙修过灯。"])
        self.assertEqual(shared["stakes"]["resource_gap"], combo["stakes"]["resource_gap"])
        self.assertEqual({key: result["roles"][key]["baseline"] for key in shared["identities"]},
                         {p["id"]: p["baseline"] for p in pack["player_identities"] if p["id"] in combo["identity_ids"]})

    def test_hook_impact_distinguishes_other_guards_from_someone_already_present(self):
        pack = copy.deepcopy(STORE.world("cruise_spy_honeymoon_suite"))
        hook = next(h for h in pack["hooks"] if h["id"] == "h_clara_cigarette_offer")
        hook["text"] = "{arms_heiress_guest_clara.name}说：“安保快搜过来了。”"
        data = review.impact(pack, pack["id"] + ".json", hook["id"])
        self.assertTrue(data["scenes"])
        self.assertTrue(all(hook["id"] in row["hooks"] for row in data["scenes"]))
        self.assertEqual(data["hook_texts"][hook["id"]], hook["text"])
        flagged = {c for x in data["clues"] if x["kind"] == "present" for c in x["combos"]}
        self.assertEqual(flagged, {r["combo"] for r in data["scenes"] if "security_chief_inquisitor_kane" in r["present"]})
        self.assertIn("combo_clara_kane_suite_audit", flagged)
        hook["text"] = "{arms_heiress_guest_clara.name}说：“走廊里的巡查队正逐间敲门。”"
        self.assertFalse([x for x in review.continuity(pack)["clues"] if x["kind"] == "present" and x["item"] == hook["id"]])

    def test_continuity_cli_checks_source_and_keeps_editorial_clues_out_of_story(self):
        pack = copy.deepcopy(STORE.world("morning_live_news_anchor_teleprompter"))
        pack["pressures"][0]["near"]["text"] = "九点下播。"
        pack["pressures"][5]["near"]["text"] = "下播前抓取记录。"
        with temp_dir() as tmp:
            path = Path(tmp, pack["id"] + ".json")
            path.write_text(json.dumps(pack), encoding="utf8")
            code, data = run(review.main, [str(path), "--continuity", "--json"])
            self.assertEqual(code, 0, data)
            self.assertTrue(any(x["path"] == "$.pressures[5].near.text" and x["kind"] == "anchor"
                                for x in json.loads(data)["clues"]))
            _, story = run(review.main, [str(path), "--story"])
            self.assertTrue({"roles", "shared", "clues", "pressure_times"}.isdisjoint(json.loads(story)))
            pack["pressures"][5]["location_ids"] = ["invalid_room"]
            path.write_text(json.dumps(pack), encoding="utf8")
            code, data = run(review.main, [str(path), "--continuity", "--json"])
            self.assertEqual(code, 1)
            self.assertTrue(json.loads(data)["errors"])

    def test_story_reads_uncompiled_choices_and_keeps_conditional_turns_separate(self):
        pack = copy.deepcopy(STORE.world("cruise_spy_honeymoon_suite"))
        pack["pressures"][-1]["choice"] = "核对签名，还是先查航线？"
        with temp_dir() as tmp:
            path = Path(tmp, pack["id"] + ".json")
            original = json.dumps(pack, ensure_ascii=False).encode("utf-8")
            path.write_bytes(original)
            code, text = run(review.main, [str(path), "--story"])
            self.assertEqual(code, 0, text)
            story = json.loads(text)
            self.assertEqual(story["pressures"][-1]["choice"], pack["pressures"][-1]["choice"])
            self.assertEqual([t["requires"] for t in story["twists"]], [t["requires"] for t in pack["twists"]])
            self.assertEqual(story["cast"]["casino_card_counter_lucas"]["goals"],
                             next(c["decision"]["goal_options"] for c in pack["character_templates"]
                                  if c["id"] == "casino_card_counter_lucas"))
            self.assertEqual(path.read_bytes(), original)
            pack["pressures"][-1]["location_ids"] = ["missing_deck"]
            path.write_text(json.dumps(pack), encoding="utf-8")
            code, text = run(review.main, [str(path), "--story", "--json"])
            self.assertEqual(code, 1)
            self.assertTrue(json.loads(text)["errors"])
            self.assertNotIn("cast", json.loads(text))

    def test_pressure_times_follow_opening_clock_and_only_flag_clear_duration_clues(self):
        pack = copy.deepcopy(STORE.world("cruise_spy_honeymoon_suite"))
        key = "p_inquisitor_knock_audit"
        pressure = next(p for p in pack["pressures"] if p["id"] == key)
        pressure.update(start_minute=23 * 60 + 50)
        pressure["near"].update(text="三分钟内不应门，搜查队就会撞门。", deadline_minutes=30)
        report = review.review(pack, pack["id"] + ".json")
        row = next(x for x in report["pressure_times"] if x["id"] == key)
        self.assertFalse(report["errors"])
        self.assertEqual(row["stated_minutes"], 3)
        self.assertTrue(any(row["path"] in note for note in report["notes"]))
        request = review.opening.normalize_conditions(dict(mode="pressure", locks=dict(world_id=pack["id"], pressure_id=key)))
        _, op = review.opening.build(pack, 1, request, STORE.index()["content_version"])
        self.assertEqual(row["near_due"], op["pressure"]["near"]["due_label"])
        self.assertEqual(row["near_due"], "第二天 00:20")
        pressure["start_minute"] = None
        pack["clock_start"]["minute"] = 0
        pack["clock_style"] = "shichen"
        for text, minutes in [("半小时后封门", 30), ("两刻钟不交出清单就封门", 30),
                              ("半时辰后查验", 60), ("30分钟后封门", 30),
                              ("每十五分钟查一次", None), ("还剩不到一小时", None),
                              ("一小时二十分钟后封门", None), ("一个半小时后封门", None),
                              ("半小时后回传前五分钟的记录", None),
                              ("明早八点交稿，迟一分钟就算逾期。", None)]:
            pressure["near"]["text"] = text
            row = next(x for x in review.pressure_times(pack) if x["id"] == key)
            self.assertEqual(row["stated_minutes"], minutes, text)
            self.assertEqual(row["near_due"], "第一天 子时（00:30）")

    def test_continuity_distinguishes_opening_deadlines_from_other_events(self):
        pack = copy.deepcopy(STORE.world("paramount_shanghai_secret_agent"))
        p = pack["pressures"][1]
        p.update(start_minute=23 * 60 + 45, title="零点一刻交班", trigger="距交班只剩半个时辰。")
        p["near"].update(deadline_minutes=30, text="零点封账，零点一刻交班。")
        p["immediate"].update(minutes=10, text="温度又降了一点，只剩一点火星。")
        p["far"].update(trigger="00:10 前尚未交班")
        location = next(i for i, loc in enumerate(pack["locations"]) if loc["id"] in p["location_ids"])
        pack["locations"][location]["pressure_modifiers"][p["id"]] = "窗外的晨光映上桌面。"

        def fields():
            return {r["path"] for r in review.continuity(pack)["clues"]
                    if r["item"] == p["id"] and r["kind"] != "place"}

        self.assertEqual(fields(), {"$.pressures[1].trigger", "$.pressures[1].far.trigger",
                                    "$.locations[%d].pressure_modifiers.%s" % (location, p["id"])})
        p["trigger"] = "距交班只剩两刻钟。"
        p["far"]["trigger"] = "次日零点前尚未交班"
        pack["locations"][location]["pressure_modifiers"][p["id"]] = "窗外的灯光映上桌面。"
        self.assertFalse(fields())
        p["near"]["text"] = "九点下播后五分钟交班。"
        p.update(start_minute=8 * 60 + 35, title="交班")
        self.assertFalse(fields())

    def test_editor_distinguishes_clock_conflicts_from_two_steps_and_recordings(self):
        p = {"immediate": {"minutes": 20}, "near": {"deadline_minutes": 610}}

        def issues(text):
            return {note[0] for note in review.continuity_checks._time_notes(p, 22 * 60 + 50, "near.text", text, {})}

        for words, kind in [("明早八点交件，明早九点交件。", "clock"), ("后天上午交件。", "calendar"),
                            ("还剩四十五秒就断电。", "seconds"), ("中午撤厂。", "daylight"),
                            ("十一天后合同到期。", "duration"), ("十个钟头后交件。", "duration")]:
            self.assertIn(kind, issues(words), words)
        for words in ("明早八点开封，明早九点交件。", "明早九点交件。", "十小时十分钟内交件。",
                      "还剩四十五秒的录像。", "每隔三十秒扫描一次。", "零点八毫米厚的纸上只有一点点墨。"):
            self.assertFalse(issues(words), words)
        p["near"]["deadline_minutes"] = 40
        self.assertIn("calendar", issues("明早交件。"))
        self.assertFalse(issues("四十分钟内封存，明早送达。"))

    def test_relay_preview_matches_local_resolution_and_leaves_remote_clock_unset(self):
        pack = STORE.world("harbor_night_shift")
        for seed, kind in ((1, "local"), (14, "lead")):
            s, _ = new_state(seed=seed)
            original = copy.deepcopy(s)
            trace = preview.relay_preview(s, pack)
            self.assertEqual(original, s)
            self.assertEqual(trace["kind"], kind)
            ops = [dict(op="event_resolve", event_id=eid, note="已处理。",
                        outcome="surfaced" if e["kind"] == "foreshadow" else "fulfilled")
                   for eid, e in s["events"].items()]
            ops.append(dict(op="npc_action", npc_id=npcs(s)[0], action="核对清单。"))
            after, _ = apply(s, commit("result", ops, player_authorized=True))
            if kind == "lead":
                self.assertNotIn("near_due", trace)
                self.assertNotIn(trace["from_location"], trace["sites"])
                self.assertIsNone(after["pressure"])
            else:
                self.assertEqual(after["pressure"]["id"], trace["next_id"])
                due = next(e["due"] for e in after["events"].values() if e["tier"] == "near" and e["state"] == "pending")
                self.assertEqual(trace["near_due"], preview.clock.label(due, pack.get("clock_style", "hm")))

    def test_authoring_questions_distinguish_generic_choices_from_costly_actions(self):
        draft = {"character_templates": [{"id": "witness", "decision": {"goal_options": ["听从玩家安排", "保住执照"]}}],
                 "pressures": [{"id": "audit", "choice": "你怎么办？",
                                "exits": [{"cost": "承担后果"}, {"cost": "签字人停职三个月"}]}]}
        questions = list(author.writing_questions(draft))
        self.assertEqual({(q["kind"], q["text"]) for q in questions},
                         {("motive", "听从玩家安排"), ("choice", "你怎么办？"), ("cost", "承担后果")})
        draft["pressures"][0]["choice"] = "交出底单，还是自掏押金延后核验？"
        self.assertNotIn("choice", {q["kind"] for q in author.writing_questions(draft)})
        self.assertFalse(review.object_trail({"hooks": [], "hooks[3]": "钥匙"}, owners={"witness"}))

    def test_travel_threshold_compares_the_same_interval_and_preserves_a_peak(self):
        pack = copy.deepcopy(STORE.world("orbital_elevator_cable_failure"))
        p = pack["pressures"][0]
        p["near"].update(text="悬臂滑移接近两米红线。", deadline_minutes=10)
        p["trigger"] = "悬臂正以每秒三米滑向外侧。"
        loc = next(x for x in pack["locations"] if x["id"] in p["location_ids"])
        loc["pressure_modifiers"][p["id"]] = "悬臂每分钟滑出三十厘米。"

        def speed():
            return [x for x in review.continuity(pack)["clues"] if x["kind"] == "speed"]

        notes = speed()
        self.assertEqual(len(notes), 2)
        self.assertTrue(all(x.get("example") for x in notes))
        self.assertTrue(any(".pressure_modifiers." in x["path"] for x in notes))
        p["trigger"] = "滑速一度冲到每秒三米，随即制动。"
        loc["pressure_modifiers"][p["id"]] = "悬臂每分钟二十厘米往外滑。"
        self.assertFalse(speed())

    def test_cross_world_review_ignores_labels_drafts_and_the_source_itself(self):
        source = STORE.world("harbor_night_shift")
        revised = copy.deepcopy(source)
        revised.update(id="port_revised", title="旧码头")
        draft = dict(revised, id="unfinished", status="draft")
        other = STORE.world("art_season_studios")
        rows = review.world_comparison.neighbors(source, [source, draft, other, revised])
        self.assertEqual([r["world"] for r in rows], ["port_revised", other["id"]])
        self.assertAlmostEqual(rows[0]["score"], 1)
        self.assertGreater(rows[0]["sections"]["consequences"], rows[1]["sections"]["consequences"])
        revised["pressures"][0]["exits"][0]["cost"] = "必须撤回评审申请，来年才能再报名。"
        delta = review.world_comparison.neighbors(source, [revised])[0]["sections"]
        self.assertLess(delta["consequences"], delta["choices"])
        self.assertEqual(delta["motives"], 1)

    def test_continuity_traces_location_names_and_times_to_reachable_scenes(self):
        pack = copy.deepcopy(STORE.world("fallen_knight_dungeon_pact"))
        combo = pack["cast_combos"][0]
        combo["stakes"]["meeting_reason"] = "你摸到主囚室铁栏前，听见夜哨。"
        combo["stakes"]["limit_gap"] = "外面有巡兵，你一旦收下什么。"
        combo["chemistry"] = "你答应过援手，如今对方既要借你的笔。"
        result = review.continuity(pack)
        clues = [r for r in result["clues"] if r["item"] == combo["id"]]
        rooms = [room for r in clues if r["kind"] == "place" for room in r["places"]]
        self.assertIn("地下暗河排污闸门转角", rooms)
        self.assertNotIn("地下重装水牢主囚室", rooms)
        self.assertEqual({r["path"] for r in clues if r["kind"] == "fragment"},
                         {"$.cast_combos[0].stakes.limit_gap", "$.cast_combos[0].chemistry"})
        combo["stakes"]["meeting_reason"] = "你们商量去主囚室接人。"
        combo["stakes"]["limit_gap"] = "外面有巡兵，你一旦收下就会被抓。"
        combo["chemistry"] = "对方既要借笔，又要借纸。"
        self.assertFalse([r for r in review.continuity(pack)["clues"] if r["item"] == combo["id"]
                          and r["kind"] in ("place", "fragment")])

    def test_daily_check_uses_actual_places_for_title_and_each_beat(self):
        pack = copy.deepcopy(STORE.world("demon_slayer_kagura_hall_purification"))
        act = pack["daily_activities"][0]
        act["title"] = "在朱漆回廊上温药"
        act["beats"][0] = "内殿闭锁格子间的炉火映着白瓷药碟。"

        def places():
            return {r["path"]: set(r["places"]) for r in review.continuity(pack)["clues"]
                    if r["kind"] == "place" and r["item"] == act["id"]}

        self.assertEqual(places(), {
            "$.daily_activities[0].title": {"内殿闭锁格子间"},
            "$.daily_activities[0].beats[0]": {"神乐殿朱漆回廊"},
        })
        act["title"] = "铜灯下温药"
        act["beats"][0] = "你提起昨夜在朱漆回廊上捡到的药碟。"
        self.assertEqual(places(), {})

    def test_activity_impact_keeps_shared_beats_once_and_only_in_reachable_scenes(self):
        pack = STORE.world("demon_slayer_kagura_hall_purification")
        act = pack["daily_activities"][0]
        result = review.impact(pack, pack["id"] + ".json", act["id"])
        self.assertEqual(result["activities"], {act["id"]: {"title": act["title"], "beats": act["beats"]}})
        self.assertEqual({s["place"] for s in result["scenes"]},
                         {"kagura_main_hall_veranda", "inner_sanctuary_lattice_room"})
        self.assertEqual(result["pressures"], {})
        self.assertNotIn("activities", review.story_outline(pack))
        self.assertEqual(review.impact(pack, pack["id"] + ".json", pack["pressures"][0]["id"])["activities"], {})

    def test_objective_cannot_silently_offer_more_time_than_the_exit(self):
        pack = copy.deepcopy(STORE.world("tsundere_maid_locker_overturn_trap"))
        p = pack["pressures"][0]
        p["near"].update(text="七分钟后卷帘锁死退路。", deadline_minutes=7)
        p["objective"] = "十二分钟卷帘封死前撬偏钢柜推开移门脱险。"

        def objective_clues():
            return [v for v in review.continuity(pack)["clues"]
                    if v["kind"] == "duration" and v["path"] == "$.pressures[0].objective"]

        self.assertTrue(objective_clues())
        p["objective"] = "七分钟内撬开移门。"
        self.assertFalse(objective_clues())
        p["objective"] = "五分钟找来扳手，赶在卷帘落下前撬开移门。"
        self.assertFalse(objective_clues())

    def test_continuity_compares_hook_time_with_each_actual_opening(self):
        pack = copy.deepcopy(STORE.world("hypnosis_clinic_subconscious_backlash"))
        hook = pack["hooks"][14]
        hook["text"] = "天快亮了，远处的灯火一盏盏熄灭。"
        def daylight():
            return [c for c in review.continuity(pack)["clues"]
                    if c["kind"] == "daylight" and c["item"] == hook["id"]]
        clues = daylight()
        self.assertTrue(clues)
        self.assertIn("00:00", clues[0]["hours"])
        self.assertNotIn("05:30", clues[0]["hours"])
        hook["text"] = "天快亮了再去看海。"
        self.assertFalse(daylight())
        hook["text"] = "昨夜天快亮了才歇下。"
        self.assertFalse(daylight())

    def test_impact_shows_only_real_pressures_with_choices_costs_and_local_details(self):
        pack = STORE.world("villainess_greenhouse_barrier_collapse")
        item = next(p for p in pack["pressures"] if p["id"] == "p_train_pinned")
        result = review.impact(pack, pack["id"] + ".json", item["id"])
        self.assertEqual(set(result["pressures"]), {item["id"]})
        actual = result["pressures"][item["id"]]
        for name in ("trigger", "objective", "choice", "immediate", "near", "far", "exits"):
            self.assertEqual(actual[name], item[name])
        places = {r["place"] for r in result["scenes"]}
        self.assertEqual(actual["modifiers"], {loc["id"]: loc["pressure_modifiers"][item["id"]]
                                              for loc in pack["locations"] if loc["id"] in places
                                              and item["id"] in loc["pressure_modifiers"]})
        self.assertEqual(actual["times"]["near_due"], "第一天 05:40")
        self.assertTrue(all(exit["cost"] for exit in actual["exits"]))
        self.assertNotIn("clues", review.story_outline(pack))

    def test_impact_traces_shared_public_facts_and_card_incidents_to_actual_scenes(self):
        pack = copy.deepcopy(STORE.world("villainess_greenhouse_barrier_collapse"))
        engine = pack["tension_engines"][0]
        lady, maid = pack["character_templates"][0], pack["character_templates"][4]
        engine["text"] = "铸铁花架的双重锁销死压丝缎拖尾。"
        lady["situation"]["trigger"] = "碎晶砸落压住拖尾。"
        lady["identity"]["limits"][0] = "裙摆卡死且药雾逼近"
        lady["identity"]["obligations"][0] = "先去花架廊取信"
        maid["situation"]["trigger"] = "铁梁压住拖尾。"
        original = copy.deepcopy(pack)
        result = review.impact(pack, pack["id"] + ".json", "p_train_pinned")
        self.assertFalse(result["errors"])
        self.assertEqual(result["tensions"][engine["id"]], engine["text"])
        self.assertEqual(result["cards"][lady["id"]]["situation"], lady["situation"])
        self.assertNotIn(maid["id"], result["cards"])
        self.assertEqual(set(result["tensions"]), {eid for c in result["shared"].values() for eid in c["engines"]})
        flagged = {(c["path"], c["kind"]): c for c in result["clues"]}
        locations = flagged["$.tension_engines[0].text", "place"]["places"]
        self.assertIn("药剂师蒸馏室", locations)
        self.assertNotIn("铸铁蔷薇花架廊", locations)
        for suffix in ("situation.trigger", "identity.limits[0]"):
            row = flagged["$.character_templates[0]." + suffix, "incident"]
            self.assertIn("p_train_pinned", row["pressures"])
            self.assertIn(row["example"], [{k: r[k] for k in row["example"]} for r in result["scenes"]])
        self.assertNotIn("$.character_templates[0].identity.obligations[0]", {path for path, _ in flagged})
        self.assertNotIn("$.character_templates[4].situation.trigger", {path for path, _ in flagged})
        self.assertEqual(original, pack)

    def test_shared_incidents_distinguish_other_objects_past_and_conditional_text(self):
        pack = copy.deepcopy(STORE.world("villainess_greenhouse_barrier_collapse"))
        lady = pack["character_templates"][0]
        pressure = next(p for p in pack["pressures"] if p["id"] == "p_train_pinned")
        pressure["trigger"] = "绞盘夹住皮箱，锁扣已经变形。"
        lady["situation"]["trigger"] = "石块压住皮箱。"
        lady["identity"]["obligations"][0] = "在花架旁守住钥匙"

        def notes():
            return [c for c in review.continuity(pack)["clues"] if c["item"] == lady["id"]]

        self.assertTrue(any(c["kind"] == "incident" for c in notes()))
        self.assertTrue(any("obligations" in c["path"] for c in notes()))
        lady["identity"]["obligations"][0] = "还清当年在花架旁欠下的债"
        for prose in ("石块压住旧报纸。", "上回石块压住皮箱。", "若再有石块压住皮箱，记得找人。", "听说石块压住皮箱。"):
            lady["situation"]["trigger"] = prose
            self.assertFalse([r for r in notes() if r["path"].endswith(("trigger", "obligations[0]"))], prose)

    def test_continuity_keeps_recollections_and_routine_movements_out_of_conflict_hints(self):
        pack = copy.deepcopy(STORE.world("mending_market"))
        c = next(i for i in pack["cast_combos"] if i["id"] == "k_farmer_bridge")
        c["stakes"]["meeting_reason"] = "昨晚打烊后在阁楼里见过你，如今你们商量去地窖搬货。"
        c["chemistry"] = "听说楼上的阁楼漏雨了，担心的是那批货。"
        p = pack["pressures"][1]
        p.update(objective="弄清是谁做的", choice="去作证，还是不掺和")
        issues = review.continuity(pack)["clues"]
        self.assertFalse([r for r in issues if r["item"] == c["id"] and r["kind"] in ("place", "hours")])
        self.assertFalse([r for r in issues if r["item"] == p["id"] and r["kind"] == "fragment"])

    def test_shared_prose_shows_real_locations_roles_and_standby_not_a_cartesian_product(self):
        pack = STORE.world("cruise_spy_honeymoon_suite")
        key = "p_casino_counter_detainment"
        rows = review.impact(pack, pack["id"] + ".json", key)["scenes"]
        actor = "casino_card_counter_lucas"
        self.assertTrue(any(actor in r["present"] for r in rows))
        self.assertTrue(any(actor in r["standby"] for r in rows))
        for row in rows:
            self.assertEqual(row["item"], key)
            self.assertFalse(set(row["present"]) & set(row["standby"]))
            self.assertEqual(set(row["present"] + row["standby"]),
                             {c["id"] for c in pack["character_templates"]})
        pack = copy.deepcopy(STORE.world("retired_hero"))
        key = "k_healer_mage"
        pack["daily_activities"][0]["start_minute"] = 0
        rows = review.impact(pack, pack["id"] + ".json", key)["scenes"]
        self.assertEqual({r["time"] for r in rows if r["item"] == "a_tavern_night"}, {"00:00"})
        expected = {(m, item["id"], place, identity["id"])
                    for m in ("daily", "pressure") for g in review.PROFILES
                    for identity in pack["player_identities"]
                    for combo, item, place, _ in review.planned_rows(pack, m, g, identity["id"])
                    if combo["id"] == key}
        self.assertEqual({(r["mode"], r["item"], r["place"], i) for r in rows for i in r["identities"]}, expected)
        self.assertEqual({i for r in rows for i in r["identities"]}, {"workshop_smith", "city_healer"})

    def test_changes_distinguish_text_order_and_new_entities(self):
        pack = copy.deepcopy(STORE.world("harbor_night_shift"))
        hooks = pack["hooks"]
        hooks[0]["text"] = "桌上的茶凉了，杯底还压着一张理货单。"
        first = hooks[0]["id"]
        hooks[0], hooks[1] = hooks[1], hooks[0]
        result = review.compare_compiled(pack, review.menu_info(pack))
        self.assertEqual(result["lost"], [])
        self.assertEqual(result["added"], [])
        self.assertEqual([(d["kind"], d["path"], d["owner"]) for d in result["fields"]],
                         [("order", "$.hooks", None), ("edit", "$.hooks[1].text", first)])
        before = [{"id": "a"}, {"id": "b"}]
        after = [{"id": "c"}, {"id": "a"}]
        self.assertEqual([(d["kind"], d["owner"]) for d in author.field_changes(before, after)],
                         [("add", "c"), ("remove", "b")])

    def test_impact_follows_locations_present_characters_and_tension_engines(self):
        pack = STORE.world("demon_slayer_kagura_hall_purification")
        location = "inner_sanctuary_lattice_room"
        actor = "demon_slayer_kanna"
        engine = pack["cast_combos"][0]["tension_engine_ids"][0]
        expected = {key: set() for key in (location, actor, engine)}
        for mode in ("daily", "pressure"):
            for gender in review.PROFILES:
                for identity in pack["player_identities"]:
                    for combo, item, place, _ in review.planned_rows(pack, mode, gender, identity["id"]):
                        for key in expected:
                            if key == place or key in combo["slots"] or key in combo["tension_engine_ids"]:
                                expected[key].add((mode, combo["id"], item["id"], place))
        for key, rows in expected.items():
            with self.subTest(key=key):
                self.assertTrue(rows)
                result = review.impact(pack, pack["id"] + ".json", key)
                self.assertFalse(result["errors"])
                self.assertEqual({(r["mode"], r["combo"], r["item"], r["place"])
                                  for r in result["scenes"]}, rows)
                self.assertEqual(set(result["activities"]), {v[2] for v in rows if v[0] == "daily"})
                self.assertEqual(set(result["pressures"]), {v[2] for v in rows if v[0] == "pressure"})
                if key == actor:
                    self.assertTrue(all(actor in r["present"] and actor not in r["standby"]
                                        for r in result["scenes"]))

    def test_impact_counts_rows_once_even_if_the_npc_has_multiple_references(self):
        pack = STORE.world("harbor_night_shift")
        role = "crane_operator"
        result = review.impact(pack, "harbor_night_shift.json", role)
        self.assertFalse(result["errors"])
        self.assertIn("combo_tower_night", result["linked"])
        self.assertEqual(len(result["definitions"]), 1)
        for mode in ("daily", "pressure"):
            for gender in review.PROFILES:
                rows = review.planned_rows(pack, mode, gender)
                count = sum(role in c["slots"] for c, *_ in rows)
                self.assertEqual(count, result["openings"][mode][gender or "default"])
        self.assertTrue(review.impact(pack, "test", "nosuchid")["errors"])

    def test_matrix_replays_available_identities_and_never_replaces_a_gender(self):
        pack = copy.deepcopy(STORE.world("harbor_night_shift"))
        for identity in pack["player_identities"]:
            identity["gender"] = "female"
            identity["title_patterns"] = [p for p in identity["title_patterns"] if p["gender"] != "male"]
        pack, _ = compiler.validate_source(pack, "harbor_night_shift.json")
        version = STORE.index()["content_version"]
        matrix = preview.sample_matrix(pack, version, review.PROFILES, seeds=2, start=7)
        for mode, groups in matrix.items():
            self.assertEqual(groups["male"], [])
            self.assertEqual(groups["nonbinary"], [])
            for gender in (None, "female"):
                rows = groups[gender or "default"]
                self.assertEqual([x["seed"] for x in rows if not x.get("targeted")], [7, 8])
                pairs = {(i["id"], r[2]) for i in pack["player_identities"]
                         for r in review.planned_rows(pack, mode, gender, i["id"])}
                self.assertEqual(pairs, {(x["identity_id"], x["location_id"]) for x in rows})
                self.assertTrue(all(x["player_gender"] == "female" for x in rows))
                row = next(x for x in rows if x.get("targeted"))
                replay = preview.preview(pack, version, mode, row["seed"], gender=gender,
                                         location=row["location_id"], identity=row["identity_id"])
                self.assertEqual(dict(replay, targeted=True), row)
                self.assertIn(row["item_id"], row["signature"])
                self.assertTrue(row["time"] and row["rule"])


class StudioTest(unittest.TestCase):
    def test_local_rows_keep_both_paths_across_inheritance_and_deduplication(self):
        raw = new_world.skeleton("pier", "渡口", "民国", "江畔")
        raw["extends"] = "base_republic_concession"
        base = compiler.load_bases(only=raw["extends"])[0][raw["extends"]]
        new_world.guide(raw, base)
        raw["rules"] = [dict(id="rule_local_1", text="待补"), base["rules"][0],
                        dict(id="rule_local_2", text="待补")]
        raw["customs"] = [base["customs"][0], "待补", "待补", "待定"]
        family = base["name_pools"]["family"]
        raw["name_pools"]["family"] = [family[0], "待补"]
        with temp_dir() as tmp:
            path = Path(tmp, "pier.json")
            path.write_bytes(compiler.dump(raw))
            item = unpack(studio.build([path], editable=True))
            expected = {"$.rules[4].text": ["$.rules[0].text"],
                        "$.rules[5].text": ["$.rules[2].text"],
                        "$.customs[4]": ["$.customs[1]", "$.customs[2]"],
                        "$.customs[5]": ["$.customs[3]"],
                        "$.name_pools.family[%d]" % len(family): ["$.name_pools.family[1]"]}
            plan = author.draft_plan(raw, path.name)
            fields = item["editor"]["fields"]
            for expanded, local in expected.items():
                self.assertIn(expanded, item["stages"][0]["pending"])
                self.assertEqual(plan["sources"][expanded], local)
                self.assertEqual([f["path"] for f in fields if f.get("expanded") == expanded], local)
            self.assertEqual(sum(f["path"].startswith("$.rules[") for f in fields), 3)
            self.assertEqual("".join(f["before"] + f["token"] for f in fields) + item["editor"]["tail"],
                             path.read_bytes().decode("utf-8"))

    def test_only_repairable_string_errors_unlock_the_editor(self):
        pack = copy.deepcopy(STORE.world("art_season_studios"))
        with temp_dir() as tmp:
            path = Path(tmp, "art_season_studios.json")

            def open_source(raw):
                path.write_bytes(compiler.dump(raw))
                item = unpack(studio.build([path], editable=True))
                self.assertTrue(item["errors"])
                self.assertFalse(item["samples"])
                return item

            pack["hooks"][0]["text"] = "字" * 125
            pack["hooks"][1]["text"] = ""
            item = open_source(pack)
            fields = {f["path"]: f for f in item["editor"]["fields"]}
            self.assertEqual(fields["$.hooks[0].text"]["limit"], 120)
            self.assertEqual(fields["$.hooks[1].text"]["minimum"], 1)
            for bad in (dict(pack, unknown=True), dict(pack, notes="字" * 2001),
                        dict(pack, hooks=["oops"]), dict(pack, id="not legal"),
                        dict(pack, locations=[dict(pack["locations"][0], pressure_modifiers=[])])):
                self.assertNotIn("editor", open_source(bad))

    def test_parallel_catalog_preserves_order_duplicate_errors_and_broken_inputs(self):
        with temp_dir() as tmp:
            root = Path(tmp)
            paths = [root / (name + ".json") for name in ("first", "oops", "another", "copy")]
            paths[0].write_bytes(compiler.dump(STORE.world("art_season_studios")))
            paths[1].write_bytes(b"{")
            paths[2].write_bytes(compiler.dump(STORE.world("harbor_night_shift")))
            paths[3].write_bytes(paths[0].read_bytes())
            serial = studio.build(paths)
            parallel = studio.build(paths, jobs=2)
            self.assertEqual(serial, parallel)
            self.assertEqual([bool(x["errors"]) for x in parallel["entries"]], [False, True, False, True])
            self.assertIn(paths[0].name, unpack(parallel, 3)["errors"][0]["reason"])

    def test_draft_size_counts_inheritance_but_not_blank_labels(self):
        raw = new_world.skeleton("fog_pier", "渡口", "民国", "江畔")
        raw["extends"] = "base_republic_concession"
        bases, _ = compiler.load_bases()
        new_world.guide(raw, bases[raw["extends"]])
        plan = author.draft_plan(raw, "fog_pier.json")
        without_base = author.draft_plan(dict(raw, extends=None), "fog_pier.json")
        self.assertGreater(plan["size"]["total"], without_base["size"]["total"])
        raw["character_templates"][0]["public_role"] = "持证船长 A"
        raw["pressures"][0]["trigger"] = "潮水冲走了缆绳。"
        size = author.draft_plan(raw, "fog_pier.json")["size"]
        self.assertEqual(size["total"] - plan["size"]["total"], 11)
        self.assertEqual(size["character_templates"]["$.character_templates[0]"], 4)
        self.assertEqual(size["pressures"]["$.pressures[0]"], 7)

    def test_editing_only_changes_the_selected_local_prose_even_with_escapes_and_bom(self):
        raw = new_world.skeleton("fog_pier", "雾灯", "民国", "港口")
        raw["extends"] = "base_republic_concession"
        new_world.guide(raw, {})
        raw["hooks"][0]["text"] = '灯牌上写着“岸上见”。\n"渡口" \\ ⛵'
        source = "\ufeff" + json.dumps(raw, ensure_ascii=True, indent=2).replace("\n", "\r\n")
        editor = author.text_editor(raw, source)
        parts = {e["path"]: e for e in editor["fields"]}
        field = parts["$.hooks[0].text"]
        self.assertEqual(field["owner"], "hook_1")
        self.assertEqual(json.loads(field["token"]), raw["hooks"][0]["text"])
        self.assertNotIn("$.hooks[0].slot", parts)
        self.assertNotIn("$.extends", parts)
        self.assertNotIn("$.cast_combos[0].relations[0].a", parts)
        self.assertIn("$.pressures[0].exits[0].cost", parts)
        rebuilt = "".join(e["before"] + e["token"] for e in editor["fields"]) + editor["tail"]
        self.assertEqual(rebuilt, source)
        amended = "".join(e["before"] + ('"更改"' if e is field else e["token"]) for e in editor["fields"])
        self.assertEqual(amended + editor["tail"], source.replace(field["token"], '"更改"'))

    def test_single_draft_editing_keeps_inherited_text_out_of_the_source(self):
        with temp_dir() as tmp:
            args = ["pier", "--title", "渡口", "--base", "base_republic_concession",
                    "--guided", "--region", "码头", "--dir", tmp]
            self.assertEqual(run(new_world.main, args)[0], 0)
            path = Path(tmp, "pier.json")
            original = path.read_bytes()
            data = unpack(studio.build([path], editable=True))
            self.assertTrue(data["errors"])
            self.assertEqual(data["stages"][0]["fields"][0]["count"], 4)
            editor = data["editor"]
            self.assertFalse(any(f["path"].startswith("$.rules[") for f in editor["fields"]))
            self.assertEqual("".join(f["before"] + f["token"] for f in editor["fields"]) + editor["tail"],
                             original.decode("utf-8"))
            self.assertNotIn("editor", unpack(studio.build([path])))
            path.write_text('{"id":"oops","hooks":"not a list"}', encoding="utf-8")
            self.assertNotIn("editor", unpack(studio.build([path], editable=True)))

    def test_report_handles_broken_json_and_untrusted_titles_without_touching_sources(self):
        with temp_dir() as tmp:
            bad = Path(tmp, "bad.json")
            bad.write_text("{", encoding="utf-8")
            draft = Path(tmp, "try_world.json")
            title = "</script><script>bad()</script>"
            raw = new_world.skeleton("try_world", title, "春", "码头")
            draft.write_bytes(compiler.dump(raw))
            bundle = studio.build([bad, draft])
            self.assertTrue(all(row["errors"] and not row["samples"] for row in bundle["entries"]))
            self.assertEqual(unpack(bundle, 1)["title"], title)
            self.assertNotIn(title, studio.render(bundle))
            self.assertEqual(draft.read_bytes(), compiler.dump(raw))
            self.assertEqual(bad.read_bytes(), b"{")

    def test_other_files_and_template_are_protected_and_reports_refresh(self):
        with temp_dir() as tmp:
            source = Path(tmp, "river.json")
            source.write_bytes(b"{}")
            target = Path(tmp, "existing.html")
            target.write_bytes(b"<p>saved</p>")
            args = [str(source), "--out"]
            self.assertEqual(run(studio.main, args + [str(target)])[0], 1)
            self.assertEqual(target.read_bytes(), b"<p>saved</p>")
            with self.assertRaises(ValueError):
                studio.check_target(studio.TEMPLATE)
            out = Path(tmp, "new", "report.html")
            self.assertEqual(run(studio.main, args + [str(out)])[0], 1)
            self.assertTrue(out.read_bytes().startswith(studio.MARK))
            source.write_bytes(compiler.dump(STORE.world("art_season_studios")))
            self.assertEqual(run(studio.main, args + [str(out)])[0], 0)
            self.assertIn("艺术季的酒局", out.read_text(encoding="utf-8"))
            self.assertIn("const data=/*__WORLDS__*/;", studio.TEMPLATE.read_text(encoding="utf-8"))

    def test_opening_clock_review_uses_actual_times_and_preserves_midnight(self):
        pack = copy.deepcopy(STORE.world("art_season_studios"))
        combo = next(c for c in pack["cast_combos"] if c["id"] == "combo_bar_cellar_keys")
        combo["stakes"]["meeting_reason"] = "打烊后，一本旧账簿从柜台后翻了出来。"
        activity = next(a for a in pack["daily_activities"] if a["id"] == "a_opening_party")
        activity["start_minute"] = 0
        pack["hooks"][0]["text"] = "你一把抓住了递来的雨伞。"
        data = dict(world=pack, content_version=STORE.index()["content_version"], tags=STORE.tags()["tags"])
        errors = []
        modes = {k: review.mode_report(pack, k, data, errors) for k in ("daily", "pressure")}
        clues = studio.editorial(pack, modes)
        timed = next(r for r in clues["timed"] if r["item"] == combo["id"])
        self.assertIn("00:00", timed["hours"])
        self.assertIn("02:00", timed["hours"])
        self.assertIn(pack["hooks"][0]["id"], [r["item"] for r in clues["agency"]])
        self.assertFalse(errors)

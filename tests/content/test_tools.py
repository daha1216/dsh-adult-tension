"""Content tools (CONTENT_BIBLE 8.2): new-world, verify-content --file, preview-openings."""

import contextlib
import copy
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

import _bootstrap  # noqa: F401
import compile_content
import new_world
import preview_openings
import review_world
from adult_tension.application import service
from adult_tension.domain import opening, simulation
from adult_tension.errors import AppError
from helpers.cli import REPO_ROOT, run_cli
from helpers.domain import STORE
from helpers.fs import temp_dir
from helpers.service import Ids, app

EXAMPLE = os.path.join(REPO_ROOT, "content-src", "examples", "custom_world.json")
POOLS = ("family", "given_female", "given_male", "given_neutral", "nickname_patterns")


def quiet(func, *args):
    with contextlib.redirect_stdout(io.StringIO()) as out:
        code = func(*args)
    return code, out.getvalue()


def described(payload, row_key):
    """The preview's one-line rendering of a new-game payload part."""
    if row_key == "player":
        p = payload["player"]
        return "%s（%s，%d 岁，%s）" % (p["name"], p["role"], p["age"], p["social_position"])
    return ["%s（%s，%d 岁，%s）" % (n["name"], n["role"], n["age"], n["gender"]) for n in payload["npcs"]]


class NewWorldTest(unittest.TestCase):
    def test_bad_metadata_never_creates_or_overwrites_a_draft(self):
        with temp_dir() as tmp:
            path = Path(tmp) / "demo_world.json"
            args = ["demo_world", "--title", "题" * 41, "--era", "当代", "--region", "某城", "--dir", tmp,
                    "--tone", "一,二,三,四,五,六,七,八,九"]
            code, text = quiet(new_world.main, args)
            self.assertEqual(code, 2)
            self.assertIn("$.title", text)
            self.assertIn("$.tone", text)
            self.assertFalse(path.exists())
            path.write_bytes(b"saved")
            self.assertEqual(quiet(new_world.main, args + ["--force"])[0], 2)
            self.assertEqual(path.read_bytes(), b"saved")

    def test_isolated_draft_does_not_enter_the_catalog(self):
        with temp_dir() as tmp, patch.object(compile_content, "SRC", tmp):
            drafts = os.path.join(tmp, "drafts")
            with patch.object(new_world, "DRAFT_DIR", drafts):
                args = ["early", "--title", "未完稿", "--era", "当代", "--region", "江南", "--draft"]
                self.assertEqual(quiet(new_world.main, args)[0], 0)
                self.assertEqual(quiet(new_world.main, args)[0], 2)
            self.assertTrue(Path(drafts, "early.json").exists())
            self.assertFalse(Path(tmp, "worlds").exists())
            self.assertEqual(review_world.source_path("early"), Path(drafts, "early.json"))
            Path(tmp, "worlds").mkdir()
            Path(tmp, "worlds", "early.json").write_text("{}", encoding="utf-8")
            code, text = quiet(review_world.main, ["early", "--json"])
            self.assertEqual(code, 1)
            self.assertIn("完整文件路径", json.loads(text)["errors"][0]["reason"])

    def test_a_skeleton_fails_verification_only_for_missing_content(self):
        with temp_dir() as tmp:
            args = ["demo_world", "--title", "演示", "--era", "当代", "--region", "某城", "--dir", tmp]
            self.assertEqual(quiet(new_world.main, args)[0], 0)
            path = os.path.join(tmp, "demo_world.json")
            code, env, _raw = run_cli(["verify-content", "--file", path], os.path.join(tmp, "d"))
            self.assertEqual((code, env["error"]["code"]), (10, "CONTENT_ERROR"))
            allowed = {"$." + f for f in new_world.LIST_FIELDS} | {"$.name_pools." + k for k in POOLS}
            details = env["error"]["details"]
            self.assertTrue(details)
            for d in details:
                self.assertIn(d["path"], allowed, d)
                self.assertTrue(any(w in d["reason"] for w in ("数量不足", "覆盖", "至少")), d)
                self.assertEqual(d["world"], "demo_world")
            # No overwrite without --force; ids are checked.
            self.assertEqual(quiet(new_world.main, args)[0], 2)
            self.assertEqual(quiet(new_world.main, args + ["--force"])[0], 0)
            self.assertEqual(quiet(new_world.main, ["Demo-World"] + args[1:])[0], 2)
            self.assertEqual(quiet(new_world.main, ["a" * 40] + args[1:])[0], 0)
            self.assertEqual(quiet(new_world.main, ["a" * 41] + args[1:])[0], 2)
            self.assertFalse(os.path.exists(os.path.join(tmp, "a" * 41 + ".json")))


class VerifyFileTest(unittest.TestCase):
    def test_custom_example_cannot_be_published_as_a_builtin(self):
        world = compile_content.read_json(EXAMPLE)
        world["status"] = "released"
        with temp_dir() as tmp:
            for name in ("content.json", "tags.json"):
                shutil.copyfile(os.path.join(compile_content.SRC, name), os.path.join(tmp, name))
            os.mkdir(os.path.join(tmp, "worlds"))
            with open(os.path.join(tmp, "worlds", world["id"] + ".json"), "wb") as handle:
                handle.write(compile_content.dump(world))
            with patch.object(compile_content, "SRC", tmp):
                files, problems = compile_content.compile_all()
            paths = {p["path"] for p in problems if p["world"] == world["id"]}
            self.assertIn("$.custom", paths)
            self.assertIn("$.character_templates", paths)
            self.assertEqual(files, {})

    def test_the_custom_example_verifies_with_its_openings(self):
        with temp_dir() as tmp:
            code, env, _raw = run_cli(["verify-content", "--file", EXAMPLE], os.path.join(tmp, "d"))
            self.assertEqual(code, 0, json.dumps(env, ensure_ascii=False)[:1500])
            self.assertEqual(env["data"]["world"], "custom_guesthouse")
            self.assertEqual(env["data"]["fixed_seed_openings"], {"count": 20, "failures": []})
            self.assertNotIn("stats", env["data"])

    def test_stats_preview_the_menu_and_use_the_draft_even_for_an_existing_id(self):
        entry = next(w for w in STORE.index()["worlds"] if w["id"] == "snowbound_onsen")
        with temp_dir() as tmp:
            data_dir = os.path.join(tmp, "d")
            code, env, _ = run_cli(["verify-content", "--world", entry["id"], "--stats"], data_dir)
            self.assertEqual(code, 0, env.get("error"))
            stats = env["data"]["worlds"][0]["stats"]
            self.assertEqual(stats["audience"], entry["audience"])
            self.assertEqual([t["id"] for t in stats["themes"]], entry["themes"])
            self.assertTrue(all(t["title"] for t in stats["themes"]))

            # Move a neutral character to the front without recompiling the menu.
            draft = copy.deepcopy(STORE.world_raw(entry["id"]))
            cards = draft["character_templates"]
            cards[0], cards[1] = cards[1], cards[0]
            path = os.path.join(tmp, "draft.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(draft, handle, ensure_ascii=False)
            code, env, _ = run_cli(["verify-content", "--file", path, "--stats"], data_dir)
            self.assertEqual(code, 0, env.get("error"))
            preview = env["data"]["stats"]
            self.assertEqual((stats["audience"], preview["audience"]), ("male", "any"))
            self.assertEqual(preview["audience_title"], "不限")
            self.assertEqual(preview["themes"], stats["themes"])

    def test_a_broken_file_is_reported_with_paths_and_a_missing_file_is_named(self):
        with open(EXAMPLE, encoding="utf-8") as handle:
            world = json.load(handle)
        world["locations"][1]["exits"] = ["cellar"]
        world["character_templates"][0]["age_range"] = [17, 30]
        with temp_dir() as tmp:
            path = os.path.join(tmp, "broken.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(world, handle, ensure_ascii=False)
            code, env, _raw = run_cli(["verify-content", "--file", path], os.path.join(tmp, "d"))
            self.assertEqual((code, env["error"]["code"]), (10, "CONTENT_ERROR"))
            found = {d["path"] for d in env["error"]["details"]}
            self.assertTrue({"$.locations[1].exits[0]", "$.character_templates[0].age_range"} <= found, found)
            code, env, _raw = run_cli(["verify-content", "--file", os.path.join(tmp, "nope.json")], os.path.join(tmp, "d"))
            self.assertEqual((code, env["error"]["details"][0]["path"]), (10, "$.file"))


class PreviewTest(unittest.TestCase):
    def test_preview_shows_what_new_game_opens_with_the_same_seed(self):
        pack = STORE.world("harbor_night_shift")
        version = STORE.index()["content_version"]
        with open(EXAMPLE, encoding="utf-8") as handle:
            custom = json.load(handle)
        custom_pack, _version = preview_openings.load_pack(None, EXAMPLE)
        with app() as ctx:
            ids = Ids()
            for mode in ("daily", "pressure"):
                for seed in (1, 2, 3):
                    row = preview_openings.preview(pack, version, mode, seed)
                    out = service.new_game(ctx, {"request_id": ids(), "mode": mode, "seed": seed, "include_drafts": True, "locks": {"world_id": pack["id"]}})
                    self.check(row, out["opening"])
                    row = preview_openings.preview(custom_pack, version, mode, seed)
                    out = service.new_game(ctx, {"request_id": ids(), "mode": mode, "seed": seed, "custom_world": custom})
                    self.check(row, out["opening"])

    def check(self, row, payload):
        self.assertEqual(row["signature"], payload["signature"])
        self.assertEqual(row["location"], payload["scene"]["location"])
        self.assertEqual(row["player"], described(payload, "player"))
        self.assertEqual(row["npcs"], described(payload, "npcs"))
        self.assertEqual(row["meeting_reason"], payload["tension"]["meeting_reason"])
        self.assertEqual(row["narrator_only"], payload["tension"]["narrator_only"])
        self.assertEqual(row["hook"], "%s：%s" % (payload["hook"]["kind"], payload["hook"]["text"]))

    def test_the_command_line_prints_each_seed(self):
        code, text = quiet(preview_openings.main, ["--world", "harbor_night_shift", "--mode", "pressure", "--seeds", "2", "--start", "5"])
        self.assertEqual(code, 0)
        self.assertEqual([line.split()[1] for line in text.splitlines() if line.startswith("种子")], ["5", "6"])
        code, text = quiet(preview_openings.main, ["--world", "x", "--mode", "daily", "--file", EXAMPLE, "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(len(json.loads(text)), 5)


class SourceReviewTest(unittest.TestCase):
    def test_explicit_male_loss_cannot_hide_behind_the_default_identity_fallback(self):
        pack = copy.deepcopy(STORE.world("harbor_night_shift"))
        clerk = next(i for i in pack["player_identities"] if i["id"] == "tally_clerk")
        clerk["gender"] = "female"
        clerk["title_patterns"] = [p for p in clerk["title_patterns"] if p["gender"] != "male"]
        pack, _ = compile_content.validate_source(pack, "harbor_night_shift.json")
        diff = review_world.compare_compiled(pack, review_world.menu_info(pack))
        self.assertFalse(diff["lost"])
        self.assertEqual({r["gender"] for r in diff["lost_identity_combos"]}, {"male", "nonbinary"})
        counts = {r["mode"]: (r["old"], r["new"]) for r in diff["identity_counts"]
                  if r["gender"] == "male" and r["identity"] == "tally_clerk"}
        self.assertEqual(counts, {"daily": (86, 0), "pressure": (119, 0)})

    def test_compare_separates_all_eligible_twists_from_the_three_displayed_choices(self):
        pack = copy.deepcopy(STORE.world("harbor_night_shift"))
        for twist in pack["twists"]:
            twist["requires"] = [t for t in twist["requires"] if t not in ("daily", "pressure")] + ["pressure"]
        diff = review_world.compare_compiled(pack, review_world.menu_info(pack))
        daily = next(r for r in diff["twist_changes"] if r["mode"] == "daily")
        self.assertEqual((daily["old"]["choices"], daily["new"]["choices"]), (3, 0))
        self.assertEqual(len(daily["lost"]), 8)
        self.assertFalse(daily["added"])
        pack = copy.deepcopy(STORE.world("harbor_night_shift"))
        pressure = pack["pressures"][0]["id"]
        next(t for t in pack["twists"] if t["id"] == "t_shop_sold")["requires"].append(pressure)
        changes = review_world.compare_compiled(pack, review_world.menu_info(pack))["twist_changes"]
        self.assertEqual({r["pressure_id"] for r in changes}, {None} | {p["id"] for p in pack["pressures"][1:]})
        self.assertTrue(all(r["lost"] == ["t_shop_sold"] and r["old"]["choices"] == r["new"]["choices"] == 3
                            for r in changes))

    def test_compare_shows_mixed_and_standby_impacts_and_card_tag_changes(self):
        pack = copy.deepcopy(STORE.world("harbor_night_shift"))
        for t in pack["character_templates"]:
            if t["id"] in ("crane_operator", "shift_lead"):
                t.update(gender="female", gender_reason="角色设定要求", tags=["gambling"])
        combo = next(c for c in pack["cast_combos"] if c["id"] == "combo_agent_number")
        combo["slots"] = ["ship_agent_rep"]
        diff = review_world.compare_compiled(pack, review_world.menu_info(pack))
        self.assertTrue(any(r["preference"] == "mixed" and "combo_tower_night" in r["lost_combos"]
                            for r in diff["preference_changes"]))
        self.assertTrue(any(r["combo"] == "combo_agent_number" and "shift_lead" in r["added"]
                            for r in diff["standby_changes"]))
        self.assertTrue(any(r["id"] == "crane_operator" and r["new"] == ["gambling"] for r in diff["tag_changes"]))

    def test_twist_can_activate_an_extra_card_without_changing_the_choice_count(self):
        pack = copy.deepcopy(STORE.world("harbor_night_shift"))
        twist = next(t for t in pack["twists"] if t["id"] == "t_old_slip")
        twist["requires"].append("shift_lead")
        diff = review_world.compare_compiled(pack, review_world.menu_info(pack))
        self.assertEqual(diff["twist_changes"], [])
        self.assertEqual(diff["requirement_changes"], [dict(id="t_old_slip", old=[], new=["shift_lead"])])

    def test_references_distinguish_real_links_placeholders_and_unrelated_enums(self):
        data = {"id": "critic", "slots": ["critic"], "text": "{critic}手里有{critic.name}的笔记",
                "nickname_patterns": [{"pattern": "老{family}"}], "pressure_modifiers": {"id": "{critic}先到"},
                "default_person": "second", "status": "released", "hooks": [{"id": "second"}]}
        self.assertEqual(set(review_world.references(data, "critic")),
                         {"$.slots[0]", "$.text", "$.pressure_modifiers.id"})
        self.assertEqual(list(review_world.references(data, "family")), ["$.nickname_patterns[0].pattern"])
        self.assertEqual(list(review_world.references(data, "id")), ["$.pressure_modifiers.id"])
        self.assertEqual(list(review_world.references(data, "second")), [])
        self.assertEqual(list(review_world.references(data, "released")), [])

    def test_review_command_works_as_a_module_and_in_isolated_python(self):
        for flags in (["-m", "tools.review_world"], ["-I", "tools/review_world.py"]):
            proc = subprocess.run([sys.executable, "-B", *flags, "echo_studio", "--refs", "second", "--json"],
                                  capture_output=True, cwd=REPO_ROOT)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(json.loads(proc.stdout)["references"], [])

    def test_compact_failures_keep_the_review_and_explain_why_no_copy_was_written(self):
        with temp_dir() as tmp:
            path = Path(tmp, "harbor_night_shift.json")
            pack = copy.deepcopy(STORE.world(path.stem))
            path.write_bytes(compile_content.dump(pack))
            for dest in (path, Path(tmp, "missing", "copy.json")):
                code, text = quiet(review_world.main, [str(path), "--compact-to", str(dest), "--json"])
                self.assertEqual(code, 1)
                report = json.loads(text)
                self.assertIn("daily", report["modes"])
                self.assertEqual(report["errors"][-1]["path"], "--compact-to")
                self.assertNotIn("compact_to", report)
            self.assertEqual(compile_content.read_json(path), pack)
            for card in pack["character_templates"]:
                if card["id"] != "shift_lead":
                    card.update(gender="male", gender_reason="角色设定要求")
            dest = Path(tmp, "copy.json")
            report = review_world.review(pack, path.name, compact_to=dest)
            self.assertTrue(any("base1" in e["path"] for e in report["errors"]))
            self.assertIn("未写入", report["errors"][-1]["reason"])
            self.assertFalse(dest.exists())

    def test_compare_detects_a_lost_identity_even_if_every_scene_remains(self):
        previous = STORE.world("harbor_night_shift")
        pack = copy.deepcopy(previous)
        combo = next(c for c in pack["cast_combos"] if c["id"] == "combo_tower_night")
        combo["identity_ids"] = ["crane_mechanic"]
        conditions = opening.normalize_conditions({"mode": "daily", "locks": {
            "combo_id": combo["id"], "identity_id": "tally_clerk"}})
        self.assertTrue(opening.plan_candidates(previous, "daily", conditions)[0])
        self.assertFalse(opening.plan_candidates(pack, "daily", conditions)[0])
        diff = review_world.compare_compiled(pack, review_world.menu_info(pack))
        self.assertFalse(diff["lost"])
        self.assertFalse(diff["added"])
        self.assertFalse(diff["added_identity_combos"])
        self.assertEqual({(x["identity"], x["combo"]) for x in diff["lost_identity_combos"]},
                         {("tally_clerk", combo["id"])})
        self.assertEqual({x["mode"] for x in diff["lost_identity_combos"]}, {"daily", "pressure"})
        self.assertEqual({x["gender"] for x in diff["lost_identity_combos"]}, {"default", "male", "female", "nonbinary"})
        self.assertEqual(len(diff["lost_identity_combos"]), 8)

    def test_partial_base_is_checked_before_any_world_inherits_it(self):
        with temp_dir() as tmp, patch.object(compile_content, "SRC", tmp):
            folder = Path(tmp, "bases")
            folder.mkdir()
            base = dict(id="coast", schema_version=1, base=True, name_pools={"family": ["陈"]})
            path = folder / "coast.json"
            path.write_bytes(compile_content.dump(base))
            self.assertEqual(compile_content.load_bases(), ({"coast": base}, []))
            base["name_pools"]["given_unknown"] = ["平"]
            base["rules"] = [{"id": "watch"}]
            path.write_bytes(compile_content.dump(base))
            bases, errors = compile_content.load_bases()
            self.assertFalse(bases)
            self.assertEqual({e["path"] for e in errors}, {"$.name_pools.given_unknown", "$.rules[0].text"})
            self.assertTrue(all(e["world"] == "bases/coast.json" for e in errors))

    def test_unused_bases_are_checked_but_do_not_block_an_unrelated_preview(self):
        src = Path(compile_content.SRC)
        with temp_dir() as tmp, patch.object(compile_content, "SRC", tmp):
            folder = Path(tmp, "bases")
            folder.mkdir()
            shutil.copyfile(src / "tags.json", Path(tmp, "tags.json"))
            raw = compile_content.read_json(src / "worlds" / "harbor_night_shift.json")
            raw["extends"] = "coast"
            base = dict(schema_version=1, base=True, id="coast", rules=raw["rules"][:1])
            raw["rules"] = raw["rules"][1:]
            (folder / "shore.json").write_bytes(compile_content.dump(base))
            bad = dict(base, id="elsewhere", era="旧城电梯", forbidden_terms=["电梯"],
                       rules=[dict(id="local", text="电梯禁止夜用"), dict(id="local", text="夜里闭门")],
                       name_pools=dict(given_male=["海"], given_neutral=["海"]))
            (folder / "bad.json").write_bytes(compile_content.dump(bad))
            warnings = []
            bases, problems = compile_content.load_bases(warn=warnings.append)
            self.assertEqual(set(bases), {"coast"})
            self.assertTrue(any("shore.json" in line and "coast" in line for line in warnings))
            self.assertEqual({e["path"] for e in problems},
                             {"$.era", "$.rules[0].text", "$.rules[1].id", "$.name_pools.given_neutral[0]"})
            (folder / "other.json").write_bytes(b'{"id":"other","unknown":true}')
            (folder / "broken.json").write_bytes(b'{"id":')
            _, problems = compile_content.load_bases()
            self.assertEqual({e["world"] for e in problems}, {"bases/bad.json", "bases/other.json", "bases/broken.json"})
            world, _ = compile_content.validate_source(raw, "demo.json")
            self.assertEqual(world["rules"][0], base["rules"][0])
            for parent, filename in (("elsewhere", "bad"), ("other", "other"), ("broken", "broken")):
                with self.assertRaises(AppError) as caught:
                    compile_content.validate_source(dict(raw, extends=parent), "demo.json")
                self.assertEqual({e["world"] for e in caught.exception.details}, {"bases/%s.json" % filename})
            (folder / "another.json").write_bytes(compile_content.dump(dict(base, era=123)))
            with self.assertRaises(AppError) as caught:
                compile_content.validate_source(raw, "demo.json")
            self.assertTrue(any("重复" in e["reason"] for e in caught.exception.details))

    def test_refresh_never_publishes_partial_generator_outputs(self):
        src = Path(compile_content.SRC)
        with temp_dir() as tmp:
            root = Path(tmp)
            source = root / "content-src"
            skill = root / "skill" / "adult-tension"
            out = skill / "content"
            refs = skill / "references"
            cal = root / "tests" / "e2e" / "calibration"
            for directory in (out, refs, cal, root / "tools", source / "worlds"):
                directory.mkdir(parents=True)
            for rel in ("tags.json", "content.json", "worlds/harbor_night_shift.json"):
                shutil.copyfile(src / rel, source / rel)
            lock = source / "content.lock.json"
            saved = (out / "index.json", refs / "worlds.md", cal / "good-1.json")
            for path in saved:
                path.write_bytes(b"previous")
            # Real subprocesses intentionally leave partial output before exiting.
            gen = root / "tools" / "gen_references.py"
            script = ("import sys, pathlib\n"
                      "stage = pathlib.Path(sys.argv[2])\n"
                      "(stage / %r).write_bytes(b'partial')\n"
                      "sys.exit(%d)\n")
            with patch.multiple(compile_content._runtime, REPO_ROOT=tmp, SKILL_ROOT=str(skill)), \
                    patch.multiple(compile_content, SRC=str(source), OUT=str(out), LOCK=str(lock)):
                for ref_code, cal_code, expected in ((9, 0, 9), (0, 8, 8), (0, 0, 1)):
                    gen.write_text(script % ("references/worlds.md", ref_code), encoding="utf-8")
                    (cal / "build.py").write_text(script % ("calibration/good-1.json", cal_code), encoding="utf-8")
                    code, message = quiet(compile_content.main, ["--refresh"])
                    self.assertEqual(code, expected, message)
                    self.assertIn("--check --refresh", message)
                    self.assertFalse(lock.exists())
                    self.assertEqual(list(out.iterdir()), [out / "index.json"])
                    for path in saved:
                        self.assertEqual(path.read_bytes(), b"previous")

    def test_damaged_version_lock_is_a_source_error_without_writes_or_tracebacks(self):
        src = Path(compile_content.SRC)
        with temp_dir() as tmp:
            root = Path(tmp)
            (root / "worlds").mkdir()
            for rel in ("tags.json", "content.json", "worlds/harbor_night_shift.json"):
                shutil.copyfile(src / rel, root / rel)
            lock = root / "content.lock.json"
            out = root / "compiled"
            with patch.multiple(compile_content, SRC=tmp, LOCK=str(lock), OUT=str(out)):
                for data in (b'{"content_version":"a","content_version":"b"}', b'{}', b'null',
                             b'{"content_version":"bad","fingerprint":"x"}'):
                    lock.write_bytes(data)
                    code, text = quiet(compile_content.main, [])
                    self.assertEqual(code, 1)
                    self.assertIn("content.lock.json", text)
                    self.assertNotIn("Traceback", text)
                    self.assertEqual(lock.read_bytes(), data)
                    self.assertFalse(out.exists())

    def test_pressure_outside_the_default_pool_is_actually_checked_for_twists(self):
        pack = copy.deepcopy(STORE.world("harbor_night_shift"))
        for template in pack["character_templates"]:
            if template["id"] in ("clinic_nurse", "lashing_worker", "shift_lead"):
                template["gender"] = "male"
        pressure = next(p for p in pack["pressures"] if p["id"] == "p_injury_coverup")
        pressure["hook_ids"] = ["h_bandage"]
        self.assertNotIn(pressure["id"], review_world.candidates(pack, "pressure")[2])
        conditions = opening.normalize_conditions({"mode": "pressure", "player": {"gender": "female"},
                                                   "locks": {"pressure_id": pressure["id"]}})
        state, _ = opening.build(pack, 1, conditions, "test")
        choices, _ = simulation.requested_twists(state, pack)
        report = review_world.mode_report(pack, "pressure", {"world": pack, "tags": STORE.tags()["tags"],
                                                              "content_version": "test"}, [])
        self.assertEqual(report["twists"][pressure["id"]], len(choices))
        self.assertIn(pressure["id"], report["extra_items"]["female"])

    def test_compare_shows_lost_location_even_when_the_hook_still_works(self):
        pack = copy.deepcopy(STORE.world("harbor_night_shift"))
        next(h for h in pack["hooks"] if h["id"] == "h_torch")["location_ids"] = ["berth_7"]
        pack["premise"] += " 今天有雾。"
        with temp_dir() as tmp:
            path = Path(tmp, pack["id"] + ".json")
            path.write_bytes(compile_content.dump(pack))
            code, text = quiet(review_world.main, [str(path), "--compare", "--json"])
            self.assertEqual(code, 0, text)
            diff = json.loads(text)["comparison"]
            self.assertEqual(diff["menu"]["summary"]["new"], pack["premise"])
            self.assertFalse(diff["removed_ids"])
            self.assertFalse(diff["added"])
            self.assertTrue(diff["lost"])
            for row in diff["lost"]:
                self.assertEqual((row["location"], row["hook"]), ("container_yard", "h_torch"))
            self.assertEqual(compile_content.read_json(path), pack)

    def test_preview_and_compiler_share_source_tags_base_expansion_and_menu(self):
        src = Path(compile_content.SRC)
        raw = compile_content.read_json(src / "worlds" / "harbor_night_shift.json")
        with temp_dir() as tmp, patch.object(compile_content, "SRC", tmp):
            root = Path(tmp)
            for folder in ("worlds", "bases"):
                (root / folder).mkdir()
            shutil.copyfile(src / "content.json", root / "content.json")
            tags = compile_content.read_json(src / "tags.json")
            tags["tags"].append(dict(tags["tags"][0], id="fresh_tag"))
            (root / "tags.json").write_bytes(compile_content.dump(tags))
            raw["content_tags"].append("fresh_tag")
            raw["extends"] = "coast"
            base = dict(id="coast", schema_version=1, base=True, rules=raw["rules"][:1], customs=raw["customs"][:1])
            raw["rules"] = raw["rules"][1:]
            raw["customs"] = raw["customs"][1:]
            path = root / "worlds" / (raw["id"] + ".json")
            path.write_bytes(compile_content.dump(raw))
            code, text = quiet(review_world.main, [str(path), "--json"])
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(text)["errors"][0]["path"], "$.extends")
            (root / "bases" / "shore.json").write_bytes(compile_content.dump(base))
            (root / "menu.json").write_bytes(compile_content.dump({raw["id"]: {"themes": ["stage_salon"]}}))
            files, problems = compile_content.compile_all()
            self.assertFalse(problems)
            pack, _ = preview_openings.load_pack(None, str(path))
            self.assertEqual(compile_content.dump(pack), files["worlds/" + path.name])
            self.assertIsNone(pack["extends"])
            self.assertNotIn("themes", pack)
            self.assertEqual(pack["rules"][0]["id"], base["rules"][0]["id"])
            dest = root / "short.json"
            args = [raw["id"], "--compact-to", str(dest), "--json"]
            code, text = quiet(review_world.main, args)
            self.assertEqual(code, 0, text)
            report = json.loads(text)
            self.assertTrue(report["defaults"])
            self.assertEqual(report["menu"]["themes"], ["stage_salon"])
            self.assertEqual(compile_content.read_json(dest)["extends"], "coast")
            self.assertEqual(preview_openings.load_pack(None, str(dest))[0], pack)
            self.assertEqual(compile_content.read_json(path), raw)
            dest.write_bytes(b"kept")
            self.assertEqual(quiet(review_world.main, args)[0], 1)
            self.assertEqual(dest.read_bytes(), b"kept")
            (root / "bases" / "duplicate.json").write_bytes(compile_content.dump(base))
            files, problems = compile_content.compile_all()
            self.assertFalse(files)
            self.assertTrue(any(p["path"] == "$.id" and "重复" in p["reason"] for p in problems))
            code, text = quiet(preview_openings.main, ["--file", str(path), "--mode", "daily"])
            self.assertEqual(code, 1)
            self.assertIn("重复", text)

    def test_references_remain_searchable_during_repairs_and_duplicates_are_rejected(self):
        with temp_dir() as tmp:
            path = Path(tmp, "partial.json")
            path.write_bytes(compile_content.dump({
                "id": "dock", "slots": ["dock", "dock_east"], "text": "{dock.name}在这里",
                "other": "{dock_east.name}", "pressure_modifiers": {"dock": "优先"},
            }))
            code, text = quiet(review_world.main, [str(path), "--refs", "dock", "--json"])
            self.assertEqual(code, 0)
            self.assertEqual(set(json.loads(text)["references"]), {"$.slots[0]", "$.text", "$.pressure_modifiers.dock"})
            self.assertEqual(quiet(review_world.main, [str(path)])[0], 1)
            path.write_text('{"id":"dock","id":"east"}', encoding="utf-8")
            code, text = quiet(review_world.main, [str(path), "--json"])
            self.assertEqual(code, 1)
            self.assertIn("重复", json.loads(text)["errors"][0]["reason"])

    def test_review_measures_initial_twists_and_flags_location_and_unused_writing(self):
        pack = copy.deepcopy(STORE.world("harbor_night_shift"))
        combo = next(c for c in pack["cast_combos"] if c["id"] == "combo_agent_number")
        place = next(l for l in pack["locations"] if len(l["name"]) >= 3)
        combo["stakes"]["meeting_reason"] = "两人约好在%s核对轮班表。" % place["name"]
        pack["tension_engines"].append(dict(id="unused", text="一封无署名的调岗函夹在交班记录里。"))
        for i, twist in enumerate(pack["twists"]):
            roles = [key for key in twist["requires"] if key not in ("daily", "pressure")]
            twist["requires"] = roles + ["pressure" if i else "daily"]
        report = review_world.review(pack, pack["id"] + ".json")
        self.assertFalse(report["errors"])
        self.assertTrue(any("unused" in note for note in report["notes"]))
        self.assertTrue(any(v["combo"] == combo["id"] for v in report["modes"]["daily"]["places"]))
        self.assertEqual(report["modes"]["daily"]["twist_min"], 1)
        for mode, row in report["modes"].items():
            cond = opening.normalize_conditions({"mode": mode})
            state, _ = opening.build(pack, 1, cond, "test")
            choices, _ = simulation.requested_twists(state, pack)
            self.assertEqual(row["twist_min"], len(choices))
            self.assertEqual(row["fixed"], 10)
            self.assertLessEqual(row["max_bytes"]["full"], 32768)
            self.assertLessEqual(row["max_bytes"]["brief"], 6144)

    def test_preview_by_location_and_combo_reproduces_the_actual_plan(self):
        pack = STORE.world("harbor_night_shift")
        args = ["--world", pack["id"], "--mode", "pressure", "--seeds", "1", "--start", "3", "--gender", "female"]
        cond = opening.normalize_conditions({"mode": "pressure", "player": {"gender": "female"}})
        plan = opening.plan(pack, 3, cond)[0]
        args.extend(["--item", plan["pressure_id"], "--identity", plan["identity_id"]])
        args.extend(["--combo", plan["combo_id"], "--hook", plan["hook_id"], "--location", plan["location_id"]])
        code, text = quiet(preview_openings.main, args + ["--json"])
        self.assertEqual(code, 0, text)
        self.assertEqual(json.loads(text)[0]["signature"], plan["signature"])
        self.assertEqual(json.loads(text)[0]["identity_id"], plan["identity_id"])
        code, text = quiet(preview_openings.main, args[:-1] + ["no_such_place"])
        self.assertEqual(code, 1)
        self.assertIn("NO_MATCH", text)


class ReferencesFreshTest(unittest.TestCase):
    def test_generated_references_match_the_compiled_content(self):
        """references/*.md are generated from the runtime and content; a stale file tells the host a wrong world list."""
        import subprocess
        import sys

        script = os.path.join(REPO_ROOT, "tools", "gen_references.py")
        done = subprocess.run([sys.executable, "-B", script, "--check"], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)


if __name__ == "__main__":
    unittest.main()

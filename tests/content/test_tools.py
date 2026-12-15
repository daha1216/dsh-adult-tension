"""Content tools (CONTENT_BIBLE 8.2): new-world, verify-content --file, preview-openings."""

import contextlib
import copy
import io
import json
import os
import shutil
import unittest
from unittest.mock import patch

import _bootstrap  # noqa: F401
import compile_content
import new_world
import preview_openings
from adult_tension.application import service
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
        self.assertEqual(row["hook"], "%s：%s" % (payload["hook"]["kind"], payload["hook"]["text"]))

    def test_the_command_line_prints_each_seed(self):
        code, text = quiet(preview_openings.main, ["--world", "harbor_night_shift", "--mode", "pressure", "--seeds", "2", "--start", "5"])
        self.assertEqual(code, 0)
        self.assertEqual([line.split()[1] for line in text.splitlines() if line.startswith("种子")], ["5", "6"])
        code, text = quiet(preview_openings.main, ["--world", "x", "--mode", "daily", "--file", EXAMPLE, "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(len(json.loads(text)), 5)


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

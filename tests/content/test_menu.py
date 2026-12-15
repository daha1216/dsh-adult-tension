"""Menu overrides belong to the compiled index, never the world snapshot."""

import json
import os
import shutil
import unittest
from contextlib import ExitStack
from unittest.mock import patch

import _bootstrap  # noqa: F401
import compile_content
from adult_tension.application import service, verify
from adult_tension.errors import AppError
from helpers.fs import temp_dir
from helpers.service import Ids, app, session


class MenuCompilerTest(unittest.TestCase):
    def setUp(self):
        src = compile_content.SRC
        stack = ExitStack()
        self.addCleanup(stack.close)
        tmp = stack.enter_context(temp_dir())
        for name in ("content.json", "tags.json"):
            shutil.copyfile(os.path.join(src, name), os.path.join(tmp, name))
        os.mkdir(os.path.join(tmp, "worlds"))
        name = "harbor_night_shift.json"
        shutil.copyfile(os.path.join(src, "worlds", name), os.path.join(tmp, "worlds", name))
        self.menu = os.path.join(tmp, "menu.json")
        stack.enter_context(patch.object(compile_content, "SRC", tmp))

    def compile(self, override=None):
        if override is not None:
            with open(self.menu, "w", encoding="utf-8") as handle:
                json.dump(override, handle)
        return compile_content.compile_all()

    def test_partial_overrides_only_affect_the_index(self):
        original, problems = self.compile()
        self.assertEqual(problems, [])
        before = json.loads(original["index.json"])["worlds"][0]
        for change in ({"audience": "female"}, {"themes": ["stage_salon", "folk_occult"]}):
            files, problems = self.compile({before["id"]: change})
            self.assertEqual(problems, [])
            self.assertEqual(json.loads(files["index.json"])["worlds"], [dict(before, **change)])
            self.assertEqual([p for p in files if files[p] != original[p]], ["index.json"])

    def test_invalid_menu_cannot_publish_or_change_safety_tags(self):
        files, problems = self.compile({
            "unknown_world": {},
            "harbor_night_shift": {
                "status": "released", "content_tags": [], "audience": "other",
                "themes": ["stage_salon", "unknown_theme"],
            },
        })
        self.assertEqual(files, {})
        paths = {p["path"] for p in problems if p["world"] == "menu.json"}
        self.assertIn("$.unknown_world", paths)
        for suffix in ("status", "content_tags", "audience", "themes[1]"):
            self.assertIn("$.harbor_night_shift." + suffix, paths)
        for value in ({}, {"themes": []}, {"themes": ["stage_salon", "stage_salon"]}):
            files, problems = self.compile({"harbor_night_shift": value})
            self.assertFalse(files)
            self.assertTrue(problems)
        with open(self.menu, "w", encoding="utf-8") as handle:
            handle.write('{"harbor_night_shift": {}, "harbor_night_shift": {"audience":"any"}}')
        with self.assertRaises(AppError):
            self.compile()


class MenuPreviewTest(unittest.TestCase):
    def test_draft_inference_and_compiled_menu_are_distinct(self):
        with app() as ctx:
            path = os.path.join(compile_content.SRC, "worlds", "echo_studio.json")
            draft = verify.run(ctx, {"file": path, "stats": True})["stats"]
            self.assertNotIn("menu", draft)
            self.assertEqual(draft["theme_inference"], "fallback")
            self.assertEqual([t["id"] for t in draft["themes"]], ["chaebol_workplace"])
            stats = verify.run(ctx, {"world": "echo_studio", "stats": True, "skip_diversity": True})["worlds"][0]["stats"]
            self.assertEqual(stats["themes"], draft["themes"])
            self.assertTrue(stats["menu"]["differs"])
            self.assertEqual([t["id"] for t in stats["menu"]["themes"]], ["stage_salon"])
            self.assertEqual(stats["menu"]["audience"], draft["audience"])
            query = {"query": "echo_studio", "theme": "stage_salon"}
            self.assertEqual(service.list_worlds(ctx, query)["worlds"], [])
            shown = service.list_worlds(ctx, dict(query, include_drafts=True))
            self.assertEqual([w["id"] for w in shown["worlds"]], ["echo_studio"])

    def test_remix_obeys_the_same_draft_switch_as_the_menu(self):
        with app() as ctx:
            ids = Ids()
            draft = ctx.content().world("echo_studio")
            roles = {t["public_role"] for t in draft["character_templates"]}
            for field, value in (("world_ids", draft["id"]), ("character_queries", draft["title"])):
                request = {"mode": "daily", "seed": 1, "remix": {field: [value], "mode_type": "same_era"}}
                with self.assertRaises(AppError) as hidden:
                    service.new_game(ctx, dict(request, request_id=ids(), include_drafts=False))
                self.assertEqual(hidden.exception.code, "NOT_FOUND")
                self.assertEqual(hidden.exception.details[0]["path"], "$.remix.%s[0]" % field)
                game = service.new_game(ctx, dict(request, request_id=ids(), include_drafts=True))
                world = session(ctx, game["session_id"])["content"]["world"]
                self.assertIn(world["character_templates"][0]["public_role"], roles)
                self.assertTrue(roles & {n["role"] for n in game["opening"]["npcs"]})

            random_game = service.new_game(ctx, dict(request_id=ids(), mode="daily", seed=1, remix={}))
            random_world = session(ctx, random_game["session_id"])["content"]["world"]
            self.assertFalse(roles & {t["public_role"] for t in random_world["character_templates"]})

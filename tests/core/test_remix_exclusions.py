"""Content exclusions in real remix openings, including the standby card."""

import unittest
from contextlib import ExitStack

import _bootstrap  # noqa: F401
from adult_tension.application import service
from adult_tension.domain import remix
from adult_tension.errors import AppError
from adult_tension.persistence import repo
from helpers.service import Ids, app, session


class RemixExclusionTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.ctx = stack.enter_context(app())
        self.ids = Ids()

    def start(self, seed, tags=(), **kwargs):
        request = dict(request_id=self.ids(), mode="daily", audience="male", seed=seed,
                       remix={}, excludes={"content_tags": list(tags)})
        request.update(kwargs)
        game = service.new_game(self.ctx, request)
        world = session(self.ctx, game["session_id"])["content"]["world"]
        self.assertFalse(set(tags).intersection(world["content_tags"]))
        for card in world["character_templates"]:
            self.assertFalse(set(tags).intersection(card["tags"]), card["public_role"])
        return world, game["opening"]["npcs"]

    def test_compatible_draw_is_unchanged_and_standby_cannot_block_both_leads(self):
        mansion = {"mode_type": "liminal_mansion"}
        before = self.start(12, remix=mansion)
        self.assertEqual(self.start(12, ["workplace"], remix=mansion), before)
        original, _ = self.start(2, remix={"count": 2})
        self.assertIn("disaster", original["content_tags"])
        fixed, _ = self.start(2, ["disaster"], remix={"count": 2})
        old_roles = [t["public_role"] for t in original["character_templates"]]
        new_roles = [t["public_role"] for t in fixed["character_templates"]]
        self.assertEqual(old_roles[:2], new_roles[:2])
        self.assertNotEqual(old_roles[2], new_roles[2])

    def test_retry_stays_in_audience_and_one_era_and_is_reproducible(self):
        tags = ["workplace", "workplace_power"]
        world, npcs = self.start(1, tags, audience="female", remix={"count": 4})
        self.assertEqual(self.start(1, tags[::-1], audience="female", remix={"count": 4}), (world, npcs))
        store = self.ctx.content()
        sources = {t["public_role"]: e for e in store.index()["worlds"] if e["status"] == "released"
                   for t in store.world_raw(e["id"])["character_templates"]}
        picked = [sources[t["public_role"]] for t in world["character_templates"]]
        self.assertEqual(len({e["id"] for e in picked}), 4)
        self.assertEqual(len({remix._era_bucket(e["era"]) for e in picked}), 1)
        for entry in picked:
            self.assertIn(entry["audience"], ("female", "any"))
            self.assertFalse(set(tags).intersection(entry["content_tags"]))

    def test_excluded_source_or_card_never_replaces_a_named_character(self):
        for field, values, tag in (
            ("world_ids", ["harbor_night_shift"], "workplace"),
            ("character_queries", ["摄影师"], "romance_light"),
            ("character_queries", ["歌剧院首席特级芭蕾女台柱", "摄影师", "独立纪实摄影师"], "workplace"),
        ):
            with self.subTest(values=values):
                with self.assertRaises(AppError) as failed:
                    self.start(2, [tag], remix={field: values})
                error = failed.exception
                self.assertEqual(error.code, "NO_MATCH")
                self.assertIn("$.remix.%s[0]" % field, [d["path"] for d in error.details])
                self.assertIn(tag, error.message)
                self.assertTrue(error.extra["relax"])
        self.assertFalse(repo.has_sessions(self.ctx.db()))

    def test_world_only_can_use_another_card_but_a_named_card_is_fixed(self):
        wid = "symphony_hall_cello_repair_deadline"
        request = {"world_ids": [wid]}
        _, npcs = self.start(7, ["workplace"], audience="female", remix=request)
        roles = {t["public_role"] for t in self.ctx.content().world(wid)["character_templates"]}
        self.assertTrue(roles.intersection(n["role"] for n in npcs))
        with self.assertRaises(AppError) as failed:
            self.start(7, ["workplace"], audience="female",
                       remix=dict(request, character_queries=["大音乐厅首席调律总师"]))
        self.assertEqual(failed.exception.code, "NO_MATCH")

    def test_refill_respects_named_slots_and_combo_lock(self):
        roles = ["摄影师", "独立纪实摄影师"]
        request = {"count": 2, "character_queries": roles, "mode_type": "liminal_mansion"}
        _, npcs = self.start(2, ["workplace"], mode="pressure", remix=request, locks={"combo_id": "rmx_combo_allstar"})
        self.assertCountEqual([n["role"] for n in npcs], roles)
        with self.assertRaises(AppError) as failed:
            self.start(2, ["workplace"], remix=request, locks={"combo_id": "rmx_combo_npc_high"})
        self.assertEqual(failed.exception.code, "NO_MATCH")

    def test_no_match_when_required_tag_or_same_era_capacity_prevents_refill(self):
        scarce = ["explicit", "workplace", "disaster"]
        for tags in (["intimate"], scarce, ["romance_light", "explicit", "workplace_power", "crime"]):
            with self.subTest(tags=tags):
                with self.assertRaises(AppError) as failed:
                    self.start(5, tags)
                self.assertEqual(failed.exception.code, "NO_MATCH")
                self.assertIn("$.excludes.content_tags", [d["path"] for d in failed.exception.details])
        self.assertFalse(repo.has_sessions(self.ctx.db()))
        self.start(5, scarce, remix={"mode_type": "liminal_mansion"})

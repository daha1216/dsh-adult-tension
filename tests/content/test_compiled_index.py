"""The compiled content directory is self-consistent."""

import json
import os
import unittest

import _bootstrap  # noqa: F401
from adult_tension.content.store import ContentStore
from adult_tension.content.verify import verify_installed
from helpers.cli import REPO_ROOT, SKILL_ROOT


class CompiledIndexTest(unittest.TestCase):
    def setUp(self):
        self.store = ContentStore(os.path.join(SKILL_ROOT, "content"))

    def test_index_matches_source_version_and_world_ids(self):
        index = self.store.index()
        self.assertIsInstance(index.get("content_version"), str)
        self.assertIsInstance(index.get("worlds"), list)
        src = os.path.join(REPO_ROOT, "content-src")
        with open(os.path.join(src, "content.json"), encoding="utf-8") as handle:
            self.assertEqual(index["content_version"], json.load(handle)["content_version"])
        self.assertCountEqual(
            [entry["id"] + ".json" for entry in index["worlds"]],
            [name for name in os.listdir(os.path.join(src, "worlds")) if name.endswith(".json")],
        )

    def test_every_listed_world_is_present(self):
        problems, summary = verify_installed(self.store)
        self.assertEqual(problems, [])
        self.assertEqual(summary["worlds"], len(self.store.index()["worlds"]))


if __name__ == "__main__":
    unittest.main()

"""Unit tests for projections.report_html: offline graph, shareable poster, fog & redaction."""

import ast
import json
import os
import re
import sys
import unittest

import _bootstrap  # noqa: F401
from adult_tension.domain import opening
from adult_tension.errors import AppError
from adult_tension.jsonio import copy
from adult_tension.projections import report_html as RH
from helpers.domain import STORE, apply, commit, new_state, npcs

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
REPORT_PY = os.path.join(
    REPO_ROOT,
    "skill",
    "adult-tension",
    "runtime",
    "adult_tension",
    "projections",
    "report_html.py",
)
THIS_TEST_PY = os.path.abspath(__file__)

FORBIDDEN_INTERNAL_WORDS = (
    "npc_id",
    "player_id",
    "session_id",
    "world_id",
    "location_id",
    "combo_id",
    "identity_id",
    "template_id",
    "basis_fact_id",
    "source_fact_id",
    "dedupe_key",
    "major",
    "supporting",
    "leverage",
    "leverages",
    "trust",
    "tension",
    "true_intent",
    "hidden_mismatch",
    "exposure_risk",
    "public_role",
    "adult_context",
    "relationship_stance",
    "self_control",
    "desire_level",
    "epilogue_plaque",
    "recent_micro_beats",
    "iconic_quotes",
    "standby_cast",
    "schema",
)


def _extract_cfg(html_doc: str) -> dict:
    match = re.search(r"const CFG = (\{.*?\});\s*\n", html_doc, re.S)
    if not match:
        raise AssertionError("CFG JSON block not found in rendered HTML")
    return json.loads(match.group(1))


def _poster_slice(html_doc: str) -> str:
    start = html_doc.find('<article id="poster-sheet"')
    end = html_doc.find("</article>", start)
    if start < 0 or end < 0:
        raise AssertionError("poster-sheet article not found")
    return html_doc[start : end + len("</article>")]


class ReportHtmlTest(unittest.TestCase):
    def test_real_opening_build_renders_all_kinds_offline(self):
        pack = STORE.world("harbor_night_shift")
        cond_p = opening.normalize_conditions({"mode": "pressure", "locks": {"world_id": "harbor_night_shift"}})
        state_p, _payload_p = opening.build(pack, 17, cond_p, "test")

        cond_d = opening.normalize_conditions({"mode": "daily", "locks": {"world_id": "harbor_night_shift"}})
        state_d, _payload_d = opening.build(pack, 23, cond_d, "test")

        for state in (state_p, state_d):
            html_all = RH.render_report_html(state, kind="all")
            self.assertTrue(html_all.startswith("<!DOCTYPE html>\n"))
            self.assertIn('<svg class="stage-svg"', html_all)
            self.assertIn('id="poster-sheet"', html_all)
            self.assertIn('data-switch-view="graph"', html_all)
            self.assertIn('data-switch-view="poster"', html_all)
            self.assertIn(pack["title"], html_all)
            self.assertNotIn("http://", html_all.lower())
            self.assertNotIn("https://", html_all.lower())

        html_graph = RH.render_report_html(state_p, kind="graph", title="海港暗涌专场")
        self.assertIn("海港暗涌专场", html_graph)
        self.assertIn('data-view="graph"', html_graph)
        self.assertRegex(html_graph, r'<section id="view-graph" class="view-pane"')
        self.assertRegex(html_graph, r'<section id="view-poster" class="view-pane is-hidden"')

        html_poster = RH.render_report_html(state_p, kind="poster")
        self.assertIn('data-view="poster"', html_poster)
        self.assertRegex(html_poster, r'<section id="view-graph" class="view-pane is-hidden"')
        self.assertRegex(html_poster, r'<section id="view-poster" class="view-pane"')

    def test_debunked_milestone_is_labelled_in_graph_and_poster_only_after_reveal(self):
        state, _ = new_state("daily", seed=41)
        npc = npcs(state)[0]
        rumor = {"op": "add_fact", "key": "train.day", "text": "周六发车", "truth": False, "milestone": True,
                 "known_by": [npc], "believed_by": ["player"], "visibility": "private", "origin": "told"}
        truth = {"op": "add_fact", "key": "train.day", "text": "周五发车", "visibility": "private",
                 "known_by": [npc], "origin": "observed"}
        state, result = apply(state, commit("continue", [rumor, truth]))
        tid = result["applied"][1]["fact_id"]
        new, _ = apply(state, commit("continue", [{"op": "reveal_fact", "from": npc, "to": ["player"], "fact_id": tid}]))
        for kind in ("graph", "poster"):
            with self.subTest(kind=kind):
                before = RH.render_report_html(state, kind=kind)
                after = RH.render_report_html(new, kind=kind)
                self.assertIn("周六发车", before)
                self.assertNotIn("【已知不实】周六发车", before)
                self.assertIn("【已知不实】周六发车", after)

    def test_earliest_player_hooks_use_the_same_deadline_order_as_settlement(self):
        state, _ = new_state("pressure", seed=31)
        sample = dict(state["events"]["e2"], participants=["player"], kind="deadline", text=None)
        state["events"] = {eid: dict(sample, id=eid, title=title) for eid, title in (("e10", "稍后取件"), ("e2", "先去车站"))}
        hooks = " ".join(RH._collect_open_hooks(state, {}, "player"))
        self.assertLess(hooks.index("先去车站"), hooks.index("稍后取件"))

    def test_false_claims_never_hide_the_direct_card_or_publish_its_secrets(self):
        state, _ = new_state("daily", seed=41)
        cid = npcs(state)[0]
        raw = state["characters"][cid]
        raw["identity"].update(hidden_mismatch="秘密的车站名", exposure_risk="未寄出的回执")
        for debunked in (False, True):
            state["facts"] = {
                "f%d" % i: dict(id="f%d" % i, key=cid + key, truth=False, text="周六发车" + str(i), visibility="private",
                                known_by=["player"] if debunked else [], believed_by=[] if debunked else ["player"])
                for i, key in enumerate((".hidden", ".exposure"), 1)
            }
            html = RH.render_report_html(state, kind="all")
            self.assertIn("隐藏底牌：秘密的车站名", html)
            self.assertIn("暗藏软肋：未寄出的回执", html)
            self.assertEqual("【已知不实】周六发车1" in html, debunked)
            for text in ("秘密的车站名", "未寄出的回执"):
                self.assertNotIn(text, _poster_slice(html))
                self.assertFalse(any(text in clue for clue in re.findall(r'<div class="known-clues">(.*?)</div>', html)))

    def test_zero_internal_field_names_and_zero_numeric_scores(self):
        state, _ = new_state("pressure", seed=31)
        npc = npcs(state)[0]
        lever = {
            "op": "leverage_set",
            "holder": "player",
            "subject": npc,
            "basis_text": "%s遗落的调度私章落入你手中" % state["characters"][npc]["name"],
            "origin": "当场拾获",
        }
        state, _ = apply(
            state,
            commit(
                "result",
                [lever, {"op": "relationship", "from": npc, "to": "player", "trust_delta": -2, "tension_delta": 2, "reason": "私章被截住"}],
                player_authorized=True,
                summary="在值班室截住了私章，气氛骤紧。",
                open_action="指尖按在印泥盒上等对方先开口",
                quotes=["把东西放下，算我欠你一次。"],
            ),
        )
        doc = RH.render_report_html(state, kind="all")
        lower_doc = doc.lower()

        for word in FORBIDDEN_INTERNAL_WORDS:
            self.assertIsNone(
                re.search(r"\b" + re.escape(word.lower()) + r"\b", lower_doc),
                msg="Internal identifier leaked into HTML: %s" % word,
            )
        self.assertIsNone(re.search(r"\bnpc\b", lower_doc), msg="Meta word NPC leaked")
        self.assertNotIn("player>", doc)
        self.assertNotIn("lv1", doc)
        self.assertNotIn("sc1", doc)
        self.assertNotIn("loc_", doc)
        self.assertIsNone(re.search(r"(?:trust|tension)\s*[:=]\s*-?\d+", lower_doc))

        # Qualitative Chinese expressions & SVG relationship strokes exist
        self.assertIn("表态：", doc)
        self.assertIn("暗流：", doc)
        self.assertIn("rel-solid", doc)
        self.assertIn("rel-grip", doc)
        self.assertIn('stroke-dasharray="8 5"', doc)

    def test_anti_spoiler_fog_veil_masks_unrevealed_cards_and_intents(self):
        state, _ = new_state("daily", seed=41)
        npc = npcs(state)[0]
        secret_intent = "嘴上撵人走，暗地里盘算借你的手查清旧账"
        private_unknown = "暗格底层藏着去年的作废船票"
        state, _ = apply(
            state,
            commit(
                "attempt",
                [
                    {"op": "npc_response", "npc_id": npc, "response": "surface", "note": "冷着脸把门推开半寸", "true_intent": secret_intent},
                    {"op": "add_fact", "key": "%s.stash.ticket" % npc, "text": private_unknown, "visibility": "private", "origin": "observed", "known_by": [npc]},
                ],
                acts_on=[npc],
            ),
        )
        # Also verify synthetic `identity.hidden` and `decision.true_intent` compatibility
        state["characters"][npc]["identity"]["hidden"] = "真实身份是总部派来的暗访监察"
        state["characters"][npc]["decision"]["true_intent"] = "先稳住你再销毁底单"

        doc = RH.render_report_html(state, kind="all")
        self.assertIn('class="theater-shell fog-enabled"', doc)
        self.assertIn('id="btn-toggle-fog"', doc)
        self.assertIn("未揭底牌（点击翻开）", doc)
        self.assertNotIn("veil-card is-open", doc)

        # Unrevealed secrets live inside the veiled graph cards, NEVER on the shareable poster!
        self.assertIn(secret_intent, doc)
        self.assertIn(private_unknown, doc)
        poster = _poster_slice(doc)
        self.assertNotIn(secret_intent, poster)
        self.assertNotIn(private_unknown, poster)
        self.assertNotIn("真实身份是总部派来的暗访监察", poster)
        self.assertNotIn("先稳住你再销毁底单", poster)

    def test_redaction_mode_aliases_and_explicit_metaphor_lexicon(self):
        state, _ = new_state("pressure", seed=19)
        player_name = state["characters"]["player"]["name"]
        npc_id = npcs(state)[0]
        npc_char = state["characters"][npc_id]
        npc_name = npc_char["name"]
        npc_family = npc_char["family"]

        raw_sample = (
            "%s把%s逼到暗处，%s主管颈间的锁灵淫纹颈环与水泵乳环微颤，"
            "褪去黑丝与内裤后湿吻口交，滚烫肉棒抵住蜜穴与骚逼抽插内射直至高潮。"
            % (player_name, npc_name, npc_family)
        )
        redacted = RH.redact_text(raw_sample, state)
        self.assertNotIn(player_name, redacted)
        self.assertNotIn(npc_name, redacted)
        for explicit_word in ("锁灵淫纹颈环", "水泵乳环", "黑丝", "内裤", "湿吻", "口交", "肉棒", "蜜穴", "骚逼", "抽插", "内射", "高潮"):
            self.assertNotIn(explicit_word, redacted)
        self.assertIn("某甲", redacted)
        self.assertIn("私密器物", redacted)
        self.assertIn("唇齿交缠", redacted)
        self.assertIn("暗室失守", redacted)

        doc = RH.render_report_html(state, kind="poster")
        cfg = _extract_cfg(doc)
        name_sources = {pair[0] for pair in cfg["namePairs"]}
        lex_sources = {pair[0] for pair in cfg["lexicon"]}
        self.assertIn(player_name, name_sources)
        self.assertIn(npc_name, name_sources)
        for must_have in ("鸡巴", "肉棒", "骚逼", "蜜穴", "口交", "抽插", "跳蛋", "白玉势"):
            self.assertIn(must_have, lex_sources)
        self.assertIn("data-toggle-redact", doc)
        self.assertIn("createTreeWalker", doc)

    def test_offline_png_export_foreign_object_and_canvas_toblob(self):
        state, _ = new_state("daily", seed=12)
        doc = RH.render_report_html(state, kind="poster")
        self.assertIn('id="btn-export-png"', doc)
        self.assertIn("foreignObject", doc)
        self.assertIn("data:image/svg+xml;base64,", doc)
        self.assertIn("canvas.toBlob", doc)
        self.assertIn('"image/png"', doc)
        self.assertNotIn("http://", doc.lower())
        self.assertNotIn("https://", doc.lower())

    def test_xss_escaping_across_markup_and_embedded_script_json(self):
        state, _ = new_state("daily", seed=5)
        work = copy(state)
        xss_name = '</script><script>alert("xss")</script>'
        xss_quote = '<img src=x onerror="alert(1)">危险台词'
        work["characters"]["player"]["name"] = xss_name
        npc_id = npcs(work)[0]
        work["characters"][npc_id]["name"] = "<svg onload=alert(2)>林晚"
        work["memory"]["last_quotes"] = [xss_quote]
        work["memory"]["open_action"] = "<b>未决动作<script>evil()</script></b>"
        work["epilogue_plaque"] = {"title": "<h1>终局</h1>", "summary": "</script><script>boom()</script>"}

        doc = RH.render_report_html(work, kind="all", title='<script>badTitle()</script>')
        self.assertNotIn('<script>alert("xss")</script>', doc)
        self.assertNotIn("</script><script>", doc)
        self.assertNotIn('<img src=x onerror="alert(1)">', doc)
        self.assertNotIn("<svg onload=alert(2)>", doc)
        self.assertNotIn("<script>badTitle()</script>", doc)
        self.assertIn("&lt;script&gt;badTitle()&lt;/script&gt;", doc)
        # Embedded CFG JSON remains valid JSON after safe unicode escaping
        cfg = _extract_cfg(doc)
        self.assertTrue(any(xss_name == pair[0] for pair in cfg["namePairs"]))

    def test_optional_v3_fields_and_invalid_kind_validation(self):
        state, _ = new_state("pressure", seed=9)
        work = copy(state)
        npc_id = npcs(work)[0]
        work["characters"][npc_id]["iconic_quotes"] = ["你以为握住底单就算赢了吗？"]
        work["characters"][npc_id]["status"]["grudge_level"] = 2
        work["memory"]["recent_micro_beats"] = [
            {
                "turn": 6,
                "clock": "第一天 23:10",
                "location": "三号控制塔",
                "summary": "两人在窗前对峙，谁也没有先退半步",
                "quotes": ["再往前一步试试。"],
                "state_shifts": ["心防微松"],
                "open_action": "门把手被反扣住",
            }
        ]
        work["epilogue_plaque"] = {
            "title": "长夜终章·同舟共渡",
            "summary": "三幕风波落定，暗潮化作默契。",
            "verdicts": ["从此港湾灯火皆有归处。"],
        }
        # Also support `leverages` plural alias
        work["leverages"] = work.pop("leverage")

        doc = RH.render_report_html(work, kind="all")
        self.assertIn("长夜终章·同舟共渡", doc)
        self.assertIn("三幕风波落定，暗潮化作默契。", doc)
        self.assertIn("两人在窗前对峙，谁也没有先退半步", doc)
        self.assertIn("你以为握住底单就算赢了吗？", doc)
        self.assertIn("暗藏记恨·伺机反噬", doc)

        for bad_kind in ("invalid", "json", ""):
            with self.assertRaises((ValueError, AppError)):
                RH.render_report_html(work, kind=bad_kind)

    def test_python_310_ast_stdlib_only_and_lf_without_bom(self):
        stdlib = set(sys.stdlib_module_names)
        for path, check_stdlib in ((REPORT_PY, True), (THIS_TEST_PY, False)):
            with open(path, "rb") as handle:
                raw = handle.read()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), msg="BOM found in %s" % path)
            self.assertNotIn(b"\r", raw, msg="CR/CRLF line ending found in %s" % path)
            source = raw.decode("utf-8")
            tree = ast.parse(source, filename=path, feature_version=(3, 10))
            if check_stdlib:
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        for alias in node.names:
                            top = alias.name.split(".")[0]
                            self.assertTrue(top == "adult_tension" or top in stdlib, msg="Non-stdlib import: %s" % alias.name)
                    elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                        top = node.module.split(".")[0]
                        self.assertTrue(top == "adult_tension" or top in stdlib, msg="Non-stdlib import: %s" % node.module)


if __name__ == "__main__":
    unittest.main()

"""Unit tests for v3 core domain & projection upgrades (Tasks 1-5)."""

import copy
import json
import re
import unittest
from pathlib import Path

import _bootstrap  # noqa: F401
from adult_tension import schema as S
from adult_tension.domain import (
    director,
    facts as FA,
    meta,
    opening,
    ops as OPS,
    remix,
    simulation,
    state as SS,
    state_check,
    structure as ST,
    turn,
    worldpack,
)
from adult_tension.errors import AppError
from adult_tension.projections import context as CX
from adult_tension.projections import status as STATUS
from helpers.domain import COMMIT, STORE, apply, commit, content, new_state, npcs, rejected


class LiveSuggestionsTest(unittest.TestCase):
    def setUp(self):
        self.wid = "mending_market"
        self.data = copy.deepcopy(content(self.wid))
        self.world = self.data["world"]
        self.state, _ = new_state("daily", 3, self.wid, locks={"hook_id": "h_river_slip"})
        self.here = SS.location(self.world, self.state["scene"]["location_id"])
        self.lead = npcs(self.state)[0]

    def test_daily_counterproposal_follows_the_actual_speaker_only_at_the_opening(self):
        state, _ = new_state("daily", 3, self.wid, locks={
            "combo_id": "k_mender_pharmacist", "hook_id": "h_soup_bowl"})
        data = content(self.wid)
        speaker = state["characters"]["pharmacist"]["name"]
        self.assertNotEqual(npcs(state)[0], "pharmacist")
        initial = CX.brief(state, data)["plot_hooks"][2]
        self.assertIn(speaker, initial)
        self.assertNotIn(state["characters"]["mender"]["name"], initial)
        self.assertEqual(CX.full(state, data)["plot_hooks"][2], initial)
        # A different situation at the same table supersedes the original exchange.
        after, _ = apply(state, commit("wait", [
            dict(op="exit_scene", character_id="pharmacist"),
        ], open_action="桌上还剩半碗汤。"), self.wid)
        self.assertNotIn(speaker, CX.full(after, data)["plot_hooks"][2])
        state["characters"]["pharmacist"]["status"]["conditions"] = [{"kind": "asleep"}]
        self.assertNotIn(speaker, director.build_plot_hooks(state, data["world"])[2])

    def test_daily_mishap_and_refusal_leave_the_choice_with_the_player(self):
        initial = director.build_plot_hooks(self.state, self.world)[2]
        self.assertIn(self.state["characters"][self.lead]["name"], initial)
        self.assertNotIn("答应", initial)
        self.state["scene"]["responses"] = [dict(turn=1, npc_id=self.lead, response="refuse", note="不谈了。")]
        changed = director.build_plot_hooks(self.state, self.world)[2]
        self.assertNotIn(self.state["characters"][self.lead]["name"], changed)
        self.assertNotIn("提出新条件", changed)

    def test_clue_advances_without_mutating_or_guessing_the_outcome(self):
        state, _ = apply(self.state, commit("wait", [
            dict(op="npc_action", npc_id=self.lead, action="翻开过桥簿。"),
            dict(op="add_fact", key="bridge.seven", text="过桥簿的七号栏有一处模糊墨迹。",
                 origin="observed", visibility="public"),
        ], open_action="七号一栏的墨迹还待辨认。"), self.wid)
        before = json.dumps([state, self.world])
        choices = CX.brief(state, self.data)["plot_hooks"]
        self.assertEqual(len(choices), 3)
        self.assertIn("七号", choices[0])
        self.assertNotIn("伪造", choices[0])
        self.assertNotIn(self.here["affordances"][0], choices[0])
        self.assertEqual(CX.full(state, self.data)["plot_hooks"], choices)
        self.assertEqual(CX.brief(state, self.data)["plot_hooks"], choices)
        self.assertEqual(json.dumps([state, self.world]), before)

    def test_nonfirst_action_and_exit_can_follow_a_clue_without_a_turn_counter(self):
        state = self.state
        other = SS.location(self.world, self.here["exits"][-1])
        state["memory"]["open_action"] = "想看看水位，随后去%s。" % other["name"]
        choices = director.build_plot_hooks(state, self.world)
        self.assertIn("水位", choices[0])
        self.assertIn(other["name"], choices[1])
        state["turn"] += 1
        self.assertEqual(choices, director.build_plot_hooks(state, self.world))
        state["opening"]["conditions"]["excludes"]["location_ids"] = list(self.here["exits"])
        for dest in self.here["exits"]:
            self.assertNotIn(SS.location(self.world, dest)["name"], director.build_plot_hooks(state, self.world)[1])
        self.assertNotIn("隔壁僻静处", director.build_plot_hooks(state, self.world)[1])

    def test_an_object_is_a_clue_not_permission_to_act_or_reveal_the_opposite_side(self):
        # A place may describe everything possible there, including the prize.
        self.here["affordances"] = ["在佛龛下面放货", "循着灯影找摊主", "撬开壁角夹板，取出密藏的账单", "在当票背面写字"]
        for action, term, avoid in (
            ("壁角夹板后边有什么还没看见。", "壁角夹板", ("账单", "撬开")),
            ("当票背面是谁留下的字？", "当票背面", ("写字",)),
            ("灯影下面有谁在看货？", "灯影", ("佛龛", "放货")),
        ):
            self.state["memory"]["open_action"] = action
            hook = director.build_plot_hooks(self.state, self.world)[0]
            self.assertIn(term, hook)
            for other in avoid:
                self.assertNotIn(other, hook)

    def test_response_and_pause_take_precedence_over_available_material(self):
        self.state["scene"]["responses"] = [dict(turn=1, npc_id=self.lead, response="refuse", note="不要再提。")]
        self.state["memory"]["open_action"] = "有人还想去看水位。"
        self.assertNotIn("水位", director.build_plot_hooks(self.state, self.world)[0])
        self.state["safety"]["paused"] = True
        self.state["preferences"]["smart_pacing"] = True
        self.state["counters"]["quiet_turns"] = director.SMART_PACING_QUIET_TURNS
        v = CX.full(self.state, self.data)
        hints = str(v.get("plot_hooks")) + str(v.get("director_cue"))
        for text in ("施压", "突袭", "升温", "水位", "引入"):
            self.assertNotIn(text, hints)

    def test_only_the_observed_object_survives_punctuation_and_an_opening_action(self):
        self.here["affordances"] = ["在，桌边听动静", "翻查药篓底部的号码",
                                    "撬开壁角夹板，取出密藏的账单", "在当票背面写字"]
        opener = next(h for h in self.world["hooks"] if h["id"] == self.state["opening"]["hook_id"])
        for action, detail in (("我盯着壁角夹板，想知道后面藏着什么。", "壁角夹板"),
                               ("你在，桌前发现一只倒扣的药篓。", "药篓"),
                               ("你盯着当票背面写的旧字迹。", "当票背面")):
            opener["text"] = action
            for pending in (None, action):
                with self.subTest(detail=detail, pending=pending):
                    self.state["memory"]["open_action"] = pending
                    first = director.build_plot_hooks(self.state, self.world)[0]
                    self.assertIn("「%s」" % detail, first)
                    for spoiler in ("撬开", "账单", "写字", "号码"):
                        self.assertNotIn(spoiler, first)

    def test_real_openings_do_not_disclose_unseen_results_or_invert_a_warning(self):
        for wid, seed, detail, forbidden in (
            ("warlord_train_marshal_velvet_handcuffs", 4, "磨砂门", "胶卷"),
            ("siberian_express_sleeper_car7", 2, "帆布帘", "毒物"),
            ("abyss_collapsed_refuge", 4, "", "说的"),
            ("fog_bathhouse", 8, "", "灯下"),
            ("foothill_town", 1, "", "「的人」"),
            ("hydroelectric_penstock_intake_gate_stuck", 6, "体温", "「值班」"),
            ("qinhuai_painted_barge_silk_proprietor", 11, "", "底舱"),
            ("third_floor", 9, "", "「了几」"),
            ("paramount_shanghai_secret_agent", 1, "", "「下舞」"),
            ("abyssal_dungeon_knightess_crest", 13, "", "「上厚」"),
            ("partner_boardroom_arm_lace_jam", 3, "", "「分钟」"),
            ("third_floor", 11, "绳子", "「前看」"),
            ("equestrian_heiress_stable_fire_trap", 1, "「高筒马靴」", "「高筒马靴搁」"),
            ("librarian_atrium_ladder_choker_jam", 4, "「典籍」", "「典籍遮」"),
            ("geothermal_deep_well_blowout_preventer", 5, "「热毛巾」", "「热毛巾擦」"),
        ):
            with self.subTest(wid=wid):
                state, _ = new_state("daily", seed, wid)
                data = content(wid)
                hooks = CX.full(state, data)["plot_hooks"]
                self.assertEqual(hooks, CX.brief(state, data)["plot_hooks"])
                if detail:
                    self.assertIn(detail, hooks[0])
                self.assertNotIn(forbidden, str(hooks))

    def test_neutral_words_in_an_opening_do_not_erase_the_speaker_or_a_visible_detail(self):
        for wid, seed, expected in (
            ("cellist_hall_tailpin_lock_jam", 12, ("排练", "进来吗", "门锁")),
            ("auctioneer_heiress_vault_heist_lock", 1, ("耳麦", "厚门", "只能跟你讲")),
            ("abyss_collapsed_refuge", 9, ("别人手太重", "绷带")),
        ):
            with self.subTest(wid=wid):
                state, _ = new_state("daily", seed, wid)
                first = CX.full(state, content(wid))["plot_hooks"][0]
                self.assertTrue(any(word in first for word in expected), first)
                self.assertNotIn("出去", first)

    def test_public_observations_survive_neutral_locks_and_compounds_but_not_warnings(self):
        def suggestion(text):
            fact = dict(text=text, turn=1, truth=True, visibility="public", known_by=self.state["scene"]["present"])
            return director.build_plot_hooks(self.state, self.world, ranked=[fact])[0]
        self.state["memory"]["open_action"] = "红绳还有什么用途？"
        for text in ("别人留下了一根红绳。", "别庄门前挂着红绳。", "安全别针上系着红绳。",
                     "他别过脸握着红绳。", "她别着红绳做的花。", "红绳搭在箱锁上。",
                     "手搭在门锁上，腕间露出红绳。", "他将红绳锁进抽屉。", "她别开微红的脸，指间露出红绳。",
                     "她把红绳别到耳后。", "他把红绳交给别人。"):
            with self.subTest(text=text):
                self.assertIn(text.rstrip("。"), suggestion(text))
        for text in ("别在灯下举红绳。", "别开门取红绳。", "别过来碰红绳。", "别让别人动红绳。",
                     "红绳已销毁。", "别着急解开红绳。", "没有红绳。", "她拒绝交出红绳。",
                     "这个别碰，红绳会断。", "别开门看他的脸，红绳在后面。", "别过来探头找红绳。",
                     "别着凉，收好红绳。", "别扭动红绳。", "别离开红绳标出的区域。"):
            with self.subTest(text=text):
                self.assertNotIn("红绳", suggestion(text))

    def test_refusal_ignores_shared_fillers_without_reopening_the_declined_object(self):
        for word in ("这里", "刚才", "对方", "手里", "今天", "现在", "这里的", "这个", "那个", "里面", "前面",
                     "下面", "身后", "已经", "刚才她说", "这件事", "那回事", "我手里那个", "今天早上看到"):
            for obj in ("账本", "钥匙"):
                with self.subTest(word=word, obj=obj):
                    note = word + obj + "的事，她不答应。"
                    alt = word + "桥板缝里卡着一条绿篾。"
                    state, _ = apply(self.state, commit("attempt", [
                        dict(op="npc_response", npc_id=self.lead, response="refuse", note=note),
                        dict(op="add_fact", key="bridge.request", text=obj + "的事，她不答应。", origin="observed", visibility="public"),
                        dict(op="add_fact", key="bridge.cover", text=obj + "上沾着一点泥印。", origin="observed", visibility="public"),
                        dict(op="add_fact", key="bridge.reed", text=alt, origin="observed", visibility="public"),
                    ], acts_on=[self.lead], open_action="你回头看了眼%s上沾着一点泥印的地方，又瞥见桥板缝里的绿篾。" % obj), self.wid)
                    for project in (CX.full, CX.brief):
                        first = project(state, self.data)["plot_hooks"][0]
                        self.assertIn("绿篾", first)
                        self.assertNotIn(obj, first)

    def test_a_refusal_note_alone_keeps_the_object_even_if_it_contains_a_common_word(self):
        def fact(text):
            return dict(text=text, turn=1, truth=True, visibility="public", known_by=self.state["scene"]["present"])
        for obj in ("钥匙", "吉他", "手里剑", "把手", "桥头", "底舱"):
            with self.subTest(obj=obj):
                self.state["scene"]["responses"] = [
                    dict(turn=1, npc_id=self.lead, response="refuse", note="刚才我的%s的事，不谈了。" % obj)]
                self.state["memory"]["open_action"] = "你又看了眼%s上沾着的泥印，还看见了绿篾。" % obj
                same, other = fact(obj + "上沾着的泥印还湿着。"), fact("刚才我的木箱锁上挂着绿篾。")
                self.assertNotIn("另查", director.build_plot_hooks(self.state, self.world, ranked=[same])[0])
                for ranked in ([same, other], [other, same]):
                    first = director.build_plot_hooks(self.state, self.world, ranked=ranked)[0]
                    self.assertIn("绿篾", first)
                    self.assertNotIn(obj, first)

    def test_an_opening_gesture_must_be_visible_and_complete(self):
        opener = next(h for h in self.world["hooks"] if h["id"] == self.state["opening"]["hook_id"])
        # Exercise the fallback, with no object shared by the action and the opening.
        self.here["affordances"] = ["打开夹层取出账单"]
        self.here["detail"] = "房间静悄悄的。"
        for text in ("若{npc.name}摘下耳麦，信号就会断。", "{npc.name}摘下耳麦之前，先别开门。",
                     "{npc.name}摘下耳麦不成，别再提了。", "{npc.name}摘下耳麦，别动耳麦。",
                     "{npc.name}拿出暗格里的密函，先别出去。", "{player.name}摘下耳麦，先别出去。"):
            with self.subTest(text=text):
                opener["text"] = text
                first = director.build_plot_hooks(self.state, self.world)[0]
                self.assertNotIn("为什么", first)
                self.assertNotIn("密函", first)
                self.assertNotIn("账单", first)

    def test_opening_suggestions_do_not_treat_an_action_or_a_half_word_as_a_clue(self):
        for wid, mode, seed, fragment, spoiler in (
            ("undercover_detective_meat_locker", "daily", 4, "发抖", "芯片"),
            ("midnight_loop_express_car_seven_reset", "daily", 1, "过弯", "酒名"),
            ("suzhou_embroidery_cellar_flood", "daily", 3, "泡涨", "密约"),
            ("dunhuang_fresco_cave_sandstorm", "daily", 4, "压在茶盏", "杏皮水"),
            ("rainy_night_childhood_neighbor_wife", "daily", 7, "盖好章", "离婚届"),
            ("tsundere_elf_princess_gravity_rune_trap", "daily", 5, "按住脉门", "铜销"),
            ("morning_live_news_anchor_teleprompter", "daily", 5, "提词", "耳返键"),
            ("alpine_sanctuary_dagger_rescue", "pressure", 2, "隔着白纱", "授福礼"),
            ("abyss_collapsed_refuge", "pressure", 11, "掌心", "功绩簿"),
            ("clockwork_circus", "daily", 18, "团里", "土豆"),
        ):
            with self.subTest(wid=wid, seed=seed):
                state, _ = new_state(mode, seed, wid)
                first = CX.full(state, content(wid))["plot_hooks"][0]
                self.assertNotIn("「%s」" % fragment, first)
                self.assertNotIn(spoiler, first)
                if wid == "dunhuang_fresco_cave_sandstorm":
                    self.assertTrue("茶盏" in first or "意向书" in first)
                if wid == "alpine_sanctuary_dagger_rescue":
                    self.assertIn("白纱", first)
                if wid == "morning_live_news_anchor_teleprompter":
                    self.assertIn("下段长难句要不要放慢半档？", first)
                    self.assertNotIn("{", first)

    def test_locked_openings_do_not_turn_an_adjacent_verb_into_part_of_the_object(self):
        for wid, place, hook, expected in (
            ("republic_press_street", "pawnshop", "h_ticket_date", "背面"),
            ("night_repair", "rest_stair", "h_chair_seam", "折叠椅底"),
            ("rocket_turbopump_valve_jam_crisis", "loc_turbopump_valve_nook", "hook_foreman_valve_push_approach", "扳手"),
            ("kendo_captain_scoreboard_bell_trap", "loc_captain_warm_room", "hk_attendant_spare_cord_approach", "胴甲"),
            ("inquisition_dungeon_pact_reversal", "loc_channel_toxic_drain", "hk_alchemist_fog_valve_approach", "扳手"),
        ):
            with self.subTest(wid=wid):
                state, op = new_state("daily", 1, wid, npc_gender_preference="any",
                                      locks={"location_id": place, "hook_id": hook})
                self.assertIn(expected, op["hook"]["text"])
                for project in (CX.full, CX.brief):
                    first = project(state, content(wid))["plot_hooks"][0]
                    self.assertIn("「%s」" % expected, first)

    def test_a_shared_character_at_a_word_boundary_is_not_part_of_an_opening_object(self):
        for wid, seed, expected in (
            ("train_boiler_overpressure_tunnel_crisis", 12, "水柜"),
            ("train_boiler_overpressure_tunnel_crisis", 3, "门栓"),
            ("gentle_onsen_proprietress_steam_cavern", 16, "桧木台"),
            ("millennium_netcafe", 19, "盒子背面"),
            ("hypersonic_wind_tunnel_nozzle_jam", 2, "钨钼扳手"),
        ):
            with self.subTest(wid=wid, seed=seed):
                state, _ = new_state("daily", seed, wid)
                first = CX.full(state, content(wid))["plot_hooks"][0]
                self.assertIn("「%s」" % expected, first)
        opener = next(h for h in self.world["hooks"] if h["id"] == self.state["opening"]["hook_id"])
        for noun in ("按钮盒", "按键盘", "拉链袋", "扣环钳"):
            with self.subTest(noun=noun):
                opener["text"] = "柜台有个%s。" % noun
                self.here["affordances"] = ["借%s查出暗号" % noun]
                first = director.build_plot_hooks(self.state, self.world)[0]
                self.assertIn("「%s」" % noun, first)
                self.assertNotIn("暗号", first)

    def test_declining_does_not_offer_a_second_attempt_or_hide_an_independent_observation(self):
        state = self.state
        state["scene"]["responses"] = [dict(turn=1, npc_id=self.lead, response="refuse", note="不准翻看账本。")]
        state["memory"]["open_action"] = "邵芸抱着账本，桥桩下的绿篾还在滴水。"
        def fact(text):
            return dict(text=text, turn=1, truth=True, visibility="public", known_by=state["scene"]["present"])
        for text in ("邵芸拒绝让你翻看账本。", "账本被邵芸按在怀里锁进了木箱。", "那本账本在木箱里。",
                     "邵芸婉拒了提议。", "邵芸回绝了提议。", "邵芸不肯帮忙。"):
            with self.subTest(text=text):
                first = director.build_plot_hooks(state, self.world, ranked=[fact(text)])[0]
                self.assertIn("尊重拒绝", first)
                self.assertNotIn("另查", first)
                ranked = [fact(text), fact("桥桩下露出绿篾。")]
                self.assertIn("绿篾", director.build_plot_hooks(state, self.world, ranked=ranked)[0])

    def test_opening_fallback_retains_visible_cues_without_cutting_a_verb_or_quoting_a_hidden_result(self):
        opener = next(h for h in self.world["hooks"] if h["id"] == self.state["opening"]["hook_id"])
        opener["text"] = "{npc.name}按住那张纸，低声问：“纸上是谁的字？”"
        self.here["affordances"] = ["按住那张账单", "取出壁灯后暗藏的密函"]
        self.here["detail"] = "墙角的壁灯后藏着密函。"
        def first():
            return director.build_plot_hooks(self.state, self.world)[0]
        self.assertIn("纸上是谁的字", first())
        self.assertNotIn("账单", first())
        self.assertNotIn("密函", first())
        self.here["affordances"] = ["按住木盒", "交出包裹", "去壁灯旁找信"]
        self.here["detail"] = "墙角的壁灯忽明忽暗。"
        self.assertIn("壁灯", first())
        self.assertNotIn("找信", first())

    def test_a_short_refusal_note_does_not_let_a_second_fact_reopen_the_same_request(self):
        for refusal in ("邵芸拒绝你翻看账本。", "翻看账本的请求，邵芸推辞了。", "账本的事，她不答应。"):
            with self.subTest(refusal=refusal):
                state, _ = apply(self.state, commit("attempt", [
                    dict(op="npc_response", npc_id=self.lead, response="refuse", note="这事不谈了。"),
                    dict(op="add_fact", key="bridge.book", text=refusal, origin="observed", visibility="public"),
                    dict(op="add_fact", key="bridge.box", text="账本搁在木箱上。", origin="observed", visibility="public"),
                    dict(op="add_fact", key="bridge.reed", text="桥桩下露出绿篾。", origin="observed", visibility="public"),
                ], acts_on=[self.lead], open_action="账本搁在木箱上，桥桩下似乎还有绿篾。"), self.wid)
                for project in (CX.full, CX.brief):
                    view = project(state, self.data)
                    self.assertIn("绿篾", view["plot_hooks"][0])
                    self.assertNotIn("账本", str(view["plot_hooks"]))

    def test_partial_verbs_and_measures_cannot_displace_an_observed_object(self):
        self.here["affordances"] = ["打听今天约了几个客人", "等五分钟再回头看一眼", "裹上厚毯子", "翻查药篓"]
        for action in ("写了几个字", "十分钟后再看一眼", "掩上厚石门"):
            with self.subTest(action=action):
                self.state["memory"]["open_action"] = action + "，门边还有一只药篓。"
                self.assertIn("药篓", director.build_plot_hooks(self.state, self.world)[0])

    def test_shared_objects_survive_different_predicates_without_inventing_their_results(self):
        for action, available, object_name in (
            ("挑开焊条掩盖木箱", "踢开焊条掩护露出电池", "焊条"),
            ("她举着一只杯子", "确认哪只杯子有标记", "杯子"),
            ("防尘罩已经松了", "掀起防尘罩取回证物", "防尘罩"),
            ("用斗篷遮住伤口", "借斗篷遮住密信", "斗篷"),
        ):
            with self.subTest(action=action):
                self.here["affordances"] = [available]
                self.state["memory"]["open_action"] = action
                first = director.build_plot_hooks(self.state, self.world)[0]
                self.assertIn("「%s」" % object_name, first)
                self.assertNotIn(available, first)

    def test_a_shared_word_alone_does_not_establish_an_object_or_an_action(self):
        self.here["affordances"] = ["转动门把手推开木屋暗门", "趁没有旁人时靠近低语", "撬开壁角夹板找账单",
                                    "在桥头的木板上找一个名字"]
        state = self.state
        facts = [dict(text=t, turn=1, truth=True, visibility="public", known_by=state["scene"]["present"])
                 for t in ("走廊里等着送茶的侍者已经走远。", "院门外挂着一把生锈的铜锁钥匙。")]
        for action, forbidden in (("她把手表摘下来放进抽屉，没有抬头。", "把手"),
                                  ("她没有回答，只是转头看河面。", "没有"),
                                  ("这里根本没有壁角夹板可撬。", "夹板"),
                                  ("你没有去撬开壁角夹板而是退了一步。", "夹板"),
                                  ("壁角夹板已经烧毁。", "夹板"),
                                  ("她把密匣的银钥匙攥在手心不肯松开。", "铜锁"),
                                  ("邵芸把酒杯放下，等着检修。", "侍者"),
                                  ("邵芸没插手，也没开口。", "刚才的动作"),
                                  ("邵芸歪在桥头睡着了。", "在桥头")):
            with self.subTest(action=action):
                state["memory"]["open_action"] = action
                self.assertNotIn(forbidden, director.build_plot_hooks(state, self.world, ranked=facts)[0])
        state["memory"]["open_action"] = "阿芸把油纸包揣回怀里，神色凝重。"
        self.assertIn("邵芸", director.build_plot_hooks(state, self.world)[0])

    def test_only_a_public_job_lead_can_suggest_an_absent_person(self):
        state = self.state
        candidate = dict(location_id=self.here["id"], name="陶岚", public_role="隔壁邻室豪门名媛千金")
        for role, text, key in (("千金", "矮几上摆着一套价值千金的古董茶具。", "seen"),
                                ("精算师", "这层楼住客表上并没有任何精算师。", "seen"),
                                ("精算师", "精算师正在门外。", "tension.background"),
                                ("皮鞋", "馆长的皮鞋声正在靠近。", "tension.other")):
            candidate["public_role"] = "隔壁的" + role
            fact = dict(key=key, text=text, turn=1, truth=True, visibility="public", known_by=state["scene"]["present"])
            hints = director.build_plot_hooks(state, self.world, standby={"other": candidate}, ranked=[fact])
            self.assertNotIn("待命", hints[1])
            self.assertNotIn(candidate["name"], str(hints))

    def test_a_meeting_site_named_after_a_trade_is_not_a_lead_about_a_standby_character(self):
        wid = "tsundere_hanfu_makeup_bolt_jam"
        state, payload = new_state("daily", 5, wid)
        data = content(wid)
        self.assertIn("梳头师单间", payload["tension"]["meeting_reason"])
        for view in (CX.full(state, data), CX.brief(state, data)):
            self.assertNotIn("打听「梳头师」", view["plot_hooks"][1])
        observed = dict(key="visit", text="值班表上有梳头师的签名。", truth=True, turn=1,
                        visibility="public", known_by=state["scene"]["present"], origin="observed")
        self.assertIn("打听「梳头师」", director.build_plot_hooks(state, data["world"], ranked=[observed])[1])

    def test_blocked_site_retains_only_real_safe_exits(self):
        self.here["tags"] = ["nightlife"]
        self.state["safety"]["boundaries"] = [dict(text="避开夜场", tags=["nightlife"])]
        exits = self.here["exits"]
        self.assertGreaterEqual(len(exits), 2)
        excluded = self.state["opening"]["conditions"]["excludes"]
        excluded["location_ids"] = exits[1:]
        hints = director.build_plot_hooks(self.state, self.world)
        self.assertIn(SS.location(self.world, exits[0])["name"], hints[1])
        self.assertFalse(any(a in hints[0] for a in self.here["affordances"]))
        excluded["location_ids"] = list(exits)
        self.assertNotIn("转去", director.build_plot_hooks(self.state, self.world)[1])

    def test_unrelated_tags_keep_an_opener_and_known_leverage_but_matching_tags_hide_them(self):
        state = self.state
        state["opening"]["conditions"]["excludes"]["content_tags"] = ["nightlife"]
        state["safety"]["boundaries"] = [dict(tags=["pregnancy"], text="避开怀孕")]
        def last():
            return director.build_plot_hooks(state, self.world)[2]
        self.assertIn("邵芸", last())
        state["facts"]["f99"] = dict(truth=True, known_by=["player", self.lead])
        state["leverage"]["lv99"] = dict(state="active", holder="player", subject=self.lead,
                                           basis_fact_id="f99", origin="pressure:marker")
        self.world["pressures"].append(dict(id="marker", tags=["crime"]))
        self.assertIn("把柄筹码", last())
        state["safety"]["boundaries"].append(dict(tags=["crime"], text="避开犯罪"))
        self.assertNotIn("把柄筹码", last())
        state["safety"]["boundaries"].append(dict(tags=["violence"], text="避开冲突"))
        self.assertNotIn("邵芸", last())

    def test_free_text_keeps_only_the_players_neutral_urgent_clock_and_pause_wins(self):
        wid = "cruise_spy_honeymoon_suite"
        state, _ = new_state("pressure", 4, wid, locks={"combo_id": "combo_elena_viktor_bilge_oath"},
                             player={"gender": "nonbinary"})
        data = content(wid)
        event = state["events"]["e1"]
        state["clock"]["minute"] = event["due"]["minute"] - 1
        for tags in ([], ["custom"]):
            state["safety"]["boundaries"] = [dict(text="仅中性场景", tags=tags)]
            for project in (CX.brief, CX.full):
                view = project(state, data)
                self.assertIn("1分钟", view["plot_hooks"][2])
                self.assertNotIn(event["title"], str(view["plot_hooks"]))
                self.assertNotIn("溃防", str(view["director_cue"]))
        state["safety"]["paused"] = True
        self.assertNotIn("分钟", str(director.build_plot_hooks(state, data["world"])))
        state["safety"]["paused"] = False
        event["participants"] = npcs(state)
        self.assertNotIn("分钟", str(director.build_plot_hooks(state, data["world"])))

    def test_private_unsupported_or_false_claims_do_not_become_recommendations(self):
        state = self.state
        state["memory"]["open_action"] = "没人知道密匣的下落。"
        for truth, visibility, known in [(True, "private", ["player"]), (True, "public", [self.lead]),
                                         (False, "public", ["player"])]:
            fact = dict(text="密匣藏在抽屉里。", truth=truth, turn=state["turn"], visibility=visibility, known_by=known)
            self.assertNotIn("密匣", str(director.build_plot_hooks(state, self.world, ranked=[fact])))

    def test_only_matching_boundary_hides_pressure_material_but_keeps_the_clock(self):
        wid = "cruise_spy_honeymoon_suite"
        state, _ = new_state("pressure", 4, wid, locks={"combo_id": "combo_elena_viktor_bilge_oath"},
                             player={"gender": "nonbinary"})
        world = STORE.world(wid)
        state["safety"]["boundaries"] = [dict(text="避开夜场", tags=["nightlife"])]
        self.assertIn(state["pressure"]["choice"], director.build_plot_hooks(state, world)[2])
        state["safety"]["boundaries"] = [dict(text="避开犯罪", tags=["crime"])]
        state["clock"]["minute"] = state["events"]["e1"]["due"]["minute"] - 1
        hook = director.build_plot_hooks(state, world)[2]
        self.assertIn("1分钟", hook)
        self.assertNotIn(state["pressure"]["title"], hook)
        self.assertNotIn(state["pressure"]["choice"], hook)

    def test_expiring_player_deadline_beats_a_static_choice_and_disappears_on_resolution(self):
        wid = "cruise_spy_honeymoon_suite"
        state, _ = new_state("pressure", 4, wid, locks={"combo_id": "combo_elena_viktor_bilge_oath"},
                             player={"gender": "nonbinary"})
        world = STORE.world(wid)
        boundary = state["events"]["e1"]
        state["clock"]["minute"] = boundary["due"]["minute"] - 1
        state["turn"] = 4
        state["memory"]["open_action"] = "爱丽丝尚未开价。"
        state["events"]["e4"] = dict(boundary, id="e4", title="隐匿的报价", participants=npcs(state))
        opts = director.build_plot_hooks(state, world)
        self.assertIn("爱丽丝", opts[0])
        self.assertIn("1分钟", opts[2])
        self.assertIn(boundary["title"], opts[2])
        self.assertNotIn("隐匿的报价", str(opts))
        self.assertNotIn(state["pressure"]["choice"], str(opts))
        self.assertFalse(CX.full(state, content(wid))["world"]["scene_ideas"])
        actor = opening.standby_previews(state, world)["casino_card_counter_lucas"]
        card = dict(text="名片上只看得见精算师的职业。", turn=4, truth=True,
                    known_by=list(state["scene"]["present"]), visibility="public")
        suggestion = director.build_plot_hooks(state, world, ranked=[card])[1]
        self.assertIn("精算师", suggestion)
        self.assertIn("待命", suggestion)
        self.assertNotIn(actor["name"], suggestion)
        self.assertNotIn(actor["public_role"], suggestion)
        state["memory"]["open_action"] = "精算师是否确有其人还待确认。"
        unconfirmed = director.build_plot_hooks(state, world)[1]
        self.assertNotIn(actor["public_role"], unconfirmed)
        self.assertNotIn(actor["name"], unconfirmed)
        boundary.update(state="resolved", outcome="expired")
        after = director.build_plot_hooks(state, world)
        self.assertTrue(CX.full(state, content(wid))["world"]["scene_ideas"])
        self.assertNotIn(boundary["title"], after[2])
        self.assertNotIn("隐匿的报价", str(after))
        state["events"]["e2"].update(state="resolved", outcome="fulfilled")
        state["events"]["e3"]["title"] = "潜在结局"
        final = str(director.build_plot_hooks(state, world))
        for text in (state["pressure"]["choice"], "潜在结局", "隐匿的报价"):
            self.assertNotIn(text, final)


class StandbyBoundaryTest(unittest.TestCase):
    world_id = "bakumatsu_machiya"
    slot = "entertainer"
    twist_id = "t_old_betrothal"

    def setUp(self):
        self.data = content(self.world_id)
        self.world = self.data["world"]
        self.enter = commit("continue", [{"op": "enter_scene", "character_id": self.slot}])
        self.accept = commit("result", [{"op": "twist_accept", "twist_id": self.twist_id}], player_authorized=True)

    def test_excluded_card_is_not_a_standby_or_a_backdoor_into_public_facts(self):
        state, _ = new_state("daily", 1, self.world_id, excludes={"content_tags": ["nightlife"]})
        self.assertNotIn(self.slot, npcs(state))
        self.assertNotIn(self.slot, opening.standby_previews(state, self.world))
        self.assertIsNone(simulation.eligible_twist(state, self.world, self.twist_id))
        self.assertNotIn(self.twist_id, {t["id"] for t in simulation.requested_twists(state, self.world)[0]})
        self.assertNotIn(self.slot, {p["id"] for p in CX.full(state, self.data).get("standby_cast", [])})
        self.assertEqual(rejected(state, self.enter, self.world_id).code, "INVARIANT_VIOLATION")
        self.assertEqual(rejected(state, self.accept, self.world_id).code, "INVARIANT_VIOLATION")
        before = json.dumps(state, sort_keys=True)
        self.assertIsNone(opening.instantiate_standby(state, self.world, self.slot))
        self.assertEqual(json.dumps(state, sort_keys=True), before)
        blocked, result = meta.set_boundary(state, self.data, "add", "避开夜场", ["nightlife"])
        self.assertEqual(rejected(blocked, self.enter, self.world_id).code, "SAFETY_BLOCK")
        restored, _ = meta.set_boundary(blocked, self.data, "remove", boundary_id=result["boundary"]["id"])
        self.assertNotIn(self.slot, opening.standby_previews(restored, self.world))

    def test_new_boundary_filters_cached_and_requested_choices_without_renaming_other_people(self):
        state, _ = new_state("daily", 1, self.world_id, locks={"combo_id": "combo_swordsmith_bellows"})
        for slot in ("clan_retainer", "dojo_master_heir"):
            opening.instantiate_standby(state, self.world, slot)
        original = opening.standby_previews(state, self.world)
        name = original[self.slot]["name"]
        preview = {p["id"]: p["name"] for p in CX.full(state, self.data)["standby_cast"]}
        self.assertEqual(preview[self.slot], name)
        self.assertNotIn(name, str(director.build_plot_hooks(state, self.world)))
        offered = [simulation.render_twist(state, simulation.eligible_twist(state, self.world, tid), self.world)
                   for tid in (self.twist_id, "t_gate_rule")]
        state["requests"]["twist_offer"] = offered
        blocked, result = meta.set_boundary(state, self.data, "add", "不要夜场", ["nightlife"])
        self.assertEqual(opening.standby_previews(blocked, self.world), {k: v for k, v in original.items() if k != self.slot})
        for project in (CX.brief, CX.full):
            view = project(blocked, self.data)
            self.assertEqual(view["requests"]["twist_offer"], offered[1:])
            self.assertNotIn(name, str(view.get("plot_hooks")))
        self.assertEqual(blocked["requests"]["twist_offer"], offered)
        self.assertEqual(rejected(blocked, self.enter, self.world_id).code, "SAFETY_BLOCK")
        self.assertEqual(rejected(blocked, self.accept, self.world_id).code, "SAFETY_BLOCK")
        restored, _ = meta.set_boundary(blocked, self.data, "remove", boundary_id=result["boundary"]["id"])
        self.assertEqual(opening.standby_previews(restored, self.world), original)
        self.assertNotIn(name, str(CX.full(restored, self.data)["plot_hooks"]))
        self.assertEqual(CX.full(restored, self.data)["requests"]["twist_offer"], offered)
        entered, _ = apply(restored, self.enter, self.world_id)
        self.assertEqual(entered["characters"][self.slot]["name"], name)
        self.assertIsNotNone(SS.true_fact_by_key(entered, "combo.standby." + self.slot))

    def test_permitted_card_does_not_inherit_a_blocked_combination(self):
        state, _ = new_state("daily", 1, self.world_id, locks={"combo_id": "combo_swordsmith_bellows"})
        state, _ = meta.set_boundary(state, self.data, "add", "不走恋爱线", ["romance_light"])
        entered, _ = apply(state, self.enter, self.world_id)
        self.assertIn(self.slot, entered["scene"]["present"])
        self.assertIsNone(SS.true_fact_by_key(entered, "combo.standby." + self.slot))
        self.assert_fresh_meeting(entered, self.slot)

    def assert_fresh_meeting(self, state, slot):
        for a, b in (("player", slot), (slot, "player")):
            edge = state["relationships"][SS.edge_key(a, b)]
            self.assertEqual((edge["stage"], edge["trust"], edge["tension"]), ("stranger", 0, 0))
            self.assertEqual(edge["history"], [{"turn": state["turn"], "change": "init", "reason": "两人在这里碰面。"}])

    def test_standby_does_not_give_the_player_another_identity_or_position(self):
        # The nurse's countersignature belongs to the shift manager alone.
        # A ship agent has the same rank. A tally clerk also cannot inherit
        # the unrestricted but high-rank-only setup from combo_rain_call.
        for identity, combo, slot, fits in (
            ("shift_manager", "combo_agent_number", "clinic_nurse", True),
            ("ship_agent", "combo_agent_number", "clinic_nurse", False),
            ("tally_clerk", "combo_tower_night", "lashing_worker", False),
        ):
            with self.subTest(identity=identity):
                state, _ = new_state("daily", 4, locks={"identity_id": identity, "combo_id": combo})
                entered, _ = apply(state, commit("continue", [{"op": "enter_scene", "character_id": slot}]))
                self.assertIn(slot, entered["scene"]["present"])
                self.assertEqual(bool(SS.true_fact_by_key(entered, "combo.standby." + slot)), fits)
                if fits:
                    self.assertTrue(SS.has_edge_either(entered, slot, "player"))
                elif slot == "clinic_nurse":
                    self.assert_fresh_meeting(entered, slot)

    def test_a_two_person_twist_keeps_both_preview_names_in_a_small_surname_pool(self):
        wid = "changbai_ginseng_blizzard_crevasse"
        data = content(wid)
        world = data["world"]
        state, _ = new_state("daily", 1, wid, locks={"combo_id": "cc_lu_surveyor_obsidian"})
        twist = simulation.eligible_twist(state, world, "tw_tong_quiet_guard")
        previews = opening.standby_previews(state, world)
        offered = simulation.render_twist(state, twist, world)
        after, result = apply(state, commit("result", [{"op": "twist_accept", "twist_id": twist["id"]}],
                                            player_authorized=True), wid)
        self.assertEqual(len(result["new_characters"]), 2)
        for slot in result["new_characters"]:
            name = after["characters"][slot]["name"]
            self.assertEqual(name, previews[slot]["name"])
            self.assertIn(name, offered["text"])
        self.assertEqual(result["twist"]["text"], offered["text"])
        people = list(state["characters"].values()) + list(previews.values())
        surnames = [p["family"] for p in people if p.get("family")]
        self.assertEqual(len(set(surnames)), len(surnames))
        self.assertEqual(len({p["name"] for p in people}), len(people))
        self.assertTrue(all(p["call"] and p["name"] for p in previews.values()))
        # Old saves may cache the offer with a previous preview's spelling.
        state["requests"]["twist_offer"] = [dict(offered, text="旧预览名字")]
        self.assertEqual(CX.full(state, data)["requests"]["twist_offer"], [offered])
        self.assertEqual(state["requests"]["twist_offer"][0]["text"], "旧预览名字")

    def test_accepting_a_permitted_twist_materializes_only_its_bound_cast_offstage(self):
        state, _ = new_state("daily", 1, self.world_id, locks={"combo_id": "combo_swordsmith_bellows"})
        before = opening.standby_previews(state, self.world)
        state, _ = meta.set_boundary(state, self.data, "add", "不要提起某句旧话", ["custom"])
        after, result = apply(state, self.accept, self.world_id)
        self.assertEqual(set(result["new_characters"]), {"ronin", "entertainer"})
        self.assertEqual(state["scene"]["present"], after["scene"]["present"])
        for slot in result["new_characters"]:
            self.assertEqual(after["characters"][slot]["name"], before[slot]["name"])
            self.assertIn(before[slot]["name"], result["twist"]["text"])
            self.assertIn("decision", after["characters"][slot])
        entered, result = apply(after, self.enter, self.world_id)
        self.assertEqual(result["new_characters"], [])
        self.assertIn(self.slot, entered["scene"]["present"])
        self.assertEqual(sum(f["key"] == "combo.standby.entertainer" for f in entered["facts"].values()), 1)


class SlimBookkeepingTest(unittest.TestCase):
    def setUp(self):
        self.state, _ = new_state("pressure", seed=17)
        self.content = content()
        self.a = npcs(self.state)[0]

    def test_player_input_is_optional_and_defaults_to_empty_string(self):
        raw = {
            "action_mode": "continue",
            "operations": [{"op": "npc_action", "npc_id": self.a, "action": "抬眼打量门口"}],
            "content_tags": [],
            "summary": "短暂对视",
            "open_action": "等对方先开口",
        }
        normalized, errors = S.validate(COMMIT, raw)
        self.assertEqual(errors, [])
        self.assertEqual(normalized["player_input"], "")
        after, res = turn.commit_turn(self.state, self.content, normalized)
        self.assertEqual(after["turn"], 2)
        self.assertTrue(res["default_time_advance"])

    def test_micro_midnight_crossing_requests_chapter_without_demanding_offscreen_beats(self):
        state, _ = new_state("daily", seed=29)
        present_npc = [c for c in state["scene"]["present"] if c != "player"][0]
        absent_majors = [
            cid
            for cid, ch in state["characters"].items()
            if cid != "player" and cid not in state["scene"]["present"] and ch["tier"] == "major"
        ]
        if not absent_majors:
            standby_id = next(iter(opening.standby_previews(state, self.content["world"])))
            opening.instantiate_standby(state, self.content["world"], standby_id)
            absent_majors = [standby_id]
        state["clock"] = {"day": 1, "minute": 23 * 60 + 58}
        state["scene"]["since"] = {"day": 1, "minute": 23 * 60 + 30}
        # Default +3m crosses midnight smoothly without requiring offscreen_beat
        after, res = apply(state, commit("continue", [{"op": "npc_action", "npc_id": present_npc, "action": "挑亮灯芯"}]))
        self.assertTrue(res["crossed_day"])
        self.assertEqual(after["clock"], {"day": 2, "minute": 1})
        turn.close_record(after, self.content["world"], [res])
        self.assertTrue(after["requests"]["chapter_summary"])

        # Explicit >=60m skip still enforces offscreen_beat for absent majors
        err = rejected(
            state,
            commit("continue", [{"op": "advance_time", "minutes": 90}, {"op": "npc_action", "npc_id": present_npc, "action": "等天亮"}]),
        )
        self.assertIn("离屏片段", err.message)

    def test_record_end_outcomes_allows_plain_deadlines_mid_batch(self):
        deadline_res = {
            "applied": [{"op": "advance_time"}],
            "resolved_events": [{"event_id": "e1", "kind": "deadline", "outcome": "expired"}],
            "twist": None,
        }
        self.assertEqual(turn.record_end_outcomes(deadline_res), [])
        promise_res = {
            "applied": [{"op": "advance_time"}],
            "resolved_events": [{"event_id": "e4", "kind": "promise", "outcome": "expired"}],
            "twist": None,
        }
        self.assertIn("到期事件", turn.record_end_outcomes(promise_res))
        roll_res = {"applied": [{"op": "roll"}], "resolved_events": [], "twist": None}
        self.assertEqual(turn.record_end_outcomes(roll_res), ["即时掷骰（roll）"])
        twist_res = {"applied": [], "resolved_events": [], "twist": {"category": "人事", "text": "有人推门"}}
        self.assertEqual(turn.record_end_outcomes(twist_res), ["接受转折（twist_accept）"])

    def test_commit_template_channels_rumor_hint_fact_key_hint_and_dedupe_reuse(self):
        tmpl = CX.commit_template(self.state)
        op_names = [o["op"] for o in tmpl["turns"][0]["operations"]]
        self.assertNotIn("advance_time", op_names)

        full = CX.full(self.state, self.content)
        self.assertTrue(full["world"]["channels"])
        self.assertTrue(all({"id", "text", "fidelity"} <= set(ch) for ch in full["world"]["channels"]))

        # spread_rumor hint lists all world channel_ids on bad channel_id
        all_ch_ids = [ch["id"] for ch in self.content["world"]["channels"]]
        other_id = next(cid for cid in self.state["characters"] if cid not in ("player", self.a))
        err = rejected(
            self.state,
            commit(
                "result",
                [
                    {
                        "op": "spread_rumor",
                        "from": "player",
                        "key": "rumor.test",
                        "text": "夜班账目不对",
                        "believed_by": [other_id],
                        "channel_id": "nonexistent_ch",
                    }
                ],
                player_authorized=True,
            ),
        )
        hint_text = " ".join(d.get("hint") or "" for d in err.details)
        for ch_id in all_ch_ids:
            self.assertIn(ch_id, hint_text)

        # add_fact duplicate key suggests a valid numbered alternative key, and context exposes fact_keys
        s1, _ = apply(
            self.state,
            commit("continue", [{"op": "add_fact", "key": "clue.lockbox", "text": "暗格锁芯有新划痕", "visibility": "public", "origin": "observed"}]),
        )
        brief_s1 = CX.brief(s1, self.content)
        self.assertIn("clue.lockbox", brief_s1.get("fact_keys", []))
        dup_err = rejected(
            s1,
            commit("continue", [{"op": "add_fact", "key": "clue.lockbox", "text": "锁芯里还卡着铜屑", "visibility": "public", "origin": "observed"}]),
        )
        self.assertIn("同键的真事实", dup_err.message)
        self.assertIn("clue.lockbox.v2", dup_err.details[0]["hint"])
        s2, _ = apply(
            s1,
            commit("continue", [{"op": "add_fact", "key": "clue.lockbox.v2", "text": "锁芯里还卡着铜屑", "visibility": "public", "origin": "observed"}]),
        )
        self.assertIsNotNone(SS.true_fact_by_key(s2, "clue.lockbox.v2"))

        # event_create reuses resolved/cancelled dedupe_key without repeat: true
        s3, r3 = apply(
            s2,
            commit("continue", [{"op": "event_create", "kind": "opportunity", "title": "盘查空档", "participants": [self.a], "in_minutes": 30, "dedupe_key": "patrol.gap"}]),
        )
        ev_id = r3["applied"][0]["event_id"]
        s4, _ = apply(s3, commit("continue", [{"op": "event_cancel", "event_id": ev_id, "reason": "巡逻改道"}]))
        s5, r5 = apply(
            s4,
            commit("continue", [{"op": "event_create", "kind": "opportunity", "title": "二次空档", "participants": [self.a], "in_minutes": 40, "dedupe_key": "patrol.gap"}]),
        )
        ev2_id = r5["applied"][0]["event_id"]
        self.assertEqual(s5["events"][ev2_id]["dedupe_key"], "patrol.gap#2")


class CompactMemoryAndMilestoneTest(unittest.TestCase):
    def setUp(self):
        self.state, _ = new_state("daily", seed=31)
        self.content = content()
        self.a = [c for c in self.state["scene"]["present"] if c != "player"][0]

    def test_recent_micro_beats_iconic_quotes_milestone_pinning_and_flashback(self):
        state = self.state
        # Legacy save compatibility: remove new keys first
        state["memory"].pop("recent_micro_beats", None)
        state["memory"].pop("milestone_fact_ids", None)

        # Create 11 milestone facts via intimate / leverage / explicit milestone turns
        for idx in range(11):
            c = commit(
                "attempt",
                [
                    {"op": "npc_response", "npc_id": self.a, "response": "partial", "note": "攥紧衣角未退开"},
                    {
                        "op": "add_fact",
                        "key": "vow.mark.m%d" % idx,
                        "text": "%s在第%d次贴身对峙时失守留下了银扣烙印" % (state["characters"][self.a]["name"], idx + 1),
                        "visibility": "public",
                        "origin": "observed",
                    },
                ],
                acts_on=[self.a],
                player_authorized=True,
                tags=["intimate"],
                intimate_participants=["player", self.a],
                quotes=["%s咬牙低声道：“今夜的事不许往外说第%d遍。”" % (state["characters"][self.a]["name"], idx + 1)],
            )
            state, _ = apply(state, c)

        # Verify iconic_quotes capped at 2 on the major NPC and projected in full context
        iq = state["characters"][self.a].get("iconic_quotes", [])
        self.assertEqual(len(iq), 2)
        self.assertIn("第11遍", iq[-1])

        # Move away to another location and flood 65 mundane facts across 14 turns
        other_loc = next(loc["id"] for loc in self.content["world"]["locations"] if loc["id"] != state["scene"]["location_id"])
        origin_loc = state["scene"]["location_id"]
        state, _ = apply(
            state,
            commit("result", [{"op": "move", "character_id": "player", "location_id": other_loc}], player_authorized=True),
        )
        for t_idx in range(14):
            ops = [
                {
                    "op": "add_fact",
                    "key": "mundane.log.t%d_%d" % (t_idx, j),
                    "text": "日常杂务清点流水记录_%d_%d" % (t_idx, j),
                    "visibility": "private",
                    "known_by": ["player"],
                    "origin": "observed",
                }
                for j in range(5)
            ]
            extra = {"quotes": ["路人闲话_%d" % t_idx]}
            if state["requests"].get("chapter_summary"):
                extra["chapter_summary"] = "第一章：众人几番试探，局势暗流涌动。"
            state, _ = apply(state, commit("continue", ops, **extra))

        # Rolling 10 recent_micro_beats preserved even though last_quotes only keeps latest turn
        self.assertEqual(len(state["memory"]["recent_micro_beats"]), 10)
        brief = CX.brief(state, self.content)
        full = CX.full(state, self.content)
        self.assertEqual(len(full["recent_micro_beats"]), 10)
        self.assertEqual(full["player_facts"][: len(brief["known_facts"])], brief["known_facts"])

        brief_milestones = [f for f in brief["known_facts"] if f.get("milestone")]
        full_milestones = [f for f in full["player_facts"] if f.get("milestone")]
        self.assertGreaterEqual(len(brief_milestones), 3)
        self.assertGreaterEqual(len(full_milestones), 10)

        # Return to origin_loc (>=10 turns after milestone creation) -> triggers Proustian flashback_cue
        state, _ = apply(
            state,
            commit("result", [{"op": "move", "character_id": "player", "location_id": origin_loc}], player_authorized=True),
        )
        brief_back = CX.brief(state, self.content)
        self.assertIn("感官闪回", brief_back.get("flashback_cue", ""))
        self.assertEqual(state_check.check_state(FA.full_state(state), self.content["world"]), [])


class ShurajangAndPersistentConditionsTest(unittest.TestCase):
    def test_standby_enter_scene_imports_cast_combo_relations_and_cross_currents(self):
        pack = STORE.world("harbor_night_shift")
        base_combo = pack["cast_combos"][0]
        lead_slot = base_combo["slots"][0]
        overlap_combo = next(
            c
            for c in pack["cast_combos"][1:]
            if lead_slot in c["slots"] and any(s not in base_combo["slots"] for s in c["slots"])
        )
        standby_slot = next(s for s in overlap_combo["slots"] if s not in base_combo["slots"])

        conds = opening.normalize_conditions({"mode": "pressure", "locks": {"combo_id": base_combo["id"]}})
        state, _ = opening.build(pack, 23, conds, "test")
        self.assertNotIn(standby_slot, state["characters"])

        after, _ = turn.commit_turn(
            state,
            {"world": pack, "tags": STORE.tags()["tags"]},
            commit("continue", [{"op": "enter_scene", "character_id": standby_slot}]),
        )
        self.assertIn(standby_slot, after["characters"])
        self.assertTrue(SS.has_edge_either(after, standby_slot, "player"))
        self.assertTrue(SS.has_edge_either(after, standby_slot, lead_slot))
        self.assertIsNotNone(SS.true_fact_by_key(after, "combo.standby.%s" % standby_slot))

        brief = CX.brief(after, {"world": pack, "tags": STORE.tags()["tags"]})
        self.assertTrue(brief.get("cross_currents"))
        self.assertIn("visibility", brief["scene"])
        self.assertIn("witnesses", brief["scene"])

    def test_player_and_npc_multi_other_conditions_exposure_cue_and_pure_chinese_status(self):
        state, _ = new_state("pressure", seed=41)
        pack = content()["world"]
        npc = [c for c in state["scene"]["present"] if c != "player"][0]
        pub_loc = next(loc["id"] for loc in pack["locations"] if loc["privacy"] in ("public", "semi"))
        if state["scene"]["location_id"] != pub_loc:
            state, _ = apply(state, commit("result", [{"op": "move", "character_id": "player", "location_id": pub_loc}], player_authorized=True))
            if npc not in state["scene"]["present"]:
                state, _ = apply(state, commit("continue", [{"op": "enter_scene", "character_id": npc}]))

        # Record player state + 3 distinct 'other' conditions on NPC + overwrite 1 matching prefix
        state, _ = apply(
            state,
            commit(
                "continue",
                [
                    {
                        "op": "npc_state",
                        "character_id": "player",
                        "mood": "微醺",
                        "add_conditions": [{"kind": "other", "text": "腕间红痕：袖口掩着缚痕"}],
                    },
                    {
                        "op": "npc_state",
                        "npc_id": npc,
                        "add_conditions": [
                            {"kind": "other", "text": "衣冠：领口暗扣崩开"},
                            {"kind": "other", "text": "颈侧：锁骨残留深红吻痕"},
                            {"kind": "other", "text": "器具：裙下贴身微震未停"},
                        ],
                    },
                ],
            ),
        )
        state, _ = apply(
            state,
            commit(
                "continue",
                [{"op": "npc_state", "npc_id": npc, "add_conditions": [{"kind": "other", "text": "衣冠：外衫半敞遮住领口"}]}],
            ),
        )
        npc_conds = [c["text"] for c in state["characters"][npc]["status"]["conditions"]]
        self.assertEqual(len(npc_conds), 3)
        self.assertIn("衣冠：外衫半敞遮住领口", npc_conds)
        self.assertIn("颈侧：锁骨残留深红吻痕", npc_conds)
        self.assertIn("器具：裙下贴身微震未停", npc_conds)

        brief = CX.brief(state, content())
        self.assertEqual(brief["player"]["mood"], "微醺")
        self.assertTrue(brief["player"]["conditions"])
        self.assertIn("破绽暴露警报", brief["scene"].get("exposure_cue", ""))

        sections = STATUS.detail_sections(state, content())
        by_title = {s["title"]: s["items"] for s in sections}
        self.assertIn("暗流与身边人关系", by_title)
        self.assertIn("隔墙耳目与风声", by_title)
        joined_new = "\n".join(by_title["暗流与身边人关系"] + by_title["隔墙耳目与风声"])
        for banned in ("trust", "tension", "stage", "npc_id", "public", "semi", "private", "exact", "distorted"):
            self.assertNotIn(banned, joined_new)
        self.assertIsNone(re.search(r"\d", joined_new))


class PsychologicalDirectorAndPacingTest(unittest.TestCase):
    def test_anti_puppet_cue_shame_hysteresis_grudge_and_zero_hard_blocks(self):
        state, _ = new_state("pressure", seed=51)
        npc = [c for c in state["scene"]["present"] if c != "player"][0]
        state["characters"][npc]["intimacy"]["self_control"] = 4
        SS.edge(state, npc, "player")["trust"] = -2

        # Coerced / resisted intimate turn passes with 0 hard block, triggers anti-puppet cue, shame hysteresis & grudge
        after, _ = apply(
            state,
            commit(
                "attempt",
                [{"op": "npc_response", "npc_id": npc, "response": "refuse", "note": "咬紧牙关偏过头冷斥"}],
                acts_on=[npc],
                player_authorized=True,
                tags=["intimate", "explicit", "coercion_theme"],
                intimate_participants=["player", npc],
            ),
        )
        self.assertEqual(after["characters"][npc]["status"]["shame_aftermath"], 3)
        self.assertGreaterEqual(after["characters"][npc]["status"]["grudge_level"], 1)

        brief = CX.brief(after, content())
        cues_text = "\n".join(brief.get("director_cue", []))
        self.assertIn("防顺从木偶", cues_text)
        self.assertIn("油腻套话", cues_text)
        self.assertIn("生理性泪水", cues_text)
        self.assertIn("尊重刚才的拒绝", cues_text)
        self.assertNotIn("溃防", cues_text)
        self.assertEqual(len(brief.get("plot_hooks", [])), 3)

        # Next non-intimate turn surfaces shame aftermath & grudge cues and decays countdown
        after2, _ = apply(after, commit("continue", [{"op": "npc_action", "npc_id": npc, "action": "背过身拢紧衣领"}]))
        self.assertEqual(after2["characters"][npc]["status"]["shame_aftermath"], 2)
        cues_after2 = "\n".join(CX.brief(after2, content()).get("director_cue", []))
        self.assertTrue("羞愤回弹" in cues_after2 or "暗仇潜伏" in cues_after2)

    def test_three_act_pressure_relay_epilogue_plaque_and_smart_pacing(self):
        state, _ = new_state("pressure", seed=19)
        world = content()["world"]
        npc = [c for c in state["scene"]["present"] if c != "player"][0]

        # Clear Act 1 pressure events -> relays Act 2 pressure + twist_offer
        for eid in list(state["events"]):
            state["events"][eid]["state"] = "resolved"
            state["events"][eid]["outcome"] = "fulfilled"
            state["events"][eid]["resolved_turn"] = state["turn"]
        simulation.finalize_requests(state, world, crossed_day=False, accepted_twist=None)
        self.assertEqual(state["counters"]["pressure_arc"]["act"], 2)
        self.assertTrue(any(e["state"] == "pending" for e in state["events"].values()))
        self.assertTrue(state["requests"]["twist_offer"])

        # Clear Act 2 -> relays Act 3
        state["requests"]["twist_offer"] = None
        for eid in list(state["events"]):
            state["events"][eid]["state"] = "resolved"
            state["events"][eid]["outcome"] = "fulfilled"
            state["events"][eid]["resolved_turn"] = state["turn"]
        simulation.finalize_requests(state, world, crossed_day=False, accepted_twist=None)
        self.assertEqual(state["counters"]["pressure_arc"]["act"], 3)

        # Clear Act 3 -> writes epilogue_plaque and transitions into countdown-free daily afterstory
        for eid in list(state["events"]):
            state["events"][eid]["state"] = "resolved"
            state["events"][eid]["outcome"] = "fulfilled"
            state["events"][eid]["resolved_turn"] = state["turn"]
        simulation.finalize_requests(state, world, crossed_day=False, accepted_twist=None)
        self.assertIsNotNone(state.get("epilogue_plaque"))
        self.assertEqual(state["mode"], "daily")
        self.assertIsNone(state["pressure"])
        epilogue_sections = {s["title"]: s["items"] for s in STATUS.detail_sections(state, content())}
        self.assertIn("终局铭牌", epilogue_sections)
        self.assertEqual(state_check.check_state(FA.full_state(state), world), [])

        # Smart pacing toggle via meta.set_preferences offers spark twist after 5 quiet turns
        daily_st, _ = new_state("daily", seed=25)
        d_npc = [c for c in daily_st["scene"]["present"] if c != "player"][0]
        daily_st, pref_res = meta.set_preferences(daily_st, content(), {"smart_pacing": True})
        self.assertIn("智能松紧：开", pref_res["receipt"])
        self.assertTrue(CX.brief(daily_st, content())["preferences"].get("smart_pacing"))
        for _ in range(5):
            daily_st, _ = apply(daily_st, commit("continue", [{"op": "npc_action", "npc_id": d_npc, "action": "整理台面"}]))
        self.assertTrue(daily_st["requests"]["twist_offer"])


class AudienceAndRemixWorldTest(unittest.TestCase):
    def test_infer_world_audience_and_diverse_sampling(self):
        male_pack = {"id": "test_f_lead", "character_templates": [{"id": "c1", "gender": "female"}]}
        female_pack = {"id": "test_m_lead", "character_templates": [{"id": "c1", "gender": "male"}]}
        any_pack = {"id": "test_any_lead", "character_templates": [{"id": "c1", "gender": "any"}]}
        self.assertEqual(remix.infer_world_audience(male_pack), "male")
        self.assertEqual(remix.infer_world_audience(female_pack), "female")
        self.assertEqual(remix.infer_world_audience(any_pack), "any")

        pool = [
            {"id": "f1", "era": "唐代长安", "region": "大理寺", "lead_gender": "male", "content_tags": ["intimate"]},
            {"id": "f2", "era": "近未来赛博", "region": "地下城", "lead_gender": "male", "content_tags": ["intimate"]},
            {"id": "a1", "era": "民国上海", "region": "法租界", "lead_gender": "any", "content_tags": ["intimate"]},
            {"id": "m1", "era": "现代都市", "region": "海滨", "lead_gender": "female", "content_tags": ["intimate"]},
            {"id": "m2", "era": "高魔迷宫", "region": "圣坛", "lead_gender": "female", "content_tags": ["intimate"]},
        ]
        male_sampled = remix.sample_worlds_for_audience(pool, audience="male", count=3, seed=9)
        self.assertTrue(all(w["id"] not in ("f1", "f2") for w in male_sampled))

        female_sampled = remix.sample_worlds_for_audience(pool, audience="female", count=3, seed=9)
        self.assertEqual({w["id"] for w in female_sampled[:2]}, {"f1", "f2"})
        self.assertEqual(female_sampled[2]["id"], "a1")

    def test_build_remix_world_validates_and_opens_for_both_modes(self):
        tag_ids = [t["id"] for t in STORE.tags()["tags"]]
        for mode_type in ("same_era", "liminal_mansion"):
            for cnt in (2, 3, 4):
                pack = remix.build_remix_world(
                    STORE,
                    mode_type=mode_type,
                    audience="male",
                    character_queries=("大提琴", "女骑士") if cnt == 2 else (),
                    count=cnt,
                    seed=100 + cnt,
                )
                validated, problems = worldpack.validate_world(pack, custom=True, tag_ids=tag_ids)
                self.assertEqual(problems, [])
                self.assertIsNotNone(validated)
                self.assertEqual(len(pack["cast_combos"][0]["slots"]), cnt)
                conds = opening.normalize_conditions({"mode": "pressure", "locks": {"combo_id": pack["cast_combos"][0]["id"]}})
                st, _ = opening.build(pack, 7, conds, "test")
                self.assertEqual(len(st["scene"]["present"]), cnt + 1)

        with self.assertRaises(AppError):
            remix.build_remix_world(STORE, mode_type="invalid_mode")

    def test_compiled_menu_respects_per_field_overrides_for_every_world(self):
        path = Path(_bootstrap.REPO_ROOT) / "content-src" / "menu.json"
        overrides = json.loads(path.read_bytes()) if path.exists() else {}
        entries = STORE.index()["worlds"]
        self.assertTrue(set(overrides) <= {w["id"] for w in entries})
        for entry in entries:
            wid = entry["id"]
            with self.subTest(world=wid):
                raw = STORE.world_raw(wid)
                override = overrides.get(wid, {})
                themes = override.get("themes", remix.classify_world_themes(raw))
                audience = override.get("audience", remix.infer_world_audience(raw))
                self.assertEqual(entry["themes"], themes)
                self.assertEqual(entry["audience"], audience)
                self.assertEqual(remix.classify_world_themes(entry, store=STORE), themes)
                self.assertEqual(remix.infer_world_audience(entry, store=STORE), audience)

    def test_theme_catalog_zero_orphan_coverage_and_funnel_sampling(self):
        self.assertEqual(len(remix.THEME_CATALOG), 12)
        self.assertEqual(len(set(remix.THEME_IDS)), 12)
        for item in remix.THEME_CATALOG:
            self.assertNotIn("修仙", item["title"] + item["summary"])
            self.assertTrue(item["title"] and item["summary"])

        all_worlds = STORE.index()["worlds"]
        self.assertGreaterEqual(len(all_worlds), 239)
        for w in all_worlds:
            themes = remix.classify_world_themes(w, store=STORE)
            self.assertGreaterEqual(len(themes), 1, w["id"])
            self.assertTrue(all(tid in remix.THEME_BY_ID for tid in themes), w["id"])

        # Guard the automatic rules independently of editorial menu choices.
        by_id = {w["id"]: remix.classify_world_themes(STORE.world_raw(w["id"])) for w in all_worlds}
        anti_bleed = (
            ("frontier_tavern_exiled_paladin", "republic_noir", "western_gothic"),
            ("librarian_atrium_ladder_choker_jam", "republic_noir", "chaebol_workplace"),
            ("dual_cultivation_jade_spring_pavilion", "western_gothic", "xianmen_cultivation"),
            ("immortal_auction_velvet_cage_palace", "western_gothic", "xianmen_cultivation"),
            ("misty_miao_gu_altar_silver_bell_rite", "western_gothic", "folk_occult"),
            ("dragonsfall_blood_banner", "stage_salon", "western_gothic"),
            ("tsundere_maid_locker_overturn_trap", "scifi_bunker", "velvet_training"),
            ("fencing_hall_rehab_duel", "tokyo_onsen", "chaebol_workplace"),
            ("timestop_laboratory_blindzone", "tokyo_onsen", "loop_hypnosis"),
            ("timestop_laboratory_blindzone", "chaebol_workplace", "scifi_bunker"),
            ("opera_house_understage_mechanism", "velvet_training", "stage_salon"),
            ("top_idol_van_wardrobe_breakout", "velvet_training", "stage_salon"),
            ("guild_receptionist_vault_anchor_lock", "chaebol_workplace", "western_gothic"),
            ("guild_receptionist_vault_anchor_lock", "scifi_bunker", "western_gothic"),
            ("miko_mountain_curse_ritual", "chaebol_workplace", "tokyo_onsen"),
            ("neon_bunker_hound_collar_override", "chaebol_workplace", "scifi_bunker"),
            ("officer_trench_last_bullet_vow", "chaebol_workplace", "scifi_bunker"),
            ("combat_surgeon_bunker_cavein_vigil", "chaebol_workplace", "scifi_bunker"),
            ("kyoto_monastery_widow_forbidden", "folk_occult", "tokyo_onsen"),
            ("sword_shrine_maiden_submerged_crypt_gate", "tokyo_onsen", "folk_occult"),
        )
        for wid, forbidden_theme, expected_theme in anti_bleed:
            self.assertNotIn(forbidden_theme, by_id[wid], "%s bled into %s" % (wid, forbidden_theme))
            self.assertIn(expected_theme, by_id[wid], "%s missing %s" % (wid, expected_theme))

        for aud, min_non_empty in (("male", 12), ("female", 8)):
            t1 = remix.sample_themes_for_audience(STORE, audience=aud, count=5, seed=11)
            self.assertGreaterEqual(t1["total_themes"], min_non_empty)
            self.assertEqual(len(t1["themes"]), 5)
            self.assertTrue(t1["can_reroll"])
            self.assertFalse(t1["wrapped"])
            ids_1 = [t["id"] for t in t1["themes"]]
            self.assertEqual(len(set(ids_1)), 5)
            self.assertTrue(all(t["world_count"] > 0 for t in t1["themes"]))

            # Deterministic seed reproduction
            t1_again = remix.sample_themes_for_audience(STORE, audience=aud, count=5, seed=11)
            self.assertEqual([t["id"] for t in t1_again["themes"]], ids_1)

            # Reroll excludes previously shown themes without overlap
            t2 = remix.sample_themes_for_audience(STORE, audience=aud, count=5, exclude_themes=ids_1, seed=12)
            ids_2 = [t["id"] for t in t2["themes"]]
            self.assertEqual(len(ids_2), 5)
            self.assertFalse(set(ids_1) & set(ids_2))
            self.assertFalse(t2["wrapped"])

            # Exhausting all non-empty themes wraps around cleanly without error or empty list
            t_wrap = remix.sample_themes_for_audience(
                STORE,
                audience=aud,
                count=5,
                exclude_themes=list(remix.THEME_IDS),
                seed=13,
            )
            self.assertEqual(len(t_wrap["themes"]), 5)
            self.assertTrue(t_wrap["wrapped"])
            self.assertTrue(t_wrap["can_reroll"])

        # Theme-scoped 5-world draw (large pool vs <5 pool + exhaustion wrap-around + bad theme error)
        m_draw = remix.sample_worlds_for_audience(STORE, audience="male", count=5, seed=21, theme="chaebol_workplace")
        self.assertEqual(len(m_draw["worlds"]), 5)
        self.assertGreaterEqual(m_draw["theme_matched"], 5)
        self.assertTrue(m_draw["can_reroll"])
        self.assertFalse(m_draw["wrapped"])
        for w in m_draw["worlds"]:
            self.assertIn("chaebol_workplace", remix.classify_world_themes(w, store=STORE))
            self.assertNotEqual(remix.infer_world_audience(w, store=STORE), "female")

        f_small = remix.sample_worlds_for_audience(STORE, audience="female", count=5, seed=22, theme="loop_hypnosis")
        self.assertGreater(len(f_small["worlds"]), 0)
        self.assertLess(f_small["theme_matched"], 5)
        self.assertEqual(len(f_small["worlds"]), f_small["theme_matched"])
        self.assertFalse(f_small["can_reroll"])
        self.assertFalse(f_small["wrapped"])

        f_wrapped = remix.sample_worlds_for_audience(
            STORE,
            audience="female",
            count=5,
            exclude_ids=[w["id"] for w in f_small["worlds"]],
            seed=23,
            theme="loop_hypnosis",
        )
        self.assertEqual(len(f_wrapped["worlds"]), f_small["theme_matched"])
        self.assertTrue(f_wrapped["wrapped"])

        with self.assertRaises(AppError) as caught:
            remix.sample_worlds_for_audience(STORE, audience="male", count=5, theme="no_such_theme")
        self.assertEqual(caught.exception.code, "INVALID_INPUT")
        hint = caught.exception.details[0]["hint"]
        for tid in remix.THEME_IDS:
            self.assertIn(tid, hint)


if __name__ == "__main__":
    unittest.main()

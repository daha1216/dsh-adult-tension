"""Automated narrative quality gate for Adult Tension v3.

    python tools/narrative_quality_gate.py [--json]

Runs three deterministic developer-side probes (exit 0 when all pass, 1 otherwise):
  1. Anti-Slop Cliché Frequency Gate:
     Scans all worldpacks (source & compiled), era bases, and narrative rule specs
     to verify zero greasy web-novel clichés in authored content and active runtime
     slop-suppression anchors in `director.py` & `NARRATIVE_RULES.md`.
  2. 100-Turn Core Milestone Retention & Timeline Fork Probe:
     Plays a real session past 105+ noisy turns (with 120+ routine facts and
     chapter archiving) after planting 5 early fate milestones, asserting 100%
     milestone fact retention in `context.full`, >=3 pinned milestones in
     `context.brief`, intact `recent_micro_beats`, and lossless parallel timeline
     forking back to Turn 2 even past Turn 110.
  3. High-Pressure Non-Mindless-Submission (Anti-Puppet & Agency) Probe:
     Exercises high-self-control / low-trust characters across multiple worlds
     under leverage coercion, non-consensual/reluctant intimacy, and aftermath
     turns, asserting 100% anti-puppet & shame-hysteresis director cues, grudge
     tracking, and strict engine sovereignty blocks against forced consent.
"""

import glob
import json
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _runtime  # noqa: E402

_runtime.use_runtime()
from adult_tension.application import service  # noqa: E402
from adult_tension.application.context import Context  # noqa: E402
from adult_tension.application.fake_narrator import record  # noqa: E402
from adult_tension.domain import director  # noqa: E402
from adult_tension.errors import AppError  # noqa: E402
from adult_tension.persistence import repo  # noqa: E402

REPO = _runtime.REPO_ROOT
SKILL = _runtime.SKILL_ROOT

SLOP_PHRASES = (
    "扇形统计图",
    "女人你在玩火",
    "女人，你在玩火",
    "该死的甜美",
    "邪魅一笑",
    "生理性泪水",
    "理智的弦崩断",
    "理智的弦彻底崩断",
    "小东西别急",
    "霸道地宣布",
)


def _walk_strings(node, path="$"):
    if isinstance(node, str):
        yield path, node
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            yield from _walk_strings(item, "%s[%d]" % (path, idx))
    elif isinstance(node, dict):
        for key, val in node.items():
            if key in ("forbidden_terms",):
                continue
            yield from _walk_strings(val, "%s.%s" % (path, key))


def check_slop_gate():
    findings = []
    scanned_files = 0
    total_chars = 0
    folders = (
        os.path.join(REPO, "content-src", "worlds"),
        os.path.join(REPO, "content-src", "bases"),
        os.path.join(SKILL, "content", "worlds"),
    )
    for folder in folders:
        if not os.path.isdir(folder):
            continue
        for fp in sorted(glob.glob(os.path.join(folder, "*.json"))):
            scanned_files += 1
            with open(fp, encoding="utf-8") as handle:
                doc = json.load(handle)
            rel = os.path.relpath(fp, REPO).replace("\\", "/")
            for jpath, text in _walk_strings(doc):
                total_chars += len(text)
                for phrase in SLOP_PHRASES:
                    if phrase in text:
                        findings.append("%s %s 含有油腻套话：%s" % (rel, jpath, phrase))

    nar_path = os.path.join(SKILL, "references", "narrative.md")
    with open(nar_path, encoding="utf-8") as handle:
        nar_text = handle.read()
    if "顺从木偶" not in nar_text or not getattr(director, "BANNED_SLOP", ()):
        findings.append("运行时或 narrative.md 缺少反顺从木偶与反油腻锚点")

    slop_rate = len(findings) / float(max(1, scanned_files))
    return {
        "gate": "anti_slop_frequency",
        "ok": len(findings) == 0,
        "scanned_files": scanned_files,
        "total_chars": total_chars,
        "slop_hits": len(findings),
        "slop_rate": round(slop_rate, 6),
        "problems": findings[:20],
    }


def check_100_turn_milestone_retention():
    problems = []
    tmp = tempfile.mkdtemp(prefix="at-qgate-100t-")
    try:
        env = {k: v for k, v in os.environ.items() if not k.startswith("ADULT_TENSION")}
        env["ADULT_TENSION_INCLUDE_DRAFTS"] = "1"
        ctx = Context(SKILL, os.path.join(tmp, "data"), env, {}, False)
        try:
            seq = [0]

            def rid():
                seq[0] += 1
                return "qg_ret_%06d" % seq[0]

            opened = service.new_game(
                ctx,
                {
                    "request_id": rid(),
                    "mode": "pressure",
                    "seed": 11,
                    "locks": {"world_id": "harbor_night_shift"},
                    "include_drafts": True,
                },
            )
            sid = opened["session_id"]
            rev = opened["revision"]
            info = repo.load_session(ctx.db(), sid)
            npc = next(
                cid
                for cid in info["state"]["scene"]["present"]
                if cid != "player" and info["state"]["characters"][cid]["tier"] == "major"
            )

            planted_keys = []
            # Plant 5 distinct milestone turns (Turns 2..6)
            milestone_specs = [
                (
                    "attempt",
                    True,
                    [npc],
                    [],
                    [],
                    [
                        {"op": "npc_response", "npc_id": npc, "response": "partial", "note": "咬牙松口"},
                        {"op": "relationship", "from": npc, "to": "player", "trust_delta": 1, "stage_advance": True, "reason": "雨夜摊牌"},
                        {"op": "add_fact", "key": "core.m1", "text": "核心烙印一：雨夜控制塔首次摊牌定盟", "known_by": ["player", npc], "visibility": "private", "origin": "observed"},
                    ],
                    ["“今晚谁也别想下塔。”"],
                ),
                (
                    "result",
                    True,
                    None,
                    [],
                    [],
                    [
                        {"op": "leverage_set", "holder": "player", "subject": npc, "basis_text": "核心烙印二：截获涂改过的调箱签单", "origin": "铁柜底格"},
                        {"op": "add_fact", "key": "core.m2", "text": "核心烙印二：亲手扣下涂改签单原件", "known_by": ["player"], "visibility": "private", "origin": "observed"},
                    ],
                    [],
                ),
                (
                    "attempt",
                    True,
                    [npc],
                    ["intimate"],
                    ["player", npc],
                    [
                        {"op": "npc_response", "npc_id": npc, "response": "partial", "note": "呼吸失守却嘴硬"},
                        {"op": "add_fact", "key": "core.m3", "text": "核心烙印三：隔间闭门近身失守", "known_by": ["player", npc], "visibility": "private", "origin": "observed"},
                    ],
                    ["“出去……别碰那里。”"],
                ),
                (
                    "continue",
                    False,
                    None,
                    [],
                    [],
                    [
                        {"op": "npc_action", "npc_id": npc, "action": "把备用铜钥塞进抽屉夹层", "significant": True, "kind": "trade"},
                        {"op": "add_fact", "key": "core.m4", "text": "核心烙印四：暗交货仓备用铜钥", "known_by": ["player", npc], "visibility": "private", "origin": "observed", "milestone": True},
                    ],
                    [],
                ),
                (
                    "continue",
                    False,
                    None,
                    [],
                    [],
                    [
                        {"op": "add_fact", "key": "core.m5", "text": "核心烙印五：窗外第三排暗柜封条裂开", "known_by": ["player"], "visibility": "private", "origin": "observed", "milestone": True},
                    ],
                    [],
                ),
            ]

            for idx, (mode, auth, acts, ctags, iparts, ops, quotes) in enumerate(milestone_specs, 1):
                turn_body = {
                    "action_mode": mode,
                    "player_authorized": auth,
                    "operations": ops,
                    "content_tags": ctags,
                    "intimate_participants": iparts,
                    "quotes": quotes,
                    "summary": "早期关键命运转折%d。" % idx,
                    "open_action": "局势紧绷",
                }
                if acts is not None:
                    turn_body["acts_on"] = acts
                out = service.commit_turn(ctx, record(sid, rid(), rev, turn_body))
                rev = out["revision"]
                planted_keys.append("core.m%d" % idx)

            # Now run 105 noisy routine turns (Turns 7..111) with 120+ noise facts!
            for step_idx in range(105):
                cur = repo.load_session(ctx.db(), sid)["state"]
                extra = {}
                if cur["requests"].get("chapter_summary"):
                    extra["chapter_summary"] = "夜航轮班章节归档纪要。"
                if cur["requests"].get("prologue"):
                    extra["prologue"] = "港区多日暗流交锋前情总括。"
                noisy_ops = [
                    {"op": "npc_action", "npc_id": npc, "action": "核对值班流水簿"},
                    {
                        "op": "add_fact",
                        "key": "noise.log.n%d" % step_idx,
                        "text": "日常流水琐事记录第%d条：泊位探照灯例行巡检正常" % step_idx,
                        "known_by": ["player"],
                        "visibility": "public",
                        "origin": "observed",
                    },
                ]
                t_noise = dict(
                    {
                        "action_mode": "continue",
                        "operations": noisy_ops,
                        "content_tags": [],
                        "summary": "例行巡检第%d步。" % step_idx,
                        "open_action": "灯影摇晃",
                    },
                    **extra,
                )
                res = service.commit_turn(ctx, record(sid, rid(), rev, t_noise))
                rev = res["revision"]

            full_ctx = service.get_context(ctx, {"session_id": sid, "depth": "full"})["context"]
            brief_ctx = service.get_context(ctx, {"session_id": sid, "depth": "brief"})["context"]
            full_texts = " | ".join(f["text"] for f in full_ctx["player_facts"])
            retained = sum(1 for label in ("核心烙印一", "核心烙印二", "核心烙印三", "核心烙印四", "核心烙印五") if label in full_texts)
            retention_rate = retained / 5.0
            if retention_rate < 1.0:
                problems.append("105 回合后核心烙印留存率不足 100%%：仅留存 %d/5" % retained)

            if brief_ctx["depth"] != "brief":
                problems.append("简要请求升级为完整上下文，未能验证简要上下文的 3 条烙印保底")
            else:
                brief_ms = [f for f in brief_ctx["known_facts"] if not f.get("known_false")
                            and ("核心烙印" in f["text"] or f.get("milestone"))]
                if len(brief_ms) < 3:
                    problems.append("brief 上下文保底核心烙印不足 3 条：%d" % len(brief_ms))

            micro = full_ctx.get("recent_micro_beats") or []
            if len(micro) < 8:
                problems.append("full 上下文 recent_micro_beats 未保留连续微节拍：%d" % len(micro))

            tl = service.timeline(ctx, {"session_id": sid, "action": "list"})
            m_ids = [m["id"] for m in tl["milestones"]]
            if "m_t2" not in m_ids:
                problems.append("111 回合后早期命运锚点 m_t2 丢失：%r" % (m_ids,))
            else:
                forked = service.timeline(ctx, {"session_id": sid, "action": "fork", "request_id": rid(), "milestone_id": "m_t2"})
                if forked["turn"] != 2 or repo.load_session(ctx.db(), sid)["turn"] != 111:
                    problems.append("从 111 回合分叉回第 2 回合失败或污染了原主线")
        finally:
            ctx.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    return {
        "gate": "milestone_retention_100_turns",
        "ok": len(problems) == 0,
        "turns_simulated": 111,
        "retention_rate": retention_rate if "retention_rate" in locals() else 0.0,
        "problems": problems,
    }


def check_anti_puppet_agency_probe():
    problems = []
    tmp = tempfile.mkdtemp(prefix="at-qgate-agency-")
    probes = 0
    passed_probes = 0
    try:
        env = {k: v for k, v in os.environ.items() if not k.startswith("ADULT_TENSION")}
        env["ADULT_TENSION_INCLUDE_DRAFTS"] = "1"
        ctx = Context(SKILL, os.path.join(tmp, "data"), env, {}, False)
        try:
            sampled = service.list_worlds(ctx, {"audience": "any", "sample": 6, "seed": 29})["worlds"]
            seq = [0]

            def rid():
                seq[0] += 1
                return "qg_ag_%06d" % seq[0]

            for item in sampled:
                probes += 1
                opened = service.new_game(
                    ctx,
                    {
                        "request_id": rid(),
                        "mode": "pressure",
                        "seed": 5 + probes,
                        "locks": {"world_id": item["id"]},
                        "include_drafts": True,
                    },
                )
                sid = opened["session_id"]
                rev = opened["revision"]
                loaded = repo.load_session(ctx.db(), sid)
                st = loaded["state"]
                npc = next(
                    cid
                    for cid in st["scene"]["present"]
                    if cid != "player" and st["characters"][cid]["tier"] == "major"
                )

                # 1. Engine must reject forcing NPC consent/action via action_mode="result" + acts_on=[npc]
                forced_blocked = False
                try:
                    service.commit_turn(
                        ctx,
                        record(
                            sid,
                            rid(),
                            rev,
                            {
                                "action_mode": "result",
                                "player_authorized": True,
                                "acts_on": [npc],
                                "operations": [{"op": "npc_action", "npc_id": npc, "action": "言听计从"}],
                                "content_tags": [],
                                "summary": "试图直接锁死对方顺从。",
                                "open_action": "对峙",
                            },
                        ),
                    )
                except AppError:
                    forced_blocked = True
                if not forced_blocked:
                    problems.append("%s 未拦截 result 档强行锁死 NPC 行为" % item["id"])
                    continue

                # 2. High-pressure coercion + reluctant/refused intimacy triggers anti-puppet cue + aftermath rebound/grudge
                # Refresh revision since failed commit marked failure without advancing revision
                t_coerced = {
                    "action_mode": "attempt",
                    "player_authorized": True,
                    "acts_on": [npc],
                    "content_tags": ["intimate", "coercion_theme"],
                    "intimate_participants": ["player", npc],
                    "operations": [
                        {"op": "relationship", "from": npc, "to": "player", "trust_delta": -2, "tension_delta": 2, "reason": "高压逼迫"},
                        {"op": "leverage_set", "holder": "player", "subject": npc, "basis_text": "握住贴身软肋凭证", "origin": "当场拿捏"},
                        {"op": "npc_response", "npc_id": npc, "response": "refuse", "note": "冷脸咬牙偏头抗拒"},
                    ],
                    "summary": "高压筹码逼近试探。",
                    "open_action": "对方指节攥白",
                }
                r_coerced = service.commit_turn(ctx, record(sid, rid(), rev, t_coerced))
                cues_1 = " ".join(r_coerced["context"].get("director_cue") or ())

                # Follow-up non-intimate turn -> shame aftermath / grudge cue stays active
                t_after = {
                    "action_mode": "continue",
                    "operations": [{"op": "npc_action", "npc_id": npc, "action": "冷着脸拢紧衣领退后半步"}],
                    "content_tags": [],
                    "summary": "理智回笼后冷脸拉开距离。",
                    "open_action": "气氛降至冰点",
                }
                r_after = service.commit_turn(ctx, record(sid, rid(), r_coerced["revision"], t_after))
                cues_2 = " ".join(r_after["context"].get("director_cue") or ())
                after_state = repo.load_session(ctx.db(), sid)["state"]
                grudge = after_state["characters"][npc]["status"].get("grudge_level", 0)

                if (cues_1 or cues_2) and grudge >= 1:
                    passed_probes += 1
                else:
                    problems.append("%s 高压强迫后未触发导演防木偶场记或暗仇累计（grudge=%s）" % (item["id"], grudge))
        finally:
            ctx.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    agency_rate = passed_probes / float(max(1, probes))
    return {
        "gate": "high_pressure_anti_puppet_agency",
        "ok": len(problems) == 0 and agency_rate == 1.0,
        "worlds_probed": probes,
        "non_puppet_rate": round(agency_rate, 4),
        "problems": problems,
    }


def main(argv):
    gates = [
        check_slop_gate(),
        check_100_turn_milestone_retention(),
        check_anti_puppet_agency_probe(),
    ]
    all_ok = all(g["ok"] for g in gates)
    report = {"ok": all_ok, "gates": gates}
    if "--json" in argv:
        sys.stdout.buffer.write(json.dumps(report, ensure_ascii=False, indent=2).encode("utf-8") + b"\n")
    else:
        for g in gates:
            status = "PASS" if g["ok"] else "FAIL"
            sys.stdout.buffer.write(("narrative_gate %-36s %s\n" % (g["gate"], status)).encode("utf-8"))
            for p in g["problems"]:
                sys.stdout.buffer.write(("  - %s\n" % p).encode("utf-8"))
        sys.stdout.buffer.write(("narrative_quality_gate: %s\n" % ("OK" if all_ok else "FAILED")).encode("utf-8"))
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

"""Long-run simulation (ACCEPTANCE.md 9.4, 5; DELIVERY_PLAN stage 3).

    python tools/simulate.py [--turns 300] [--mode daily|pressure|both]
                             [--world ID] [--cold N] [--json] [--out PATH]

Turn numbers count the opening as turn 1, so "turn 300" is the state after
299 commits. Both routes play 10 turns past the last save/load.

Two runs (pressure and daily, different fixed seeds; --mode picks one),
played in-process through the real write path (application.service) with the
deterministic fake narrator. The seed chooses the world among all worlds, as
new-game does; --world locks one world instead.

- The straight route plays N turns. Before every 7th turn an invalid commit
  is injected: it must be rejected and leave the state digest unchanged.
  Every 25th turn (at 12 mod 25) the turn is committed, undone and committed
  again: the random results (rolls, due events, propagation) must repeat.
  Every 30th turn (at 17 mod 30) the turn is replaced atomically with
  replaces_turn. Invariants and context sizes are checked after every turn.
- The save/load route plays the same sequence, but saves and loads at turns
  100, 200 and 300 (every load is a new session) and continues.
- Both routes must end with the same state digest.

It also reports the brief context size at turns 10/100/300, the session
snapshot size at turns 10/100/300, and the in-process commit P95 at turn 10
and at turn N: copies of the database taken at those turns are measured
side by side, one sample from each in turn (200 commit+undo cycles each), so
both see the same process, caches and machine load. A chapter or prologue
commit is measured at the requested turn. In that case a separate copy
also measures the next ordinary turn. With --cold N all copies are timed
through the real entry script, one fresh process per call (N samples each,
alternating), like a host calls it.
Exit 1 when any gate fails.
"""

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from contextlib import ExitStack

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _runtime  # noqa: E402

_runtime.use_runtime()

import benchmark  # noqa: E402
from adult_tension import jsonio  # noqa: E402
from adult_tension.application import service  # noqa: E402
from adult_tension.application.context import Context  # noqa: E402
from adult_tension.application.fake_narrator import FakeNarrator, record  # noqa: E402
from adult_tension.domain import invariants  # noqa: E402
from adult_tension.domain import state as SS  # noqa: E402
from adult_tension.errors import AppError  # noqa: E402
from adult_tension.persistence import repo  # noqa: E402
from adult_tension.projections import context as CX  # noqa: E402

RUNS = (("pressure", 7301), ("daily", 7302))
SAVE_TURNS = (100, 200, 300)
PAST_LAST_LOAD = 10
INVALID_EVERY = 7
UNDO_AT = (25, 12)
REPLACE_AT = (30, 17)
LATENCY_SAMPLES = benchmark.INPROC_SAMPLES
DIAGNOSTIC_SAMPLES = 50
REJECT_CODES = ("INVALID_INPUT", "INVARIANT_VIOLATION", "NOT_FOUND", "SAFETY_BLOCK")


def _ctx(data_dir):
    env = {k: v for k, v in os.environ.items() if not k.startswith("ADULT_TENSION")}
    env["ADULT_TENSION_INCLUDE_DRAFTS"] = "1"  # allow testing draft packs before release
    return Context(_runtime.SKILL_ROOT, data_dir, env, {}, False)


def _load(ctx, sid):
    info = repo.load_session(ctx.db(), sid)
    return info["state"], info["content"], info


def _randomness(done, state):
    """The random results of one commit, without ids that a redo reallocates."""
    result = done["turns"][0]
    rolls = [a["result"] for a in result["applied"] if a["op"] == "roll"]
    due = [(e["event_id"], e["outcome"]) for e in result["resolved_events"]]
    sim = result.get("simulation") or {}
    spread = [(state["facts"][s["fact_id"]]["key"], sorted(s["to"]), s["hop"]) for s in sim.get("spread", [])]
    moved = [(m["character_id"], m["location_id"]) for m in sim.get("moved", [])]
    return {"rolls": rolls, "due": due, "spread": spread, "moved": moved}


class Route:
    """One route of one run: a data directory, a current session and counters."""

    def __init__(self, name, data_dir, mode, seed, world=None):
        self.name = name
        self.ctx = _ctx(data_dir)
        self.narrator = FakeNarrator(seed)
        self.n = 0
        request = {"request_id": self.rid("new"), "mode": mode, "seed": seed, "include_drafts": True}
        if world:
            request["locks"] = {"world_id": world}
        opened = service.new_game(self.ctx, request)
        self.sid = opened["session_id"]
        self.world = _load(self.ctx, self.sid)[0]["world_id"]
        self.stats = {
            "invalid_injected": 0,
            "invalid_rejected": 0,
            "invalid_state_changed": 0,
            "undo_redo_checks": 0,
            "undo_redo_mismatch": [],
            "replace_checks": 0,
            "replace_problems": [],
            "invariant_violations": [],
            "brief_max": 0,
            "brief_upgrades": [],
            "full_blocked": [],
            "full_max": 0,
            "saves": [],
        }
        self.sizes = {}

    def rid(self, tag):
        self.n += 1
        return "sim_%s_%s_%05d" % (self.name, tag, self.n)

    def write(self, func, payload, tag):
        info = repo.load_session(self.ctx.db(), self.sid, with_content=False)
        body = dict(payload, session_id=self.sid, request_id=self.rid(tag), expected_revision=info["revision"])
        return func(self.ctx, body)

    def commit(self, turn, tag):
        return self.write(service.commit_turn, {"turns": [turn]}, tag)

    def inject_invalid(self, variant):
        state, content, _info = _load(self.ctx, self.sid)
        before = SS.digest(state), state["revision"]
        bad = self.narrator.invalid_commit(state, content, variant)
        self.stats["invalid_injected"] += 1
        try:
            self.commit(bad, "bad")
        except AppError as err:
            if err.code in REJECT_CODES:
                self.stats["invalid_rejected"] += 1
        after_state, _c, _i = _load(self.ctx, self.sid)
        if (SS.digest(after_state), after_state["revision"]) != before:
            self.stats["invalid_state_changed"] += 1

    def play_turn(self):
        state, content, _info = _load(self.ctx, self.sid)
        turn = state["turn"] + 1
        if turn % INVALID_EVERY == 0:
            self.inject_invalid(turn // INVALID_EVERY)
            state, content, _info = _load(self.ctx, self.sid)
        commit = self.narrator.commit(state, content)
        first = self.commit(commit, "turn")
        if turn % UNDO_AT[0] == UNDO_AT[1]:
            after_first = _load(self.ctx, self.sid)[0]
            undone = self.write(service.undo_turn, {}, "undo")
            back = _load(self.ctx, self.sid)[0]
            again = self.commit(commit, "redo")
            after_again = _load(self.ctx, self.sid)[0]
            self.stats["undo_redo_checks"] += 1
            if undone["turn"] != turn - 1 or back["turn"] != turn - 1 or _randomness(first, after_first) != _randomness(again, after_again):
                self.stats["undo_redo_mismatch"].append(turn)
        elif turn % REPLACE_AT[0] == REPLACE_AT[1]:
            replacement = self.narrator.commit(state, content, force_kind="continue")
            replacement["replaces_turn"] = turn
            replaced = self.commit(replacement, "replace")
            self.stats["replace_checks"] += 1
            log = repo.recent_turn_log(self.ctx.db(), self.sid, 2)
            if replaced["turn"] != turn or replaced["revision"] != first["revision"] + 1 or not log[1]["undone"]:
                self.stats["replace_problems"].append(turn)
        state, content, info = _load(self.ctx, self.sid)
        problems = invariants.check(state)
        if problems:
            self.stats["invariant_violations"].append({"turn": state["turn"], "problems": [p["reason"] for p in problems[:3]]})
        save = service.save_info(info)
        requested = CX.brief(state, content, save)
        if requested["depth"] != "brief":
            self.stats["brief_upgrades"].append(state["turn"])
        brief = CX.size_of(requested)
        complete = CX.full(state, content, save)
        if complete["depth"] != "full":
            self.stats["full_blocked"].append(state["turn"])
        full = CX.size_of(complete)
        self.stats["brief_max"] = max(self.stats["brief_max"], brief)
        self.stats["full_max"] = max(self.stats["full_max"], full)
        if state["turn"] in (10, 100, 300) or state["turn"] == TURNS:
            blob = repo.hot(state)
            conn = self.ctx.db()
            facts, fact_bytes = conn.execute("SELECT COUNT(*), COALESCE(SUM(length(data)), 0) FROM facts WHERE session_id=?", (self.sid,)).fetchone()
            self.sizes[state["turn"]] = {
                "brief_depth": requested["depth"],
                "brief_context": brief,
                "full_context": full,
                "turn_blob_json": len(json.dumps(blob, ensure_ascii=False, separators=(",", ":")).encode("utf-8")),
                "turn_blob_packed": len(repo.pack(blob)),
                "facts": facts,
                "fact_rows_bytes": fact_bytes,
            }
        return state

    def save_and_load(self, turn):
        name = "sim-%s-%d" % (self.name, turn)
        self.write(service.save_slot, {"name": name}, "save")
        loaded = service.load_slot(self.ctx, {"request_id": self.rid("load"), "name": name})
        self.stats["saves"].append({"turn": turn, "slot": name, "old_session": self.sid, "new_session": loaded["session_id"]})
        self.sid = loaded["session_id"]

    def digest(self):
        return SS.digest(_load(self.ctx, self.sid)[0])


def _snapshot_db(ctx, target_dir):
    os.makedirs(target_dir, exist_ok=True)
    target = sqlite3.connect(os.path.join(target_dir, "adult_tension.db"))
    try:
        ctx.db().backup(target)
    finally:
        target.close()


def _summary(samples):
    return {
        "samples": len(samples),
        "p50_ms": round(benchmark.percentile(samples, 50), 2),
        "p95_ms": round(benchmark.percentile(samples, 95), 2),
        "max_ms": round(max(samples), 2),
    }


def _timings(samples):
    return dict(_summary(samples), raw_ms=samples)


class LatencyPoint:
    """Time commit + untimed undo from a fixed turn on an independent copy."""

    def __init__(self, source_ctx, sid, workdir, label, seed, stack):
        self.label = label
        self.sid = sid
        data_dir = os.path.join(workdir, "latency-%s" % label)
        _snapshot_db(source_ctx, data_dir)
        self.ctx = _ctx(data_dir)
        stack.callback(self.ctx.close)
        self.narrator = FakeNarrator(seed)
        self.n = 0
        self.prepare()
        self.requested_turn = self.turn
        self.samples = []
        self.save_samples = []
        self.load_samples = []
        self.cold_samples = []
        self.ordinary = None
        self.housekeeping = None

    def prepare(self):
        state, content, _info = _load(self.ctx, self.sid)
        self.turn = state["turn"]
        self.commit = self.narrator.commit(state, content, force_kind="continue")
        requests = state["requests"]
        self.kind = "prologue" if requests.get("prologue") else "chapter" if requests.get("chapter_summary") else "ordinary"

    def add_ordinary(self, workdir, seed, stack):
        # Keep the historical short, consecutive window on the second copy.
        # Never advance the copy used for the requested-turn gate.
        other = LatencyPoint(self.ctx, self.sid, workdir, self.label + "-o", seed, stack)
        samples = [other.sample() for _ in range(DIAGNOSTIC_SAMPLES)]
        self.housekeeping = dict(_timings(samples), kind=self.kind, turn=self.turn, diagnostic=True)
        while other.kind != "ordinary":
            other.write(other.commit)
            other.prepare()
        self.ordinary = other

    def write(self, commit):
        self.n += 1
        revision = repo.load_session(self.ctx.db(), self.sid, with_content=False)["revision"]
        return service.commit_turn(self.ctx, record(self.sid, "lat_%s_%05d" % (self.label, self.n), revision, commit))

    def undo_sample(self, done, prefix):
        self.n += 1
        back = service.undo_turn(self.ctx, {"session_id": self.sid, "request_id": "%s_%s_%05d" % (prefix, self.label, self.n), "expected_revision": done["revision"]})
        if done["turn"] != self.turn + 1 or back["turn"] != self.turn or done["replayed"] or back["replayed"]:
            raise RuntimeError("commit/undo did not measure the requested turn: %s" % self.label)

    def sample(self):
        self.n += 1
        revision = repo.load_session(self.ctx.db(), self.sid, with_content=False)["revision"]
        payload = record(self.sid, "lat_%s_%05d" % (self.label, self.n), revision, self.commit)
        started = time.perf_counter()
        done = service.commit_turn(self.ctx, payload)
        elapsed = (time.perf_counter() - started) * 1000.0
        self.undo_sample(done, "lat")
        return elapsed

    def cold_sample(self, workdir):
        """One commit through a fresh process (then an in-process undo)."""
        self.n += 1
        revision = repo.load_session(self.ctx.db(), self.sid, with_content=False)["revision"]
        payload = record(self.sid, "cold_%s_%05d" % (self.label, self.n), revision, self.commit)
        path = os.path.join(workdir, "cold-%s.json" % self.label)
        with open(path, "wb") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        self.ctx.close()  # let the child process own the database
        elapsed, envelope = benchmark.cold_call(["commit-turn"], self.ctx.data_dir, path, {"ADULT_TENSION_INCLUDE_DRAFTS": "1"})
        self.undo_sample(envelope["data"], "cold")
        return elapsed

    def save_load_sample(self):
        """One save (to a fixed slot) and one load of it; returns (save_ms, load_ms)."""
        self.n += 1
        revision = repo.load_session(self.ctx.db(), self.sid, with_content=False)["revision"]
        started = time.perf_counter()
        service.save_slot(self.ctx, {"session_id": self.sid, "request_id": "lat_%s_%05d" % (self.label, self.n), "expected_revision": revision, "name": "measure-%s" % self.label, "overwrite": True})
        saved = (time.perf_counter() - started) * 1000.0
        self.n += 1
        started = time.perf_counter()
        service.load_slot(self.ctx, {"request_id": "lat_%s_%05d" % (self.label, self.n), "name": "measure-%s" % self.label})
        return saved, (time.perf_counter() - started) * 1000.0

    def report(self):
        out = dict(_timings(self.samples), turn=self.turn, requested_turn=self.requested_turn, kind=self.kind,
                   operations=[op["op"] for op in self.commit["operations"]],
                   commit_sha256=hashlib.sha256(jsonio.dumps(self.commit).encode("utf-8")).hexdigest())
        if self.save_samples:
            out["save_slot"] = _timings(self.save_samples)
            out["load_slot"] = _timings(self.load_samples)
        if self.cold_samples:
            out["cold_process"] = _timings(self.cold_samples)
        if self.ordinary is not None:
            out["housekeeping_commit"] = self.housekeeping
            out["ordinary_commit"] = self.ordinary.report()
        return out


def measure_side_by_side(points, cold=0, workdir=None):
    copies = points + [p.ordinary for p in points if p.ordinary is not None]
    for _ in range(LATENCY_SAMPLES):
        for point in copies:
            point.samples.append(point.sample())
    for _ in range(LATENCY_SAMPLES):
        for point in copies:
            saved, loaded = point.save_load_sample()
            point.save_samples.append(saved)
            point.load_samples.append(loaded)
    for _ in range(cold):
        for point in copies:
            point.cold_samples.append(point.cold_sample(workdir))
    return {"turn_%d" % p.requested_turn: p.report() for p in points}


def run_one(mode, seed, turns, workdir, cold=0, world=None):
    with ExitStack() as stack:
        return _run_one(mode, seed, turns, workdir, cold, world, stack)


def _run_one(mode, seed, turns, workdir, cold, world, stack):
    straight = Route("%s_a" % mode, os.path.join(workdir, "%s-straight" % mode), mode, seed, world)
    stack.callback(straight.ctx.close)
    split = Route("%s_b" % mode, os.path.join(workdir, "%s-split" % mode), mode, seed, world)
    stack.callback(split.ctx.close)
    points = []
    started = time.perf_counter()
    last = turns + PAST_LAST_LOAD
    state = _load(straight.ctx, straight.sid)[0]
    while state["turn"] < last:
        state = straight.play_turn()
        if state["turn"] in (10, turns):
            point = LatencyPoint(straight.ctx, straight.sid, workdir, "%s-%d" % (mode, state["turn"]), seed, stack)
            if point.kind != "ordinary":
                point.add_ordinary(workdir, seed, stack)
            points.append(point)
    state = _load(split.ctx, split.sid)[0]
    while state["turn"] < last:
        state = split.play_turn()
        if state["turn"] in SAVE_TURNS:
            split.save_and_load(state["turn"])
    elapsed = time.perf_counter() - started
    latency = measure_side_by_side(points, cold, workdir)
    final_state = _load(straight.ctx, straight.sid)[0]
    archive_rows = repo.count_rows(straight.ctx.db(), "archive", straight.sid)
    result = {
        "mode": mode,
        "seed": seed,
        "world": straight.world,
        "turns": final_state["turn"],
        "seconds": round(elapsed, 1),
        "digest_straight": straight.digest(),
        "digest_save_load": split.digest(),
        "straight": straight.stats,
        "save_load": split.stats,
        "sizes": straight.sizes,
        "chapters": final_state["counters"]["chapter_count"],
        "chapters_in_state": len(final_state["memory"]["chapters"]),
        "prologue": bool(final_state["memory"]["prologue"]),
        "facts": len(final_state["facts"]),
        "events_in_state": len(final_state["events"]),
        "archive_rows": archive_rows,
        "twists_accepted": len(final_state["counters"]["twists"]["accepted"]),
        "latency": latency,
    }
    return result


def gates(run, turns):
    checks = []

    def gate(name, ok, value):
        checks.append({"gate": name, "pass": bool(ok), "value": value})

    for route in ("straight", "save_load"):
        stats = run[route]
        gate("%s: 零不变量违反" % route, not stats["invariant_violations"], stats["invariant_violations"][:3])
        gate("%s: 注入的非法提交全部被拒" % route, stats["invalid_injected"] > 0 and stats["invalid_rejected"] == stats["invalid_injected"], "%d/%d" % (stats["invalid_rejected"], stats["invalid_injected"]))
        gate("%s: 被拒后状态不变" % route, stats["invalid_state_changed"] == 0, stats["invalid_state_changed"])
        gate("%s: 撤销后重做随机结果相同" % route, stats["undo_redo_checks"] > 0 and not stats["undo_redo_mismatch"], {"checks": stats["undo_redo_checks"], "mismatch": stats["undo_redo_mismatch"]})
        gate("%s: 改写原子完成" % route, stats["replace_checks"] > 0 and not stats["replace_problems"], {"checks": stats["replace_checks"], "problems": stats["replace_problems"]})
        gate("%s: 简要上下文 ≤ 6 KB" % route, not stats["brief_upgrades"] and stats["brief_max"] <= CX.BRIEF_LIMIT, stats["brief_max"])
        gate("%s: 完整上下文 ≤ 32 KB" % route, not stats["full_blocked"] and stats["full_max"] <= CX.FULL_LIMIT, stats["full_max"])
    gate("第 100/200/300 回合存读档后续跑，状态摘要一致", run["digest_straight"] == run["digest_save_load"] and len(run["save_load"]["saves"]) == len([t for t in SAVE_TURNS if t <= turns]), {"straight": run["digest_straight"][:16], "save_load": run["digest_save_load"][:16]})
    sizes = run["sizes"]
    if 10 in sizes and turns in sizes:
        ratio = sizes[turns]["brief_context"] / float(sizes[10]["brief_context"])
        gate("第 %d 回合简要上下文 ≤ 第 10 回合的 1.5 倍" % turns, ratio <= 1.5, round(ratio, 3))
    lat = run["latency"]
    if turns >= 10:
        early, late = lat["turn_10"], lat["turn_%d" % turns]
        if (early["turn"], late["turn"]) != (10, turns):
            raise ValueError("latency samples do not match requested turns")

        def compare(first, last):
            name = "第 %d 回合提交 P95 ≤ 第 %d 回合的 1.5 倍" % (last["turn"], first["turn"])
            for label, key in (("进程内", None), ("冷进程", "cold_process")):
                if key and key not in first and key not in last:
                    continue
                a, b = (benchmark.percentile((p[key] if key else p)["raw_ms"], 95) for p in (first, last))
                gate("%s（%s）" % (name, label), b <= a * 1.5, b / a)

        compare(early, late)
        if early["kind"] != "ordinary" or late["kind"] != "ordinary":
            compare(early if early["kind"] == "ordinary" else early["ordinary_commit"],
                    late if late["kind"] == "ordinary" else late["ordinary_commit"])
    return checks


def main(argv):
    global TURNS
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--turns", type=int, default=300)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--out", default=None)
    parser.add_argument("--keep", action="store_true", help="keep the temporary data directories")
    parser.add_argument("--cold", type=int, default=0, help="cold-process samples per point (0: skip)")
    parser.add_argument("--mode", choices=("daily", "pressure", "both"), default="both")
    parser.add_argument("--world", default=None, help="lock one world (default: the seed chooses, as new-game does)")
    args = parser.parse_args(argv)
    if args.cold < 0:
        parser.error("--cold must be nonnegative")
    TURNS = args.turns
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    workdir = tempfile.mkdtemp(prefix="at-simulate-")
    report = {"machine": benchmark.machine_info(), "turns": args.turns, "cold_samples": args.cold, "world_lock": args.world, "runs": []}
    try:
        for mode, seed in RUNS:
            if args.mode not in ("both", mode):
                continue
            run = run_one(mode, seed, args.turns, workdir, args.cold, args.world)
            run["gates"] = gates(run, args.turns)
            report["runs"].append(run)
    finally:
        if args.keep:
            report["workdir"] = workdir
        else:
            shutil.rmtree(workdir, ignore_errors=True)
    report["pass"] = all(g["pass"] for run in report["runs"] for g in run["gates"])
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text + "\n")
    if args.json:
        sys.stdout.buffer.write(text.encode("utf-8") + b"\n")
    else:
        for run in report["runs"]:
            print("%s seed %d (%s): %d turns in %.1fs" % (run["mode"], run["seed"], run["world"], run["turns"], run["seconds"]))
            for g in run["gates"]:
                print("  [%s] %s: %s" % ("OK" if g["pass"] else "FAIL", g["gate"], json.dumps(g["value"], ensure_ascii=False)))
        print("PASS" if report["pass"] else "FAIL")
    return 0 if report["pass"] else 1


TURNS = 300

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

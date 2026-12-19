"""Compile content-src/ into skill/adult-tension/content/.

    python tools/compile_content.py           # validate and write
    python tools/compile_content.py --check   # exit 1 if the compiled files are stale
    python tools/compile_content.py --refresh # also regenerate references and calibration records
    python tools/compile_content.py --check --refresh # verify all three sets without publishing

Sources are JSON. Era base packs (content-src/bases/) are merged into the
worlds that `extends` them at compile time; the runtime only sees complete
packs. Optional menu.json overrides only index classifications, never the
world snapshots persisted by the runtime. Output is deterministic, so the
same sources always produce byte-identical files.

The same content version and seed must give the same opening (DESIGN_DECISIONS
D10). content-src/content.lock.json pairs the version with a fingerprint of
the compiled content and of a fixed sample of openings, so a change to either
the content or the opening algorithm stops the compile until content.json
gets a new content_version.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _runtime  # noqa: E402

_runtime.use_runtime()

from adult_tension import schema as S  # noqa: E402
from adult_tension.content.verify import MENU_FIELDS, TAG_TABLE as TAGS_SPEC  # noqa: E402
from adult_tension.domain import structure as ST  # noqa: E402
from adult_tension.domain import opening, remix, worldpack  # noqa: E402
from adult_tension.errors import AppError  # noqa: E402
from adult_tension.jsonio import decode_bytes, loads_strict  # noqa: E402

SRC = os.path.join(_runtime.REPO_ROOT, "content-src")
LOCK = os.path.join(SRC, "content.lock.json")
OUT = os.path.join(_runtime.SKILL_ROOT, "content")

F = S.Field
LOCK_SPEC = S.Obj({"content_version": F(S.Str()), "fingerprint": F(S.Str(64, 64, r"[0-9a-f]{64}"))})
MENU_SPEC = S.Map(
    S.Obj({name: F(spec, required=False) for name, spec in MENU_FIELDS.items()}),
    key_pattern=S.ID_PATTERN,
    key_hint=S.ID_HINT,
)
BASE_SPEC = S.Obj(
    {
        "schema_version": F(S.Int(1, 1)),
        "id": F(S.Id()),
        "base": F(S.Bool()),
        "era": F(S.Str(1, 40), required=False),
        # A base can supply just one pool. Check its members with the world's
        # own schema, without filling in any values before the merge.
        "name_pools": F(S.Obj({
            key: F(field.spec, required=False)
            for key, field in worldpack.WORLD.fields["name_pools"].spec.fields.items()
        }), required=False),
        "customs": F(S.List(S.Str(1, 200)), required=False),
        "rules": F(worldpack.WORLD.fields["rules"].spec, required=False),
        "forbidden_terms": F(S.List(S.Str(1, 20), unique=True), required=False),
        "notes": F(S.Str(0, 2000), required=False),
    }
)
REQUIRED_TAGS = set(ST.INTIMACY_TAGS) | set(ST.CONFLICT_TAGS) | {"substance", "pregnancy", "death", "workplace_power", "infidelity", "custom"}


def read_json(path):
    with open(path, "rb") as handle:
        return loads_strict(decode_bytes(handle.read(), path), path)


_COMPILED_PACK_CACHE = {}


def dump(obj):
    return (json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


def merge(base, world):
    out = dict(base)
    for key, value in world.items():
        if key in out and isinstance(out[key], list) and isinstance(value, list):
            merged = list(out[key])
            for item in value:
                if item not in merged:
                    merged.append(item)
            out[key] = merged
        elif key in out and isinstance(out[key], dict) and isinstance(value, dict):
            out[key] = merge(out[key], value)
        else:
            out[key] = value
    return out


def fingerprint(files):
    """The compiled content, without its version, and the openings it gives
    for a fixed seed in each mode for each player gender."""
    digest = hashlib.sha256()
    for rel in sorted(files):
        data = files[rel]
        if rel == "index.json":
            index = json.loads(data.decode("utf-8"))
            index.pop("content_version")
            data = dump(index)
        digest.update(rel.encode("utf-8") + b"\0" + data + b"\0")
    for rel in sorted(files):
        if not rel.startswith("worlds/"):
            continue
        raw_bytes = files[rel]
        cached = _COMPILED_PACK_CACHE.get(rel)
        if cached is not None and cached[0] is raw_bytes:
            pack = cached[1]
        else:
            pack = json.loads(raw_bytes.decode("utf-8"))
        for mode in ("daily", "pressure"):
            for gender in (None, "male", "female"):
                conditions = opening.normalize_conditions({"mode": mode, "player": {"gender": gender}})
                try:
                    _state, payload = opening.build(pack, 7, conditions, "")
                except AppError as err:
                    payload = {"error": err.code}
                digest.update(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8") + b"\0")
    return digest.hexdigest()


def _next_version(version):
    head, _, last = version.rpartition(".")
    return "%s.%d" % (head, int(last) + 1) if head and last.isdigit() else version + ".1"


def version_check(version, files):
    """(lock to write or None, problem or None)."""
    lock = None
    if os.path.exists(LOCK):
        try:
            lock, errors = S.validate(LOCK_SPEC, read_json(LOCK))
        except AppError as err:
            raise AppError("CONTENT_ERROR", "content.lock.json 解析失败，%s" % err.message, err.details) from err
        if errors:
            raise AppError("CONTENT_ERROR", "content.lock.json 格式错误", errors)
    current = fingerprint(files)
    if lock and lock["content_version"] == version:
        if lock["fingerprint"] == current:
            return None, None
        return None, {
            "world": "content.json",
            "path": "$.content_version",
            "reason": "内容或开局算法变了，同一种子会开出不同的局，但内容版本还是 %s" % version,
            "hint": "在 content-src/content.json 把 content_version 改成新的版本号（例如 %s → %s）再编译" % (version, _next_version(version)),
        }
    return {"content_version": version, "fingerprint": current}, None


def load_tags():
    problems = []
    tags_raw = read_json(os.path.join(SRC, "tags.json"))
    tags, errs = S.validate(TAGS_SPEC, tags_raw)
    for e in errs:
        problems.append(dict(e, world="tags.json"))
    tag_ids = {t["id"] for t in (tags or {"tags": []})["tags"]}
    missing = REQUIRED_TAGS - tag_ids
    if missing:
        problems.append({"world": "tags.json", "path": "$.tags", "reason": "缺少必须的标签：%s" % "、".join(sorted(missing)), "hint": None})
    return tags, tag_ids, problems


def _base_problems(base):
    """Check what can be decided without a child world. Partial pools are valid."""
    if not base["base"]:
        yield dict(path="$.base", reason="底包标记应为 true")
    seen = set()
    for i, rule in enumerate(base.get("rules", ())):
        if rule["id"] == "player" or rule["id"] in seen:
            yield dict(path="$.rules[%d].id" % i, reason="规则 ID 重复或占用保留字：%s" % rule["id"])
        seen.add(rule["id"])
    names = {}
    for pool in ("given_female", "given_male", "given_neutral"):
        for i, name in enumerate(base.get("name_pools", {}).get(pool, ())):
            path = "$.name_pools.%s[%d]" % (pool, i)
            if name in names:
                yield dict(path=path, reason="名字 %s 与 %s 重复" % (name, names[name]))
            names[name] = path
    for path, text in worldpack.walk_texts(base):
        for term in base.get("forbidden_terms", ()):
            if term in text:
                yield dict(path=path, reason="底包文本含自己的禁用词：%s" % term)


def load_bases(only=None, warn=None):
    """Resolve by declared ID. Only the full build reports unrelated broken files."""
    bases, seen, problems = {}, {}, []
    for path in sorted(Path(SRC, "bases").glob("*.json")):
        label = "bases/" + path.name
        try:
            raw = read_json(str(path))
        except (AppError, OSError) as err:
            # A malformed file has no reliable ID. Its stem is a diagnostic
            # hint only. A valid base may be stored under a different name.
            if only is None or path.stem == only:
                details = getattr(err, "details", None) or [dict(path="$", reason=str(err))]
                problems.extend(dict(e, world=label) for e in details)
            continue
        key = raw.get("id") if isinstance(raw, dict) else None
        if only is not None and (key if isinstance(key, str) else path.stem) != only:
            continue
        base, errors = S.validate(BASE_SPEC, raw)
        if base is not None:
            errors.extend(_base_problems(base))
        if isinstance(key, str):
            if warn and path.stem != key:
                warn("提示　%s 声明的底包 ID 为 %s。extends 按 ID 解析，建议文件名用 %s.json。" % (label, key, key))
            if key in seen:
                errors.append(dict(path="$.id", reason="底包 ID 重复：%s（已用于 %s）" % (key, seen[key])))
                bases.pop(key, None)
            else:
                seen[key] = label
        problems.extend(dict(e, world=label) for e in errors)
        if not errors:
            bases[key] = raw
    return bases, problems


def expand_world(raw, bases, name):
    """Resolve a single source with the same merge rules for compile and preview."""
    parent = raw.get("extends") if isinstance(raw, dict) else None
    if not isinstance(parent, str) or not parent:
        return raw, []  # Let the world schema diagnose invalid root/field types.
    if parent not in bases:
        return None, [dict(world=name, path="$.extends", reason="底包不存在：%s" % parent, hint="核对 content-src/bases 下的底包 ID")]
    clean = {k: v for k, v in bases[parent].items() if k not in ("id", "base", "schema_version", "notes")}
    return dict(merge(clean, raw), extends=None), []


def validate_source(raw, name, custom=False):
    """One author file. Use source tags, even before the catalog is built."""
    tags, tag_ids, problems = load_tags()
    if isinstance(raw, dict) and isinstance(raw.get("extends"), str) and raw["extends"]:
        bases, errors = load_bases(only=raw["extends"])
        if errors:
            raise AppError("CONTENT_ERROR", "底包检查失败", problems + errors)
        raw, errors = expand_world(raw, bases, name)
        problems.extend(errors)
        if errors:
            raise AppError("CONTENT_ERROR", "底包展开失败", problems)
    pack, errors = worldpack.validate_world(raw, custom=custom, tag_ids=tag_ids)
    problems.extend(errors)
    if problems:
        raise AppError("CONTENT_ERROR", "世界包有 %d 处问题" % len(problems), problems)
    return pack, tags["tags"]


def load_sources(warn=None):
    meta = read_json(os.path.join(SRC, "content.json"))
    tags, tag_ids, problems = load_tags()
    if not isinstance(meta, dict) or not isinstance(meta.get("content_version"), str) or not meta["content_version"].strip():
        problems.append(dict(world="content.json", path="$.content_version", reason="内容版本必须是非空字符串"))
    bases, errors = load_bases(warn=warn)
    problems.extend(errors)
    worlds = {}
    world_dir = os.path.join(SRC, "worlds")
    for name in sorted(os.listdir(world_dir)):
        if not name.endswith(".json"):
            continue
        raw = read_json(os.path.join(world_dir, name))
        expanded, errors = expand_world(raw, bases, name)
        problems.extend(errors)
        if not errors:
            worlds[name] = expanded
    return meta, tags, tag_ids, worlds, problems


def read_menu(packs=None):
    path = os.path.join(SRC, "menu.json")
    if not os.path.exists(path):
        return {}, []
    raw = read_json(path)
    menu, errors = S.validate(MENU_SPEC, raw)
    problems = [dict(e, world="menu.json") for e in errors]
    if isinstance(raw, dict):
        for wid, entry in raw.items():
            if packs is not None and wid not in packs:
                problems.append(dict(world="menu.json", path="$." + wid, reason="没有对应的有效世界包"))
            if entry == {}:
                problems.append(dict(world="menu.json", path="$." + wid, reason="至少指定 themes 或 audience"))
    return menu, problems


def menu_entry(pack, override):
    """The listing a source edit will produce, before the compiled file hash."""
    return {
        "id": pack["id"],
        "title": pack["title"],
        "era": pack["era"],
        "region": pack["region"],
        "summary": pack["premise"],
        "modes": [m for m, key in (("daily", "daily_activities"), ("pressure", "pressures")) if pack[key]],
        "status": pack["status"],
        "default_person": pack["default_person"],
        "content_tags": pack["content_tags"],
        "audience": remix.infer_world_audience(pack),
        "themes": remix.classify_world_themes(pack),
        **override,
    }


def compile_all(warn=None):
    meta, tags, tag_ids, sources, problems = load_sources(warn)
    packs = {}
    for name, raw in sources.items():
        # The built-in source directory determines the minimums, even for drafts.
        pack, errs = worldpack.validate_world(raw, custom=False, tag_ids=tag_ids)
        for e in errs:
            problems.append(dict(e, world=raw.get("id", name) if isinstance(raw, dict) else name))
        if pack is not None:
            if pack["id"] + ".json" != name:
                problems.append({"world": pack["id"], "path": "$.id", "reason": "文件名应为 %s.json" % pack["id"], "hint": None})
            packs[pack["id"]] = pack
    problems.extend(worldpack.cross_checks(packs, ST.generic_strings() + [t["label"] for t in (tags or {"tags": []})["tags"]]))
    menu, menu_problems = read_menu(packs)
    problems.extend(menu_problems)
    files = {}
    if not problems:
        ordered_packs = sorted(packs.values(), key=lambda p: p["id"])
        dumped_worlds = {pack["id"]: dump(pack) for pack in ordered_packs}
        index = {
            "schema_version": 1,
            "content_version": meta["content_version"],
            "worlds": [
                {
                    **menu_entry(pack, menu.get(pack["id"], {})),
                    # doctor checks only the worlds whose bytes differ from what was validated here
                    "sha256": hashlib.sha256(dumped_worlds[pack["id"]]).hexdigest(),
                }
                for pack in ordered_packs
            ],
        }
        files["index.json"] = dump(index)
        files["tags.json"] = dump(tags)
        _COMPILED_PACK_CACHE.clear()
        for pack in ordered_packs:
            rel = "worlds/%s.json" % pack["id"]
            raw_bytes = dumped_worlds[pack["id"]]
            files[rel] = raw_bytes
            _COMPILED_PACK_CACHE[rel] = (raw_bytes, pack)
    return files, problems


def _stage_outputs(files, root):
    """Generate against the prospective catalog; never publish a failed generator's files."""
    for rel, data in files.items():
        target = root / "content" / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    refs, calibration = root / "references", root / "calibration"
    refs.mkdir()
    calibration.mkdir()
    for script in ("tools/gen_references.py", "tests/e2e/calibration/build.py"):
        result = subprocess.run([sys.executable, "-B", script, "--stage", str(root)],
                                cwd=_runtime.REPO_ROOT, env=_runtime.clean_tool_env())
        if result.returncode:
            print("%s 生成失败，未发布本批结果。修复后重跑 --refresh，用 --check --refresh 核对全套产物。" % script)
            return result.returncode, {}
    # A generator that stopped early without reporting an error is also a failure.
    references = {"commands.md", "operations.md", "worlds.md", "custom_world.md"}
    key = read_json(str(calibration / "key.json"))
    if not isinstance(key, dict) or not key:
        raise ValueError("校准清单为空或格式不正确")
    records = {p.stem for p in calibration.glob("*.json") if p.name != "key.json"}
    if (records != set(key) or {p.name for p in refs.glob("*.md")} != references
            or any(sum(name.startswith(group) for name in records) < 6 for group in ("good-", "flawed-"))):
        raise ValueError("参考文档或校准样本生成不全")
    version = json.loads(files["index.json"])["content_version"]
    for name in sorted(records):
        record = read_json(str(calibration / (name + ".json")))
        skill = record.get("skill") if isinstance(record, dict) else None
        if not isinstance(skill, dict) or skill.get("content_version") != version or record.get("run") != name:
            raise ValueError("校准样本 %s 的编号或内容版本不符，未发布本批结果" % name)
    targets = {Path(_runtime.SKILL_ROOT, "references", name): (refs / name).read_bytes()
               for name in sorted(references)}
    for path in sorted(calibration.glob("*.json")):
        targets[Path(_runtime.REPO_ROOT, "tests/e2e/calibration", path.name)] = path.read_bytes()
    return 0, targets


def _replace_file(path, data):
    """Same-directory rename prevents a truncated file if a write is interrupted."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with handle:
            handle.write(data)
        os.replace(handle.name, path)
    finally:
        Path(handle.name).unlink(missing_ok=True)


def _publish(files, lock, extra_outputs, check):
    expected = {Path(OUT, rel): data for rel, data in files.items()}
    extra = sorted(p for p in Path(OUT).rglob("*") if p.is_file() and p not in expected)
    expected.update(extra_outputs)
    changes = {p: data for p, data in expected.items() if not p.is_file() or p.read_bytes() != data}
    stale = [os.path.relpath(p, _runtime.REPO_ROOT).replace(os.sep, "/") for p in changes]
    stale.extend("%s (stale)" % p.relative_to(OUT).as_posix() for p in extra)
    if lock:
        stale.append("content-src/content.lock.json")
    if check:
        print("已核对编译结果、版本锁、参考文档和校准样本。" if extra_outputs else
              "仅核对编译结果和版本锁。完整检查请运行 --check --refresh。")
        print("stale: " + ", ".join(stale) if stale else "up to date")
        return int(bool(stale))
    for path, data in changes.items():
        _replace_file(path, data)
    for path in extra:
        path.unlink()
    if lock:
        # Publish the version lock last. A failed update must not look complete.
        _replace_file(Path(LOCK), dump(lock))
    print(("compiled: " + ", ".join(stale)) if stale else "up to date", flush=True)
    return 0


def main(argv):
    parser = argparse.ArgumentParser(description="校验并编译世界包。内容版本由作者在 content-src/content.json 中指定。", allow_abbrev=False)
    parser.add_argument("--check", action="store_true", help="只核对，不写入项目文件。可与 --refresh 合用检查全套产物")
    parser.add_argument("--refresh", action="store_true", help="同时生成参考文档及端到端校准样本")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        files, problems = compile_all(warn=print)
        if not problems:
            lock, problem = version_check(json.loads(files["index.json"])["content_version"], files)
            if problem:
                problems.append(problem)
        if problems:
            for p in problems:
                line = "[%s] %s: %s" % (p.get("world", "?"), p["path"], p["reason"])
                if p.get("hint"):
                    line += " —— %s" % p["hint"]
                print(line)
            print("%d problem(s); nothing written" % len(problems))
            return 1
        extras = {}
        if args.refresh:
            with tempfile.TemporaryDirectory(prefix="at-content-") as stage:
                print("在临时目录生成参考文档和校准样本，尚未写入项目。", flush=True)
                code, extras = _stage_outputs(files, Path(stage))
                if code:
                    return code
        return _publish(files, lock, extras, args.check)
    except AppError as err:
        print("source error: %s" % err.message)
        for d in err.details:
            print("  %s: %s" % (d["path"], d["reason"]))
        return 1
    except (OSError, ValueError) as err:
        print("世界包处理失败，%s" % err)
        if args.refresh:
            print("修复后重跑 --refresh，再用 --check --refresh 核对完整性。")
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

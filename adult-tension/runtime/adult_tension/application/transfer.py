"""Export and import of a whole game (RUNTIME_PROTOCOL 9.4, DATA_CONTRACTS 9).

An export file is the exchange format: the complete state (facts included),
the content snapshot and the archive, with a sha256 over everything else so
that truncation and damage are found on import. It is data validation for
an exchange file, not a governance lock (DESIGN_DECISIONS D9).

Import validates everything before anything is written: the format, the
version (newer -> UNSUPPORTED_VERSION), the checksum, then the state, the
content snapshot and the archive in full. An older export is copied to
backups/ and upgraded in memory.
"""

import base64
import hashlib
import os
import re
import time
import zlib

from .. import RNG_VERSION, SAVE_FORMAT, SKILL_VERSION, STATE_SCHEMA_VERSION, paths
from ..domain import state_check, worldpack
from ..domain.upgrade import upgrade
from ..errors import CONTENT_ERROR, INVALID_INPUT, UNSUPPORTED_VERSION, AppError, detail, fail
from ..jsonio import canonical, copy as json_copy, decode_bytes, dumps, loads_strict
from ..persistence.repo import MILESTONE_KEEP

MAX_IMPORT_BYTES = 32 * 1024 * 1024
# Allow every retained snapshot to reach the individual import limit.
# Older archives with more, smaller snapshots also fit the same budget.
MAX_ARCHIVE_BYTES = MILESTONE_KEEP * MAX_IMPORT_BYTES
DOC_KEYS = ("format", "schema_version", "content_version", "rng_version", "skill_version", "exported_at", "source", "session", "checksum")
SESSION_KEYS = ("state", "content", "archive")
CONTENT_KEYS = ("world", "tags", "content_version")


def checksum(doc):
    body = {k: v for k, v in doc.items() if k != "checksum"}
    return "sha256:" + hashlib.sha256(canonical(body).encode("utf-8")).hexdigest()


def build(state, content, archive, source, exported_at):
    """The export document for a complete state (facts as a dict)."""
    doc = {
        "format": SAVE_FORMAT,
        "schema_version": STATE_SCHEMA_VERSION,
        "content_version": content["content_version"],
        "rng_version": state["rng_version"],
        "skill_version": SKILL_VERSION,
        "exported_at": exported_at,
        "source": source,
        "session": {"state": state, "content": content, "archive": archive},
    }
    doc["checksum"] = checksum(doc)
    return doc


# ---------------------------------------------------------------------------
# where an export goes


def _safe_stem(text):
    cleaned = "".join(
        "-" if (ord(ch) < 32 or 127 <= ord(ch) <= 159) else ch
        for ch in (text or "")
        if ch not in "\u200b\u200c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2060\u2066\u2067\u2068\u2069\ufeff"
    )
    stem = re.sub(r'[\\/:*?"<>|\s]+', "-", cleaned).strip("-.")
    if stem.split(".")[0].lower() in paths.RESERVED_NAMES:
        stem = stem.replace(".", "-")
    stem = stem[:40].rstrip("-.")
    if not stem or stem.split(".")[0].lower() in paths.RESERVED_NAMES:
        stem = ("export-" + stem).rstrip("-.")[:40] if stem else "export"
    return stem


def export_target(ctx, path, stem, overwrite, ext=".json"):
    """exports/<stem>-<time><ext> by default; a path the user gave must be an
    absolute <ext> path outside the Skill, with no '..' in it."""
    if path is None:
        directory = os.path.join(ctx.data_dir, "exports")
        try:
            os.makedirs(directory, exist_ok=True)
        except OSError as exc:
            raise ctx.data_dir_error("无法创建导出目录", "检查数据目录权限和磁盘空间") from exc
        base = os.path.join(directory, "%s-%s" % (_safe_stem(stem), time.strftime("%Y%m%d-%H%M%S")))
        return base + ext
    problems = []
    if any(ord(ch) < 32 or 127 <= ord(ch) <= 159 for ch in path):
        problems.append(detail("$.path", "导出路径不能含控制字符", "去掉不可见控制字符后重试", INVALID_INPUT))
    parts = re.split(r"[\\/]+", path)
    if ".." in parts:
        problems.append(detail("$.path", "路径里不能有 ..", "给出完整的绝对路径", INVALID_INPUT))
    if not os.path.isabs(path) or (os.name == "nt" and not os.path.splitdrive(path)[0]):
        problems.append(detail("$.path", "导出路径必须是绝对路径", "例如 D:\\备份\\港口%s；不给路径时写到数据目录的 exports/" % ext, INVALID_INPUT))
    if not path.lower().endswith(ext.lower()):
        problems.append(detail("$.path", "导出文件要以 %s 结尾" % ext, None, INVALID_INPUT))
    tail_parts = re.split(r"[\\/]+", os.path.splitdrive(path)[1])
    bad_seg = next((seg for seg in tail_parts if seg and seg.split(".")[0].lower() in paths.RESERVED_NAMES), None)
    if bad_seg is not None:
        problems.append(detail("$.path", "导出路径含有系统保留名：%s" % bad_seg, "换一个文件名或目录名", INVALID_INPUT))
    if problems:
        fail(problems)
    target = os.path.normpath(path)
    if paths.is_inside(target, ctx.skill_root):
        fail([detail("$.path", "不能导出到 Skill 目录里", "升级会替换 Skill 目录，文件会丢失", INVALID_INPUT)])
    if not os.path.isdir(os.path.dirname(target)):
        fail([detail("$.path", "目录不存在：%s" % os.path.dirname(target), "先建好目录，或不给路径（写到数据目录的 exports/）", INVALID_INPUT)])
    if os.path.isdir(target):
        fail([detail("$.path", "这是一个目录", None, INVALID_INPUT)])
    if os.path.exists(target) and not overwrite:
        fail([detail("$.path", "文件已存在：%s" % target, "问玩家是否覆盖；确认后带 overwrite: true", INVALID_INPUT)])
    return target


def _publish(target, data, *, overwrite=False, numbered=False):
    """Sync a private sibling, then atomically claim the final name.

    A pathname checked before the write may already belong to another
    exporter by the time the data reaches disk.
    """
    temp = os.path.join(os.path.dirname(target), ".tmp-" + os.urandom(12).hex())
    handle = open(temp, "xb", opener=lambda path, flags: os.open(path, flags, 0o600))
    remove_temp = True
    try:
        with handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if overwrite and not numbered:
            os.replace(temp, target)
            remove_temp = False
            return target
        published = paths.claim_file(temp, target, numbered=numbered)
        remove_temp = os.name != "nt"
        return published
    finally:
        if remove_temp:
            try:
                os.remove(temp)
            except FileNotFoundError:
                pass


def write_bytes(target, data, *, overwrite=False, numbered=False):
    try:
        return _publish(target, data, overwrite=overwrite, numbered=numbered), len(data)
    except FileExistsError:
        fail([detail("$.path", "文件已存在：%s" % target, "问玩家是否覆盖；确认后带 overwrite: true", INVALID_INPUT)])
    except OSError as exc:
        fail([detail("$.path", "无法写入导出文件：%s（%s）" % (target, exc.strerror or exc), "确认目录可写、磁盘空间充足且文件未被占用", INVALID_INPUT)])


def write_file(target, doc, *, overwrite=False, numbered=False):
    data = dumps(doc).encode("utf-8")
    if len(data) > MAX_IMPORT_BYTES:
        # An inspection copy may be the only way to read a very large
        # legacy record. It must never displace a recoverable backup.
        if overwrite and not numbered and os.path.lexists(target):
            fail([detail("$.path", "导出文件超过当前版本的导入上限，已保留原文件",
                         "用 save-slot 保存完整进度。如需查验原文，请导出到新文件。", INVALID_INPUT)])
        overwrite = False  # Also protect a file created after the check.
    return write_bytes(target, data, overwrite=overwrite, numbered=numbered)


# ---------------------------------------------------------------------------
# import


def read_source(payload):
    """(document, original bytes or None) from `path` or inline `data`."""
    limit_mb = MAX_IMPORT_BYTES // 1024 // 1024
    if payload["path"] is not None:
        path = payload["path"]
        if not os.path.isfile(path):
            fail([detail("$.path", "文件不存在：%s" % path, "确认路径；或让玩家直接粘贴导出的 JSON", INVALID_INPUT)])
        try:
            if os.path.getsize(path) > MAX_IMPORT_BYTES:
                fail([detail("$.path", "文件太大（上限 %d MB）" % limit_mb, None, INVALID_INPUT)])
            with open(path, "rb") as handle:
                raw = handle.read(MAX_IMPORT_BYTES + 1)
            if len(raw) > MAX_IMPORT_BYTES:
                fail([detail("$.path", "文件太大（上限 %d MB）" % limit_mb, None, INVALID_INPUT)])
        except OSError as exc:
            fail([detail("$.path", "无法读取导入文件：%s（%s）" % (path, exc.strerror or exc), "确认文件可读；或让玩家直接粘贴导出的 JSON", INVALID_INPUT)])
        try:
            return loads_strict(decode_bytes(raw, "导入文件"), "导入文件"), raw
        except AppError as err:
            fail([dict(d, hint=d.get("hint") or "文件不完整或已损坏：请重新导出") for d in err.details] or [detail("$", err.message, "文件不完整或已损坏", INVALID_INPUT)])
    inline = payload["data"]
    if len(dumps(inline).encode("utf-8")) > MAX_IMPORT_BYTES:
        fail([detail("$.data", "导入内容太大（上限 %d MB）" % limit_mb, None, INVALID_INPUT)])
    return inline, None


def _keys(obj, expected, path, problems):
    if not isinstance(obj, dict):
        problems.append(detail(path, "应为对象", None, INVALID_INPUT))
        return False
    ok = True
    for key in expected:
        if key not in obj:
            problems.append(detail("%s.%s" % (path, key), "缺少字段", None, INVALID_INPUT))
            ok = False
    for key in obj:
        if key not in expected:
            problems.append(detail("%s.%s" % (path, key), "未知字段", None, INVALID_INPUT))
            ok = False
    return ok


def check(doc):
    """Validate an export document. Returns (state, content, archive, upgraded)
    or raises AppError with every problem found."""
    problems = []
    if not _keys(doc, DOC_KEYS, "$", problems):
        fail(problems, "导入文件缺少必要的部分或带了未知字段")
    if doc["format"] != SAVE_FORMAT:
        fail([detail("$.format", "不是 Adult Tension 的导出文件", None, INVALID_INPUT)])
    version = doc["schema_version"]
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        fail([detail("$.schema_version", "版本号非法", None, INVALID_INPUT)])
    if version > STATE_SCHEMA_VERSION:
        raise AppError(
            UNSUPPORTED_VERSION,
            "这个导出文件来自更新版本的 Skill（格式 %d > %d）" % (version, STATE_SCHEMA_VERSION),
            [detail("$.schema_version", "格式 %d 比当前支持的 %d 新" % (version, STATE_SCHEMA_VERSION), "升级 Skill 后再导入；没有写入任何数据", UNSUPPORTED_VERSION)],
        )
    rng_version = doc["rng_version"]
    if type(rng_version) is not int or rng_version != RNG_VERSION:
        raise AppError(
            UNSUPPORTED_VERSION,
            "随机算法版本不同（%s，本版本 %d），导入后无法复现同样的结果" % (rng_version, RNG_VERSION),
            [detail("$.rng_version", "随机算法版本不受支持", "用相同版本的 Skill 导入", UNSUPPORTED_VERSION)],
        )
    if doc["checksum"] != checksum(doc):
        fail([detail("$.checksum", "校验值不符：文件被改动过或已损坏", "请重新导出；没有写入任何数据", INVALID_INPUT)])
    session = doc["session"]
    if not _keys(session, SESSION_KEYS, "$.session", problems):
        fail(problems)
    state, content, archive = session["state"], session["content"], session["archive"]
    if not _keys(content, CONTENT_KEYS, "$.session.content", problems):
        fail(problems)
    upgraded = False
    sv = state.get("schema_version") if isinstance(state, dict) else None
    if type(sv) is int and 1 <= sv <= STATE_SCHEMA_VERSION and sv != version:
        problems.append(detail("$.session.state.schema_version", "局面与导出文件的格式版本不一致", "请从原存档重新导出", INVALID_INPUT))
    if isinstance(sv, int) and not isinstance(sv, bool) and 1 <= sv < STATE_SCHEMA_VERSION:
        state = json_copy(state)
        upgrade(state)
        upgraded = True
    elif isinstance(state, dict):
        state = dict(state)
    world = content["world"] if isinstance(content["world"], dict) else None
    if not isinstance(content["content_version"], str) or content["content_version"] != doc["content_version"]:
        problems.append(detail("$.session.content.content_version", "与导出文件的内容版本不一致", None, INVALID_INPUT))
    tags = content["tags"]
    if not isinstance(tags, list) or not all(isinstance(t, dict) and isinstance(t.get("id"), str) for t in tags):
        problems.append(detail("$.session.content.tags", "标签表格式不对", None, CONTENT_ERROR))
        tag_ids = None
    else:
        tag_ids = [t["id"] for t in tags]
    pack = None
    if world is None:
        problems.append(detail("$.session.content.world", "缺少世界包", None, CONTENT_ERROR))
    else:
        pack, world_problems = worldpack.validate_world(world, custom=world.get("custom"), tag_ids=tag_ids)
        problems.extend(_prefix(world_problems, "$.session.content.world"))
    # Reference checks must never index an unvalidated location list.
    problems.extend(_prefix(_check_snapshot(state, pack, content["content_version"], tag_ids), "$.session.state"))
    current = state if isinstance(state, dict) else {}
    problems.extend(_prefix(_check_archive(archive, pack, content["content_version"], current, tag_ids), "$.session"))
    if problems:
        fail(problems, "导入文件有 %d 处问题，没有写入任何数据" % len(problems) if len(problems) > 1 else None)
    return state, content, archive, upgraded


def _check_snapshot(state, world, content_version, tag_ids):
    if isinstance(state, dict) and type(state.get("schema_version")) is int and state["schema_version"] > STATE_SCHEMA_VERSION:
        return [detail("$.schema_version", "局面来自更新版本的 Skill", "升级 Skill 后再导入", UNSUPPORTED_VERSION)]
    problems = state_check.check_state(state, world, tag_ids)
    if isinstance(state, dict):
        if type(state.get("rng_version")) is int and state["rng_version"] != RNG_VERSION:
            problems.append(detail("$.rng_version", "局面的随机算法版本不受支持", None, UNSUPPORTED_VERSION))
        if state.get("content_version") != content_version:
            problems.append(detail("$.content_version", "与内容快照的版本不一致", None, INVALID_INPUT))
        if world is not None and state.get("world_id") != world["id"]:
            problems.append(detail("$.world_id", "与内容快照的世界不一致", None, INVALID_INPUT))
    return problems


def _check_archive(archive, world, content_version, current, tag_ids):
    """Validate each playable branch before the import transaction starts."""
    problems = state_check.check_archive(archive, current.get("turn"))
    if not isinstance(archive, list):
        return problems
    remaining = MAX_ARCHIVE_BYTES
    for i, item in enumerate(archive):
        if not isinstance(item, dict) or item.get("kind") != "milestone":
            continue
        payload = item.get("payload")
        if not isinstance(payload, dict) or not isinstance(payload.get("state_zlib"), str):
            continue  # already reported by check_archive
        path = "$.archive[%d].payload.state_zlib" % i
        if remaining <= 0:
            problems.append(detail(path, "命运锚点解压总量超过导入上限", "请重新导出", INVALID_INPUT))
            continue
        try:
            inflater = zlib.decompressobj()
            raw = inflater.decompress(base64.b64decode(payload["state_zlib"], validate=True), min(MAX_IMPORT_BYTES, remaining) + 1)
            remaining -= len(raw)
            if remaining < 0:
                problems.append(detail(path, "命运锚点解压总量超过导入上限", "请重新导出", INVALID_INPUT))
                continue
            if len(raw) > MAX_IMPORT_BYTES or not inflater.eof or inflater.unused_data:
                raise ValueError("invalid snapshot length")
            state = loads_strict(raw.decode("utf-8"), "导入文件")
            if isinstance(state, dict) and type(state.get("schema_version")) is int and 1 <= state["schema_version"] < STATE_SCHEMA_VERSION:
                upgrade(state)
        except (ValueError, zlib.error):
            problems.append(detail(path, "命运锚点快照损坏、不完整或超过导入上限", "请重新导出", INVALID_INPUT))
            continue
        except AppError as err:
            problems.extend(_prefix(err.details, path))
            continue
        problems.extend(_prefix(_check_snapshot(state, world, content_version, tag_ids), path))
        if isinstance(state, dict) and state.get("turn") != item.get("turn"):
            problems.append(detail(path + ".turn", "快照与归档回合不一致", None, INVALID_INPUT))
        # Loads and forks change the session ID. A pressure arc can end in
        # daily mode. The seed, unlike either of those, belongs to the opening.
        if isinstance(state, dict) and state.get("seed") != current.get("seed"):
            problems.append(detail(path + ".seed", "命运锚点与当前存档的开局种子不一致", None, INVALID_INPUT))
    return problems


def _prefix(problems, prefix):
    out = []
    for problem in problems:
        path = problem.get("path") or "$"
        out.append(dict(problem, path=prefix + path[1:] if path.startswith("$") else "%s %s" % (prefix, path)))
    return out


def backup_import(ctx, doc, raw):
    """Keep the original of an older export before it is upgraded."""
    directory = os.path.join(ctx.data_dir, "backups")
    base = os.path.join(directory, "import-format%s-%s" % (doc["schema_version"], time.strftime("%Y%m%dT%H%M%S")))
    data = raw if raw is not None else dumps(doc).encode("utf-8")
    try:
        os.makedirs(directory, exist_ok=True)
        return _publish(base + ".json", data, numbered=True)
    except OSError as exc:
        raise ctx.data_dir_error("无法安全备份旧版存档，已停止导入", "检查备份目录权限和磁盘空间，保留原请求重试") from exc

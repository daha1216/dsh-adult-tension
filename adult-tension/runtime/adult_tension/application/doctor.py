"""`doctor`: first-run initialisation plus a full environment diagnosis.

Idempotent. After a successful run the data directory holds a version marker;
the next doctor for the same Skill version, Skill root, Python and content
files takes a fast path with lightweight checks only.
"""

import json
import os
import platform
import sys

from .. import DB_SCHEMA_VERSION, MIN_PYTHON, MIN_SQLITE, SKILL_VERSION, paths
from ..errors import (
    CONTENT_ERROR,
    DATA_DIR_UNAVAILABLE,
    INTERNAL_ERROR,
    MIGRATION_FAILED,
    RUNTIME_UNSUPPORTED,
    STORAGE_BUSY,
    AppError,
    detail,
)

REQUIRED_SKILL_FILES = ("SKILL.md", "scripts/adult_tension.py", "references", "content/index.json")
_SOURCE_LABELS = {"arg": "命令行指定", "env": "环境变量", "default": "默认目录"}

# The failure that matters most decides the envelope's error code.
FAIL_ORDER = ("python", "sqlite", "data_dir", "migrations", "skill_files", "content")


def _check(check_id, status, message, hint=None, code=None, details=None):
    item = {"id": check_id, "status": status, "message": message, "hint": hint}
    if code:
        item["code"] = code
    if details:
        item["details"] = details
    return item


def _python_check():
    version = platform.python_version()
    need = "%d.%d" % MIN_PYTHON
    if tuple(sys.version_info[:2]) < MIN_PYTHON:
        return _check("python", "fail", "Python %s 低于 %s" % (version, need), "换用 Python %s+" % need, RUNTIME_UNSUPPORTED)
    return _check("python", "ok", "Python %s（%s）" % (version, sys.executable))


def _skill_files_check(skill_root):
    missing = [rel for rel in REQUIRED_SKILL_FILES if not os.path.exists(os.path.join(skill_root, rel))]
    if missing:
        return _check(
            "skill_files",
            "fail",
            "Skill 目录不完整，缺少：%s" % "、".join(missing),
            "重新安装完整的 Skill 目录",
            CONTENT_ERROR,
            [detail(rel, "缺失", "重新安装完整的 Skill 目录") for rel in missing],
        )
    return _check("skill_files", "ok", "Skill 根目录：%s" % skill_root)


def _sqlite_check():
    try:
        import sqlite3
    except ImportError as exc:
        return _check("sqlite", "fail", "Python 缺少 sqlite3 模块：%s" % exc, "换用带 sqlite3 的 Python %d.%d+" % MIN_PYTHON, RUNTIME_UNSUPPORTED)
    if tuple(sqlite3.sqlite_version_info) < MIN_SQLITE:
        return _check(
            "sqlite",
            "fail",
            "SQLite %s 低于 %s" % (sqlite3.sqlite_version, ".".join(map(str, MIN_SQLITE))),
            "换用自带较新 SQLite 的 Python",
            RUNTIME_UNSUPPORTED,
        )
    return _check("sqlite", "ok", "SQLite %s" % sqlite3.sqlite_version)


def _content_check(ctx):
    from ..content.verify import verify_installed

    problems, summary = verify_installed(ctx.content())
    if problems:
        return _check(
            "content",
            "fail",
            "世界文件校验失败（%d 处）" % len(problems),
            "重新安装 Skill 目录；进行中的游玩进度各自独立保存，不受影响，仍可继续游玩",
            CONTENT_ERROR,
            problems,
        )
    # what new-game offers: the released worlds, or every world under the development switch
    openable = summary["worlds"] if ctx.drafts_switch() else summary["released_worlds"]
    if openable == 0:
        return _check("content", "warn", "内容版本 %s，还没有可开局的世界" % summary["content_version"], "重新安装完整的 Skill 目录")
    return _check(
        "content",
        "ok",
        "内容版本 %s，%d 个世界可开局" % (summary["content_version"], openable),
    )


def _read_marker(data_dir):
    try:
        with open(paths.marker_path(data_dir), "rb") as handle:
            data = json.loads(handle.read().decode("utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _write_marker(data_dir, marker):
    import tempfile

    target = paths.marker_path(data_dir)
    fd, temp = tempfile.mkstemp(prefix="version.json.tmp-", dir=data_dir)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(json.dumps(marker, ensure_ascii=False, sort_keys=True).encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, target)
    except OSError:
        try:
            os.remove(temp)
        except FileNotFoundError:
            pass
        raise


def _expected_marker(ctx):
    return {
        "skill_version": SKILL_VERSION,
        "db_schema_version": DB_SCHEMA_VERSION,
        "skill_root": ctx.skill_root,
        "python": "%d.%d" % tuple(sys.version_info[:2]),
        "content_stamp": ctx.content().stamp(),
        "content_check_version": 2,  # Older cached checks did not validate menu fields.
        # the content check counts unreleased worlds only under the switch
        "drafts_switch": ctx.drafts_switch(),
    }


def run(ctx, payload):
    checks = [_python_check()]
    data_dir_error = None
    fast_path = False
    content_version = None
    try:
        content_version = ctx.content().index().get("content_version")
    except AppError:
        pass

    try:
        ctx.prepare_data_dir()
        source_label = _SOURCE_LABELS.get(ctx.data_dir_source, ctx.data_dir_source)
        checks.append(_check("data_dir", "ok", "数据目录可写：%s（来源：%s）" % (ctx.data_dir, source_label)))
        expected = _expected_marker(ctx)
        marker = _read_marker(ctx.data_dir)
        if not isinstance(marker, dict) or any(marker.get(k) != v for k, v in expected.items()):
            marker = None
        fast_path = _installation_checks(ctx, checks, marker)
    except AppError as err:
        if err.code != DATA_DIR_UNAVAILABLE:
            raise
        data_dir_error = err

    if not data_dir_error and not fast_path and not any(c["status"] == "fail" for c in checks):
        marker = _expected_marker(ctx)
        content = next(c for c in checks if c["id"] == "content")
        marker["content_check"] = {"status": content["status"], "message": content["message"], "hint": content["hint"]}
        try:
            _write_marker(ctx.data_dir, marker)
        except OSError:
            data_dir_error = ctx.data_dir_error("无法写入诊断标记", "检查数据目录和 version.json 的权限及磁盘空间")

    if data_dir_error is not None:
        err = data_dir_error
        issue = _check("data_dir", "fail", err.message, err.extra["suggestions"][0], DATA_DIR_UNAVAILABLE, err.details)
        checks = [checks[0], issue, _sqlite_check(), _skill_files_check(ctx.skill_root)]
    failed = [c for c in checks if c["status"] == "fail"]

    result = {
        "status": "fail" if failed else ("warn" if any(c["status"] == "warn" for c in checks) else "ok"),
        "fast_path": fast_path,
        "skill_version": SKILL_VERSION,
        "content_version": content_version,
        "python_exe": os.path.abspath(sys.executable) if sys.executable else "",
        "skill_root": ctx.skill_root,
        "data_dir": ctx.data_dir,
        "data_dir_source": ctx.data_dir_source,
        "input_dir": paths.inputs_dir(ctx.data_dir),
        "checks": checks,
    }
    if failed:
        failed.sort(key=lambda c: FAIL_ORDER.index(c["id"]) if c["id"] in FAIL_ORDER else len(FAIL_ORDER))
        first = failed[0]
        details = []
        for check in failed:
            details.extend(check.get("details") or [detail("$.checks.%s" % check["id"], check["message"], check["hint"])])
        extra = data_dir_error.extra if data_dir_error else {}
        if first.get("code") == MIGRATION_FAILED:
            extra = {key: first[key] for key in ("backup", "restored") if key in first}
        raise AppError(first.get("code", INTERNAL_ERROR), first["message"], details, doctor=result, **extra)
    # A split-message host may hide everything sent before a tool call.
    # Give this once at start-up, outside the story and all saved receipts.
    for check in checks:
        if check["id"] == "skill_files" and not check["hint"]:
            check["hint"] = (
                "分消息的宿主：只在最终答复（final_answer）发完整正文和一个页脚。"
                "普通回合先写好正文。合并记录前，逐回合把最后的交锋或未完动作写进 open_action，"
                "关键末句原样放在 quotes 最后。成功后发出本回合，写到已记录的停点就收住，不再补新对白或动作。"
                "过程消息不放剧情、页脚或操作说明。纯存档只回执。"
            )
    return result


def _cached_checks(ctx, checks, marker):
    """Reuse content checks only after the database has opened successfully."""
    raw_content = marker.get("content_check")
    if raw_content is not None and not isinstance(raw_content, dict):
        return False
    content = raw_content or {}
    checks.append(_check("migrations", "ok", "存档格式第 %d 版（快速检查）" % DB_SCHEMA_VERSION))
    checks.append(_check("skill_files", "ok", "Skill 根目录：%s（快速检查）" % ctx.skill_root))
    checks.append(_check("content", content.get("status", "ok"), "%s（快速检查：世界文件可正常读取，未变化）" % content.get("message", "世界文件可正常读取"), content.get("hint")))
    return True


def _installation_checks(ctx, checks, marker):
    """Open once. A migration failure must not trigger a second attempt."""
    sqlite_check = _sqlite_check()
    checks.append(sqlite_check)
    if sqlite_check["status"] == "ok":
        try:
            conn = ctx.db()
            report = ctx.schema_report or {}
            if marker is not None and not report.get("migrated"):
                conn.execute("SELECT 1").fetchone()
                if _cached_checks(ctx, checks, marker):
                    return True
            if report.get("migrated"):
                message = "存档格式已从第 %d 版升级到第 %d 版" % (report["from"], report["to"])
                if report.get("backup"):
                    message += "（升级前备份：%s）" % report["backup"]
            else:
                message = "存档格式第 %d 版，无需升级" % DB_SCHEMA_VERSION
            checks.append(_check("migrations", "ok", message))
        except AppError as err:
            if err.code == DATA_DIR_UNAVAILABLE:
                raise
            if err.code == STORAGE_BUSY:
                busy_hint = "另一个窗口或进程正在读写存档库，请稍后再试"
                details = [dict(d, hint=busy_hint) for d in err.details]
                checks.append(_check("migrations", "fail", err.message, busy_hint, err.code, details))
            else:
                failure = _check("migrations", "fail", err.message, err.details[0]["hint"] if err.details else None, err.code, err.details)
                if err.code == MIGRATION_FAILED:
                    failure.update(err.extra)
                checks.append(failure)
    checks.append(_skill_files_check(ctx.skill_root))
    try:
        checks.append(_content_check(ctx))
    except AppError as err:
        checks.append(_check("content", "fail", err.message, "重新安装 Skill 目录", CONTENT_ERROR, err.details))
    return False

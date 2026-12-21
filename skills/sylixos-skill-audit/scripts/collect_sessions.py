#!/usr/bin/env python3
import argparse
import json
import re
import sys
import time
from collections import Counter
from pathlib import Path

DEFAULT_BOARD_IPS = (
    "10.12.8.189",
    "192.168.5.102",
    "100.92.171.112",
    "10.12.1.166",
    "10.12.8.186",
    "10.12.8.187",
    "10.12.8.188",
)

SYDB_SUBCMD_RE = re.compile(
    r"sydb\.py[^\n;|&]*?\s+"
    r"(?:--(?:board|port|token|arch|workspace)\s+\S+\s+|--(?:direct|json)\s+)*"
    r"([a-z][a-z0-9_-]*)"
)
EXEC_TIMEOUT_RE = re.compile(r"\bexec\b[^\n;|&]*--timeout\s+(\d+)")
SYDB_ERROR_RE = re.compile(r"(?:SydbError:\s*|sydb error\s+\d+:)")
ZOMBIE_RE = re.compile(r"(?m)^\s*\S+\s+boardd\s+Z\s+\d+\s+")
RAW_TELNET_RE = re.compile(r"\btelnet\s+\d{1,3}(?:\.\d{1,3}){3}")
IP_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
MANUAL_RM_SYDB_RE = re.compile(r"\brm\s+(?:-[a-zA-Z]*r[a-zA-Z]*\s+)?/tmp/\.sydb(?:\s|$|[;&|])")
SHELL_KILL9_RE = re.compile(r"\bshell\b[^\n;|&]*kill\s+-9\b")


def _clip(text: str, limit: int = 160) -> str:
    flat = " ".join((text or "").replace("\r", " ").splitlines()).strip()
    if len(flat) <= limit:
        return flat
    return flat[: limit - 3] + "..."


def _new_record(source: str, session_id: str, path: Path, mtime: float, size_bytes: int) -> dict:
    return {
        "source": source,
        "session_id": session_id,
        "path": str(path),
        "mtime": time.strftime("%Y-%m-%d %H:%M", time.localtime(mtime)),
        "mtime_ts": mtime,
        "size_kb": round(size_bytes / 1024.0, 1),
        "first_user": "",
        "loaded_sylixos_skill": False,
        "sydb_calls": 0,
        "sydb_subcmds": Counter(),
        "telnet_runner_calls": 0,
        "ftp_client_calls": 0,
        "raw_telnet_calls": 0,
        "cmd_nonzero": 0,
        "board_ips": set(),
        "issues": {},
        "_has_user": False,
        "_mkdir_calls": 0,
    }


def _add_issue(rec: dict, kind: str, sample: str) -> None:
    bucket = rec["issues"].setdefault(kind, {"count": 0, "samples": []})
    bucket["count"] += 1
    if sample and len(bucket["samples"]) < 3:
        clipped = _clip(sample)
        if clipped and clipped not in bucket["samples"]:
            bucket["samples"].append(clipped)


def _scan_command(rec: dict, cmd: str, known_ips: set[str]) -> bool:
    is_board = False
    if "sydb.py" in cmd or re.search(r"\bsydb\s+", cmd):
        is_board = True
        rec["sydb_calls"] += 1
        for m in SYDB_SUBCMD_RE.finditer(cmd):
            sub = m.group(1)
            rec["sydb_subcmds"][sub] += 1
            if sub == "mkdir":
                rec["_mkdir_calls"] += 1
        if SHELL_KILL9_RE.search(cmd):
            _add_issue(rec, "shell_kill_dash9", cmd)
        if MANUAL_RM_SYDB_RE.search(cmd):
            _add_issue(rec, "manual_rm_dot_sydb", cmd)
        for tm in EXEC_TIMEOUT_RE.finditer(cmd):
            if int(tm.group(1)) > 30000:
                _add_issue(rec, "timeout", cmd)
    if "telnet_runner.py" in cmd:
        is_board = True
        rec["telnet_runner_calls"] += 1
    if "ftp_client.py" in cmd:
        is_board = True
        rec["ftp_client_calls"] += 1
    if "telnet_runner.py" not in cmd and RAW_TELNET_RE.search(cmd):
        is_board = True
        rec["raw_telnet_calls"] += 1
    for ip in IP_RE.findall(cmd):
        if ip in known_ips:
            rec["board_ips"].add(ip)
            is_board = True
    return is_board


def _scan_output(rec: dict, text: str, exit_code, cmd_context: str = "") -> None:
    board_ctx = any(k in (cmd_context + "\n" + text) for k in ("sydb", "boardd", "telnet_runner", "ftp_client"))
    if exit_code not in (None, 0) and board_ctx:
        rec["cmd_nonzero"] += 1
    if "Traceback (most recent call last)" in text and ("sydb.py" in text or "sydb_lib" in text or "sydb" in cmd_context):
        _add_issue(rec, "traceback", text)
    if SYDB_ERROR_RE.search(text):
        _add_issue(rec, "sydb_error", text)
    if board_ctx and any(k in text for k in ("timed out", "TimeoutError")):
        _add_issue(rec, "timeout", text)
    if ZOMBIE_RE.search(text):
        for line in text.splitlines():
            if ZOMBIE_RE.search(line):
                _add_issue(rec, "zombie_proc", line)
                break


def _finalize_record(rec: dict) -> dict | None:
    board_ops = rec["sydb_calls"] + rec["telnet_runner_calls"] + rec["ftp_client_calls"] + rec["raw_telnet_calls"]
    if board_ops == 0 and not rec["loaded_sylixos_skill"] and not rec["board_ips"]:
        return None
    if rec["_mkdir_calls"] >= 4:
        _add_issue(rec, "repeated_mkdir", f"sydb mkdir called {rec['_mkdir_calls']} times")
    if rec["sydb_calls"] == 0 and (rec["telnet_runner_calls"] + rec["ftp_client_calls"] + rec["raw_telnet_calls"]) > 0:
        _add_issue(
            rec,
            "fallback_without_sydb",
            f"telnet_runner={rec['telnet_runner_calls']} ftp_client={rec['ftp_client_calls']} raw_telnet={rec['raw_telnet_calls']}",
        )
    if rec["cmd_nonzero"] > 0:
        _add_issue(rec, "cmd_nonzero", f"{rec['cmd_nonzero']} nonzero board command(s)")
    return {
        "source": rec["source"],
        "session_id": rec["session_id"],
        "path": rec["path"],
        "mtime": rec["mtime"],
        "mtime_ts": rec["mtime_ts"],
        "size_kb": rec["size_kb"],
        "first_user": rec["first_user"],
        "loaded_sylixos_skill": rec["loaded_sylixos_skill"],
        "sydb_calls": rec["sydb_calls"],
        "sydb_subcmds": dict(rec["sydb_subcmds"].most_common()),
        "telnet_runner_calls": rec["telnet_runner_calls"],
        "ftp_client_calls": rec["ftp_client_calls"],
        "raw_telnet_calls": rec["raw_telnet_calls"],
        "cmd_nonzero": rec["cmd_nonzero"],
        "board_ips": sorted(rec["board_ips"]),
        "issues": rec["issues"],
    }


def _extract_agy_cmd(args: dict) -> str:
    val = args.get("CommandLine", "")
    if isinstance(val, str):
        return val
    return ""


def _parse_agy_session(path: Path, session_id: str, known_ips: set[str], include_workers: bool) -> dict | None:
    st = path.stat()
    rec = _new_record("agy", session_id, path, st.st_mtime, st.st_size)
    last_cmd = ""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for line in lines:
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        t = obj.get("type")
        if t == "USER_INPUT":
            rec["_has_user"] = True
            if not rec["first_user"]:
                rec["first_user"] = _clip(str(obj.get("content", "")), 120)
        for tc in obj.get("tool_calls") or []:
            if not isinstance(tc, dict):
                continue
            name = tc.get("name") or tc.get("tool_name") or ""
            args = tc.get("arguments") or tc.get("args") or {}
            if not isinstance(args, dict):
                continue
            if name == "read_file":
                rp = str(args.get("Path", ""))
                if "skills/sylixos/SKILL.md" in rp:
                    rec["loaded_sylixos_skill"] = True
            elif name == "run_command":
                cmd = _extract_agy_cmd(args)
                if _scan_command(rec, cmd, known_ips):
                    last_cmd = cmd
                else:
                    last_cmd = ""
        if t == "GENERIC":
            content = str(obj.get("content", ""))
            if "name: sylixos" in content and "SKILL.md" not in content:
                rec["loaded_sylixos_skill"] = True
            if "Showing lines" not in content or "sydb" in content:
                _scan_output(rec, content, obj.get("exit_code"), last_cmd)
    if not include_workers and not rec["_has_user"]:
        return None
    return _finalize_record(rec)


def _extract_claude_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
        return "\n".join(parts)
    return ""


def _parse_claude_session(path: Path, known_ips: set[str]) -> dict | None:
    st = path.stat()
    rec = _new_record("claude", path.stem, path, st.st_mtime, st.st_size)
    tool_cmds: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for line in lines:
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        msg = obj.get("message")
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        content = msg.get("content")
        if role == "user":
            if isinstance(content, str):
                rec["_has_user"] = True
                if not rec["first_user"]:
                    rec["first_user"] = _clip(content, 120)
            elif isinstance(content, list):
                for item in content:
                    if not isinstance(item, dict):
                        continue
                    it = item.get("type")
                    if it == "text":
                        rec["_has_user"] = True
                        if not rec["first_user"]:
                            rec["first_user"] = _clip(str(item.get("text", "")), 120)
                    elif it == "tool_result":
                        tid = str(item.get("tool_use_id", ""))
                        cmd_ctx = tool_cmds.pop(tid, "")
                        out_txt = _extract_claude_text(item.get("content"))
                        ec = 1 if item.get("is_error") else 0
                        _scan_output(rec, out_txt, ec, cmd_ctx)
        elif role == "assistant" and isinstance(content, list):
            for item in content:
                if not isinstance(item, dict) or item.get("type") != "tool_use":
                    continue
                name = str(item.get("name", ""))
                inp = item.get("input") or {}
                if not isinstance(inp, dict):
                    continue
                tid = str(item.get("id", ""))
                if name == "Read":
                    fp = str(inp.get("file_path", ""))
                    if "skills/sylixos/SKILL.md" in fp:
                        rec["loaded_sylixos_skill"] = True
                elif name == "Skill":
                    if str(inp.get("skill", "")).strip() == "sylixos":
                        rec["loaded_sylixos_skill"] = True
                elif name == "Bash":
                    cmd = str(inp.get("command", ""))
                    if _scan_command(rec, cmd, known_ips):
                        tool_cmds[tid] = cmd
    return _finalize_record(rec)


def collect_report(
    agy_dir: Path,
    claude_dir: Path,
    days: float = 7.0,
    limit: int = 20,
    board_ips: list[str] | None = None,
    exclude_ids: list[str] | None = None,
    include_workers: bool = False,
) -> dict:
    known_ips = set(DEFAULT_BOARD_IPS)
    if board_ips:
        known_ips.update(board_ips)
    excluded = [x for x in (exclude_ids or []) if x]
    cutoff = (time.time() - days * 86400.0) if days > 0 else 0.0
    sessions: list[dict] = []

    if agy_dir.is_dir():
        for d in agy_dir.iterdir():
            if not d.is_dir():
                continue
            sid = d.name
            if any(sid == ex or sid.startswith(ex) for ex in excluded):
                continue
            tp = d / ".system_generated" / "logs" / "transcript.jsonl"
            if not tp.is_file():
                continue
            if cutoff and tp.stat().st_mtime < cutoff:
                continue
            parsed = _parse_agy_session(tp, sid, known_ips, include_workers)
            if parsed is not None:
                sessions.append(parsed)

    if claude_dir.is_dir():
        for jp in claude_dir.rglob("*.jsonl"):
            if not include_workers and "subagents" in jp.parts:
                continue
            sid = jp.stem
            if any(sid == ex or sid.startswith(ex) for ex in excluded):
                continue
            if cutoff and jp.stat().st_mtime < cutoff:
                continue
            parsed = _parse_claude_session(jp, known_ips)
            if parsed is not None:
                sessions.append(parsed)

    sessions.sort(key=lambda s: s["mtime_ts"], reverse=True)
    sessions = sessions[:limit]

    totals = {
        "sessions": len(sessions),
        "sydb_calls": sum(s["sydb_calls"] for s in sessions),
        "telnet_runner_calls": sum(s["telnet_runner_calls"] for s in sessions),
        "ftp_client_calls": sum(s["ftp_client_calls"] for s in sessions),
        "raw_telnet_calls": sum(s["raw_telnet_calls"] for s in sessions),
        "skill_loaded_sessions": sum(1 for s in sessions if s["loaded_sylixos_skill"]),
    }
    issue_counts: Counter[str] = Counter()
    issue_sessions: dict[str, list[str]] = {}
    issue_samples: dict[str, list[str]] = {}
    for s in sessions:
        for kind, info in s["issues"].items():
            issue_counts[kind] += info["count"]
            issue_sessions.setdefault(kind, []).append(s["session_id"][:8])
            for sp in info["samples"]:
                buf = issue_samples.setdefault(kind, [])
                if len(buf) < 3 and sp not in buf:
                    buf.append(sp)

    top_issues = [
        {
            "kind": kind,
            "count": count,
            "sessions": issue_sessions[kind],
            "samples": issue_samples.get(kind, []),
        }
        for kind, count in issue_counts.most_common()
    ]
    for s in sessions:
        s.pop("mtime_ts", None)
    return {
        "days": days,
        "limit": limit,
        "totals": totals,
        "top_issues": top_issues,
        "sessions": sessions,
    }


def render_markdown(report: dict) -> str:
    t = report["totals"]
    lines = [
        f"## 会话采集汇总（最近 {report['days']} 天，命中 {t['sessions']} 个）",
        "",
        f"- `sydb` 调用：{t['sydb_calls']} | `telnet_runner`：{t['telnet_runner_calls']} | `ftp_client`：{t['ftp_client_calls']} | 裸 `telnet`：{t['raw_telnet_calls']}",
        f"- 加载 `sylixos` 技能会话：{t['skill_loaded_sessions']} / {t['sessions']}",
        "",
        "### 会话列表",
        "",
        "| 时间 | 来源 | 会话 | 技能 | sydb | tn | ftp | raw | 问题 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for s in report["sessions"]:
        ik = ",".join(sorted(s["issues"].keys())) or "-"
        loaded = "是" if s["loaded_sylixos_skill"] else "否"
        lines.append(
            f"| {s['mtime']} | {s['source']} | `{s['session_id'][:8]}` | {loaded} | "
            f"{s['sydb_calls']} | {s['telnet_runner_calls']} | {s['ftp_client_calls']} | {s['raw_telnet_calls']} | {ik} |"
        )
    if report["top_issues"]:
        lines += ["", "### 高频问题信号", ""]
        for it in report["top_issues"]:
            sess = ", ".join(f"`{x}`" for x in it["sessions"][:5])
            lines.append(f"- `{it['kind']}`（{it['count']} 次，会话：{sess}）")
            for sp in it["samples"]:
                lines.append(f"  - `{sp}`")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=float, default=7.0)
    ap.add_argument("--limit", type=int, default=20)
    ap.add_argument("--agy-dir", type=Path, default=Path.home() / ".gemini" / "antigravity" / "brain")
    ap.add_argument("--claude-dir", type=Path, default=Path.home() / ".claude" / "projects")
    ap.add_argument("--board-ip", action="append", default=[])
    ap.add_argument("--exclude-id", action="append", default=[])
    ap.add_argument("--include-workers", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    report = collect_report(
        agy_dir=args.agy_dir,
        claude_dir=args.claude_dir,
        days=args.days,
        limit=args.limit,
        board_ips=args.board_ip,
        exclude_ids=args.exclude_id,
        include_workers=args.include_workers,
    )
    if args.json:
        sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    else:
        sys.stdout.write(render_markdown(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

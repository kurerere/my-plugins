import hashlib
import json
import re
import time
from pathlib import Path

from .protocol import SydbError

DEFAULT_HEAD_BYTES = 128
DEFAULT_FOLLOW_MAX_BYTES = 65536
DEFAULT_PROC_MAX_BYTES = 65536
DEFAULT_LOG_TAIL_LINES = 200
DEFAULT_LOG_MAX_BYTES = 65536
DEFAULT_SNAPSHOT_ITEM_LIMIT = 512 * 1024
DEFAULT_READ_MANY_BATCH = 64

_REDACTED_KEYS = frozenset({
    "token",
    "password",
    "secret",
    "authorization",
    "auth",
})


def _split_endpoint(ep: str) -> tuple[str, int | None]:
    s = ep.strip()
    if not s or s == "*:*":
        return "*", None
    if ":" not in s:
        return s, None
    host, port_s = s.rsplit(":", 1)
    if port_s == "*" or not port_s.isdigit():
        return host, None
    return host, int(port_s)


def _normalize_section(header: str) -> tuple[str, str]:
    clean = re.sub(r"[^A-Za-z0-9 ]+", " ", header).strip().upper()
    clean = re.sub(r"\s+", " ", clean)
    if "TCP" in clean and "LISTEN" in clean:
        return "tcp_listen", "tcp"
    if "UDP" in clean:
        return "udp", "udp"
    if "TCP" in clean:
        return "tcp", "tcp"
    return clean.lower().replace(" ", "_"), clean.lower()


_TOKEN_FLAG_RE = re.compile(r"(--token(?:=|\s+))(\S+)")


def parse_netstat(text: str) -> list[dict]:
    entries: list[dict] = []
    section = ""
    proto = ""
    columns: list[str] = []
    for raw_line in text.splitlines():
        s = raw_line.strip()
        if not s:
            continue
        if s.startswith("--") and ("--" in s[2:]):
            section, proto = _normalize_section(s)
            columns = []
            continue
        if not section:
            continue
        parts = s.split()
        if not parts:
            continue
        if parts[0].upper() in ("LOCAL", "LOCAL6"):
            columns = [c.lower() for c in parts]
            continue
        if section not in ("tcp_listen", "tcp", "udp"):
            continue
        if len(parts) < 2:
            continue
        local_ep = parts[0]
        remote_ep = parts[1]
        local_addr, local_port = _split_endpoint(local_ep)
        remote_addr, remote_port = _split_endpoint(remote_ep)
        entry: dict = {
            "section": section,
            "proto": proto,
            "local": local_ep,
            "local_addr": local_addr,
            "local_port": local_port,
            "remote": remote_ep,
            "remote_addr": remote_addr,
            "remote_port": remote_port,
            "state": "",
            "thread": "",
        }
        if section == "tcp_listen":
            entry["state"] = parts[2] if len(parts) >= 3 else "listen"
            if len(parts) >= 7:
                entry["retrans"] = parts[3]
                entry["rcv_wnd"] = parts[4]
                entry["snd_wnd"] = parts[5]
                entry["thread"] = parts[6]
            elif len(parts) >= 4:
                entry["thread"] = parts[-1]
        elif section == "tcp":
            entry["state"] = parts[2] if len(parts) >= 3 else ""
            if len(parts) >= 8 and (parts[3] == "*" or ("ka" in columns and len(parts) == len(columns))):
                entry["ka"] = parts[3]
                entry["retrans"] = parts[4]
                entry["rcv_wnd"] = parts[5]
                entry["snd_wnd"] = parts[6]
                entry["thread"] = parts[7]
            elif len(parts) >= 7:
                entry["ka"] = ""
                entry["retrans"] = parts[3]
                entry["rcv_wnd"] = parts[4]
                entry["snd_wnd"] = parts[5]
                entry["thread"] = parts[6]
            elif len(parts) >= 4:
                entry["thread"] = parts[-1]
        elif section == "udp":
            entry["state"] = "udp"
            if len(parts) >= 3:
                entry["udplite"] = parts[2]
            if len(parts) >= 4:
                entry["thread"] = parts[3]
            elif len(parts) >= 3:
                entry["thread"] = parts[-1]
        entries.append(entry)
    return entries


def net_table(client, listen_only: bool = False, port: int | None = None, timeout_ms: int = 5000) -> dict:
    res = client.shell_cmd("netstat -a", timeout_ms=timeout_ms)
    if res.get("timed_out"):
        raise RuntimeError("netstat -a timed out")
    exit_code = int(res.get("exit_code", 0))
    if exit_code != 0:
        err = (res.get("stderr") or res.get("stdout") or "").strip()
        raise RuntimeError(f"netstat -a failed with exit_code={exit_code}: {err}")
    if res.get("stdout_truncated"):
        raise RuntimeError("netstat -a output was truncated")
    entries = parse_netstat(res.get("stdout", ""))
    filtered: list[dict] = []
    for ent in entries:
        if listen_only and ent["state"].lower() != "listen" and ent["section"] != "tcp_listen":
            continue
        if port is not None:
            if listen_only:
                if ent["local_port"] != port:
                    continue
            else:
                if ent["local_port"] != port and ent["remote_port"] != port:
                    continue
        filtered.append(ent)
    return {
        "entries": filtered,
        "count": len(filtered),
        "listen_only": bool(listen_only),
        "port": port,
        "truncated": False,
        "exit_code": exit_code,
    }


def _to_text(raw) -> str:
    if isinstance(raw, (bytes, bytearray)):
        return bytes(raw).decode("utf-8", errors="replace")
    if raw is None:
        return ""
    return str(raw)


def _read_paths(client, paths: list[str], max_bytes: int = DEFAULT_PROC_MAX_BYTES) -> dict[str, dict]:
    out: dict[str, dict] = {}
    if not paths:
        return out
    read_many = getattr(client, "read_many", None)
    if callable(read_many):
        fallback_all = False
        for i in range(0, len(paths), DEFAULT_READ_MANY_BATCH):
            chunk = paths[i:i + DEFAULT_READ_MANY_BATCH]
            try:
                resp = read_many(chunk, max_bytes=max_bytes)
            except SydbError:
                fallback_all = True
                break
            entries = resp.get("entries", []) if isinstance(resp, dict) else resp
            for ent in entries:
                p = ent.get("path", "")
                if not p:
                    continue
                status = ent.get("status", ent.get("errno", 0))
                ok = ent.get("ok")
                if ok is None:
                    ok = (status == 0)
                if ok:
                    out[p] = {
                        "ok": True,
                        "text": _to_text(ent.get("data", b"")),
                        "truncated": bool(ent.get("truncated", False)),
                        "error": "",
                    }
                else:
                    out[p] = {
                        "ok": False,
                        "text": "",
                        "truncated": False,
                        "error": str(ent.get("error") or f"status={status}"),
                    }
        if not fallback_all:
            missing = [p for p in paths if p not in out]
            if not missing:
                return out
            paths = missing
    for p in paths:
        try:
            res = client.read_file(p, max_bytes=max_bytes)
            out[p] = {
                "ok": True,
                "text": _to_text(res.get("data", b"")),
                "truncated": bool(res.get("truncated", False)),
                "error": "",
            }
        except (SydbError, OSError, ValueError) as exc:
            out[p] = {
                "ok": False,
                "text": "",
                "truncated": False,
                "error": str(exc),
            }
    return out


def parse_proc_cmdline(text: str) -> str:
    return text.replace("\x00", " ").strip()


def _norm_key(k: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", k.strip().lower()).strip("_")


def parse_proc_state(text: str) -> dict:
    info: dict = {}
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        pairs = re.findall(r"([A-Za-z0-9_]+)\s*[:=]\s*([^\s:=]+)", s)
        if pairs and re.sub(r"([A-Za-z0-9_]+)\s*[:=]\s*([^\s:=]+)", "", s).strip() == "":
            for k, v in pairs:
                key = _norm_key(k)
                if key:
                    info[key] = v.strip()
            continue
        if ":" in s:
            k, v = s.split(":", 1)
            key = _norm_key(k)
            if key:
                info[key] = v.strip()
        elif "=" in s:
            k, v = s.split("=", 1)
            key = _norm_key(k)
            if key:
                info[key] = v.strip()
    return info


def parse_proc_filedesc(text: str) -> list[dict]:
    fds: list[dict] = []
    for raw_line in text.splitlines():
        s = raw_line.strip()
        if not s:
            continue
        if s.startswith("---"):
            continue
        parts = s.split(None, 1)
        if not parts:
            continue
        if parts[0].upper() == "FD":
            continue
        if parts[0].isdigit():
            name = parts[1].strip() if len(parts) > 1 else ""
            fds.append({
                "fd": int(parts[0]),
                "name": name,
                "target": name,
                "raw": s,
            })
            continue
        fds.append({
            "fd": None,
            "name": s,
            "target": s,
            "raw": s,
        })
    return fds


def _try_hex_int(val: str) -> int | None:
    try:
        return int(val, 16)
    except ValueError:
        return None


def parse_proc_modules(text: str) -> list[dict]:
    modules: list[dict] = []
    for raw_line in text.splitlines():
        s = raw_line.strip()
        if not s:
            continue
        if s.startswith("---") or (s.startswith("<") and s.endswith(">")):
            continue
        parts = s.split()
        if not parts:
            continue
        if parts[0].upper() in ("NAME", "MODULE"):
            continue
        if len(parts) >= 7:
            base_int = _try_hex_int(parts[4])
            size_bytes = _try_hex_int(parts[5])
            symcnt = int(parts[6]) if parts[6].isdigit() else parts[6]
            modules.append({
                "name": parts[0],
                "handle": parts[1],
                "type": parts[2],
                "glb": parts[3],
                "base": parts[4],
                "base_int": base_int,
                "size": parts[5],
                "size_bytes": size_bytes,
                "symcnt": symcnt,
                "raw": s,
            })
            continue
        item: dict = {"name": parts[0], "raw": s}
        if len(parts) >= 2:
            item["rest"] = " ".join(parts[1:])
        modules.append(item)
    return modules


def parse_proc_mem(text: str) -> dict:
    mem: dict = {}
    for line in text.splitlines():
        s = line.strip()
        if not s or ":" not in s:
            continue
        k, v = s.split(":", 1)
        key = _norm_key(k)
        if not key:
            continue
        m = re.match(r"^(\d+)\s*(?:bytes?|b)?$", v.strip(), re.IGNORECASE)
        if m:
            mem[key] = int(m.group(1))
        else:
            mem[key] = v.strip()
    return mem


def _list_proc_pids(client) -> list[int]:
    listed = client.list_dir("/proc", max_depth=1)
    pids: list[int] = []
    for ent in listed.get("entries", []):
        if not ent.get("is_dir"):
            continue
        name = Path(ent.get("path", "")).name
        if name.isdigit():
            pids.append(int(name))
    return sorted(set(pids))


def _proc_pid_record(pid: int, files: dict[str, dict], include_details: bool = False, secret_token: str = "") -> dict:
    cmd_item = files.get(f"/proc/{pid}/cmdline", {})
    st_item = files.get(f"/proc/{pid}/state", {})
    cmdline = _redact_text(parse_proc_cmdline(cmd_item.get("text", "")), secret_token=secret_token)
    state = parse_proc_state(st_item.get("text", ""))
    rec: dict = {
        "pid": pid,
        "cmdline": cmdline,
        "state": state,
    }
    if include_details:
        fd_item = files.get(f"/proc/{pid}/filedesc", {})
        mod_item = files.get(f"/proc/{pid}/modules", {})
        fds = parse_proc_filedesc(fd_item.get("text", ""))
        modules = parse_proc_modules(mod_item.get("text", ""))
        rec["fd_count"] = len(fds)
        rec["module_count"] = len(modules)
        rec["filedesc"] = fds
        rec["modules"] = modules
    return rec


def sys_ps(client, pid: int | None = None, grep: str = "") -> dict:
    secret_token = str(getattr(client, "token", "") or "")
    if pid is not None:
        pids = [int(pid)]
    else:
        pids = _list_proc_pids(client)
    paths: list[str] = []
    for p in pids:
        paths.append(f"/proc/{p}/cmdline")
        paths.append(f"/proc/{p}/state")
        if pid is not None:
            paths.append(f"/proc/{p}/filedesc")
            paths.append(f"/proc/{p}/modules")
    files = _read_paths(client, paths, max_bytes=DEFAULT_PROC_MAX_BYTES)
    needle = grep.lower()
    procs: list[dict] = []
    for p in pids:
        cmd_ok = files.get(f"/proc/{p}/cmdline", {}).get("ok", False)
        st_ok = files.get(f"/proc/{p}/state", {}).get("ok", False)
        if not cmd_ok and not st_ok:
            continue
        rec = _proc_pid_record(p, files, include_details=(pid is not None), secret_token=secret_token)
        if needle:
            hay = (rec["cmdline"] + " " + json.dumps(rec["state"], ensure_ascii=False)).lower()
            if needle not in hay:
                continue
        procs.append(rec)
    return {
        "count": len(procs),
        "processes": procs,
    }


def sys_lsof(client, substr: str) -> dict:
    secret_token = str(getattr(client, "token", "") or "")
    pids = _list_proc_pids(client)
    paths: list[str] = []
    for p in pids:
        paths.append(f"/proc/{p}/cmdline")
        paths.append(f"/proc/{p}/filedesc")
        paths.append(f"/proc/{p}/modules")
    files = _read_paths(client, paths, max_bytes=DEFAULT_PROC_MAX_BYTES)
    needle = substr.lower()
    matches: list[dict] = []
    for p in pids:
        cmdline = _redact_text(
            parse_proc_cmdline(files.get(f"/proc/{p}/cmdline", {}).get("text", "")),
            secret_token=secret_token,
        )
        fd_text = files.get(f"/proc/{p}/filedesc", {}).get("text", "")
        mod_text = files.get(f"/proc/{p}/modules", {}).get("text", "")
        for fd in parse_proc_filedesc(fd_text):
            if needle in fd.get("raw", "").lower() or needle in fd.get("target", "").lower():
                matches.append({
                    "pid": p,
                    "cmdline": cmdline,
                    "kind": "fd",
                    "fd": fd.get("fd"),
                    "name": fd.get("name", fd.get("target", "")),
                    "target": fd.get("target", ""),
                    "raw": fd.get("raw", ""),
                })
        for mod in parse_proc_modules(mod_text):
            if needle in mod.get("raw", "").lower():
                matches.append({
                    "pid": p,
                    "cmdline": cmdline,
                    "kind": "module",
                    "name": mod.get("name", ""),
                    "raw": mod.get("raw", ""),
                })
    return {
        "query": substr,
        "count": len(matches),
        "matches": matches,
    }


def parse_proc_kernel_objects(text: str) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    for line in text.splitlines():
        parts = line.strip().split()
        if len(parts) < 4:
            continue
        name = parts[0]
        if name.lower() == "object":
            continue
        try:
            total = int(parts[1])
            used = int(parts[2])
            max_used = int(parts[3])
        except ValueError:
            continue
        out[name] = {
            "total": total,
            "used": used,
            "free": max(0, total - used),
            "max_used": max_used,
        }
    return out


def sys_mem(client) -> dict:
    info = dict(client.mem_info())
    objects: dict[str, dict[str, int]] = {}
    objects_error = ""
    try:
        res = client.read_file("/proc/kernel/objects", max_bytes=16384)
        objects = parse_proc_kernel_objects(_to_text(res.get("data", b"")))
    except Exception as exc:
        objects_error = str(exc)
    info["objects"] = objects
    if objects_error:
        info["objects_error"] = objects_error
    return info


def _redact_text(text: str, secret_token: str = "") -> str:
    out = _TOKEN_FLAG_RE.sub(r"\1REDACTED", text)
    if secret_token and len(secret_token) >= 4:
        out = out.replace(secret_token, "REDACTED")
    return out


def _redact_obj(obj, secret_token: str = ""):
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if str(k).lower() in _REDACTED_KEYS:
                continue
            out[k] = _redact_obj(v, secret_token=secret_token)
        return out
    if isinstance(obj, list):
        return [_redact_obj(x, secret_token=secret_token) for x in obj]
    if isinstance(obj, str):
        return _redact_text(obj, secret_token=secret_token)
    return obj


def _write_bounded_bytes(path: Path, data: bytes, max_bytes: int) -> dict:
    path.parent.mkdir(parents=True, exist_ok=True)
    truncated = False
    payload = data
    if max_bytes > 0 and len(data) > max_bytes:
        payload = data[:max_bytes]
        truncated = True
    path.write_bytes(payload)
    return {
        "bytes": len(payload),
        "orig_bytes": len(data),
        "max_bytes": max_bytes,
        "truncated": truncated,
    }


def _safe_filename(text: str) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", text.strip("/"))
    return s[:80] or "item"


def collect_snapshot(
    client,
    out_dir: str | Path,
    pids: list[int] | None = None,
    logs: list[str] | None = None,
    with_kprobe: bool = False,
    item_max_bytes: int = DEFAULT_SNAPSHOT_ITEM_LIMIT,
    log_tail_lines: int = DEFAULT_LOG_TAIL_LINES,
) -> dict:
    root = Path(out_dir)
    root.mkdir(parents=True, exist_ok=True)
    secret_token = str(getattr(client, "token", "") or "")
    manifest: dict = {
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "host": getattr(client, "host", ""),
        "port": getattr(client, "port", 0),
        "board_info": {},
        "item_max_bytes": item_max_bytes,
        "items": [],
    }

    def _record_item(name: str, rel_file: str, fn) -> None:
        item_meta = {
            "name": name,
            "file": rel_file,
            "ok": False,
            "bytes": 0,
            "max_bytes": item_max_bytes,
            "truncated": False,
            "error": "",
        }
        try:
            raw, remote_truncated = fn()
            wr = _write_bounded_bytes(root / rel_file, raw, item_max_bytes)
            if remote_truncated:
                wr["truncated"] = True
            item_meta.update(wr)
            item_meta["ok"] = True
        except Exception as exc:
            item_meta["error"] = _redact_text(str(exc), secret_token=secret_token)
        manifest["items"].append(item_meta)

    def record_json(name: str, rel_file: str, fn) -> None:
        def _run() -> tuple[bytes, bool]:
            obj = _redact_obj(fn(), secret_token=secret_token)
            return json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8"), False
        _record_item(name, rel_file, _run)

    def record_text(name: str, rel_file: str, fn) -> None:
        def _run() -> tuple[bytes, bool]:
            text, remote_truncated = fn()
            redacted = _redact_text(text, secret_token=secret_token)
            return redacted.encode("utf-8", errors="replace"), bool(remote_truncated)
        _record_item(name, rel_file, _run)

    try:
        manifest["board_info"] = _redact_obj(client.ping(), secret_token=secret_token)
    except Exception as exc:
        manifest["board_info_error"] = _redact_text(str(exc), secret_token=secret_token)

    record_json("ps", "ps.json", lambda: sys_ps(client))
    record_json("net", "net.json", lambda: net_table(client))

    for p in (pids or []):
        pid_int = int(p)
        def fetch_pid(target_pid: int = pid_int) -> dict:
            paths = [
                f"/proc/{target_pid}/cmdline",
                f"/proc/{target_pid}/state",
                f"/proc/{target_pid}/filedesc",
                f"/proc/{target_pid}/modules",
                f"/proc/{target_pid}/mem",
            ]
            files = _read_paths(client, paths, max_bytes=DEFAULT_PROC_MAX_BYTES)
            rec = _proc_pid_record(target_pid, files, include_details=True, secret_token=secret_token)
            rec["mem"] = parse_proc_mem(files.get(f"/proc/{target_pid}/mem", {}).get("text", ""))
            rec["raw"] = {
                Path(k).name: {
                    "ok": v["ok"],
                    "truncated": v["truncated"],
                    "error": v["error"],
                    "text": v["text"],
                }
                for k, v in files.items()
            }
            return rec
        record_json(f"pid_{pid_int}", f"pids/{pid_int}.json", fetch_pid)

    for idx, log_path in enumerate(logs or []):
        safe_name = _safe_filename(log_path)
        def fetch_log(target_log: str = log_path) -> tuple[str, bool]:
            res = client.read_file(
                target_log,
                tail_lines=log_tail_lines,
                max_bytes=min(item_max_bytes, DEFAULT_LOG_MAX_BYTES),
            )
            return _to_text(res.get("data", b"")), bool(res.get("truncated", False))
        record_text(f"log_{idx}:{log_path}", f"logs/{idx}_{safe_name}.log", fetch_log)

    if with_kprobe:
        record_json("kprobe_summary", "kprobe/summary.json", lambda: client.kprobe_summary())
        record_json(
            "kprobe_threads",
            "kprobe/threads.json",
            lambda: client.kprobe_threads(pid=-1, blocked_only=False, include_stack=True),
        )
        record_json("kprobe_cpus", "kprobe/cpus.json", lambda: client.kprobe_cpus())
        def fetch_kp_log() -> tuple[str, bool]:
            res = client.kprobe_log(since_seq=0, max_bytes=min(item_max_bytes, 32768))
            return _to_text(res.get("text", "")), bool(res.get("dropped", False))
        record_text("kprobe_log", "kprobe/log.txt", fetch_kp_log)

    manifest = _redact_obj(manifest, secret_token=secret_token)
    (root / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return manifest


def _monotonic_delta(v1: int, v2: int) -> tuple[int | None, bool]:
    if v2 < v1:
        return None, True
    return v2 - v1, False


def _log_copied_bytes(res: dict) -> int:
    if "copied_bytes" in res and res["copied_bytes"] is not None:
        return int(res["copied_bytes"])
    return len(_to_text(res.get("text", "")).encode("utf-8"))


def kprobe_diff(
    client,
    interval: float = 3.0,
    top: int = 20,
    since_seq: int | None = None,
    max_log_bytes: int = 32768,
    sleep_fn=time.sleep,
) -> dict:
    s1 = client.kprobe_summary()
    t1_resp = client.kprobe_threads(pid=-1, blocked_only=False, include_stack=False)
    start_seq = int(s1.get("log_total_bytes", 0)) if since_seq is None else int(since_seq)
    l1 = client.kprobe_log(since_seq=start_seq, max_bytes=max_log_bytes)
    copied1 = _log_copied_bytes(l1)
    l1_next_seq = int(l1.get("since_seq", start_seq)) + copied1
    wall1 = time.monotonic()

    if interval > 0:
        sleep_fn(interval)

    s2 = client.kprobe_summary()
    t2_resp = client.kprobe_threads(pid=-1, blocked_only=False, include_stack=False)
    l2 = client.kprobe_log(since_seq=l1_next_seq, max_bytes=max_log_bytes)
    copied2 = _log_copied_bytes(l2)
    l2_next_seq = int(l2.get("since_seq", l1_next_seq)) + copied2
    wall2 = time.monotonic()

    uptime_delta, uptime_reset = _monotonic_delta(
        int(s1.get("uptime_ticks", 0)),
        int(s2.get("uptime_ticks", 0)),
    )
    tick_freq = int(s2.get("tick_freq") or s1.get("tick_freq") or 0)
    elapsed_sec: float | None = None
    if uptime_delta is not None and uptime_delta > 0 and tick_freq > 0:
        elapsed_sec = uptime_delta / float(tick_freq)

    resets: list[str] = []
    if uptime_reset:
        resets.append("summary.uptime_ticks")

    log_total_delta, log_total_reset = _monotonic_delta(
        int(s1.get("log_total_bytes", 0)),
        int(s2.get("log_total_bytes", 0)),
    )
    if log_total_reset:
        resets.append("summary.log_total_bytes")

    k1, k2 = s1.get("kheap", {}), s2.get("kheap", {})
    sh1, sh2 = s1.get("sheap", {}), s2.get("sheap", {})
    v1, v2 = s1.get("vmm", {}), s2.get("vmm", {})
    vmm_delta: dict = {
        "phy_free_delta": int(v2.get("phy_free", 0)) - int(v1.get("phy_free", 0)),
    }
    for key in ("abort_cnt", "page_fail_cnt", "page_lack_cnt", "map_err_cnt", "swp_cnt"):
        d, is_rst = _monotonic_delta(int(v1.get(key, 0)), int(v2.get(key, 0)))
        vmm_delta[f"{key}_delta"] = d
        if is_rst:
            resets.append(f"summary.vmm.{key}")

    summary_delta = {
        "uptime_ticks_delta": uptime_delta,
        "uptime_reset": uptime_reset,
        "tick_freq": tick_freq,
        "elapsed_sec": elapsed_sec,
        "host_elapsed_sec": max(0.0, wall2 - wall1),
        "thread_num_delta": int(s2.get("thread_num", 0)) - int(s1.get("thread_num", 0)),
        "log_total_bytes_delta": log_total_delta,
        "log_total_reset": log_total_reset,
        "kheap_delta": {
            "used_delta": int(k2.get("used", 0)) - int(k1.get("used", 0)),
            "free_delta": int(k2.get("free", 0)) - int(k1.get("free", 0)),
            "max_used_delta": int(k2.get("max_used", 0)) - int(k1.get("max_used", 0)),
            "segs_delta": int(k2.get("segs", 0)) - int(k1.get("segs", 0)),
        },
        "sheap_delta": {
            "used_delta": int(sh2.get("used", 0)) - int(sh1.get("used", 0)),
            "free_delta": int(sh2.get("free", 0)) - int(sh1.get("free", 0)),
            "max_used_delta": int(sh2.get("max_used", 0)) - int(sh1.get("max_used", 0)),
            "segs_delta": int(sh2.get("segs", 0)) - int(sh1.get("segs", 0)),
        },
        "vmm_delta": vmm_delta,
    }

    def thread_key(t: dict) -> tuple[str, int, str]:
        return (str(t.get("tid", "")), int(t.get("pid", 0)), str(t.get("name", "")))

    map1 = {thread_key(t): t for t in t1_resp.get("threads", [])}
    map2 = {thread_key(t): t for t in t2_resp.get("threads", [])}

    common_keys = set(map1.keys()) & set(map2.keys())
    new_keys = sorted(set(map2.keys()) - set(map1.keys()))
    exited_keys = sorted(set(map1.keys()) - set(map2.keys()))

    diffs: list[dict] = []
    thread_resets = 0
    for key in common_keys:
        a = map1[key]
        b = map2[key]
        ct_delta, ct_reset = _monotonic_delta(int(a.get("cpu_ticks", 0)), int(b.get("cpu_ticks", 0)))
        pf_delta, pf_reset = _monotonic_delta(int(a.get("page_faults", 0)), int(b.get("page_faults", 0)))
        reset_fields: list[str] = []
        if ct_reset:
            reset_fields.append("cpu_ticks")
        if pf_reset:
            reset_fields.append("page_faults")
        if reset_fields:
            thread_resets += 1
        cpu_ticks_per_sec: float | None = None
        cpu_share_pct: float | None = None
        if ct_delta is not None and elapsed_sec is not None and elapsed_sec > 0:
            cpu_ticks_per_sec = ct_delta / elapsed_sec
        if ct_delta is not None and uptime_delta is not None and uptime_delta > 0:
            cpu_share_pct = (ct_delta / float(uptime_delta)) * 100.0
        diffs.append({
            "tid": key[0],
            "pid": key[1],
            "name": key[2],
            "prio": b.get("prio", 0),
            "status": b.get("status", 0),
            "cpu_id": b.get("cpu_id", 0),
            "cpu_ticks_prev": int(a.get("cpu_ticks", 0)),
            "cpu_ticks_curr": int(b.get("cpu_ticks", 0)),
            "cpu_ticks_delta": ct_delta,
            "cpu_ticks_per_sec": cpu_ticks_per_sec,
            "cpu_share_pct": cpu_share_pct,
            "cpu_permille": int(b.get("cpu_permille", 0)),
            "kern_permille": int(b.get("kern_permille", 0)),
            "page_faults_delta": pf_delta,
            "stack_used_delta": int(b.get("stack_used", 0)) - int(a.get("stack_used", 0)),
            "lock_cnt_delta": int(b.get("lock_cnt", 0)) - int(a.get("lock_cnt", 0)),
            "safe_cnt_delta": int(b.get("safe_cnt", 0)) - int(a.get("safe_cnt", 0)),
            "counter_reset": bool(reset_fields),
            "reset_fields": reset_fields,
        })

    diffs.sort(
        key=lambda d: (
            d["cpu_ticks_delta"] if d["cpu_ticks_delta"] is not None else -1,
            d["cpu_permille"],
            d["page_faults_delta"] if d["page_faults_delta"] is not None else -1,
            d["name"],
        ),
        reverse=True,
    )
    if top > 0:
        selected = diffs[:top]
    else:
        selected = diffs

    log_info = {
        "since_seq_initial": start_seq,
        "since_seq_sample1": int(l1.get("since_seq", start_seq)),
        "copied_bytes_sample1": copied1,
        "since_seq_sample2": int(l2.get("since_seq", l1_next_seq)),
        "copied_bytes_sample2": copied2,
        "next_seq": l2_next_seq,
        "total_bytes": int(l2.get("total_bytes", 0)),
        "dropped": bool(l1.get("dropped") or l2.get("dropped")),
        "dropped_sample1": bool(l1.get("dropped")),
        "dropped_sample2": bool(l2.get("dropped")),
        "log_reset": bool(int(l2.get("total_bytes", 0)) < l1_next_seq),
        "truncated": int(l2.get("total_bytes", 0)) > l2_next_seq,
        "log_attached": bool(l2.get("log_attached")),
        "text": _to_text(l2.get("text", "")),
    }

    return {
        "interval_requested": float(interval),
        "summary_delta": summary_delta,
        "threads": selected,
        "thread_count_common": len(common_keys),
        "thread_resets": thread_resets,
        "new_threads": [{"tid": k[0], "pid": k[1], "name": k[2]} for k in new_keys],
        "exited_threads": [{"tid": k[0], "pid": k[1], "name": k[2]} for k in exited_keys],
        "resets": resets,
        "log": log_info,
    }


def compute_head_fingerprint(data: bytes, head_bytes: int = DEFAULT_HEAD_BYTES) -> tuple[int, str]:
    head = data[:head_bytes]
    return len(head), hashlib.sha256(head).hexdigest()


def make_follow_cursor(
    path: str,
    offset: int = 0,
    size: int = 0,
    head_len: int = 0,
    head_sha256: str = "",
    mtime: int = 0,
) -> dict:
    return {
        "path": path,
        "offset": int(offset),
        "size": int(size),
        "head_len": int(head_len),
        "head_sha256": str(head_sha256),
        "mtime": int(mtime),
    }


def load_follow_cursor(cursor_path: str | Path, remote_path: str) -> dict:
    cp = Path(cursor_path)
    if not cp.is_file():
        return make_follow_cursor(remote_path)
    raw = json.loads(cp.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or raw.get("path") != remote_path:
        return make_follow_cursor(remote_path)
    return make_follow_cursor(
        remote_path,
        offset=raw.get("offset", 0),
        size=raw.get("size", 0),
        head_len=raw.get("head_len", 0),
        head_sha256=raw.get("head_sha256", ""),
        mtime=raw.get("mtime", 0),
    )


def save_follow_cursor(cursor_path: str | Path, cursor: dict) -> None:
    cp = Path(cursor_path)
    cp.parent.mkdir(parents=True, exist_ok=True)
    cp.write_text(json.dumps(cursor, ensure_ascii=False, indent=2), encoding="utf-8")


def read_follow_step(
    client,
    path: str,
    cursor: dict | None = None,
    max_bytes: int = DEFAULT_FOLLOW_MAX_BYTES,
    head_bytes: int = DEFAULT_HEAD_BYTES,
) -> dict:
    cur = (
        make_follow_cursor(path)
        if cursor is None
        else make_follow_cursor(
            path,
            offset=cursor.get("offset", 0),
            size=cursor.get("size", 0),
            head_len=cursor.get("head_len", 0),
            head_sha256=cursor.get("head_sha256", ""),
            mtime=cursor.get("mtime", 0),
        )
    )
    stats = client.stat([path])
    if not stats or not stats[0].get("exists") or stats[0].get("is_dir"):
        return {
            "ok": False,
            "exists": False,
            "rotated": False,
            "rotation_reason": "",
            "offset_start": cur["offset"],
            "offset_end": cur["offset"],
            "size": 0,
            "data": b"",
            "text": "",
            "truncated": False,
            "cursor": cur,
        }
    st = stats[0]
    size = int(st.get("size", 0))
    mtime = int(st.get("mtime", 0))
    prev_offset = cur["offset"]
    prev_head_len = cur["head_len"]
    prev_head_sha = cur["head_sha256"]

    rotated = False
    rotation_reason = ""
    head_cache: bytes | None = None

    def _to_bytes(raw) -> bytes:
        return bytes(raw) if isinstance(raw, (bytes, bytearray)) else str(raw).encode("utf-8")

    def _read_head() -> bytes:
        hres = client.read_file(path, offset=0, length=min(size, head_bytes), max_bytes=head_bytes)
        return _to_bytes(hres.get("data", b""))

    if (prev_offset > 0 and size < prev_offset) or (prev_head_len > 0 and size < prev_head_len):
        rotated = True
        rotation_reason = "size_shrank"
    elif prev_head_len > 0 and prev_head_sha and size >= prev_head_len:
        head_cache = _read_head()
        _, check_sha = compute_head_fingerprint(head_cache, prev_head_len)
        if check_sha != prev_head_sha:
            rotated = True
            rotation_reason = "header_mismatch"

    if rotated:
        offset = 0
        head_len = 0
        head_sha = ""
    else:
        offset = prev_offset
        head_len = prev_head_len
        head_sha = prev_head_sha
        if head_cache is not None and len(head_cache) > head_len:
            head_len, head_sha = compute_head_fingerprint(head_cache, head_bytes)

    avail = size - offset
    if avail <= 0:
        if size == 0:
            head_len = 0
            head_sha = ""
        elif head_len == 0:
            if head_cache is None:
                head_cache = _read_head()
            head_len, head_sha = compute_head_fingerprint(head_cache, head_bytes)
        new_cur = make_follow_cursor(
            path,
            offset=offset,
            size=size,
            head_len=head_len,
            head_sha256=head_sha,
            mtime=mtime,
        )
        return {
            "ok": True,
            "exists": True,
            "rotated": rotated,
            "rotation_reason": rotation_reason,
            "offset_start": offset,
            "offset_end": offset,
            "size": size,
            "data": b"",
            "text": "",
            "truncated": False,
            "cursor": new_cur,
        }

    to_read = min(avail, max_bytes)
    res = client.read_file(path, offset=offset, length=to_read, max_bytes=max_bytes)
    chunk = _to_bytes(res.get("data", b""))
    new_offset = offset + len(chunk)

    if offset == 0:
        if head_cache is not None and len(head_cache) >= min(size, head_bytes):
            head_len, head_sha = compute_head_fingerprint(head_cache, head_bytes)
        elif chunk:
            head_len, head_sha = compute_head_fingerprint(chunk, head_bytes)
    elif head_len < min(size, head_bytes):
        if head_cache is None:
            head_cache = _read_head()
        if head_cache:
            head_len, head_sha = compute_head_fingerprint(head_cache, head_bytes)

    new_cur = make_follow_cursor(
        path,
        offset=new_offset,
        size=size,
        head_len=head_len,
        head_sha256=head_sha,
        mtime=mtime,
    )
    return {
        "ok": True,
        "exists": True,
        "rotated": rotated,
        "rotation_reason": rotation_reason,
        "offset_start": offset,
        "offset_end": new_offset,
        "size": size,
        "data": chunk,
        "text": chunk.decode("utf-8", errors="replace"),
        "truncated": new_offset < size,
        "cursor": new_cur,
    }

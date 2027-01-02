import fcntl
import hashlib
import ftplib
import json
import os
import posixpath
import re
import secrets
import socket
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from . import protocol as proto
from .serial_proxy import SerialHub, TelnetFilter

DEFAULT_PORT = 23987
DEFAULT_REMOTE_DIR = "/tmp/.sydb"
DEFAULT_REMOTE_BIN = f"{DEFAULT_REMOTE_DIR}/boardd"
DEFAULT_WS_ROOT = "/tmp/sydb"
DEFAULT_IDLE_TIMEOUT = 1800
WS_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_ANSI_CSI_STR_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_ANSI_CSI_BYTES_RE = re.compile(rb"\x1b\[[0-9;?]*[ -/]*[@-~]")
_LOGIN_PROMPT_RE = re.compile(rb"(?:login|Login):\s*\Z")
_PASS_PROMPT_RE = re.compile(rb"(?:Password|password):\s*\Z")
_SHELL_READY_RE = re.compile(
    rb"(?:login fail|Login fail|Login incorrect|Authentication failed|(?:^|[\r\n])[^\r\n]{0,256}(?:#|\$|=>|>)[ \t]*\Z)"
)
_PROMPT_TAIL_RE = re.compile(
    r"(?:\[[^\]\r\n]*\]|(?:^|\s)[A-Za-z0-9._-]+@[A-Za-z0-9._-]+:[^\s\r\n]*)\s*[#$>]\s*$"
)
STATE_DIR = Path.home() / ".cache" / "sydb" / "boards"


def validate_ws_id(ws_id: str) -> str:
    s = (ws_id or "").strip()
    if not s or s in (".", "..") or not WS_ID_RE.fullmatch(s):
        raise ValueError(f"invalid workspace id: {ws_id!r}")
    return s


def resolve_workspace_path(path: str, workspace: str) -> str:
    if not workspace:
        return path
    ws = validate_ws_id(workspace)
    if path.startswith("/"):
        return path
    root = f"{DEFAULT_WS_ROOT}/{ws}"
    if not path or path == ".":
        return root
    joined = posixpath.normpath(f"{root}/{path}")
    if joined != root and not joined.startswith(root + "/"):
        raise ValueError(f"path escapes workspace {ws}: {path!r}")
    return joined


def normalize_arch(raw: str) -> str:
    s = (raw or "").strip().lower()
    if s in ("arm64", "aarch64"):
        return "arm64"
    if s in ("x86_64", "x86-64", "amd64", "x64"):
        return "x86_64"
    return ""


def parse_cpuinfo_arch(text: str) -> str:
    for line in (text or "").splitlines():
        if "CPU Family" not in line or ":" not in line:
            continue
        val = line.split(":", 1)[1].strip().lower()
        if "arm64" in val or "aarch64" in val:
            return "arm64"
        if "x86-64" in val or "x86_64" in val or "x64" in val:
            return "x86_64"
    return ""


def repo_default_boardd(arch: str = "arm64") -> Path:
    env_bin = os.environ.get("SYDB_BOARDD_BIN", "")
    if env_bin:
        return Path(env_bin)
    norm = normalize_arch(arch) or "arm64"
    return Path(__file__).resolve().parents[2] / "bin" / f"boardd-{norm}"


def repo_default_kprobe(arch: str = "arm64") -> Path:
    env_ko = os.environ.get("SYDB_KPROBE_KO", "")
    if env_ko:
        return Path(env_ko)
    norm = normalize_arch(arch) or "arm64"
    return Path(__file__).resolve().parents[2] / "bin" / f"board_probe-{norm}.ko"


def local_boardd_sha256(bin_path: Path | None = None, arch: str = "arm64") -> str:
    p = bin_path or repo_default_boardd(arch)
    if not p.is_file():
        return ""
    h = hashlib.sha256()
    with p.open("rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def state_path(host: str) -> Path:
    safe = host.replace(":", "_").replace("/", "_")
    return STATE_DIR / f"{safe}.json"


def load_board_state(host: str) -> dict:
    p = state_path(host)
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _iter_board_states(exclude_host: str = "") -> list[tuple[str, Path, dict]]:
    if not STATE_DIR.is_dir():
        return []
    excl_path = state_path(exclude_host) if exclude_host else None
    rows: list[tuple[float, str, Path, dict]] = []
    for p in STATE_DIR.glob("*.json"):
        if p.name.startswith("."):
            continue
        if excl_path is not None and p == excl_path:
            continue
        try:
            mtime = p.stat().st_mtime
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        sib_host = str(data.get("host") or p.stem)
        if exclude_host and sib_host == exclude_host:
            continue
        rows.append((mtime, sib_host, p, data))
    rows.sort(key=lambda item: item[0], reverse=True)
    return [(sib_host, p, data) for _, sib_host, p, data in rows]


def save_board_state(host: str, data: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    p = state_path(host)
    safe = host.replace(":", "_").replace("/", "_")
    tmp = STATE_DIR / f".{safe}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(tmp, p)
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise


def _sync_alias_states(old_token: str, port: int, new_state: dict, exclude_host: str = "") -> None:
    if not old_token:
        return
    for sib_host, _, sib_state in _iter_board_states(exclude_host=exclude_host):
        if sib_state.get("port", DEFAULT_PORT) != port:
            continue
        if sib_state.get("token") != old_token:
            continue
        updated = dict(sib_state)
        updated["host"] = sib_state.get("host") or sib_host
        updated["port"] = port
        updated["token"] = new_state["token"]
        updated["arch"] = new_state.get("arch", updated.get("arch", ""))
        updated["remote_bin"] = new_state.get("remote_bin", updated.get("remote_bin", DEFAULT_REMOTE_BIN))
        updated["bin_sha256"] = new_state.get("bin_sha256", updated.get("bin_sha256", ""))
        try:
            save_board_state(updated["host"], updated)
        except OSError:
            pass


def clear_board_state(host: str) -> None:
    p = state_path(host)
    saved: dict = {}
    if p.exists():
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                saved = raw
        except Exception:
            saved = {}
        p.unlink()
    tok = str(saved.get("token") or "")
    port = saved.get("port", DEFAULT_PORT)
    if not tok:
        return
    for _, sib_path, sib_state in _iter_board_states(exclude_host=host):
        if sib_state.get("port", DEFAULT_PORT) != port:
            continue
        if sib_state.get("token") != tok:
            continue
        try:
            sib_path.unlink()
        except OSError:
            pass


def _send_with_auth(
    host: str,
    port: int,
    token: str,
    op: int,
    payload: bytes,
    timeout: float,
    nodelay: bool = False,
    check_auth_error: bool = False,
    fixed_seq: bool = False,
) -> tuple[int, bytes] | None:
    sock = socket.create_connection((host, port), timeout=timeout)
    try:
        sock.settimeout(timeout)
        if nodelay:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        seq = 1
        if token:
            proto.send_frame(sock, proto.OP_AUTH, seq, proto.tlv_str(proto.TAG_TOKEN, token))
            _, flags, _, _ = proto.recv_frame(sock)
            if check_auth_error and (flags & proto.FLAG_ERROR):
                return None
            seq += 1
        elif fixed_seq:
            seq = 2
        proto.send_frame(sock, op, seq, payload)
        _, flags, _, rpayload = proto.recv_frame(sock)
        return flags, rpayload
    finally:
        sock.close()


def _resolve_board_conn(host: str, port: int, token: str, user: str, password: str) -> tuple[str, str, dict, str, int]:
    use_user = user or os.environ.get("SYLIXOS_USER", "root")
    use_pass = password or os.environ.get("SYLIXOS_PASSWORD", "root")
    saved = load_board_state(host)
    use_port = port if port else saved.get("port", DEFAULT_PORT)
    use_token = token or (saved.get("token", "") if saved.get("port", DEFAULT_PORT) == use_port else "")
    return use_user, use_pass, saved, use_token, use_port


def _decode_ping_info(items: list[tuple[int, bytes]]) -> dict:
    return {
        "version": proto.tlv_get_u32(items, proto.TAG_VERSION),
        "arch": proto.tlv_get_str(items, proto.TAG_ARCH),
        "pid": proto.tlv_get_u32(items, proto.TAG_PID),
        "caps": proto.tlv_get_u32(items, proto.TAG_CAPS),
        "instance_id": proto.tlv_get_str(items, proto.TAG_INSTANCE_ID),
    }


def _is_same_boardd_instance(
    old_pid: int,
    old_instance_id: str,
    old_token: str,
    new_pid: int,
    new_instance_id: str,
    new_token: str,
    bootstrapped: bool,
) -> bool:
    if old_pid <= 0 and not old_instance_id:
        return False
    if old_instance_id and new_instance_id:
        return new_instance_id == old_instance_id
    if bootstrapped:
        return False
    if old_token and new_token and new_token != old_token:
        return False
    if old_pid > 0 and new_pid > 0 and new_pid != old_pid:
        return False
    return True


def probe_boardd(host: str, port: int, token: str = "", timeout: float = 1.5) -> dict | None:
    try:
        res = _send_with_auth(
            host,
            port,
            token,
            proto.OP_PING,
            b"",
            timeout=timeout,
            nodelay=True,
            check_auth_error=True,
            fixed_seq=True,
        )
        if res is None:
            return None
        flags, payload = res
        if flags & proto.FLAG_ERROR:
            return None
        items = proto.decode_tlv(payload)
        return _decode_ping_info(items)
    except Exception:
        return None


def _probe_boardd_with_candidates(
    host: str,
    port: int,
    candidates: list[tuple[str, dict]],
    timeout: float = 1.0,
) -> tuple[dict, str, dict] | None:
    deduped: list[tuple[str, str, dict]] = []
    seen_tokens: set[str] = set()
    for sib_host, sib_state in candidates:
        tok = str(sib_state.get("token") or "")
        if not tok or tok in seen_tokens:
            continue
        seen_tokens.add(tok)
        deduped.append((tok, sib_host, sib_state))
    if not deduped:
        return None
    try:
        sock = socket.create_connection((host, port), timeout=timeout)
    except OSError:
        return None
    try:
        sock.settimeout(timeout)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        seq = 0
        matched: tuple[str, dict] | None = None
        for tok, sib_host, sib_state in deduped:
            seq += 1
            proto.send_frame(sock, proto.OP_AUTH, seq, proto.tlv_str(proto.TAG_TOKEN, tok))
            _, flags, _, _ = proto.recv_frame(sock)
            if not (flags & proto.FLAG_ERROR):
                matched = (sib_host, sib_state)
                break
        if matched is None:
            return None
        seq += 1
        proto.send_frame(sock, proto.OP_PING, seq, b"")
        _, flags, _, payload = proto.recv_frame(sock)
        if flags & proto.FLAG_ERROR:
            return None
        items = proto.decode_tlv(payload)
        info = _decode_ping_info(items)
        return info, matched[0], matched[1]
    except Exception:
        return None
    finally:
        sock.close()


def discover_board_alias(host: str, port: int, timeout: float = 1.0) -> tuple[dict, str, dict] | None:
    candidates = [
        (sib_host, sib_state)
        for sib_host, _, sib_state in _iter_board_states(exclude_host=host)
        if sib_state.get("port", DEFAULT_PORT) == port and sib_state.get("token")
    ]
    if not candidates:
        return None
    return _probe_boardd_with_candidates(host, port, candidates, timeout=timeout)


def _ftp_upload(host: str, user: str, password: str, local_path: Path, remote_path: str, timeout: float = 10.0) -> None:
    ftp = ftplib.FTP()
    ftp.connect(host, 21, timeout=timeout)
    try:
        ftp.login(user, password)
        ftp.voidcmd("TYPE I")
        remote_dir = posixpath.dirname(remote_path)
        parts = [p for p in remote_dir.split("/") if p]
        cur = ""
        for part in parts:
            cur = f"{cur}/{part}"
            try:
                ftp.mkd(cur)
            except ftplib.error_perm:
                pass
        try:
            ftp.sendcmd(f"DELE {remote_path}")
        except ftplib.error_perm:
            pass
        with local_path.open("rb") as f:
            ftp.storbinary(f"STOR {remote_path}", f)
    finally:
        try:
            ftp.quit()
        except Exception:
            ftp.close()


@contextmanager
def _host_lock(host: str):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", host)
    lock_path = STATE_DIR / f".{safe}.lock"
    with lock_path.open("a+") as fp:
        fcntl.flock(fp.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fp.fileno(), fcntl.LOCK_UN)


def _probe_lease_active(host: str, port: int, token: str = "", timeout: float = 0.8) -> bool:
    try:
        res = _send_with_auth(
            host,
            port,
            token,
            proto.OP_LEASE,
            proto.tlv_str(proto.TAG_LEASE_ACTION, "status"),
            timeout=timeout,
            nodelay=True,
            check_auth_error=True,
            fixed_seq=True,
        )
        if res is None:
            return False
        flags, payload = res
        if flags & proto.FLAG_ERROR:
            return False
        items = proto.decode_tlv(payload)
        return bool(proto.tlv_get_u8(items, proto.TAG_LEASE_ACTIVE))
    except Exception:
        return False


def _build_telnet_prompt_re(login_resp: bytes) -> re.Pattern[bytes]:
    clean = _ANSI_CSI_BYTES_RE.sub(b"", login_resp)
    text = clean.decode("utf-8", errors="replace")
    last = text.replace("\r", "").split("\n")[-1].rstrip(" \t")
    m = re.fullmatch(r"(\[[^:\]\r\n]+:)[^\r\n]*(\][#$>])", last)
    if m:
        pat = re.escape(m.group(1)) + r"[^\r\n]*" + re.escape(m.group(2)) + r"[ \t]*\Z"
        return re.compile(pat.encode("utf-8"))
    if last and last[-1] in ("#", "$", ">"):
        pat = re.escape(last) + r"[ \t]*\Z"
        return re.compile(pat.encode("utf-8"))
    return re.compile(rb"(?:^|[\r\n])[^\r\n]{0,256}(?:#|\$|=>)[ \t]*\Z")


def _build_telnet_bg_prompt_re(login_resp: bytes) -> re.Pattern[bytes]:
    clean = _ANSI_CSI_BYTES_RE.sub(b"", login_resp)
    text = clean.decode("utf-8", errors="replace")
    last = text.replace("\r", "").split("\n")[-1].rstrip(" \t")
    m = re.fullmatch(r"(\[[^:\]\r\n]+:)[^\r\n]*(\][#$>])", last)
    if m:
        pat = r"(?:^|[\r\n])" + re.escape(m.group(1)) + r"[^\r\n]*" + re.escape(m.group(2))
        return re.compile(pat.encode("utf-8"))
    if last and last[-1] in ("#", "$", ">"):
        pat = r"(?:^|[\r\n])" + re.escape(last)
        return re.compile(pat.encode("utf-8"))
    return re.compile(rb"(?:^|[\r\n])[^\r\n]{0,256}(?:#|\$|=>)")


@contextmanager
def _telnet_session(host: str, user: str, password: str, timeout: float = 8.0):
    sock = socket.create_connection((host, 23), timeout=timeout)
    try:
        replies: list[bytes] = []
        flt = TelnetFilter(send_cb=replies.append, refuse_all=True)

        def read_until(pattern: re.Pattern[bytes], wait: float) -> bytes:
            sock.settimeout(wait)
            buf = bytearray()
            end = time.monotonic() + wait
            while time.monotonic() < end:
                try:
                    chunk = sock.recv(4096)
                except TimeoutError:
                    break
                if not chunk:
                    break
                clean = flt.feed(chunk)
                if replies:
                    for r in replies:
                        sock.sendall(r)
                    replies.clear()
                if clean:
                    buf.extend(clean)
                data = _ANSI_CSI_BYTES_RE.sub(b"", bytes(buf))
                if pattern.search(data):
                    return bytes(buf)
            return bytes(buf)

        read_until(_LOGIN_PROMPT_RE, 5.0)
        sock.sendall((user + "\r\n").encode("utf-8"))
        read_until(_PASS_PROMPT_RE, 5.0)
        sock.sendall((password + "\r\n").encode("utf-8"))
        login_fail = (b"login fail", b"Login fail", b"Login incorrect", b"Authentication failed")
        resp = read_until(_SHELL_READY_RE, 5.0)
        if any(pat in resp for pat in login_fail):
            raise RuntimeError("telnet login failed")
        cmd_prompt_re = _build_telnet_prompt_re(resp)
        bg_prompt_re = _build_telnet_bg_prompt_re(resp)

        def run_cmd(cmd: str, wait: float = 4.0) -> str:
            sock.sendall((cmd + "\r\n").encode("utf-8"))
            pat = bg_prompt_re if cmd.rstrip().endswith("&") else cmd_prompt_re
            out = read_until(pat, wait)
            return out.decode("utf-8", errors="replace")

        yield run_cmd
    finally:
        sock.close()


def _telnet_exec(host: str, user: str, password: str, commands: list[str], timeout: float = 8.0) -> list[str]:
    outputs: list[str] = []
    with _telnet_session(host, user, password, timeout=timeout) as run_cmd:
        for cmd in commands:
            outputs.append(run_cmd(cmd))
    return outputs


def parse_tshell_ps(text: str) -> list[dict]:
    rows: list[dict] = []
    clean_text = _ANSI_CSI_STR_RE.sub("", text or "")
    for raw_line in clean_text.splitlines():
        s = raw_line.strip()
        if not s or s.startswith("---"):
            continue
        parts = s.split()
        if len(parts) < 4:
            continue
        if parts[0].upper() == "NAME" and parts[2].upper() == "STAT":
            continue
        stat = parts[2]
        if len(stat) != 1 or not stat.isalpha():
            continue
        if not parts[3].isdigit():
            continue
        pid = int(parts[3])
        if pid <= 0:
            continue
        rows.append({
            "name": parts[0],
            "father": parts[1],
            "stat": stat.upper(),
            "pid": pid,
        })
    return rows


def extract_telnet_cmdline(output: str, pid: int) -> str:
    text = _ANSI_CSI_STR_RE.sub("", output or "").replace("\r", "").replace("\x00", " ")
    echo_cmd = f"cat /proc/{pid}/cmdline"
    skipped_echo = False
    for raw in text.splitlines():
        s = raw.strip()
        if not s:
            continue
        if not skipped_echo and (s == echo_cmd or s.endswith(echo_cmd)):
            skipped_echo = True
            continue
        cleaned = _PROMPT_TAIL_RE.sub("", s).strip()
        cleaned = re.sub(r"[#$>]\s*$", "", cleaned).strip()
        if not cleaned:
            continue
        return cleaned
    return ""


def is_matching_boardd_cmdline(cmdline: str, remote_bin: str = DEFAULT_REMOTE_BIN) -> bool:
    target = posixpath.normpath(remote_bin or DEFAULT_REMOTE_BIN)
    target_name = posixpath.basename(target)
    target_dir = posixpath.dirname(target) or DEFAULT_REMOTE_DIR
    target_pidfile = f"{target_dir}/boardd.pid"
    cleaned = (cmdline or "").replace("\x00", " ").strip()
    if not cleaned:
        return False
    tokens = cleaned.split()
    if not tokens:
        return False
    if posixpath.normpath(tokens[0]) == target:
        return True
    if posixpath.basename(tokens[0]) != target_name:
        return False
    for idx in range(1, len(tokens) - 1):
        flag = tokens[idx]
        val = posixpath.normpath(tokens[idx + 1])
        if flag == "--pidfile" and val == target_pidfile:
            return True
        if flag == "--self-dir" and val == target_dir:
            return True
    return False


def find_stale_boardd_pids(
    ps_rows: list[dict],
    cmdlines: dict[int, str],
    remote_bin: str = DEFAULT_REMOTE_BIN,
    exclude_pids: set[int] | tuple[int, ...] = (),
) -> list[int]:
    target = posixpath.normpath(remote_bin or DEFAULT_REMOTE_BIN)
    target_name = posixpath.basename(target)
    excluded = {int(p) for p in exclude_pids if int(p) > 0}
    matched: set[int] = set()
    for row in ps_rows:
        pid = int(row.get("pid", 0))
        if pid <= 0 or pid in excluded:
            continue
        if str(row.get("stat", "")).upper() == "Z":
            continue
        if str(row.get("name", "")) != target_name:
            continue
        if is_matching_boardd_cmdline(cmdlines.get(pid, ""), target):
            matched.add(pid)
    return sorted(matched)


def _cleanup_stale_boardd_in_session(
    run_cmd,
    remote_bin: str = DEFAULT_REMOTE_BIN,
    exclude_pids: set[int] | tuple[int, ...] = (),
    sleep_fn=time.sleep,
) -> list[int]:
    target = posixpath.normpath(remote_bin or DEFAULT_REMOTE_BIN)
    target_name = posixpath.basename(target)
    excluded = {int(p) for p in exclude_pids if int(p) > 0}
    rows = parse_tshell_ps(run_cmd("ps"))
    cand_pids = sorted({
        row["pid"]
        for row in rows
        if row["name"] == target_name and row["stat"] != "Z" and row["pid"] not in excluded
    })
    if not cand_pids:
        return []
    cmdlines: dict[int, str] = {}
    for pid in cand_pids:
        cmdlines[pid] = extract_telnet_cmdline(run_cmd(f"cat /proc/{pid}/cmdline"), pid)
    matched = find_stale_boardd_pids(rows, cmdlines, remote_bin=target, exclude_pids=excluded)
    if not matched:
        return []
    for pid in matched:
        run_cmd(f"kill -n 15 {pid}")
    sleep_fn(0.15)
    rows_after = parse_tshell_ps(run_cmd("ps"))
    alive_set = {
        row["pid"]
        for row in rows_after
        if row["name"] == target_name and row["stat"] != "Z"
    }
    still_alive = [pid for pid in matched if pid in alive_set]
    killed_9 = False
    for pid in still_alive:
        cur_cmd = extract_telnet_cmdline(run_cmd(f"cat /proc/{pid}/cmdline"), pid)
        if is_matching_boardd_cmdline(cur_cmd, target):
            run_cmd(f"kill -n 9 {pid}")
            killed_9 = True
    if killed_9:
        sleep_fn(0.1)
    return matched


def cleanup_stale_boardd_via_telnet(
    host: str,
    user: str = "",
    password: str = "",
    remote_bin: str = DEFAULT_REMOTE_BIN,
    exclude_pids: set[int] | tuple[int, ...] = (),
    timeout: float = 8.0,
) -> list[int]:
    use_user = user or os.environ.get("SYLIXOS_USER", "root")
    use_pass = password or os.environ.get("SYLIXOS_PASSWORD", "root")
    with _telnet_session(host, use_user, use_pass, timeout=timeout) as run_cmd:
        return _cleanup_stale_boardd_in_session(run_cmd, remote_bin=remote_bin, exclude_pids=exclude_pids)


def shutdown_stale_boardd_via_telnet(
    host: str,
    user: str = "",
    password: str = "",
    remote_bin: str = "",
    keep_files: bool = False,
    timeout: float = 8.0,
) -> dict:
    with _host_lock(host):
        use_user = user or os.environ.get("SYLIXOS_USER", "root")
        use_pass = password or os.environ.get("SYLIXOS_PASSWORD", "root")
        saved = load_board_state(host)
        target_bin = posixpath.normpath(remote_bin or saved.get("remote_bin") or DEFAULT_REMOTE_BIN)
        remote_dir = posixpath.dirname(target_bin) or DEFAULT_REMOTE_DIR
        with _telnet_session(host, use_user, use_pass, timeout=timeout) as run_cmd:
            cleaned = _cleanup_stale_boardd_in_session(run_cmd, remote_bin=target_bin)
            if not keep_files and cleaned:
                run_cmd(f"rm -f {remote_dir}/boardd.pid")
        clear_board_state(host)
        return {
            "ok": True,
            "already_stopped": True,
            "keep_files": bool(keep_files),
            "removed": 0,
            "workspaces_removed": 0,
            "kprobe_unloaded": False,
            "cleaned_stale_pids": cleaned,
        }


def detect_board_arch(host: str, user: str, password: str) -> str:
    outs = _telnet_exec(host, user, password, ["cat /proc/cpuinfo"])
    text = outs[0] if outs else ""
    arch = parse_cpuinfo_arch(text)
    if not arch:
        raise RuntimeError(f"failed to detect board arch from /proc/cpuinfo on {host}")
    return arch


def ensure_boardd(
    host: str,
    port: int = DEFAULT_PORT,
    token: str = "",
    user: str = "",
    password: str = "",
    boardd_bin: Path | None = None,
    remote_bin: str = DEFAULT_REMOTE_BIN,
    force: bool = False,
    arch: str = "",
    idle_timeout: int = DEFAULT_IDLE_TIMEOUT,
) -> dict:
    with _host_lock(host):
        user, password, saved, use_token, use_port = _resolve_board_conn(host, port, token, user, password)
        req_arch = normalize_arch(arch or os.environ.get("SYDB_ARCH", "") or saved.get("arch", ""))
        bin_path = boardd_bin or (repo_default_boardd(req_arch) if req_arch else None)
        local_sha = local_boardd_sha256(bin_path) if bin_path is not None else ""
        need_upgrade = bool(
            not force
            and local_sha
            and saved.get("port") == use_port
            and saved.get("bin_sha256")
            and saved.get("bin_sha256") != local_sha
        )

        old_info = probe_boardd(host, use_port, use_token, timeout=0.6 if (force or need_upgrade) else 1.0)
        alias_host = ""
        if old_info is None and not token:
            discovered = discover_board_alias(host, use_port, timeout=0.6 if force else 1.0)
            if discovered is not None:
                old_info, alias_host, alias_state = discovered
                use_token = str(alias_state.get("token") or "")
                alias_arch = normalize_arch(old_info.get("arch", "")) or normalize_arch(alias_state.get("arch", ""))
                alias_bin = str(alias_state.get("remote_bin") or remote_bin)
                alias_sha = str(alias_state.get("bin_sha256") or "")
                req_arch = normalize_arch(arch or os.environ.get("SYDB_ARCH", "") or alias_arch)
                bin_path = boardd_bin or (repo_default_boardd(req_arch) if req_arch else None)
                local_sha = local_boardd_sha256(bin_path) if bin_path is not None else ""
                need_upgrade = bool(
                    not force
                    and local_sha
                    and alias_sha
                    and alias_sha != local_sha
                )
                saved = {
                    "host": host,
                    "port": use_port,
                    "token": use_token,
                    "arch": alias_arch,
                    "remote_bin": alias_bin,
                    "bin_sha256": alias_sha,
                }
                save_board_state(host, saved)
        if not force and not need_upgrade and old_info is not None:
            res = {"host": host, "port": use_port, "token": use_token, "bootstrapped": False, "info": old_info}
            if alias_host:
                res["reused_from"] = alias_host
            return res

        if need_upgrade and old_info is not None and _probe_lease_active(host, use_port, use_token):
            return {
                "host": host,
                "port": use_port,
                "token": use_token,
                "bootstrapped": False,
                "upgraded": False,
                "upgrade_deferred_by_lease": True,
                "info": old_info,
            }

        use_arch = req_arch or (detect_board_arch(host, user, password) if boardd_bin is None else "arm64")
        if boardd_bin is None:
            bin_path = repo_default_boardd(use_arch)
            local_sha = local_boardd_sha256(bin_path)
        if bin_path is None or not bin_path.is_file():
            raise FileNotFoundError(f"boardd binary not found: {bin_path}")

        prev_token = use_token if old_info is not None else ""
        stage_swap = (force or need_upgrade) and old_info is not None
        upload_path = f"{remote_bin}.new"
        _ftp_upload(host, user, password, bin_path, upload_path)

        if stage_swap:
            try:
                _send_with_auth(
                    host,
                    use_port,
                    use_token,
                    proto.OP_SHUTDOWN,
                    proto.tlv_u8(proto.TAG_KEEP_FILES, 1),
                    timeout=1.0,
                    fixed_seq=True,
                )
                stop_deadline = time.monotonic() + 1.5
                while time.monotonic() < stop_deadline:
                    if not _tcp_port_open(host, use_port, timeout=0.15):
                        break
                    time.sleep(0.05)
            except Exception:
                pass

        new_token = token or secrets.token_hex(16)
        use_idle = max(0, int(idle_timeout))
        remote_dir = posixpath.dirname(posixpath.normpath(remote_bin)) or DEFAULT_REMOTE_DIR
        launch = (
            f"{remote_bin} --port {use_port} --token {new_token} "
            f"--pidfile {remote_dir}/boardd.pid --self-dir {remote_dir} "
            f"--idle-timeout {use_idle} 0</dev/null 1>/dev/null 2>/dev/null &"
        )
        cmds = [f"rm -f {remote_bin}", f"mv {upload_path} {remote_bin}", f"chmod 755 {remote_bin}", launch]
        launch_out = ""
        info = None
        with _telnet_session(host, user, password) as run_cmd:
            cleaned_stale_pids = _cleanup_stale_boardd_in_session(run_cmd, remote_bin=remote_bin)
            for cmd in cmds[:-1]:
                run_cmd(cmd)
            launch_out = run_cmd(launch, wait=1.5)
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                info = probe_boardd(host, use_port, new_token, timeout=0.8)
                if info is not None:
                    break
                time.sleep(0.1)
        if info is None:
            diag = _ANSI_CSI_STR_RE.sub("", launch_out or "").replace("\r", "").strip()
            if diag:
                diag_lines = [line.strip() for line in diag.splitlines() if line.strip()]
                tail = " | ".join(diag_lines[-3:])[:240]
                if tail:
                    raise RuntimeError(f"boardd failed to become ready on {host}:{use_port}: {tail}")
            raise RuntimeError(f"boardd failed to become ready on {host}:{use_port}")

        detected_arch = normalize_arch(info.get("arch", "")) or use_arch
        state = {
            "host": host,
            "port": use_port,
            "token": new_token,
            "arch": detected_arch,
            "remote_bin": remote_bin,
            "bin_sha256": local_sha,
        }
        save_board_state(host, state)
        if prev_token:
            _sync_alias_states(prev_token, use_port, state, exclude_host=host)
        return {
            "host": host,
            "port": use_port,
            "token": new_token,
            "arch": detected_arch,
            "bootstrapped": True,
            "upgraded": need_upgrade,
            "cleaned_stale_pids": cleaned_stale_pids,
            "info": info,
        }


def _tcp_port_open(host: str, port: int, timeout: float = 0.5) -> bool:
    try:
        sock = socket.create_connection((host, port), timeout=timeout)
    except OSError:
        return False
    sock.close()
    return True


def _boardd_shell_best_effort(host: str, port: int, token: str, cmd: str, timeout_ms: int = 3000) -> None:
    payload = proto.tlv_str(proto.TAG_CMD, cmd) + proto.tlv_u32(proto.TAG_TIMEOUT_MS, timeout_ms)
    _send_with_auth(
        host,
        port,
        token,
        proto.OP_SHELL,
        payload,
        timeout=max(1.0, timeout_ms / 1000.0),
        check_auth_error=True,
    )


def _serial_warm_reset(target: str, timeout: float = 3.0) -> str:
    host, port_s = target.rsplit(":", 1)
    hub = SerialHub(host, int(port_s))
    hub.start()
    try:
        return hub.reset(wait_for="", timeout=timeout, clean=True)
    finally:
        hub.stop()


def reboot_and_wait(
    host: str,
    port: int = DEFAULT_PORT,
    token: str = "",
    arch: str = "",
    user: str = "",
    password: str = "",
    wait_ready: float = 60.0,
    power_cmd: str = "",
    serial_target: str = "",
    serial_timeout: float = 3.0,
    serial_reset_fn=None,
    idle_timeout: int = DEFAULT_IDLE_TIMEOUT,
) -> dict:
    if power_cmd and serial_target:
        raise ValueError("power_cmd and serial_target cannot be used together")
    user, password, saved, use_token, use_port = _resolve_board_conn(host, port, token, user, password)
    old_info = probe_boardd(host, use_port, use_token, timeout=1.0)
    if old_info is None and not token:
        discovered = discover_board_alias(host, use_port, timeout=1.0)
        if discovered is not None:
            old_info, _, alias_state = discovered
            use_token = str(alias_state.get("token") or "")
            if not saved:
                saved = dict(alias_state)
    old_pid = int(old_info.get("pid", 0)) if old_info is not None else 0
    old_instance_id = str(old_info.get("instance_id", "") or "") if old_info is not None else ""
    old_token = use_token if old_info is not None else ""
    old_arch = (
        normalize_arch(arch)
        or (normalize_arch(old_info.get("arch", "")) if old_info is not None else "")
        or normalize_arch(saved.get("arch", ""))
    )

    t0 = time.monotonic()
    deadline = t0 + max(1.0, float(wait_ready))
    serial_output = ""

    if power_cmd:
        subprocess.run(
            power_cmd,
            shell=True,
            check=True,
            capture_output=True,
            text=True,
            timeout=min(30.0, max(5.0, float(wait_ready))),
        )
    elif serial_target:
        rst_timeout = min(float(serial_timeout), max(0.0, float(wait_ready)))
        fn = serial_reset_fn or _serial_warm_reset
        try:
            serial_output = fn(serial_target, rst_timeout)
        except TimeoutError:
            if not (old_pid > 0 and not _tcp_port_open(host, use_port, timeout=0.5)):
                raise
    elif old_info is not None:
        try:
            _boardd_shell_best_effort(host, use_port, use_token, "sync", timeout_ms=3000)
        except (OSError, ValueError, RuntimeError):
            pass
        try:
            _boardd_shell_best_effort(host, use_port, use_token, "reboot", timeout_ms=2000)
        except (OSError, ValueError, RuntimeError):
            pass
    else:
        try:
            _telnet_exec(host, user, password, ["sync", "reboot"], timeout=min(8.0, max(2.0, float(wait_ready))))
        except (OSError, ValueError, RuntimeError):
            pass

    saw_disconnect = False
    down_deadline = min(deadline, time.monotonic() + min(15.0, max(3.0, float(wait_ready) * 0.4)))
    if old_pid > 0 or _tcp_port_open(host, use_port, timeout=0.5):
        while time.monotonic() < down_deadline:
            if not _tcp_port_open(host, use_port, timeout=0.5):
                saw_disconnect = True
                break
            time.sleep(0.2)
    else:
        saw_disconnect = True

    last_err: Exception | None = None
    while time.monotonic() < deadline:
        if not (_tcp_port_open(host, 23, timeout=0.5) or _tcp_port_open(host, use_port, timeout=0.5)):
            saw_disconnect = True
            time.sleep(0.3)
            continue
        if not saw_disconnect and (old_pid > 0 or old_instance_id):
            cur = probe_boardd(host, use_port, old_token, timeout=0.5)
            if cur is None:
                saw_disconnect = True
            elif _is_same_boardd_instance(
                old_pid,
                old_instance_id,
                old_token,
                int(cur.get("pid", 0)),
                str(cur.get("instance_id", "") or ""),
                old_token,
                False,
            ):
                time.sleep(0.3)
                continue
        try:
            res = ensure_boardd(
                host,
                port=use_port,
                token=token,
                user=user,
                password=password,
                force=False,
                arch=old_arch,
                idle_timeout=idle_timeout,
            )
            info = res.get("info") or {}
            new_pid = int(info.get("pid", 0))
            new_instance_id = str(info.get("instance_id", "") or "")
            new_token = str(res.get("token") or "")
            if _is_same_boardd_instance(
                old_pid,
                old_instance_id,
                old_token,
                new_pid,
                new_instance_id,
                new_token,
                bool(res.get("bootstrapped")),
            ):
                time.sleep(0.3)
                continue
            new_arch = normalize_arch(info.get("arch", "")) or res.get("arch", "") or old_arch
            if not res.get("bootstrapped"):
                state = dict(load_board_state(host))
                state.update({
                    "host": host,
                    "port": res["port"],
                    "token": res["token"],
                    "arch": new_arch,
                })
                save_board_state(host, state)
            ret = {
                "ok": True,
                "old_pid": old_pid,
                "new_pid": new_pid,
                "old_instance_id": old_instance_id,
                "new_instance_id": new_instance_id,
                "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 1),
                "arch": new_arch,
                "port": res["port"],
                "bootstrapped": bool(res.get("bootstrapped")),
                "saw_disconnect": saw_disconnect,
            }
            if serial_target:
                ret["reset_method"] = "serial_ctrl_x"
                ret["serial_target"] = serial_target
                ret["serial_output"] = serial_output
            return ret
        except (OSError, ValueError, RuntimeError, *ftplib.all_errors) as exc:
            last_err = exc
            time.sleep(0.5)

    detail = f": {last_err}" if last_err is not None else ""
    old_id_part = f", old_instance_id={old_instance_id}" if old_instance_id else ""
    raise TimeoutError(f"board {host} did not become ready within {wait_ready}s (old_pid={old_pid}{old_id_part}){detail}")

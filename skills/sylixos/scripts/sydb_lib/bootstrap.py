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
import time
from contextlib import contextmanager
from pathlib import Path

from . import protocol as proto
from .serial_proxy import TelnetFilter

DEFAULT_PORT = 23987
DEFAULT_REMOTE_DIR = "/tmp/.sydb"
DEFAULT_REMOTE_BIN = f"{DEFAULT_REMOTE_DIR}/boardd"
DEFAULT_WS_ROOT = "/tmp/sydb"
DEFAULT_IDLE_TIMEOUT = 1800
WS_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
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


def save_board_state(host: str, data: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    p = state_path(host)
    p.write_text(json.dumps(data, indent=2), encoding="utf-8")


def clear_board_state(host: str) -> None:
    p = state_path(host)
    if p.exists():
        p.unlink()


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
        return {
            "version": proto.tlv_get_u32(items, proto.TAG_VERSION),
            "arch": proto.tlv_get_str(items, proto.TAG_ARCH),
            "pid": proto.tlv_get_u32(items, proto.TAG_PID),
            "caps": proto.tlv_get_u32(items, proto.TAG_CAPS),
        }
    except Exception:
        return None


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


def _telnet_exec(host: str, user: str, password: str, commands: list[str], timeout: float = 8.0) -> list[str]:
    outputs: list[str] = []
    sock = socket.create_connection((host, 23), timeout=timeout)
    try:
        replies: list[bytes] = []
        flt = TelnetFilter(send_cb=replies.append, refuse_all=True)

        def read_until(patterns: tuple[bytes, ...], wait: float) -> bytes:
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
                data = bytes(buf)
                if any(pat in data for pat in patterns):
                    return data
            return bytes(buf)

        read_until((b"login:", b"Login:"), 5.0)
        sock.sendall((user + "\r\n").encode("utf-8"))
        read_until((b"Password:", b"password:"), 5.0)
        sock.sendall((password + "\r\n").encode("utf-8"))
        login_fail = (b"login fail", b"Login fail", b"Login incorrect", b"Authentication failed")
        resp = read_until(login_fail + (b"#", b"$", b">"), 5.0)
        if any(pat in resp for pat in login_fail):
            raise RuntimeError("telnet login failed")
        for cmd in commands:
            sock.sendall((cmd + "\r\n").encode("utf-8"))
            out = read_until((b"#", b"$", b">"), 4.0)
            outputs.append(out.decode("utf-8", errors="replace"))
    finally:
        sock.close()
    return outputs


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
        if not force and not need_upgrade and old_info is not None:
            return {"host": host, "port": use_port, "token": use_token, "bootstrapped": False, "info": old_info}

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

        stage_swap = (force or need_upgrade) and old_info is not None
        upload_path = f"{remote_bin}.new" if stage_swap else remote_bin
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
                time.sleep(0.2)
            except Exception:
                pass

        new_token = token or secrets.token_hex(16)
        use_idle = max(0, int(idle_timeout))
        remote_dir = posixpath.dirname(remote_bin) or DEFAULT_REMOTE_DIR
        launch = (
            f"{remote_bin} --port {use_port} --token {new_token} "
            f"--pidfile {remote_dir}/boardd.pid --self-dir {remote_dir} "
            f"--idle-timeout {use_idle}&"
        )
        cmds = [f"rm -f {remote_bin}", f"mv {upload_path} {remote_bin}", f"chmod 755 {remote_bin}", launch] if stage_swap else [f"chmod 755 {remote_bin}", launch]
        _telnet_exec(host, user, password, cmds)

        deadline = time.monotonic() + 5.0
        info = None
        while time.monotonic() < deadline:
            info = probe_boardd(host, use_port, new_token, timeout=0.8)
            if info is not None:
                break
            time.sleep(0.1)
        if info is None:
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
        return {
            "host": host,
            "port": use_port,
            "token": new_token,
            "arch": detected_arch,
            "bootstrapped": True,
            "upgraded": need_upgrade,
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


def reboot_and_wait(
    host: str,
    port: int = DEFAULT_PORT,
    token: str = "",
    arch: str = "",
    user: str = "",
    password: str = "",
    wait_ready: float = 60.0,
    power_cmd: str = "",
    idle_timeout: int = DEFAULT_IDLE_TIMEOUT,
) -> dict:
    user, password, saved, use_token, use_port = _resolve_board_conn(host, port, token, user, password)
    old_info = probe_boardd(host, use_port, use_token, timeout=1.0)
    old_pid = int(old_info.get("pid", 0)) if old_info is not None else 0
    old_arch = (
        normalize_arch(arch)
        or (normalize_arch(old_info.get("arch", "")) if old_info is not None else "")
        or normalize_arch(saved.get("arch", ""))
    )

    t0 = time.monotonic()
    deadline = t0 + max(1.0, float(wait_ready))

    if power_cmd:
        subprocess.run(
            power_cmd,
            shell=True,
            check=True,
            capture_output=True,
            text=True,
            timeout=min(30.0, max(5.0, float(wait_ready))),
        )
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
            if old_pid > 0 and new_pid == old_pid:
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
            return {
                "ok": True,
                "old_pid": old_pid,
                "new_pid": new_pid,
                "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 1),
                "arch": new_arch,
                "port": res["port"],
                "bootstrapped": bool(res.get("bootstrapped")),
                "saw_disconnect": saw_disconnect,
            }
        except (OSError, ValueError, RuntimeError, ftplib.all_errors) as exc:
            last_err = exc
            time.sleep(0.5)

    detail = f": {last_err}" if last_err is not None else ""
    raise TimeoutError(f"board {host} did not become ready within {wait_ready}s (old_pid={old_pid}){detail}")

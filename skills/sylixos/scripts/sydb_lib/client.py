import errno
import os
import posixpath
import re
import socket
import struct
import time
import zlib
from contextlib import contextmanager
from pathlib import Path

from . import protocol as proto
from .bootstrap import (
    DEFAULT_PORT,
    DEFAULT_REMOTE_BIN,
    DEFAULT_REMOTE_DIR,
    clear_board_state,
    discover_board_alias,
    ensure_boardd,
    is_matching_boardd_cmdline,
    load_board_state,
    local_boardd_sha256,
    repo_default_kprobe,
    save_board_state,
)

_CAP_TABLE = (
    (proto.CAP_KPROBE, "kprobe"),
    (proto.CAP_KILL_MATCH, "kill_match"),
    (proto.CAP_LEASE, "lease"),
    (proto.CAP_READ_MANY, "read_many"),
    (proto.CAP_FORWARD, "forward"),
    (proto.CAP_PROC_CTRL, "proc_ctrl"),
    (proto.CAP_MEM_INFO, "mem_info"),
)

_SIZE_RE = re.compile(r"^(\d+)\s*(b|k|kb|kib|m|mb|mib)?$", re.IGNORECASE)
_SIZE_MULT = {
    "": 1,
    "b": 1,
    "k": 1024,
    "kb": 1024,
    "kib": 1024,
    "m": 1024 * 1024,
    "mb": 1024 * 1024,
    "mib": 1024 * 1024,
}

SYLIXOS_SIGNALS = {
    "HUP": 1,
    "INT": 2,
    "KILL": 9,
    "TERM": 15,
    "USR1": 30,
    "USR2": 31,
}

_PROC_ZOMBIE_RE = re.compile(r"\bstate\s*[:=]\s*Z\b", re.IGNORECASE)
DEFAULT_CLIENT_TIMEOUT = 30.0
DEFAULT_SYNC_TIMEOUT = 120.0
SYNC_CHECK_BATCH = 512
SYNC_BUNDLE_MAX_FILES = 256
SYNC_BUNDLE_MAX_BYTES = 8 * 1024 * 1024
SYNC_DELETE_BATCH = 512


def _default_client_timeout() -> float:
    raw = os.environ.get("SYDB_TIMEOUT", "").strip()
    if not raw:
        return DEFAULT_CLIENT_TIMEOUT
    try:
        val = float(raw)
        return val if val > 0 else DEFAULT_CLIENT_TIMEOUT
    except ValueError:
        return DEFAULT_CLIENT_TIMEOUT


def _apply_socket_timeout(sock: socket.socket, timeout: float) -> None:
    sock.settimeout(timeout)
    if isinstance(sock, socket.socket) and hasattr(socket, "TCP_USER_TIMEOUT"):
        try:
            ms = int(max(5.0, min(float(timeout), 300.0)) * 1000.0)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_USER_TIMEOUT, ms)
        except OSError:
            pass


def _configure_client_socket(sock: socket.socket, timeout: float) -> None:
    _apply_socket_timeout(sock, timeout)
    try:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError:
        pass
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        if hasattr(socket, "TCP_KEEPIDLE"):
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, 15)
        if hasattr(socket, "TCP_KEEPINTVL"):
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, 5)
        if hasattr(socket, "TCP_KEEPCNT"):
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT, 3)
    except OSError:
        pass
    for opt in (socket.SO_SNDBUF, socket.SO_RCVBUF):
        try:
            sock.setsockopt(socket.SOL_SOCKET, opt, 512 * 1024)
        except OSError:
            pass


def _crc32_file(fp: Path) -> int:
    crc = 0
    with fp.open("rb") as f:
        while True:
            b = f.read(65536)
            if not b:
                break
            crc = zlib.crc32(b, crc)
    return crc & 0xFFFFFFFF


def parse_signal(val: int | str) -> int:
    if isinstance(val, bool):
        raise ValueError(f"invalid signal: {val!r}")
    if isinstance(val, int):
        return val
    if not isinstance(val, str):
        raise ValueError(f"invalid signal: {val!r}")
    s = val.strip()
    if not s:
        raise ValueError("invalid signal: empty string")
    if re.fullmatch(r"[+-]?\d+", s):
        return int(s)
    name = s.upper()
    if name.startswith("SIG") and len(name) > 3:
        name = name[3:]
    if name in SYLIXOS_SIGNALS:
        return SYLIXOS_SIGNALS[name]
    supported = ", ".join(f"{k}({v})" for k, v in SYLIXOS_SIGNALS.items())
    raise ValueError(f"unsupported signal {val!r}; expected integer or SylixOS signal name: {supported}")


def parse_size_bytes(val: int | str | None) -> int:
    if val is None:
        return 0
    if isinstance(val, bool):
        raise ValueError(f"invalid size value: {val!r}")
    if isinstance(val, int):
        if val < 0:
            raise ValueError(f"size must be non-negative: {val}")
        return val
    if not isinstance(val, str):
        raise ValueError(f"invalid size value: {val!r}")
    s = val.strip()
    if not s:
        return 0
    m = _SIZE_RE.fullmatch(s)
    if not m:
        raise ValueError(f"invalid size string: {val!r}")
    num = int(m.group(1))
    unit = (m.group(2) or "").lower()
    return num * _SIZE_MULT[unit]


def caps_names(caps: int) -> list[str]:
    return [name for bit, name in _CAP_TABLE if caps & bit]


def _encode_proc_argv(argv: list[str], cwd: str, env: list[str] | None, stack_size: int | str) -> tuple[bytearray, int]:
    stk = parse_size_bytes(stack_size)
    if stk > 0xFFFFFFFF:
        raise ValueError(f"stack_size out of range: {stack_size!r}")
    p = bytearray()
    p += proto.tlv_str(proto.TAG_PATH, argv[0])
    for a in argv:
        p += proto.tlv_str(proto.TAG_ARG, a)
    for e in (env or []):
        p += proto.tlv_str(proto.TAG_ENV, e)
    if cwd:
        p += proto.tlv_str(proto.TAG_CWD, cwd)
    return p, stk


class BoardClient:
    def __init__(self, host: str, port: int = DEFAULT_PORT, token: str = "", timeout: float | None = None, arch: str = ""):
        self.host = host
        self.port = port
        self.token = token
        self._explicit_token = bool(token)
        self.timeout = _default_client_timeout() if timeout is None else float(timeout)
        self.arch = arch
        self.sock: socket.socket | None = None
        self.seq = 0

    def _next_seq(self) -> int:
        self.seq = (self.seq + 1) & 0xFFFFFFFF
        return self.seq

    def _open_and_auth(self, timeout: float) -> None:
        sock = socket.create_connection((self.host, self.port), timeout=timeout)
        _configure_client_socket(sock, self.timeout)
        self.sock = sock
        if self.token:
            try:
                self._call(proto.OP_AUTH, proto.tlv_str(proto.TAG_TOKEN, self.token))
            except Exception:
                self.close()
                raise

    @contextmanager
    def _temp_timeout(self, timeout: float | None):
        if timeout is None:
            yield
            return
        eff = max(0.5, float(timeout))
        prev = self.timeout
        if eff == prev:
            yield
            return
        self.timeout = eff
        sock = self.sock
        if sock is not None:
            _apply_socket_timeout(sock, eff)
        try:
            yield
        finally:
            self.timeout = prev
            cur_sock = self.sock
            if cur_sock is not None:
                try:
                    _apply_socket_timeout(cur_sock, prev)
                except OSError:
                    pass

    def connect(self, auto_bootstrap: bool = True) -> None:
        saved = load_board_state(self.host)
        if not self._explicit_token:
            self.token = saved.get("token", "") if saved.get("port", DEFAULT_PORT) == self.port else ""
        cached_arch = self.arch or saved.get("arch", "")
        local_sha = local_boardd_sha256(arch=cached_arch) if cached_arch else ""
        sha_ok = (
            not local_sha
            or not saved.get("bin_sha256")
            or saved.get("bin_sha256") == local_sha
        )
        auth_denied = False
        if self.token and (not auto_bootstrap or (saved.get("port") == self.port and sha_ok)):
            try:
                self._open_and_auth(timeout=min(self.timeout, 1.5) if auto_bootstrap else self.timeout)
                return
            except proto.SydbError as exc:
                if not auto_bootstrap:
                    if self._explicit_token or exc.code != errno.EACCES:
                        raise
                    auth_denied = True
            except Exception:
                if not auto_bootstrap:
                    raise
        if not auto_bootstrap and not self._explicit_token and (not self.token or auth_denied):
            discovered = discover_board_alias(self.host, self.port, timeout=min(self.timeout, 1.5))
            if discovered is not None:
                info, _, alias_state = discovered
                self.token = str(alias_state.get("token") or "")
                alias_arch = info.get("arch") or alias_state.get("arch", "")
                save_board_state(
                    self.host,
                    {
                        "host": self.host,
                        "port": self.port,
                        "token": self.token,
                        "arch": alias_arch,
                        "remote_bin": alias_state.get("remote_bin", DEFAULT_REMOTE_BIN),
                        "bin_sha256": alias_state.get("bin_sha256", ""),
                    },
                )
                self._open_and_auth(timeout=self.timeout)
                return
        if auto_bootstrap:
            res = ensure_boardd(
                self.host,
                self.port,
                self.token if self._explicit_token else "",
                arch=self.arch,
            )
            self.token = res["token"]
            self.port = res["port"]
        self._open_and_auth(timeout=self.timeout)

    def close(self) -> None:
        if self.sock is not None:
            try:
                self.sock.close()
            finally:
                self.sock = None

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()

    def _ensure_sock(self) -> socket.socket:
        if self.sock is None:
            self.connect()
        assert self.sock is not None
        return self.sock

    def _recv_tlv(self, sock: socket.socket, fallback_prefix: str) -> list[tuple[int, bytes]]:
        rop, flags, _, rpayload = proto.recv_frame(sock)
        items = proto.decode_tlv(rpayload)
        if flags & proto.FLAG_ERROR:
            raise proto.SydbError(
                proto.tlv_get_i32(items, proto.TAG_STATUS, -1),
                proto.tlv_get_str(items, proto.TAG_ERRMSG, f"{fallback_prefix} (0x{rop:02x})"),
            )
        return items

    def _call(self, op: int, payload: bytes = b"", timeout: float | None = None) -> list[tuple[int, bytes]]:
        sock = self._ensure_sock()
        seq = self._next_seq()
        restore = False
        if timeout is not None:
            eff = max(0.5, float(timeout))
            if eff != self.timeout:
                _apply_socket_timeout(sock, eff)
                restore = True
        try:
            proto.send_frame(sock, op, seq, payload)
            rop, flags, _, rpayload = proto.recv_frame(sock)
        finally:
            if restore and self.sock is sock:
                try:
                    _apply_socket_timeout(sock, self.timeout)
                except OSError:
                    pass
        items = proto.decode_tlv(rpayload)
        if flags & proto.FLAG_ERROR:
            code = proto.tlv_get_i32(items, proto.TAG_STATUS, -1)
            msg = proto.tlv_get_str(items, proto.TAG_ERRMSG, f"op 0x{rop:02x} failed")
            if rop == proto.OP_LEASE and code == errno.EBUSY and proto.tlv_get_u8(items, proto.TAG_LEASE_ACTIVE):
                holder = proto.tlv_get_str(items, proto.TAG_LEASE_OWNER)
                lid = proto.tlv_get_str(items, proto.TAG_LEASE_ID)
                rem_ms = proto.tlv_get_u64(items, proto.TAG_LEASE_EXPIRES_MS)
                note = proto.tlv_get_str(items, proto.TAG_LEASE_NOTE)
                details = [f"owner={holder}", f"lease_id={lid}", f"expires_ms={rem_ms}"]
                if note:
                    details.append(f"note={note}")
                msg = f"{msg} ({', '.join(details)})"
            raise proto.SydbError(code, msg)
        return items

    def ping(self) -> dict:
        items = self._call(proto.OP_PING)
        caps = proto.tlv_get_u32(items, proto.TAG_CAPS)
        return {
            "version": proto.tlv_get_u32(items, proto.TAG_VERSION),
            "arch": proto.tlv_get_str(items, proto.TAG_ARCH),
            "pid": proto.tlv_get_u32(items, proto.TAG_PID),
            "caps": caps,
            "caps_names": caps_names(caps),
            "instance_id": proto.tlv_get_str(items, proto.TAG_INSTANCE_ID),
        }

    def mem_info(self) -> dict:
        items = self._call(proto.OP_MEM_INFO)
        page_size = proto.tlv_get_u64(items, proto.TAG_MEM_PAGE_SIZE)
        phys_total = proto.tlv_get_u64(items, proto.TAG_MEM_PHYS_TOTAL)
        phys_free = proto.tlv_get_u64(items, proto.TAG_MEM_PHYS_FREE)
        kern_total = proto.tlv_get_u64(items, proto.TAG_MEM_KERN_TOTAL)
        kern_free = proto.tlv_get_u64(items, proto.TAG_MEM_KERN_FREE)
        return {
            "page_size": page_size,
            "phys": {
                "total": phys_total,
                "used": max(0, phys_total - phys_free),
                "free": phys_free,
            },
            "kern": {
                "total": kern_total,
                "used": max(0, kern_total - kern_free),
                "free": kern_free,
            },
            "elapsed_us": proto.tlv_get_u64(items, proto.TAG_ELAPSED_US),
        }

    def lease(
        self,
        action: str,
        owner: str = "",
        lease_id: str = "",
        note: str = "",
        ttl_ms: int = 60000,
    ) -> dict:
        p = bytearray()
        p += proto.tlv_str(proto.TAG_LEASE_ACTION, action)
        if owner:
            p += proto.tlv_str(proto.TAG_LEASE_OWNER, owner)
        if lease_id:
            p += proto.tlv_str(proto.TAG_LEASE_ID, lease_id)
        if note:
            p += proto.tlv_str(proto.TAG_LEASE_NOTE, note)
        if ttl_ms > 0:
            p += proto.tlv_u32(proto.TAG_LEASE_TTL_MS, ttl_ms)
        items = self._call(proto.OP_LEASE, bytes(p))
        return {
            "active": bool(proto.tlv_get_u8(items, proto.TAG_LEASE_ACTIVE)),
            "lease_id": proto.tlv_get_str(items, proto.TAG_LEASE_ID),
            "owner": proto.tlv_get_str(items, proto.TAG_LEASE_OWNER),
            "note": proto.tlv_get_str(items, proto.TAG_LEASE_NOTE),
            "ttl_ms": proto.tlv_get_u32(items, proto.TAG_LEASE_TTL_MS),
            "expires_ms": proto.tlv_get_u64(items, proto.TAG_LEASE_EXPIRES_MS),
            "expires_us": proto.tlv_get_u64(items, proto.TAG_LEASE_EXPIRES_US),
        }

    def _read_proc_texts(self, paths: list[str], max_bytes: int = 4096) -> dict[str, str]:
        out: dict[str, str] = {}
        if not paths:
            return out
        fallback = False
        for i in range(0, len(paths), 64):
            chunk = paths[i:i + 64]
            try:
                entries = self.read_many(chunk, max_bytes=max_bytes)
            except proto.SydbError:
                fallback = True
                break
            for ent in entries:
                p = ent.get("path", "")
                if p and ent.get("status", 0) == 0:
                    raw = ent.get("data", b"")
                    out[p] = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
        if not fallback:
            return out
        for p in paths:
            if p in out:
                continue
            try:
                res = self.read_file(p, max_bytes=max_bytes)
                raw = res.get("data", b"")
                out[p] = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
            except (proto.SydbError, ValueError):
                pass
        return out

    def cleanup_stale_boardd(self, remote_bin: str = "", self_pid: int = 0) -> list[int]:
        saved = load_board_state(self.host)
        target_bin = posixpath.normpath(remote_bin or saved.get("remote_bin") or DEFAULT_REMOTE_BIN)
        info = self.ping()
        cur_pid = int(self_pid) if self_pid > 0 else int(info.get("pid", 0))
        if cur_pid <= 0:
            return []
        use_match = target_bin if (info.get("caps", 0) & proto.CAP_KILL_MATCH) else ""
        listed = self.list_dir("/proc", max_depth=1)
        cand_pids = sorted({
            int(name)
            for ent in listed.get("entries", [])
            for name in (posixpath.basename(ent.get("path", "").rstrip("/")),)
            if ent.get("is_dir") and name.isdigit() and int(name) > 0 and int(name) != cur_pid
        })
        if not cand_pids:
            return []
        paths: list[str] = []
        for p in cand_pids:
            paths.append(f"/proc/{p}/cmdline")
            paths.append(f"/proc/{p}/state")
        texts = self._read_proc_texts(paths, max_bytes=4096)
        stale_pids: list[int] = []
        for p in cand_pids:
            st_text = texts.get(f"/proc/{p}/state", "")
            if st_text and _PROC_ZOMBIE_RE.search(st_text):
                continue
            cmd_text = texts.get(f"/proc/{p}/cmdline", "")
            if is_matching_boardd_cmdline(cmd_text, target_bin):
                stale_pids.append(p)
        if not stale_pids:
            return []
        signaled: list[int] = []
        for p in stale_pids:
            try:
                self.proc_kill(p, sig=15, match=use_match, pgroup=False)
                signaled.append(p)
            except proto.SydbError:
                pass
        remaining = list(signaled)
        deadline = time.monotonic() + 0.5
        while remaining and time.monotonic() < deadline:
            time.sleep(0.05)
            next_rem: list[int] = []
            for p in remaining:
                try:
                    self.proc_kill(p, sig=0, match=use_match, pgroup=False)
                    next_rem.append(p)
                except proto.SydbError:
                    pass
            remaining = next_rem
        for p in remaining:
            try:
                self.proc_kill(p, sig=9, match=use_match, pgroup=False)
            except proto.SydbError:
                pass
        return signaled

    def _apply_ws_skipped(self, res: dict, items: list[tuple[int, bytes]]) -> None:
        ws_skipped = proto.tlv_get_u32(items, proto.TAG_WS_SKIPPED, 0)
        skipped: list[dict] = []
        for raw in proto.tlv_all(items, proto.TAG_ENTRY):
            ei = proto.decode_tlv(raw)
            pids = [struct.unpack(">I", v)[0] for v in proto.tlv_all(ei, proto.TAG_PID) if len(v) == 4]
            pid_count = proto.tlv_get_u32(ei, proto.TAG_COUNT, len(pids))
            ent: dict = {
                "id": proto.tlv_get_str(ei, proto.TAG_WS_ID),
                "path": proto.tlv_get_str(ei, proto.TAG_PATH),
                "pids": pids,
                "pid_count": pid_count,
                "reason": proto.tlv_get_str(ei, proto.TAG_ERRMSG),
            }
            mod = proto.tlv_get_str(ei, proto.TAG_MODULE)
            if mod:
                ent["module"] = mod
            skipped.append(ent)
        total_skipped = max(ws_skipped, len(skipped))
        if total_skipped <= 0:
            return
        res["workspaces_skipped"] = total_skipped
        res["skipped"] = skipped
        parts = []
        for ent in skipped:
            label = ent["id"] or ent["path"]
            if ent["pids"]:
                pids_txt = ",".join(str(p) for p in ent["pids"])
                if ent.get("module"):
                    parts.append(f"{label} (pids={pids_txt}, module={ent['module']})")
                else:
                    parts.append(f"{label} (pids={pids_txt})")
            elif ent["reason"]:
                parts.append(f"{label} ({ent['reason']})")
            else:
                parts.append(label)
        detail = "; ".join(parts) if parts else f"{total_skipped} workspace(s)"
        res["warning"] = (
            f"skipped removing {total_skipped} workspace(s) to avoid ramfs st_ino reuse corruption: "
            f"{detail}; kill the holding process(es) or use 'tmp rm --force' to override."
        )

    def shutdown(self, keep_files: bool = False) -> dict:
        cleaned_stale_pids: list[int] = []
        try:
            cleaned_stale_pids = self.cleanup_stale_boardd()
        except (proto.SydbError, ValueError):
            cleaned_stale_pids = []
        payload = proto.tlv_u8(proto.TAG_KEEP_FILES, 1 if keep_files else 0)
        items = self._call(proto.OP_SHUTDOWN, payload)
        self.close()
        clear_board_state(self.host)
        res: dict = {
            "ok": True,
            "keep_files": bool(keep_files),
            "removed": proto.tlv_get_u32(items, proto.TAG_COUNT),
            "workspaces_removed": proto.tlv_get_u32(items, proto.TAG_WS_REMOVED),
            "kprobe_unloaded": bool(proto.tlv_get_u8(items, proto.TAG_KPROBE_UNLOADED)),
            "cleaned_stale_pids": cleaned_stale_pids,
        }
        self._apply_ws_skipped(res, items)
        return res

    def ws_create(self, ws_id: str = "") -> dict:
        p = proto.tlv_str(proto.TAG_WS_ID, ws_id) if ws_id else b""
        items = self._call(proto.OP_WS_CREATE, p)
        return {
            "id": proto.tlv_get_str(items, proto.TAG_WS_ID),
            "path": proto.tlv_get_str(items, proto.TAG_PATH),
            "root": proto.tlv_get_str(items, proto.TAG_WS_ROOT),
        }

    def ws_list(self) -> list[dict]:
        items = self._call(proto.OP_WS_LIST)
        out = []
        for raw in proto.tlv_all(items, proto.TAG_ENTRY):
            ei = proto.decode_tlv(raw)
            out.append({
                "id": proto.tlv_get_str(ei, proto.TAG_WS_ID),
                "path": proto.tlv_get_str(ei, proto.TAG_PATH),
                "exists": bool(proto.tlv_get_u8(ei, proto.TAG_EXISTS)),
            })
        return out

    def ws_rm(self, ws_id: str = "", remove_all: bool = False, force: bool = False) -> dict:
        p = bytearray()
        if remove_all:
            p += proto.tlv_u8(proto.TAG_ALL, 1)
        elif ws_id:
            p += proto.tlv_str(proto.TAG_WS_ID, ws_id)
        if force:
            p += proto.tlv_u8(proto.TAG_FORCE, 1)
        items = self._call(proto.OP_WS_RM, bytes(p))
        res: dict = {
            "removed": proto.tlv_get_u32(items, proto.TAG_COUNT),
            "workspaces_removed": proto.tlv_get_u32(items, proto.TAG_WS_REMOVED),
            "root": proto.tlv_get_str(items, proto.TAG_WS_ROOT),
        }
        self._apply_ws_skipped(res, items)
        return res

    def stat(self, paths: list[str], want_crc32: bool = False, want_sha256: bool = False) -> list[dict]:
        p = bytearray()
        if want_crc32:
            p += proto.tlv_u8(proto.TAG_WANT_CRC32, 1)
        if want_sha256:
            p += proto.tlv_u8(proto.TAG_WANT_SHA256, 1)
        for path in paths:
            p += proto.tlv_str(proto.TAG_PATH, path)
        items = self._call(proto.OP_STAT, bytes(p))
        out = []
        for raw in proto.tlv_all(items, proto.TAG_ENTRY):
            ei = proto.decode_tlv(raw)
            entry = {
                "path": proto.tlv_get_str(ei, proto.TAG_PATH),
                "exists": bool(proto.tlv_get_u8(ei, proto.TAG_EXISTS)),
            }
            if entry["exists"]:
                entry["is_dir"] = bool(proto.tlv_get_u8(ei, proto.TAG_IS_DIR))
                entry["mode"] = oct(proto.tlv_get_u32(ei, proto.TAG_MODE))
                entry["size"] = proto.tlv_get_u64(ei, proto.TAG_SIZE)
                entry["mtime"] = proto.tlv_get_u64(ei, proto.TAG_MTIME)
                crc = proto.tlv_first(ei, proto.TAG_CRC32)
                if crc is not None:
                    entry["crc32"] = f"{struct.unpack('>I', crc)[0]:08x}"
                sha = proto.tlv_first(ei, proto.TAG_SHA256)
                if sha is not None:
                    entry["sha256"] = sha.hex()
            else:
                entry["errno"] = proto.tlv_get_i32(ei, proto.TAG_STATUS)
            out.append(entry)
        return out

    def list_dir(self, path: str, max_depth: int = 1, glob: str = "") -> dict:
        p = proto.tlv_str(proto.TAG_PATH, path) + proto.tlv_u32(proto.TAG_MAX_DEPTH, max_depth)
        if glob:
            p += proto.tlv_str(proto.TAG_GLOB, glob)
        items = self._call(proto.OP_LIST, p)
        entries = []
        for raw in proto.tlv_all(items, proto.TAG_ENTRY):
            ei = proto.decode_tlv(raw)
            entries.append({
                "path": proto.tlv_get_str(ei, proto.TAG_PATH),
                "is_dir": bool(proto.tlv_get_u8(ei, proto.TAG_IS_DIR)),
                "mode": oct(proto.tlv_get_u32(ei, proto.TAG_MODE)),
                "size": proto.tlv_get_u64(ei, proto.TAG_SIZE),
                "mtime": proto.tlv_get_u64(ei, proto.TAG_MTIME),
            })
        return {
            "entries": entries,
            "count": proto.tlv_get_u32(items, proto.TAG_COUNT),
            "truncated": bool(proto.tlv_get_u8(items, proto.TAG_TRUNCATED)),
        }

    def read_file(
        self,
        path: str,
        offset: int | None = None,
        length: int | None = None,
        start_line: int | None = None,
        end_line: int | None = None,
        tail_lines: int | None = None,
        max_bytes: int = 262144,
        timeout: float | None = None,
    ) -> dict:
        p = bytearray(proto.tlv_str(proto.TAG_PATH, path))
        if offset is not None:
            p += proto.tlv_u64(proto.TAG_OFFSET, offset)
        if length is not None:
            p += proto.tlv_u64(proto.TAG_LENGTH, length)
        if start_line is not None:
            p += proto.tlv_u32(proto.TAG_START_LINE, start_line)
        if end_line is not None:
            p += proto.tlv_u32(proto.TAG_END_LINE, end_line)
        if tail_lines is not None:
            p += proto.tlv_u32(proto.TAG_TAIL_LINES, tail_lines)
        p += proto.tlv_u32(proto.TAG_MAX_BYTES, max_bytes)
        items = self._call(proto.OP_READ, bytes(p)) if timeout is None else self._call(proto.OP_READ, bytes(p), timeout=timeout)
        data = proto.tlv_first(items, proto.TAG_DATA) or b""
        return {
            "size": proto.tlv_get_u64(items, proto.TAG_SIZE),
            "total_lines": proto.tlv_get_u32(items, proto.TAG_TOTAL_LINES),
            "truncated": bool(proto.tlv_get_u8(items, proto.TAG_TRUNCATED)),
            "data": data,
        }

    def read_many(self, paths: list[str], max_bytes: int = 65536) -> list[dict]:
        if not paths:
            return []
        p = bytearray()
        p += proto.tlv_u32(proto.TAG_MAX_BYTES, max_bytes)
        for path in paths:
            p += proto.tlv_str(proto.TAG_PATH, path)
        items = self._call(proto.OP_READ_MANY, bytes(p))
        out = []
        for raw in proto.tlv_all(items, proto.TAG_ENTRY):
            ei = proto.decode_tlv(raw)
            out.append({
                "path": proto.tlv_get_str(ei, proto.TAG_PATH),
                "status": proto.tlv_get_i32(ei, proto.TAG_STATUS, 0),
                "truncated": bool(proto.tlv_get_u8(ei, proto.TAG_TRUNCATED)),
                "data": proto.tlv_first(ei, proto.TAG_DATA) or b"",
            })
        return out

    def grep(
        self,
        path: str,
        pattern: str,
        ignore_case: bool = False,
        context: int = 0,
        max_matches: int = 200,
        max_bytes: int = 262144,
        file_glob: str = "",
    ) -> dict:
        p = bytearray()
        p += proto.tlv_str(proto.TAG_PATH, path)
        p += proto.tlv_str(proto.TAG_PATTERN, pattern)
        if ignore_case:
            p += proto.tlv_u8(proto.TAG_IGNORE_CASE, 1)
        if context > 0:
            p += proto.tlv_u32(proto.TAG_CONTEXT, context)
        p += proto.tlv_u32(proto.TAG_MAX_MATCHES, max_matches)
        p += proto.tlv_u32(proto.TAG_MAX_BYTES, max_bytes)
        if file_glob:
            p += proto.tlv_str(proto.TAG_FILE_GLOB, file_glob)
        items = self._call(proto.OP_GREP, bytes(p))
        return {
            "matches": proto.tlv_get_u32(items, proto.TAG_MATCH_COUNT),
            "truncated": bool(proto.tlv_get_u8(items, proto.TAG_TRUNCATED)),
            "output": (proto.tlv_first(items, proto.TAG_DATA) or b"").decode("utf-8", errors="replace"),
        }

    def write_file(
        self,
        path: str,
        data: bytes,
        mode: int | None = None,
        atomic: bool = True,
        append: bool = False,
    ) -> dict:
        p = bytearray()
        p += proto.tlv_str(proto.TAG_PATH, path)
        p += proto.tlv_u8(proto.TAG_ATOMIC, 1 if atomic else 0)
        p += proto.tlv_u8(proto.TAG_APPEND, 1 if append else 0)
        if mode is not None:
            p += proto.tlv_u32(proto.TAG_MODE, mode)
        p += proto.tlv_raw(proto.TAG_DATA, data)
        items = self._call(proto.OP_WRITE, bytes(p))
        return {"size": proto.tlv_get_u64(items, proto.TAG_SIZE)}

    def patch_file(
        self,
        path: str,
        old_text: str,
        new_text: str,
        replace_all: bool = False,
        mode: int | None = None,
    ) -> dict:
        p = bytearray()
        p += proto.tlv_str(proto.TAG_PATH, path)
        p += proto.tlv_str(proto.TAG_OLD_TEXT, old_text)
        p += proto.tlv_str(proto.TAG_NEW_TEXT, new_text)
        p += proto.tlv_u8(proto.TAG_REPLACE_ALL, 1 if replace_all else 0)
        if mode is not None:
            p += proto.tlv_u32(proto.TAG_MODE, mode)
        items = self._call(proto.OP_WRITE, bytes(p))
        return {
            "replaced": proto.tlv_get_u32(items, proto.TAG_REPLACED),
            "size": proto.tlv_get_u64(items, proto.TAG_SIZE),
        }

    def rm(self, paths: list[str], recursive: bool = False, timeout: float | None = None) -> dict:
        p = bytearray()
        if recursive:
            p += proto.tlv_u8(proto.TAG_RECURSIVE, 1)
        for path in paths:
            p += proto.tlv_str(proto.TAG_PATH, path)
        items = self._call(proto.OP_RM, bytes(p)) if timeout is None else self._call(proto.OP_RM, bytes(p), timeout=timeout)
        return {
            "removed": proto.tlv_get_u32(items, proto.TAG_COUNT),
            "elapsed_us": proto.tlv_get_u64(items, proto.TAG_ELAPSED_US),
        }

    def mkdir(self, path: str | list[str] = "", mode: int = 0o755, paths: list[str] | None = None) -> dict:
        if paths is not None:
            targets = list(paths)
        elif isinstance(path, (list, tuple)):
            targets = list(path)
        elif path:
            targets = [path]
        else:
            targets = []
        if not targets:
            raise ValueError("missing path")
        p = bytearray()
        for t in targets:
            p += proto.tlv_str(proto.TAG_PATH, t)
        p += proto.tlv_u32(proto.TAG_MODE, mode)
        items = self._call(proto.OP_MKDIR, bytes(p))
        return {"ok": True, "count": proto.tlv_get_u32(items, proto.TAG_COUNT, len(targets))}

    def mv(self, src: str, dst: str) -> dict:
        p = proto.tlv_str(proto.TAG_PATH, src) + proto.tlv_str(proto.TAG_DST_PATH, dst)
        self._call(proto.OP_MV, p)
        return {"ok": True}

    def chmod(self, path: str, mode: int) -> dict:
        p = proto.tlv_str(proto.TAG_PATH, path) + proto.tlv_u32(proto.TAG_MODE, mode)
        self._call(proto.OP_CHMOD, p)
        return {"ok": True}

    def put_file(
        self,
        local_path: str | Path,
        remote_path: str,
        mode: int | None = None,
        atomic: bool = True,
        want_sha256: bool = False,
        timeout: float | None = None,
    ) -> dict:
        lp = Path(local_path)
        st = lp.stat()
        size = st.st_size
        if mode is None:
            mode = st.st_mode & 0o777
        with self._temp_timeout(timeout):
            sock = self._ensure_sock()
            seq = self._next_seq()
            p = bytearray()
            p += proto.tlv_str(proto.TAG_PATH, remote_path)
            p += proto.tlv_u64(proto.TAG_SIZE, size)
            p += proto.tlv_u32(proto.TAG_MODE, mode)
            p += proto.tlv_u8(proto.TAG_ATOMIC, 1 if atomic else 0)
            p += proto.tlv_u8(proto.TAG_WANT_SHA256, 1 if want_sha256 else 0)
            proto.send_frame(sock, proto.OP_PUT_FILE, seq, bytes(p))
            with lp.open("rb") as f:
                while True:
                    chunk = f.read(proto.STREAM_CHUNK)
                    if not chunk:
                        break
                    proto.send_frame(sock, proto.OP_DATA, seq, chunk)
            items = self._recv_tlv(sock, "put failed")
        res = {
            "size": proto.tlv_get_u64(items, proto.TAG_SIZE),
            "crc32": f"{proto.tlv_get_u32(items, proto.TAG_CRC32):08x}",
            "elapsed_us": proto.tlv_get_u64(items, proto.TAG_ELAPSED_US),
        }
        sha = proto.tlv_first(items, proto.TAG_SHA256)
        if sha is not None:
            res["sha256"] = sha.hex()
        return res

    def get_file(
        self,
        remote_path: str,
        local_path: str | Path,
        offset: int = 0,
        length: int | None = None,
        want_sha256: bool = False,
        timeout: float | None = None,
    ) -> dict:
        with self._temp_timeout(timeout):
            sock = self._ensure_sock()
            seq = self._next_seq()
            p = bytearray()
            p += proto.tlv_str(proto.TAG_PATH, remote_path)
            p += proto.tlv_u64(proto.TAG_OFFSET, offset)
            if length is not None:
                p += proto.tlv_u64(proto.TAG_LENGTH, length)
            p += proto.tlv_u8(proto.TAG_WANT_SHA256, 1 if want_sha256 else 0)
            proto.send_frame(sock, proto.OP_GET_FILE, seq, bytes(p))

            mitems = self._recv_tlv(sock, "get failed")
            expected = proto.tlv_get_u64(mitems, proto.TAG_SIZE)
            lp = Path(local_path)
            lp.parent.mkdir(parents=True, exist_ok=True)
            got = 0
            with lp.open("wb") as f:
                while got < expected:
                    dop, dflags, _, dpayload = proto.recv_frame(sock)
                    if dflags & proto.FLAG_ERROR or dop != proto.OP_DATA:
                        raise proto.SydbError(-1, "unexpected stream frame during get")
                    f.write(dpayload)
                    got += len(dpayload)
            titems = self._recv_tlv(sock, "get tail failed")
        res = {
            "size": proto.tlv_get_u64(titems, proto.TAG_SIZE),
            "crc32": f"{proto.tlv_get_u32(titems, proto.TAG_CRC32):08x}",
        }
        sha = proto.tlv_first(titems, proto.TAG_SHA256)
        if sha is not None:
            res["sha256"] = sha.hex()
        return res

    def _collect_remote_files(self, remote_dir: str) -> list[str]:
        base = remote_dir.rstrip("/")
        listed = self.list_dir(remote_dir, max_depth=32)
        if not listed.get("truncated"):
            return [
                ent.get("path", "")
                for ent in listed.get("entries", [])
                if not ent.get("is_dir") and ent.get("path")
            ]
        rels: list[str] = []
        queue: list[str] = [""]
        while queue:
            cur_rel = queue.pop(0)
            cur_path = f"{base}/{cur_rel}" if cur_rel else (base or "/")
            try:
                sub = self.list_dir(cur_path, max_depth=1)
            except proto.SydbError:
                continue
            for ent in sub.get("entries", []):
                name = ent.get("path", "")
                if not name:
                    continue
                full_rel = f"{cur_rel}/{name}" if cur_rel else name
                if ent.get("is_dir"):
                    queue.append(full_rel)
                else:
                    rels.append(full_rel)
        return rels

    def _send_bundle_batch(self, remote_dir: str, batch: list[tuple[bytes, Path, int, int]]) -> tuple[int, int, int]:
        stream_size = sum(12 + len(rb) + size for rb, _, size, _ in batch)
        sock = self._ensure_sock()
        seq = self._next_seq()
        hp = proto.tlv_str(proto.TAG_PATH, remote_dir) + proto.tlv_u64(proto.TAG_SIZE, stream_size)
        proto.send_frame(sock, proto.OP_PUT_BUNDLE, seq, hp)

        buf = bytearray()

        def flush_chunk(force: bool = False):
            while len(buf) >= proto.STREAM_CHUNK or (force and len(buf) > 0):
                n = min(len(buf), proto.STREAM_CHUNK)
                proto.send_frame(sock, proto.OP_DATA, seq, bytes(buf[:n]))
                del buf[:n]

        for rb, fp, size, mode in batch:
            buf += struct.pack(">III", mode, len(rb), size)
            buf += rb
            flush_chunk(False)
            with fp.open("rb") as f:
                while True:
                    chunk = f.read(65536)
                    if not chunk:
                        break
                    buf += chunk
                    flush_chunk(False)
        flush_chunk(True)

        items = self._recv_tlv(sock, "bundle failed")
        return (
            proto.tlv_get_u32(items, proto.TAG_COUNT),
            stream_size,
            proto.tlv_get_u64(items, proto.TAG_ELAPSED_US),
        )

    def sync_dir(
        self,
        local_dir: str | Path,
        remote_dir: str,
        delete: bool = False,
        timeout: float | None = None,
        batch_files: int = SYNC_BUNDLE_MAX_FILES,
        batch_bytes: int = SYNC_BUNDLE_MAX_BYTES,
    ) -> dict:
        root = Path(local_dir)
        if not root.is_dir():
            raise NotADirectoryError(str(root))
        files: list[tuple[str, Path, int, int]] = []
        for cur, dirs, names in os.walk(root):
            dirs.sort()
            names.sort()
            for name in names:
                fp = Path(cur) / name
                if not fp.is_file():
                    continue
                rel = fp.relative_to(root).as_posix()
                st = fp.stat()
                files.append((rel, fp, st.st_size, st.st_mode & 0o777))

        eff_timeout = float(timeout) if timeout is not None else max(self.timeout, DEFAULT_SYNC_TIMEOUT)
        max_files = max(1, int(batch_files))
        max_bytes = max(1, int(batch_bytes))

        with self._temp_timeout(eff_timeout):
            remote_missing = False
            try:
                rstat = self.stat([remote_dir])
                if len(rstat) == 1 and rstat[0].get("exists") is False:
                    remote_missing = True
            except proto.SydbError:
                remote_missing = False

            deleted = 0
            if delete and not remote_missing:
                local_rels = {rel for rel, _, _, _ in files}
                base = remote_dir.rstrip("/")
                extra: list[str] = []
                try:
                    for rel in self._collect_remote_files(remote_dir):
                        if rel not in local_rels:
                            extra.append(f"{base}/{rel}")
                except proto.SydbError:
                    extra = []
                for start in range(0, len(extra), SYNC_DELETE_BATCH):
                    chunk = extra[start:start + SYNC_DELETE_BATCH]
                    self.rm(chunk, recursive=False)
                    deleted += len(chunk)

            if remote_missing:
                need_indices = list(range(len(files)))
            else:
                need_indices = []
                for start in range(0, len(files), SYNC_CHECK_BATCH):
                    chunk = files[start:start + SYNC_CHECK_BATCH]
                    check_p = bytearray(proto.tlv_str(proto.TAG_PATH, remote_dir))
                    for rel, fp, size, _ in chunk:
                        crc = _crc32_file(fp)
                        entry = struct.pack(">QI", size, crc) + rel.encode("utf-8")
                        check_p += proto.tlv_raw(proto.TAG_ENTRY, entry)
                    citems = self._call(proto.OP_SYNC_CHECK, bytes(check_p))
                    for v in proto.tlv_all(citems, proto.TAG_INDEX):
                        need_indices.append(start + struct.unpack(">I", v)[0])

            if not need_indices:
                return {"total": len(files), "uploaded": 0, "skipped": len(files), "deleted": deleted, "elapsed_us": 0}

            base = remote_dir.rstrip("/")
            uploaded = 0
            total_bytes = 0
            total_elapsed_us = 0
            batches = 0
            cur_batch: list[tuple[bytes, Path, int, int]] = []
            cur_bytes = 0

            for idx in need_indices:
                rel, fp, size, mode = files[idx]
                if size > 0xFFFFFFFF:
                    rput = self.put_file(fp, f"{base}/{rel}", mode=mode)
                    uploaded += 1
                    total_bytes += int(rput.get("size", size))
                    total_elapsed_us += int(rput.get("elapsed_us", 0))
                    continue
                rb = rel.encode("utf-8")
                rec_bytes = 12 + len(rb) + size
                if cur_batch and (len(cur_batch) >= max_files or (cur_bytes + rec_bytes) > max_bytes):
                    cnt, bbytes, belapsed = self._send_bundle_batch(remote_dir, cur_batch)
                    uploaded += cnt
                    total_bytes += bbytes
                    total_elapsed_us += belapsed
                    batches += 1
                    cur_batch = []
                    cur_bytes = 0
                cur_batch.append((rb, fp, size, mode))
                cur_bytes += rec_bytes

            if cur_batch:
                cnt, bbytes, belapsed = self._send_bundle_batch(remote_dir, cur_batch)
                uploaded += cnt
                total_bytes += bbytes
                total_elapsed_us += belapsed
                batches += 1

        return {
            "total": len(files),
            "uploaded": uploaded,
            "skipped": len(files) - len(need_indices),
            "deleted": deleted,
            "bytes": total_bytes,
            "batches": batches,
            "elapsed_us": total_elapsed_us,
        }

    def _add_filter(self, p: bytearray, grep: str, ignore_case: bool, head: int, tail: int, max_bytes: int):
        if grep:
            p += proto.tlv_str(proto.TAG_GREP, grep)
        if ignore_case:
            p += proto.tlv_u8(proto.TAG_IGNORE_CASE, 1)
        if head > 0:
            p += proto.tlv_u32(proto.TAG_HEAD_LINES, head)
        if tail > 0:
            p += proto.tlv_u32(proto.TAG_TAIL_LINES, tail)
        if max_bytes > 0:
            p += proto.tlv_u32(proto.TAG_MAX_BYTES, max_bytes)

    def _apply_exit_meta(self, res: dict, items: list[tuple[int, bytes]], alive: bool = False) -> None:
        if alive:
            return
        if res["exit_code"] == -1 and res["signal"] > 0:
            res["exit_code"] = 128 + res["signal"]
        raw_v = proto.tlv_first(items, proto.TAG_RAW_STATUS)
        raw_status: int | None = None
        if raw_v is not None and len(raw_v) == 4:
            raw_status = struct.unpack(">i", raw_v)[0]
            res["raw_status"] = raw_status
        exit_flags = proto.tlv_get_u32(items, proto.TAG_EXIT_FLAGS, 0)
        if exit_flags & proto.EXIT_FLAG_RECOVERED:
            res["exit_status_recovered"] = True
            if raw_status is not None:
                res["raw_exit_code"] = raw_status & 0xFF
                res["raw_signal"] = (raw_status >> 8) & 0xFF
            if exit_flags & proto.EXIT_FLAG_GO_ELF:
                res["go_elf"] = True
        elif exit_flags & proto.EXIT_FLAG_SIGKILL_AMBIGUOUS:
            res["vproc_sigkill_ambiguous"] = True
            if raw_status is not None:
                res["raw_exit_code"] = raw_status & 0xFF
                res["raw_signal"] = (raw_status >> 8) & 0xFF
            is_go = bool(exit_flags & proto.EXIT_FLAG_GO_ELF)
            res["go_elf"] = is_go
            if is_go:
                res["warning"] = (
                    "raw_status=0x0901 is ambiguous on SylixOS under LW_VPROC_EXIT_FORCE "
                    "(Go runtime forces it): could be exit(1) (including SIGTERM mapped to exit(1)) "
                    "with SIGKILL signal taint from worker teardown, or a real external SIGKILL."
                )
            else:
                res["warning"] = (
                    "raw_status=0x0901 is ambiguous on SylixOS under LW_VPROC_EXIT_FORCE: "
                    "could be exit(1) with SIGKILL signal taint from worker teardown, "
                    "or a real external SIGKILL."
                )
        elif exit_flags & proto.EXIT_FLAG_GO_ELF:
            res["go_elf"] = True

    def exec_cmd(
        self,
        argv: list[str],
        cwd: str = "",
        env: list[str] | None = None,
        stdin_data: bytes = b"",
        timeout_ms: int = 30000,
        grep: str = "",
        ignore_case: bool = False,
        head_lines: int = 0,
        tail_lines: int = 0,
        max_bytes: int = 262144,
        stack_size: int | str = 0,
    ) -> dict:
        if not argv:
            raise ValueError("empty command")
        p, stk = _encode_proc_argv(argv, cwd, env, stack_size)
        if stdin_data:
            p += proto.tlv_raw(proto.TAG_STDIN, stdin_data)
        p += proto.tlv_u32(proto.TAG_TIMEOUT_MS, timeout_ms)
        if stk > 0:
            p += proto.tlv_u32(proto.TAG_STACK_SIZE, stk)
        self._add_filter(p, grep, ignore_case, head_lines, tail_lines, max_bytes)
        items = self._call(proto.OP_EXEC, bytes(p), timeout=max(self.timeout, timeout_ms / 1000.0 + 10.0))
        res = {
            "pid": proto.tlv_get_u32(items, proto.TAG_PID),
            "exit_code": proto.tlv_get_i32(items, proto.TAG_EXIT_CODE),
            "signal": proto.tlv_get_i32(items, proto.TAG_SIGNAL),
            "timed_out": bool(proto.tlv_get_u8(items, proto.TAG_TIMED_OUT)),
            "stdout_truncated": bool(proto.tlv_get_u8(items, proto.TAG_STDOUT_TRUNC)),
            "stderr_truncated": bool(proto.tlv_get_u8(items, proto.TAG_STDERR_TRUNC)),
            "stdout": (proto.tlv_first(items, proto.TAG_STDOUT) or b"").decode("utf-8", errors="replace"),
            "stderr": (proto.tlv_first(items, proto.TAG_STDERR) or b"").decode("utf-8", errors="replace"),
            "elapsed_us": proto.tlv_get_u64(items, proto.TAG_ELAPSED_US),
        }
        self._apply_exit_meta(res, items, alive=False)
        return res

    def shell_cmd(
        self,
        cmd: str,
        timeout_ms: int = 5000,
        grep: str = "",
        ignore_case: bool = False,
        head_lines: int = 0,
        tail_lines: int = 0,
        max_bytes: int = 262144,
    ) -> dict:
        p = bytearray()
        p += proto.tlv_str(proto.TAG_CMD, cmd)
        p += proto.tlv_u32(proto.TAG_TIMEOUT_MS, timeout_ms)
        self._add_filter(p, grep, ignore_case, head_lines, tail_lines, max_bytes)
        items = self._call(proto.OP_SHELL, bytes(p), timeout=max(self.timeout, timeout_ms / 1000.0 + 10.0))
        return {
            "exit_code": proto.tlv_get_i32(items, proto.TAG_EXIT_CODE),
            "timed_out": bool(proto.tlv_get_u8(items, proto.TAG_TIMED_OUT)),
            "stdout_truncated": bool(proto.tlv_get_u8(items, proto.TAG_STDOUT_TRUNC)),
            "stderr_truncated": bool(proto.tlv_get_u8(items, proto.TAG_STDERR_TRUNC)),
            "stdout": (proto.tlv_first(items, proto.TAG_STDOUT) or b"").decode("utf-8", errors="replace"),
            "stderr": (proto.tlv_first(items, proto.TAG_STDERR) or b"").decode("utf-8", errors="replace"),
            "elapsed_us": proto.tlv_get_u64(items, proto.TAG_ELAPSED_US),
        }

    def proc_spawn(
        self,
        argv: list[str],
        cwd: str = "",
        env: list[str] | None = None,
        log_path: str = "",
        stack_size: int | str = 0,
    ) -> dict:
        p, stk = _encode_proc_argv(argv, cwd, env, stack_size)
        if log_path:
            p += proto.tlv_str(proto.TAG_LOG_PATH, log_path)
        if stk > 0:
            p += proto.tlv_u32(proto.TAG_STACK_SIZE, stk)
        items = self._call(proto.OP_PROC_SPAWN, bytes(p))
        return {"pid": proto.tlv_get_u32(items, proto.TAG_PID)}

    def proc_status(self, pid: int | None = None) -> list[dict]:
        p = proto.tlv_u32(proto.TAG_PID, pid) if pid is not None else b""
        items = self._call(proto.OP_PROC_STATUS, p)
        out = []
        for raw in proto.tlv_all(items, proto.TAG_ENTRY):
            ei = proto.decode_tlv(raw)
            entry = {
                "pid": proto.tlv_get_u32(ei, proto.TAG_PID),
                "alive": bool(proto.tlv_get_u8(ei, proto.TAG_ALIVE)),
                "exit_code": proto.tlv_get_i32(ei, proto.TAG_EXIT_CODE, -1),
                "signal": proto.tlv_get_i32(ei, proto.TAG_SIGNAL),
                "cmd": proto.tlv_get_str(ei, proto.TAG_CMD),
            }
            self._apply_exit_meta(entry, ei, alive=entry["alive"])
            out.append(entry)
        return out

    def proc_kill(self, pid: int, sig: int | str = 15, match: str = "", pgroup: bool = False) -> dict:
        sig_num = parse_signal(sig)
        p = bytearray(proto.tlv_u32(proto.TAG_PID, pid) + proto.tlv_i32(proto.TAG_SIGNAL, sig_num))
        if match:
            p += proto.tlv_str(proto.TAG_MATCH, match)
        if pgroup:
            p += proto.tlv_u8(proto.TAG_KILL_PGROUP, 1)
        items = self._call(proto.OP_PROC_KILL, bytes(p))
        res = {
            "pid": proto.tlv_get_u32(items, proto.TAG_PID),
            "signal": proto.tlv_get_i32(items, proto.TAG_SIGNAL),
        }
        if proto.tlv_first(items, proto.TAG_CMD) is not None:
            res["cmd"] = proto.tlv_get_str(items, proto.TAG_CMD)
        if pgroup:
            res["pgroup"] = True
            res["killed_count"] = proto.tlv_get_u32(items, proto.TAG_COUNT, 1)
        return res

    def kprobe_load(self, local_ko: str | Path | None = None, remote_ko: str = f"{DEFAULT_REMOTE_DIR}/board_probe.ko") -> dict:
        info = self.ping()
        if info.get("caps", 0) & proto.CAP_KPROBE:
            return {"loaded": True, "already_loaded": True, "arch": info.get("arch", ""), "caps": info["caps"]}
        arch = self.arch or info.get("arch", "arm64")
        ko_path = Path(local_ko) if local_ko else repo_default_kprobe(arch)
        if not ko_path.is_file():
            raise FileNotFoundError(f"kprobe module not found: {ko_path}")
        self.put_file(ko_path, remote_ko, mode=0o644)
        res = self.shell_cmd(f"insmod {remote_ko}", timeout_ms=5000)
        info2 = self.ping()
        loaded = bool(info2.get("caps", 0) & proto.CAP_KPROBE)
        if not loaded:
            raise RuntimeError(f"insmod failed rc={res.get('exit_code')}: {res.get('stdout', '')}{res.get('stderr', '')}")
        return {
            "loaded": True,
            "already_loaded": False,
            "arch": info2.get("arch", arch),
            "remote_ko": remote_ko,
            "caps": info2["caps"],
            "insmod_rc": res.get("exit_code", 0),
        }

    def kprobe_unload(self, module_name: str = "board_probe.ko") -> dict:
        info = self.ping()
        if (info.get("caps", 0) & proto.CAP_KPROBE) == 0:
            return {"unloaded": True, "already_unloaded": True, "caps": info.get("caps", 0)}
        res = self.shell_cmd(f"rmmod {module_name}", timeout_ms=5000)
        info2 = self.ping()
        if info2.get("caps", 0) & proto.CAP_KPROBE:
            raise RuntimeError(f"rmmod failed rc={res.get('exit_code')}: {res.get('stdout', '')}{res.get('stderr', '')}")
        return {
            "unloaded": True,
            "already_unloaded": False,
            "module": module_name,
            "caps": info2.get("caps", 0),
            "rmmod_rc": res.get("exit_code", 0),
        }

    def kprobe_summary(self) -> dict:
        items = self._call(proto.OP_KPROBE_SUMMARY)
        return {
            "abi_version": proto.tlv_get_u32(items, proto.TAG_KP_ABI_VERSION),
            "kernel_version": proto.tlv_get_u32(items, proto.TAG_KP_KERNEL_VERSION),
            "ver_info": proto.tlv_get_str(items, proto.TAG_KP_VER_INFO),
            "cpu_num": proto.tlv_get_u32(items, proto.TAG_KP_CPU_NUM),
            "cpu_up_num": proto.tlv_get_u32(items, proto.TAG_KP_CPU_UP_NUM),
            "thread_num": proto.tlv_get_u32(items, proto.TAG_KP_THREAD_NUM),
            "cpu_usage_on": bool(proto.tlv_get_u32(items, proto.TAG_KP_CPU_USAGE_ON)),
            "log_attached": bool(proto.tlv_get_u32(items, proto.TAG_KP_LOG_ATTACHED)),
            "log_ring_size": proto.tlv_get_u32(items, proto.TAG_KP_LOG_RING_SIZE),
            "uptime_ticks": proto.tlv_get_u64(items, proto.TAG_KP_UPTIME_TICKS),
            "tick_freq": proto.tlv_get_u64(items, proto.TAG_KP_TICK_FREQ),
            "log_total_bytes": proto.tlv_get_u64(items, proto.TAG_KP_LOG_TOTAL),
            "page_size": proto.tlv_get_u64(items, proto.TAG_KP_PAGE_SIZE),
            "kheap": {
                "total": proto.tlv_get_u64(items, proto.TAG_KP_KHEAP_TOTAL),
                "used": proto.tlv_get_u64(items, proto.TAG_KP_KHEAP_USED),
                "free": proto.tlv_get_u64(items, proto.TAG_KP_KHEAP_FREE),
                "max_used": proto.tlv_get_u64(items, proto.TAG_KP_KHEAP_MAX),
                "segs": proto.tlv_get_u64(items, proto.TAG_KP_KHEAP_SEGS),
            },
            "sheap": {
                "total": proto.tlv_get_u64(items, proto.TAG_KP_SHEAP_TOTAL),
                "used": proto.tlv_get_u64(items, proto.TAG_KP_SHEAP_USED),
                "free": proto.tlv_get_u64(items, proto.TAG_KP_SHEAP_FREE),
                "max_used": proto.tlv_get_u64(items, proto.TAG_KP_SHEAP_MAX),
                "segs": proto.tlv_get_u64(items, proto.TAG_KP_SHEAP_SEGS),
            },
            "vmm": {
                "phy_total": proto.tlv_get_u64(items, proto.TAG_KP_VMM_PHY_TOTAL),
                "phy_free": proto.tlv_get_u64(items, proto.TAG_KP_VMM_PHY_FREE),
                "abort_cnt": proto.tlv_get_i64(items, proto.TAG_KP_VMM_ABORT),
                "page_fail_cnt": proto.tlv_get_i64(items, proto.TAG_KP_VMM_PAGE_FAIL),
                "page_lack_cnt": proto.tlv_get_i64(items, proto.TAG_KP_VMM_PAGE_LACK),
                "map_err_cnt": proto.tlv_get_i64(items, proto.TAG_KP_VMM_MAP_ERR),
                "swp_cnt": proto.tlv_get_i64(items, proto.TAG_KP_VMM_SWP),
            },
        }

    def kprobe_threads(
        self,
        pid: int = -1,
        blocked_only: bool = False,
        include_stack: bool = True,
        top: int = 0,
    ) -> dict:
        p = bytearray()
        p += proto.tlv_i32(proto.TAG_PID, pid)
        p += proto.tlv_u8(proto.TAG_KP_ONLY_BLOCKED, 1 if blocked_only else 0)
        p += proto.tlv_u8(proto.TAG_KP_INCLUDE_STACK, 1 if include_stack else 0)
        items = self._call(proto.OP_KPROBE_THREADS, bytes(p))
        threads = []
        for raw in proto.tlv_all(items, proto.TAG_ENTRY):
            ei = proto.decode_tlv(raw)
            threads.append({
                "tid": f"0x{proto.tlv_get_u64(ei, proto.TAG_KP_TID):x}",
                "pid": proto.tlv_get_i64(ei, proto.TAG_PID),
                "name": proto.tlv_get_str(ei, proto.TAG_KP_NAME),
                "prio": proto.tlv_get_u32(ei, proto.TAG_KP_PRIO),
                "status": proto.tlv_get_u32(ei, proto.TAG_RAW_STATUS),
                "cpu_id": proto.tlv_get_u64(ei, proto.TAG_KP_CPU_ID),
                "cpu_ticks": proto.tlv_get_u64(ei, proto.TAG_KP_CPU_TICKS),
                "cpu_permille": proto.tlv_get_u32(ei, proto.TAG_KP_CPU_PERMILLE),
                "kern_permille": proto.tlv_get_u32(ei, proto.TAG_KP_KERN_PERMILLE),
                "wakeup_left": proto.tlv_get_u64(ei, proto.TAG_KP_WAKEUP_LEFT),
                "stack_size": proto.tlv_get_u64(ei, proto.TAG_KP_STACK_SIZE),
                "stack_used": proto.tlv_get_u64(ei, proto.TAG_KP_STACK_USED),
                "stack_free": proto.tlv_get_u64(ei, proto.TAG_KP_STACK_FREE),
                "last_error": proto.tlv_get_u64(ei, proto.TAG_KP_LAST_ERROR),
                "lock_cnt": proto.tlv_get_u64(ei, proto.TAG_KP_LOCK_CNT),
                "safe_cnt": proto.tlv_get_u64(ei, proto.TAG_KP_SAFE_CNT),
                "page_faults": proto.tlv_get_i64(ei, proto.TAG_KP_PAGE_FAULTS),
            })
        if top > 0:
            threads = sorted(threads, key=lambda t: (t["cpu_permille"], t["cpu_ticks"]), reverse=True)[:top]
        return {
            "total": proto.tlv_get_u32(items, proto.TAG_KP_TOTAL),
            "count": len(threads),
            "threads": threads,
        }

    def kprobe_sym(self, name: str = "", addr: int | None = None) -> dict:
        p = bytearray()
        if addr is not None:
            p += proto.tlv_u64(proto.TAG_KP_SYM_ADDR, addr)
        elif name:
            p += proto.tlv_str(proto.TAG_KP_NAME, name)
        else:
            raise ValueError("name or addr required")
        items = self._call(proto.OP_KPROBE_SYM, bytes(p))
        return {
            "found": bool(proto.tlv_get_u8(items, proto.TAG_KP_FOUND)),
            "name": proto.tlv_get_str(items, proto.TAG_KP_NAME),
            "addr": f"0x{proto.tlv_get_u64(items, proto.TAG_KP_SYM_ADDR):x}",
            "addr_int": proto.tlv_get_u64(items, proto.TAG_KP_SYM_ADDR),
            "offset": proto.tlv_get_u64(items, proto.TAG_OFFSET),
            "flag": proto.tlv_get_u32(items, proto.TAG_KP_SYM_FLAG),
        }

    def kprobe_log(self, since_seq: int = 0, max_bytes: int = 32768) -> dict:
        p = proto.tlv_u64(proto.TAG_KP_SINCE_SEQ, since_seq) + proto.tlv_u32(proto.TAG_MAX_BYTES, max_bytes)
        items = self._call(proto.OP_KPROBE_LOG, p)
        data = proto.tlv_first(items, proto.TAG_DATA) or b""
        return {
            "total_bytes": proto.tlv_get_u64(items, proto.TAG_KP_TOTAL),
            "since_seq": proto.tlv_get_u64(items, proto.TAG_KP_SINCE_SEQ),
            "dropped": bool(proto.tlv_get_u8(items, proto.TAG_KP_DROPPED)),
            "log_attached": bool(proto.tlv_get_u8(items, proto.TAG_KP_LOG_ATTACHED)),
            "text": data.decode("utf-8", errors="replace"),
        }

    def kprobe_cpus(self) -> dict:
        items = self._call(proto.OP_KPROBE_CPUS)
        cpus = []
        for raw in proto.tlv_all(items, proto.TAG_ENTRY):
            ei = proto.decode_tlv(raw)
            cpus.append({
                "cpu_id": proto.tlv_get_u32(ei, proto.TAG_KP_CPU_ID),
                "is_up": bool(proto.tlv_get_u8(ei, proto.TAG_KP_IS_UP)),
                "is_idle": bool(proto.tlv_get_u8(ei, proto.TAG_KP_IS_IDLE)),
                "bogomips": proto.tlv_get_u64(ei, proto.TAG_KP_BOGOMIPS),
            })
        return {"count": proto.tlv_get_u32(items, proto.TAG_COUNT), "cpus": cpus}

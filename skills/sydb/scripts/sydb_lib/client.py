import os
import socket
import struct
import zlib
from pathlib import Path

from . import protocol as proto
from .bootstrap import DEFAULT_PORT, clear_board_state, ensure_boardd, load_board_state, local_boardd_sha256


class BoardClient:
    def __init__(self, host: str, port: int = DEFAULT_PORT, token: str = "", timeout: float = 30.0):
        self.host = host
        self.port = port
        self.token = token
        self.timeout = timeout
        self.sock: socket.socket | None = None
        self.seq = 0

    def _next_seq(self) -> int:
        self.seq = (self.seq + 1) & 0xFFFFFFFF
        return self.seq

    def _open_and_auth(self, timeout: float) -> None:
        sock = socket.create_connection((self.host, self.port), timeout=timeout)
        sock.settimeout(self.timeout)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        for opt in (socket.SO_SNDBUF, socket.SO_RCVBUF):
            try:
                sock.setsockopt(socket.SOL_SOCKET, opt, 512 * 1024)
            except OSError:
                pass
        self.sock = sock
        if self.token:
            try:
                self._call(proto.OP_AUTH, proto.tlv_str(proto.TAG_TOKEN, self.token))
            except Exception:
                self.close()
                raise

    def connect(self, auto_bootstrap: bool = True) -> None:
        saved = load_board_state(self.host)
        if not self.token and saved.get("port", DEFAULT_PORT) == self.port:
            self.token = saved.get("token", "")
        local_sha = local_boardd_sha256()
        sha_ok = (
            not local_sha
            or not saved.get("bin_sha256")
            or saved.get("bin_sha256") == local_sha
        )
        if self.token and (not auto_bootstrap or (saved.get("port") == self.port and sha_ok)):
            try:
                self._open_and_auth(timeout=min(self.timeout, 1.5) if auto_bootstrap else self.timeout)
                return
            except Exception:
                if not auto_bootstrap:
                    raise
        if auto_bootstrap:
            res = ensure_boardd(self.host, self.port, self.token)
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

    def _call(self, op: int, payload: bytes = b"") -> list[tuple[int, bytes]]:
        sock = self._ensure_sock()
        seq = self._next_seq()
        proto.send_frame(sock, op, seq, payload)
        rop, flags, _, rpayload = proto.recv_frame(sock)
        items = proto.decode_tlv(rpayload)
        if flags & proto.FLAG_ERROR:
            code = proto.tlv_get_i32(items, proto.TAG_STATUS, -1)
            msg = proto.tlv_get_str(items, proto.TAG_ERRMSG, f"op 0x{rop:02x} failed")
            raise proto.SydbError(code, msg)
        return items

    def ping(self) -> dict:
        items = self._call(proto.OP_PING)
        return {
            "version": proto.tlv_get_u32(items, proto.TAG_VERSION),
            "arch": proto.tlv_get_str(items, proto.TAG_ARCH),
            "pid": proto.tlv_get_u32(items, proto.TAG_PID),
            "caps": proto.tlv_get_u32(items, proto.TAG_CAPS),
        }

    def shutdown(self) -> dict:
        self._call(proto.OP_SHUTDOWN)
        self.close()
        clear_board_state(self.host)
        return {"ok": True}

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
        items = self._call(proto.OP_READ, bytes(p))
        data = proto.tlv_first(items, proto.TAG_DATA) or b""
        return {
            "size": proto.tlv_get_u64(items, proto.TAG_SIZE),
            "total_lines": proto.tlv_get_u32(items, proto.TAG_TOTAL_LINES),
            "truncated": bool(proto.tlv_get_u8(items, proto.TAG_TRUNCATED)),
            "data": data,
        }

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

    def rm(self, paths: list[str], recursive: bool = False) -> dict:
        p = bytearray()
        if recursive:
            p += proto.tlv_u8(proto.TAG_RECURSIVE, 1)
        for path in paths:
            p += proto.tlv_str(proto.TAG_PATH, path)
        items = self._call(proto.OP_RM, bytes(p))
        return {
            "removed": proto.tlv_get_u32(items, proto.TAG_COUNT),
            "elapsed_us": proto.tlv_get_u64(items, proto.TAG_ELAPSED_US),
        }

    def mkdir(self, path: str, mode: int = 0o755) -> dict:
        p = proto.tlv_str(proto.TAG_PATH, path) + proto.tlv_u32(proto.TAG_MODE, mode)
        self._call(proto.OP_MKDIR, p)
        return {"ok": True}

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
    ) -> dict:
        lp = Path(local_path)
        size = lp.stat().st_size
        if mode is None:
            mode = lp.stat().st_mode & 0o777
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
        rop, flags, _, rpayload = proto.recv_frame(sock)
        items = proto.decode_tlv(rpayload)
        if flags & proto.FLAG_ERROR:
            raise proto.SydbError(
                proto.tlv_get_i32(items, proto.TAG_STATUS, -1),
                proto.tlv_get_str(items, proto.TAG_ERRMSG, f"put failed (0x{rop:02x})"),
            )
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
    ) -> dict:
        sock = self._ensure_sock()
        seq = self._next_seq()
        p = bytearray()
        p += proto.tlv_str(proto.TAG_PATH, remote_path)
        p += proto.tlv_u64(proto.TAG_OFFSET, offset)
        if length is not None:
            p += proto.tlv_u64(proto.TAG_LENGTH, length)
        p += proto.tlv_u8(proto.TAG_WANT_SHA256, 1 if want_sha256 else 0)
        proto.send_frame(sock, proto.OP_GET_FILE, seq, bytes(p))

        rop, flags, _, mpayload = proto.recv_frame(sock)
        mitems = proto.decode_tlv(mpayload)
        if flags & proto.FLAG_ERROR:
            raise proto.SydbError(
                proto.tlv_get_i32(mitems, proto.TAG_STATUS, -1),
                proto.tlv_get_str(mitems, proto.TAG_ERRMSG, f"get failed (0x{rop:02x})"),
            )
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
        top, tflags, _, tpayload = proto.recv_frame(sock)
        titems = proto.decode_tlv(tpayload)
        if tflags & proto.FLAG_ERROR:
            raise proto.SydbError(
                proto.tlv_get_i32(titems, proto.TAG_STATUS, -1),
                proto.tlv_get_str(titems, proto.TAG_ERRMSG, f"get tail failed (0x{top:02x})"),
            )
        res = {
            "size": proto.tlv_get_u64(titems, proto.TAG_SIZE),
            "crc32": f"{proto.tlv_get_u32(titems, proto.TAG_CRC32):08x}",
        }
        sha = proto.tlv_first(titems, proto.TAG_SHA256)
        if sha is not None:
            res["sha256"] = sha.hex()
        return res

    def sync_dir(self, local_dir: str | Path, remote_dir: str, delete: bool = False) -> dict:
        root = Path(local_dir)
        if not root.is_dir():
            raise NotADirectoryError(str(root))
        files: list[tuple[str, Path, int, int, int]] = []
        for cur, dirs, names in os.walk(root):
            dirs.sort()
            names.sort()
            for name in names:
                fp = Path(cur) / name
                if not fp.is_file():
                    continue
                rel = fp.relative_to(root).as_posix()
                st = fp.stat()
                crc = 0
                with fp.open("rb") as f:
                    while True:
                        b = f.read(65536)
                        if not b:
                            break
                        crc = zlib.crc32(b, crc)
                files.append((rel, fp, st.st_size, crc & 0xFFFFFFFF, st.st_mode & 0o777))

        deleted = 0
        if delete:
            local_rels = {rel for rel, _, _, _, _ in files}
            base = remote_dir.rstrip("/")
            extra: list[str] = []
            try:
                listed = self.list_dir(remote_dir, max_depth=32)
                for ent in listed.get("entries", []):
                    if ent.get("is_dir"):
                        continue
                    rel = ent.get("path", "")
                    if rel and rel not in local_rels:
                        extra.append(f"{base}/{rel}")
            except proto.SydbError:
                extra = []
            if extra:
                self.rm(extra, recursive=False)
                deleted = len(extra)

        check_p = bytearray(proto.tlv_str(proto.TAG_PATH, remote_dir))
        for rel, _, size, crc, _ in files:
            entry = struct.pack(">QI", size, crc) + rel.encode("utf-8")
            check_p += proto.tlv_raw(proto.TAG_ENTRY, entry)
        citems = self._call(proto.OP_SYNC_CHECK, bytes(check_p))
        need_indices = [struct.unpack(">I", v)[0] for v in proto.tlv_all(citems, proto.TAG_INDEX)]

        if not need_indices:
            return {"total": len(files), "uploaded": 0, "skipped": len(files), "deleted": deleted, "elapsed_us": 0}

        stream_size = 0
        to_send = []
        for idx in need_indices:
            rel, fp, size, _, mode = files[idx]
            rb = rel.encode("utf-8")
            stream_size += 12 + len(rb) + size
            to_send.append((rb, fp, size, mode))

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

        for rb, fp, size, mode in to_send:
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

        rop, flags, _, rpayload = proto.recv_frame(sock)
        items = proto.decode_tlv(rpayload)
        if flags & proto.FLAG_ERROR:
            raise proto.SydbError(
                proto.tlv_get_i32(items, proto.TAG_STATUS, -1),
                proto.tlv_get_str(items, proto.TAG_ERRMSG, f"bundle failed (0x{rop:02x})"),
            )
        uploaded = proto.tlv_get_u32(items, proto.TAG_COUNT)
        return {
            "total": len(files),
            "uploaded": uploaded,
            "skipped": len(files) - len(need_indices),
            "deleted": deleted,
            "bytes": stream_size,
            "elapsed_us": proto.tlv_get_u64(items, proto.TAG_ELAPSED_US),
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
    ) -> dict:
        if not argv:
            raise ValueError("empty command")
        p = bytearray()
        p += proto.tlv_str(proto.TAG_PATH, argv[0])
        for a in argv:
            p += proto.tlv_str(proto.TAG_ARG, a)
        for e in (env or []):
            p += proto.tlv_str(proto.TAG_ENV, e)
        if cwd:
            p += proto.tlv_str(proto.TAG_CWD, cwd)
        if stdin_data:
            p += proto.tlv_raw(proto.TAG_STDIN, stdin_data)
        p += proto.tlv_u32(proto.TAG_TIMEOUT_MS, timeout_ms)
        self._add_filter(p, grep, ignore_case, head_lines, tail_lines, max_bytes)
        items = self._call(proto.OP_EXEC, bytes(p))
        return {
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
        items = self._call(proto.OP_SHELL, bytes(p))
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
    ) -> dict:
        p = bytearray()
        p += proto.tlv_str(proto.TAG_PATH, argv[0])
        for a in argv:
            p += proto.tlv_str(proto.TAG_ARG, a)
        for e in (env or []):
            p += proto.tlv_str(proto.TAG_ENV, e)
        if cwd:
            p += proto.tlv_str(proto.TAG_CWD, cwd)
        if log_path:
            p += proto.tlv_str(proto.TAG_LOG_PATH, log_path)
        items = self._call(proto.OP_PROC_SPAWN, bytes(p))
        return {"pid": proto.tlv_get_u32(items, proto.TAG_PID)}

    def proc_status(self, pid: int | None = None) -> list[dict]:
        p = proto.tlv_u32(proto.TAG_PID, pid) if pid is not None else b""
        items = self._call(proto.OP_PROC_STATUS, p)
        out = []
        for raw in proto.tlv_all(items, proto.TAG_ENTRY):
            ei = proto.decode_tlv(raw)
            out.append({
                "pid": proto.tlv_get_u32(ei, proto.TAG_PID),
                "alive": bool(proto.tlv_get_u8(ei, proto.TAG_ALIVE)),
                "exit_code": proto.tlv_get_i32(ei, proto.TAG_EXIT_CODE, -1),
                "signal": proto.tlv_get_i32(ei, proto.TAG_SIGNAL),
                "cmd": proto.tlv_get_str(ei, proto.TAG_CMD),
            })
        return out

    def proc_kill(self, pid: int, sig: int = 15) -> dict:
        p = proto.tlv_u32(proto.TAG_PID, pid) + proto.tlv_i32(proto.TAG_SIGNAL, sig)
        items = self._call(proto.OP_PROC_KILL, p)
        return {
            "pid": proto.tlv_get_u32(items, proto.TAG_PID),
            "signal": proto.tlv_get_i32(items, proto.TAG_SIGNAL),
        }

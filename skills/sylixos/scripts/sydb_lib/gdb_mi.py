import os
import random
import re
import select
import shlex
import shutil
import subprocess
import time
from pathlib import Path

from .client import BoardClient

def default_gdb_for_arch(arch: str = "arm64") -> str:
    env_gdb = os.environ.get("SYDB_GDB", "")
    if env_gdb:
        return env_gdb
    prefix = "x86_64-sylixos-elf-gdb" if arch == "x86_64" else "aarch64-sylixos-elf-gdb"
    abs_path = Path(f"/usr/local/bin/{prefix}")
    if abs_path.is_file():
        return str(abs_path)
    return shutil.which(prefix) or prefix


def default_sysroot_for_arch(arch: str = "arm64") -> str:
    env_sr = os.environ.get("SYDB_SYSROOT", "")
    if env_sr:
        return env_sr
    sub = "X86_64" if arch == "x86_64" else "ARM64_GENERIC"
    return f"/home/wangjijie/workspace/.realevo/arch/{sub}/rootfs"


DEFAULT_GDB = default_gdb_for_arch("arm64")
DEFAULT_SYSROOT = default_sysroot_for_arch("arm64")


def parse_netstat_listen_ports(output: str) -> set[int]:
    ports: set[int] = set()
    in_tcp_listen = False
    for line in output.splitlines():
        s = line.strip()
        if s.startswith("--TCP LISTEN--"):
            in_tcp_listen = True
            continue
        if s.startswith("--") and in_tcp_listen:
            break
        if not in_tcp_listen:
            continue
        m = re.match(r"^\S+:(\d+)\s+\S+\s+listen\b", s)
        if m:
            ports.add(int(m.group(1)))
    return ports


def wait_for_debug_listen(client: BoardClient, port: int, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        res = client.shell_cmd("netstat -a", timeout_ms=2000)
        if port in parse_netstat_listen_ports(res.get("stdout", "")):
            return True
        time.sleep(0.1)
    return False


def _mi_quote(text: str) -> str:
    escaped = (
        text.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
    )
    return f'"{escaped}"'


def _validate_shell_arg(text: str, label: str) -> str:
    if "\x00" in text or "\n" in text or "\r" in text:
        raise ValueError(f"invalid control character in {label}")
    return shlex.quote(text)


def _split_mi_objects(text: str) -> list[str]:
    objs: list[str] = []
    depth = 0
    in_str = False
    esc = False
    start = -1
    for i, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            if depth == 0:
                start = i + 1
            depth += 1
        elif ch == "}" and depth > 0:
            depth -= 1
            if depth == 0 and start >= 0:
                objs.append(text[start:i])
                start = -1
    return objs


def _parse_mi_kv_strings(body: str) -> dict[str, str]:
    out: dict[str, str] = {}
    i = 0
    n = len(body)
    depth = 0
    while i < n:
        ch = body[i]
        if depth > 0:
            if ch == '"':
                i += 1
                esc = False
                while i < n:
                    c = body[i]
                    if esc:
                        esc = False
                    elif c == "\\":
                        esc = True
                    elif c == '"':
                        i += 1
                        break
                    i += 1
                continue
            if ch in "{[":
                depth += 1
            elif ch in "}]":
                depth -= 1
            i += 1
            continue
        if ch in "{[":
            depth += 1
            i += 1
            continue
        km = re.match(r'\s*,?\s*([A-Za-z0-9_-]+)\s*=\s*"', body[i:])
        if km:
            key = km.group(1)
            j = i + km.end()
            buf: list[str] = []
            esc = False
            while j < n:
                c = body[j]
                if esc:
                    buf.append(c)
                    esc = False
                elif c == "\\":
                    esc = True
                elif c == '"':
                    j += 1
                    break
                else:
                    buf.append(c)
                j += 1
            out[key] = "".join(buf)
            i = j
            continue
        i += 1
    return out


def parse_mi_value(raw: str) -> dict:
    out: dict = {"raw": raw}
    m = re.search(r'value="((?:\\.|[^"\\])*)"', raw)
    if m:
        out["value"] = m.group(1)
    return out


def parse_mi_frames(raw: str) -> list[dict]:
    frames = []
    for m in re.finditer(r'frame=\{((?:\\.|"(?:\\.|[^"\\])*"|[^{}])*)\}', raw):
        kv = _parse_mi_kv_strings(m.group(1))
        item = {k: kv[k] for k in ("level", "addr", "func", "file", "line") if k in kv}
        if item:
            frames.append(item)
    return frames


def parse_mi_threads(raw: str) -> list[dict]:
    threads = []
    tm = re.search(r'threads=\[', raw)
    if not tm:
        return threads
    i = tm.end()
    depth = 1
    in_str = False
    esc = False
    while i < len(raw) and depth > 0:
        ch = raw[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "[":
                depth += 1
            elif ch == "]":
                depth -= 1
                if depth == 0:
                    break
        i += 1
    body = raw[tm.end():i]
    for obj in _split_mi_objects(body):
        kv = _parse_mi_kv_strings(obj)
        if "id" not in kv:
            continue
        item = {
            "id": kv["id"],
            "target_id": kv.get("target-id", ""),
            "details": kv.get("details", ""),
        }
        for extra in ("name", "state"):
            if extra in kv:
                item[extra] = kv[extra]
        threads.append(item)
    return threads


def _match_mi_result_token(line: str, token: str) -> str | None:
    for name in ("done", "connected", "running", "error", "exit"):
        prefix = f"{token}^{name}"
        if line == prefix or line.startswith(prefix + ","):
            return name
    return None


def _pick_free_port(used_ports: set[int], tried_ports: set[int]) -> int:
    candidates = [p for p in range(24000, 49000) if p not in used_ports and p not in tried_ports]
    if not candidates:
        raise RuntimeError("no free ephemeral debug port available")
    return random.choice(candidates)


def _list_listen_ports(client: BoardClient) -> set[int]:
    try:
        res = client.shell_cmd("netstat -a", timeout_ms=2000)
        return parse_netstat_listen_ports(res.get("stdout", ""))
    except Exception:
        return set()


def _collect_all_threads_bt(sess: "GdbMiSession", threads: list[dict], max_frames: int = 0) -> list[dict]:
    results: list[dict] = []
    frame_cmd = f"-stack-list-frames 0 {max_frames - 1}" if max_frames > 0 else "-stack-list-frames"
    for t in threads:
        tid = str(t["id"])
        rec: dict = {
            "id": tid,
            "target_id": t.get("target_id", ""),
            "details": t.get("details", ""),
            "ok": False,
            "frames": [],
            "error": "",
        }
        sel_st, sel_lines = sess.cmd(f"-thread-select {tid}", timeout=5.0)
        if sel_st != "done":
            rec["error"] = f"thread-select failed ({sel_st}): {' '.join(sel_lines[-2:])}"
            results.append(rec)
            continue
        fl_st, fl_lines = sess.cmd('-interpreter-exec console "flushregs"', timeout=5.0)
        if fl_st != "done":
            rec["error"] = f"flushregs failed ({fl_st}): {' '.join(fl_lines[-2:])}"
            results.append(rec)
            continue
        fst, flines = sess.cmd(frame_cmd, timeout=5.0)
        if fst != "done":
            rec["error"] = f"stack-list-frames failed ({fst}): {' '.join(flines[-2:])}"
            results.append(rec)
            continue
        rec["ok"] = True
        rec["frames"] = parse_mi_frames("\n".join(flines))
        results.append(rec)
    return results


class GdbMiSession:
    def __init__(self, gdb_path: str = DEFAULT_GDB, sysroot: str = DEFAULT_SYSROOT):
        self.gdb_path = gdb_path
        self.sysroot = sysroot
        self._proc: subprocess.Popen | None = None
        self._rx_buf = bytearray()

    def start(self) -> None:
        self._rx_buf.clear()
        self._proc = subprocess.Popen(
            [self.gdb_path, "--interpreter=mi2", "--nx", "--quiet"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
        )
        time.sleep(0.2)
        self._drain(0.15)

    def _read_line(self, deadline: float) -> tuple[str, str | None]:
        assert self._proc is not None and self._proc.stdout is not None
        fd = self._proc.stdout.fileno()
        while True:
            nl = self._rx_buf.find(b"\n")
            if nl >= 0:
                raw = bytes(self._rx_buf[:nl])
                del self._rx_buf[:nl + 1]
                return "line", raw.decode("utf-8", errors="replace").rstrip("\r")
            rem = deadline - time.monotonic()
            if rem <= 0:
                return "timeout", None
            r, _, _ = select.select([fd], [], [], min(rem, 0.25))
            if not r:
                continue
            chunk = os.read(fd, 4096)
            if not chunk:
                if self._rx_buf:
                    raw = bytes(self._rx_buf)
                    self._rx_buf.clear()
                    return "line", raw.decode("utf-8", errors="replace").rstrip("\r")
                return "eof", None
            self._rx_buf.extend(chunk)

    def _drain(self, wait: float) -> None:
        end = time.monotonic() + wait
        while time.monotonic() < end:
            kind, _ = self._read_line(end)
            if kind != "line":
                break

    def cmd(self, mi_cmd: str, timeout: float = 10.0) -> tuple[str, list[str]]:
        assert self._proc is not None and self._proc.stdin is not None and self._proc.stdout is not None
        token = str(getattr(self, "_tok", 100) + 1)
        self._tok = int(token)
        self._proc.stdin.write(f"{token}{mi_cmd}\n".encode("utf-8"))
        self._proc.stdin.flush()
        lines: list[str] = []
        status = "timeout"
        end = time.monotonic() + timeout
        while True:
            kind, s = self._read_line(end)
            if kind == "eof":
                status = "eof"
                break
            if kind == "timeout" or s is None:
                break
            lines.append(s)
            matched = _match_mi_result_token(s, token)
            if matched is not None:
                status = matched
                break
        return status, lines

    def wait_stop(self, timeout: float = 5.0) -> list[str]:
        lines: list[str] = []
        end = time.monotonic() + timeout
        while True:
            kind, s = self._read_line(end)
            if kind != "line" or s is None:
                break
            lines.append(s)
            if s.startswith("*stopped"):
                break
        return lines

    def close(self) -> None:
        if self._proc is None:
            return
        try:
            self.cmd("-gdb-exit", timeout=2.0)
            self._proc.wait(timeout=2.0)
        except Exception:
            self._proc.kill()
        finally:
            self._proc = None


def _build_debug_cmd(port: int, pid: int | None, remote_exec: str, remote_args: list[str] | None) -> str:
    if pid is not None:
        pid_int = int(pid)
        if pid_int <= 0:
            raise ValueError(f"invalid pid: {pid}")
        return f"debug --attach 0.0.0.0:{port} {pid_int}&"
    q_exec = _validate_shell_arg(remote_exec, "remote_exec")
    q_args = [_validate_shell_arg(a, "remote_args") for a in (remote_args or [])]
    suffix = f" {' '.join(q_args)}" if q_args else ""
    return f"debug 0.0.0.0:{port} {q_exec}{suffix}&"


def gdb_inspect(
    client: BoardClient,
    local_elf: str | Path,
    pid: int | None = None,
    remote_exec: str = "",
    remote_args: list[str] | None = None,
    port: int = 23456,
    breakpoint: str = "",
    expressions: list[str] | None = None,
    gdb_path: str = "",
    sysroot: str = "",
    timeout: float = 15.0,
    all_threads: bool = False,
    max_frames: int = 0,
) -> dict:
    elf = Path(local_elf)
    if not elf.is_file():
        raise FileNotFoundError(str(elf))
    if pid is None and not remote_exec:
        raise ValueError("either pid or remote_exec is required")
    if port < 0 or port > 65535:
        raise ValueError(f"invalid port: {port}")

    target_arch = ""
    try:
        target_arch = client.ping().get("arch", "")
    except Exception:
        target_arch = ""
    use_gdb = gdb_path or default_gdb_for_arch(target_arch or "arm64")
    use_sysroot = sysroot or default_sysroot_for_arch(target_arch or "arm64")

    max_attempts = 3 if port == 0 else 1
    tried_ports: set[int] = set()
    last_err: Exception | None = None

    for attempt in range(max_attempts):
        if port == 0:
            used_ports = _list_listen_ports(client)
            use_port = _pick_free_port(used_ports, tried_ports)
            tried_ports.add(use_port)
        else:
            use_port = port

        dbg_cmd = _build_debug_cmd(use_port, pid, remote_exec, remote_args)
        client.shell_cmd(dbg_cmd, timeout_ms=400)
        sess = GdbMiSession(gdb_path=use_gdb, sysroot=use_sysroot)
        try:
            if not wait_for_debug_listen(client, use_port, timeout=5.0):
                raise RuntimeError(f"debug server failed to listen on port {use_port}")
            sess.start()
            sess.cmd(f"-file-exec-and-symbols {_mi_quote(str(elf))}")
            if target_arch == "x86_64":
                sess.cmd("-gdb-set architecture i386:x86-64")
            if use_sysroot and os.path.isdir(use_sysroot):
                sess.cmd(f"-gdb-set sysroot {_mi_quote(use_sysroot)}")
            sess.cmd("-gdb-set pagination off")
            sess.cmd("-gdb-set remotetimeout 5")
            st, lines = sess.cmd(f"-target-select remote {client.host}:{use_port}", timeout=timeout)
            if st not in ("connected", "done"):
                if any(l.startswith("*stopped") or l.startswith("^connected") or l.startswith("=thread-created") for l in lines):
                    pass
                else:
                    raise RuntimeError(f"target-select failed: {lines[-4:]}")
            sess._drain(0.3)

            bp_hit = None
            if breakpoint:
                bst, _ = sess.cmd(f"-break-insert {_mi_quote(breakpoint)}", timeout=5.0)
                if bst == "done":
                    sess.cmd("-exec-continue", timeout=5.0)
                    stop_lines = sess.wait_stop(timeout=5.0)
                    bp_hit = stop_lines[-1] if stop_lines else ""
                    sess._drain(0.1)

            _, tlines = sess.cmd("-thread-info", timeout=5.0)
            threads = parse_mi_threads("\n".join(tlines))

            threads_bt: list[dict] = []
            if all_threads:
                threads_bt = _collect_all_threads_bt(sess, threads, max_frames=max_frames)
                frames = next((tb["frames"] for tb in threads_bt if tb["ok"]), [])
            else:
                frame_cmd = f"-stack-list-frames 0 {max_frames - 1}" if max_frames > 0 else "-stack-list-frames"
                _, flines = sess.cmd(frame_cmd, timeout=5.0)
                frames = parse_mi_frames("\n".join(flines))

            evals = {}
            for expr in (expressions or []):
                est, elines = sess.cmd(f"-data-evaluate-expression {_mi_quote(expr)}", timeout=5.0)
                joined = "\n".join(elines)
                if est == "done":
                    evals[expr] = parse_mi_value(joined).get("value", joined)
                else:
                    evals[expr] = f"<error: {joined}>"
            result: dict = {
                "port": use_port,
                "threads": threads,
                "frames": frames,
                "breakpoint_hit": bp_hit,
                "expressions": evals,
            }
            if all_threads:
                result["threads_bt"] = threads_bt
            return result
        except RuntimeError as exc:
            last_err = exc
            if port != 0 or attempt + 1 >= max_attempts:
                raise
        finally:
            sess.close()
            time.sleep(0.15)
    raise last_err or RuntimeError("gdb_inspect failed")

import json
import os
import re
import select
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


def parse_mi_value(raw: str) -> dict:
    out: dict = {"raw": raw}
    m = re.search(r'value="([^"]*)"', raw)
    if m:
        out["value"] = m.group(1)
    return out


def parse_mi_frames(raw: str) -> list[dict]:
    frames = []
    for m in re.finditer(r'frame=\{([^}]*)\}', raw):
        body = m.group(1)
        item = {}
        for k in ("level", "addr", "func", "file", "line"):
            km = re.search(rf'{k}="([^"]*)"', body)
            if km:
                item[k] = km.group(1)
        if item:
            frames.append(item)
    return frames


def parse_mi_threads(raw: str) -> list[dict]:
    threads = []
    for m in re.finditer(r'\{id="(\d+)",target-id="([^"]*)"(?:,details="([^"]*)")?', raw):
        threads.append({
            "id": m.group(1),
            "target_id": m.group(2),
            "details": m.group(3) or "",
        })
    return threads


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
            if s.startswith(f"{token}^done") or s.startswith("^done"):
                status = "done"
                break
            if s.startswith(f"{token}^connected") or s.startswith("^connected"):
                status = "connected"
                break
            if s.startswith(f"{token}^running") or s.startswith("^running"):
                status = "running"
                break
            if s.startswith(f"{token}^error") or s.startswith("^error"):
                status = "error"
                break
            if s.startswith(f"{token}^exit") or s.startswith("^exit"):
                status = "exit"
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
) -> dict:
    elf = Path(local_elf)
    if not elf.is_file():
        raise FileNotFoundError(str(elf))
    if pid is None and not remote_exec:
        raise ValueError("either pid or remote_exec is required")

    target_arch = ""
    try:
        target_arch = client.ping().get("arch", "")
    except Exception:
        target_arch = ""
    use_gdb = gdb_path or default_gdb_for_arch(target_arch or "arm64")
    use_sysroot = sysroot or default_sysroot_for_arch(target_arch or "arm64")

    if pid is not None:
        dbg_cmd = f"debug --attach 0.0.0.0:{port} {pid}&"
    else:
        arg_str = " ".join(remote_args or [])
        dbg_cmd = f"debug 0.0.0.0:{port} {remote_exec}" + (f" {arg_str}" if arg_str else "") + "&"

    client.shell_cmd(dbg_cmd, timeout_ms=400)
    sess = GdbMiSession(gdb_path=use_gdb, sysroot=use_sysroot)
    try:
        if not wait_for_debug_listen(client, port, timeout=5.0):
            raise RuntimeError(f"debug server failed to listen on port {port}")
        sess.start()
        sess.cmd(f"-file-exec-and-symbols {elf}")
        if target_arch == "x86_64":
            sess.cmd("-gdb-set architecture i386:x86-64")
        if use_sysroot and os.path.isdir(use_sysroot):
            sess.cmd(f"-gdb-set sysroot {use_sysroot}")
        sess.cmd("-gdb-set pagination off")
        sess.cmd("-gdb-set remotetimeout 5")
        st, lines = sess.cmd(f"-target-select remote {client.host}:{port}", timeout=timeout)
        if st not in ("connected", "done"):
            if any(l.startswith("*stopped") or l.startswith("^connected") or l.startswith("=thread-created") for l in lines):
                pass
            else:
                raise RuntimeError(f"target-select failed: {lines[-4:]}")
        sess._drain(0.3)

        bp_hit = None
        if breakpoint:
            bst, blines = sess.cmd(f"-break-insert {breakpoint}", timeout=5.0)
            if bst == "done":
                sess.cmd("-exec-continue", timeout=5.0)
                stop_lines = sess.wait_stop(timeout=5.0)
                bp_hit = stop_lines[-1] if stop_lines else ""
                sess._drain(0.1)

        _, tlines = sess.cmd("-thread-info", timeout=5.0)
        threads = parse_mi_threads("\n".join(tlines))
        _, flines = sess.cmd("-stack-list-frames", timeout=5.0)
        frames = parse_mi_frames("\n".join(flines))
        evals = {}
        for expr in (expressions or []):
            est, elines = sess.cmd(f"-data-evaluate-expression {expr}", timeout=5.0)
            joined = "\n".join(elines)
            if est == "done":
                evals[expr] = parse_mi_value(joined).get("value", joined)
            else:
                evals[expr] = f"<error: {joined}>"
        return {
            "port": port,
            "threads": threads,
            "frames": frames,
            "breakpoint_hit": bp_hit,
            "expressions": evals,
        }
    finally:
        sess.close()
        time.sleep(0.15)

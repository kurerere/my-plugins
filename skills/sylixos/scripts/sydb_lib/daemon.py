import base64
import errno
import ftplib
import json
import os
import socket
import socketserver
import threading
import time
from pathlib import Path

from .bootstrap import DEFAULT_PORT, load_board_state, shutdown_stale_boardd_via_telnet
from .client import BoardClient
from .forward import LocalForwarder, RemoteForwarder
from . import protocol as proto
from .protocol import SydbError
from .serial_proxy import SerialHub

DAEMON_DIR = Path.home() / ".cache" / "sydb"
SOCK_PATH = DAEMON_DIR / "hostd.sock"
PID_PATH = DAEMON_DIR / "hostd.pid"

_BOARD_METHODS = {
    "ping",
    "mem_info",
    "shutdown",
    "lease",
    "stat",
    "list_dir",
    "read_file",
    "read_many",
    "grep",
    "write_file",
    "patch_file",
    "rm",
    "mkdir",
    "mv",
    "chmod",
    "ws_create",
    "ws_list",
    "ws_rm",
    "exec_cmd",
    "shell_cmd",
    "proc_spawn",
    "proc_status",
    "proc_kill",
    "kprobe_summary",
    "kprobe_threads",
    "kprobe_sym",
    "kprobe_log",
    "kprobe_cpus",
    "kprobe_unload",
}


_IDEMPOTENT_METHODS = frozenset({
    "ping",
    "mem_info",
    "stat",
    "list_dir",
    "read_file",
    "read_many",
    "grep",
    "proc_status",
    "ws_list",
    "kprobe_summary",
    "kprobe_threads",
    "kprobe_sym",
    "kprobe_log",
    "kprobe_cpus",
})


class _State:
    def __init__(self):
        self.mu = threading.Lock()
        self.clients: dict[tuple[str, int], tuple[threading.Lock, BoardClient]] = {}
        self.serials: dict[str, SerialHub] = {}
        self.forwards: dict[str, LocalForwarder | RemoteForwarder] = {}
        self.fwd_seq = 0
        self.last_active = time.monotonic()
        self.stop_event = threading.Event()


def _get_client_entry(state: _State, host: str, port: int, token: str, arch: str = "") -> tuple[threading.Lock, BoardClient]:
    key = (host, port)
    with state.mu:
        entry = state.clients.get(key)
        if entry is None:
            cli = BoardClient(host, port, token, arch=arch)
            entry = (threading.Lock(), cli)
            state.clients[key] = entry
        else:
            if token:
                entry[1].token = token
            if arch:
                entry[1].arch = arch
        return entry


def _decode_b64_fields(method: str, kwargs: dict) -> dict:
    kw = dict(kwargs)
    if method == "write_file" and isinstance(kw.get("data_b64"), str):
        kw["data"] = base64.b64decode(kw.pop("data_b64"))
    if method == "exec_cmd" and isinstance(kw.get("stdin_b64"), str):
        kw["stdin_data"] = base64.b64decode(kw.pop("stdin_b64"))
    return kw


def _encode_result(method: str, res):
    if method == "read_file" and isinstance(res, dict) and isinstance(res.get("data"), (bytes, bytearray)):
        out = dict(res)
        out["data_b64"] = base64.b64encode(bytes(out.pop("data"))).decode("ascii")
        return out
    if method == "read_many" and isinstance(res, list):
        encoded = []
        for ent in res:
            if isinstance(ent, dict) and isinstance(ent.get("data"), (bytes, bytearray)):
                item = dict(ent)
                item["data_b64"] = base64.b64encode(bytes(item.pop("data"))).decode("ascii")
                encoded.append(item)
            else:
                encoded.append(ent)
        return encoded
    return res


def _handle_shutdown_call(state: _State, host: str, port: int, cli: BoardClient, keep_files: bool) -> dict:
    def _fallback_telnet() -> dict:
        cli.close()
        try:
            res = shutdown_stale_boardd_via_telnet(host, keep_files=keep_files)
        except (OSError, RuntimeError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}
        with state.mu:
            state.clients.pop((host, port), None)
        return {"ok": True, "data": res}

    if cli.sock is not None:
        try:
            res = cli.shutdown(keep_files=keep_files)
            with state.mu:
                state.clients.pop((host, port), None)
            return {"ok": True, "data": res}
        except SydbError as exc:
            if exc.code == errno.EACCES:
                return _fallback_telnet()
            return {"ok": False, "code": exc.code, "error": exc.message}
        except (OSError, proto.ProtocolError):
            cli.close()
        except (ValueError, RuntimeError, ftplib.Error) as exc:
            return {"ok": False, "error": str(exc)}

    try:
        cli.connect(auto_bootstrap=False)
    except (OSError, SydbError, proto.ProtocolError, ValueError):
        return _fallback_telnet()

    try:
        res = cli.shutdown(keep_files=keep_files)
        with state.mu:
            state.clients.pop((host, port), None)
        return {"ok": True, "data": res}
    except SydbError as exc:
        if exc.code == errno.EACCES:
            return _fallback_telnet()
        return {"ok": False, "code": exc.code, "error": exc.message}
    except (OSError, proto.ProtocolError, ValueError, RuntimeError, ftplib.Error) as exc:
        cli.close()
        return {"ok": False, "error": str(exc)}


def _handle_board_call(state: _State, req: dict) -> dict:
    host = req["host"]
    port = int(req.get("port", DEFAULT_PORT))
    token = req.get("token", "")
    arch = req.get("arch", "")
    method = req.get("method", "")
    if method not in _BOARD_METHODS:
        return {"ok": False, "error": f"unsupported method: {method}"}
    kwargs = _decode_b64_fields(method, req.get("kwargs") or {})
    lock, cli = _get_client_entry(state, host, port, token, arch)
    retryable = method in _IDEMPOTENT_METHODS
    with lock:
        if method == "shutdown":
            return _handle_shutdown_call(state, host, port, cli, bool(kwargs.get("keep_files", False)))
        last_exc: Exception | None = None
        for attempt in range(2):
            sent = False
            try:
                if cli.sock is None:
                    cli.connect(auto_bootstrap=True)
                sent = True
                res = getattr(cli, method)(**kwargs)
                if method == "shutdown":
                    with state.mu:
                        state.clients.pop((host, port), None)
                return {"ok": True, "data": _encode_result(method, res)}
            except SydbError as exc:
                return {"ok": False, "code": exc.code, "error": exc.message}
            except (OSError, proto.ProtocolError) as exc:
                last_exc = exc
                cli.close()
                if attempt == 0 and (not sent or retryable):
                    continue
                break
            except (ValueError, RuntimeError, ftplib.Error) as exc:
                return {"ok": False, "error": str(exc)}
        return {"ok": False, "error": str(last_exc)}


def _get_or_attach_serial(state: _State, target: str) -> SerialHub:
    host, port_s = target.rsplit(":", 1)
    port = int(port_s)
    with state.mu:
        existing = state.serials.get(target)
        if existing is not None and existing.status()["connected"]:
            return existing
        hub = SerialHub(host, port)
        hub.start()
        state.serials[target] = hub
        return hub


def _handle_rpc(state: _State, req: dict) -> dict:
    state.last_active = time.monotonic()
    action = req.get("action", "")

    if action == "status":
        with state.mu:
            boards = [f"{h}:{p}" for (h, p) in state.clients.keys()]
            serials = {k: v.status() for k, v in state.serials.items()}
            forwards = {k: v.status() for k, v in state.forwards.items()}
        return {"ok": True, "pid": os.getpid(), "boards": boards, "serials": serials, "forwards": forwards}

    if action == "stop":
        state.stop_event.set()
        return {"ok": True}

    if action == "forward_add":
        host = req["host"]
        port = int(req.get("port", DEFAULT_PORT))
        token = req.get("token", "")
        if not token:
            saved = load_board_state(host)
            if saved.get("port", DEFAULT_PORT) == port:
                token = saved.get("token", "")
        mode = req.get("mode", "")
        spec = req.get("spec", "")
        if mode == "local":
            fwd: LocalForwarder | RemoteForwarder = LocalForwarder(host, port, spec, token=token)
        elif mode == "remote":
            fwd = RemoteForwarder(host, port, spec, token=token)
        else:
            return {"ok": False, "error": f"invalid forward mode: {mode}"}
        fwd.start()
        with state.mu:
            state.fwd_seq += 1
            fid = f"fwd-{state.fwd_seq}"
            state.forwards[fid] = fwd
        return {"ok": True, "data": {"id": fid, **fwd.status()}}

    if action == "forward_ls":
        with state.mu:
            items = [{"id": fid, **fwd.status()} for fid, fwd in state.forwards.items()]
        return {"ok": True, "data": items}

    if action == "forward_rm":
        fid = req.get("id", "")
        with state.mu:
            fwd = state.forwards.pop(fid, None)
        if fwd is None:
            return {"ok": False, "error": f"forward not found: {fid}"}
        fwd.stop()
        return {"ok": True, "data": {"removed": True, "id": fid}}

    if action == "serial_attach":
        target = req["target"]
        hub = _get_or_attach_serial(state, target)
        return {"ok": True, "data": hub.status()}

    if action == "serial_tail":
        target = req["target"]
        hub = _get_or_attach_serial(state, target)
        return {"ok": True, "data": hub.tail(int(req.get("lines", 50)), clean=bool(req.get("clean", True)))}

    if action == "serial_send":
        target = req["target"]
        hub = _get_or_attach_serial(state, target)
        try:
            out = hub.send(
                req.get("cmd", ""),
                req.get("wait", "#"),
                float(req.get("timeout", 3.0)),
                clean=bool(req.get("clean", True)),
            )
        except TimeoutError as exc:
            return {"ok": False, "timed_out": True, "error": str(exc)}
        return {"ok": True, "data": out}

    if action == "serial_status":
        target = req.get("target")
        with state.mu:
            if target:
                hub = state.serials.get(target)
                return {"ok": True, "data": hub.status() if hub else None}
            return {"ok": True, "data": {k: v.status() for k, v in state.serials.items()}}

    if action == "serial_detach":
        target = req["target"]
        with state.mu:
            hub = state.serials.pop(target, None)
        if hub:
            hub.stop()
        return {"ok": True}

    if action == "ping_board":
        return _handle_board_call(
            state,
            {
                "host": req["host"],
                "port": req.get("port", DEFAULT_PORT),
                "token": req.get("token", ""),
                "method": "ping",
                "kwargs": {},
            },
        )

    if action == "board_call":
        return _handle_board_call(state, req)

    return {"ok": False, "error": f"unknown action: {action}"}


def serve_forever(idle_seconds: int = 3600) -> None:
    DAEMON_DIR.mkdir(parents=True, exist_ok=True)
    if SOCK_PATH.exists():
        SOCK_PATH.unlink()
    PID_PATH.write_text(str(os.getpid()), encoding="utf-8")
    state = _State()

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            line = self.rfile.readline()
            if not line:
                return
            try:
                req = json.loads(line.decode("utf-8"))
                resp = _handle_rpc(state, req)
            except Exception as exc:
                resp = {"ok": False, "error": str(exc)}
            self.wfile.write((json.dumps(resp) + "\n").encode("utf-8"))
            self.wfile.flush()

    class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
        daemon_threads = True

    srv = Server(str(SOCK_PATH), Handler)
    srv.timeout = 0.5
    try:
        while not state.stop_event.is_set():
            srv.handle_request()
            if idle_seconds > 0 and (time.monotonic() - state.last_active) > idle_seconds:
                break
    finally:
        with state.mu:
            fwds = list(state.forwards.values())
            state.forwards.clear()
            hubs = list(state.serials.values())
            state.serials.clear()
            clis = [cli for _, cli in state.clients.values()]
            state.clients.clear()
        for fwd in fwds:
            fwd.stop()
        for hub in hubs:
            hub.stop()
        for cli in clis:
            cli.close()
        srv.server_close()
        if SOCK_PATH.exists():
            SOCK_PATH.unlink()
        if PID_PATH.exists():
            PID_PATH.unlink()


def daemon_call(req: dict, timeout: float = 10.0) -> dict:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    sock.connect(str(SOCK_PATH))
    try:
        sock.sendall((json.dumps(req) + "\n").encode("utf-8"))
        buf = bytearray()
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                break
            buf.extend(chunk)
            if b"\n" in chunk:
                break
        return json.loads(buf.decode("utf-8"))
    finally:
        sock.close()


def daemon_running() -> bool:
    if not SOCK_PATH.exists():
        return False
    try:
        r = daemon_call({"action": "status"}, timeout=1.5)
        return bool(r.get("ok"))
    except Exception:
        return False

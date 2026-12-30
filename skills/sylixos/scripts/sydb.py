#!/usr/bin/env python3
import argparse
import base64
import errno
import ftplib
import json
import os
import signal
import subprocess
import sys
import threading
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from sydb_lib.bootstrap import (
    DEFAULT_IDLE_TIMEOUT,
    DEFAULT_PORT,
    ensure_boardd,
    load_board_state,
    reboot_and_wait,
    resolve_workspace_path,
    shutdown_stale_boardd_via_telnet,
)
from sydb_lib.client import BoardClient, parse_signal, parse_size_bytes
from sydb_lib.daemon import daemon_call, daemon_running, serve_forever
from sydb_lib.forward import LocalForwarder, RemoteForwarder
from sydb_lib.gdb_mi import gdb_inspect
from sydb_lib.observe import (
    collect_snapshot,
    kprobe_diff,
    load_follow_cursor,
    make_follow_cursor,
    net_table,
    read_follow_step,
    save_follow_cursor,
    sys_lsof,
    sys_mem,
    sys_ps,
)
from sydb_lib.protocol import ProtocolError, SydbError
from sydb_lib.serial_proxy import SerialHub

_GLOBAL_VALUE_OPTS = frozenset({"--board", "--token", "--arch", "--workspace"})
_GLOBAL_FLAG_OPTS = frozenset({"--direct", "--json"})
_SUBCMD_VALUE_OPTS = frozenset({
    "--port", "--owner", "--id", "--note", "--ttl-ms", "--idle-timeout", "--wait-ready",
    "--power-cmd", "--serial", "--pid", "--grep", "--out", "--log", "-L", "-R", "--depth", "--glob",
    "--offset", "--len", "--start-line", "--end-line", "--tail", "--head", "--max-bytes",
    "--interval", "--cursor", "--max-polls", "--context", "-C", "--max-matches", "--data",
    "--from-file", "--mode", "--old", "--new", "--cwd", "--env", "--timeout", "--stack-size",
    "--lines", "--wait", "--signal", "--match", "--elf", "--exec", "--break", "--eval",
    "--sysroot", "--max-frames", "--ko", "--module", "--top", "--name", "--addr", "--since",
    "--retries", "--batch-files",
})


def _hoist_global_opts(argv: list[str]) -> list[str]:
    hoisted: list[str] = []
    rest: list[str] = []
    cmd = ""
    subcmd = ""
    i = 0
    n = len(argv)
    while i < n:
        tok = argv[i]
        if tok == "--":
            rest.extend(argv[i:])
            break
        if cmd == "exec" or (cmd == "proc" and subcmd == "spawn"):
            if not tok.startswith("-"):
                rest.extend(argv[i:])
                break
        if tok in _GLOBAL_FLAG_OPTS:
            hoisted.append(tok)
            i += 1
            continue
        if tok in _GLOBAL_VALUE_OPTS:
            if i + 1 < n:
                hoisted.append(tok)
                hoisted.append(argv[i + 1])
                i += 2
                continue
            rest.append(tok)
            i += 1
            continue
        eq_name = tok.split("=", 1)[0] if "=" in tok else ""
        if eq_name in _GLOBAL_VALUE_OPTS:
            hoisted.append(tok)
            i += 1
            continue
        if tok in _SUBCMD_VALUE_OPTS:
            rest.append(tok)
            if i + 1 < n:
                rest.append(argv[i + 1])
                i += 2
            else:
                i += 1
            continue
        if eq_name in _SUBCMD_VALUE_OPTS:
            rest.append(tok)
            i += 1
            continue
        if not tok.startswith("-"):
            if not cmd:
                cmd = tok
            elif not subcmd:
                subcmd = tok
        rest.append(tok)
        i += 1
    return hoisted + rest


def _emit(data, as_json: bool) -> None:
    if as_json or not isinstance(data, str):
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    if data:
        sys.stdout.write(data if data.endswith("\n") else data + "\n")


def _ensure_daemon_bg() -> None:
    if daemon_running():
        return
    subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve()), "daemon", "_serve"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        if daemon_running():
            return
        time.sleep(0.05)
    raise RuntimeError("failed to start sydb host daemon")


def _env_sydb_timeout() -> float | None:
    raw = os.environ.get("SYDB_TIMEOUT", "").strip()
    if not raw:
        return None
    try:
        val = float(raw)
        return val if val > 0 else None
    except ValueError:
        return None


def _decode_daemon_data(method: str, data):
    def _decode_entry(ent):
        if isinstance(ent, dict) and "data_b64" in ent:
            item = dict(ent)
            item["data"] = base64.b64decode(item.pop("data_b64"))
            return item
        return ent

    if method == "read_file":
        return _decode_entry(data)
    if method == "read_many" and isinstance(data, list):
        return [_decode_entry(ent) for ent in data]
    return data


@contextmanager
def _direct_serial(target: str):
    host, port_s = target.rsplit(":", 1)
    hub = SerialHub(host, int(port_s))
    hub.start()
    try:
        yield hub
    finally:
        hub.stop()


def _parse_signal_arg(val: str) -> int:
    try:
        return parse_signal(val)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _add_kill_args(subparser: argparse.ArgumentParser) -> None:
    subparser.add_argument("pid", type=int)
    subparser.add_argument(
        "--signal",
        type=_parse_signal_arg,
        default=15,
        help="Signal number or SylixOS name: HUP=1, INT=2, KILL=9, TERM=15, USR1=30, USR2=31 (optional SIG prefix)",
    )
    subparser.add_argument("--match", default="")
    subparser.add_argument("--pgroup", action="store_true")


def _build_kill_kwargs(args) -> dict:
    kw: dict = {"pid": args.pid, "sig": args.signal, "match": args.match}
    if args.pgroup:
        kw["pgroup"] = True
    return kw


def _add_output_filter_args(subparser: argparse.ArgumentParser) -> None:
    subparser.add_argument("--grep", default="")
    subparser.add_argument("-i", "--ignore-case", action="store_true")
    subparser.add_argument("--head", type=int, default=0)
    subparser.add_argument("--tail", type=int, default=0)
    subparser.add_argument("--max-bytes", type=int, default=262144)


def _emit_cmd_output(res: dict, as_json: bool) -> None:
    if as_json:
        _emit(res, True)
        return
    if res["stdout"]:
        sys.stdout.write(res["stdout"])
    if res["stderr"]:
        sys.stderr.write(res["stderr"])


def _target_has_json_flag(argv: list[str]) -> bool:
    return len(argv) > 1 and "--json" in argv[1:]


def _add_gdb_common_args(subparser: argparse.ArgumentParser) -> None:
    subparser.add_argument("--elf", required=True)
    subparser.add_argument("--pid", type=int)
    subparser.add_argument("--exec", dest="remote_exec", default="")
    subparser.add_argument("--port", dest="gdb_port", type=int, default=0)
    subparser.add_argument("--sysroot", default="")
    subparser.add_argument("--all-threads", action="store_true")
    subparser.add_argument("--max-frames", type=int, default=0)


def build_parser() -> argparse.ArgumentParser:
    default_idle_timeout = int(os.environ.get("SYDB_IDLE_TIMEOUT", DEFAULT_IDLE_TIMEOUT))
    parser = argparse.ArgumentParser(prog="sydb")
    parser.add_argument("--board", default=os.environ.get("SYDB_BOARD", ""))
    parser.add_argument("--port", type=int, default=int(os.environ.get("SYDB_PORT", DEFAULT_PORT)))
    parser.add_argument("--token", default=os.environ.get("SYDB_TOKEN", ""))
    parser.add_argument("--arch", default=os.environ.get("SYDB_ARCH", ""))
    parser.add_argument("--workspace", default=os.environ.get("SYDB_WORKSPACE", ""))
    parser.add_argument("--direct", action="store_true")
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit JSON output (must precede '--' and target command for exec/proc spawn)",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("ping")
    p_bs = sub.add_parser("bootstrap")
    p_bs.add_argument("--force", action="store_true")
    p_bs.add_argument("--idle-timeout", type=int, default=default_idle_timeout)
    p_sd = sub.add_parser("shutdown")
    p_sd.add_argument("--keep-files", action="store_true")

    p_rb = sub.add_parser("reboot")
    p_rb.add_argument("--wait-ready", type=float, default=60.0)
    p_rb_grp = p_rb.add_mutually_exclusive_group()
    p_rb_grp.add_argument("--power-cmd", default="")
    p_rb_grp.add_argument("--serial", default="")
    p_rb.add_argument("--idle-timeout", type=int, default=default_idle_timeout)

    p_lease = sub.add_parser("lease")
    p_lease.add_argument("lease_cmd", choices=("status", "acquire", "renew", "release"))
    p_lease.add_argument("--owner", default="")
    p_lease.add_argument("--id", dest="lease_id", default="")
    p_lease.add_argument("--note", default="")
    p_lease.add_argument("--ttl-ms", type=int, default=60000)

    p_ps = sub.add_parser("ps")
    p_ps.add_argument("--pid", type=int)
    p_ps.add_argument("--grep", default="")

    sub.add_parser("mem")

    p_lsof = sub.add_parser("lsof")
    p_lsof.add_argument("substr")

    p_net = sub.add_parser("net")
    p_net.add_argument("--listen", action="store_true")
    p_net.add_argument("--port", dest="net_port", type=int)

    p_kill = sub.add_parser("kill")
    _add_kill_args(p_kill)

    p_snap = sub.add_parser("snapshot")
    p_snap.add_argument("--out", required=True)
    p_snap.add_argument("--pid", action="extend", nargs="+", type=int, default=[])
    p_snap.add_argument("--log", action="extend", nargs="+", default=[])
    p_snap.add_argument("--with-kprobe", action="store_true")

    p_fwd = sub.add_parser("forward")
    p_fwd_grp = p_fwd.add_mutually_exclusive_group()
    p_fwd_grp.add_argument("-L", dest="local_spec", default="")
    p_fwd_grp.add_argument("-R", dest="remote_spec", default="")
    p_fwd.add_argument("fwd_args", nargs="*")

    p_tmp = sub.add_parser("tmp")
    tsub = p_tmp.add_subparsers(dest="tmp_cmd", required=True)
    p_tcreate = tsub.add_parser("create")
    p_tcreate.add_argument("ws_id", nargs="?", default="")
    tsub.add_parser("ls")
    p_trm = tsub.add_parser("rm")
    p_trm.add_argument("ws_id", nargs="?", default="")
    p_trm.add_argument("--all", action="store_true")
    p_trm.add_argument("--force", action="store_true")
    p_tclean = tsub.add_parser("clean")
    p_tclean.add_argument("--force", action="store_true")

    p_stat = sub.add_parser("stat")
    p_stat.add_argument("paths", nargs="+")
    p_stat.add_argument("--crc32", action="store_true")
    p_stat.add_argument("--sha256", action="store_true")

    p_ls = sub.add_parser("ls")
    p_ls.add_argument("path")
    p_ls.add_argument("--depth", type=int, default=1)
    p_ls.add_argument("--glob", default="")

    p_read = sub.add_parser("read")
    p_read.add_argument("path")
    p_read.add_argument("--offset", type=int)
    p_read.add_argument("--len", type=int, dest="length")
    p_read.add_argument("--start-line", type=int)
    p_read.add_argument("--end-line", type=int)
    p_read.add_argument("--head", type=int)
    p_read.add_argument("--tail", type=int)
    p_read.add_argument("--max-bytes", type=int, default=262144)
    p_read.add_argument("--follow", action="store_true")
    p_read.add_argument("--interval", type=float, default=0.5)
    p_read.add_argument("--cursor", default="")
    p_read.add_argument("--max-polls", type=int, default=0)
    p_read.add_argument("--timeout", type=float, default=None)
    p_read.add_argument("--retries", type=int, default=1)

    p_grep = sub.add_parser("grep")
    p_grep.add_argument("pattern")
    p_grep.add_argument("path")
    p_grep.add_argument("-i", "--ignore-case", action="store_true")
    p_grep.add_argument("-C", "--context", type=int, default=0)
    p_grep.add_argument("--max-matches", type=int, default=200)
    p_grep.add_argument("--glob", default="")

    p_write = sub.add_parser("write")
    p_write.add_argument("path")
    p_write.add_argument("--data", default="")
    p_write.add_argument("--from-file", default="")
    p_write.add_argument("--mode", default="")
    p_write.add_argument("--append", action="store_true")
    p_write.add_argument("--no-atomic", action="store_true")

    p_patch = sub.add_parser("patch")
    p_patch.add_argument("path")
    p_patch.add_argument("--old", required=True)
    p_patch.add_argument("--new", required=True)
    p_patch.add_argument("--all", action="store_true")

    p_rm = sub.add_parser("rm")
    p_rm.add_argument("paths", nargs="+")
    p_rm.add_argument("-r", "--recursive", action="store_true")
    p_rm.add_argument("--timeout", type=float, default=None)

    p_mkdir = sub.add_parser("mkdir")
    p_mkdir.add_argument("paths", nargs="+")
    p_mkdir.add_argument("--mode", default="0755")

    p_mv = sub.add_parser("mv")
    p_mv.add_argument("src")
    p_mv.add_argument("dst")

    p_chmod = sub.add_parser("chmod")
    p_chmod.add_argument("mode")
    p_chmod.add_argument("path")

    p_put = sub.add_parser("put")
    p_put.add_argument("local")
    p_put.add_argument("remote")
    p_put.add_argument("--mode", default="")
    p_put.add_argument("--verify", action="store_true")
    p_put.add_argument("--timeout", type=float, default=120.0)

    p_get = sub.add_parser("get")
    p_get.add_argument("remote")
    p_get.add_argument("local")
    p_get.add_argument("--offset", type=int, default=0)
    p_get.add_argument("--len", type=int, dest="length")
    p_get.add_argument("--verify", action="store_true")
    p_get.add_argument("--timeout", type=float, default=120.0)

    p_sync = sub.add_parser("sync")
    p_sync.add_argument("local_dir")
    p_sync.add_argument("remote_dir")
    p_sync.add_argument("--delete", action="store_true")
    p_sync.add_argument("--timeout", type=float, default=120.0)
    p_sync.add_argument("--batch-files", type=int, default=256)

    p_exec = sub.add_parser(
        "exec",
        epilog="Global options such as --json must appear before '--' and the target command; arguments after '--' are passed verbatim to the target process.",
    )
    p_exec.add_argument("--cwd", default="")
    p_exec.add_argument("--env", action="append", default=[])
    p_exec.add_argument("--timeout", type=int, default=30000)
    _add_output_filter_args(p_exec)
    p_exec.add_argument("--stack-size", default="")
    p_exec.add_argument("argv", nargs=argparse.REMAINDER)

    p_sh = sub.add_parser("shell")
    p_sh.add_argument("shell_cmd")
    p_sh.add_argument("--timeout", type=int, default=5000)
    _add_output_filter_args(p_sh)

    p_proc = sub.add_parser("proc")
    psub = p_proc.add_subparsers(dest="proc_cmd", required=True)
    p_pspawn = psub.add_parser(
        "spawn",
        epilog="Global options such as --json must appear before '--' and the target command; arguments after '--' are passed verbatim to the target process.",
    )
    p_pspawn.add_argument("--cwd", default="")
    p_pspawn.add_argument("--env", action="append", default=[])
    p_pspawn.add_argument("--log", default="")
    p_pspawn.add_argument("--stack-size", default="")
    p_pspawn.add_argument("argv", nargs=argparse.REMAINDER)
    p_pstat = psub.add_parser("status")
    p_pstat.add_argument("--pid", type=int)
    p_pkill = psub.add_parser("kill")
    _add_kill_args(p_pkill)

    p_ser = sub.add_parser("serial")
    ssub = p_ser.add_subparsers(dest="ser_cmd", required=True)
    for name in ("attach", "detach", "status"):
        ps = ssub.add_parser(name)
        ps.add_argument("target", nargs="?" if name == "status" else None)
    p_stail = ssub.add_parser("tail")
    p_stail.add_argument("target")
    p_stail.add_argument("--lines", type=int, default=50)
    p_stail.add_argument("--raw", action="store_true")
    p_ssend = ssub.add_parser("send")
    p_ssend.add_argument("target")
    p_ssend.add_argument("text", default="", nargs="?")
    p_ssend.add_argument("--wait", default="#")
    p_ssend.add_argument("--timeout", type=float, default=3.0)
    p_ssend.add_argument("--raw", action="store_true")
    p_sreset = ssub.add_parser("reset")
    p_sreset.add_argument("target")
    p_sreset.add_argument("--wait", default="")
    p_sreset.add_argument("--timeout", type=float, default=3.0)
    p_sreset.add_argument("--raw", action="store_true")

    p_gdb = sub.add_parser("gdb")
    gsub = p_gdb.add_subparsers(dest="gdb_cmd", required=True)
    p_ginsp = gsub.add_parser("inspect")
    _add_gdb_common_args(p_ginsp)
    p_ginsp.add_argument("--break", dest="bp", default="")
    p_ginsp.add_argument("--eval", action="append", default=[])
    p_gbt = gsub.add_parser("bt")
    _add_gdb_common_args(p_gbt)

    p_kp = sub.add_parser("kprobe")
    ksub = p_kp.add_subparsers(dest="kp_cmd", required=True)
    p_kload = ksub.add_parser("load")
    p_kload.add_argument("--ko", default="")
    p_kunload = ksub.add_parser("unload")
    p_kunload.add_argument("--module", default="board_probe.ko")
    ksub.add_parser("summary")
    p_kthr = ksub.add_parser("threads")
    p_kthr.add_argument("--pid", type=int, default=-1)
    p_kthr.add_argument("--blocked", action="store_true")
    p_kthr.add_argument("--no-stack", action="store_true")
    p_kthr.add_argument("--top", type=int, default=0)
    p_ksym = ksub.add_parser("sym")
    p_ksym_grp = p_ksym.add_mutually_exclusive_group(required=True)
    p_ksym_grp.add_argument("--name", default="")
    p_ksym_grp.add_argument("--addr", default="")
    p_klog = ksub.add_parser("log")
    p_klog.add_argument("--since", type=int, default=0)
    p_klog.add_argument("--max-bytes", type=int, default=32768)
    ksub.add_parser("cpus")
    p_kdiff = ksub.add_parser("diff")
    p_kdiff.add_argument("--interval", type=float, default=3.0)
    p_kdiff.add_argument("--top", type=int, default=20)

    p_dm = sub.add_parser("daemon")
    dsub = p_dm.add_subparsers(dest="dm_cmd", required=True)
    dsub.add_parser("start")
    p_dm_stop = dsub.add_parser("stop")
    p_dm_stop.add_argument("--force", action="store_true")
    dsub.add_parser("status")
    dsub.add_parser("_serve")
    return parser


def _dispatch(args) -> int:

    if args.cmd == "daemon":
        if args.dm_cmd == "_serve":
            serve_forever()
            return 0
        if args.dm_cmd == "start":
            _ensure_daemon_bg()
            _emit(daemon_call({"action": "status"}), args.json)
            return 0
        if args.dm_cmd == "stop":
            if daemon_running():
                stop_req: dict = {"action": "stop"}
                if args.force:
                    stop_req["force"] = True
                r = daemon_call(stop_req)
                _emit(r, args.json)
                return 0 if r.get("ok") else 1
            _emit({"ok": True, "already_stopped": True}, args.json)
            return 0
        if args.dm_cmd == "status":
            if daemon_running():
                _emit(daemon_call({"action": "status"}), args.json)
            else:
                _emit({"ok": False, "running": False}, args.json)
            return 0

    if args.cmd == "serial":
        if args.ser_cmd == "attach":
            _ensure_daemon_bg()
            r = daemon_call({"action": "serial_attach", "target": args.target})
            _emit(r, args.json)
            return 0 if r.get("ok") else 1
        if args.ser_cmd == "tail":
            if not args.direct and daemon_running():
                r = daemon_call({"action": "serial_tail", "target": args.target, "lines": args.lines, "clean": not args.raw})
                if not r.get("ok"):
                    _emit(r, args.json)
                    return 1
                _emit(r if args.json else r["data"], args.json)
                return 0
            with _direct_serial(args.target) as hub:
                out = hub.tail(args.lines, clean=not args.raw)
                _emit({"ok": True, "data": out} if args.json else out, args.json)
            return 0
        if args.ser_cmd == "send":
            if not args.direct and daemon_running():
                r = daemon_call(
                    {
                        "action": "serial_send",
                        "target": args.target,
                        "cmd": args.text,
                        "wait": args.wait,
                        "timeout": args.timeout,
                        "clean": not args.raw,
                    },
                    timeout=max(10.0, float(args.timeout) + 5.0),
                )
                if not r.get("ok"):
                    if r.get("timed_out"):
                        raise TimeoutError(r.get("error", "serial send timed out"))
                    raise RuntimeError(r.get("error", "serial send failed"))
                _emit(r if args.json else r["data"], args.json)
                return 0
            with _direct_serial(args.target) as hub:
                out = hub.send(args.text, args.wait, args.timeout, clean=not args.raw)
                _emit({"ok": True, "data": out} if args.json else out, args.json)
            return 0
        if args.ser_cmd == "reset":
            if not args.direct and daemon_running():
                r = daemon_call(
                    {
                        "action": "serial_reset",
                        "target": args.target,
                        "wait": args.wait,
                        "timeout": args.timeout,
                        "clean": not args.raw,
                    },
                    timeout=max(10.0, float(args.timeout) + 5.0),
                )
                if not r.get("ok"):
                    if r.get("timed_out"):
                        raise TimeoutError(r.get("error", "serial reset timed out"))
                    raise RuntimeError(r.get("error", "serial reset failed"))
                _emit(r if args.json else r["data"], args.json)
                return 0
            with _direct_serial(args.target) as hub:
                out = hub.reset(wait_for=args.wait, timeout=args.timeout, clean=not args.raw)
                _emit({"ok": True, "signal": "ctrl-x", "byte": "0x18", "data": out} if args.json else out, args.json)
            return 0
        if args.ser_cmd == "status":
            if not daemon_running():
                _emit({"ok": False, "running": False}, args.json)
                return 0
            _emit(daemon_call({"action": "serial_status", "target": args.target}), args.json)
            return 0
        if args.ser_cmd == "detach":
            if daemon_running():
                _emit(daemon_call({"action": "serial_detach", "target": args.target}), args.json)
            else:
                _emit({"ok": True, "detached": False, "running": False}, args.json)
            return 0

    if args.cmd == "forward" and args.fwd_args and args.fwd_args[0] in ("ls", "rm"):
        if args.fwd_args[0] == "ls":
            if not daemon_running():
                _emit({"ok": True, "data": []}, args.json)
                return 0
            r = daemon_call({"action": "forward_ls"})
            _emit(r, args.json)
            return 0 if r.get("ok") else 1
        if len(args.fwd_args) < 2:
            print("error: forward rm <id> is required", file=sys.stderr)
            return 2
        if not daemon_running():
            _emit({"ok": False, "error": "host daemon not running"}, args.json)
            return 1
        r = daemon_call({"action": "forward_rm", "id": args.fwd_args[1]})
        _emit(r, args.json)
        return 0 if r.get("ok") else 1

    if not args.board:
        print("error: --board <ip> or SYDB_BOARD is required", file=sys.stderr)
        return 2

    if args.cmd == "bootstrap":
        res = ensure_boardd(
            args.board,
            args.port,
            args.token,
            force=args.force,
            arch=args.arch,
            idle_timeout=args.idle_timeout,
        )
        _emit(res, args.json)
        return 0

    if args.cmd == "reboot":
        serial_reset_fn = None
        if args.serial and not args.direct and daemon_running():
            def _via_daemon_serial_reset(target: str, timeout: float) -> str:
                r = daemon_call(
                    {
                        "action": "serial_reset",
                        "target": target,
                        "wait": "",
                        "timeout": timeout,
                        "clean": True,
                    },
                    timeout=max(10.0, float(timeout) + 5.0),
                )
                if not r.get("ok"):
                    if r.get("timed_out"):
                        raise TimeoutError(r.get("error", "serial reset timed out"))
                    raise RuntimeError(r.get("error", "serial reset failed"))
                return str(r.get("data", ""))

            serial_reset_fn = _via_daemon_serial_reset
        res = reboot_and_wait(
            args.board,
            port=args.port,
            token=args.token,
            arch=args.arch,
            wait_ready=args.wait_ready,
            power_cmd=args.power_cmd,
            serial_target=args.serial,
            serial_reset_fn=serial_reset_fn,
            idle_timeout=args.idle_timeout,
        )
        _emit(res, args.json)
        return 0

    if args.cmd == "forward":
        if args.local_spec:
            mode, spec = "local", args.local_spec
        elif args.remote_spec:
            mode, spec = "remote", args.remote_spec
        else:
            mode, spec = "", ""
        if args.fwd_args:
            if args.fwd_args[0] != "add" or not mode or not spec:
                print("error: usage: forward <-L|-R> <spec> | forward add <-L|-R> <spec> | forward ls | forward rm <id>", file=sys.stderr)
                return 2
            bs = ensure_boardd(args.board, args.port, args.token, force=False, arch=args.arch)
            _ensure_daemon_bg()
            r = daemon_call({
                "action": "forward_add",
                "host": args.board,
                "port": bs["port"],
                "token": bs["token"],
                "mode": mode,
                "spec": spec,
            })
            _emit(r, args.json)
            return 0 if r.get("ok") else 1
        if not mode or not spec:
            print("error: -L <spec> or -R <spec> is required", file=sys.stderr)
            return 2
        bs = ensure_boardd(args.board, args.port, args.token, force=False, arch=args.arch)
        fwd: LocalForwarder | RemoteForwarder = (
            LocalForwarder(args.board, bs["port"], spec, token=bs["token"])
            if mode == "local"
            else RemoteForwarder(args.board, bs["port"], spec, token=bs["token"])
        )
        stop_ev = threading.Event()
        prev_int = signal.getsignal(signal.SIGINT)
        prev_term = signal.getsignal(signal.SIGTERM)

        def _on_sig(_signum, _frame):
            stop_ev.set()

        signal.signal(signal.SIGINT, _on_sig)
        signal.signal(signal.SIGTERM, _on_sig)
        fwd.start()
        try:
            sys.stdout.write(json.dumps({"ok": True, **fwd.status()}, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            while not stop_ev.is_set():
                time.sleep(0.2)
        except KeyboardInterrupt:
            pass
        finally:
            fwd.stop()
            signal.signal(signal.SIGINT, prev_int)
            signal.signal(signal.SIGTERM, prev_term)
        return 0

    direct_cmd = args.cmd in ("put", "get", "sync", "gdb", "snapshot")
    if args.cmd == "read" and args.follow:
        direct_cmd = True
    if args.cmd == "kprobe" and args.kp_cmd == "diff":
        direct_cmd = True
    use_daemon = (not args.direct) and daemon_running() and (not direct_cmd)

    env_timeout = _env_sydb_timeout()

    def call_board(method: str, _rpc_timeout: float | None = None, _rpc_retries: int | None = None, **kwargs):
        if use_daemon:
            rpc_kw = dict(kwargs)
            if method == "write_file" and isinstance(rpc_kw.get("data"), (bytes, bytearray)):
                rpc_kw["data_b64"] = base64.b64encode(bytes(rpc_kw.pop("data"))).decode("ascii")
            if method == "exec_cmd" and isinstance(rpc_kw.get("stdin_data"), (bytes, bytearray)):
                rpc_kw["stdin_b64"] = base64.b64encode(bytes(rpc_kw.pop("stdin_data"))).decode("ascii")
            req: dict = {
                "action": "board_call",
                "host": args.board,
                "port": args.port,
                "token": args.token,
                "arch": args.arch,
                "method": method,
                "kwargs": rpc_kw,
            }
            eff_rpc_timeout = float(_rpc_timeout) if _rpc_timeout is not None else env_timeout
            if eff_rpc_timeout is not None:
                req["timeout"] = eff_rpc_timeout
            if _rpc_retries is not None:
                req["retries"] = int(_rpc_retries)
            base_wait = max(
                eff_rpc_timeout if eff_rpc_timeout is not None else 30.0,
                float(kwargs.get("timeout_ms", 10000)) / 1000.0 + 15.0,
            )
            r = daemon_call(req, timeout=max(35.0, base_wait + 10.0))
            if not r.get("ok"):
                if "code" in r:
                    raise SydbError(r["code"], r.get("error", "error"))
                raise RuntimeError(r.get("error", "daemon call failed"))
            return _decode_daemon_data(method, r["data"])
        max_attempts = 1 + max(0, min(5, int(_rpc_retries))) if _rpc_retries is not None else 1
        last_exc: Exception | None = None
        budget = float(_rpc_timeout) if _rpc_timeout is not None else None
        t_start = time.monotonic()
        for attempt in range(max_attempts):
            attempt_timeout = budget
            if budget is not None:
                rem = max(2.0, budget - (time.monotonic() - t_start))
                if attempt + 1 < max_attempts and budget >= 10.0:
                    attempt_timeout = min(rem, max(5.0, budget / float(max_attempts)))
                else:
                    attempt_timeout = rem
            cli = BoardClient(args.board, args.port, args.token, arch=args.arch) if attempt_timeout is None else BoardClient(args.board, args.port, args.token, timeout=attempt_timeout, arch=args.arch)
            try:
                cli.connect()
                return getattr(cli, method)(**kwargs)
            except (OSError, ProtocolError) as exc:
                last_exc = exc
                if attempt + 1 < max_attempts:
                    continue
                raise
            finally:
                cli.close()
        assert last_exc is not None
        raise last_exc

    class _ObsProxy:
        @property
        def token(self) -> str:
            if args.token:
                return args.token
            saved = load_board_state(args.board)
            if saved.get("port", DEFAULT_PORT) == args.port:
                return str(saved.get("token", "") or "")
            return ""

        def list_dir(self, path: str, max_depth: int = 1, glob: str = ""):
            return call_board("list_dir", path=path, max_depth=max_depth, glob=glob)

        def read_many(self, paths: list[str], max_bytes: int = 65536):
            return call_board("read_many", paths=paths, max_bytes=max_bytes)

        def read_file(self, path: str, max_bytes: int = 65536):
            return call_board("read_file", path=path, max_bytes=max_bytes)

        def shell_cmd(self, cmd: str, timeout_ms: int = 5000):
            return call_board("shell_cmd", cmd=cmd, timeout_ms=timeout_ms)

        def mem_info(self):
            return call_board("mem_info")

    def _obs_client():
        if use_daemon:
            return nullcontext(_ObsProxy())
        return BoardClient(args.board, args.port, args.token, arch=args.arch)

    def _prepare_proc_args() -> tuple[list[str], str, int]:
        argv = list(args.argv)
        if argv and argv[0] == "--":
            argv = argv[1:]
        if argv and args.workspace:
            argv[0] = rpath(argv[0])
        cwd = rpath(args.cwd) if args.cwd else (rpath(".") if args.workspace else "")
        return argv, cwd, parse_size_bytes(args.stack_size)

    def rpath(p: str) -> str:
        return resolve_workspace_path(p, args.workspace)

    if args.cmd == "ping":
        _emit(call_board("ping"), args.json)
        return 0
    if args.cmd == "shutdown":
        if use_daemon:
            res = call_board("shutdown", keep_files=args.keep_files)
            _emit(res, args.json)
        else:
            cli = BoardClient(args.board, args.port, args.token, arch=args.arch)
            fallback = False
            try:
                cli.connect(auto_bootstrap=False)
                res = cli.shutdown(keep_files=args.keep_files)
            except SydbError as exc:
                if exc.code != errno.EACCES:
                    raise
                fallback = True
            except (OSError, ProtocolError, ValueError):
                if cli.sock is not None:
                    raise
                fallback = True
            finally:
                cli.close()
            if fallback:
                res = shutdown_stale_boardd_via_telnet(args.board, keep_files=args.keep_files)
            _emit(res, args.json)
        if not args.json and isinstance(res, dict) and res.get("warning"):
            sys.stderr.write(f"[sydb warning] {res['warning']}\n")
        return 0
    if args.cmd == "lease":
        _emit(
            call_board(
                "lease",
                action=args.lease_cmd,
                owner=args.owner,
                lease_id=args.lease_id,
                note=args.note,
                ttl_ms=args.ttl_ms,
            ),
            args.json,
        )
        return 0
    if args.cmd == "ps":
        with _obs_client() as cli:
            _emit(sys_ps(cli, pid=args.pid, grep=args.grep), args.json)
        return 0
    if args.cmd == "mem":
        with _obs_client() as cli:
            _emit(sys_mem(cli), args.json)
        return 0
    if args.cmd == "lsof":
        with _obs_client() as cli:
            _emit(sys_lsof(cli, args.substr), args.json)
        return 0
    if args.cmd == "net":
        with _obs_client() as cli:
            _emit(net_table(cli, listen_only=args.listen, port=args.net_port), args.json)
        return 0
    if args.cmd == "kill":
        _emit(call_board("proc_kill", **_build_kill_kwargs(args)), args.json)
        return 0
    if args.cmd == "tmp":
        if args.tmp_cmd == "create":
            _emit(call_board("ws_create", ws_id=args.ws_id), args.json)
            return 0
        if args.tmp_cmd == "ls":
            _emit(call_board("ws_list"), args.json)
            return 0
        if args.tmp_cmd == "rm":
            if not args.all and not args.ws_id:
                print("error: workspace id or --all is required", file=sys.stderr)
                return 2
            rm_kw = {"ws_id": args.ws_id, "remove_all": args.all}
            if args.force:
                rm_kw["force"] = True
            res = call_board("ws_rm", **rm_kw)
            _emit(res, args.json)
            if not args.json and isinstance(res, dict) and res.get("warning"):
                sys.stderr.write(f"[sydb warning] {res['warning']}\n")
            return 0
        if args.tmp_cmd == "clean":
            clean_kw = {"remove_all": True}
            if args.force:
                clean_kw["force"] = True
            res = call_board("ws_rm", **clean_kw)
            _emit(res, args.json)
            if not args.json and isinstance(res, dict) and res.get("warning"):
                sys.stderr.write(f"[sydb warning] {res['warning']}\n")
            return 0
    if args.cmd == "stat":
        entries = call_board("stat", paths=[rpath(p) for p in args.paths], want_crc32=args.crc32, want_sha256=args.sha256)
        _emit({"count": len(entries), "entries": entries}, args.json)
        return 0
    if args.cmd == "ls":
        _emit(call_board("list_dir", path=rpath(args.path), max_depth=args.depth, glob=args.glob), args.json)
        return 0
    if args.cmd == "read":
        target = rpath(args.path)
        if args.follow:
            cur = load_follow_cursor(args.cursor, target) if args.cursor else make_follow_cursor(target)
            polls = 0
            max_retries = max(0, min(10, int(args.retries)))
            consec_errors = 0
            cli = BoardClient(args.board, args.port, args.token, timeout=args.timeout, arch=args.arch)
            try:
                while True:
                    try:
                        if cli.sock is None:
                            cli.connect()
                        step = read_follow_step(cli, target, cursor=cur, max_bytes=args.max_bytes)
                        consec_errors = 0
                    except (OSError, ProtocolError):
                        cli.close()
                        consec_errors += 1
                        if consec_errors > max_retries:
                            raise
                        time.sleep(min(1.0, max(0.05, args.interval)))
                        continue
                    cur = step["cursor"]
                    if args.cursor:
                        save_follow_cursor(args.cursor, cur)
                    if args.json:
                        if step["data"] or step["rotated"] or not step["exists"] or args.max_polls == 1:
                            out_step = {k: v for k, v in step.items() if k != "data"}
                            sys.stdout.write(json.dumps(out_step, ensure_ascii=False) + "\n")
                            sys.stdout.flush()
                    else:
                        if step["rotated"]:
                            sys.stderr.write(f"[rotated: {step['rotation_reason']}]\n")
                            sys.stderr.flush()
                        if step["data"]:
                            sys.stdout.buffer.write(step["data"])
                            sys.stdout.buffer.flush()
                    polls += 1
                    if args.max_polls > 0 and polls >= args.max_polls:
                        break
                    time.sleep(max(0.05, args.interval))
            except KeyboardInterrupt:
                return 0
            finally:
                cli.close()
            return 0
        start_line = args.start_line
        end_line = args.end_line
        if args.head is not None:
            if args.head <= 0:
                raise ValueError("--head must be > 0")
            if args.tail is not None or start_line is not None or end_line is not None:
                raise ValueError("--head cannot be combined with --tail, --start-line, or --end-line")
            start_line = 1
            end_line = args.head
        res = call_board(
            "read_file",
            _rpc_timeout=args.timeout,
            _rpc_retries=args.retries,
            path=target,
            offset=args.offset,
            length=args.length,
            start_line=start_line,
            end_line=end_line,
            tail_lines=args.tail,
            max_bytes=args.max_bytes,
        )
        if args.json:
            res["data"] = res["data"].decode("utf-8", errors="replace")
            _emit(res, True)
        else:
            sys.stdout.buffer.write(res["data"])
        return 0
    if args.cmd == "grep":
        res = call_board(
            "grep",
            path=rpath(args.path),
            pattern=args.pattern,
            ignore_case=args.ignore_case,
            context=args.context,
            max_matches=args.max_matches,
            file_glob=args.glob,
        )
        _emit(res if args.json else res["output"], args.json)
        return 0
    if args.cmd == "write":
        target = rpath(args.path)
        if args.workspace:
            call_board("ws_create", ws_id=args.workspace)
        data = Path(args.from_file).read_bytes() if args.from_file else args.data.encode("utf-8")
        mode = int(args.mode, 8) if args.mode else None
        _emit(
            call_board("write_file", path=target, data=data, mode=mode, atomic=not args.no_atomic, append=args.append),
            args.json,
        )
        return 0
    if args.cmd == "patch":
        _emit(
            call_board("patch_file", path=rpath(args.path), old_text=args.old, new_text=args.new, replace_all=args.all),
            args.json,
        )
        return 0
    if args.cmd == "rm":
        rm_kw: dict = {"paths": [rpath(p) for p in args.paths], "recursive": args.recursive}
        if args.timeout is not None:
            rm_kw["timeout"] = args.timeout
        _emit(call_board("rm", _rpc_timeout=args.timeout, **rm_kw), args.json)
        return 0
    if args.cmd == "mkdir":
        targets = [rpath(p) for p in args.paths]
        if args.workspace:
            call_board("ws_create", ws_id=args.workspace)
        _emit(call_board("mkdir", paths=targets, mode=int(args.mode, 8)), args.json)
        return 0
    if args.cmd == "mv":
        _emit(call_board("mv", src=rpath(args.src), dst=rpath(args.dst)), args.json)
        return 0
    if args.cmd == "chmod":
        _emit(call_board("chmod", path=rpath(args.path), mode=int(args.mode, 8)), args.json)
        return 0
    if args.cmd == "exec":
        argv, cwd, exec_stack = _prepare_proc_args()
        exec_kw: dict = {
            "argv": argv,
            "cwd": cwd,
            "env": args.env,
            "stdin_data": b"",
            "timeout_ms": args.timeout,
            "grep": args.grep,
            "ignore_case": args.ignore_case,
            "head_lines": args.head,
            "tail_lines": args.tail,
            "max_bytes": args.max_bytes,
        }
        if exec_stack > 0:
            exec_kw["stack_size"] = exec_stack
        res = call_board("exec_cmd", **exec_kw)
        _emit_cmd_output(res, args.json)
        if not args.json and res.get("vproc_sigkill_ambiguous") and res.get("go_elf") and res.get("warning"):
            if res["stderr"] and not res["stderr"].endswith("\n"):
                sys.stderr.write("\n")
            sys.stderr.write(f"[sydb warning] {res['warning']}\n")
        if _target_has_json_flag(argv) and (args.json or res["exit_code"] != 0):
            if not args.json and res["stderr"] and not res["stderr"].endswith("\n"):
                sys.stderr.write("\n")
            sys.stderr.write(
                "[sydb hint] '--json' appeared after '--' or the target command and was passed to the target process, "
                "not sydb; place '--json' before 'exec'/'--' for sydb JSON output.\n"
            )
        return res["exit_code"] if 0 <= res["exit_code"] < 256 else 1
    if args.cmd == "shell":
        res = call_board(
            "shell_cmd",
            cmd=args.shell_cmd,
            timeout_ms=args.timeout,
            grep=args.grep,
            ignore_case=args.ignore_case,
            head_lines=args.head,
            tail_lines=args.tail,
            max_bytes=args.max_bytes,
        )
        _emit_cmd_output(res, args.json)
        return 0 if res["exit_code"] == 0 else 1
    if args.cmd == "proc":
        if args.proc_cmd == "spawn":
            argv, cwd, spawn_stack = _prepare_proc_args()
            log_path = rpath(args.log) if args.log else ""
            spawn_kw: dict = {
                "argv": argv,
                "cwd": cwd,
                "env": args.env,
                "log_path": log_path,
            }
            if spawn_stack > 0:
                spawn_kw["stack_size"] = spawn_stack
            if _target_has_json_flag(argv):
                sys.stderr.write(
                    "[sydb warning] '--json' appeared after '--' or the target command and is passed to the target process, "
                    "not sydb; place '--json' before 'proc'/'--' for sydb JSON output.\n"
                )
            _emit(call_board("proc_spawn", **spawn_kw), args.json)
            return 0
        if args.proc_cmd == "status":
            _emit(call_board("proc_status", pid=args.pid), args.json)
            return 0
        if args.proc_cmd == "kill":
            _emit(call_board("proc_kill", **_build_kill_kwargs(args)), args.json)
            return 0
    if args.cmd == "kprobe":
        if args.kp_cmd == "load":
            with BoardClient(args.board, args.port, args.token, arch=args.arch) as cli:
                _emit(cli.kprobe_load(args.ko or None), args.json)
                return 0
        if args.kp_cmd == "unload":
            _emit(call_board("kprobe_unload", module_name=args.module), args.json)
            return 0
        if args.kp_cmd == "summary":
            _emit(call_board("kprobe_summary"), args.json)
            return 0
        if args.kp_cmd == "threads":
            _emit(
                call_board(
                    "kprobe_threads",
                    pid=args.pid,
                    blocked_only=args.blocked,
                    include_stack=not args.no_stack,
                    top=args.top,
                ),
                args.json,
            )
            return 0
        if args.kp_cmd == "sym":
            addr_val = int(args.addr, 0) if args.addr else None
            _emit(call_board("kprobe_sym", name=args.name, addr=addr_val), args.json)
            return 0
        if args.kp_cmd == "log":
            res = call_board("kprobe_log", since_seq=args.since, max_bytes=args.max_bytes)
            _emit(res if args.json else res["text"], args.json)
            return 0
        if args.kp_cmd == "cpus":
            _emit(call_board("kprobe_cpus"), args.json)
            return 0
        if args.kp_cmd == "diff":
            with BoardClient(args.board, args.port, args.token, arch=args.arch) as cli:
                _emit(kprobe_diff(cli, interval=args.interval, top=args.top), args.json)
                return 0

    with BoardClient(args.board, args.port, args.token, arch=args.arch) as cli:
        if args.cmd == "snapshot":
            res = collect_snapshot(
                cli,
                args.out,
                pids=args.pid,
                logs=[rpath(p) for p in args.log],
                with_kprobe=args.with_kprobe,
            )
            _emit(res, args.json)
            return 0
        if args.cmd == "put":
            target = rpath(args.remote)
            if args.workspace:
                cli.ws_create(args.workspace)
            mode = int(args.mode, 8) if args.mode else None
            _emit(cli.put_file(args.local, target, mode, want_sha256=args.verify, timeout=args.timeout), args.json)
            return 0
        if args.cmd == "get":
            _emit(cli.get_file(rpath(args.remote), args.local, args.offset, args.length, args.verify, timeout=args.timeout), args.json)
            return 0
        if args.cmd == "sync":
            target = rpath(args.remote_dir)
            if args.workspace:
                cli.ws_create(args.workspace)
            _emit(cli.sync_dir(args.local_dir, target, delete=args.delete, timeout=args.timeout, batch_files=args.batch_files), args.json)
            return 0
        if args.cmd == "gdb":
            if args.gdb_cmd in ("inspect", "bt"):
                is_inspect = args.gdb_cmd == "inspect"
                res = gdb_inspect(
                    cli,
                    args.elf,
                    pid=args.pid,
                    remote_exec=args.remote_exec,
                    port=args.gdb_port,
                    breakpoint=args.bp if is_inspect else "",
                    expressions=args.eval if is_inspect else [],
                    sysroot=args.sysroot,
                    all_threads=args.all_threads,
                    max_frames=args.max_frames,
                )
                _emit(res, True)
                return 0

    return 0


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    args = parser.parse_args(_hoist_global_opts(raw_argv))
    try:
        return _dispatch(args)
    except SydbError as exc:
        if args.json:
            print(json.dumps({"ok": False, "code": exc.code, "error": exc.message}, ensure_ascii=False), file=sys.stderr)
        else:
            print(f"sydb error {exc.code}: {exc.message}", file=sys.stderr)
        return 1
    except (TimeoutError, OSError, RuntimeError, ValueError, *ftplib.all_errors, ProtocolError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())

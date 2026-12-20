#!/usr/bin/env python3
import argparse
import base64
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from sydb_lib.bootstrap import DEFAULT_PORT, ensure_boardd
from sydb_lib.client import BoardClient
from sydb_lib.daemon import daemon_call, daemon_running, serve_forever
from sydb_lib.gdb_mi import DEFAULT_SYSROOT, gdb_inspect
from sydb_lib.protocol import SydbError
from sydb_lib.serial_proxy import SerialHub


def _emit(data, as_json: bool) -> None:
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    if isinstance(data, str):
        if data:
            sys.stdout.write(data if data.endswith("\n") else data + "\n")
    else:
        print(json.dumps(data, ensure_ascii=False, indent=2))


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


def main() -> int:
    parser = argparse.ArgumentParser(prog="sydb")
    parser.add_argument("--board", default=os.environ.get("SYDB_BOARD", ""))
    parser.add_argument("--port", type=int, default=int(os.environ.get("SYDB_PORT", DEFAULT_PORT)))
    parser.add_argument("--token", default=os.environ.get("SYDB_TOKEN", ""))
    parser.add_argument("--arch", default=os.environ.get("SYDB_ARCH", ""))
    parser.add_argument("--direct", action="store_true")
    parser.add_argument("--json", action="store_true")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("ping")
    p_bs = sub.add_parser("bootstrap")
    p_bs.add_argument("--force", action="store_true")
    sub.add_parser("shutdown")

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
    p_read.add_argument("--tail", type=int)
    p_read.add_argument("--max-bytes", type=int, default=262144)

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

    p_mkdir = sub.add_parser("mkdir")
    p_mkdir.add_argument("path")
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

    p_get = sub.add_parser("get")
    p_get.add_argument("remote")
    p_get.add_argument("local")
    p_get.add_argument("--offset", type=int, default=0)
    p_get.add_argument("--len", type=int, dest="length")
    p_get.add_argument("--verify", action="store_true")

    p_sync = sub.add_parser("sync")
    p_sync.add_argument("local_dir")
    p_sync.add_argument("remote_dir")
    p_sync.add_argument("--delete", action="store_true")

    p_exec = sub.add_parser("exec")
    p_exec.add_argument("--cwd", default="")
    p_exec.add_argument("--env", action="append", default=[])
    p_exec.add_argument("--timeout", type=int, default=30000)
    p_exec.add_argument("--grep", default="")
    p_exec.add_argument("-i", "--ignore-case", action="store_true")
    p_exec.add_argument("--head", type=int, default=0)
    p_exec.add_argument("--tail", type=int, default=0)
    p_exec.add_argument("--max-bytes", type=int, default=262144)
    p_exec.add_argument("argv", nargs=argparse.REMAINDER)

    p_sh = sub.add_parser("shell")
    p_sh.add_argument("shell_cmd")
    p_sh.add_argument("--timeout", type=int, default=5000)
    p_sh.add_argument("--grep", default="")
    p_sh.add_argument("-i", "--ignore-case", action="store_true")
    p_sh.add_argument("--head", type=int, default=0)
    p_sh.add_argument("--tail", type=int, default=0)
    p_sh.add_argument("--max-bytes", type=int, default=262144)

    p_proc = sub.add_parser("proc")
    psub = p_proc.add_subparsers(dest="proc_cmd", required=True)
    p_pspawn = psub.add_parser("spawn")
    p_pspawn.add_argument("--cwd", default="")
    p_pspawn.add_argument("--env", action="append", default=[])
    p_pspawn.add_argument("--log", default="")
    p_pspawn.add_argument("argv", nargs=argparse.REMAINDER)
    p_pstat = psub.add_parser("status")
    p_pstat.add_argument("--pid", type=int)
    p_pkill = psub.add_parser("kill")
    p_pkill.add_argument("pid", type=int)
    p_pkill.add_argument("--signal", type=int, default=15)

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

    p_gdb = sub.add_parser("gdb")
    gsub = p_gdb.add_subparsers(dest="gdb_cmd", required=True)
    p_ginsp = gsub.add_parser("inspect")
    p_ginsp.add_argument("--elf", required=True)
    p_ginsp.add_argument("--pid", type=int)
    p_ginsp.add_argument("--exec", dest="remote_exec", default="")
    p_ginsp.add_argument("--port", dest="gdb_port", type=int, default=23456)
    p_ginsp.add_argument("--break", dest="bp", default="")
    p_ginsp.add_argument("--eval", action="append", default=[])
    p_ginsp.add_argument("--sysroot", default="")
    p_gbt = gsub.add_parser("bt")
    p_gbt.add_argument("--elf", required=True)
    p_gbt.add_argument("--pid", type=int)
    p_gbt.add_argument("--exec", dest="remote_exec", default="")
    p_gbt.add_argument("--port", dest="gdb_port", type=int, default=23456)
    p_gbt.add_argument("--sysroot", default="")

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

    p_dm = sub.add_parser("daemon")
    dsub = p_dm.add_subparsers(dest="dm_cmd", required=True)
    dsub.add_parser("start")
    dsub.add_parser("stop")
    dsub.add_parser("status")
    dsub.add_parser("_serve")

    args = parser.parse_args()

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
                _emit(daemon_call({"action": "stop"}), args.json)
            else:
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
            if daemon_running():
                r = daemon_call({"action": "serial_tail", "target": args.target, "lines": args.lines, "clean": not args.raw})
                if not r.get("ok"):
                    _emit(r, args.json)
                    return 1
                _emit(r if args.json else r["data"], args.json)
                return 0
            host, port_s = args.target.rsplit(":", 1)
            hub = SerialHub(host, int(port_s))
            hub.start()
            try:
                _emit(hub.tail(args.lines, clean=not args.raw), args.json)
            finally:
                hub.stop()
            return 0
        if args.ser_cmd == "send":
            if daemon_running():
                r = daemon_call({
                    "action": "serial_send",
                    "target": args.target,
                    "cmd": args.text,
                    "wait": args.wait,
                    "timeout": args.timeout,
                    "clean": not args.raw,
                })
                if not r.get("ok"):
                    _emit(r, args.json)
                    return 1
                _emit(r if args.json else r["data"], args.json)
                return 0
            host, port_s = args.target.rsplit(":", 1)
            hub = SerialHub(host, int(port_s))
            hub.start()
            try:
                out = hub.send(args.text, args.wait, args.timeout, clean=not args.raw)
                _emit({"ok": True, "data": out} if args.json else out, args.json)
            finally:
                hub.stop()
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
            return 0

    if not args.board:
        print("error: --board <ip> or SYDB_BOARD is required", file=sys.stderr)
        return 2

    if args.cmd == "bootstrap":
        res = ensure_boardd(args.board, args.port, args.token, force=args.force, arch=args.arch)
        _emit(res, args.json)
        return 0

    use_daemon = (not args.direct) and daemon_running() and args.cmd not in ("put", "get", "sync", "gdb")

    def call_board(method: str, **kwargs):
        if use_daemon:
            rpc_kw = dict(kwargs)
            if method == "write_file" and isinstance(rpc_kw.get("data"), (bytes, bytearray)):
                rpc_kw["data_b64"] = base64.b64encode(bytes(rpc_kw.pop("data"))).decode("ascii")
            if method == "exec_cmd" and isinstance(rpc_kw.get("stdin_data"), (bytes, bytearray)):
                rpc_kw["stdin_b64"] = base64.b64encode(bytes(rpc_kw.pop("stdin_data"))).decode("ascii")
            r = daemon_call(
                {
                    "action": "board_call",
                    "host": args.board,
                    "port": args.port,
                    "token": args.token,
                    "arch": args.arch,
                    "method": method,
                    "kwargs": rpc_kw,
                },
                timeout=max(10.0, float(kwargs.get("timeout_ms", 10000)) / 1000.0 + 5.0),
            )
            if not r.get("ok"):
                if "code" in r:
                    raise SydbError(r["code"], r.get("error", "error"))
                raise RuntimeError(r.get("error", "daemon call failed"))
            data = r["data"]
            if method == "read_file" and isinstance(data, dict) and "data_b64" in data:
                data = dict(data)
                data["data"] = base64.b64decode(data.pop("data_b64"))
            return data
        with BoardClient(args.board, args.port, args.token, arch=args.arch) as cli:
            return getattr(cli, method)(**kwargs)

    if args.cmd == "ping":
        _emit(call_board("ping"), args.json)
        return 0
    if args.cmd == "shutdown":
        _emit(call_board("shutdown"), args.json)
        return 0
    if args.cmd == "stat":
        _emit(call_board("stat", paths=args.paths, want_crc32=args.crc32, want_sha256=args.sha256), args.json)
        return 0
    if args.cmd == "ls":
        _emit(call_board("list_dir", path=args.path, max_depth=args.depth, glob=args.glob), args.json)
        return 0
    if args.cmd == "read":
        res = call_board(
            "read_file",
            path=args.path,
            offset=args.offset,
            length=args.length,
            start_line=args.start_line,
            end_line=args.end_line,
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
            path=args.path,
            pattern=args.pattern,
            ignore_case=args.ignore_case,
            context=args.context,
            max_matches=args.max_matches,
            file_glob=args.glob,
        )
        _emit(res if args.json else res["output"], args.json)
        return 0
    if args.cmd == "write":
        data = Path(args.from_file).read_bytes() if args.from_file else args.data.encode("utf-8")
        mode = int(args.mode, 8) if args.mode else None
        _emit(
            call_board("write_file", path=args.path, data=data, mode=mode, atomic=not args.no_atomic, append=args.append),
            args.json,
        )
        return 0
    if args.cmd == "patch":
        _emit(
            call_board("patch_file", path=args.path, old_text=args.old, new_text=args.new, replace_all=args.all),
            args.json,
        )
        return 0
    if args.cmd == "rm":
        _emit(call_board("rm", paths=args.paths, recursive=args.recursive), args.json)
        return 0
    if args.cmd == "mkdir":
        _emit(call_board("mkdir", path=args.path, mode=int(args.mode, 8)), args.json)
        return 0
    if args.cmd == "mv":
        _emit(call_board("mv", src=args.src, dst=args.dst), args.json)
        return 0
    if args.cmd == "chmod":
        _emit(call_board("chmod", path=args.path, mode=int(args.mode, 8)), args.json)
        return 0
    if args.cmd == "exec":
        argv = list(args.argv)
        if argv and argv[0] == "--":
            argv = argv[1:]
        res = call_board(
            "exec_cmd",
            argv=argv,
            cwd=args.cwd,
            env=args.env,
            stdin_data=b"",
            timeout_ms=args.timeout,
            grep=args.grep,
            ignore_case=args.ignore_case,
            head_lines=args.head,
            tail_lines=args.tail,
            max_bytes=args.max_bytes,
        )
        if args.json:
            _emit(res, True)
        else:
            if res["stdout"]:
                sys.stdout.write(res["stdout"])
            if res["stderr"]:
                sys.stderr.write(res["stderr"])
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
        if args.json:
            _emit(res, True)
        else:
            if res["stdout"]:
                sys.stdout.write(res["stdout"])
            if res["stderr"]:
                sys.stderr.write(res["stderr"])
        return 0 if res["exit_code"] == 0 else 1
    if args.cmd == "proc":
        if args.proc_cmd == "spawn":
            argv = list(args.argv)
            if argv and argv[0] == "--":
                argv = argv[1:]
            _emit(call_board("proc_spawn", argv=argv, cwd=args.cwd, env=args.env, log_path=args.log), args.json)
            return 0
        if args.proc_cmd == "status":
            _emit(call_board("proc_status", pid=args.pid), args.json)
            return 0
        if args.proc_cmd == "kill":
            _emit(call_board("proc_kill", pid=args.pid, sig=args.signal), args.json)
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

    with BoardClient(args.board, args.port, args.token, arch=args.arch) as cli:
        if args.cmd == "put":
            mode = int(args.mode, 8) if args.mode else None
            _emit(cli.put_file(args.local, args.remote, mode, want_sha256=args.verify), args.json)
            return 0
        if args.cmd == "get":
            _emit(cli.get_file(args.remote, args.local, args.offset, args.length, args.verify), args.json)
            return 0
        if args.cmd == "sync":
            _emit(cli.sync_dir(args.local_dir, args.remote_dir, delete=args.delete), args.json)
            return 0
        if args.cmd == "gdb":
            if args.gdb_cmd == "inspect":
                res = gdb_inspect(
                    cli,
                    args.elf,
                    pid=args.pid,
                    remote_exec=args.remote_exec,
                    port=args.gdb_port,
                    breakpoint=args.bp,
                    expressions=args.eval,
                    sysroot=args.sysroot,
                )
                _emit(res, True)
                return 0
            if args.gdb_cmd == "bt":
                res = gdb_inspect(
                    cli,
                    args.elf,
                    pid=args.pid,
                    remote_exec=args.remote_exec,
                    port=args.gdb_port,
                    breakpoint="",
                    expressions=[],
                    sysroot=args.sysroot,
                )
                _emit(res, True)
                return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

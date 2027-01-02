import ftplib
import io
import json
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

SKILL_DIR = Path(__file__).resolve().parents[2] / "skills" / "sylixos"
sys.path.insert(0, str(SKILL_DIR / "scripts"))

import sydb as sydb_cli
from sydb_lib import bootstrap, client as client_mod, daemon, observe, protocol as proto
from sydb_lib.serial_proxy import SerialHub, TelnetFilter


class TestSydbSkill(unittest.TestCase):
    def test_bundled_boardd_path(self):
        with mock.patch.dict("os.environ", {}, clear=True):
            for arch in ("arm64", "x86_64"):
                p = bootstrap.repo_default_boardd(arch)
                kp = bootstrap.repo_default_kprobe(arch)
                self.assertEqual(p.resolve(), (SKILL_DIR / "bin" / f"boardd-{arch}").resolve())
                self.assertTrue(p.is_file())
                self.assertEqual(kp.resolve(), (SKILL_DIR / "bin" / f"board_probe-{arch}.ko").resolve())
                self.assertTrue(kp.is_file())

    def test_parse_cpuinfo_arch(self):
        self.assertEqual(bootstrap.parse_cpuinfo_arch("CPU Family : ARM64(R) 64-Bits\n"), "arm64")
        self.assertEqual(bootstrap.parse_cpuinfo_arch("CPU Family : x86-64(R) 64-Bits\n"), "x86_64")

    def test_frame_roundtrip(self):
        a, b = socket.socketpair()
        try:
            payload = proto.tlv_str(proto.TAG_PATH, "/tmp/x") + proto.tlv_u32(proto.TAG_PID, 123)
            t = threading.Thread(target=proto.send_frame, args=(a, proto.OP_PING, 7, payload))
            t.start()
            op, flags, seq, got = proto.recv_frame(b)
            t.join(timeout=2.0)
            self.assertEqual((op, flags, seq), (proto.OP_PING, 0, 7))
            items = proto.decode_tlv(got)
            self.assertEqual(proto.tlv_get_str(items, proto.TAG_PATH), "/tmp/x")
            self.assertEqual(proto.tlv_get_u32(items, proto.TAG_PID), 123)
        finally:
            a.close()
            b.close()

    def test_telnet_filter_reset(self):
        flt = TelnetFilter()
        self.assertEqual(flt.feed(bytes([255, 251])), b"")
        flt.reset()
        self.assertEqual(flt.feed(b"ok"), b"ok")

    def test_serial_hub_iac_only_timeout(self):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(2)
        port = srv.getsockname()[1]
        stop = threading.Event()
        conns = []

        def serve():
            srv.settimeout(0.1)
            while not stop.is_set():
                try:
                    c, _ = srv.accept()
                except TimeoutError:
                    continue
                except OSError:
                    break
                conns.append(c)
                c.settimeout(0.1)
                c.sendall(bytes([255, 251, 1, 255, 251, 3]))
                while not stop.is_set():
                    try:
                        if not c.recv(128):
                            break
                    except TimeoutError:
                        continue
                    except OSError:
                        break

        t = threading.Thread(target=serve, daemon=True)
        t.start()
        hub = SerialHub("127.0.0.1", port, reconnect_delay=0.1)
        try:
            hub.start(timeout=2.0)
            with self.assertRaisesRegex(TimeoutError, "only telnet IAC negotiation"):
                hub.send("ps", wait_for="#", timeout=0.15)
        finally:
            hub.stop()
            stop.set()
            for c in conns:
                try:
                    c.close()
                except OSError:
                    pass
            srv.close()
            t.join(timeout=2.0)

    def test_cli_help(self):
        r = subprocess.run(
            [sys.executable, str(SKILL_DIR / "scripts" / "sydb.py"), "--help"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("sync", r.stdout)
        self.assertIn("mem", r.stdout)
        self.assertIn("gdb", r.stdout)
        self.assertIn("kprobe", r.stdout)
        ru = subprocess.run(
            [sys.executable, str(SKILL_DIR / "scripts" / "sydb.py"), "kprobe", "unload", "--help"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(ru.returncode, 0, ru.stderr)
        self.assertIn("--module", ru.stdout)

    def test_sys_mem_degrades_gracefully_on_event_full(self):
        class FakeCli:
            def mem_info(self):
                return {
                    "page_size": 65536,
                    "phys": {"total": 4096, "used": 1024, "free": 3072},
                    "kern": {"total": 2048, "used": 512, "free": 1536},
                    "elapsed_us": 10,
                }

            def read_file(self, path: str, max_bytes: int = 65536):
                raise proto.SydbError(1503, "Event full")

        res = observe.sys_mem(FakeCli())
        self.assertEqual(res["phys"]["free"], 3072)
        self.assertEqual(res["objects"], {})
        self.assertIn("Event full", res["objects_error"])

    def test_cli_stat_returns_object_envelope(self):
        out = io.StringIO()
        entries = [
            {"path": "/tmp", "exists": True, "is_dir": True, "mode": "0o755", "size": 0, "mtime": 1},
        ]
        with (
            mock.patch.object(sydb_cli, "daemon_running", return_value=False),
            mock.patch.object(sydb_cli.BoardClient, "connect"),
            mock.patch.object(sydb_cli.BoardClient, "close"),
            mock.patch.object(sydb_cli.BoardClient, "stat", return_value=entries),
            redirect_stdout(out),
        ):
            rc = sydb_cli.main(["--board", "192.168.5.102", "--json", "stat", "/tmp"])
        self.assertEqual(rc, 0)
        parsed = json.loads(out.getvalue())
        self.assertEqual(parsed, {"count": 1, "entries": entries})

    def test_cli_kill_supports_symbolic_and_numeric_signals(self):
        p = sydb_cli.build_parser()
        self.assertEqual(p.parse_args(["--board", "192.168.5.102", "kill", "42", "--signal", "KILL"]).signal, 9)
        self.assertEqual(p.parse_args(["--board", "192.168.5.102", "kill", "42", "--signal", "SIGTERM"]).signal, 15)
        self.assertEqual(p.parse_args(["--board", "192.168.5.102", "kill", "42", "--signal", "usr1"]).signal, 30)
        self.assertEqual(p.parse_args(["--board", "192.168.5.102", "proc", "kill", "42", "--signal", "SIGUSR2"]).signal, 31)
        self.assertEqual(p.parse_args(["--board", "192.168.5.102", "kill", "42", "--signal", "9"]).signal, 9)
        with mock.patch("sys.stderr"):
            with self.assertRaises(SystemExit) as ctx:
                p.parse_args(["--board", "192.168.5.102", "kill", "42", "--signal", "NOPE"])
            self.assertEqual(ctx.exception.code, 2)

    def test_stale_boardd_matching_filters_other_paths_and_zombies(self):
        ps_out = "\n".join([
            "      NAME            FATHER      STAT  PID   GRP    MEMORY    UID   GID   USER",
            "---------------- ---------------- ---- ----- ----- ---------- ----- ----- ------",
            "kernel           <orphan>         R        0     0       0KB     0     0 root",
            "boardd           <orphan>         R      331   331     896KB     0     0 root",
            "boardd           <orphan>         Z      332   332       0KB     0     0 root",
            "boardd           <orphan>         R      410   410     512KB     0     0 root",
            "boardd           <orphan>         R      500   500     896KB     0     0 root",
        ])
        rows = bootstrap.parse_tshell_ps(ps_out)
        cmdlines = {
            331: "/tmp/.sydb/boardd --port 23987 --token old",
            332: "/tmp/.sydb/boardd --port 23987 --token z",
            410: "/apps/other/boardd --port 23987",
            500: "/tmp/.sydb/boardd --port 23987 --token cur",
        }
        self.assertEqual(bootstrap.find_stale_boardd_pids(rows, cmdlines, exclude_pids={500}), [331])

    def test_reboot_and_wait_handles_ftp_all_errors_without_type_error(self):
        attempts = {"n": 0}

        def fake_ensure(*args, **kwargs):
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise ftplib.error_temp("421 temporary failure")
            if attempts["n"] == 2:
                raise EOFError("eof")
            return {"info": {"pid": 77, "arch": "x86_64"}, "arch": "x86_64", "port": 23987, "token": "t", "bootstrapped": True}

        with (
            mock.patch.object(bootstrap, "load_board_state", return_value={"pid": 10, "port": 23987, "token": "t", "arch": "x86_64"}),
            mock.patch.object(bootstrap, "probe_boardd", return_value={"pid": 10, "arch": "x86_64"}),
            mock.patch.object(bootstrap, "_send_with_auth"),
            mock.patch.object(bootstrap, "_tcp_port_open", side_effect=lambda h, p, timeout=0.5: p == 23),
            mock.patch.object(bootstrap, "clear_board_state"),
            mock.patch.object(bootstrap, "ensure_boardd", side_effect=fake_ensure),
            mock.patch.object(bootstrap.time, "sleep"),
        ):
            res = bootstrap.reboot_and_wait("10.0.0.1", port=23987, wait_ready=10.0)
        self.assertEqual(attempts["n"], 3)
        self.assertEqual(res["new_pid"], 77)

    def test_reboot_same_pid_instance_id_and_legacy_fallback(self):
        old_id = "a" * 32
        new_id = "b" * 32
        with (
            mock.patch.object(bootstrap, "load_board_state", return_value={"token": "t1", "port": 23987, "arch": "arm64"}),
            mock.patch.object(bootstrap, "save_board_state"),
            mock.patch.object(bootstrap, "probe_boardd", return_value={"pid": 4, "arch": "arm64", "instance_id": old_id}),
            mock.patch.object(bootstrap, "_boardd_shell_best_effort"),
            mock.patch.object(bootstrap, "_tcp_port_open", side_effect=[False, True]),
            mock.patch.object(
                bootstrap,
                "ensure_boardd",
                return_value={
                    "host": "10.0.0.1",
                    "port": 23987,
                    "token": "t1",
                    "arch": "arm64",
                    "bootstrapped": False,
                    "info": {"pid": 4, "arch": "arm64", "instance_id": new_id},
                },
            ),
            mock.patch.object(bootstrap.time, "sleep"),
        ):
            res = bootstrap.reboot_and_wait("10.0.0.1", wait_ready=20.0)
        self.assertTrue(res["ok"])
        self.assertEqual(res["old_pid"], 4)
        self.assertEqual(res["new_pid"], 4)
        self.assertEqual(res["old_instance_id"], old_id)
        self.assertEqual(res["new_instance_id"], new_id)

        ensure_results = iter([
            {"host": "10.0.0.1", "port": 23987, "token": "t1", "arch": "arm64", "bootstrapped": False, "info": {"pid": 4, "arch": "arm64"}},
            {"host": "10.0.0.1", "port": 23987, "token": "t2", "arch": "arm64", "bootstrapped": True, "info": {"pid": 4, "arch": "arm64"}},
        ])
        with (
            mock.patch.object(bootstrap, "load_board_state", return_value={"token": "t1", "port": 23987, "arch": "arm64"}),
            mock.patch.object(bootstrap, "probe_boardd", return_value={"pid": 4, "arch": "arm64"}),
            mock.patch.object(bootstrap, "_boardd_shell_best_effort"),
            mock.patch.object(bootstrap, "_tcp_port_open", side_effect=[False, True, True]),
            mock.patch.object(bootstrap, "ensure_boardd", side_effect=lambda *a, **kw: next(ensure_results)),
            mock.patch.object(bootstrap.time, "sleep"),
        ):
            res_legacy = bootstrap.reboot_and_wait("10.0.0.1", wait_ready=20.0)
        self.assertTrue(res_legacy["ok"])
        self.assertEqual(res_legacy["old_pid"], 4)
        self.assertEqual(res_legacy["new_pid"], 4)
        self.assertEqual(res_legacy["old_instance_id"], "")
        self.assertEqual(res_legacy["new_instance_id"], "")

    def test_sync_dir_cold_fast_path_and_cli_timeout_options(self):
        cli = client_mod.BoardClient("127.0.0.1", 23987, timeout=30.0)
        sent_batches = []
        cli.stat = mock.MagicMock(return_value=[{"path": "/tmp/r", "exists": False}])
        cli._call = mock.MagicMock(side_effect=AssertionError("OP_SYNC_CHECK should be skipped"))

        def fake_send_batch(remote_dir, batch):
            sent_batches.append(len(batch))
            return len(batch), 100, 10

        cli._send_bundle_batch = fake_send_batch
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for i in range(5):
                (root / f"f{i}.txt").write_text("x", encoding="utf-8")
            res = cli.sync_dir(root, "/tmp/r", timeout=180.0, batch_files=2)
        self.assertEqual(res["uploaded"], 5)
        self.assertEqual(res["batches"], 3)
        self.assertEqual(sent_batches, [2, 2, 1])

        p = sydb_cli.build_parser()
        a_sync = p.parse_args(["--board", "10.0.0.1", "sync", "./a", "/tmp/b", "--timeout", "300", "--batch-files", "64"])
        self.assertEqual(a_sync.timeout, 300.0)
        self.assertEqual(a_sync.batch_files, 64)
        a_read = p.parse_args(["--board", "10.0.0.1", "read", "/tmp/log", "--timeout", "45", "--retries", "2"])
        self.assertEqual(a_read.timeout, 45.0)
        self.assertEqual(a_read.retries, 2)
        a_rm = p.parse_args(["--board", "10.0.0.1", "rm", "-r", "/tmp/d", "--timeout", "180"])
        self.assertEqual(a_rm.timeout, 180.0)

    def test_daemon_call_eof_error_and_stop_force_guard(self):
        with tempfile.TemporaryDirectory() as td:
            sock_path = Path(td) / "hostd.sock"
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(str(sock_path))
            srv.listen(1)

            def serve_eof():
                c, _ = srv.accept()
                try:
                    c.recv(4096)
                finally:
                    c.close()
                    srv.close()

            t = threading.Thread(target=serve_eof, daemon=True)
            t.start()
            with mock.patch.object(daemon, "SOCK_PATH", sock_path):
                with self.assertRaises(ConnectionError) as ctx:
                    daemon.daemon_call({"action": "status"}, timeout=2.0)
            t.join(timeout=2.0)
            self.assertIn("closed connection before responding", str(ctx.exception))
            self.assertNotIn("Expecting value", str(ctx.exception))

        p = sydb_cli.build_parser()
        self.assertFalse(p.parse_args(["daemon", "stop"]).force)
        self.assertTrue(p.parse_args(["daemon", "stop", "--force"]).force)

        st = daemon._State()
        rpc = daemon._ActiveRpc(1, "board_call", host="10.0.0.1", method="exec_cmd")
        st.active_rpcs[1] = rpc
        busy_resp = daemon._handle_rpc(st, {"action": "stop"})
        self.assertFalse(busy_resp["ok"])
        self.assertTrue(busy_resp["busy"])
        self.assertEqual(busy_resp["active_rpcs"], 1)
        self.assertFalse(st.stop_event.is_set())

        out = io.StringIO()
        with (
            mock.patch.object(sydb_cli, "daemon_running", return_value=True),
            mock.patch.object(sydb_cli, "daemon_call", return_value=busy_resp),
            redirect_stdout(out),
        ):
            rc = sydb_cli.main(["--json", "daemon", "stop"])
        self.assertEqual(rc, 1)
        self.assertTrue(json.loads(out.getvalue())["busy"])

        forced_resp = daemon._handle_rpc(st, {"action": "stop", "force": True})
        self.assertTrue(forced_resp["ok"])
        self.assertTrue(forced_resp["forced"])
        self.assertEqual(forced_resp["aborted_rpcs"], 1)
        self.assertTrue(st.stop_event.is_set())
        self.assertTrue(rpc.cancel_event.is_set())

    def test_ensure_boardd_keeps_telnet_open_and_reuses_dual_ip_alias(self):
        from contextlib import contextmanager

        state = {"telnet_open": False, "seen": [], "cmds": []}
        probes = {"n": 0}

        @contextmanager
        def fake_session(host, user, password, timeout=8.0):
            state["telnet_open"] = True
            def run_cmd(cmd, wait=4.0):
                state["cmds"].append(cmd)
                return "[root@sylixos:/root]# "
            try:
                yield run_cmd
            finally:
                state["telnet_open"] = False

        def fake_probe(host, port, token="", timeout=1.0):
            probes["n"] += 1
            if probes["n"] == 1:
                return None
            state["seen"].append(state["telnet_open"])
            return {"version": 1, "arch": "arm64", "pid": 55, "caps": 0}

        with tempfile.TemporaryDirectory() as td:
            fake_bin = Path(td) / "boardd-arm64"
            fake_bin.write_bytes(b"bin")
            with (
                mock.patch.object(bootstrap, "STATE_DIR", Path(td)),
                mock.patch.object(bootstrap, "probe_boardd", side_effect=fake_probe),
                mock.patch.object(bootstrap, "_ftp_upload"),
                mock.patch.object(bootstrap, "_telnet_session", side_effect=fake_session),
                mock.patch.object(bootstrap.time, "sleep"),
            ):
                res = bootstrap.ensure_boardd("127.0.0.1", port=23987, token="tok1", boardd_bin=fake_bin, arch="arm64")
        self.assertTrue(res["bootstrapped"])
        self.assertEqual(state["seen"], [True])
        self.assertFalse(state["telnet_open"])
        self.assertTrue(any("0</dev/null 1>/dev/null 2>/dev/null &" in c for c in state["cmds"]))

        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("0.0.0.0", 0))
        srv.listen(4)
        port = srv.getsockname()[1]
        stop = threading.Event()
        conns = []

        def handle(conn):
            authed = False
            conn.settimeout(0.2)
            try:
                while not stop.is_set():
                    try:
                        op, _, seq, payload = proto.recv_frame(conn)
                    except TimeoutError:
                        continue
                    except (OSError, ConnectionError):
                        break
                    items = proto.decode_tlv(payload)
                    if op == proto.OP_AUTH:
                        if proto.tlv_get_str(items, proto.TAG_TOKEN) == "tok-shared":
                            authed = True
                            proto.send_frame(conn, proto.OP_AUTH, seq, proto.tlv_i32(proto.TAG_STATUS, 0))
                        else:
                            proto.send_frame(
                                conn,
                                proto.OP_AUTH,
                                seq,
                                proto.tlv_i32(proto.TAG_STATUS, 13) + proto.tlv_str(proto.TAG_ERRMSG, "invalid token"),
                                flags=proto.FLAG_ERROR,
                            )
                    elif op == proto.OP_PING and authed:
                        resp = (
                            proto.tlv_i32(proto.TAG_STATUS, 0)
                            + proto.tlv_u32(proto.TAG_VERSION, 1)
                            + proto.tlv_str(proto.TAG_ARCH, "arm64")
                            + proto.tlv_u32(proto.TAG_PID, 321)
                            + proto.tlv_u32(proto.TAG_CAPS, 0)
                        )
                        proto.send_frame(conn, proto.OP_PING, seq, resp)
            finally:
                conn.close()

        def serve():
            srv.settimeout(0.1)
            while not stop.is_set():
                try:
                    c, _ = srv.accept()
                except TimeoutError:
                    continue
                except OSError:
                    break
                conns.append(c)
                threading.Thread(target=handle, args=(c,), daemon=True).start()

        th = threading.Thread(target=serve, daemon=True)
        th.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                fake_bin = Path(td) / "boardd-arm64"
                fake_bin.write_bytes(b"same")
                sha = bootstrap.local_boardd_sha256(fake_bin)
                with (
                    mock.patch.object(bootstrap, "STATE_DIR", Path(td)),
                    mock.patch.object(bootstrap, "_ftp_upload") as mock_ftp,
                    mock.patch.object(bootstrap, "_telnet_session") as mock_tn,
                ):
                    bootstrap.save_board_state(
                        "127.0.0.2",
                        {
                            "host": "127.0.0.2",
                            "port": port,
                            "token": "tok-shared",
                            "arch": "arm64",
                            "remote_bin": "/tmp/.sydb/boardd",
                            "bin_sha256": sha,
                        },
                    )
                    reused = bootstrap.ensure_boardd("127.0.0.1", port=port, boardd_bin=fake_bin, arch="arm64")
                    self.assertFalse(reused["bootstrapped"])
                    self.assertEqual(reused["reused_from"], "127.0.0.2")
                    self.assertEqual(reused["info"]["pid"], 321)
                    mock_ftp.assert_not_called()
                    mock_tn.assert_not_called()
                    bootstrap.clear_board_state("127.0.0.1")
                    self.assertFalse(bootstrap.state_path("127.0.0.1").exists())
                    self.assertFalse(bootstrap.state_path("127.0.0.2").exists())
        finally:
            stop.set()
            srv.close()
            for c in conns:
                try:
                    c.close()
                except OSError:
                    pass
            th.join(timeout=2.0)

    def test_exit_status_recovery_and_json_after_ddash_hint(self):
        cli = client_mod.BoardClient("127.0.0.1", 23987)
        rec = (
            proto.tlv_u32(proto.TAG_PID, 50)
            + proto.tlv_i32(proto.TAG_EXIT_CODE, 0)
            + proto.tlv_i32(proto.TAG_SIGNAL, 0)
            + proto.tlv_i32(proto.TAG_RAW_STATUS, 0x0900)
            + proto.tlv_u32(proto.TAG_EXIT_FLAGS, proto.EXIT_FLAG_RECOVERED | proto.EXIT_FLAG_GO_ELF)
        )
        cli._call = lambda op, p=b"", timeout=None: proto.decode_tlv(rec)
        er = cli.exec_cmd(["/tmp/goapp"])
        self.assertEqual((er["exit_code"], er["signal"], er["raw_status"]), (0, 0, 0x0900))
        self.assertTrue(er["exit_status_recovered"])
        self.assertTrue(er["go_elf"])

        ent_legacy = (
            proto.tlv_u32(proto.TAG_PID, 51)
            + proto.tlv_u8(proto.TAG_ALIVE, 0)
            + proto.tlv_i32(proto.TAG_EXIT_CODE, -1)
            + proto.tlv_i32(proto.TAG_SIGNAL, 9)
            + proto.tlv_i32(proto.TAG_RAW_STATUS, 0x0901)
            + proto.tlv_u32(proto.TAG_EXIT_FLAGS, proto.EXIT_FLAG_SIGKILL_AMBIGUOUS | proto.EXIT_FLAG_GO_ELF)
            + proto.tlv_str(proto.TAG_CMD, "/tmp/goapp")
        )
        cli._call = lambda op, p=b"", timeout=None: proto.decode_tlv(proto.tlv_raw(proto.TAG_ENTRY, ent_legacy))
        pr = cli.proc_status(51)[0]
        self.assertEqual((pr["exit_code"], pr["signal"]), (137, 9))
        self.assertTrue(pr["vproc_sigkill_ambiguous"])
        self.assertTrue(pr["go_elf"])

        out = io.StringIO()
        err = io.StringIO()
        with (
            mock.patch.object(sydb_cli, "daemon_running", return_value=True),
            mock.patch.object(sydb_cli, "daemon_call", return_value={"ok": True, "data": {"pid": 7}}),
            mock.patch("sys.stdout", out),
            mock.patch("sys.stderr", err),
        ):
            rc = sydb_cli.main(["--board", "1.2.3.4", "--json", "proc", "spawn", "--", "/tmp/vm", "--json"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out.getvalue()), {"pid": 7})
        self.assertIn("[sydb warning]", err.getvalue())

    def test_serial_ctrl_x_reset_and_reboot_serial(self):
        sent_payloads = []
        mode = {"kind": "ok"}
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(4)
        port = srv.getsockname()[1]
        stop = threading.Event()
        conns = []

        def handle(c):
            c.settimeout(0.1)
            if mode["kind"] == "iac":
                c.sendall(bytes([255, 251, 1, 255, 251, 3]))
            while not stop.is_set():
                try:
                    data = c.recv(256)
                    if not data:
                        break
                    sent_payloads.append(data)
                    if data == b"\x18":
                        if mode["kind"] == "ok":
                            c.sendall(b"kernel rebooting...\r\n")
                        elif mode["kind"] == "container":
                            c.sendall(b"Can not reboot in container!\r\n")
                        elif mode["kind"] == "wait_miss":
                            c.sendall(b"kernel rebooting...\r\n")
                except TimeoutError:
                    continue
                except OSError:
                    break

        def serve():
            srv.settimeout(0.1)
            while not stop.is_set():
                try:
                    c, _ = srv.accept()
                except TimeoutError:
                    continue
                except OSError:
                    break
                conns.append(c)
                threading.Thread(target=handle, args=(c,), daemon=True).start()

        th = threading.Thread(target=serve, daemon=True)
        th.start()
        try:
            hub = SerialHub("127.0.0.1", port, reconnect_delay=0.1)
            hub.start(timeout=2.0)
            try:
                out = hub.reset(timeout=1.5)
                self.assertEqual(b"".join(sent_payloads), b"\x18")
                self.assertEqual(out, "kernel rebooting...\n")
                self.assertEqual(hub.reset(timeout=0.0), "")
                mode["kind"] = "container"
                with self.assertRaisesRegex(RuntimeError, "Can not reboot in container!"):
                    hub.reset(timeout=1.5)
                mode["kind"] = "wait_miss"
                with self.assertRaisesRegex(TimeoutError, r"tail=.*kernel rebooting"):
                    hub.reset(wait_for="login:", timeout=0.2)
            finally:
                hub.stop()

            mode["kind"] = "iac"
            hub_iac = SerialHub("127.0.0.1", port, reconnect_delay=0.1)
            hub_iac.start(timeout=2.0)
            try:
                with self.assertRaisesRegex(TimeoutError, "only telnet IAC negotiation"):
                    hub_iac.reset(timeout=0.15)
            finally:
                hub_iac.stop()
        finally:
            stop.set()
            srv.close()
            for c in conns:
                try:
                    c.close()
                except OSError:
                    pass
            th.join(timeout=2.0)

        p = sydb_cli.build_parser()
        a_rbs = p.parse_args(sydb_cli._hoist_global_opts(["reboot", "--serial", "127.0.0.1:2000", "--board", "1.2.3.4", "--json"]))
        self.assertEqual((a_rbs.board, a_rbs.json, a_rbs.serial), ("1.2.3.4", True, "127.0.0.1:2000"))
        with mock.patch("sys.stderr"):
            with self.assertRaises(SystemExit) as ctx:
                p.parse_args(["--board", "1.2.3.4", "reboot", "--power-cmd", "echo ok", "--serial", "127.0.0.1:2000"])
            self.assertEqual(ctx.exception.code, 2)

        class FakeResetHub:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def reset(self, wait_for="", timeout=3.0, clean=True):
                return "kernel rebooting...\n"

        out_cli = io.StringIO()
        with (
            mock.patch.object(sydb_cli, "daemon_running", return_value=True),
            mock.patch.object(
                sydb_cli,
                "daemon_call",
                return_value={"ok": True, "signal": "ctrl-x", "byte": "0x18", "data": "kernel rebooting...\n"},
            ),
            mock.patch("sys.stdout", out_cli),
        ):
            self.assertEqual(sydb_cli.main(["--json", "serial", "reset", "127.0.0.1:2000"]), 0)
        self.assertEqual(json.loads(out_cli.getvalue())["byte"], "0x18")

        out_direct = io.StringIO()
        with (
            mock.patch.object(sydb_cli, "daemon_running", return_value=False),
            mock.patch.object(sydb_cli, "_direct_serial", return_value=FakeResetHub()),
            mock.patch("sys.stdout", out_direct),
        ):
            self.assertEqual(sydb_cli.main(["serial", "reset", "127.0.0.1:2000"]), 0)
        self.assertEqual(out_direct.getvalue(), "kernel rebooting...\n")

        with (
            mock.patch.object(bootstrap, "load_board_state", return_value={}),
            mock.patch.object(bootstrap, "probe_boardd", return_value={"pid": 10, "arch": "arm64"}),
            mock.patch.object(bootstrap, "_tcp_port_open", side_effect=[True, False, True]),
            mock.patch.object(
                bootstrap,
                "ensure_boardd",
                return_value={
                    "host": "10.0.0.1",
                    "port": 23987,
                    "token": "t2",
                    "arch": "arm64",
                    "bootstrapped": True,
                    "info": {"pid": 20, "arch": "arm64"},
                },
            ),
            mock.patch.object(bootstrap.time, "sleep"),
        ):
            rb_res = bootstrap.reboot_and_wait(
                "10.0.0.1",
                wait_ready=15.0,
                serial_target="127.0.0.1:2000",
                serial_reset_fn=lambda t, to: "kernel rebooting...\n",
            )
        self.assertEqual(rb_res["new_pid"], 20)
        self.assertEqual(rb_res["reset_method"], "serial_ctrl_x")
        self.assertEqual(rb_res["serial_output"], "kernel rebooting...\n")

    def test_sigterm_recovered_and_0x0f01_preserved(self):
        from sydb_lib import client as sydb_client
        from sydb_lib import protocol as proto

        cli = sydb_client.BoardClient("127.0.0.1", 23987)
        for code in (0, 42):
            raw = 0x0F00 | code
            rec = (
                proto.tlv_u32(proto.TAG_PID, 70 + code)
                + proto.tlv_i32(proto.TAG_EXIT_CODE, code)
                + proto.tlv_i32(proto.TAG_SIGNAL, 0)
                + proto.tlv_i32(proto.TAG_RAW_STATUS, raw)
                + proto.tlv_u32(proto.TAG_EXIT_FLAGS, proto.EXIT_FLAG_RECOVERED)
            )
            cli._call = lambda op, p=b"", timeout=None, r=rec: proto.decode_tlv(r)
            er = cli.exec_cmd(["/tmp/app"])
            self.assertEqual((er["exit_code"], er["signal"], er["raw_status"], er["raw_signal"]), (code, 0, raw, 15))
            self.assertTrue(er["exit_status_recovered"])

        term = (
            proto.tlv_u32(proto.TAG_PID, 71)
            + proto.tlv_i32(proto.TAG_EXIT_CODE, 143)
            + proto.tlv_i32(proto.TAG_SIGNAL, 15)
            + proto.tlv_i32(proto.TAG_RAW_STATUS, 0x0F01)
        )
        cli._call = lambda op, p=b"", timeout=None: proto.decode_tlv(term)
        tr = cli.exec_cmd(["/tmp/app"])
        self.assertEqual((tr["exit_code"], tr["signal"], tr["raw_status"]), (143, 15, 0x0F01))
        self.assertNotIn("exit_status_recovered", tr)

    def test_ws_rm_and_shutdown_active_mapping_protection(self):
        from sydb_lib import client as sydb_client
        from sydb_lib import protocol as proto

        cli = sydb_client.BoardClient("127.0.0.1", 23987)
        cli.close = lambda: None
        cli.cleanup_stale_boardd = lambda: []
        sent = []
        skip_ent = (
            proto.tlv_str(proto.TAG_WS_ID, "ws_busy")
            + proto.tlv_str(proto.TAG_PATH, "/tmp/sydb/ws_busy")
            + proto.tlv_u32(proto.TAG_COUNT, 1)
            + proto.tlv_u32(proto.TAG_PID, 303)
            + proto.tlv_str(proto.TAG_MODULE, "/tmp/sydb/ws_busy/app")
            + proto.tlv_str(proto.TAG_ERRMSG, "active ELF mapping")
        )

        def fake_call(op, p=b""):
            items = proto.decode_tlv(p)
            sent.append((op, items))
            if op == proto.OP_WS_RM:
                if proto.tlv_get_u8(items, proto.TAG_FORCE, 0):
                    return proto.decode_tlv(
                        proto.tlv_u32(proto.TAG_COUNT, 2)
                        + proto.tlv_u32(proto.TAG_WS_REMOVED, 1)
                        + proto.tlv_str(proto.TAG_WS_ROOT, "/tmp/sydb")
                    )
                return proto.decode_tlv(
                    proto.tlv_u32(proto.TAG_COUNT, 0)
                    + proto.tlv_u32(proto.TAG_WS_REMOVED, 0)
                    + proto.tlv_str(proto.TAG_WS_ROOT, "/tmp/sydb")
                    + proto.tlv_u32(proto.TAG_WS_SKIPPED, 1)
                    + proto.tlv_raw(proto.TAG_ENTRY, skip_ent)
                )
            if op == proto.OP_SHUTDOWN:
                return proto.decode_tlv(
                    proto.tlv_u32(proto.TAG_COUNT, 1)
                    + proto.tlv_u32(proto.TAG_WS_REMOVED, 0)
                    + proto.tlv_u8(proto.TAG_KPROBE_UNLOADED, 0)
                    + proto.tlv_u32(proto.TAG_WS_SKIPPED, 1)
                    + proto.tlv_raw(proto.TAG_ENTRY, skip_ent)
                )
            return []

        cli._call = fake_call
        r_safe = cli.ws_rm(ws_id="ws_busy")
        self.assertIsNone(proto.tlv_first(sent[-1][1], proto.TAG_FORCE))
        self.assertEqual(r_safe["workspaces_skipped"], 1)
        self.assertEqual(r_safe["skipped"][0]["pids"], [303])
        self.assertIn("ramfs st_ino", r_safe["warning"])

        r_force = cli.ws_rm(ws_id="ws_busy", force=True)
        self.assertEqual(proto.tlv_get_u8(sent[-1][1], proto.TAG_FORCE), 1)
        self.assertNotIn("workspaces_skipped", r_force)

        with mock.patch.object(sydb_client, "clear_board_state"):
            r_sd = cli.shutdown(keep_files=False)
        self.assertEqual(r_sd["workspaces_skipped"], 1)

        out = io.StringIO()
        err = io.StringIO()
        captured = []

        def fake_daemon_call(req, timeout=35.0):
            captured.append(req)
            return {"ok": True, "data": r_safe}

        with (
            mock.patch.object(sydb_cli, "daemon_running", return_value=True),
            mock.patch.object(sydb_cli, "daemon_call", side_effect=fake_daemon_call),
            mock.patch("sys.stdout", out),
            mock.patch("sys.stderr", err),
        ):
            self.assertEqual(sydb_cli.main(["--board", "1.2.3.4", "tmp", "rm", "ws_busy"]), 0)
        self.assertIn("[sydb warning]", err.getvalue())

        out_f = io.StringIO()
        with (
            mock.patch.object(sydb_cli, "daemon_running", return_value=True),
            mock.patch.object(sydb_cli, "daemon_call", side_effect=fake_daemon_call),
            mock.patch("sys.stdout", out_f),
            mock.patch("sys.stderr", io.StringIO()),
        ):
            self.assertEqual(sydb_cli.main(["--board", "1.2.3.4", "tmp", "clean", "--force"]), 0)
        self.assertTrue(captured[-1]["kwargs"]["force"])


if __name__ == "__main__":
    unittest.main()

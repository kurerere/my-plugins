import io
import json
import socket
import subprocess
import sys
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

SKILL_DIR = Path(__file__).resolve().parents[2] / "skills" / "sylixos"
sys.path.insert(0, str(SKILL_DIR / "scripts"))

import sydb as sydb_cli
from sydb_lib import bootstrap, observe, protocol as proto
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


if __name__ == "__main__":
    unittest.main()

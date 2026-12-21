import importlib.util
import io
import json
import os
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "skills" / "sylixos-skill-audit" / "scripts" / "collect_sessions.py"
SPEC = importlib.util.spec_from_file_location("collect_sessions", SCRIPT)
mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mod)


def _write_jsonl(path: Path, records: list[dict], mtime: float | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n", encoding="utf-8")
    if mtime is not None:
        os.utime(path, (mtime, mtime))


class TestCollectSessions(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.base = Path(self.td.name)
        self.agy = self.base / "agy"
        self.claude = self.base / "claude"

    def _seed_sample_logs(self):
        now = time.time()
        agy_main = self.agy / "11111111-aaaa-bbbb-cccc-000000000001" / ".system_generated" / "logs" / "transcript.jsonl"
        _write_jsonl(
            agy_main,
            [
                {"type": "USER_INPUT", "content": "复现 10.12.8.189 上的问题"},
                {
                    "type": "PLANNER_RESPONSE",
                    "tool_calls": [
                        {"name": "read_file", "arguments": {"Path": "/home/u/.gemini/config/skills/sylixos/SKILL.md"}},
                        {"name": "run_command", "arguments": {"CommandLine": "python3 sydb.py --board 10.12.8.189 mkdir /tmp/a"}},
                        {"name": "run_command", "arguments": {"CommandLine": "python3 sydb.py --board 10.12.8.189 mkdir /tmp/b"}},
                        {"name": "run_command", "arguments": {"CommandLine": "python3 sydb.py --board 10.12.8.189 mkdir /tmp/c"}},
                        {"name": "run_command", "arguments": {"CommandLine": "python3 sydb.py --board 10.12.8.189 mkdir /tmp/d"}},
                        {"name": "run_command", "arguments": {"CommandLine": "python3 sydb.py --board 10.12.8.189 exec --timeout 120000 -- /tmp/p"}},
                        {"name": "run_command", "arguments": {"CommandLine": "python3 sydb.py --board 10.12.8.189 shell \"kill -9 1806\""}},
                        {"name": "run_command", "arguments": {"CommandLine": "python3 sydb.py --board 10.12.8.189 rm -r /tmp/.sydb"}},
                    ],
                },
                {
                    "type": "GENERIC",
                    "exit_code": 1,
                    "content": "Traceback (most recent call last):\n  File \"sydb.py\", line 1\nsydb_lib.protocol.SydbError: sydb error 2: No such file or directory\nTimeoutError: timed out\nprobe boardd Z 1890 1370 768KB\n",
                },
            ],
            mtime=now,
        )

        agy_worker = self.agy / "22222222-aaaa-bbbb-cccc-000000000002" / ".system_generated" / "logs" / "transcript.jsonl"
        _write_jsonl(
            agy_worker,
            [
                {
                    "type": "PLANNER_RESPONSE",
                    "tool_calls": [
                        {"name": "run_command", "arguments": {"CommandLine": "python3 sydb.py --board 10.12.8.189 ping"}},
                    ],
                }
            ],
            mtime=now,
        )

        claude_main = self.claude / "proj-a" / "33333333-bbbb-cccc-dddd-000000000003.jsonl"
        _write_jsonl(
            claude_main,
            [
                {"message": {"role": "user", "content": "查 10.12.8.189 日志"}},
                {
                    "message": {
                        "role": "assistant",
                        "content": [
                            {
                                "type": "tool_use",
                                "id": "tu_1",
                                "name": "Bash",
                                "input": {"command": "python3 telnet_runner.py 10.12.8.189 -c ps"},
                            }
                        ],
                    }
                },
                {
                    "message": {
                        "role": "user",
                        "content": [
                            {"type": "tool_result", "tool_use_id": "tu_1", "content": "ok", "is_error": False}
                        ],
                    }
                },
            ],
            mtime=now,
        )

        claude_old = self.claude / "proj-a" / "44444444-old.jsonl"
        _write_jsonl(
            claude_old,
            [
                {"message": {"role": "user", "content": "old 10.12.8.189"}},
                {
                    "message": {
                        "role": "assistant",
                        "content": [
                            {"type": "tool_use", "id": "tu_2", "name": "Bash", "input": {"command": "python3 sydb.py ping"}}
                        ],
                    }
                },
            ],
            mtime=now - 10 * 86400,
        )

    def test_detects_all_signals_and_filters_workers_and_days(self):
        self._seed_sample_logs()
        rep = mod.collect_report(self.agy, self.claude, days=7, limit=10)
        ids = {s["session_id"] for s in rep["sessions"]}
        self.assertIn("11111111-aaaa-bbbb-cccc-000000000001", ids)
        self.assertIn("33333333-bbbb-cccc-dddd-000000000003", ids)
        self.assertNotIn("22222222-aaaa-bbbb-cccc-000000000002", ids)
        self.assertNotIn("44444444-old", ids)

        agy_s = next(s for s in rep["sessions"] if s["source"] == "agy")
        self.assertTrue(agy_s["loaded_sylixos_skill"])
        self.assertEqual(agy_s["sydb_calls"], 7)
        self.assertEqual(agy_s["sydb_subcmds"]["mkdir"], 4)
        for kind in (
            "traceback",
            "sydb_error",
            "timeout",
            "shell_kill_dash9",
            "manual_rm_dot_sydb",
            "repeated_mkdir",
            "zombie_proc",
            "cmd_nonzero",
        ):
            self.assertIn(kind, agy_s["issues"], f"missing issue {kind}")

        cl_s = next(s for s in rep["sessions"] if s["source"] == "claude")
        self.assertIn("fallback_without_sydb", cl_s["issues"])

        rep_w = mod.collect_report(self.agy, self.claude, days=7, limit=10, include_workers=True)
        self.assertIn("22222222-aaaa-bbbb-cccc-000000000002", {s["session_id"] for s in rep_w["sessions"]})

    def test_exclude_id_and_cli_outputs(self):
        self._seed_sample_logs()
        so_json = io.StringIO()
        with redirect_stdout(so_json):
            rc = mod.main([
                "--agy-dir", str(self.agy),
                "--claude-dir", str(self.claude),
                "--exclude-id", "11111111",
                "--json",
            ])
        self.assertEqual(rc, 0)
        parsed = json.loads(so_json.getvalue())
        self.assertEqual(parsed["totals"]["sessions"], 1)
        self.assertEqual(parsed["sessions"][0]["source"], "claude")

        so_md = io.StringIO()
        with redirect_stdout(so_md):
            rc_md = mod.main([
                "--agy-dir", str(self.agy),
                "--claude-dir", str(self.claude),
            ])
        self.assertEqual(rc_md, 0)
        self.assertIn("会话采集汇总", so_md.getvalue())
        self.assertIn("fallback_without_sydb", so_md.getvalue())


if __name__ == "__main__":
    unittest.main()

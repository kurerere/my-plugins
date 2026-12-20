import contextlib
import importlib.util
import io
import os
from pathlib import Path
import re
import socket
import tempfile
import tracemalloc
import unittest
from unittest.mock import Mock, patch


SCRIPT = Path(__file__).resolve().parents[2] / "skills/sylixos/scripts/telnet_runner.py"
SPEC = importlib.util.spec_from_file_location("sylixos_telnet", SCRIPT)
telnet = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(telnet)
PROMPT = "[root@sylixos:/root]# "
TIMEOUTS = dict(connect=1, login=1, prompt=1, command=.01)


class TelnetTests(unittest.TestCase):
    def connection(self, chunks):
        sock = Mock()
        sock.__enter__ = Mock(return_value=sock)
        sock.__exit__ = Mock(return_value=False)
        sock.recv.side_effect = [b"login: ", b"password: ", PROMPT.encode(), *chunks]
        return sock

    def run_command(self, chunks, command="help", **options):
        sock = self.connection(chunks)
        stdout, stderr = io.StringIO(), io.StringIO()
        cmd_arg = None if "commands" in options else [command]
        with patch.object(telnet.socket, "create_connection", return_value=sock), \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            result = telnet.run_telnet("127.0.0.1", cmd_arg, dict(TIMEOUTS, command=1), **options)
        return result, stdout.getvalue(), stderr.getvalue(), sock

    def test_default_login_is_root(self):
        with patch.dict(telnet.os.environ, {}, clear=True):
            _, _, _, sock = self.run_command([b"help\r\n" + PROMPT.encode()])
        sent = [call.args[0] for call in sock.sendall.call_args_list]
        self.assertEqual(sent[:2], [b"root\n", b"root\n"])

    def test_login_uses_given_user_and_password_env(self):
        with patch.dict(telnet.os.environ, {"SYLIXOS_PASSWORD": "s3cret"}):
            _, _, _, sock = self.run_command([b"help\r\n" + PROMPT.encode()], user="admin")
        sent = [call.args[0] for call in sock.sendall.call_args_list]
        self.assertEqual(sent[:2], [b"admin\n", b"s3cret\n"])

    def assert_rejected_before_io(self, command="help", expected_hint=None, **options):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "output.txt"
            path.write_text("keep", encoding="utf-8")
            error = io.StringIO()
            cmd_arg = None if "commands" in options and command is None else ([command] if command is not None else [])
            with patch.object(telnet.socket, "create_connection") as connect, contextlib.redirect_stderr(error):
                code = telnet.run_telnet("127.0.0.1", cmd_arg, TIMEOUTS, output_path=path, **options)
            self.assertEqual(code, 1)
            self.assertIn("nothing sent", error.getvalue())
            if expected_hint is not None:
                self.assertIn(expected_hint, error.getvalue())
            connect.assert_not_called()
            self.assertEqual(path.read_text(encoding="utf-8"), "keep")

    def test_rejects_multiple_lines_and_control_input_before_io(self):
        for command in ("", " ", "help\nhelp", "help\rhelp", "help\x18", "help\x00"):
            with self.subTest(command=command):
                self.assert_rejected_before_io(command)

    def test_default_ttinyshell_mode_rejects_common_unsupported_automation_shapes(self):
        cases = [
            ("help && help", "-c"),
            ("help || help", "-c"),
            ("help; help", "-c"),
            ("help | filter", "--raw"),
            ("help &", "--raw"),
            ("help ^", "--raw"),
            ("help <<EOF", "--raw"),
            ("help 2>&1", "8>/abs/path"),
            ("help $(other)", "--raw"),
            ("help `other`", "--raw"),
            ("help 'single'", 'double quotes "..."'),
            ("help \\", "line continuation"),
            ('help "unclosed', "unclosed double quote"),
        ]
        for command, hint in cases:
            with self.subTest(command=command):
                self.assert_rejected_before_io(command, expected_hint=hint)

    def test_ttinyshell_mode_preserves_quoted_arguments_single_quotes_in_double_and_redirection(self):
        command = 'tool "/work/a & b|c\'s.txt" 8>/work/log.txt'
        code, output, error, sock = self.run_command(
            [command.encode() + b"\r\n" + PROMPT.encode()], command=command)
        self.assertEqual((code, output, error), (0, "", ""))
        sock.sendall.assert_called_with(command.encode() + b"\n")

    def test_raw_mode_and_legacy_ttinyshell_false_retain_operator_text(self):
        for kwargs in (dict(shell_mode="raw"), dict(ttinyshell=False)):
            for command in ("help | filter", "echo 'hi' && uname"):
                with self.subTest(kwargs=kwargs, command=command):
                    code, _, _, sock = self.run_command([PROMPT.encode()], command=command, **kwargs)
                    self.assertEqual(code, 0)
                    sock.sendall.assert_called_with(command.encode() + b"\n")

    def test_conflicting_shell_mode_and_ttinyshell_rejected_before_io(self):
        self.assert_rejected_before_io("help", shell_mode="raw", ttinyshell=True)
        self.assert_rejected_before_io("help", shell_mode="bogus")

    def test_cli_shell_flag_aliases_and_mutual_exclusion(self):
        self.assertEqual(telnet.parse_cli_args(["127.0.0.1", "help"]).shell, "ttinyshell")
        self.assertEqual(telnet.parse_cli_args(["--ttinyshell", "127.0.0.1", "help"]).shell, "ttinyshell")
        self.assertEqual(telnet.parse_cli_args(["--raw", "127.0.0.1", "help"]).shell, "raw")
        self.assertEqual(telnet.parse_cli_args(["--shell", "raw", "127.0.0.1", "help"]).shell, "raw")

        for bad in (
            ["--raw", "--ttinyshell", "127.0.0.1", "help"],
            ["--shell", "raw", "--ttinyshell", "127.0.0.1", "help"],
            ["--shell", "ttinyshell", "--raw", "127.0.0.1", "help"],
        ):
            with self.subTest(argv=bad), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as ctx:
                    telnet.parse_cli_args(bad)
                self.assertEqual(ctx.exception.code, 2)

    def test_multi_command_positional_and_cmd_validation_before_io(self):
        self.assert_rejected_before_io(command=None, commands=None)
        self.assert_rejected_before_io(command=None, commands=[])
        self.assert_rejected_before_io(command="help", commands=["version"])
        self.assert_rejected_before_io(command=None, commands=["help", "bad && cmd"], expected_hint="-c")

    def test_multi_command_runs_sequentially_in_one_session(self):
        chunks = [
            b"cd /apps\r\n[root@sylixos:/apps]# ",
            b"ls\r\napp1\r\napp2\r\n[root@sylixos:/apps]# ",
            b"pwd\r\n/apps\r\n[root@sylixos:/apps]# ",
        ]
        sock = self.connection(chunks)
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(telnet.socket, "create_connection", return_value=sock) as connect, \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = telnet.run_telnet(
                "127.0.0.1",
                None,
                dict(TIMEOUTS, command=1),
                commands=["cd /apps", "ls", "pwd"],
            )
        self.assertEqual(code, 0)
        self.assertEqual(connect.call_count, 1)
        self.assertEqual(stdout.getvalue(), "app1\napp2\n/apps\n")
        self.assertEqual(stderr.getvalue(), "")
        self.assertEqual(
            [c.args[0] for c in sock.sendall.call_args_list],
            [b"root\n", b"root\n", b"cd /apps\n", b"ls\n", b"pwd\n"],
        )

    def test_multi_command_split_trailing_space_does_not_leak_echo(self):
        chunks = [
            b"echo one\r\none\r\n" + PROMPT.rstrip().encode(),
            b" ",
            b"echo two\r\ntwo\r\n" + PROMPT.encode(),
        ]
        code, output, error, _ = self.run_command(chunks, commands=["echo one", "echo two"])
        self.assertEqual((code, output, error), (0, "one\ntwo\n", ""))

    def test_cli_cmd_before_and_after_ip_and_positional_ping_preserved(self):
        for argv in (
            ["-c", "cmd1", "-c", "cmd2", "127.0.0.1"],
            ["127.0.0.1", "-c", "cmd1", "-c", "cmd2"],
        ):
            with self.subTest(argv=argv):
                sock = self.connection([
                    b"cmd1\r\nout1\r\n" + PROMPT.encode(),
                    b"cmd2\r\nout2\r\n" + PROMPT.encode(),
                ])
                stdout = io.StringIO()
                with patch.object(telnet.socket, "create_connection", return_value=sock), \
                        contextlib.redirect_stdout(stdout):
                    code = telnet.main(argv)
                self.assertEqual(code, 0)
                self.assertEqual(stdout.getvalue(), "out1\nout2\n")

        sock_h = self.connection([
            b"cmd1\r\nout1\r\n" + PROMPT.encode(),
            b"cmd2\r\nout2\r\n" + PROMPT.encode(),
        ])
        stdout_h = io.StringIO()
        with patch.object(telnet.socket, "create_connection", return_value=sock_h), \
                contextlib.redirect_stdout(stdout_h):
            code_h = telnet.main(["--headers", "127.0.0.1", "-c", "cmd1", "-c", "cmd2"])
        self.assertEqual(code_h, 0)
        self.assertEqual(stdout_h.getvalue(), "==> [1/2] cmd1\nout1\n==> [2/2] cmd2\nout2\n")

        sock = self.connection([
            b"cmd1\r\nout1\r\n" + PROMPT.encode(),
            b"cmd2\r\nout2\r\n" + PROMPT.encode(),
        ])
        stdout = io.StringIO()
        with patch.object(telnet.socket, "create_connection", return_value=sock), \
                contextlib.redirect_stdout(stdout):
            code = telnet.main(["--no-headers", "127.0.0.1", "-c", "cmd1", "-c", "cmd2"])
        self.assertEqual(code, 0)
        self.assertEqual(stdout.getvalue(), "out1\nout2\n")

        args_ping = telnet.parse_cli_args(["127.0.0.1", "ping", "-c", "3", "10.0.0.1"])
        self.assertIsNone(args_ping.cmd)
        self.assertEqual(args_ping.command, ["ping", "-c", "3", "10.0.0.1"])

        stderr = io.StringIO()
        with patch.object(telnet.socket, "create_connection") as connect, contextlib.redirect_stderr(stderr):
            code = telnet.main(["127.0.0.1", "-c", "cmd1", "extra"])
        self.assertEqual(code, 1)
        self.assertIn("nothing sent", stderr.getvalue())
        connect.assert_not_called()

    def test_detect_shell_error_helper(self):
        self.assertEqual(telnet.detect_shell_error("[sh]command not found."), "[sh]command not found.")
        self.assertEqual(telnet.detect_shell_error("[sh]command not found"), "[sh]command not found")
        self.assertEqual(
            telnet.detect_shell_error("\x1b[31m  [sh]can not process redirect > /bad \x1b[0m\r\n"),
            "[sh]can not process redirect > /bad",
        )
        self.assertEqual(
            telnet.detect_shell_error("can not process redirect 2>&1"),
            "can not process redirect 2>&1",
        )
        self.assertEqual(
            telnet.detect_shell_error("[sh]syntax error near token"),
            "[sh]syntax error near token",
        )
        self.assertIsNone(telnet.detect_shell_error("tool: could not execute help\n[sh]ok\n"))

    def test_shell_error_returns_3_and_aborts_subsequent_commands(self):
        sock = self.connection([
            b"okcmd\r\nok\r\n" + PROMPT.encode(),
            b"badcmd\r\n\x1b[31m[sh]command not found.\x1b[0m\r\n" + PROMPT.encode(),
            b"third\r\nnever\r\n" + PROMPT.encode(),
        ])
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(telnet.socket, "create_connection", return_value=sock), \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = telnet.run_telnet("127.0.0.1", None, dict(TIMEOUTS, command=1), commands=["okcmd", "badcmd", "third"])
        self.assertEqual(code, 3)
        self.assertEqual(stdout.getvalue(), "ok\n\x1b[31m[sh]command not found.\x1b[0m\n")
        self.assertIn("shell error", stderr.getvalue())
        self.assertEqual(
            [c.args[0] for c in sock.sendall.call_args_list],
            [b"root\n", b"root\n", b"okcmd\n", b"badcmd\n"],
        )

    def test_no_fail_on_shell_error_allows_exit_0_and_continues(self):
        sock = self.connection([
            b"badcmd\r\n[sh]command not found.\r\n" + PROMPT.encode(),
            b"nextcmd\r\ndone\r\n" + PROMPT.encode(),
        ])
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(telnet.socket, "create_connection", return_value=sock), \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = telnet.main(["--no-fail-on-shell-error", "-c", "badcmd", "-c", "nextcmd", "127.0.0.1"])
        self.assertEqual(code, 0)
        self.assertEqual(stdout.getvalue(), "[sh]command not found.\ndone\n")
        self.assertEqual(stderr.getvalue(), "")

        sock_h = self.connection([
            b"badcmd\r\n[sh]command not found.\r\n" + PROMPT.encode(),
            b"nextcmd\r\ndone\r\n" + PROMPT.encode(),
        ])
        stdout_h = io.StringIO()
        with patch.object(telnet.socket, "create_connection", return_value=sock_h), \
                contextlib.redirect_stdout(stdout_h), contextlib.redirect_stderr(io.StringIO()):
            code_h = telnet.main(["--no-fail-on-shell-error", "--headers", "-c", "badcmd", "-c", "nextcmd", "127.0.0.1"])
        self.assertEqual(code_h, 0)
        self.assertEqual(stdout_h.getvalue(), "==> [1/2] badcmd\n[sh]command not found.\n==> [2/2] nextcmd\ndone\n")

        sock_nh = self.connection([
            b"badcmd\r\n[sh]command not found.\r\n" + PROMPT.encode(),
            b"nextcmd\r\ndone\r\n" + PROMPT.encode(),
        ])
        stdout_nh = io.StringIO()
        with patch.object(telnet.socket, "create_connection", return_value=sock_nh), \
                contextlib.redirect_stdout(stdout_nh), contextlib.redirect_stderr(io.StringIO()):
            code_nh = telnet.main(["--no-fail-on-shell-error", "--no-headers", "-c", "badcmd", "-c", "nextcmd", "127.0.0.1"])
        self.assertEqual(code_nh, 0)
        self.assertEqual(stdout_nh.getvalue(), "[sh]command not found.\ndone\n")

    def test_wait_ready_retries_transient_connect_and_login_failures_then_succeeds(self):
        broken_sock = Mock()
        broken_sock.recv.side_effect = [b""]  # EOF during login prompt
        good_sock = self.connection([b"uptime\r\nup 1s\r\n" + PROMPT.encode()])

        clock = iter([0.0, 0.2, 1.2, 2.0])
        with patch.object(
            telnet.socket,
            "create_connection",
            side_effect=[ConnectionRefusedError("refused"), broken_sock, good_sock],
        ) as connect, \
                patch.object(telnet.time, "monotonic", side_effect=lambda: next(clock, 2.0)), \
                patch.object(telnet.time, "sleep") as sleep, \
                contextlib.redirect_stdout(io.StringIO()) as stdout, \
                contextlib.redirect_stderr(io.StringIO()) as stderr:
            code = telnet.run_telnet("127.0.0.1", ["uptime"], dict(TIMEOUTS, command=1), wait_ready=5.0)

        self.assertEqual(code, 0)
        self.assertEqual(connect.call_count, 3)
        broken_sock.close.assert_called_once()
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [0.2, 0.5])
        self.assertEqual(stdout.getvalue(), "up 1s\n")
        self.assertEqual(stderr.getvalue(), "")

        # 3rd+ retry caps at 1.0
        good_sock2 = self.connection([b"uptime\r\nup 2s\r\n" + PROMPT.encode()])
        with patch.object(
            telnet.socket,
            "create_connection",
            side_effect=[
                ConnectionRefusedError("1"),
                ConnectionRefusedError("2"),
                ConnectionRefusedError("3"),
                ConnectionRefusedError("4"),
                good_sock2,
            ],
        ), \
                patch.object(telnet.time, "monotonic", return_value=0.0), \
                patch.object(telnet.time, "sleep") as sleep2, \
                contextlib.redirect_stdout(io.StringIO()):
            code2 = telnet.run_telnet("127.0.0.1", ["uptime"], dict(TIMEOUTS, command=1), wait_ready=10.0)
        self.assertEqual(code2, 0)
        self.assertEqual([c.args[0] for c in sleep2.call_args_list], [0.2, 0.5, 1.0, 1.0])

    def test_wait_ready_timeout_returns_2(self):
        clock = iter([0.0, 0.4, 1.1])
        stderr = io.StringIO()
        with patch.object(telnet.socket, "create_connection", side_effect=ConnectionRefusedError("refused")), \
                patch.object(telnet.time, "monotonic", side_effect=lambda: next(clock, 1.1)), \
                patch.object(telnet.time, "sleep") as sleep, \
                contextlib.redirect_stderr(stderr):
            code = telnet.run_telnet("127.0.0.1", ["uptime"], TIMEOUTS, wait_ready=1.0)
        self.assertEqual(code, 2)
        self.assertIn("Telnet timeout (wait-ready):", stderr.getvalue())
        sleep.assert_called_once_with(0.2)

    def test_wait_ready_never_retries_after_sending_command(self):
        sock = self.connection([b"reboot\r\n", b""])
        stderr = io.StringIO()
        with patch.object(telnet.socket, "create_connection", return_value=sock) as connect, \
                patch.object(telnet.time, "sleep") as sleep, \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(stderr):
            code = telnet.run_telnet("127.0.0.1", ["reboot"], dict(TIMEOUTS, command=1), wait_ready=5.0)
        self.assertEqual(code, 1)
        self.assertEqual(connect.call_count, 1)
        sleep.assert_not_called()
        self.assertIn("closed", stderr.getvalue())

    def test_wait_ready_invalid_values_rejected_before_io(self):
        for bad in (-1.0, float("nan"), float("inf"), True):
            with self.subTest(wait_ready=bad):
                self.assert_rejected_before_io("help", wait_ready=bad)

    def test_hash_and_arrow_in_output_do_not_finish_command(self):
        code, output, error, sock = self.run_command([
            b"help\r\nprogress #", b"\r\nprogress =>", b"\r\nfinished\r\n" + PROMPT.encode()
        ])
        self.assertEqual(code, 0)
        self.assertEqual(output, "progress #\nprogress =>\nfinished\n")
        self.assertEqual(error, "")
        self.assertEqual(sock.recv.call_count, 6)

    def test_prompt_path_can_change_after_cd(self):
        code, output, _, _ = self.run_command([b"help\r\n[root@sylixos:/apps]# "])
        self.assertEqual((code, output), (0, ""))

    def test_prompt_path_with_brackets_and_colon(self):
        code, output, _, _ = self.run_command([b"help\r\n[root@sylixos:/apps/a]b:c]# "])
        self.assertEqual((code, output), (0, ""))

    def test_real_error_containing_command_is_preserved(self):
        code, output, _, _ = self.run_command([b"tool: could not execute help\r\n" + PROMPT.encode()])
        self.assertEqual(code, 0)
        self.assertEqual(output, "tool: could not execute help\n")

    def test_disconnect_preserves_partial_output_and_is_not_timeout(self):
        code, output, error, _ = self.run_command([b"help\r\npartial output", b""])
        self.assertEqual(code, 1)
        self.assertEqual(output, "partial output")
        self.assertIn("closed", error)
        self.assertNotIn("timed out", error)

    def test_connection_reset_is_not_timeout(self):
        code, output, error, _ = self.run_command([b"help\r\npartial\n", ConnectionResetError("reset")])
        self.assertEqual((code, output), (1, "partial\n"))
        self.assertIn("reset", error)
        self.assertNotIn("timed out", error)

    def test_timeout_preserves_partial_output(self):
        sock = self.connection([])
        login = iter([b"login: ", b"password: ", PROMPT.encode(), b"help\r\npartial"])

        def receive(size):
            try:
                return next(login)
            except StopIteration:
                raise socket.timeout()

        sock.recv.side_effect = receive
        output, error = io.StringIO(), io.StringIO()
        with patch.object(telnet.socket, "create_connection", return_value=sock), \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
            self.assertEqual(telnet.run_telnet("127.0.0.1", ["help"], TIMEOUTS), 2)
        self.assertEqual(output.getvalue(), "partial")
        self.assertIn("timed out", error.getvalue())

    def test_stream_is_visible_before_command_finishes_and_output_file_matches(self):
        stdout = io.StringIO()
        sock = self.connection([])
        chunks = iter([b"login: ", b"password: ", PROMPT.encode(), b"help\r\nfirst\r\n"])

        def receive(size):
            try:
                return next(chunks)
            except StopIteration:
                self.assertEqual(stdout.getvalue(), "first\n")
                return b"second\r\n" + PROMPT.encode()

        sock.recv.side_effect = receive
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "output.txt"
            with patch.object(telnet.socket, "create_connection", return_value=sock), \
                    contextlib.redirect_stdout(stdout):
                result = telnet.run_telnet("127.0.0.1", ["help"], TIMEOUTS, stream=True, output_path=path)
            self.assertEqual(result, 0)
            self.assertEqual(path.read_text(), "first\nsecond\n")
            self.assertEqual(stdout.getvalue(), "first\nsecond\n")

    def test_log_only_keeps_full_output_without_replaying_stdout(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "output.txt"
            payload = b"x" * 65536
            code, output, error, _ = self.run_command(
                [b"help\r\n", payload, b"\r\n" + PROMPT.encode()], log_only=True, output_path=path)
            self.assertEqual((code, output, error), (0, "", ""))
            self.assertEqual(path.read_bytes(), payload + b"\n")

    def test_log_only_preserves_partial_output_and_disconnect_diagnostic(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "output.txt"
            code, output, error, _ = self.run_command(
                [b"help\r\npartial", b""], log_only=True, output_path=path)
            self.assertEqual((code, output), (1, ""))
            self.assertIn("remote command result is unknown", error)
            self.assertEqual(path.read_bytes(), b"partial")

    def test_log_only_invalid_combinations_do_not_open_connection(self):
        self.assert_rejected_before_io("help", log_only=True, stream=True)
        with patch.object(telnet.socket, "create_connection") as connect, \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(telnet.run_telnet("127.0.0.1", ["help"], TIMEOUTS, log_only=True), 1)
        connect.assert_not_called()

    def test_split_utf8_crlf_and_prompt(self):
        data = "help\r\n中文\r\n".encode() + PROMPT.encode()
        code, output, _, _ = self.run_command([bytes([value]) for value in data])
        self.assertEqual((code, output), (0, "中文\n"))

    def test_output_without_newline_before_prompt_is_preserved(self):
        code, output, _, _ = self.run_command([b"help\r\nunterminated" + PROMPT.encode()])
        self.assertEqual((code, output), (0, "unterminated"))

    def test_stream_emits_partial_lines_before_command_finishes(self):
        stdout = io.StringIO()
        sock = self.connection([])
        chunks = iter([b"login: ", b"password: ", PROMPT.encode(), b"help\r\nprogress 50%"])

        def receive(size):
            try:
                return next(chunks)
            except StopIteration:
                self.assertEqual(stdout.getvalue(), "progress 50%")
                return b"\r\n" + PROMPT.encode()

        sock.recv.side_effect = receive
        with patch.object(telnet.socket, "create_connection", return_value=sock), contextlib.redirect_stdout(stdout):
            self.assertEqual(telnet.run_telnet("127.0.0.1", ["help"], TIMEOUTS, stream=True), 0)

    def test_large_line_does_not_lose_output(self):
        data = b"x" * 65536
        code, output, _, _ = self.run_command([b"help\r\n", *([data] * 32), b"\r\n" + PROMPT.encode()])
        self.assertEqual(code, 0)
        self.assertEqual(output, "x" * (32 * len(data)) + "\n")

    def test_login_prompt_split_before_trailing_space_does_not_leak_echo(self):
        sock = self.connection([])
        sock.recv.side_effect = [b"login: ", b"password: ", PROMPT.rstrip().encode(), b" ",
                                b"help\r\nresult\r\n" + PROMPT.encode()]
        output = io.StringIO()
        with patch.object(telnet.socket, "create_connection", return_value=sock), contextlib.redirect_stdout(output):
            self.assertEqual(telnet.run_telnet("127.0.0.1", ["help"], TIMEOUTS), 0)
        self.assertEqual(output.getvalue(), "result\n")

    def test_stream_flushes_fragments_even_when_clock_has_not_advanced(self):
        sink = Mock()
        with patch.object(telnet.time, "monotonic", return_value=1.0):
            writer = telnet.CommandOutput("help", [sink], live=True)
            writer.feed("help\r\nfirst")
            writer.feed("second")
        self.assertEqual(sink.flush.call_count, 2)

    def test_receiver_memory_does_not_grow_with_streamed_output(self):
        class Source:
            left = 8 * 1024 * 1024

            def settimeout(self, value):
                pass

            def recv(self, size):
                if self.left:
                    count = min(self.left, size)
                    self.left -= count
                    return b"x" * (count - 1) + b"\n"
                return PROMPT.encode()

        received = 0

        def consume(text):
            nonlocal received
            received += len(text)

        pattern, prefix = telnet.shell_prompt(PROMPT)
        tracemalloc.start()
        try:
            result = telnet.recv_until(Source(), pattern, 10, on_text=consume, prompt_prefix=prefix)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertEqual(result.status, "matched")
        self.assertEqual(received, 8 * 1024 * 1024)
        self.assertLess(peak, 1024 * 1024)

    def _cleanup_spill(self, stdout_text):
        match = re.search(r"full output saved to (.+?)\] \.\.\.", stdout_text)
        self.assertIsNotNone(match, f"expected spill path in output: {stdout_text!r}")
        spill_path = Path(match.group(1))
        self.addCleanup(lambda p=spill_path: p.unlink(missing_ok=True))
        return spill_path

    def test_telnet_byte_filter_iac_handling_and_1byte_chunks(self):
        IAC = 0xFF
        DONT = 0xFE
        DO = 0xFD
        WONT = 0xFC
        WILL = 0xFB
        SB = 0xFA
        SE = 0xF0
        NOP = 0xF1

        sock = Mock()
        flt = telnet.TelnetByteFilter(sock)

        # Fast path without IAC sends nothing
        self.assertEqual(flt.feed(b"plain ascii"), b"plain ascii")
        sock.sendall.assert_not_called()

        # WILL -> DONT, DO -> WONT, WONT/DONT -> no reply, IAC IAC -> 0xFF, SB..SE stripped, NOP stripped
        payload = bytes([
            IAC, WILL, 0x01,
            IAC, DO, 0x18,
            IAC, WONT, 0x03,
            IAC, DONT, 0x1F,
            IAC, NOP,
            IAC, SB, 0x18, 0x00, IAC, IAC, 0x01, IAC, SE,
        ]) + b"hi" + bytes([IAC, IAC]) + b"!"
        self.assertEqual(flt.feed(payload), b"hi\xff!")
        sock.sendall.assert_called_once_with(bytes([IAC, DONT, 0x01, IAC, WONT, 0x18]))

        # 1-byte chunk splits across every IAC state and UTF-8 bytes
        sock2 = Mock()
        flt2 = telnet.TelnetByteFilter(sock2)
        stream = (
            bytes([IAC, WILL, 0x05])
            + "中".encode("utf-8")
            + bytes([IAC, SB, 0x20, IAC, 0x01, IAC, SE])
            + bytes([IAC, DO, 0x1F])
            + b"A"
            + bytes([IAC, IAC])
        )
        out = b"".join(flt2.feed(bytes([b])) for b in stream)
        self.assertEqual(out, "中".encode("utf-8") + b"A\xff")
        sent = b"".join(c.args[0] for c in sock2.sendall.call_args_list)
        self.assertEqual(sent, bytes([IAC, DONT, 0x05, IAC, WONT, 0x1F]))

        # End-to-end negotiation during login and command output
        neg_chunks = [
            bytes([IAC, WILL, 0x01, IAC, DO, 0x18]) + b"login: ",
            b"password: ",
            PROMPT.encode(),
            b"help\r\n" + bytes([IAC, SB, 0x18, 0x01, IAC, SE]) + b"ok\r\n" + PROMPT.encode(),
        ]
        sock3 = Mock()
        sock3.__enter__ = Mock(return_value=sock3)
        sock3.__exit__ = Mock(return_value=False)
        sock3.recv.side_effect = neg_chunks
        stdout = io.StringIO()
        with patch.object(telnet.socket, "create_connection", return_value=sock3), \
                contextlib.redirect_stdout(stdout):
            code = telnet.run_telnet("127.0.0.1", ["help"], dict(TIMEOUTS, command=1))
        self.assertEqual(code, 0)
        self.assertEqual(stdout.getvalue(), "ok\n")
        self.assertEqual(
            [c.args[0] for c in sock3.sendall.call_args_list],
            [bytes([IAC, DONT, 0x01, IAC, WONT, 0x18]), b"root\n", b"root\n", b"help\n"],
        )

    def test_tcp_nodelay_enabled_and_oserror_ignored(self):
        code, _, _, sock = self.run_command([b"help\r\nok\r\n" + PROMPT.encode()])
        self.assertEqual(code, 0)
        sock.setsockopt.assert_any_call(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

        sock2 = self.connection([b"help\r\nok\r\n" + PROMPT.encode()])
        sock2.setsockopt.side_effect = OSError("unsupported")
        with patch.object(telnet.socket, "create_connection", return_value=sock2), \
                contextlib.redirect_stdout(io.StringIO()):
            code2 = telnet.run_telnet("127.0.0.1", ["help"], dict(TIMEOUTS, command=1))
        self.assertEqual(code2, 0)

    def test_wait_ready_backoff_clamped_by_remaining(self):
        clock = iter([0.0, 0.9, 1.1])
        with patch.object(telnet.socket, "create_connection", side_effect=ConnectionRefusedError("refused")), \
                patch.object(telnet.time, "monotonic", side_effect=lambda: next(clock, 1.1)), \
                patch.object(telnet.time, "sleep") as sleep, \
                contextlib.redirect_stderr(io.StringIO()):
            code = telnet.run_telnet("127.0.0.1", ["uptime"], TIMEOUTS, wait_ready=1.0)
        self.assertEqual(code, 2)
        self.assertEqual(len(sleep.call_args_list), 1)
        self.assertAlmostEqual(sleep.call_args_list[0].args[0], 0.1)

        clock2 = iter([0.0, 0.1, 0.3, 0.55])
        with patch.object(telnet.socket, "create_connection", side_effect=ConnectionRefusedError("refused")), \
                patch.object(telnet.time, "monotonic", side_effect=lambda: next(clock2, 0.55)), \
                patch.object(telnet.time, "sleep") as sleep2, \
                contextlib.redirect_stderr(io.StringIO()):
            code2 = telnet.run_telnet("127.0.0.1", ["uptime"], TIMEOUTS, wait_ready=0.5)
        self.assertEqual(code2, 2)
        sleeps = [c.args[0] for c in sleep2.call_args_list]
        self.assertEqual(len(sleeps), 2)
        self.assertAlmostEqual(sleeps[0], 0.2)
        self.assertAlmostEqual(sleeps[1], 0.2)

    def test_idle_timeout_triggers_exit_2_with_partial_output_and_resets_on_bytes(self):
        # Idle timeout triggers before overall command timeout
        sock = self.connection([])
        login = iter([b"login: ", b"password: ", PROMPT.encode(), b"help\r\npartial"])

        def receive(size):
            try:
                return next(login)
            except StopIteration:
                raise socket.timeout()

        sock.recv.side_effect = receive
        # Sequence of monotonic() calls inside _run_commands -> recv_until:
        # start=0.0, loop1=0.0, last_activity=0.1, loop2=0.1, socket.timeout check=0.6
        clock = iter([0.0, 0.0, 0.1, 0.1, 0.6])
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(telnet.socket, "create_connection", return_value=sock), \
                patch.object(telnet.time, "monotonic", side_effect=lambda: next(clock, 0.6)), \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = telnet.run_telnet(
                "127.0.0.1",
                ["help"],
                dict(TIMEOUTS, command=10.0),
                idle_timeout=0.5,
            )
        self.assertEqual(code, 2)
        self.assertEqual(stdout.getvalue(), "partial")
        self.assertIn("idle for 0.5s", stderr.getvalue())
        self.assertIn("remote command result is unknown", stderr.getvalue())

        # Bytes keep arriving every 0.3s (> 0.5s total) without triggering idle_timeout
        sock_active = self.connection([
            b"help\r\npart1\r\n",
            b"part2\r\n",
            b"part3\r\n",
            PROMPT.encode(),
        ])
        # Login calls wait_for x3 (each calls monotonic at start, loop, activity), then command recv_until:
        # Keep monotonic stepping by 0.3s per chunk during command phase
        t = 0.0

        def advancing_clock():
            nonlocal t
            t += 0.15
            return t

        stdout2, stderr2 = io.StringIO(), io.StringIO()
        with patch.object(telnet.socket, "create_connection", return_value=sock_active), \
                patch.object(telnet.time, "monotonic", side_effect=advancing_clock), \
                contextlib.redirect_stdout(stdout2), contextlib.redirect_stderr(stderr2):
            code2 = telnet.main(["--idle-timeout", "0.5", "--timeout", "10", "127.0.0.1", "help"])
        self.assertEqual(code2, 0)
        self.assertEqual(stdout2.getvalue(), "part1\npart2\npart3\n")
        self.assertEqual(stderr2.getvalue(), "")

        # Invalid idle_timeout rejected before I/O
        for bad in (0, -1.0, float("nan"), float("inf"), True):
            with self.subTest(idle_timeout=bad):
                self.assert_rejected_before_io("help", idle_timeout=bad)

    def test_ttinyshell_allows_pipe_command_and_rejects_other_pipes_and_chained_pipe(self):
        for cmd in ("pipe cat /tmp/a | grep err | wc -l", "/bin/pipe dmesg | tail -n 5"):
            with self.subTest(allowed=cmd):
                code, output, error, sock = self.run_command([cmd.encode() + b"\r\n42\r\n" + PROMPT.encode()], command=cmd)
                self.assertEqual((code, output, error), (0, "42\n", ""))
                sock.sendall.assert_called_with(cmd.encode() + b"\n")

        for bad, hint in (
            ("help | filter", "--raw"),
            ("pipe a | b && c", "-c"),
            ("pipe a | b ; c", "-c"),
            ("pipe a | 'b'", 'double quotes "..."'),
        ):
            with self.subTest(rejected=bad):
                self.assert_rejected_before_io(bad, expected_hint=hint)

    def test_cli_ansi_stripping_and_cr_folding_and_opt_out_flags(self):
        raw_payload = b"cmd\r\n\x1b[31merr\x1b[0m\r\n\x1b]0;win\x07ok\r\n10%\r50%\r100%\r\n" + PROMPT.encode()

        cases = [
            ([], "err\nok\n100%\n"),
            (["--keep-ansi"], "\x1b[31merr\x1b[0m\n\x1b]0;win\x07ok\n100%\n"),
            (["--no-collapse-cr"], "err\nok\n10%\r50%\r100%\n"),
            (["--raw-output"], "\x1b[31merr\x1b[0m\n\x1b]0;win\x07ok\n10%\r50%\r100%\n"),
        ]
        for flags, expected in cases:
            with self.subTest(flags=flags):
                sock = self.connection([raw_payload])
                stdout = io.StringIO()
                with patch.object(telnet.socket, "create_connection", return_value=sock), \
                        contextlib.redirect_stdout(stdout):
                    code = telnet.main([*flags, "127.0.0.1", "cmd"])
                self.assertEqual(code, 0)
                self.assertEqual(stdout.getvalue(), expected)

        # --output keeps raw log content while stdout strips ANSI and folds CR by default
        with tempfile.TemporaryDirectory() as directory:
            out_file = Path(directory) / "raw.log"
            sock = self.connection([raw_payload])
            stdout = io.StringIO()
            with patch.object(telnet.socket, "create_connection", return_value=sock), \
                    contextlib.redirect_stdout(stdout):
                code = telnet.main(["--output", str(out_file), "127.0.0.1", "cmd"])
            self.assertEqual(code, 0)
            self.assertEqual(stdout.getvalue(), "err\nok\n100%\n")
            self.assertEqual(
                out_file.read_bytes().decode("utf-8"),
                "\x1b[31merr\x1b[0m\n\x1b]0;win\x07ok\n10%\r50%\r100%\n",
            )

    def test_cli_grep_ignore_case_zero_match_and_head_tail(self):
        # Invalid --grep rejected before I/O
        stderr_bad = io.StringIO()
        with patch.object(telnet.socket, "create_connection") as connect, contextlib.redirect_stderr(stderr_bad):
            code_bad = telnet.main(["--grep", "[", "127.0.0.1", "help"])
        self.assertEqual(code_bad, 1)
        self.assertIn("nothing sent", stderr_bad.getvalue())
        connect.assert_not_called()

        payload = b"cmd\r\ninfo one\r\n\x1b[31mERR two\x1b[0m\r\nerr three\r\ninfo four\r\n" + PROMPT.encode()

        # Case-sensitive --grep
        sock = self.connection([payload])
        stdout = io.StringIO()
        with patch.object(telnet.socket, "create_connection", return_value=sock), \
                contextlib.redirect_stdout(stdout):
            code = telnet.main(["--grep", "err", "127.0.0.1", "cmd"])
        self.assertEqual((code, stdout.getvalue()), (0, "err three\n"))

        # Case-insensitive --grep -i
        sock_i = self.connection([payload])
        stdout_i = io.StringIO()
        with patch.object(telnet.socket, "create_connection", return_value=sock_i), \
                contextlib.redirect_stdout(stdout_i):
            code_i = telnet.main(["--grep", "err", "-i", "127.0.0.1", "cmd"])
        self.assertEqual((code_i, stdout_i.getvalue()), (0, "ERR two\nerr three\n"))

        # 0-match emits stderr diagnostic
        sock_0 = self.connection([b"cmd\r\na\r\nb\r\nc\r\n" + PROMPT.encode()])
        stdout_0, stderr_0 = io.StringIO(), io.StringIO()
        with patch.object(telnet.socket, "create_connection", return_value=sock_0), \
                contextlib.redirect_stdout(stdout_0), contextlib.redirect_stderr(stderr_0):
            code_0 = telnet.main(["--grep", "zzz", "127.0.0.1", "cmd"])
        self.assertEqual((code_0, stdout_0.getvalue()), (0, ""))
        self.assertIn("--grep matched 0 of 3 lines", stderr_0.getvalue())

        # Multi-command --grep retains only matching command header
        sock_m = self.connection([
            b"c1\r\nalpha\r\n" + PROMPT.encode(),
            b"c2\r\nbeta target\r\n" + PROMPT.encode(),
        ])
        stdout_m = io.StringIO()
        with patch.object(telnet.socket, "create_connection", return_value=sock_m), \
                contextlib.redirect_stdout(stdout_m):
            code_m = telnet.main(["--grep", "target", "127.0.0.1", "-c", "c1", "-c", "c2"])
        self.assertEqual((code_m, stdout_m.getvalue()), (0, "beta target\n"))

        sock_mh = self.connection([
            b"c1\r\nalpha\r\n" + PROMPT.encode(),
            b"c2\r\nbeta target\r\n" + PROMPT.encode(),
        ])
        stdout_mh = io.StringIO()
        with patch.object(telnet.socket, "create_connection", return_value=sock_mh), \
                contextlib.redirect_stdout(stdout_mh):
            code_mh = telnet.main(["--headers", "--grep", "target", "127.0.0.1", "-c", "c1", "-c", "c2"])
        self.assertEqual((code_mh, stdout_mh.getvalue()), (0, "==> [2/2] c2\nbeta target\n"))

        # --head / --tail / combined --head --tail
        five_lines = b"cmd\r\nL1\r\nL2\r\nL3\r\nL4\r\nL5\r\n" + PROMPT.encode()
        for flags, expected in (
            (["--head", "2"], "L1\nL2\n"),
            (["--tail", "2"], "L4\nL5\n"),
            (["--head", "1", "--tail", "1"], "L1\n... [3 lines omitted] ...\nL5\n"),
            (["--head", "3", "--tail", "3"], "L1\nL2\nL3\nL4\nL5\n"),
            (["--head", "0"], ""),
            (["--tail", "0"], ""),
        ):
            with self.subTest(flags=flags):
                sock_ht = self.connection([five_lines])
                out_ht = io.StringIO()
                with patch.object(telnet.socket, "create_connection", return_value=sock_ht), \
                        contextlib.redirect_stdout(out_ht):
                    c_ht = telnet.main([*flags, "127.0.0.1", "cmd"])
                self.assertEqual((c_ht, out_ht.getvalue()), (0, expected))

    def test_cli_output_bounding_spill_file_utf8_boundary_output_reuse_and_full(self):
        # Default 200-line bound triggers auto-spill temp file
        lines_250 = "".join(f"line-{i:03d}\n" for i in range(250))
        sock = self.connection([b"cmd\r\n" + lines_250.replace("\n", "\r\n").encode() + PROMPT.encode()])
        stdout = io.StringIO()
        with patch.object(telnet.socket, "create_connection", return_value=sock), \
                contextlib.redirect_stdout(stdout):
            code = telnet.main(["127.0.0.1", "cmd"])
        self.assertEqual(code, 0)
        out = stdout.getvalue()
        spill = self._cleanup_spill(out)
        self.assertIn("showing head/tail of 250 lines", out)
        self.assertIn("line-000\n", out)
        self.assertIn("line-249\n", out)
        self.assertNotIn("line-125\n", out)
        self.assertEqual(spill.read_text(encoding="utf-8"), lines_250)

        # Default 16384-byte bound triggers even with <= 200 lines
        lines_20_big = "".join(f"{i:02d}-" + ("a" * 997) + "\n" for i in range(20))
        sock_b = self.connection([b"cmd\r\n" + lines_20_big.replace("\n", "\r\n").encode() + PROMPT.encode()])
        stdout_b = io.StringIO()
        with patch.object(telnet.socket, "create_connection", return_value=sock_b), \
                contextlib.redirect_stdout(stdout_b):
            code_b = telnet.main(["127.0.0.1", "cmd"])
        self.assertEqual(code_b, 0)
        out_b = stdout_b.getvalue()
        spill_b = self._cleanup_spill(out_b)
        self.assertIn("showing head/tail of 20 lines", out_b)
        self.assertEqual(spill_b.read_text(encoding="utf-8"), lines_20_big)

        # Single huge multi-byte UTF-8 line truncated cleanly on UTF-8 byte boundary
        huge_utf8 = "中" * 4000  # 12000 UTF-8 bytes, 1 line
        sock_u = self.connection([b"cmd\r\n" + huge_utf8.encode("utf-8") + PROMPT.encode()])
        stdout_u = io.StringIO()
        with patch.object(telnet.socket, "create_connection", return_value=sock_u), \
                contextlib.redirect_stdout(stdout_u):
            code_u = telnet.main(["--max-bytes", "2048", "127.0.0.1", "cmd"])
        self.assertEqual(code_u, 0)
        out_u = stdout_u.getvalue()
        spill_u = self._cleanup_spill(out_u)
        self.assertIn("showing head/tail of 1 lines (12000 bytes)", out_u)
        out_u.encode("utf-8")  # valid UTF-8
        self.assertEqual(spill_u.read_text(encoding="utf-8"), huge_utf8)

        # --output reuses specified file without creating a second spill file
        with tempfile.TemporaryDirectory() as directory:
            out_path = Path(directory) / "saved.log"
            sock_o = self.connection([b"cmd\r\n" + lines_250.replace("\n", "\r\n").encode() + PROMPT.encode()])
            stdout_o = io.StringIO()
            with patch.object(telnet.socket, "create_connection", return_value=sock_o), \
                    patch.object(telnet.tempfile, "NamedTemporaryFile") as ntf, \
                    contextlib.redirect_stdout(stdout_o):
                code_o = telnet.main(["--max-lines", "10", "--output", str(out_path), "127.0.0.1", "cmd"])
            self.assertEqual(code_o, 0)
            ntf.assert_not_called()
            self.assertIn(f"full output saved to {out_path}]", stdout_o.getvalue())
            self.assertEqual(out_path.read_text(encoding="utf-8"), lines_250)

        # --full bypasses bounding without creating spill files
        sock_f = self.connection([b"cmd\r\n" + lines_250.replace("\n", "\r\n").encode() + PROMPT.encode()])
        stdout_f = io.StringIO()
        with patch.object(telnet.socket, "create_connection", return_value=sock_f), \
                patch.object(telnet.tempfile, "NamedTemporaryFile") as ntf_f, \
                contextlib.redirect_stdout(stdout_f):
            code_f = telnet.main(["--full", "127.0.0.1", "cmd"])
        self.assertEqual(code_f, 0)
        ntf_f.assert_not_called()
        self.assertEqual(stdout_f.getvalue(), lines_250)

    def test_stream_incompatible_flags_rejected_before_io_and_stream_alone_unbounded(self):
        for bad_flags in (
            ["--grep", "err"],
            ["--head", "5"],
            ["--tail", "5"],
            ["--max-lines", "50"],
            ["--max-bytes", "500"],
        ):
            with self.subTest(bad_flags=bad_flags):
                stderr = io.StringIO()
                with patch.object(telnet.socket, "create_connection") as connect, \
                        contextlib.redirect_stderr(stderr):
                    code = telnet.main(["--stream", *bad_flags, "127.0.0.1", "cmd"])
                self.assertEqual(code, 1)
                self.assertIn("nothing sent", stderr.getvalue())
                connect.assert_not_called()

        lines_250 = "".join(f"line-{i:03d}\n" for i in range(250))
        sock = self.connection([b"cmd\r\n" + lines_250.replace("\n", "\r\n").encode() + PROMPT.encode()])
        stdout = io.StringIO()
        with patch.object(telnet.socket, "create_connection", return_value=sock), \
                patch.object(telnet.tempfile, "NamedTemporaryFile") as ntf, \
                contextlib.redirect_stdout(stdout):
            code = telnet.main(["--stream", "127.0.0.1", "cmd"])
        self.assertEqual(code, 0)
        ntf.assert_not_called()
        self.assertEqual(stdout.getvalue(), lines_250)

    def test_headers_and_continue_on_error(self):
        # Single command with --headers
        sock1 = self.connection([b"help\r\nok\r\n" + PROMPT.encode()])
        stdout1 = io.StringIO()
        with patch.object(telnet.socket, "create_connection", return_value=sock1), \
                contextlib.redirect_stdout(stdout1):
            code1 = telnet.main(["--headers", "127.0.0.1", "help"])
        self.assertEqual((code1, stdout1.getvalue()), (0, "==> [1/1] help\nok\n"))

        # Multi-command header adds leading newline if previous output lacked trailing newline
        sock_nl = self.connection([
            b"cmd1\r\nno_nl" + PROMPT.encode(),
            b"cmd2\r\nok\r\n" + PROMPT.encode(),
        ])
        stdout_nl = io.StringIO()
        with patch.object(telnet.socket, "create_connection", return_value=sock_nl), \
                contextlib.redirect_stdout(stdout_nl):
            code_nl = telnet.main(["--headers", "127.0.0.1", "-c", "cmd1", "-c", "cmd2"])
        self.assertEqual((code_nl, stdout_nl.getvalue()), (0, "==> [1/2] cmd1\nno_nl\n==> [2/2] cmd2\nok\n"))

        # --continue-on-error executes remaining commands and still returns 3
        sock_ce = self.connection([
            b"badcmd\r\n[sh]command not found.\r\n" + PROMPT.encode(),
            b"cmd2\r\nok2\r\n" + PROMPT.encode(),
            b"cmd3\r\nok3\r\n" + PROMPT.encode(),
        ])
        stdout_ce, stderr_ce = io.StringIO(), io.StringIO()
        with patch.object(telnet.socket, "create_connection", return_value=sock_ce), \
                contextlib.redirect_stdout(stdout_ce), contextlib.redirect_stderr(stderr_ce):
            code_ce = telnet.main(["--continue-on-error", "127.0.0.1", "-c", "badcmd", "-c", "cmd2", "-c", "cmd3"])
        self.assertEqual(code_ce, 3)
        self.assertEqual(
            stdout_ce.getvalue(),
            "[sh]command not found.\nok2\nok3\n",
        )
        self.assertIn("shell error on 'badcmd'", stderr_ce.getvalue())
        self.assertEqual(
            [c.args[0] for c in sock_ce.sendall.call_args_list],
            [b"root\n", b"root\n", b"badcmd\n", b"cmd2\n", b"cmd3\n"],
        )

        sock_ce_h = self.connection([
            b"badcmd\r\n[sh]command not found.\r\n" + PROMPT.encode(),
            b"cmd2\r\nok2\r\n" + PROMPT.encode(),
            b"cmd3\r\nok3\r\n" + PROMPT.encode(),
        ])
        stdout_ce_h, stderr_ce_h = io.StringIO(), io.StringIO()
        with patch.object(telnet.socket, "create_connection", return_value=sock_ce_h), \
                contextlib.redirect_stdout(stdout_ce_h), contextlib.redirect_stderr(stderr_ce_h):
            code_ce_h = telnet.main(["--continue-on-error", "--headers", "127.0.0.1", "-c", "badcmd", "-c", "cmd2", "-c", "cmd3"])
        self.assertEqual(code_ce_h, 3)
        self.assertEqual(
            stdout_ce_h.getvalue(),
            "==> [1/3] badcmd\n[sh]command not found.\n==> [2/3] cmd2\nok2\n==> [3/3] cmd3\nok3\n",
        )

    def test_tail_option_merging_after_ip_and_cmd(self):
        args = telnet.parse_cli_args([
            "192.168.5.102",
            "-c",
            "cmd",
            "--timeout",
            "60",
            "--port",
            "2323",
            "--user",
            "admin",
            "--max-lines",
            "50",
            "--idle-timeout",
            "5",
        ])
        self.assertEqual(args.ip, "192.168.5.102")
        self.assertEqual(args.cmd, ["cmd"])
        self.assertEqual(args.command_timeout, 60.0)
        self.assertEqual(args.port, 2323)
        self.assertEqual(args.user, "admin")
        self.assertEqual(args.max_lines, 50)
        self.assertEqual(args.idle_timeout, 5.0)
        self.assertEqual(args.command, [])

        args_split = telnet.parse_cli_args([
            "-c",
            "cmd1",
            "192.168.5.102",
            "-c",
            "cmd2",
            "--grep",
            "err",
            "-i",
            "--full",
            "--continue-on-error",
            "--no-headers",
        ])
        self.assertEqual(args_split.cmd, ["cmd1", "cmd2"])
        self.assertEqual(args_split.grep, "err")
        self.assertTrue(args_split.ignore_case)
        self.assertTrue(args_split.full)
        self.assertTrue(args_split.continue_on_error)
        self.assertIs(args_split.headers, False)

        # Conflicting --shell before and after IP still fails
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                telnet.parse_cli_args(["--shell", "raw", "127.0.0.1", "-c", "cmd", "--shell", "ttinyshell"])
        self.assertEqual(ctx.exception.code, 2)


if __name__ == "__main__":
    unittest.main()

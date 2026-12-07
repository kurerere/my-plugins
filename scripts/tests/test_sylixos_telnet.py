import contextlib
import importlib.util
import io
from pathlib import Path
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
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [1.0, 1.0])
        self.assertEqual(stdout.getvalue(), "up 1s\n")
        self.assertEqual(stderr.getvalue(), "")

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
        sleep.assert_called_once_with(0.6)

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


if __name__ == "__main__":
    unittest.main()

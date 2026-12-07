import argparse
import codecs
from contextlib import ExitStack
from enum import Enum
import math
import os
import re
import shutil
import socket
import sys
import tempfile
import time
from typing import NamedTuple


DEFAULT_CONNECT_TIMEOUT = 10.0
DEFAULT_LOGIN_TIMEOUT = 10.0
DEFAULT_PROMPT_TIMEOUT = 10.0
DEFAULT_COMMAND_TIMEOUT = 30.0
RECEIVE_SIZE = 65536
PROMPT_WINDOW = 4096
LOGIN_PROMPT = re.compile(r"(?m)^[^\r\n]{0,1024}(?:#|=>)[ \t]*\Z")
CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
TINY_SHELL_TOKENS = re.compile(r'"(?:[^"\\]|\\.)*"|(?P<operator>&&|\|\||<<|\$\(|[|&;^`"\'])')
ANSI_CSI_RE = re.compile(r"\x1b\[[0-9;]*[a-zA-Z]")
SHELL_ERROR_LINE_RE = re.compile(
    r"^(?:\[sh\](?:command not found\.?|can not process redirect.*|syntax error.*)|can not process redirect.*)$"
)


class ShellMode(str, Enum):
    TTINYSHELL = "ttinyshell"
    RAW = "raw"


class ReceiveResult(NamedTuple):
    output: str
    status: str
    error: str = ""
    matched_text: str = ""


class _SessionFailure(Exception):
    def __init__(self, stage, error):
        super().__init__(str(error))
        self.stage = stage
        self.error = error


class _WaitReadyTimeoutError(TimeoutError):
    pass


def positive_timeout(value):
    try:
        timeout = float(value)
    except (TypeError, ValueError) as error:
        raise argparse.ArgumentTypeError(f"invalid timeout: {value}") from error
    if not math.isfinite(timeout) or timeout <= 0:
        raise argparse.ArgumentTypeError("timeout must be finite and greater than zero")
    return timeout


def validate_wait_ready(value):
    if isinstance(value, bool):
        raise ValueError("wait-ready must be a non-negative finite number")
    try:
        seconds = float(value)
    except (TypeError, ValueError) as error:
        raise ValueError(f"invalid wait-ready: {value}") from error
    if not math.isfinite(seconds) or seconds < 0:
        raise ValueError("wait-ready must be finite and greater than or equal to zero")
    return seconds


def non_negative_timeout(value):
    try:
        return validate_wait_ready(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def resolve_shell_mode(shell_mode="ttinyshell", ttinyshell=None):
    try:
        mode = ShellMode(shell_mode)
    except ValueError as error:
        raise ValueError(f"unsupported shell mode: {shell_mode!r}") from error
    if ttinyshell is None:
        return mode
    if not isinstance(ttinyshell, bool):
        raise ValueError("ttinyshell must be a boolean or None")
    if not ttinyshell:
        return ShellMode.RAW
    if mode is ShellMode.RAW:
        raise ValueError("conflicting shell_mode='raw' and ttinyshell=True")
    return ShellMode.TTINYSHELL


def resolve_commands(command=None, commands=None):
    if commands is not None:
        if isinstance(commands, str):
            raise ValueError("commands must be a sequence of command strings")
        command_list = list(commands)
        if command is not None and (isinstance(command, str) or len(command) > 0):
            raise ValueError("cannot combine positional command with -c/--cmd")
        if not command_list:
            raise ValueError("missing command: provide a positional command or at least one -c/--cmd")
        for item in command_list:
            if not isinstance(item, str):
                raise ValueError("each command must be a string")
        return command_list
    if command is None:
        raise ValueError("missing command: provide a positional command or at least one -c/--cmd")
    if isinstance(command, str):
        return [command]
    items = list(command)
    if not items:
        raise ValueError("missing command: provide a positional command or at least one -c/--cmd")
    return [" ".join(items)]


def detect_shell_error(text):
    for raw_line in text.splitlines():
        cleaned = ANSI_CSI_RE.sub("", raw_line).strip()
        if cleaned and SHELL_ERROR_LINE_RE.match(cleaned):
            return cleaned
    return None


def validate_command(text, shell_mode=ShellMode.TTINYSHELL):
    if isinstance(shell_mode, bool):
        mode = ShellMode.TTINYSHELL if shell_mode else ShellMode.RAW
    else:
        mode = ShellMode(shell_mode)
    if not text.strip() or CONTROL_CHARS.search(text):
        raise ValueError("expected one non-empty command line without control characters; upload scripts or files instead")
    if mode is ShellMode.TTINYSHELL:
        for match in TINY_SHELL_TOKENS.finditer(text):
            token = match["operator"]
            if not token:
                continue
            if token in ("&&", "||", ";"):
                raise ValueError(
                    f"unsupported operator {token!r} in ttinyShell mode; "
                    'use -c "<cmd1>" -c "<cmd2>" (or separate calls), or --raw for POSIX shells'
                )
            if token == "&" and "2>&1" in text:
                raise ValueError(
                    "unsupported redirect '2>&1' in ttinyShell mode; "
                    "use 8>/abs/path for SylixOS stderr redirection, or --raw for POSIX shells"
                )
            if token == "'":
                raise ValueError(
                    "unsupported single quote \"'\" in ttinyShell mode; "
                    'use double quotes "..." instead, or --raw for POSIX shells'
                )
            if token == '"':
                raise ValueError("unclosed double quote '\"' in ttinyShell mode")
            raise ValueError(
                f"unsupported syntax in ttinyShell mode: {token!r}; "
                "use separate calls, upload a script, or pass --raw for POSIX shells"
            )
        if text.rstrip().endswith("\\"):
            raise ValueError("line continuation is not supported in ttinyShell mode")


def recv_until(sock, pattern, timeout, on_text=None, prompt_prefix=None):
    pattern = re.compile(pattern)
    deadline = time.monotonic() + timeout
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    chunks = []
    pending = ""
    status, error = "timeout", ""
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            sock.settimeout(remaining)
            data = sock.recv(RECEIVE_SIZE)
        except socket.timeout:
            break
        except OSError as failure:
            status, error = "error", str(failure)
            break
        if not data:
            status = "closed"
            break
        text = decoder.decode(data)
        if on_text is None:
            chunks.append(text)
        pending += text
        match = pattern.search(pending)
        if match:
            if on_text is not None:
                on_text(pending[:match.start()])
            return ReceiveResult("".join(chunks), "matched", matched_text=match.group(0))
        cut = max(pending.rfind("\n") + 1, len(pending) - PROMPT_WINDOW)
        if on_text is not None and prompt_prefix:
            cut = len(pending)
            start = pending.rfind(prompt_prefix[0])
            if start >= 0:
                candidate = pending[start:]
                if "\n" not in candidate and len(candidate) <= PROMPT_WINDOW and (
                    prompt_prefix.startswith(candidate) or candidate.startswith(prompt_prefix)
                ):
                    cut = start
        if cut > 0:
            if on_text is not None:
                on_text(pending[:cut])
            pending = pending[cut:]
    tail = decoder.decode(b"", final=True)
    if on_text is not None:
        on_text(pending + tail)
        return ReceiveResult("", status, error)
    chunks.append(tail)
    return ReceiveResult("".join(chunks), status, error)


def wait_for(sock, pattern, timeout, description):
    result = recv_until(sock, pattern, timeout)
    if result.status == "timeout":
        raise TimeoutError(f"timed out waiting for {description} after {timeout:g}s")
    if result.status == "closed":
        raise ConnectionError(f"connection closed while waiting for {description}")
    if result.status == "error":
        raise ConnectionError(f"receive failed while waiting for {description}: {result.error}")
    return result.output


def shell_prompt(login_output):
    prompt = login_output.split("\n")[-1].rstrip("\r \t")
    sylixos = re.fullmatch(r"(\[[^:\]\r\n]+:)[^\r\n]*(\]#)", prompt)
    if sylixos:
        return (re.compile(re.escape(sylixos[1]) + r"[^\r\n]{0,2048}" + re.escape(sylixos[2]) + r"[ \t]*\Z"), sylixos[1])
    return re.compile(re.escape(prompt) + r"[ \t]*\Z"), prompt


class CommandOutput:
    ERROR_LINE_LIMIT = 1024

    def __init__(self, command, sinks, live=False, prompt_fragment=False):
        self.command = command
        self.sinks = sinks
        self.live = live
        self.first = ""
        self.first_done = False
        self.prompt_fragment = prompt_fragment
        self.carriage = ""
        self.last_flush = 0.0
        self._error_line = ""
        self.shell_error = None

    def _scan_shell_error(self, text):
        if self.shell_error is not None or not text:
            return
        start = 0
        while True:
            newline = text.find("\n", start)
            if newline == -1:
                tail = text[start:]
                if len(self._error_line) < self.ERROR_LINE_LIMIT:
                    self._error_line += tail[: self.ERROR_LINE_LIMIT - len(self._error_line)]
                break
            if len(self._error_line) < self.ERROR_LINE_LIMIT:
                piece = text[start:newline]
                self._error_line += piece[: self.ERROR_LINE_LIMIT - len(self._error_line)]
            detected = detect_shell_error(self._error_line)
            self._error_line = ""
            if detected is not None:
                self.shell_error = detected
                return
            start = newline + 1

    def write(self, text):
        for sink in self.sinks:
            sink.write(text)
        self._scan_shell_error(text)
        now = time.monotonic()
        if self.live or now - self.last_flush >= .1:
            for sink in self.sinks:
                sink.flush()
            self.last_flush = now

    def feed(self, text):
        text = self.carriage + text
        self.carriage = "\r" if text.endswith("\r") else ""
        if self.carriage:
            text = text[:-1]
        text = text.replace("\r\n", "\n")
        if not self.first_done:
            self.first += text
            line, separator, rest = self.first.partition("\n")
            if separator:
                self.first_done = True
                echo = line == self.command or (self.prompt_fragment and line.lstrip(" \t") == self.command)
                text = rest if echo else self.first
                self.first = ""
            elif len(self.first) > len(self.command) + 1:
                self.first_done = True
                text, self.first = self.first, ""
            else:
                return
        if text:
            self.write(text)

    def finish(self):
        if self.first or self.carriage:
            self.write(self.first + self.carriage)
            self.first, self.carriage = "", ""
        if self._error_line and self.shell_error is None:
            self.shell_error = detect_shell_error(self._error_line)
        self._error_line = ""
        for sink in self.sinks:
            sink.flush()


def _open_authenticated_session(ip, port, user, password, timeouts, wait_ready):
    resolved_password = os.environ.get("SYLIXOS_PASSWORD", "root") if password is None else password
    deadline = time.monotonic() + wait_ready if wait_ready > 0 else None
    remaining = wait_ready
    while True:
        sock = None
        stage = "TCP connect"
        try:
            connect_timeout = timeouts["connect"]
            login_timeout = timeouts["login"]
            prompt_timeout = timeouts["prompt"]
            if deadline is not None:
                budget = max(remaining, 0.001)
                connect_timeout = min(connect_timeout, budget)
                login_timeout = min(login_timeout, budget)
                prompt_timeout = min(prompt_timeout, budget)
            sock = socket.create_connection((ip, port), timeout=connect_timeout)
            stage = "login"
            wait_for(sock, r"login:", login_timeout, "login prompt")
            sock.sendall(user.encode("utf-8") + b"\n")
            wait_for(sock, r"[Pp]assword:", login_timeout, "password prompt")
            sock.sendall(resolved_password.encode("utf-8") + b"\n")
            stage = "shell prompt"
            login_output = wait_for(sock, LOGIN_PROMPT, prompt_timeout, "shell prompt after login")
            return sock, login_output
        except (TimeoutError, socket.timeout, OSError) as error:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
            if deadline is None:
                raise _SessionFailure(stage, error) from error
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise _WaitReadyTimeoutError(error) from error
            delay = min(1.0, remaining)
            time.sleep(delay)
            remaining = max(0.001, remaining - delay)


def _run_commands(sock, command_list, pattern, prefix, prompt_fragment, timeouts, sinks, stream, fail_on_shell_error):
    for command_text in command_list:
        writer = CommandOutput(command_text, sinks, live=stream, prompt_fragment=prompt_fragment)
        sock.sendall(command_text.encode("utf-8") + b"\n")
        try:
            result = recv_until(sock, pattern, timeouts["command"], on_text=writer.feed, prompt_prefix=prefix)
        finally:
            writer.finish()
        if result.status != "matched":
            if result.status == "timeout":
                reason = f"command output timed out after {timeouts['command']:g}s"
            elif result.status == "closed":
                reason = "connection closed before shell prompt"
            else:
                reason = f"receive failed: {result.error}"
            print(f"telnet_runner: {reason}; remote command result is unknown", file=sys.stderr)
            return 2 if result.status == "timeout" else 1
        if fail_on_shell_error and writer.shell_error is not None:
            print(f"telnet_runner: shell error on {command_text!r}: {writer.shell_error}", file=sys.stderr)
            return 3
        prompt_fragment = not result.matched_text.endswith((" ", "\t"))
    return 0


def run_telnet(ip, command=None, timeouts=None, port=23, stream=False, output_path=None, user="root", password=None,
               ttinyshell=None, log_only=False, shell_mode="ttinyshell", commands=None,
               fail_on_shell_error=True, wait_ready=0.0):
    effective_timeouts = {
        "connect": DEFAULT_CONNECT_TIMEOUT,
        "login": DEFAULT_LOGIN_TIMEOUT,
        "prompt": DEFAULT_PROMPT_TIMEOUT,
        "command": DEFAULT_COMMAND_TIMEOUT,
    }
    if timeouts is not None:
        effective_timeouts.update(timeouts)

    try:
        mode = resolve_shell_mode(shell_mode=shell_mode, ttinyshell=ttinyshell)
        wait_seconds = validate_wait_ready(wait_ready)
        command_list = resolve_commands(command=command, commands=commands)
        for command_text in command_list:
            validate_command(command_text, mode)
        if log_only and (output_path is None or stream):
            raise ValueError("--log-only requires --output and cannot be combined with --stream")
    except ValueError as error:
        print(f"telnet_runner: {error}; nothing sent", file=sys.stderr)
        return 1

    stage = "local output"
    try:
        with ExitStack() as stack:
            sinks = []
            log = None
            capture = None
            if output_path is not None:
                log = stack.enter_context(open(output_path, "w+", encoding="utf-8", newline=""))
            if stream:
                sinks.append(sys.stdout)
                if log is not None:
                    sinks.append(log)
            else:
                capture = log if log is not None else stack.enter_context(
                    tempfile.SpooledTemporaryFile(max_size=1024 * 1024, mode="w+", encoding="utf-8", newline=""))
                sinks.append(capture)

            sock, login_output = _open_authenticated_session(
                ip, port, user, password, effective_timeouts, wait_seconds
            )
            stack.enter_context(sock)
            stage = "command"
            prompt_fragment = not login_output.endswith((" ", "\t"))
            pattern, prefix = shell_prompt(login_output)
            try:
                return _run_commands(
                    sock,
                    command_list,
                    pattern,
                    prefix,
                    prompt_fragment,
                    effective_timeouts,
                    sinks,
                    stream,
                    fail_on_shell_error,
                )
            finally:
                if capture is not None and not log_only:
                    capture.seek(0)
                    shutil.copyfileobj(capture, sys.stdout)
                    sys.stdout.flush()
    except _WaitReadyTimeoutError as error:
        print(f"Telnet timeout (wait-ready): {error}", file=sys.stderr)
        return 2
    except _SessionFailure as failure:
        if isinstance(failure.error, (TimeoutError, socket.timeout)):
            print(f"Telnet timeout ({failure.stage}): {failure.error}", file=sys.stderr)
            return 2
        print(f"Telnet error ({failure.stage}): {failure.error}", file=sys.stderr)
        return 1
    except (TimeoutError, socket.timeout) as error:
        print(f"Telnet timeout ({stage}): {error}", file=sys.stderr)
        return 2
    except OSError as error:
        print(f"Telnet error ({stage}): {error}", file=sys.stderr)
        return 1


class _SetShellMode(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        setattr(namespace, self.dest, values)
        setattr(namespace, "_shell_explicit", True)


def make_parser(include_ip=True):
    parser = argparse.ArgumentParser(
        description=(
            "Send one or more commands sequentially through a single SylixOS Telnet session. "
            "ttinyShell safety checks are enforced by default; use --raw for POSIX shells."
        )
    )
    parser.add_argument(
        "--port",
        type=int,
        default=23,
        help="Telnet port (default: 23)",
    )
    parser.add_argument(
        "--connect-timeout",
        type=positive_timeout,
        default=DEFAULT_CONNECT_TIMEOUT,
        help=f"TCP connection timeout in seconds (default: {DEFAULT_CONNECT_TIMEOUT:g})",
    )
    parser.add_argument(
        "--login-timeout",
        type=positive_timeout,
        default=DEFAULT_LOGIN_TIMEOUT,
        help=f"Each login prompt timeout in seconds (default: {DEFAULT_LOGIN_TIMEOUT:g})",
    )
    parser.add_argument(
        "--prompt-timeout",
        type=positive_timeout,
        default=DEFAULT_PROMPT_TIMEOUT,
        help=f"Shell prompt timeout in seconds (default: {DEFAULT_PROMPT_TIMEOUT:g})",
    )
    parser.add_argument(
        "-t",
        "--timeout",
        "--command-timeout",
        dest="command_timeout",
        type=positive_timeout,
        default=DEFAULT_COMMAND_TIMEOUT,
        help=(
            "command output timeout in seconds; this does not stop the remote command "
            f"(default: {DEFAULT_COMMAND_TIMEOUT:g})"
        ),
    )
    parser.add_argument(
        "--wait-ready",
        type=non_negative_timeout,
        default=0.0,
        metavar="SECONDS",
        help="retry connect, login, and initial shell prompt for up to SECONDS (default: 0)",
    )
    parser.add_argument(
        "-u",
        "--user",
        default=os.environ.get("SYLIXOS_USER", "root"),
        help="login user (default: $SYLIXOS_USER or root); password comes from $SYLIXOS_PASSWORD, default root",
    )
    parser.add_argument("--stream", action="store_true", help="print command output as it arrives")
    parser.add_argument("--output", type=str, help="save command output to a local UTF-8 file (overwrite)")
    parser.add_argument(
        "--shell",
        choices=("ttinyshell", "raw"),
        default="ttinyshell",
        action=_SetShellMode,
        help="shell safety mode (default: ttinyshell)",
    )
    parser.add_argument(
        "--raw",
        action="store_true",
        help="alias for --shell raw; bypass ttinyShell operator checks",
    )
    parser.add_argument(
        "--ttinyshell",
        action="store_true",
        help="backward-compatible alias for --shell ttinyshell (default)",
    )
    parser.add_argument(
        "--no-fail-on-shell-error",
        action="store_false",
        dest="fail_on_shell_error",
        default=True,
        help="do not return exit code 3 when ttinyShell reports a command/syntax error",
    )
    parser.add_argument("--log-only", action="store_true",
                        help="save output without writing it to stdout; requires --output and excludes --stream")
    parser.add_argument(
        "-c",
        "--cmd",
        action="append",
        dest="cmd",
        default=None,
        metavar="COMMAND",
        help="execute COMMAND sequentially in one session (repeatable; mutually exclusive with positional command)",
    )
    if include_ip:
        parser.add_argument("ip", help="SylixOS board IPv4 address")
    parser.add_argument(
        "command", nargs=argparse.REMAINDER, help="one non-empty line, preferably passed as a single host argument"
    )
    return parser


def parse_cli_args(argv=None):
    parser = make_parser()
    args = parser.parse_args(argv)
    if args.cmd is None and args.command and (
        args.command[0] in ("-c", "--cmd") or args.command[0].startswith("--cmd=")
    ):
        tail_parser = make_parser(include_ip=False)
        tail = tail_parser.parse_args(args.command)
        args.cmd = tail.cmd
        args.command = tail.command
        args.raw = args.raw or tail.raw
        args.ttinyshell = args.ttinyshell or tail.ttinyshell
        args.stream = args.stream or tail.stream
        args.log_only = args.log_only or tail.log_only
        args.fail_on_shell_error = args.fail_on_shell_error and tail.fail_on_shell_error
        if tail.output is not None:
            args.output = tail.output
        if tail.wait_ready:
            args.wait_ready = tail.wait_ready
        if getattr(tail, "_shell_explicit", False):
            if getattr(args, "_shell_explicit", False) and args.shell != tail.shell:
                parser.error(f"conflicting --shell values: {args.shell} and {tail.shell}")
            args.shell = tail.shell
            args._shell_explicit = True

    if args.raw and args.ttinyshell:
        parser.error("argument --ttinyshell: not allowed with argument --raw")
    if getattr(args, "_shell_explicit", False):
        if args.shell == "raw" and args.ttinyshell:
            parser.error("argument --ttinyshell: not allowed with --shell raw")
        if args.shell == "ttinyshell" and args.raw:
            parser.error("argument --raw: not allowed with --shell ttinyshell")
    args.shell = "raw" if (args.raw or args.shell == "raw") else "ttinyshell"
    return args


def main(argv=None):
    args = parse_cli_args(argv)
    return run_telnet(
        args.ip,
        args.command,
        {
            "connect": args.connect_timeout,
            "login": args.login_timeout,
            "prompt": args.prompt_timeout,
            "command": args.command_timeout,
        },
        port=args.port,
        stream=args.stream,
        output_path=args.output,
        user=args.user,
        log_only=args.log_only,
        shell_mode=args.shell,
        commands=args.cmd,
        fail_on_shell_error=args.fail_on_shell_error,
        wait_ready=args.wait_ready,
    )


if __name__ == "__main__":
    sys.exit(main())

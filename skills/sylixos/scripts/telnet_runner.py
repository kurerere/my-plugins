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
DEFAULT_MAX_LINES = 200
DEFAULT_MAX_BYTES = 16384
BACKOFF_STEPS = (0.2, 0.5, 1.0)
RECEIVE_SIZE = 65536
PROMPT_WINDOW = 4096
LOGIN_PROMPT = re.compile(r"(?m)^[^\r\n]{0,1024}(?:#|=>)[ \t]*\Z")
CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
TINY_SHELL_TOKENS = re.compile(r'"(?:[^"\\]|\\.)*"|(?P<operator>&&|\|\||<<|\$\(|[|&;^`"\'])')
PIPE_COMMAND_RE = re.compile(r"^\s*(?:\S+/)?pipe(?:\s|$)")
ANSI_CSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
ANSI_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
HEADER_LINE_RE = re.compile(r"^==> \[\d+/\d+\] .*\r?\n?$")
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


def validate_positive_timeout(value):
    if isinstance(value, bool):
        raise ValueError("timeout must be finite and greater than zero")
    try:
        timeout = float(value)
    except (TypeError, ValueError) as error:
        raise ValueError(f"invalid timeout: {value}") from error
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be finite and greater than zero")
    return timeout


def positive_timeout(value):
    try:
        return validate_positive_timeout(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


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


def validate_non_negative_int(value, name="value"):
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a non-negative integer")
    try:
        if isinstance(value, float):
            raise ValueError(f"{name} must be a non-negative integer")
        parsed = int(value)
    except (TypeError, ValueError) as error:
        raise ValueError(f"invalid {name}: {value}") from error
    if parsed < 0:
        raise ValueError(f"{name} must be a non-negative integer")
    return parsed


def non_negative_int(value):
    try:
        return validate_non_negative_int(value, "count")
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


def strip_ansi_sequences(text):
    text = ANSI_OSC_RE.sub("", text)
    return ANSI_CSI_RE.sub("", text)


def collapse_carriage_returns(text):
    text = text.replace("\r\n", "\n")
    if "\r" not in text:
        return text
    collapsed = []
    for line in text.split("\n"):
        if "\r" not in line:
            collapsed.append(line)
            continue
        chosen = ""
        for segment in line.split("\r"):
            if segment:
                chosen = segment
        collapsed.append(chosen)
    return "\n".join(collapsed)


def detect_shell_error(text):
    for raw_line in text.splitlines():
        cleaned = strip_ansi_sequences(raw_line).strip()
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
        is_pipe_cmd = bool(PIPE_COMMAND_RE.match(text))
        for match in TINY_SHELL_TOKENS.finditer(text):
            token = match["operator"]
            if not token:
                continue
            if token == "|":
                if is_pipe_cmd:
                    continue
                raise ValueError(
                    "unsupported pipe '|' in ttinyShell mode; "
                    "use 'pipe ... | ...' (@sylixos/binutils), local --grep/--head/--tail, or --raw for POSIX shells"
                )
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


class TelnetByteFilter:
    """Filter Telnet IAC commands and subnegotiations from raw socket bytes."""

    IAC = 0xFF
    DONT = 0xFE
    DO = 0xFD
    WONT = 0xFC
    WILL = 0xFB
    SB = 0xFA
    SE = 0xF0

    _STATE_DATA = 0
    _STATE_IAC = 1
    _STATE_NEGOTIATE = 2
    _STATE_SB = 3
    _STATE_SB_IAC = 4

    def __init__(self, sock=None):
        self._sock = sock
        self._state = self._STATE_DATA
        self._neg_cmd = 0

    def feed(self, data, sock=None):
        if not data:
            return b""
        if self._state == self._STATE_DATA and self.IAC not in data:
            return data

        out = bytearray()
        replies = bytearray()
        state = self._state
        neg_cmd = self._neg_cmd
        i = 0
        length = len(data)

        while i < length:
            if state == self._STATE_DATA:
                idx = data.find(self.IAC, i)
                if idx == -1:
                    out.extend(data[i:])
                    break
                if idx > i:
                    out.extend(data[i:idx])
                state = self._STATE_IAC
                i = idx + 1
            elif state == self._STATE_IAC:
                b = data[i]
                i += 1
                if b == self.IAC:
                    out.append(self.IAC)
                    state = self._STATE_DATA
                elif b in (self.WILL, self.WONT, self.DO, self.DONT):
                    neg_cmd = b
                    state = self._STATE_NEGOTIATE
                elif b == self.SB:
                    state = self._STATE_SB
                else:
                    state = self._STATE_DATA
            elif state == self._STATE_NEGOTIATE:
                opt = data[i]
                i += 1
                if neg_cmd == self.WILL:
                    replies.extend((self.IAC, self.DONT, opt))
                elif neg_cmd == self.DO:
                    replies.extend((self.IAC, self.WONT, opt))
                state = self._STATE_DATA
            elif state == self._STATE_SB:
                idx = data.find(self.IAC, i)
                if idx == -1:
                    break
                state = self._STATE_SB_IAC
                i = idx + 1
            elif state == self._STATE_SB_IAC:
                b = data[i]
                i += 1
                if b == self.SE:
                    state = self._STATE_DATA
                elif b == self.IAC:
                    state = self._STATE_SB
                else:
                    state = self._STATE_SB

        self._state = state
        self._neg_cmd = neg_cmd

        if replies:
            target = sock if sock is not None else self._sock
            sendall = getattr(target, "sendall", None)
            if callable(sendall):
                try:
                    sendall(bytes(replies))
                except OSError:
                    pass

        return bytes(out)


def recv_until(sock, pattern, timeout, on_text=None, prompt_prefix=None, idle_timeout=None):
    pattern = re.compile(pattern)
    now = time.monotonic()
    deadline = now + timeout
    last_activity = now
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    iac_filter = TelnetByteFilter(sock)
    chunks = []
    pending = ""
    status, error = "timeout", ""
    while True:
        now = time.monotonic()
        remaining = deadline - now
        if remaining <= 0:
            break
        if idle_timeout is not None:
            idle_remaining = (last_activity + idle_timeout) - now
            if idle_remaining <= 0:
                status = "idle_timeout"
                break
            wait_timeout = min(remaining, idle_remaining)
        else:
            idle_remaining = None
            wait_timeout = remaining
        try:
            sock.settimeout(wait_timeout)
            data = sock.recv(RECEIVE_SIZE)
        except socket.timeout:
            now2 = time.monotonic()
            if deadline - now2 <= 0:
                status = "timeout"
            elif idle_timeout is not None and (
                idle_remaining <= remaining or (last_activity + idle_timeout) <= now2
            ):
                status = "idle_timeout"
            else:
                status = "timeout"
            break
        except OSError as failure:
            status, error = "error", str(failure)
            break
        if not data:
            status = "closed"
            break
        last_activity = time.monotonic()
        filtered = iac_filter.feed(data, sock)
        if not filtered:
            continue
        text = decoder.decode(filtered)
        if not text:
            continue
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
        self.wrote_any = False
        self.last_char = ""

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
        if text:
            self.wrote_any = True
            self.last_char = text[-1]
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
    attempt = 0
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
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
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
            step = BACKOFF_STEPS[min(attempt, len(BACKOFF_STEPS) - 1)]
            attempt += 1
            delay = min(step, remaining)
            time.sleep(delay)
            remaining = max(0.001, remaining - delay)


def _run_commands(sock, command_list, pattern, prefix, prompt_fragment, timeouts, sinks, stream,
                  fail_on_shell_error, emit_headers=False, continue_on_error=False):
    total = len(command_list)
    prev_ends_with_newline = True
    shell_error_code = 0
    for idx, command_text in enumerate(command_list, start=1):
        if emit_headers:
            header = f"==> [{idx}/{total}] {command_text}\n"
            if idx > 1 and not prev_ends_with_newline:
                header = "\n" + header
            for sink in sinks:
                sink.write(header)
                if stream:
                    sink.flush()
            prev_ends_with_newline = True
        writer = CommandOutput(command_text, sinks, live=stream, prompt_fragment=prompt_fragment)
        sock.sendall(command_text.encode("utf-8") + b"\n")
        try:
            result = recv_until(
                sock,
                pattern,
                timeouts["command"],
                on_text=writer.feed,
                prompt_prefix=prefix,
                idle_timeout=timeouts.get("idle"),
            )
        finally:
            writer.finish()
        if writer.wrote_any:
            prev_ends_with_newline = writer.last_char == "\n"
        if result.status != "matched":
            if result.status == "idle_timeout":
                reason = f"command output idle for {timeouts['idle']:g}s"
            elif result.status == "timeout":
                reason = f"command output timed out after {timeouts['command']:g}s"
            elif result.status == "closed":
                reason = "connection closed before shell prompt"
            else:
                reason = f"receive failed: {result.error}"
            print(f"telnet_runner: {reason}; remote command result is unknown", file=sys.stderr)
            return 2 if result.status in ("timeout", "idle_timeout") else 1
        if fail_on_shell_error and writer.shell_error is not None:
            print(f"telnet_runner: shell error on {command_text!r}: {writer.shell_error}", file=sys.stderr)
            if not continue_on_error:
                return 3
            shell_error_code = 3
        prompt_fragment = not result.matched_text.endswith((" ", "\t"))
    return shell_error_code


def filter_grep(text, grep_re, headers_active=False):
    if not text:
        return ""
    lines = text.splitlines(keepends=True)
    matched_lines = []
    pending_header = None
    content_count = 0
    match_count = 0
    for line in lines:
        if headers_active and HEADER_LINE_RE.match(line):
            pending_header = line
            continue
        content_count += 1
        if grep_re.search(line.rstrip("\r\n")):
            if pending_header is not None:
                matched_lines.append(pending_header)
                pending_header = None
            matched_lines.append(line)
            match_count += 1
    if match_count == 0 and content_count > 0:
        print(f"telnet_runner: --grep matched 0 of {content_count} lines", file=sys.stderr)
    return "".join(matched_lines)


def slice_head_tail(text, head_lines=None, tail_lines=None):
    if head_lines is None and tail_lines is None:
        return text
    if not text:
        return ""
    lines = text.splitlines(keepends=True)
    total = len(lines)
    if head_lines is not None and tail_lines is not None:
        if head_lines == 0 and tail_lines == 0:
            return ""
        if head_lines + tail_lines >= total:
            return text
        head_part = lines[:head_lines]
        tail_part = lines[-tail_lines:] if tail_lines > 0 else []
        omitted = total - head_lines - tail_lines
        if head_part and tail_part:
            if not head_part[-1].endswith("\n"):
                head_part[-1] += "\n"
            return "".join(head_part) + f"... [{omitted} lines omitted] ...\n" + "".join(tail_part)
        return "".join(head_part) + "".join(tail_part)
    if head_lines is not None:
        return "".join(lines[:head_lines])
    return "".join(lines[-tail_lines:] if tail_lines > 0 else [])


def _utf8_head_bytes(raw_bytes, max_len):
    if max_len <= 0:
        return b""
    if max_len >= len(raw_bytes):
        return raw_bytes
    end = max_len
    while end > 0 and (raw_bytes[end] & 0xC0) == 0x80:
        end -= 1
    return raw_bytes[:end]


def _utf8_tail_bytes(raw_bytes, max_len, min_start=0):
    if max_len <= 0:
        return b""
    length = len(raw_bytes)
    start = max(min_start, length - max_len)
    while start < length and (raw_bytes[start] & 0xC0) == 0x80:
        start += 1
    return raw_bytes[start:]


def _write_spill_file(capture, output_path=None):
    if output_path is not None:
        return str(output_path)
    with tempfile.NamedTemporaryFile(
        prefix="sylixos-telnet-",
        suffix=".log",
        delete=False,
        mode="w",
        encoding="utf-8",
        newline="",
    ) as spill:
        capture.seek(0)
        shutil.copyfileobj(capture, spill)
        return spill.name


def bound_output(text, capture, max_lines=None, max_bytes=None, output_path=None):
    if not text:
        return text
    lines = text.splitlines(keepends=True)
    total_lines = len(lines)
    raw_bytes = text.encode("utf-8")
    total_bytes = len(raw_bytes)

    over_lines = max_lines is not None and max_lines > 0 and total_lines > max_lines
    over_bytes = max_bytes is not None and max_bytes > 0 and total_bytes > max_bytes
    if not over_lines and not over_bytes:
        return text

    spill_path = _write_spill_file(capture, output_path=output_path)

    line_budget = max_lines if (max_lines is not None and max_lines > 0) else total_lines
    byte_budget = max_bytes if (max_bytes is not None and max_bytes > 0) else total_bytes

    marker_reserve = 180 + len(spill_path.encode("utf-8"))
    content_byte_budget = (byte_budget - marker_reserve) if byte_budget > marker_reserve + 100 else byte_budget

    if line_budget >= 2:
        head_line_budget = max(1, int(line_budget * 0.4))
        tail_line_budget = line_budget - head_line_budget
    else:
        head_line_budget = line_budget
        tail_line_budget = 0

    head_byte_budget = int(content_byte_budget * 0.4)
    tail_byte_budget = content_byte_budget - head_byte_budget

    head_count = 0
    head_used_bytes = 0
    for line in lines[:head_line_budget]:
        lb = len(line.encode("utf-8"))
        if head_used_bytes + lb > head_byte_budget:
            break
        head_used_bytes += lb
        head_count += 1

    tail_count = 0
    tail_used_bytes = 0
    if tail_line_budget > 0 and head_count < total_lines:
        for line in reversed(lines[head_count:]):
            if tail_count >= tail_line_budget:
                break
            lb = len(line.encode("utf-8"))
            if tail_used_bytes + lb > tail_byte_budget:
                break
            tail_used_bytes += lb
            tail_count += 1

    if head_count == 0 and tail_count == 0:
        head_slice = _utf8_head_bytes(raw_bytes, head_byte_budget)
        tail_slice = _utf8_tail_bytes(raw_bytes, tail_byte_budget, min_start=len(head_slice))
        head_text = head_slice.decode("utf-8")
        tail_text = tail_slice.decode("utf-8")
        shown_lines = 0
    else:
        head_text = "".join(lines[:head_count])
        tail_text = "".join(lines[total_lines - tail_count:]) if tail_count > 0 else ""
        if head_count == 0 and head_byte_budget > 0 and head_line_budget > 0:
            avail = len(raw_bytes) - len(tail_text.encode("utf-8"))
            head_slice = _utf8_head_bytes(raw_bytes[:avail], head_byte_budget)
            head_text = head_slice.decode("utf-8")
        elif tail_count == 0 and tail_byte_budget > 0 and tail_line_budget > 0:
            head_len = len(head_text.encode("utf-8"))
            tail_slice = _utf8_tail_bytes(raw_bytes, tail_byte_budget, min_start=head_len)
            tail_text = tail_slice.decode("utf-8")
        shown_lines = head_count + tail_count

    shown_bytes = len(head_text.encode("utf-8")) + len(tail_text.encode("utf-8"))
    omitted_lines = max(0, total_lines - shown_lines)
    omitted_bytes = max(0, total_bytes - shown_bytes)
    marker = (
        f"\n... [truncated: showing head/tail of {total_lines} lines ({total_bytes} bytes); "
        f"omitted {omitted_lines} lines ({omitted_bytes} bytes); full output saved to {spill_path}] ...\n"
    )
    return head_text + marker + tail_text


def _emit_captured_output(capture, output_path=None, strip_ansi=False, collapse_cr=False,
                          grep_re=None, head_lines=None, tail_lines=None,
                          max_lines=None, max_bytes=None, headers_active=False):
    needs_transform = (
        strip_ansi
        or collapse_cr
        or grep_re is not None
        or head_lines is not None
        or tail_lines is not None
        or (max_lines is not None and max_lines > 0)
        or (max_bytes is not None and max_bytes > 0)
    )
    capture.seek(0)
    if not needs_transform:
        shutil.copyfileobj(capture, sys.stdout)
        sys.stdout.flush()
        return

    text = capture.read()
    if strip_ansi:
        text = strip_ansi_sequences(text)
    if collapse_cr:
        text = collapse_carriage_returns(text)
    if grep_re is not None:
        text = filter_grep(text, grep_re, headers_active=headers_active)
    if head_lines is not None or tail_lines is not None:
        text = slice_head_tail(text, head_lines=head_lines, tail_lines=tail_lines)
    if (max_lines is not None and max_lines > 0) or (max_bytes is not None and max_bytes > 0):
        text = bound_output(text, capture, max_lines=max_lines, max_bytes=max_bytes, output_path=output_path)
    if text:
        sys.stdout.write(text)
    sys.stdout.flush()


def _resolve_headers_flag(headers, command_count):
    if headers == "auto":
        return command_count > 1
    if isinstance(headers, bool):
        return headers
    raise ValueError("headers must be True, False, or 'auto'")


def run_telnet(ip, command=None, timeouts=None, port=23, stream=False, output_path=None, user="root", password=None,
               ttinyshell=None, log_only=False, shell_mode="ttinyshell", commands=None,
               fail_on_shell_error=True, wait_ready=0.0, idle_timeout=None,
               strip_ansi=False, collapse_cr=False, grep_pattern=None, ignore_case=False,
               head_lines=None, tail_lines=None, max_lines=None, max_bytes=None,
               headers=False, continue_on_error=False):
    effective_timeouts = {
        "connect": DEFAULT_CONNECT_TIMEOUT,
        "login": DEFAULT_LOGIN_TIMEOUT,
        "prompt": DEFAULT_PROMPT_TIMEOUT,
        "command": DEFAULT_COMMAND_TIMEOUT,
        "idle": None,
    }
    if timeouts is not None:
        effective_timeouts.update(timeouts)
    if idle_timeout is not None:
        effective_timeouts["idle"] = idle_timeout

    try:
        if effective_timeouts.get("idle") is not None:
            effective_timeouts["idle"] = validate_positive_timeout(effective_timeouts["idle"])
        mode = resolve_shell_mode(shell_mode=shell_mode, ttinyshell=ttinyshell)
        wait_seconds = validate_wait_ready(wait_ready)
        command_list = resolve_commands(command=command, commands=commands)
        for command_text in command_list:
            validate_command(command_text, mode)
        headers_active = _resolve_headers_flag(headers, len(command_list))
        if log_only and (output_path is None or stream):
            raise ValueError("--log-only requires --output and cannot be combined with --stream")
        if head_lines is not None:
            head_lines = validate_non_negative_int(head_lines, "head_lines")
        if tail_lines is not None:
            tail_lines = validate_non_negative_int(tail_lines, "tail_lines")
        if max_lines is not None:
            max_lines = validate_non_negative_int(max_lines, "max_lines")
        if max_bytes is not None:
            max_bytes = validate_non_negative_int(max_bytes, "max_bytes")
        if stream and (
            grep_pattern is not None
            or head_lines is not None
            or tail_lines is not None
            or max_lines is not None
            or max_bytes is not None
        ):
            raise ValueError("--stream cannot be combined with --grep, --head, --tail, --max-lines, or --max-bytes")
        grep_re = None
        if grep_pattern is not None:
            try:
                grep_re = re.compile(grep_pattern, re.IGNORECASE if ignore_case else 0)
            except re.error as error:
                raise ValueError(f"invalid --grep regex: {error}") from error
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
                    emit_headers=headers_active,
                    continue_on_error=continue_on_error,
                )
            finally:
                if capture is not None and not log_only:
                    _emit_captured_output(
                        capture,
                        output_path=output_path,
                        strip_ansi=strip_ansi,
                        collapse_cr=collapse_cr,
                        grep_re=grep_re,
                        head_lines=head_lines,
                        tail_lines=tail_lines,
                        max_lines=max_lines,
                        max_bytes=max_bytes,
                        headers_active=headers_active,
                    )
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


def make_parser(include_ip=True, suppress_defaults=False):
    def opt_default(value):
        return argparse.SUPPRESS if suppress_defaults else value

    parser = argparse.ArgumentParser(
        argument_default=argparse.SUPPRESS if suppress_defaults else None,
        description=(
            "Send one or more commands sequentially through a single SylixOS Telnet session. "
            "ttinyShell safety checks are enforced by default; use --raw for POSIX shells."
        ),
    )
    parser.add_argument(
        "--port",
        type=int,
        default=opt_default(23),
        help="Telnet port (default: 23)",
    )
    parser.add_argument(
        "--connect-timeout",
        type=positive_timeout,
        default=opt_default(DEFAULT_CONNECT_TIMEOUT),
        help=f"TCP connection timeout in seconds (default: {DEFAULT_CONNECT_TIMEOUT:g})",
    )
    parser.add_argument(
        "--login-timeout",
        type=positive_timeout,
        default=opt_default(DEFAULT_LOGIN_TIMEOUT),
        help=f"Each login prompt timeout in seconds (default: {DEFAULT_LOGIN_TIMEOUT:g})",
    )
    parser.add_argument(
        "--prompt-timeout",
        type=positive_timeout,
        default=opt_default(DEFAULT_PROMPT_TIMEOUT),
        help=f"Shell prompt timeout in seconds (default: {DEFAULT_PROMPT_TIMEOUT:g})",
    )
    parser.add_argument(
        "-t",
        "--timeout",
        "--command-timeout",
        dest="command_timeout",
        type=positive_timeout,
        default=opt_default(DEFAULT_COMMAND_TIMEOUT),
        help=(
            "command output timeout in seconds; this does not stop the remote command "
            f"(default: {DEFAULT_COMMAND_TIMEOUT:g})"
        ),
    )
    parser.add_argument(
        "--idle-timeout",
        type=positive_timeout,
        default=opt_default(None),
        metavar="SECONDS",
        help="abort command wait with exit code 2 if no bytes arrive for SECONDS (default: disabled)",
    )
    parser.add_argument(
        "--wait-ready",
        type=non_negative_timeout,
        default=opt_default(0.0),
        metavar="SECONDS",
        help="retry connect, login, and initial shell prompt for up to SECONDS (default: 0)",
    )
    parser.add_argument(
        "-u",
        "--user",
        default=opt_default(os.environ.get("SYLIXOS_USER", "root")),
        help="login user (default: $SYLIXOS_USER or root); password comes from $SYLIXOS_PASSWORD, default root",
    )
    parser.add_argument("--stream", action="store_true", default=opt_default(False), help="print command output as it arrives")
    parser.add_argument("--output", type=str, default=opt_default(None), help="save command output to a local UTF-8 file (overwrite)")
    parser.add_argument(
        "--shell",
        choices=("ttinyshell", "raw"),
        default=opt_default("ttinyshell"),
        action=_SetShellMode,
        help="shell safety mode (default: ttinyshell)",
    )
    parser.add_argument(
        "--raw",
        action="store_true",
        default=opt_default(False),
        help="alias for --shell raw; bypass ttinyShell operator checks",
    )
    parser.add_argument(
        "--ttinyshell",
        action="store_true",
        default=opt_default(False),
        help="backward-compatible alias for --shell ttinyshell (default)",
    )
    parser.add_argument(
        "--no-fail-on-shell-error",
        action="store_false",
        dest="fail_on_shell_error",
        default=opt_default(True),
        help="do not return exit code 3 when ttinyShell reports a command/syntax error",
    )
    parser.add_argument(
        "--continue-on-error",
        action="store_true",
        default=opt_default(False),
        help="continue running remaining -c commands after a shell error, still returning 3 at the end",
    )
    parser.add_argument(
        "--log-only",
        action="store_true",
        default=opt_default(False),
        help="save output without writing it to stdout; requires --output and excludes --stream",
    )
    parser.add_argument(
        "--headers",
        action="store_const",
        const=True,
        dest="headers",
        default=opt_default(None),
        help="print '==> [i/N] <cmd>' section headers (CLI default: enabled when multiple -c commands)",
    )
    parser.add_argument(
        "--no-headers",
        action="store_const",
        const=False,
        dest="headers",
        default=opt_default(None),
        help="suppress '==> [i/N] <cmd>' section headers",
    )
    parser.add_argument(
        "--keep-ansi",
        action="store_true",
        default=opt_default(False),
        help="keep ANSI CSI/OSC escape sequences in stdout output",
    )
    parser.add_argument(
        "--no-collapse-cr",
        action="store_true",
        default=opt_default(False),
        help="do not fold bare CR overwrites in stdout output",
    )
    parser.add_argument(
        "--raw-output",
        action="store_true",
        default=opt_default(False),
        help="disable ANSI stripping, CR folding, and stdout bounding (equivalent to --keep-ansi --no-collapse-cr --full)",
    )
    parser.add_argument(
        "--grep",
        type=str,
        default=opt_default(None),
        metavar="REGEX",
        help="filter stdout lines matching REGEX locally (cannot be combined with --stream)",
    )
    parser.add_argument(
        "-i",
        "--ignore-case",
        action="store_true",
        default=opt_default(False),
        help="case-insensitive matching for --grep",
    )
    parser.add_argument(
        "--head",
        type=non_negative_int,
        default=opt_default(None),
        metavar="N",
        help="emit only the first N lines to stdout locally",
    )
    parser.add_argument(
        "--tail",
        type=non_negative_int,
        default=opt_default(None),
        metavar="N",
        help="emit only the last N lines to stdout locally",
    )
    parser.add_argument(
        "--max-lines",
        type=non_negative_int,
        default=opt_default(None),
        metavar="N",
        help=f"bound stdout to N lines with head/tail spill (0 = unlimited; CLI default: {DEFAULT_MAX_LINES})",
    )
    parser.add_argument(
        "--max-bytes",
        type=non_negative_int,
        default=opt_default(None),
        metavar="N",
        help=f"bound stdout to N UTF-8 bytes with head/tail spill (0 = unlimited; CLI default: {DEFAULT_MAX_BYTES})",
    )
    parser.add_argument(
        "--full",
        action="store_true",
        default=opt_default(False),
        help="emit full stdout without max-lines or max-bytes bounding",
    )
    parser.add_argument(
        "-c",
        "--cmd",
        action="append",
        dest="cmd",
        default=opt_default(None),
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
    if args.command and args.command[0].startswith("-"):
        tail_parser = make_parser(include_ip=False, suppress_defaults=True)
        tail = tail_parser.parse_args(args.command)
        tail_vars = vars(tail)
        args.command = tail_vars.pop("command", [])
        tail_vars.pop("_shell_explicit", None)
        if "cmd" in tail_vars:
            tail_cmd = tail_vars.pop("cmd")
            if args.cmd is None:
                args.cmd = list(tail_cmd)
            else:
                args.cmd.extend(tail_cmd)
        if "shell" in tail_vars:
            tail_shell = tail_vars.pop("shell")
            if getattr(args, "_shell_explicit", False) and args.shell != tail_shell:
                parser.error(f"conflicting --shell values: {args.shell} and {tail_shell}")
            args.shell = tail_shell
            args._shell_explicit = True
        for key, value in tail_vars.items():
            setattr(args, key, value)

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
    strip_ansi = not (args.keep_ansi or args.raw_output)
    collapse_cr = not (args.no_collapse_cr or args.raw_output)
    if args.stream:
        max_lines = args.max_lines
        max_bytes = args.max_bytes
    elif args.full or args.raw_output:
        max_lines = 0
        max_bytes = 0
    else:
        max_lines = DEFAULT_MAX_LINES if args.max_lines is None else args.max_lines
        max_bytes = DEFAULT_MAX_BYTES if args.max_bytes is None else args.max_bytes
    return run_telnet(
        args.ip,
        args.command,
        {
            "connect": args.connect_timeout,
            "login": args.login_timeout,
            "prompt": args.prompt_timeout,
            "command": args.command_timeout,
            "idle": args.idle_timeout,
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
        strip_ansi=strip_ansi,
        collapse_cr=collapse_cr,
        grep_pattern=args.grep,
        ignore_case=args.ignore_case,
        head_lines=args.head,
        tail_lines=args.tail,
        max_lines=max_lines,
        max_bytes=max_bytes,
        headers="auto" if args.headers is None else args.headers,
        continue_on_error=args.continue_on_error,
    )


if __name__ == "__main__":
    sys.exit(main())

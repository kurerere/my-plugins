import socket
import threading
import time

IAC = 255
DONT = 254
DO = 253
WONT = 252
WILL = 251
SB = 250
SE = 240

OPT_BINARY = 0
OPT_ECHO = 1
OPT_SGA = 3

CTRL_X = b"\x18"
_CONTAINER_REBOOT_DENIED = "Can not reboot in container!"


class TelnetFilter:
    def __init__(self, send_cb=None, refuse_all: bool = False):
        self._send_cb = send_cb
        self._refuse_all = refuse_all
        self._state = 0
        self._cmd = 0

    def reset(self) -> None:
        self._state = 0
        self._cmd = 0

    def feed(self, data: bytes) -> bytes:
        out = bytearray()
        for b in data:
            if self._state == 0:
                if b == IAC:
                    self._state = 1
                else:
                    out.append(b)
            elif self._state == 1:
                if b == IAC:
                    out.append(IAC)
                    self._state = 0
                elif b in (DO, DONT, WILL, WONT):
                    self._cmd = b
                    self._state = 2
                elif b == SB:
                    self._state = 3
                else:
                    self._state = 0
            elif self._state == 2:
                self._handle_opt(self._cmd, b)
                self._state = 0
            elif self._state == 3:
                if b == IAC:
                    self._state = 4
            elif self._state == 4:
                if b == SE:
                    self._state = 0
                else:
                    self._state = 3
        return bytes(out)

    def _handle_opt(self, cmd: int, opt: int) -> None:
        if self._send_cb is None:
            return
        if cmd == WILL:
            if not self._refuse_all and opt in (OPT_BINARY, OPT_ECHO, OPT_SGA):
                self._send_cb(bytes([IAC, DO, opt]))
            else:
                self._send_cb(bytes([IAC, DONT, opt]))
        elif cmd == DO:
            if not self._refuse_all and opt in (OPT_BINARY, OPT_SGA):
                self._send_cb(bytes([IAC, WILL, opt]))
            else:
                self._send_cb(bytes([IAC, WONT, opt]))


def _normalize_text(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


class SerialHub:
    def __init__(self, host: str, port: int, ring_size: int = 262144, reconnect_delay: float = 1.0):
        self.host = host
        self.port = port
        self.ring_size = ring_size
        self.reconnect_delay = reconnect_delay
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._write_mu = threading.Lock()
        self._buf_mu = threading.Lock()
        self._buf = bytearray()
        self._total_bytes = 0
        self._raw_bytes = 0
        self._filter = TelnetFilter(self._raw_send)
        self._connected = False
        self._last_error = ""
        self._reconnects = 0

    def _raw_send(self, data: bytes) -> None:
        s = self._sock
        if s is not None:
            try:
                s.sendall(data)
            except OSError:
                pass

    def start(self, timeout: float = 5.0) -> None:
        sock = socket.create_connection((self.host, self.port), timeout=timeout)
        sock.settimeout(0.5)
        self._sock = sock
        self._connected = True
        self._last_error = ""
        self._stop.clear()
        self._thread = threading.Thread(target=self._reader, daemon=True)
        self._thread.start()
        time.sleep(0.25)

    def stop(self) -> None:
        self._stop.set()
        self._close_sock()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        self._connected = False

    def _close_sock(self) -> None:
        s = self._sock
        self._sock = None
        if s is not None:
            try:
                s.close()
            except OSError:
                pass

    def _reader(self) -> None:
        while not self._stop.is_set():
            s = self._sock
            if s is None:
                if self._stop.wait(self.reconnect_delay):
                    break
                try:
                    ns = socket.create_connection((self.host, self.port), timeout=5.0)
                    ns.settimeout(0.5)
                    self._filter.reset()
                    self._sock = ns
                    self._connected = True
                    self._last_error = ""
                    self._reconnects += 1
                    continue
                except OSError as exc:
                    self._last_error = str(exc)
                    self._connected = False
                    continue
            try:
                data = s.recv(4096)
            except TimeoutError:
                continue
            except OSError as exc:
                self._last_error = str(exc)
                self._connected = False
                self._close_sock()
                continue
            if not data:
                self._last_error = "EOF"
                self._connected = False
                self._close_sock()
                continue
            clean = self._filter.feed(data)
            with self._buf_mu:
                self._raw_bytes += len(data)
                if clean:
                    self._buf.extend(clean)
                    self._total_bytes += len(clean)
                    if len(self._buf) > self.ring_size:
                        excess = len(self._buf) - self.ring_size
                        del self._buf[:excess]
        self._connected = False

    def status(self) -> dict:
        with self._buf_mu:
            buffered = len(self._buf)
            total = self._total_bytes
            raw_total = self._raw_bytes
        return {
            "host": self.host,
            "port": self.port,
            "connected": self._connected,
            "buffered_bytes": buffered,
            "total_bytes": total,
            "raw_bytes": raw_total,
            "reconnects": self._reconnects,
            "last_error": self._last_error,
        }

    def tail(self, lines: int = 50, max_bytes: int = 65536, clean: bool = True) -> str:
        with self._buf_mu:
            raw = bytes(self._buf)
        if max_bytes > 0 and len(raw) > max_bytes:
            raw = raw[-max_bytes:]
        text = raw.decode("utf-8", errors="replace")
        if clean:
            text = _normalize_text(text)
        if lines > 0:
            parts = text.splitlines()
            return "\n".join(parts[-lines:])
        return text

    def _send_payload(
        self,
        payload: bytes,
        wait_for: str = "",
        timeout: float = 3.0,
        clean: bool = True,
        strict_wait: bool = False,
        op_name: str = "serial send",
        abort_marker: str = "",
    ) -> str:
        with self._write_mu:
            with self._buf_mu:
                start_total = self._total_bytes
                start_raw = self._raw_bytes
            s = self._sock
            if s is None or not self._connected:
                raise RuntimeError("serial not connected")
            s.sendall(payload)

            def _snapshot() -> tuple[str, int, int, int, int, bool, str]:
                with self._buf_mu:
                    clean_delta = self._total_bytes - start_total
                    raw_delta = self._raw_bytes - start_raw
                    raw_total = self._raw_bytes
                    total_bytes = self._total_bytes
                    if clean_delta > 0:
                        take = min(clean_delta, len(self._buf))
                        recent = bytes(self._buf[-take:]).decode("utf-8", errors="replace") if take > 0 else ""
                    else:
                        recent = ""
                return recent, clean_delta, raw_delta, raw_total, total_bytes, self._connected, self._last_error

            def _format(text: str) -> str:
                return _normalize_text(text) if clean else text

            if timeout <= 0:
                return _format(_snapshot()[0])

            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                recent, clean_delta, _, _, _, _, _ = _snapshot()
                if abort_marker and clean_delta > 0 and abort_marker in recent:
                    raise RuntimeError(f"{op_name} rejected by target: {abort_marker}")
                if wait_for and clean_delta > 0 and wait_for in recent:
                    return _format(recent)
                time.sleep(0.05)

            recent, clean_delta, raw_delta, raw_total, total_bytes, connected, last_err = _snapshot()
            if abort_marker and clean_delta > 0 and abort_marker in recent:
                raise RuntimeError(f"{op_name} rejected by target: {abort_marker}")
            if clean_delta > 0:
                if strict_wait and wait_for and wait_for not in recent:
                    snippet = _normalize_text(recent).strip()[-200:]
                    raise TimeoutError(
                        f"{op_name} timed out after {timeout:.1f}s waiting for {wait_for!r} "
                        f"(received {clean_delta} bytes; tail={snippet!r})"
                    )
                return _format(recent)
            iac_only = (raw_delta > 0) or (raw_total > 0 and total_bytes == 0)
            if iac_only:
                msg = f"{op_name} timed out after {timeout:.1f}s: no payload bytes received (only telnet IAC negotiation, raw_bytes={raw_total})"
            else:
                msg = f"{op_name} timed out after {timeout:.1f}s: no response bytes received"
            if not connected and last_err:
                msg = f"{msg} (disconnected: {last_err})"
            raise TimeoutError(msg)

    def send(self, command: str, wait_for: str = "#", timeout: float = 3.0, clean: bool = True) -> str:
        return self._send_payload(
            (command + "\r\n").encode("utf-8"),
            wait_for=wait_for,
            timeout=timeout,
            clean=clean,
            strict_wait=False,
            op_name="serial send",
        )

    def reset(self, wait_for: str = "", timeout: float = 3.0, clean: bool = True) -> str:
        return self._send_payload(
            CTRL_X,
            wait_for=wait_for,
            timeout=timeout,
            clean=clean,
            strict_wait=bool(wait_for),
            op_name="serial reset (Ctrl-X/0x18)",
            abort_marker=_CONTAINER_REBOOT_DENIED,
        )

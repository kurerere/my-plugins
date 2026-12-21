import selectors
import socket
import threading

from . import protocol as proto

DEFAULT_BIND_HOST = "127.0.0.1"
SOCK_BUF_SIZE = 65536
MAX_DIR_BUF = 65536
READ_CHUNK = 16384


def _parse_port(raw: str, allow_zero: bool) -> int:
    if not raw or not raw.isdigit():
        raise ValueError(f"invalid port: {raw!r}")
    port = int(raw)
    lo = 0 if allow_zero else 1
    if port < lo or port > 65535:
        raise ValueError(f"port out of range: {port}")
    return port


def _validate_host(host: str) -> str:
    if not host or any(ch.isspace() or ord(ch) < 32 for ch in host):
        raise ValueError(f"invalid host: {host!r}")
    return host


def parse_forward_spec(spec: str) -> tuple[str, int, str, int]:
    if not isinstance(spec, str) or not spec.strip():
        raise ValueError("empty forward spec")
    parts = spec.strip().split(":")
    if len(parts) == 3:
        bind_host = DEFAULT_BIND_HOST
        bind_port = _parse_port(parts[0], allow_zero=True)
        target_host = _validate_host(parts[1])
        target_port = _parse_port(parts[2], allow_zero=False)
        return bind_host, bind_port, target_host, target_port
    if len(parts) == 4:
        bind_host = _validate_host(parts[0])
        bind_port = _parse_port(parts[1], allow_zero=True)
        target_host = _validate_host(parts[2])
        target_port = _parse_port(parts[3], allow_zero=False)
        return bind_host, bind_port, target_host, target_port
    raise ValueError(f"invalid forward spec: {spec!r}")


def _tune_socket(sock: socket.socket) -> None:
    try:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError:
        pass
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, SOCK_BUF_SIZE)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, SOCK_BUF_SIZE)
    except OSError:
        pass


def _shutdown_quiet(sock: socket.socket | None) -> None:
    if sock is None:
        return
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def _close_quiet(sock: socket.socket | None) -> None:
    if sock is None:
        return
    _shutdown_quiet(sock)
    try:
        sock.close()
    except OSError:
        pass


def _rpc_call(sock: socket.socket, op: int, seq: int, payload: bytes = b"") -> list[tuple[int, bytes]]:
    proto.send_frame(sock, op, seq, payload)
    rop, flags, rseq, rpayload = proto.recv_frame(sock)
    if rop != op or rseq != seq:
        raise RuntimeError(f"unexpected frame op={rop:#x} seq={rseq} expected op={op:#x} seq={seq}")
    items = proto.decode_tlv(rpayload) if rpayload else []
    status = proto.tlv_get_i32(items, proto.TAG_STATUS, 0)
    if flags & proto.FLAG_ERROR or status != 0:
        msg = proto.tlv_get_str(items, proto.TAG_ERRMSG, "error")
        raise proto.SydbError(status, msg)
    return items


def _connect_and_auth(board_host: str, board_port: int, token: str = "", timeout: float = 10.0) -> socket.socket:
    sock = socket.create_connection((board_host, board_port), timeout=timeout)
    _tune_socket(sock)
    try:
        if token:
            _rpc_call(sock, proto.OP_AUTH, 1, proto.tlv_str(proto.TAG_TOKEN, token))
    except Exception:
        _close_quiet(sock)
        raise
    return sock


def _pump_pair(
    sock_a: socket.socket,
    sock_b: socket.socket,
    stop_event: threading.Event,
    on_bytes,
    select_timeout: float = 0.2,
) -> None:
    sel = selectors.DefaultSelector()
    buf_ab = bytearray()
    buf_ba = bytearray()
    eof_a = False
    eof_b = False
    half_a = False
    half_b = False
    tx_bytes = 0
    rx_bytes = 0

    try:
        sock_a.setblocking(False)
        sock_b.setblocking(False)
        while not stop_event.is_set() and not (half_a and half_b):
            ev_a = 0
            ev_b = 0
            if not eof_a and len(buf_ab) < MAX_DIR_BUF:
                ev_a |= selectors.EVENT_READ
            if buf_ba:
                ev_a |= selectors.EVENT_WRITE
            if not eof_b and len(buf_ba) < MAX_DIR_BUF:
                ev_b |= selectors.EVENT_READ
            if buf_ab:
                ev_b |= selectors.EVENT_WRITE
            if ev_a == 0 and ev_b == 0:
                break

            try:
                sel.unregister(sock_a)
            except KeyError:
                pass
            try:
                sel.unregister(sock_b)
            except KeyError:
                pass
            if ev_a:
                sel.register(sock_a, ev_a, "a")
            if ev_b:
                sel.register(sock_b, ev_b, "b")

            events = sel.select(timeout=select_timeout)
            if not events:
                continue

            for key, mask in events:
                tag = key.data
                if tag == "a":
                    if mask & selectors.EVENT_READ:
                        try:
                            chunk = sock_a.recv(READ_CHUNK)
                        except (BlockingIOError, InterruptedError):
                            chunk = None
                        except OSError:
                            eof_a = True
                            eof_b = True
                            buf_ab.clear()
                            buf_ba.clear()
                            break
                        if chunk is not None:
                            if not chunk:
                                eof_a = True
                            else:
                                buf_ab.extend(chunk)
                    if mask & selectors.EVENT_WRITE and buf_ba:
                        try:
                            sent = sock_a.send(buf_ba)
                        except (BlockingIOError, InterruptedError):
                            sent = 0
                        except OSError:
                            eof_a = True
                            eof_b = True
                            buf_ab.clear()
                            buf_ba.clear()
                            break
                        if sent > 0:
                            del buf_ba[:sent]
                            rx_bytes += sent
                else:
                    if mask & selectors.EVENT_READ:
                        try:
                            chunk = sock_b.recv(READ_CHUNK)
                        except (BlockingIOError, InterruptedError):
                            chunk = None
                        except OSError:
                            eof_a = True
                            eof_b = True
                            buf_ab.clear()
                            buf_ba.clear()
                            break
                        if chunk is not None:
                            if not chunk:
                                eof_b = True
                            else:
                                buf_ba.extend(chunk)
                    if mask & selectors.EVENT_WRITE and buf_ab:
                        try:
                            sent = sock_b.send(buf_ab)
                        except (BlockingIOError, InterruptedError):
                            sent = 0
                        except OSError:
                            eof_a = True
                            eof_b = True
                            buf_ab.clear()
                            buf_ba.clear()
                            break
                        if sent > 0:
                            del buf_ab[:sent]
                            tx_bytes += sent

            if eof_a and not buf_ab and not half_b:
                try:
                    sock_b.shutdown(socket.SHUT_WR)
                except OSError:
                    pass
                half_b = True
            if eof_b and not buf_ba and not half_a:
                try:
                    sock_a.shutdown(socket.SHUT_WR)
                except OSError:
                    pass
                half_a = True
    finally:
        sel.close()
        _close_quiet(sock_a)
        _close_quiet(sock_b)
        on_bytes(tx_bytes, rx_bytes)


class LocalForwarder:
    def __init__(
        self,
        board_host: str,
        board_port: int,
        spec: str,
        token: str = "",
        dial_timeout_ms: int = 5000,
        connect_timeout: float = 10.0,
    ):
        self.board_host = board_host
        self.board_port = board_port
        self.spec = spec
        self.token = token
        self.dial_timeout_ms = dial_timeout_ms
        self.connect_timeout = connect_timeout
        self.bind_host, bind_port, self.target_host, self.target_port = parse_forward_spec(spec)
        self._req_port = bind_port
        self.local_port = bind_port
        self._stop_event = threading.Event()
        self._listen_sock: socket.socket | None = None
        self._accept_thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._active_socks: set[socket.socket] = set()
        self._worker_threads: set[threading.Thread] = set()
        self._running = False
        self._total = 0
        self._tx_bytes = 0
        self._rx_bytes = 0
        self._last_error = ""

    def start(self) -> "LocalForwarder":
        if self._running:
            return self
        self._stop_event.clear()
        lsock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        lsock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        lsock.bind((self.bind_host, self._req_port))
        lsock.listen(32)
        lsock.settimeout(0.2)
        self.local_port = lsock.getsockname()[1]
        self._listen_sock = lsock
        self._running = True
        self._accept_thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._accept_thread.start()
        return self

    def _accept_loop(self) -> None:
        while not self._stop_event.is_set():
            lsock = self._listen_sock
            if lsock is None:
                break
            try:
                client_sock, _ = lsock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            _tune_socket(client_sock)
            t = threading.Thread(target=self._handle_client, args=(client_sock,), daemon=True)
            with self._lock:
                self._total += 1
                self._worker_threads.add(t)
            t.start()
        self._running = False

    def _handle_client(self, client_sock: socket.socket) -> None:
        remote_sock: socket.socket | None = None
        registered = False
        try:
            remote_sock = _connect_and_auth(
                self.board_host, self.board_port, self.token, timeout=self.connect_timeout
            )
            payload = (
                proto.tlv_str(proto.TAG_HOST, self.target_host)
                + proto.tlv_u32(proto.TAG_PORT, self.target_port)
                + proto.tlv_u32(proto.TAG_TIMEOUT_MS, self.dial_timeout_ms)
            )
            _rpc_call(remote_sock, proto.OP_TCP_DIAL, 2, payload)
            with self._lock:
                if self._stop_event.is_set():
                    return
                self._active_socks.add(client_sock)
                self._active_socks.add(remote_sock)
                registered = True

            def _add_bytes(tx: int, rx: int) -> None:
                with self._lock:
                    self._tx_bytes += tx
                    self._rx_bytes += rx

            _pump_pair(client_sock, remote_sock, self._stop_event, _add_bytes)
        except Exception as exc:
            with self._lock:
                if not self._stop_event.is_set():
                    self._last_error = str(exc)
        finally:
            if not registered:
                _close_quiet(client_sock)
                _close_quiet(remote_sock)
            with self._lock:
                self._active_socks.discard(client_sock)
                if remote_sock is not None:
                    self._active_socks.discard(remote_sock)
                self._worker_threads.discard(threading.current_thread())

    def stop(self) -> None:
        self._stop_event.set()
        lsock = self._listen_sock
        self._listen_sock = None
        _close_quiet(lsock)
        with self._lock:
            socks = list(self._active_socks)
            threads = list(self._worker_threads)
        for s in socks:
            _shutdown_quiet(s)
        if self._accept_thread is not None:
            self._accept_thread.join(timeout=2.0)
            self._accept_thread = None
        for t in threads:
            if t is not threading.current_thread():
                t.join(timeout=2.0)
        self._running = False

    def status(self) -> dict:
        with self._lock:
            return {
                "mode": "local",
                "running": self._running,
                "spec": self.spec,
                "bind_host": self.bind_host,
                "local_port": self.local_port,
                "target_host": self.target_host,
                "target_port": self.target_port,
                "active": len(self._active_socks) // 2,
                "total": self._total,
                "tx_bytes": self._tx_bytes,
                "rx_bytes": self._rx_bytes,
                "last_error": self._last_error,
            }

    def __enter__(self) -> "LocalForwarder":
        return self.start()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()


class RemoteForwarder:
    def __init__(
        self,
        board_host: str,
        board_port: int,
        spec: str,
        token: str = "",
        wait_timeout_ms: int = 5000,
        connect_timeout: float = 10.0,
    ):
        self.board_host = board_host
        self.board_port = board_port
        self.spec = spec
        self.token = token
        self.wait_timeout_ms = wait_timeout_ms
        self.connect_timeout = connect_timeout
        self.bind_host, req_remote_port, self.target_host, self.target_port = parse_forward_spec(spec)
        self._req_remote_port = req_remote_port
        self.remote_port = req_remote_port
        self.tunnel_id = ""
        self._stop_event = threading.Event()
        self._ctrl_sock: socket.socket | None = None
        self._ctrl_lock = threading.Lock()
        self._ctrl_seq = 1
        self._closed_sent = False
        self._wait_thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._active_socks: set[socket.socket] = set()
        self._worker_threads: set[threading.Thread] = set()
        self._running = False
        self._total = 0
        self._tx_bytes = 0
        self._rx_bytes = 0
        self._last_error = ""

    def _next_seq(self) -> int:
        self._ctrl_seq += 1
        return self._ctrl_seq

    def _send_close_if_needed(self) -> None:
        with self._ctrl_lock:
            if self._closed_sent or not self.tunnel_id or self._ctrl_sock is None:
                return
            self._closed_sent = True
            try:
                _rpc_call(
                    self._ctrl_sock,
                    proto.OP_TCP_CLOSE,
                    self._next_seq(),
                    proto.tlv_str(proto.TAG_TUNNEL_ID, self.tunnel_id),
                )
            except Exception:
                pass

    def start(self) -> "RemoteForwarder":
        if self._running:
            return self
        self._stop_event.clear()
        self._closed_sent = False
        ctrl_timeout = max(self.connect_timeout, self.wait_timeout_ms / 1000.0 + 3.0)
        ctrl = _connect_and_auth(self.board_host, self.board_port, self.token, timeout=ctrl_timeout)
        self._ctrl_seq = 1 if self.token else 0
        try:
            payload = (
                proto.tlv_str(proto.TAG_HOST, self.bind_host)
                + proto.tlv_u32(proto.TAG_PORT, self._req_remote_port)
            )
            items = _rpc_call(ctrl, proto.OP_TCP_LISTEN, self._next_seq(), payload)
            self.tunnel_id = proto.tlv_get_str(items, proto.TAG_TUNNEL_ID, "")
            if not self.tunnel_id:
                raise RuntimeError("missing tunnel_id from OP_TCP_LISTEN")
            self.remote_port = proto.tlv_get_u32(items, proto.TAG_PORT, self._req_remote_port)
        except Exception:
            _close_quiet(ctrl)
            raise
        self._ctrl_sock = ctrl
        self._running = True
        self._wait_thread = threading.Thread(target=self._wait_loop, daemon=True)
        self._wait_thread.start()
        return self

    def _wait_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                with self._ctrl_lock:
                    if self._ctrl_sock is None:
                        break
                    payload = (
                        proto.tlv_str(proto.TAG_TUNNEL_ID, self.tunnel_id)
                        + proto.tlv_u32(proto.TAG_TIMEOUT_MS, self.wait_timeout_ms)
                    )
                    items = _rpc_call(self._ctrl_sock, proto.OP_TCP_ACCEPT_WAIT, self._next_seq(), payload)
            except Exception as exc:
                with self._lock:
                    if not self._stop_event.is_set():
                        self._last_error = str(exc)
                break
            conn_id = proto.tlv_get_str(items, proto.TAG_CONN_ID, "")
            conn_token = proto.tlv_get_str(items, proto.TAG_CONN_TOKEN, "")
            if conn_id and conn_token:
                t = threading.Thread(target=self._handle_incoming, args=(conn_id, conn_token), daemon=True)
                with self._lock:
                    self._total += 1
                    self._worker_threads.add(t)
                t.start()
        if self._stop_event.is_set():
            self._send_close_if_needed()
        self._running = False

    def _handle_incoming(self, conn_id: str, conn_token: str) -> None:
        local_sock: socket.socket | None = None
        remote_sock: socket.socket | None = None
        registered = False
        try:
            local_sock = socket.create_connection((self.target_host, self.target_port), timeout=self.connect_timeout)
            _tune_socket(local_sock)
            remote_sock = _connect_and_auth(
                self.board_host, self.board_port, self.token, timeout=self.connect_timeout
            )
            payload = (
                proto.tlv_str(proto.TAG_CONN_ID, conn_id)
                + proto.tlv_str(proto.TAG_CONN_TOKEN, conn_token)
            )
            _rpc_call(remote_sock, proto.OP_TCP_ACCEPT, 2, payload)
            with self._lock:
                if self._stop_event.is_set():
                    return
                self._active_socks.add(local_sock)
                self._active_socks.add(remote_sock)
                registered = True

            def _add_bytes(tx: int, rx: int) -> None:
                with self._lock:
                    self._tx_bytes += tx
                    self._rx_bytes += rx

            _pump_pair(local_sock, remote_sock, self._stop_event, _add_bytes)
        except Exception as exc:
            with self._lock:
                if not self._stop_event.is_set():
                    self._last_error = str(exc)
        finally:
            if not registered:
                _close_quiet(local_sock)
                _close_quiet(remote_sock)
            with self._lock:
                if local_sock is not None:
                    self._active_socks.discard(local_sock)
                if remote_sock is not None:
                    self._active_socks.discard(remote_sock)
                self._worker_threads.discard(threading.current_thread())

    def stop(self) -> None:
        self._stop_event.set()
        if self._ctrl_lock.acquire(blocking=False):
            try:
                if not self._closed_sent and self.tunnel_id and self._ctrl_sock is not None:
                    self._closed_sent = True
                    try:
                        _rpc_call(
                            self._ctrl_sock,
                            proto.OP_TCP_CLOSE,
                            self._next_seq(),
                            proto.tlv_str(proto.TAG_TUNNEL_ID, self.tunnel_id),
                        )
                    except Exception:
                        pass
            finally:
                self._ctrl_lock.release()
        if self._wait_thread is not None:
            self._wait_thread.join(timeout=1.5)
        ctrl = self._ctrl_sock
        _shutdown_quiet(ctrl)
        if self._wait_thread is not None:
            self._wait_thread.join(timeout=1.5)
            self._wait_thread = None
        self._ctrl_sock = None
        _close_quiet(ctrl)
        with self._lock:
            socks = list(self._active_socks)
            threads = list(self._worker_threads)
        for s in socks:
            _shutdown_quiet(s)
        for t in threads:
            if t is not threading.current_thread():
                t.join(timeout=2.0)
        self._running = False

    def status(self) -> dict:
        with self._lock:
            return {
                "mode": "remote",
                "running": self._running,
                "spec": self.spec,
                "bind_host": self.bind_host,
                "remote_port": self.remote_port,
                "target_host": self.target_host,
                "target_port": self.target_port,
                "tunnel_id": self.tunnel_id,
                "active": len(self._active_socks) // 2,
                "total": self._total,
                "tx_bytes": self._tx_bytes,
                "rx_bytes": self._rx_bytes,
                "last_error": self._last_error,
            }

    def __enter__(self) -> "RemoteForwarder":
        return self.start()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()

import socket
import struct

MAGIC = b"SYDB"
VERSION = 1
HEADER_LEN = 16
MAX_FRAME_LEN = 32 * 1024 * 1024
STREAM_CHUNK = 256 * 1024
FLAG_ERROR = 0x0001

OP_AUTH = 0x01
OP_PING = 0x02
OP_SHUTDOWN = 0x03

OP_STAT = 0x10
OP_LIST = 0x11
OP_READ = 0x12
OP_GREP = 0x13
OP_WRITE = 0x14
OP_RM = 0x15
OP_MKDIR = 0x16
OP_MV = 0x17
OP_CHMOD = 0x18

OP_PUT_FILE = 0x20
OP_GET_FILE = 0x21
OP_PUT_BUNDLE = 0x22
OP_SYNC_CHECK = 0x23
OP_DATA = 0x2F

OP_EXEC = 0x30
OP_SHELL = 0x31
OP_PROC_SPAWN = 0x32
OP_PROC_STATUS = 0x33
OP_PROC_KILL = 0x34

TAG_STATUS = 0x0001
TAG_ERRMSG = 0x0002
TAG_TOKEN = 0x0003
TAG_VERSION = 0x0004
TAG_ARCH = 0x0005
TAG_PID = 0x0006
TAG_CAPS = 0x0007
TAG_ELAPSED_US = 0x0008

TAG_PATH = 0x0010
TAG_DST_PATH = 0x0011
TAG_MODE = 0x0012
TAG_SIZE = 0x0013
TAG_MTIME = 0x0014
TAG_IS_DIR = 0x0015
TAG_EXISTS = 0x0016
TAG_RECURSIVE = 0x0017
TAG_ATOMIC = 0x0018
TAG_APPEND = 0x0019
TAG_OFFSET = 0x001A
TAG_LENGTH = 0x001B
TAG_START_LINE = 0x001C
TAG_END_LINE = 0x001D
TAG_TAIL_LINES = 0x001E
TAG_HEAD_LINES = 0x001F
TAG_MAX_BYTES = 0x0020
TAG_MAX_DEPTH = 0x0021
TAG_GLOB = 0x0022
TAG_PATTERN = 0x0023
TAG_IGNORE_CASE = 0x0024
TAG_CONTEXT = 0x0025
TAG_MAX_MATCHES = 0x0026
TAG_REPLACE_ALL = 0x0027
TAG_OLD_TEXT = 0x0028
TAG_NEW_TEXT = 0x0029
TAG_DATA = 0x002A
TAG_WANT_CRC32 = 0x002B
TAG_WANT_SHA256 = 0x002C
TAG_CRC32 = 0x002D
TAG_SHA256 = 0x002E
TAG_COUNT = 0x002F
TAG_TRUNCATED = 0x0030
TAG_ENTRY = 0x0031
TAG_INDEX = 0x0032
TAG_TOTAL_LINES = 0x0033
TAG_MATCH_COUNT = 0x0034
TAG_REPLACED = 0x0035
TAG_FILE_GLOB = 0x0036

TAG_CMD = 0x0040
TAG_ARG = 0x0041
TAG_ENV = 0x0042
TAG_CWD = 0x0043
TAG_STDIN = 0x0044
TAG_TIMEOUT_MS = 0x0045
TAG_EXIT_CODE = 0x0046
TAG_SIGNAL = 0x0047
TAG_TIMED_OUT = 0x0048
TAG_STDOUT = 0x0049
TAG_STDERR = 0x004A
TAG_STDOUT_TRUNC = 0x004B
TAG_STDERR_TRUNC = 0x004C
TAG_LOG_PATH = 0x004D
TAG_ALIVE = 0x004E
TAG_GREP = 0x004F
TAG_RAW_STATUS = 0x0050


class SydbError(RuntimeError):
    def __init__(self, code: int, message: str):
        super().__init__(f"sydb error {code}: {message}")
        self.code = code
        self.message = message


def tlv_raw(tag: int, val: bytes) -> bytes:
    return struct.pack(">HI", tag, len(val)) + val


def tlv_str(tag: int, text: str) -> bytes:
    return tlv_raw(tag, text.encode("utf-8"))


def tlv_u8(tag: int, val: int) -> bytes:
    return tlv_raw(tag, struct.pack(">B", val & 0xFF))


def tlv_u32(tag: int, val: int) -> bytes:
    return tlv_raw(tag, struct.pack(">I", val & 0xFFFFFFFF))


def tlv_i32(tag: int, val: int) -> bytes:
    return tlv_raw(tag, struct.pack(">i", val))


def tlv_u64(tag: int, val: int) -> bytes:
    return tlv_raw(tag, struct.pack(">Q", val & 0xFFFFFFFFFFFFFFFF))


def decode_tlv(data: bytes) -> list[tuple[int, bytes]]:
    out = []
    off = 0
    total = len(data)
    while off + 6 <= total:
        tag, vlen = struct.unpack_from(">HI", data, off)
        off += 6
        if off + vlen > total:
            raise ValueError("truncated TLV payload")
        out.append((tag, data[off:off + vlen]))
        off += vlen
    if off != total:
        raise ValueError("trailing TLV bytes")
    return out


def tlv_first(items: list[tuple[int, bytes]], tag: int) -> bytes | None:
    for t, v in items:
        if t == tag:
            return v
    return None


def tlv_all(items: list[tuple[int, bytes]], tag: int) -> list[bytes]:
    return [v for t, v in items if t == tag]


def tlv_get_u8(items, tag: int, default: int = 0) -> int:
    v = tlv_first(items, tag)
    return struct.unpack(">B", v)[0] if v is not None and len(v) == 1 else default


def tlv_get_u32(items, tag: int, default: int = 0) -> int:
    v = tlv_first(items, tag)
    return struct.unpack(">I", v)[0] if v is not None and len(v) == 4 else default


def tlv_get_i32(items, tag: int, default: int = 0) -> int:
    v = tlv_first(items, tag)
    return struct.unpack(">i", v)[0] if v is not None and len(v) == 4 else default


def tlv_get_u64(items, tag: int, default: int = 0) -> int:
    v = tlv_first(items, tag)
    return struct.unpack(">Q", v)[0] if v is not None and len(v) == 8 else default


def tlv_get_str(items, tag: int, default: str = "") -> str:
    v = tlv_first(items, tag)
    return v.decode("utf-8", errors="replace") if v is not None else default


def encode_frame(op: int, seq: int, payload: bytes = b"", flags: int = 0) -> bytes:
    header = struct.pack(">4sBBHII", MAGIC, VERSION, op, flags, seq, len(payload))
    return header + payload


def recv_exact(sock: socket.socket, n: int) -> bytes:
    if n == 0:
        return b""
    buf = bytearray(n)
    mv = memoryview(buf)
    pos = 0
    while pos < n:
        got = sock.recv_into(mv[pos:])
        if got == 0:
            raise ConnectionError("unexpected EOF")
        pos += got
    return bytes(buf)


def recv_frame(sock: socket.socket) -> tuple[int, int, int, bytes]:
    raw = recv_exact(sock, HEADER_LEN)
    magic, ver, op, flags, seq, length = struct.unpack(">4sBBHII", raw)
    if magic != MAGIC or ver != VERSION or length > MAX_FRAME_LEN:
        raise ValueError(f"invalid frame header: magic={magic!r} ver={ver} len={length}")
    payload = recv_exact(sock, length) if length > 0 else b""
    return op, flags, seq, payload


def send_frame(sock: socket.socket, op: int, seq: int, payload: bytes = b"", flags: int = 0) -> None:
    sock.sendall(encode_frame(op, seq, payload, flags))

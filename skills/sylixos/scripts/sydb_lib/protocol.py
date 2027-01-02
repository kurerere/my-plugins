import socket
import struct

MAGIC = b"SYDB"
VERSION = 1
HEADER_LEN = 16
MAX_FRAME_LEN = 32 * 1024 * 1024
STREAM_CHUNK = 256 * 1024
FLAG_ERROR = 0x0001

CAP_KPROBE = 1 << 0
CAP_KILL_MATCH = 1 << 1
CAP_LEASE = 1 << 2
CAP_READ_MANY = 1 << 3
CAP_FORWARD = 1 << 4
CAP_PROC_CTRL = 1 << 5
CAP_MEM_INFO = 1 << 6

EXIT_FLAG_RECOVERED = 1 << 0
EXIT_FLAG_SIGKILL_AMBIGUOUS = 1 << 1
EXIT_FLAG_GO_ELF = 1 << 2

OP_AUTH = 0x01
OP_PING = 0x02
OP_SHUTDOWN = 0x03
OP_LEASE = 0x04
OP_MEM_INFO = 0x05

OP_STAT = 0x10
OP_LIST = 0x11
OP_READ = 0x12
OP_GREP = 0x13
OP_WRITE = 0x14
OP_RM = 0x15
OP_MKDIR = 0x16
OP_MV = 0x17
OP_CHMOD = 0x18
OP_WS_CREATE = 0x19
OP_WS_LIST = 0x1A
OP_WS_RM = 0x1B
OP_READ_MANY = 0x1C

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

OP_KPROBE_SUMMARY = 0x40
OP_KPROBE_THREADS = 0x41
OP_KPROBE_SYM = 0x42
OP_KPROBE_LOG = 0x43
OP_KPROBE_CPUS = 0x44

OP_TCP_DIAL = 0x50
OP_TCP_LISTEN = 0x51
OP_TCP_ACCEPT_WAIT = 0x52
OP_TCP_ACCEPT = 0x53
OP_TCP_CLOSE = 0x54

TAG_STATUS = 0x0001
TAG_ERRMSG = 0x0002
TAG_TOKEN = 0x0003
TAG_VERSION = 0x0004
TAG_ARCH = 0x0005
TAG_PID = 0x0006
TAG_CAPS = 0x0007
TAG_ELAPSED_US = 0x0008
TAG_KEEP_FILES = 0x0009
TAG_INSTANCE_ID = 0x000A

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
TAG_WS_ID = 0x0037
TAG_ALL = 0x0038
TAG_KPROBE_UNLOADED = 0x0039
TAG_WS_REMOVED = 0x003A
TAG_WS_ROOT = 0x003B
TAG_FORCE = 0x003C
TAG_WS_SKIPPED = 0x003D
TAG_MODULE = 0x003E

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
TAG_MATCH = 0x0051
TAG_LEASE_ACTION = 0x0052
TAG_LEASE_ID = 0x0053
TAG_LEASE_OWNER = 0x0054
TAG_LEASE_NOTE = 0x0055
TAG_LEASE_TTL_MS = 0x0056
TAG_LEASE_EXPIRES_MS = 0x0057
TAG_LEASE_ACTIVE = 0x0058
TAG_LEASE_EXPIRES_US = 0x0059
TAG_STACK_SIZE = 0x005A
TAG_KILL_PGROUP = 0x005B
TAG_EXIT_FLAGS = 0x005C

TAG_KP_ABI_VERSION = 0x0060
TAG_KP_KERNEL_VERSION = 0x0061
TAG_KP_VER_INFO = 0x0062
TAG_KP_CPU_NUM = 0x0063
TAG_KP_CPU_UP_NUM = 0x0064
TAG_KP_THREAD_NUM = 0x0065
TAG_KP_CPU_USAGE_ON = 0x0066
TAG_KP_LOG_ATTACHED = 0x0067
TAG_KP_LOG_RING_SIZE = 0x0068
TAG_KP_UPTIME_TICKS = 0x0069
TAG_KP_TICK_FREQ = 0x006A
TAG_KP_LOG_TOTAL = 0x006B
TAG_KP_PAGE_SIZE = 0x006C
TAG_KP_KHEAP_TOTAL = 0x006D
TAG_KP_KHEAP_USED = 0x006E
TAG_KP_KHEAP_FREE = 0x006F
TAG_KP_KHEAP_MAX = 0x0070
TAG_KP_KHEAP_SEGS = 0x0071
TAG_KP_SHEAP_TOTAL = 0x0072
TAG_KP_SHEAP_USED = 0x0073
TAG_KP_SHEAP_FREE = 0x0074
TAG_KP_SHEAP_MAX = 0x0075
TAG_KP_SHEAP_SEGS = 0x0076
TAG_KP_VMM_PHY_TOTAL = 0x0077
TAG_KP_VMM_PHY_FREE = 0x0078
TAG_KP_VMM_ABORT = 0x0079
TAG_KP_VMM_PAGE_FAIL = 0x007A
TAG_KP_VMM_PAGE_LACK = 0x007B
TAG_KP_VMM_MAP_ERR = 0x007C
TAG_KP_VMM_SWP = 0x007D

TAG_KP_TID = 0x0080
TAG_KP_NAME = 0x0081
TAG_KP_PRIO = 0x0082
TAG_KP_CPU_ID = 0x0083
TAG_KP_CPU_TICKS = 0x0084
TAG_KP_CPU_PERMILLE = 0x0085
TAG_KP_KERN_PERMILLE = 0x0086
TAG_KP_WAKEUP_LEFT = 0x0087
TAG_KP_STACK_SIZE = 0x0088
TAG_KP_STACK_USED = 0x0089
TAG_KP_STACK_FREE = 0x008A
TAG_KP_LAST_ERROR = 0x008B
TAG_KP_LOCK_CNT = 0x008C
TAG_KP_SAFE_CNT = 0x008D
TAG_KP_PAGE_FAULTS = 0x008E
TAG_KP_ONLY_BLOCKED = 0x008F
TAG_KP_INCLUDE_STACK = 0x0090
TAG_KP_TOTAL = 0x0091

TAG_KP_FOUND = 0x0092
TAG_KP_SYM_ADDR = 0x0093
TAG_KP_SYM_FLAG = 0x0094
TAG_KP_SINCE_SEQ = 0x0095
TAG_KP_DROPPED = 0x0096
TAG_KP_IS_UP = 0x0097
TAG_KP_IS_IDLE = 0x0098
TAG_KP_BOGOMIPS = 0x0099

TAG_HOST = 0x00A0
TAG_PORT = 0x00A1
TAG_TUNNEL_ID = 0x00A2
TAG_CONN_ID = 0x00A3
TAG_CONN_TOKEN = 0x00A4
TAG_FWD_RX_BYTES = 0x00A5
TAG_FWD_TX_BYTES = 0x00A6

TAG_MEM_PAGE_SIZE = 0x00B0
TAG_MEM_PHYS_TOTAL = 0x00B1
TAG_MEM_PHYS_FREE = 0x00B2
TAG_MEM_KERN_TOTAL = 0x00B3
TAG_MEM_KERN_FREE = 0x00B4


class ProtocolError(ValueError):
    pass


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


def tlv_i64(tag: int, val: int) -> bytes:
    return tlv_raw(tag, struct.pack(">q", val))


def decode_tlv(data: bytes) -> list[tuple[int, bytes]]:
    out = []
    off = 0
    total = len(data)
    while off + 6 <= total:
        tag, vlen = struct.unpack_from(">HI", data, off)
        off += 6
        if off + vlen > total:
            raise ProtocolError("truncated TLV payload")
        out.append((tag, data[off:off + vlen]))
        off += vlen
    if off != total:
        raise ProtocolError("trailing TLV bytes")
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


def tlv_get_i64(items, tag: int, default: int = 0) -> int:
    v = tlv_first(items, tag)
    return struct.unpack(">q", v)[0] if v is not None and len(v) == 8 else default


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
        raise ProtocolError(f"invalid frame header: magic={magic!r} ver={ver} len={length}")
    payload = recv_exact(sock, length) if length > 0 else b""
    return op, flags, seq, payload


def send_frame(sock: socket.socket, op: int, seq: int, payload: bytes = b"", flags: int = 0) -> None:
    sock.sendall(encode_frame(op, seq, payload, flags))

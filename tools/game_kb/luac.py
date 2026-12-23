"""《白银之城》自定义编码的 Lua 5.4 字节码解析器。

与标准 luac 5.4 的差异（已对 8041 个 ``.luac`` 全量验证，无尾随字节）：

* 头部固定 32 字节：标准签名/版本/格式/大小端信息之后，是 8 字节
  LUAC_INT、8 字节 LUAC_NUM，再加 1 个额外字节（偏移 31）。
* 整数采用 ``大端 base-128`` 变长编码，最高位 0x80 标在**最后一个**字节上。
* 字符串长度同样是上述 varint，写 ``size - 1`` 字节数据，**不写结尾 NUL**；
  ``size == 0`` 表示 None。
* 常量带类型标签：0x00 nil、0x01 false、0x11 true、0x03 int64(LE)、
  0x13 double(LE)、0x04/0x14 短/长字符串。
* 每个 upvalue 描述 3 字节 (instack, idx, kind)；调试区含 lineinfo、
  abslineinfo、局部变量和 upvalue 名。

参考探针：``D:\\ok-spa-gamedata\\_probe\\luaprobe.py``（已被本模块取代）。
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

OPNAMES = (
    "MOVE", "LOADI", "LOADF", "LOADK", "LOADKX", "LOADFALSE", "LFALSESKIP",
    "LOADTRUE", "LOADNIL", "GETUPVAL", "SETUPVAL", "GETTABUP", "GETTABLE",
    "GETI", "GETFIELD", "SETTABUP", "SETTABLE", "SETI", "SETFIELD", "NEWTABLE",
    "SELF", "ADDI", "ADDK", "SUBK", "MULK", "MODK", "POWK", "DIVK", "IDIVK",
    "BANDK", "BORK", "BXORK", "SHRI", "SHLI", "ADD", "SUB", "MUL", "MOD",
    "POW", "DIV", "IDIV", "BAND", "BOR", "BXOR", "SHL", "SHR", "MMBIN",
    "MMBINI", "MMBINK", "UNM", "BNOT", "NOT", "LEN", "CONCAT", "CLOSE", "TBC",
    "JMP", "EQ", "LT", "LE", "EQK", "EQI", "LTI", "LEI", "GTI", "GEI", "TEST",
    "TESTSET", "CALL", "TAILCALL", "RETURN", "RETURN0", "RETURN1", "FORLOOP",
    "FORPREP", "TFORPREP", "TFORCALL", "TFORLOOP", "SETLIST", "CLOSURE",
    "VARARG", "VARARGPREP", "EXTRAARG",
)

_HEADER_SIZE = 32
_SIGNATURE = b"\x1bLua"

_TT_NIL, _TT_FALSE, _TT_TRUE = 0x00, 0x01, 0x11
_TT_INT, _TT_FLOAT = 0x03, 0x13
_TT_SHORT_STR, _TT_LONG_STR = 0x04, 0x14


class LuacError(ValueError):
    """字节码不符合已观测的《白银之城》Lua 5.4 变体格式。"""


@dataclass(frozen=True)
class Constant:
    kind: str  # nil | false | true | int | float | str
    value: object = None


@dataclass
class Proto:
    source: str | None
    line_defined: int
    last_line_defined: int
    num_params: int
    is_vararg: bool
    max_stack: int
    code: list[int] = field(default_factory=list)
    constants: list[Constant] = field(default_factory=list)
    upvalues: list[tuple[int, int, int]] = field(default_factory=list)
    protos: list["Proto"] = field(default_factory=list)
    line_info: list[int] = field(default_factory=list)
    abs_line_info: list[tuple[int, int]] = field(default_factory=list)
    local_vars: list[tuple[str | None, int, int]] = field(default_factory=list)
    upvalue_names: list[str | None] = field(default_factory=list)

    def walk(self, path: str = "0"):
        """深度优先遍历本原型及其嵌套函数，yield ``(path, proto)``。"""
        yield path, self
        for index, child in enumerate(self.protos):
            yield from child.walk(f"{path}.{index}")

    def string_constants(self) -> list[str]:
        return [c.value for c in self.constants if c.kind == "str" and isinstance(c.value, str)]


@dataclass
class _Reader:
    data: bytes
    pos: int = _HEADER_SIZE

    def byte(self) -> int:
        if self.pos >= len(self.data):
            raise LuacError(f"truncated at offset {self.pos}")
        value = self.data[self.pos]
        self.pos += 1
        return value

    def raw(self, size: int) -> bytes:
        end = self.pos + size
        if end > len(self.data):
            raise LuacError(f"truncated at offset {self.pos} (need {size} bytes)")
        chunk = self.data[self.pos:end]
        self.pos = end
        return chunk

    def uint(self) -> int:
        """大端 base-128，最高位 0x80 标在最后一个字节。"""
        value = 0
        for _ in range(10):  # 64 位值最多 10 组 7 bit
            b = self.byte()
            value = (value << 7) | (b & 0x7F)
            if b & 0x80:
                return value
        raise LuacError(f"varint too long at offset {self.pos}")

    def string(self) -> str | None:
        size = self.uint()
        if size == 0:
            return None
        return self.raw(size - 1).decode("utf-8", "replace")

    def integer(self) -> int:
        return struct.unpack("<q", self.raw(8))[0]

    def number(self) -> float:
        return struct.unpack("<d", self.raw(8))[0]


def _parse_proto(r: _Reader) -> Proto:
    proto = Proto(
        source=r.string(),
        line_defined=r.uint(),
        last_line_defined=r.uint(),
        num_params=r.byte(),
        is_vararg=bool(r.byte()),
        max_stack=r.byte(),
    )
    ncode = r.uint()
    proto.code = list(struct.unpack(f"<{ncode}I", r.raw(4 * ncode))) if ncode else []
    nk = r.uint()
    for _ in range(nk):
        tag = r.byte()
        if tag == _TT_NIL:
            proto.constants.append(Constant("nil"))
        elif tag == _TT_FALSE:
            proto.constants.append(Constant("false", False))
        elif tag == _TT_TRUE:
            proto.constants.append(Constant("true", True))
        elif tag == _TT_INT:
            proto.constants.append(Constant("int", r.integer()))
        elif tag == _TT_FLOAT:
            proto.constants.append(Constant("float", r.number()))
        elif tag in (_TT_SHORT_STR, _TT_LONG_STR):
            proto.constants.append(Constant("str", r.string()))
        else:
            raise LuacError(f"unknown constant tag 0x{tag:02x} at offset {r.pos - 1}")
    nup = r.uint()
    proto.upvalues = [(r.byte(), r.byte(), r.byte()) for _ in range(nup)]
    np = r.uint()
    proto.protos = [_parse_proto(r) for _ in range(np)]
    # 调试信息
    proto.line_info = list(r.raw(r.uint()))
    nabs = r.uint()
    proto.abs_line_info = [(r.uint(), r.uint()) for _ in range(nabs)]
    nloc = r.uint()
    for _ in range(nloc):
        name = r.string()
        startpc = r.uint()
        endpc = r.uint()
        proto.local_vars.append((name, startpc, endpc))
    nupn = r.uint()
    proto.upvalue_names = [r.string() for _ in range(nupn)]
    return proto


def parse(data: bytes) -> Proto:
    """解析单个已编译 ``.luac`` chunk，返回顶层原型。

    解析失败抛出 :class:`LuacError`；成功时要求恰好消耗完全部字节。
    """
    if len(data) < _HEADER_SIZE:
        raise LuacError(f"file too short: {len(data)} bytes")
    if data[:4] != _SIGNATURE:
        raise LuacError("not a Lua chunk (bad signature)")
    if data[4] != 0x54 or data[5] != 0x00:
        raise LuacError(f"unexpected Lua version/format: {data[4]:#x}/{data[5]:#x}")
    if data[6:12] != b"\x19\x93\r\n\x1a\n":
        raise LuacError("unexpected LUAC_DATA")
    if data[12] != 4 or data[13] != 8 or data[14] != 8:
        raise LuacError(f"unexpected integer/size types: {data[12]}/{data[13]}/{data[14]}")
    reader = _Reader(data)
    proto = _parse_proto(reader)
    if reader.pos != len(data):
        raise LuacError(f"{len(data) - reader.pos} trailing bytes after top-level prototype")
    return proto


def instruction_name(instruction: int) -> str:
    opcode = instruction & 0x7F
    return OPNAMES[opcode] if opcode < len(OPNAMES) else f"OP_{opcode}"


def decode_instruction(instruction: int) -> dict[str, int]:
    """按 Lua 5.4 iABC/iABx/iAsBx/Ax 格式给出各字段（未经过重排，仅供参考）。"""
    return {
        "op": instruction & 0x7F,
        "A": (instruction >> 7) & 0xFF,
        "k": (instruction >> 15) & 0x01,
        "B": (instruction >> 16) & 0xFF,
        "C": (instruction >> 24) & 0xFF,
        "Bx": (instruction >> 15) & 0x1FFFF,
        "Ax": (instruction >> 7) & 0x1FFFFFF,
    }

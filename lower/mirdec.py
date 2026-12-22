#!/usr/bin/env python3
# Copyright 2026 Anthropic PBC
# SPDX-License-Identifier: Apache-2.0
#
# From punnerud/rattle-macos: see ../NOTICE.
"""Reads the MIR that `rattle mir` writes, and prints it as text.

The grammar below is copied from compiler/mir/src (body.rt, rvalue.rt, ty.rt, operator.rt, item.rt,
constant.rt) and the packing rules of pack.rt, raw.rt, list.rt and derive.rt:
  - an enum is its variant's number as one byte, then its fields in order;
  - a struct is its fields in order;
  - u32 (Local, TermIndex, counts): one byte below 255, or 255 and four bytes LE;
  - u64 and ItemId: eight bytes LE; bool: one byte;
  - u128: 0 + u32, 1 + u64, or 2 + u64 low + u64 high;
  - i64: bool negative, then u64 distance (n or -1-n);
  - Option<T>: 0, or 1 + T; (A, B): A then B;
  - List<T>, Body, Constants, Repeated: a RawList, which is 0 (empty), or u32 (count + 1) then a u32
    LE byte length and that many bytes holding `count` elements. Constants with count 0 are raw u8s.
The file around it: the header and the limits (compiler/cli/src/header.rt, disk.rt), then
encoding::to_bytes((Unit, Foreign)) with an 8-byte checksum. A Unit is two lists (compact length) of
Named items: ItemId (u64), Name (compact length + UTF-8), and the packed item as u32-LE-counted bytes.

Every read is checked: a packed item must be consumed exactly, and so must every RawList's bytes,
so a grammar mistake shows up as an error and not as a wrong program.
"""
import os
import struct
import sys


class Bad(Exception):
    pass


class R:
    def __init__(self, data, pos=0, end=None):
        self.d = data
        self.p = pos
        self.end = len(data) if end is None else end

    def byte(self):
        if self.p >= self.end:
            raise Bad("past the end at %d" % self.p)
        b = self.d[self.p]
        self.p += 1
        return b

    def take(self, n):
        if self.p + n > self.end:
            raise Bad("past the end at %d (+%d)" % (self.p, n))
        s = self.d[self.p:self.p + n]
        self.p += n
        return s

    def le(self, n):
        return int.from_bytes(self.take(n), "little")

    def done(self):
        return self.p == self.end


# ---- packed numbers (mir/src/pack.rt)

def u32(r):
    b = r.byte()
    return b if b < 255 else r.le(4)


def u64(r):
    return r.le(8)


def boolean(r):
    b = r.byte()
    if b > 1:
        raise Bad("bool %d" % b)
    return b == 1


def u128(r):
    k = r.byte()
    if k == 0:
        return u32(r)
    if k == 1:
        return u64(r)
    if k == 2:
        lo = u64(r)
        return lo + (u64(r) << 64)
    raise Bad("u128 kind %d" % k)


def i64(r):
    neg = boolean(r)
    d = u64(r)
    return -1 - d if neg else d


def counted(r):
    n = r.le(4)
    return r.take(n)


def option(f):
    def go(r):
        t = r.byte()
        if t == 0:
            return None
        if t == 1:
            return f(r)
        raise Bad("option tag %d" % t)
    return go


def pair(a, b):
    return lambda r: (a(r), b(r))


def rawlist(r):
    """(count, bytes) of a RawList."""
    first = u32(r)
    if first == 0:
        return 0, b""
    return first - 1, counted(r)


def lst(f):
    def go(r):
        n, data = rawlist(r)
        sub = R(data)
        out = [f(sub) for _ in range(n)]
        if not sub.done():
            raise Bad("list has %d bytes left" % (sub.end - sub.p))
        return out
    return go


# ---- the grammar: name -> ('enum', [(variant, [fields])]) or ('struct', [(field, type)])

G = {}


def enum(name, *variants):
    G[name] = ("enum", [(v[0], list(v[1:])) for v in variants])


def struct(name, *fields):
    G[name] = ("struct", list(fields))


enum("IntTy", ("U8",), ("U16",), ("U32",), ("U64",), ("U128",), ("I8",), ("I16",), ("I32",), ("I64",), ("I128",))
enum("Format", ("Binary32",), ("Binary64",))
enum("Ty", ("Unit",), ("Bool",), ("Usize",), ("Isize",), ("RawPointer",), ("NonNull",), ("Int", "IntTy"),
     ("Float", "Format"), ("MaybeNan", "Format"), ("Term", "u32"))
enum("Term", ("Type", "Ty"), ("FixedArray", "Ty", "u64"), ("FixedSimd", "Ty", "u32"), ("MaybeUninit", "Ty"),
     ("Named", "u64", "List<u32>"), ("Const", "u64"), ("Array", "u32", "u32"), ("Simd", "u32", "u32"),
     ("Impl", "u64", "List<u32>"), ("Part", "u32", "u32"), ("Apply", "u32", "List<u32>"))
enum("Mode", ("Strict",), ("Wrapping",), ("Saturating",), ("AnyNan",))
enum("Rounding", ("TowardZero",), ("TowardNegative",), ("TowardPositive",), ("TiesAway",), ("TiesEven",))
enum("UnaryOp", ("Neg",), ("Not",), ("Abs", "Mode"), ("LeadingZeros",), ("TrailingZeros",), ("CountOnes",),
     ("SwapBytes",), ("ReverseBits",), ("IsNan",), ("Canonical",), ("Sqrt", "Mode"), ("ToWhole", "Mode", "Rounding"))
enum("BinaryOp", ("Add", "Mode"), ("Sub", "Mode"), ("Mul", "Mode"), ("Div", "Mode"), ("Rem", "Mode"),
     ("Min", "Mode"), ("Max", "Mode"), ("Minimum", "Mode"), ("Maximum", "Mode"), ("CopySign",), ("BitAnd",),
     ("BitOr",), ("BitXor",), ("BitNand",), ("Shl", "Mode"), ("Shr", "Mode"), ("RotateLeft",), ("RotateRight",),
     ("BitDeposit",), ("BitExtract",), ("CarrylessMul",), ("Eq",), ("Ne",), ("Lt",), ("Le",), ("Gt",), ("Ge",),
     ("ThreeWay",))
enum("WideOp", ("OverflowingAdd",), ("OverflowingSub",), ("OverflowingMul",), ("WideningMul",),
     ("WideningCarrylessMul",))
enum("BulkOp", ("CopyBytes",), ("CopyNonoverlapping",), ("FillBytes",), ("CompareBytes",))
enum("Ordering", ("AcquireRelease",), ("SeqCst",))
enum("Intrinsic", ("Wide", "WideOp", "Ty"), ("FunnelShl",), ("FunnelShr",), ("Select", "Ty"), ("Repeat", "Ty"),
     ("BlackBox", "Ty"), ("Transmute", "Ty", "Ty"), ("Prefetch",), ("SpinLoop",), ("Offset",), ("Distance",),
     ("Addr",), ("WithAddr",), ("ExposeProvenance",), ("WithExposedProvenance",), ("MapPages",), ("UnmapPages",),
     ("AtomicLoad", "Ordering", "Ty"), ("AtomicStore", "Ordering", "Ty"), ("Swap", "Ordering", "Ty"),
     ("CompareExchange", "Ordering", "Ty"), ("Fetch", "BinaryOp", "Ordering", "Ty"), ("Fence",), ("Spawn",),
     ("Wait",), ("Wake",), ("SystemCall", "SystemCall"), ("RemapPages",))
enum("Operand", ("Copy", "u32"), ("Constant", "Ty", "u64"), ("WideConstant", "Ty", "u128"))
enum("Projection", ("Field", "u32", "u32"), ("Element", "Operand"), ("Further", "Operand"), ("Unaligned",))
struct("Place", ("pointer", "Operand"), ("ty", "Ty"), ("projections", "List<Projection>"))
enum("GenericArg", ("Known", "u32"), ("FromTable", "Operand"), ("TablePart", "Operand", "u32"))
enum("FunctionRef", ("Function", "u64", "List<GenericArg>"), ("Method", "GenericArg", "u64", "u32", "List<GenericArg>"),
     ("Indirect", "Operand"), ("IndirectC", "Operand"))
enum("Rvalue", ("Operand", "Operand"), ("Unary", "UnaryOp", "Ty", "Operand"),
     ("Binary", "BinaryOp", "Ty", "Operand", "Operand"), ("MulAdd", "Mode", "Ty", "Operand", "Operand", "Operand"),
     ("Cast", "Ty", "Ty", "Operand"), ("TruncatingCast", "Ty", "Ty", "Operand"),
     ("SaturatingCast", "Ty", "Ty", "Operand"), ("BitCast", "Ty", "Ty", "Operand"),
     ("RoundingCast", "Mode", "Ty", "Ty", "Operand"), ("ChooseBits", "Format", "Operand"),
     ("Construct", "Ty", "u32", "List<Operand>"), ("Extract", "Operand", "u32", "u32"), ("VariantOf", "Operand"),
     ("Load", "Place"), ("AddressOf", "Place"), ("VariantAt", "Place"), ("SizeOf", "Ty"), ("AlignOf", "Ty"),
     ("SizeFrom", "GenericArg"), ("AlignFrom", "GenericArg"), ("ConstValue", "u32"),
     ("IsSame", "GenericArg", "GenericArg"), ("FunctionPointer", "FunctionRef"), ("CFunctionPointer", "u64"),
     ("TablePointer", "u32"), ("StaticPointer", "u64"), ("ThreadLocalPointer", "u64"),
     ("Intrinsic", "Intrinsic", "List<Operand>"))
enum("Mask", ("TrueLanes", "Operand"), ("TopBits", "Operand"), ("SetBits", "Operand"), ("FirstLanes", "Operand"))
enum("VectorOp", ("EachLane", "Rvalue"), ("AllOnesIf", "Rvalue"), ("LaneIndices",),
     ("Select", "Mask", "Operand", "Operand"), ("Fold", "BinaryOp", "Operand", "Operand"),
     ("GetLane", "Operand", "Operand"), ("SetLane", "Operand", "Operand", "Operand"),
     ("Shuffle", "Operand", "Operand", "List<u32>"), ("ShuffleBy", "Operand", "Operand", "Operand"),
     ("Swizzle", "Option<u32>", "Operand", "Operand"), ("ToBools", "Mask"), ("ToBitmask", "Operand"),
     ("FromArray", "Operand"), ("ToArray", "Operand"), ("Reinterpret", "Operand"),
     ("MaskedLoad", "Mask", "Operand", "Operand"), ("Gather", "Mask", "Operand", "Operand"),
     ("MaskedStore", "Mask", "Operand", "Operand"), ("Scatter", "Mask", "Operand", "Operand"),
     ("Sha256Rounds", "Operand", "Operand"), ("Sha256Schedule", "Operand"))
enum("AbortKind", ("UserAbort",), ("StackOverflow",), ("HeapOverflow",), ("TypeOverflow",), ("TableOverflow",))
struct("Arm", ("keys", "List<u128>"), ("body", "Body"))
enum("Statement", ("Assign", "u32", "Rvalue"), ("Store", "Place", "Operand"), ("Vector", "u32", "VectorOp"),
     ("Bulk", "u32", "BulkOp", "List<Operand>"), ("Call", "u32", "FunctionRef", "List<Operand>"),
     ("ReadConstant", "u32", "GenericArg", "u64", "u32"), ("WithStorage", "u32", "Ty", "Body"),
     ("WithWitness", "Operand", "u64", "List<Term>", "List<Ty>", "Body"), ("Cond", "Operand", "Body", "Body"),
     ("Switch", "Operand", "List<Arm>", "Body"), ("Block", "Body"), ("Loop", "Body"), ("Exit", "u32"),
     ("Return", "Operand"), ("Label", "u32"), ("Abort", "AbortKind"), ("Unreachable",))
enum("Constant", ("Scalar", "Ty", "u128"), ("Aggregate", "Ty", "u32", "Constants"), ("Function", "u64", "List<u32>"),
     ("Table", "u32"), ("Static", "u64", "u64"), ("Repeat", "Ty", "u64", "Repeated"))
struct("Generics", ("parameter_count", "u32"), ("terms", "List<Term>"))
enum("Entry", ("Start",), ("Resume", "Place", "u32", "u32"))
struct("Function", ("generics", "Generics"), ("parameters", "List<Ty>"), ("result", "Ty"),
       ("variables", "List<Ty>"), ("entry", "Entry"), ("body", "Body"))
struct("Repr", ("orders", "List<List<u32>>"), ("discriminants", "List<i64>"), ("tag", "Option<IntTy>"),
       ("align", "u64"), ("valid", "Option<(u64,u64)>"))
struct("TypeDefinition", ("generics", "Generics"), ("variants", "List<List<Ty>>"), ("repr", "Repr"),
       ("hides_niche", "bool"))
struct("Method", ("function", "u64"), ("arguments", "List<u32>"))
enum("ImplConstant", ("InStatic", "u64"), ("Forwarded", "u32", "u64", "u32"), ("ConstParameter", "u32"))
struct("Impl", ("trait_id", "u64"), ("generics", "Generics"), ("parts", "List<u32>"),
       ("constants", "List<ImplConstant>"), ("methods", "List<Method>"))
struct("ThreadLocal", ("terms", "List<Term>"), ("ty", "Ty"))
struct("Static", ("id", "u64"), ("terms", "List<Term>"), ("ty", "Ty"), ("initial", "Constant"), ("writable", "bool"))
enum("Declaration", ("Type", "TypeDefinition"), ("Impl", "Impl"), ("ThreadLocal", "ThreadLocal"), ("Static", "Static"))


class Node(tuple):
    """An enum value: (variant, field...)."""
    @property
    def kind(self):
        return self[0]


def constants(r):
    n, data = rawlist(r)
    if n == 0:
        return ("Bytes", data)
    sub = R(data)
    out = [read("Constant", sub) for _ in range(n)]
    if not sub.done():
        raise Bad("constants left over")
    return ("List", out)


def repeated(r):
    n, data = rawlist(r)
    sub = R(data)
    out = [read("Constant", sub) for _ in range(n)]
    if n != 1 or not sub.done():
        raise Bad("repeated with %d elements" % n)
    return out[0]


def body(r):
    return lst(lambda s: read("Statement", s))(r)


PRIM = {"u32": u32, "u64": u64, "u128": u128, "i64": i64, "bool": boolean,
        "Body": body, "Constants": constants, "Repeated": repeated,
        "SystemCall": lambda r: counted(r).decode("ascii")}


def read(ty, r):
    if ty in PRIM:
        return PRIM[ty](r)
    if ty.startswith("List<"):
        inner = ty[5:-1]
        return lst(lambda s: read(inner, s))(r)
    if ty.startswith("Option<"):
        inner = ty[7:-1]
        return option(lambda s: read(inner, s))(r)
    if ty.startswith("("):
        a, b = ty[1:-1].split(",")
        return (read(a, r), read(b, r))
    kind, shape = G[ty]
    if kind == "struct":
        return {name: read(t, r) for name, t in shape}
    tag = r.byte()
    if tag >= len(shape):
        raise Bad("%s tag %d at %d" % (ty, tag, r.p - 1))
    name, fields = shape[tag]
    return Node((name,) + tuple(read(f, r) for f in fields))


def packed(ty, data):
    r = R(data)
    v = read(ty, r)
    if not r.done():
        raise Bad("%s: %d bytes left" % (ty, r.end - r.p))
    return v


# ---- the file around the MIR (encoding crate: compact lengths, u32 LE counted bytes, checksums)

def compact(r):
    b = r.byte()
    return b if b < 255 else r.le(4)


def name(r):
    n = compact(r)
    return r.take(n).decode("utf-8")


def unit(r):
    """codegen::Unit: functions, then declarations."""
    functions, declarations = [], []
    for out, ty in ((functions, "Function"), (declarations, "Declaration")):
        for _ in range(compact(r)):
            item_id = u64(r)
            nm = name(r)
            data = r.take(r.le(4))
            out.append((item_id, nm, packed(ty, data)))
    return functions, declarations


def find_unit(data):
    """The MIR step's file: a header, the limits, then (Unit, Foreign) and an 8-byte checksum. The header
    and limits are short, so this tries each start and keeps the first at which a Unit and then a list
    of foreign names end exactly at the checksum."""
    for start in range(0, min(len(data), 4096)):
        try:
            r = R(data, start, len(data) - 8)
            u = unit(r)
            foreign = [name(r) for _ in range(compact(r))]
            if r.done():
                return u, foreign, start, r.p
        except (Bad, UnicodeDecodeError, KeyError, IndexError, RecursionError):
            continue
    raise Bad("no Unit found")


def load(path):
    data = open(path, "rb").read()
    cache = os.environ.get("MIRDEC_CACHE")
    if cache:
        # Decoding core takes seconds in Python; a pickle keyed by the file's bytes takes a fraction.
        import hashlib
        import pickle
        key = os.path.join(cache, hashlib.sha256(data).hexdigest()[:32] + ".pickle")
        if os.path.exists(key):
            with open(key, "rb") as f:
                return pickle.load(f)
        m = load_bytes(data)
        os.makedirs(cache, exist_ok=True)
        with open(key + ".tmp%d" % os.getpid(), "wb") as f:
            pickle.dump(m, f, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(key + ".tmp%d" % os.getpid(), key)
        return m
    return load_bytes(data)


def load_bytes(data):
    (functions, declarations), foreign, start, end = find_unit(data)
    return {"functions": functions, "declarations": declarations, "foreign": foreign, "start": start,
            "end": end, "size": len(data)}


def checksum(data):
    """encoding/src/checksum.rt, including its final zero-padded block."""
    mask = (1 << 64) - 1
    for_word = 0xd6b14c937e25a8f7
    for_state = 0x8f3ad52c69e41b7d

    def mix(state, word):
        value = state ^ ((word * for_word) & mask)
        rotated = ((value << 29) | (value >> 35)) & mask
        return (rotated * for_state) & mask

    lanes = [for_state] * 4
    for start in range(0, len(data) + 1, 32):
        block = data[start:start + 32].ljust(32, b"\0")
        for index in range(4):
            word = int.from_bytes(block[index * 8:index * 8 + 8], "little")
            lanes[index] = mix(lanes[index], word)
    state = len(data)
    for lane in lanes:
        state = mix(state, lane)
    return state.to_bytes(8, "little")


def load_verdict(path):
    """Read the exact whole-program MIR emitted by `rattle verdict --mir`.

    compiler/cli/src/mir_file.rt defines the file as the limits and entry ID,
    a list of Units, and a Rope of optional optimizer hints. LLVM lowers the
    original Units and has no use for the hints. Check the entire file's
    native checksum and consume every field without searching for a header.
    The caller is responsible for obtaining the file from a successful verdict.
    """
    import hashlib
    with open(path, "rb") as stream:
        data = stream.read()
    payload, stored = data[:-8], data[-8:]
    if checksum(payload) != stored:
        raise Bad("invalid verdict MIR checksum")
    r = R(payload)
    max_type_depth = r.le(4)
    main_id = r.le(8)
    count = compact(r)
    if count == 0:
        raise Bad("verdict contains no crates")
    functions, declarations = [], []
    for _ in range(count):
        crate_functions, crate_declarations = unit(r)
        functions.extend(crate_functions)
        declarations.extend(crate_declarations)
    # Rope = list of (u64-counted bytes, u64 zero-fill count). Hints are not
    # used by this backend, so skip the runs without expanding their zeros.
    for _ in range(compact(r)):
        r.take(r.le(8))
        r.le(8)
    if not r.done():
        raise Bad("trailing bytes in verdict MIR")
    if main_id not in {item_id for item_id, _, _ in functions}:
        raise Bad("verdict entry is missing from its MIR")
    return {"functions": functions, "declarations": declarations, "foreign": [],
            "main_id": main_id, "max_type_depth": max_type_depth, "crate_count": count,
            "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}


# ---- text

def show(v):
    if isinstance(v, Node):
        if len(v) == 1:
            return v[0]
        return "%s(%s)" % (v[0], ", ".join(show(x) for x in v[1:]))
    if isinstance(v, dict):
        return "{%s}" % ", ".join("%s: %s" % (k, show(x)) for k, x in v.items())
    if isinstance(v, list):
        return "[%s]" % ", ".join(show(x) for x in v)
    if isinstance(v, tuple):
        if v and v[0] == "Bytes":
            return "b%r" % bytes(v[1])
        return "(%s)" % ", ".join(show(x) for x in v)
    if isinstance(v, (bytes, bytearray)):
        return "b%r" % bytes(v)
    return repr(v)


def print_body(stmts, ind, out):
    for s in stmts:
        k = s[0]
        p = "  " * ind
        if k in ("Block", "Loop"):
            out.append(p + k.lower() + " {")
            print_body(s[1], ind + 1, out)
            out.append(p + "}")
        elif k == "Cond":
            out.append(p + "if %s {" % show(s[1]))
            print_body(s[2], ind + 1, out)
            out.append(p + "} else {")
            print_body(s[3], ind + 1, out)
            out.append(p + "}")
        elif k == "Switch":
            out.append(p + "switch %s {" % show(s[1]))
            for arm in s[2]:
                out.append(p + "  %s => {" % show(arm["keys"]))
                print_body(arm["body"], ind + 2, out)
                out.append(p + "  }")
            out.append(p + "  _ => {")
            print_body(s[3], ind + 2, out)
            out.append(p + "  }")
            out.append(p + "}")
        elif k == "WithStorage":
            out.append(p + "with_storage _%d: %s {" % (s[1], show(s[2])))
            print_body(s[3], ind + 1, out)
            out.append(p + "}")
        elif k == "WithWitness":
            out.append(p + "with_witness %s trait %d terms %s vars %s {" % (show(s[1]), s[2], show(s[3]), show(s[4])))
            print_body(s[5], ind + 1, out)
            out.append(p + "}")
        elif k == "Assign":
            out.append(p + "_%d = %s" % (s[1], show(s[2])))
        elif k == "Call":
            out.append(p + "_%d = call %s(%s)" % (s[1], show(s[2]), ", ".join(show(a) for a in s[3])))
        else:
            out.append(p + show(s))


def text(m):
    out = []
    for item_id, nm, f in m["functions"]:
        out.append("fn %s #%d generics %s" % (nm, item_id, show(f["generics"])))
        out.append("  params %s -> %s" % (show(f["parameters"]), show(f["result"])))
        out.append("  vars %s entry %s" % (show(f["variables"]), show(f["entry"])))
        print_body(f["body"], 1, out)
    for item_id, nm, d in m["declarations"]:
        out.append("decl %s #%d %s" % (nm, item_id, show(d)))
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    # Through the module, so that a cached pickle names mirdec.Node and not __main__.Node.
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import mirdec
    m = mirdec.load(sys.argv[1])
    sys.stderr.write("%s: %d functions, %d declarations, Unit at bytes %d..%d of %d\n" % (
        sys.argv[1], len(m["functions"]), len(m["declarations"]), m["start"], m["end"], m["size"]))
    sys.stdout.write(mirdec.text(m))

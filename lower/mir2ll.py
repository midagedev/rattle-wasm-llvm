#!/usr/bin/env python3
# Copyright 2026 Anthropic PBC
# SPDX-License-Identifier: Apache-2.0
#
# From punnerud/rattle-macos, where it lowers for macOS, and changed here: see ../NOTICE.
"""Variant B's prototype: Rattle MIR to textual LLVM IR.

    mir2ll.py [--target TRIPLE] [--proved] -o OUT.ll CRATE.mir... [--main NAME]
    mir2ll.py --verdict -o OUT.ll PROGRAM.mir

It reads every crate's MIR, starts at the program's `main` (a function that takes nothing and returns
a `u8`, as compiler/backend/runtime requires), and lowers every function it reaches, specialized for
its generic arguments. MIR says that a generic function means one tree per list of generic arguments
(logic/semantics/denotation/src/Denotation.antt, `denotation`), so specializing keeps its meaning.

How MIR maps to LLVM:
  - Every local gets an alloca of its Rattle layout's size and alignment (layout.py, from the logic's
    Layout rules), and fields lie at the offsets that layout gives. Scalars (integers, bool, floats,
    pointers) are SSA values when read; everything else stays in memory and moves by memcpy.
  - Control flow is structured: a block's exit jumps to its end, a loop's exit to its top, and only
    blocks and loops count as levels (Denotation.antt: after_block, after_iteration).
  - What MIR calls a fault is undefined behaviour, which only a proof rules out. By default (an
    unproved build) the lowering keeps LLVM from turning faults into worse than the baseline does:
    no nsw/nuw/exact/inbounds/noalias, no TBAA, shifts masked, division guarded and `unreachable`
    lowered to a trap. `--proved` (for a program with a verdict) emits nsw/nuw on strict arithmetic
    and `unreachable` for MIR's unreachable, both of which MIR's semantics justify.
  - A panic (abort user_abort) is an illegal instruction, so the process dies by SIGILL as with
    Rattle's own backends; the other aborts are a breakpoint (SIGTRAP).
  - System calls go to the C runtime (rt/), which answers them per OS.

  - A table, which is how a `dyn` names its witness at run time, holds that witness's number. A method,
    constant or part of it is in a constant array by that number, and with_witness is a switch over it.

What is not lowered (the function gets a trap and a note on stderr, and --strict makes it an error):
coroutines (Entry::Resume), most of
the vector operations, and a few rare operators. See README.md.
"""
import argparse
import hashlib
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mirdec  # noqa: E402
from layout import (INT_BITS, NO_NICHE, NoLayout, arrangement, round_up, scalar_layout,  # noqa: E402
                    tags_differ, MAX_TYPE_SIZE)


class Unsupported(Exception):
    pass


class Aborts(Exception):
    """What the statement does whenever it runs, by the semantics: abort with this kind. A body that is lowered
    for a witness that it never gets may have such statements."""


SIGNED = {"I8", "I16", "I32", "I64", "I128"}
FLOAT = {"F32": "float", "F64": "double", "MN32": "float", "MN64": "double"}
MAX_TYPE_DEPTH = 128
# Every function is specialized, so one that calls itself with a deeper type each time has no end.
MAX_NESTING = 512
# A with_witness has a copy of its body for each witness, so many inside each other have no end either.
MAX_BODIES = 20000
ABORTS = ["UserAbort", "StackOverflow", "HeapOverflow", "TypeOverflow", "TableOverflow"]


class Concrete(tuple):
    """A type, a const or a witness: ("inst", id, arguments) and so on. There is one object of each, made by
    `concrete`, and it keeps its hash and its digest: a witness names its parts again and again, so walking
    a deep one takes time exponential in its depth."""

    def __hash__(self):
        return self.hash

    def __eq__(self, other):
        return self is other or (type(other) is not Concrete and tuple.__eq__(self, other))

    def __ne__(self, other):
        return not self == other

    def __repr__(self):  # what `mangle` reads
        return self.digest


CONCRETES = {}


def concrete(*parts):
    c = CONCRETES.get(parts)
    if c is None:
        c = CONCRETES[parts] = Concrete(parts)
        c.hash = hash(parts)
        inner = parts[-1] if type(parts[-1]) is tuple else parts[1:]
        c.nesting = 1 + max((part.nesting for part in inner if type(part) is Concrete), default=0)
        c.digest = hashlib.sha256(repr(parts).encode()).hexdigest()[:24]
    return c


def ty_scalar(t):
    """A MIR Ty that names a scalar, as a Concrete, or None for Term."""
    k = t[0]
    if k == "Usize":
        return ("s", "U64")
    if k == "Isize":
        return ("s", "I64")
    if k == "Int":
        return ("s", t[1][0])
    if k == "Float":
        return ("s", "F32" if t[1][0] == "Binary32" else "F64")
    if k == "MaybeNan":
        return ("s", "MN32" if t[1][0] == "Binary32" else "MN64")
    if k in ("Unit", "Bool", "RawPointer", "NonNull"):
        return ("s", k)
    return None


def show_c(c, depth=4):
    if c is None:
        return "?"
    if not depth:
        return "..."
    if c[0] == "s":
        return c[1]
    if c[0] == "arr":
        return "[%s; %d]" % (show_c(c[1], depth - 1), c[2])
    if c[0] == "simd":
        return "simd<%s, %d>" % (show_c(c[1], depth - 1), c[2])
    if c[0] == "mu":
        return "mu<%s>" % show_c(c[1], depth - 1)
    if c[0] == "const":
        return str(c[1])
    return "%s#%x<%s>" % (c[0], c[1] & 0xffff, ", ".join(show_c(a, depth - 1) for a in c[2]))


class Program:
    def __init__(self, paths, verdict=None):
        self.functions, self.types, self.impls, self.statics, self.tls, self.names = {}, {}, {}, {}, {}, {}
        self.foreign = set()
        self.max_type_depth = verdict["max_type_depth"] if verdict else MAX_TYPE_DEPTH
        modules = [verdict] if verdict is not None else (mirdec.load(p) for p in paths)
        for m in modules:
            for item_id, name, f in m["functions"]:
                self.functions[item_id] = f
                self.names[item_id] = name
            for item_id, name, d in m["declarations"]:
                self.names[item_id] = name
                kind = d[0]
                if kind == "Type":
                    self.types[item_id] = d[1]
                elif kind == "Impl":
                    self.impls[item_id] = d[1]
                elif kind == "Static":
                    self.statics[d[1]["id"]] = d[1]
                    self.names[d[1]["id"]] = name
                elif kind == "ThreadLocal":
                    self.tls[item_id] = d[1]
        self.layouts = {}
        self.imports, self.exports, self.entries, self.wrappers = {}, [], set(), {}
        self.pointer_calls = set()
        self.read_foreign()

    def read_foreign(self):
        """extern "C" items, from the records that lowering leaves in `generated_*` statics: an 8-byte id,
        the item's path, a kind (0 an import, 2 a call of an `extern "C" fn` pointer, 3 an `extern "C" fn` of
        ours), and an optional C name (a byte that is 1 if there is one, then the name, counted by one
        byte). Ours has one only if it's exported.
        A call to an import goes to its adapter, `PATH::adapter`, which the link would write; here it is
        a direct C call, which LLVM lowers by the target's C ABI."""
        def fnv(h, b):
            for c in b:
                h = ((h ^ c) * 0x100000001b3) & 0xffffffffffffffff
            return ((h ^ 0xff) * 0x100000001b3) & 0xffffffffffffffff
        ext = fnv(0xcbf29ce484222325, b"extern")
        by_name = {n: i for i, n in self.names.items() if i in self.functions}
        for sid, st in self.statics.items():
            if not self.names.get(sid, "").startswith("generated_"):
                continue
            init = st["initial"]
            if init[0] != "Aggregate" or init[3][0] != "Bytes":
                continue
            b = bytes(init[3][1])
            try:
                n = b[8]
                path = b[9:9 + n].decode()
                kind = b[9 + n]
                if kind == 3 and path in by_name:
                    self.entries.add(by_name[path])
                if kind == 2:
                    self.pointer_calls.add(fnv(ext, (path + "::adapter").encode()))
                if b[10 + n] != 1:
                    continue
                m = b[11 + n]
                cname = b[12 + n:12 + n + m].decode()
            except (IndexError, UnicodeDecodeError):
                continue
            if kind == 0:
                self.imports[fnv(ext, (path + "::adapter").encode())] = cname
                if path in by_name:
                    self.wrappers[by_name[path]] = cname
            elif kind == 3 and path in by_name:
                self.exports.append((by_name[path], cname))

    # ---- Types.antt: environments, parts, variants

    def concrete_type(self, env, t):
        s = ty_scalar(t)
        if s is not None:
            return s
        i = t[1]
        if i >= len(env) or env[i] is None:
            raise Unsupported("term %d has no value" % i)
        return env[i]

    def concrete_term(self, env, term, depth):
        k = term[0]
        if k == "Type":
            return self.concrete_type(env, term[1])
        if k == "FixedArray":
            return concrete("arr", self.concrete_type(env, term[1]), term[2])
        if k == "FixedSimd":
            return concrete("simd", self.concrete_type(env, term[1]), term[2])
        if k == "MaybeUninit":
            return concrete("mu", self.concrete_type(env, term[1]))
        if k == "Named":
            return concrete("inst", term[1], tuple(self.look(env, i) for i in term[2]))
        if k == "Const":
            return concrete("const", term[1])
        if k == "Array":
            n = self.look(env, term[2])
            return concrete("arr", self.look(env, term[1]), n[1])
        if k == "Simd":
            n = self.look(env, term[2])
            return concrete("simd", self.look(env, term[1]), n[1])
        if k == "Impl":
            return concrete("wit", term[1], tuple(self.look(env, i) for i in term[2]))
        if k == "Part":
            return self.part_of(self.look(env, term[1]), term[2], depth)
        if k == "Apply":
            w = self.look(env, term[1])
            if w is None or w[0] != "wit":
                return None
            return concrete("wit", w[1], w[2] + tuple(self.look(env, i) for i in term[2]))
        raise Unsupported("term " + k)

    def look(self, env, i):
        if i >= len(env) or env[i] is None:
            raise Unsupported("term %d has no value" % i)
        return env[i]

    def environment(self, generics, args, depth=None):
        if depth is None:
            depth = self.max_type_depth
        if len(args) != generics["parameter_count"]:
            raise Unsupported("generic arity %d != %d" % (len(args), generics["parameter_count"]))
        env = list(args)
        for term in generics["terms"]:
            try:
                env.append(self.concrete_term(env, term, depth))
            except Unsupported:
                env.append(None)
        return env

    def part_of(self, witness, index, depth):
        if depth <= 0 or witness is None or witness[0] != "wit":
            return None
        impl = self.impls.get(witness[1])
        if impl is None:
            raise Unsupported("no impl %d" % witness[1])
        env = self.environment(impl["generics"], list(witness[2]), depth - 1)
        if index >= len(impl["parts"]):
            return None
        return env[impl["parts"][index]] if impl["parts"][index] < len(env) else None

    def variants_of(self, c):
        if c[0] in ("arr", "simd"):
            return [[c[1]] * c[2]]
        d = self.types[c[1]]
        env = self.environment(d["generics"], list(c[2]))
        return [[self.concrete_type(env, t) for t in v] for v in d["variants"]]

    # ---- Layout.antt

    def layout(self, c, depth=None):
        if depth is None:
            depth = self.max_type_depth + 1
        key = c
        if key in self.layouts:
            return self.layouts[key]
        if depth <= 0:
            raise NoLayout("too deep")
        k = c[0]
        if k == "s":
            lay = scalar_layout(c[1])
        elif k == "mu":
            inner = self.layout(c[1], depth - 1)
            lay = dict(size=inner["size"], align=inner["align"], inhabited=True, niche=NO_NICHE)
        elif k == "arr":
            e = self.layout(c[1], depth - 1)
            n = c[2]
            lay = dict(size=n * e["size"], align=e["align"], inhabited=(n == 0 or e["inhabited"]),
                       niche=(e["niche"] if n else NO_NICHE),
                       shape=dict(variants=[[(i * e["size"], c[1]) for i in range(n)]] if n <= 4096 else None,
                                  tag=(0, 0), tags=[], untagged=0, elem=e["size"]))
        elif k == "simd":
            e = self.layout(c[1], depth - 1)
            n = c[2]
            if c[1][0] != "s" or c[1][1] == "Unit" or n <= 0 or n & (n - 1):
                raise NoLayout("simd")
            lay = dict(size=n * e["size"], align=n * e["size"], inhabited=e["inhabited"], niche=e["niche"],
                       shape=dict(variants=[[(i * e["size"], c[1]) for i in range(n)]], tag=(0, 0), tags=[],
                                  untagged=0, elem=e["size"]))
        elif k == "inst":
            d = self.types.get(c[1])
            if d is None:
                raise Unsupported("no type %d" % c[1])
            variants = self.variants_of(c)
            vl = [[self.layout(f, depth - 1) for f in v] for v in variants]
            repr_ = d["repr"]
            a = arrangement(repr_, vl)
            if not tags_differ(a["tags"]):
                raise NoLayout("tags")
            niche = a["niche"]
            if repr_["valid"] is not None:
                first, last = repr_["valid"]
                count = 256 ** a["size"]
                past = min(last + 1, count)
                niche = (0, a["size"], past % count, count - (past - first))
            if d["hides_niche"]:
                niche = NO_NICHE
            lay = dict(size=a["size"], align=a["align"], inhabited=a["inhabited"], niche=niche,
                       shape=dict(variants=[list(zip(a["offsets"][i], variants[i])) for i in range(len(variants))],
                                  tag=a["tag"], tags=a["tags"], untagged=a["untagged"]))
        else:
            raise NoLayout(k)
        if lay["size"] > MAX_TYPE_SIZE:
            raise NoLayout("too large")
        self.layouts[key] = lay
        return lay


# ---- LLVM types of scalars

def llty(c):
    """The LLVM type of a scalar Concrete, or None if it lives in memory, or 'void' for unit."""
    if c[0] != "s":
        return None
    n = c[1]
    if n == "Unit":
        return "void"
    if n == "Bool":
        return "i1"
    if n in INT_BITS:
        return "i%d" % INT_BITS[n]
    if n in FLOAT:
        return FLOAT[n]
    return "ptr"


def extension(c):
    """How a value narrower than 32 bits crosses the C ABI: on Apple's ARM64 the caller extends an
    argument and the callee extends a result, and clang relies on both."""
    if llty(c) not in ("i1", "i8", "i16"):
        return ""
    return "signext" if c[1] in SIGNED else "zeroext"


def memty(c):
    """The LLVM type a scalar has in memory (bool is a byte)."""
    t = llty(c)
    return "i8" if t == "i1" else t


def mangle(name, key):
    h = hashlib.sha256(repr(key).encode()).hexdigest()[:12]
    safe = "".join(ch if ch.isalnum() or ch in "_:." else "_" for ch in name)[-80:]
    return '"%s.%s"' % (safe, h)


class Module:
    def __init__(self, prog, args):
        self.p = prog
        self.args = args
        self.out = []
        self.decls = set()
        self.done = {}
        self.queue = []
        self.globals = []
        self.statics = {}
        self.tls = {}
        self.cfuncs = {}
        self.notes = []
        self.tables = {}      # Concrete -> the global that a table pointer to it names; its place is its number
        self.rows = {}        # what each table answers to one question: key -> (global, function, entries)
        self.openers = {}     # a function with a with_witness -> how many tables its text knows
        self.key = None       # the function that is being lowered
        self.unsupported = {}
        self.imported = {}
        self.wasm = args.target.startswith("wasm")
        self.js_exports = []
        self.import_attributes = []   # WebAssembly: the module and name of each import, as attribute groups

    def declare(self, text):
        self.decls.add(text)

    def import_from(self, module, name):
        """WebAssembly: the attribute group that names what a declaration imports."""
        if (module, name) not in self.import_attributes:
            self.import_attributes.append((module, name))
        return "#%d" % (self.import_attributes.index((module, name)) + 1)

    def function(self, fid, args):
        key = (fid, tuple(args))
        if key not in self.done:
            if fid in self.p.entries:
                self.check_c_signature(fid)
            self.check_nesting(args, self.p.names.get(fid))
            name = mangle(self.p.names.get(fid, "fn%d" % fid), key)
            self.done[key] = name
            self.queue.append(key)
        return self.done[key]

    def check_nesting(self, args, name):
        if any(type(c) is Concrete and c.nesting > MAX_NESTING for c in args):
            sys.exit("mir2ll: unsupported: %s of a type more than %d levels deep, as of a recursion that nests it" % (
                name, MAX_NESTING))

    def check_c_signature(self, fid):
        """For a function of ours that C calls."""
        f = self.p.functions[fid]
        env = self.p.environment(f["generics"], [])
        for t in list(f["parameters"]) + [f["result"]]:
            self.check_c_type(self.p.concrete_type(env, t), self.p.names.get(fid, "?"))

    def check_c_type(self, c, name):
        if llty(c) is None and self.p.layout(c)["size"]:
            raise Unsupported('a struct or slice by value in the extern "C" signature of %s' % name)

    def c_scalar(self, c, name):
        """The scalar that crosses the C ABI for a value of this type. A type around one scalar, such as a
        function pointer, crosses as that scalar. Other structs, and slices, which are two of C's
        arguments, need the C ABI's rules for aggregates, which this prototype doesn't have."""
        while llty(c) is None and c[0] == "inst":
            variants = self.p.variants_of(c)
            fields = [f for f in variants[0] if self.p.layout(f)["size"]] if len(variants) == 1 else []
            if len(fields) != 1 or self.p.layout(fields[0])["size"] != self.p.layout(c)["size"]:
                break
            c = fields[0]
        self.check_c_type(c, name)
        return c

    # ---- WebAssembly: calls to and from JavaScript

    def js_types(self, fid):
        """For a function that crosses to JavaScript: (type inside, type outside, signed) for each parameter
        that isn't `()`, and for the result, or None for `()`. An address or a size is an i32 outside, which
        JavaScript has as a number, and an i64 inside. A smaller integer or a bool is an i32 outside too. A
        u64 or i64 is a BigInt."""
        f, name = self.p.functions[fid], self.p.names.get(fid, "?")
        env = self.p.environment(f["generics"], [])

        def cross(t):
            c = self.p.concrete_type(env, t)
            inside = llty(c)
            if inside is None or inside == "i128":
                raise Unsupported("%s in the extern \"C\" signature of %s" % (show_c(c), name))
            if inside == "void":
                return None
            narrow = t[0] in ("Usize", "Isize") or inside in ("ptr", "i1", "i8", "i16")
            return inside, "i32" if narrow else inside, c[1] in SIGNED
        return [x for x in map(cross, f["parameters"]) if x], cross(f["result"])

    def js_convert(self, value, what, outward, new):
        """The lines that take a value across, and its name after them."""
        inside, outside, signed = what
        if inside == outside:
            return [], value
        a, b = (inside, outside) if outward else (outside, inside)
        if b == "i1":
            return ["%s = icmp ne i32 %s, 0" % (new, value)], new
        if outward and a in ("i64", "ptr"):
            # Aborts if the value doesn't fit.
            fn = "rattle_rt_narrow" + ("_address" if a == "ptr" else "")
            self.declare("declare i32 @%s(%s)" % (fn, a))
            return ["%s = call i32 @%s(%s %s)" % (new, fn, a, value)], new
        if "ptr" in (a, b):
            op = "ptrtoint" if a == "ptr" else "inttoptr"
        elif int(a[1:]) > int(b[1:]):
            op = "trunc"
        else:
            op = "sext" if signed else "zext"
        return ["%s = %s %s %s to %s" % (new, op, a, value, b)], new

    def export_to_js(self, fid, cname):
        params, result = self.js_types(fid)
        inner = self.function(fid, [])
        lines, args = [], []
        for i, what in enumerate(params):
            more, v = self.js_convert("%%p%d" % i, what, False, "%%a%d" % i)
            lines += more
            args.append("%s %s" % (what[0], v))
        call = "call %s @%s(%s)" % (result[0] if result else "void", inner, ", ".join(args))
        if result:
            lines.append("%r = " + call)
            more, v = self.js_convert("%r", result, True, "%o")
            lines += more + ["ret %s %s" % (result[1], v)]
        else:
            lines += [call, "ret void"]
        thunk = '@"js.%s"' % cname
        self.out.append('define %s %s(%s) #0 "wasm-export-name"="%s" {\n  %s\n}\n' % (
            result[1] if result else "void", thunk,
            ", ".join("%s %%p%d" % (w[1], i) for i, w in enumerate(params)), cname, "\n  ".join(lines)))
        self.js_exports.append(thunk)

    def import_from_js(self, cname):
        """The function that Rattle's code calls for an import, which is JavaScript's in the module `env`."""
        if cname in self.imported:
            return
        fid = next((f for f, c in self.p.wrappers.items() if c == cname), None)
        if fid is None:
            raise Unsupported("the import %s has no declaration" % cname)
        params, result = self.js_types(fid)
        lines, args = [], []
        for i, what in enumerate(params):
            more, v = self.js_convert("%%p%d" % i, what, True, "%%a%d" % i)
            lines += more
            args.append("%s %s" % (what[1], v))
        outer = '@"env.%s"' % cname
        call = "call %s %s(%s)" % (result[1] if result else "void", outer, ", ".join(args))
        if result:
            lines.append("%r = " + call)
            more, v = self.js_convert("%r", result, False, "%o")
            lines += more + ["ret %s %s" % (result[0], v)]
        else:
            lines += [call, "ret void"]
        self.imported[cname] = "declare %s %s(%s) %s" % (
            result[1] if result else "void", outer, ", ".join(w[1] for w in params), self.import_from("env", cname))
        self.out.append('define internal %s @"%s"(%s) #0 {\n  %s\n}\n' % (
            result[0] if result else "void", cname, ", ".join("%s %%p%d" % (w[0], i) for i, w in enumerate(params)),
            "\n  ".join(lines)))

    def c_pointer(self, sid):
        """The code that a pointer to this static means, if it is an `extern "C" fn` pointer. In MIR one is
        the address of a constant that has an ordinary pointer to the function, and the link puts the
        code's address in its place (compiler/backend/abi/ffi/adapters/src/pointers.rt)."""
        st = self.p.statics.get(sid)
        pointers, rest = [], [st["initial"]] if st and not st["writable"] else []
        while rest:
            k = rest.pop()
            if k[0] in ("Function", "Static"):
                pointers.append(k)
            elif k[0] == "Aggregate" and k[3][0] == "List":
                rest.extend(k[3][1])
            elif k[0] == "Repeat":
                rest.append(k[3])
        if len(pointers) != 1 or pointers[0][0] != "Function":
            return None
        _, fid, args = pointers[0]
        if fid not in self.p.entries and fid not in self.p.wrappers:
            return None
        env = self.p.environment({"parameter_count": 0, "terms": st["terms"]}, [])
        name = self.function(fid, [self.p.look(env, i) for i in args])
        # The wrapper of an import calls it, which declares it.
        return "@" + self.p.wrappers.get(fid, name)

    def static(self, sid):
        if sid == 2001 and sid not in self.p.statics:
            # ItemId::input_bounds: the runtime defines it (rt/rt.c), as compiler/backend/runtime does.
            self.declare("@rattle_input_bounds = external global [6 x i64], align 8")
            return "@rattle_input_bounds"
        if sid not in self.statics:
            code = self.c_pointer(sid)
            if code is not None:
                self.statics[sid] = code
                return code
            name = mangle(self.p.names.get(sid, "static%d" % sid), ("static", sid))
            self.statics[sid] = "@" + name
            st = self.p.statics.get(sid)
            if st is None:
                raise Unsupported("no static %d" % sid)
            env = self.p.environment({"parameter_count": 0, "terms": st["terms"]}, [])
            c = self.p.concrete_type(env, st["ty"])
            lay = self.p.layout(c)
            parts = self.constant_bytes(env, c, st["initial"], lay["size"])
            body = self.emit_bytes(parts, lay["size"])
            kind = "global" if st["writable"] else "constant"
            self.globals.append("@%s = internal %s %s, align %d" % (name, kind, body, max(lay["align"], 1)))
        return self.statics[sid]

    def thread_local(self, tid):
        if tid not in self.tls:
            tl = self.p.tls.get(tid)
            if tl is None:
                raise Unsupported("no thread local %d" % tid)
            env = self.p.environment({"parameter_count": 0, "terms": tl["terms"]}, [])
            lay = self.p.layout(self.p.concrete_type(env, tl["ty"]))
            name = "@" + mangle(self.p.names.get(tid, "tls"), ("tls", tid))
            self.globals.append("%s = internal thread_local global [%d x i8] zeroinitializer, align %d" % (
                name, max(lay["size"], 1), lay["align"]))
            self.tls[tid] = name
        return self.tls[tid]

    # ---- constants (Constants.antt): bytes, with pointers as relocations

    def constant_bytes(self, env, c, k, size):
        """A list of (offset, bytes) or (offset, ('ptr', expr)) parts."""
        out = []
        self.encode_constant(env, c, k, 0, out)
        return out

    def encode_constant(self, env, c, k, at, out):
        kind = k[0]
        lay = self.p.layout(c)
        if kind == "Scalar":
            if c[0] == "s" and c[1] in ("RawPointer", "NonNull") and k[2] != 0:
                out.append((at, ("ptr", "inttoptr (i64 %d to ptr)" % k[2])))
            elif lay["size"]:
                out.append((at, (k[2] % (256 ** lay["size"])).to_bytes(lay["size"], "little")))
            return
        if kind == "Aggregate":
            variant = k[2]
            shape = lay["shape"]
            fields = k[3]
            if fields[0] == "Bytes" and c[0] == "arr":
                if variant != 0 or len(fields[1]) != lay["size"]:
                    raise Unsupported("inconsistent array constant")
                out.append((at, bytes(fields[1])))
                return
            if fields[0] == "Bytes":
                # Each field is a `u8`, or there is none, as in a variant with no fields. They have
                # offsets and a tag like any others (compiler/mir/src/constant.rt).
                fields = ("List", [("Scalar", ("Int", ("U8",)), b) for b in fields[1]])
            if c[0] == "arr":
                # Large arrays deliberately omit their per-element variant
                # layout. Their elements still have a uniform byte stride.
                element, count = c[1:]
                stride = self.p.layout(element)["size"]
                if variant != 0 or fields[0] != "List" or len(fields[1]) != count or stride * count != lay["size"]:
                    raise Unsupported("inconsistent array constant")
                for index, field in enumerate(fields[1]):
                    self.encode_constant(env, element, field, at + index * stride, out)
                return
            vfields = shape["variants"][variant]
            if len(vfields) != len(fields[1]):
                raise Unsupported("a constant with %d of %d fields" % (len(fields[1]), len(vfields)))
            for (off, fc), fk in zip(vfields, fields[1]):
                self.encode_constant(env, fc, fk, at + off, out)
            self.write_tag_bytes(shape, variant, at, out)
            return
        if kind == "Repeat":
            e = c[1]
            el = self.p.layout(e)
            for i in range(k[2]):
                self.encode_constant(env, e, k[3], at + i * el["size"], out)
            return
        if kind == "Static":
            out.append((at, ("ptr", "getelementptr (i8, ptr %s, i64 %d)" % (self.static(k[1]), k[2]))))
            return
        if kind == "Table":
            out.append((at, ("ptr", self.table(self.p.look(env, k[1])))))
            return
        if kind == "Function":
            args = [self.p.look(env, i) for i in k[2]]
            out.append((at, ("ptr", "@" + self.function(k[1], args))))
            return
        raise Unsupported("constant " + kind)

    def write_tag_bytes(self, shape, variant, at, out):
        tags = shape["tags"]
        t = tags[variant] if variant < len(tags) else None
        if t is not None:
            start, size = shape["tag"]
            out.append((at + start, t.to_bytes(size, "little")))

    def emit_bytes(self, parts, size):
        buf = [None] * size
        ptrs = {}
        for off, b in parts:
            if isinstance(b, tuple):
                ptrs[off] = b[1]
                for i in range(8):
                    buf[off + i] = "P"
            else:
                for i, x in enumerate(b):
                    buf[off + i] = x
        if size == 0:
            return "[0 x i8] zeroinitializer"
        elems, i, run = [], 0, []
        tys = []

        def flush():
            if run:
                tys.append("[%d x i8]" % len(run))
                elems.append("[%d x i8] [%s]" % (len(run), ", ".join("i8 %d" % (0 if x is None else x) for x in run)))
                run.clear()
        while i < size:
            if i in ptrs:
                flush()
                tys.append("ptr")
                elems.append("ptr %s" % ptrs[i])
                i += 8
            else:
                run.append(buf[i])
                i += 1
        flush()
        return "<{ %s }> <{ %s }>" % (", ".join(tys), ", ".join(elems))

    # ---- tables (Tables.antt). Every function is specialized, so a table only has to say which type or
    # witness it is. What depends on that is a row: an array with an entry for each table of the program.
    # The rows are filled when no more tables turn up.

    def table(self, c):
        """A table as a value: a unique, never freed global per witness or type (so equal tables have
        equal addresses, as `is_same` needs). It holds the size, the alignment and the table's number."""
        if c not in self.tables:
            self.check_nesting([c], "a table")
            name = "@" + mangle("table", ("table", c))
            try:
                lay = self.p.layout(c) if c[0] not in ("wit", "const") else dict(size=0, align=1)
            except (NoLayout, Unsupported, KeyError):
                lay = dict(size=0, align=1)
            self.globals.append("%s = internal constant [3 x i64] [i64 %d, i64 %d, i64 %d], align 8" % (
                name, lay["size"], lay["align"], len(self.tables)))
            self.tables[c] = name
        return self.tables[c]

    def row(self, key, answer):
        """The global with answer(concrete), a constant pointer or None, for each table."""
        if key not in self.rows:
            self.rows[key] = ("@" + mangle("row", key), answer, [])
        return self.rows[key][0]

    def is_whole(self, c, trait=None):
        """Whether this is a witness, of this trait, with all of its arguments."""
        if c is None or c[0] != "wit":
            return False
        impl = self.p.impls[c[1]]
        return len(c[2]) == impl["generics"]["parameter_count"] and trait in (None, impl["trait_id"])

    def part_table(self, c, index):
        """The table of a witness's part, or None if it has none."""
        if not self.is_whole(c):
            return None
        part = self.p.part_of(c, index, self.p.max_type_depth)
        return None if part is None else self.table(part)

    def method_of(self, c, trait, index, more):
        """The function that is a witness's method, or None if it has none."""
        if not self.is_whole(c, trait):
            return None
        impl = self.p.impls[c[1]]
        if index >= len(impl["methods"]):
            return None
        env = self.p.environment(impl["generics"], list(c[2]))
        method = impl["methods"][index]
        args = [env[i] if i < len(env) else None for i in method["arguments"]]
        if None in args:
            return None
        return "@" + self.function(method["function"], args + list(more))

    def constant_of(self, c, trait, index):
        """The address of a witness's constant, or None if it has none."""
        while True:
            if not self.is_whole(c, trait):
                return None
            impl = self.p.impls[c[1]]
            if index >= len(impl["constants"]):
                return None
            held = impl["constants"][index]
            if held[0] == "InStatic":
                return self.static(held[1])
            env = self.p.environment(impl["generics"], list(c[2]))
            if held[0] == "ConstParameter":
                name = "@" + mangle("const", ("const", env[held[1]][1]))
                line = "%s = internal constant i64 %d, align 8" % (name, env[held[1]][1])
                if line not in self.globals:
                    self.globals.append(line)
                return name
            c, trait, index = env[held[1]], held[2], held[3]

    def fill_rows(self):
        """Asks each row about the tables that it doesn't know yet. That may need more functions and tables."""
        grown = False
        for name, answer, entries in list(self.rows.values()):
            for c in list(self.tables)[len(entries):]:
                entries.append(answer(c) or "null")
                grown = True
        return grown

    # ---- driving

    def run(self, main_id):
        # An export keeps C's name and external linkage (scalars only in this prototype, where Rattle's
        # convention and C's are both LLVM's ccc).
        self.exported = set()
        for fid, cname in self.p.exports:
            if self.wasm:
                self.export_to_js(fid, cname)
                continue
            self.check_c_signature(fid)
            self.done[(fid, ())] = cname
            self.queue.append((fid, ()))
            self.exported.add(cname)
        entry = self.function(main_id, []) if main_id is not None else None
        texts = {}
        while True:
            while self.queue:
                self.key = self.queue.pop()
                before, self.out = self.out, []
                Fn(self, self.key).emit()
                texts[self.key], self.out = self.out, before
            try:
                if self.fill_rows() or self.queue:
                    continue
            except (Unsupported, NoLayout, KeyError, IndexError) as e:
                # A trap in place of one function wouldn't do: its row would have a wrong answer.
                sys.exit("mir2ll: unsupported: a dyn's method or constant: %s: %s" % (type(e).__name__, e))
            # A with_witness has one body for each table, so its function is lowered again if there are more.
            self.queue = [key for key, known in self.openers.items() if known < len(self.tables)]
            if not self.queue:
                break
            for key in self.queue:
                del self.openers[key]
        for text in texts.values():
            self.out += text
        for name, _, entries in self.rows.values():
            self.globals.append("%s = internal constant [%d x ptr] [%s], align 8" % (
                name, len(entries), ", ".join("ptr " + e for e in entries)))
        return entry


class Fn:
    def __init__(self, mod, key):
        self.m = mod
        self.p = mod.p
        self.key = key
        self.fid, args = key
        self.f = self.p.functions.get(self.fid)
        self.name = mod.done[key]
        self.args = list(args)
        self.lines = []
        self.entry_lines = []
        self.n = 0
        self.targets = []
        self.terminated = False
        self.proved = mod.args.proved
        self.names = set()
        self.bodies = 0   # of with_witness
        self.lanes = {}   # while a vector operation runs lane by lane: local -> (lane type, lane pointer)

    def tmp(self):
        self.n += 1
        return "%%t%d" % self.n

    def label(self, hint="b"):
        self.n += 1
        return "%s%d" % (hint, self.n)

    def emit_line(self, s):
        if self.terminated:
            # Code after a jump: start an unreachable block, as structured MIR may have dead code.
            self.lines.append("%s:" % self.label("dead"))
            self.terminated = False
        self.lines.append("  " + s)

    def term(self, s):
        self.emit_line(s)
        self.terminated = True

    def start_block(self, lab):
        if not self.terminated:
            self.lines.append("  br label %%%s" % lab)
        self.lines.append("%s:" % lab)
        self.terminated = False

    # ---- signature

    def signature(self):
        f = self.f
        env = self.env
        params = [self.p.concrete_type(env, t) for t in f["parameters"]]
        result = self.p.concrete_type(env, f["result"])
        return params, result

    def emit(self):
        if self.f is None:
            self.m.notes.append("no MIR for %s (#%d)" % (self.p.names.get(self.fid, "?"), self.fid))
            if self.m.args.strict:
                sys.exit("mir2ll: " + self.m.notes[-1])
            self.m.out.append("define internal void @%s() {\n  call void @llvm.trap()\n  unreachable\n}\n" % self.name)
            self.m.declare("declare void @llvm.trap()")
            return
        try:
            self.env = self.p.environment(self.f["generics"], self.args)
            self.lower()
        except (Unsupported, NoLayout, KeyError, IndexError) as e:
            why = "%s: %s" % (type(e).__name__, e)
            self.m.unsupported[self.name] = why
            self.m.notes.append("unsupported %s: %s" % (self.p.names.get(self.fid), why))
            if self.m.args.strict:
                sys.exit("mir2ll: unsupported %s: %s" % (self.p.names.get(self.fid), why))
            self.emit_stub(why)

    def emit_stub(self, why):
        # Keep the signature so callers stay well typed, and trap if it runs.
        try:
            params, result = self.signature()
            sig = self.llsig(params, result)
        except Exception:
            sig = ("void", [])
        ret, ps = sig
        self.m.declare("declare void @llvm.trap()")
        self.m.out.append("; unsupported: %s\ndefine internal %s @%s(%s) {\n  call void @llvm.trap()\n  unreachable\n}\n" % (
            why.replace("\n", " "), ret, self.name, ", ".join(ps)))

    def llsig(self, params, result):
        ps = []
        rt = llty(result)
        if rt is None:
            if self.p.layout(result)["size"]:
                ps.append("ptr")
            rt = "void"
        for c in params:
            t = llty(c)
            if t is None:
                if self.p.layout(c)["size"]:
                    ps.append("ptr")
            elif t != "void":
                ps.append(t)
        return rt, ps

    def lower(self):
        f = self.f
        if f["entry"][0] != "Start":
            raise Unsupported("coroutine (Entry::Resume)")
        params, result = self.signature()
        self.result = result
        self.local_types = params + [self.p.concrete_type(self.env, t) if self.tyok(t) else None
                                     for t in f["variables"]]
        self.slots = {}
        self.scope = len(self.local_types)   # the locals of the scopes around: a vector operation adds more
        self.sret = None
        incoming = []
        rt = llty(result)
        if rt is None:
            if self.p.layout(result)["size"]:
                self.sret = "%sret"
                incoming.append("ptr %sret")
            rt = "void"
        for i, c in enumerate(params):
            t = llty(c)
            lay = self.p.layout(c)
            if t is None:
                if lay["size"]:
                    incoming.append("ptr %%p%d" % i)
                    self.slots[i] = "%%p%d" % i   # the caller's copy is ours
                else:
                    self.slots[i] = self.alloca(i)
            elif t != "void":
                incoming.append("%s %%p%d" % (t, i))
                slot = self.alloca(i)
                self.store_scalar(c, "%%p%d" % i, slot, lay["align"])
            else:
                self.slots[i] = None
        self.body(f["body"])
        if not self.terminated:
            self.trap("UserAbort" if False else None)
        link = "" if (self.m.args.export_all or self.name in self.m.exported) else "internal "
        # C may call it, and then expects a narrow result to be extended.
        text = ["define %s%s @%s(%s) #0 {" % (link, " ".join(x for x in (extension(result), rt) if x), self.name, ", ".join(incoming)), "entry:"]
        text += self.entry_lines
        text.append("  br label %body")
        text.append("body:")
        text += self.lines
        text.append("}")
        self.m.out.append("; %s %s\n" % (self.p.names.get(self.fid), " ".join(show_c(a) for a in self.args)) + "\n".join(text) + "\n")

    def tyok(self, t):
        try:
            self.p.concrete_type(self.env, t)
            return True
        except Unsupported:
            return False

    # ---- locals

    def alloca(self, i):
        c = self.local_types[i]
        if c is None:
            raise Unsupported("local %d has no type" % i)
        lay = self.p.layout(c)
        name = "%%l%d" % i
        if name in self.names:
            # Another variable of this number, in another with_witness.
            self.n += 1
            name += ".%d" % self.n
        self.names.add(name)
        self.entry_lines.append("  %s = alloca [%d x i8], align %d" % (name, max(lay["size"], 1), lay["align"]))
        self.slots[i] = name
        return name

    def slot(self, i):
        if i not in self.slots:
            self.alloca(i)
        return self.slots[i]

    def ctype(self, t):
        return self.p.concrete_type(self.env, t)

    # ---- loads and stores of scalars

    def load_scalar(self, c, ptr, align):
        t = llty(c)
        v = self.tmp()
        if t == "i1":
            b = self.tmp()
            self.emit_line("%s = load i8, ptr %s, align %d" % (b, ptr, align))
            self.emit_line("%s = trunc i8 %s to i1" % (v, b))
        else:
            self.emit_line("%s = load %s, ptr %s, align %d" % (v, t, ptr, align))
        return v

    def store_scalar(self, c, val, ptr, align):
        t = llty(c)
        if t == "void":
            return
        if t == "i1":
            b = self.tmp()
            self.emit_line("%s = zext i1 %s to i8" % (b, val))
            self.emit_line("store i8 %s, ptr %s, align %d" % (b, ptr, align))
        else:
            self.emit_line("store %s %s, ptr %s, align %d" % (t, val, ptr, align))

    def memcpy(self, dst, src, size, align):
        if size == 0:
            return
        self.m.declare("declare void @llvm.memcpy.p0.p0.i64(ptr, ptr, i64, i1)")
        self.emit_line("call void @llvm.memcpy.p0.p0.i64(ptr align %d %s, ptr align %d %s, i64 %d, i1 false)" % (
            align, dst, align, src, size))

    def gep(self, base, off):
        if off == 0:
            return base
        v = self.tmp()
        self.emit_line("%s = getelementptr i8, ptr %s, i64 %d" % (v, base, off))
        return v

    # ---- operands

    def operand_type(self, op):
        k = op[0]
        if k == "Copy":
            if op[1] in self.lanes:
                return self.lanes[op[1]][0]
            return self.local_types[op[1]]
        return self.ctype(op[1])

    def scalar(self, op, want=None):
        """An operand's value as an SSA scalar (LLVM type, value)."""
        k = op[0]
        if k == "Copy" and op[1] in self.lanes:
            c, ptr = self.lanes[op[1]]
            return llty(c), self.load_scalar(c, ptr, self.p.layout(c)["align"])
        if k == "Copy":
            c = self.local_types[op[1]]
            t = llty(c)
            if t is None:
                raise Unsupported("aggregate used as a scalar")
            if t == "void":
                return "void", ""
            lay = self.p.layout(c)
            return t, self.load_scalar(c, self.slot(op[1]), lay["align"])
        c = self.ctype(op[1])
        bits = op[2]
        t = llty(c)
        if t is None:
            raise Unsupported("aggregate constant as a scalar")
        return t, self.const_text(c, bits)

    def const_text(self, c, bits):
        t = llty(c)
        if t == "void":
            return ""
        if t == "i1":
            return "true" if bits else "false"
        if t == "ptr":
            return "null" if bits == 0 else "inttoptr (i64 %d to ptr)" % bits
        if t == "float":
            # LLVM writes a float as the double with the same value.
            x = struct.unpack("<f", struct.pack("<I", bits & 0xffffffff))[0]
            d = struct.unpack("<Q", struct.pack("<d", x))[0]
            return "0x%016X" % d
        if t == "double":
            return "0x%016X" % (bits & 0xffffffffffffffff)
        w = int(t[1:])
        v = bits % (1 << w)
        if c[1] in SIGNED and v >= 1 << (w - 1):
            v -= 1 << w
        return str(v)

    def operand_to_mem(self, op, dst, c):
        """Writes an operand's value to memory at dst."""
        lay = self.p.layout(c)
        if lay["size"] == 0:
            return
        if llty(c) is not None:
            _, v = self.scalar(op)
            self.store_scalar(c, v, dst, lay["align"])
            return
        if op[0] == "Copy":
            self.memcpy(dst, self.slot(op[1]), lay["size"], lay["align"])
            return
        # A constant of an aggregate type: 0 stands for an uninitialized maybe_uninit or a unit-like value.
        bits = op[2]
        if bits != 0:
            raise Unsupported("aggregate constant %d" % bits)

    def operand_ptr(self, op, c):
        """A pointer to memory that holds the operand's value (for aggregates)."""
        if op[0] == "Copy":
            return self.slot(op[1])
        lay = self.p.layout(c)
        tmp = "%%k%d" % self.n
        self.n += 1
        self.entry_lines.append("  %s = alloca [%d x i8], align %d" % (tmp, max(lay["size"], 1), lay["align"]))
        self.operand_to_mem(op, tmp, c)
        return tmp

    # ---- places

    def place(self, pl):
        """(pointer, concrete type, alignment that applies)."""
        _, base = self.scalar(pl["pointer"])
        c = self.ctype(pl["ty"])
        align = self.p.layout(c)["align"]
        ptr = base
        for pr in pl["projections"]:
            k = pr[0]
            if k == "Field":
                lay = self.p.layout(c)
                shape = lay["shape"]
                off, fc = self.field_of(c, shape, pr[1], pr[2])
                ptr = self.gep(ptr, off)
                c = fc
                align = min(align, self.p.layout(c)["align"]) if align > 1 else 1
                if align > 1:
                    align = self.p.layout(c)["align"]
            elif k == "Element":
                e = c[1]
                es = self.p.layout(e)["size"]
                t, idx = self.scalar(pr[1])
                idx = self.widen(t, idx, pr[1])
                off = self.tmp()
                self.emit_line("%s = mul i64 %s, %d" % (off, idx, es))
                v = self.tmp()
                self.emit_line("%s = getelementptr i8, ptr %s, i64 %s" % (v, ptr, off))
                ptr, c = v, e
                if align > 1:
                    align = self.p.layout(c)["align"]
            elif k == "Further":
                es = self.p.layout(c)["size"]
                t, idx = self.scalar(pr[1])
                idx = self.widen(t, idx, pr[1])
                off = self.tmp()
                self.emit_line("%s = mul i64 %s, %d" % (off, idx, es))
                v = self.tmp()
                self.emit_line("%s = getelementptr i8, ptr %s, i64 %s" % (v, ptr, off))
                ptr = v
            elif k == "Unaligned":
                align = 1
        return ptr, c, align

    def widen(self, t, v, op):
        if t == "i64":
            return v
        c = self.operand_type(op)
        r = self.tmp()
        ext = "sext" if c[1] in SIGNED else "zext"
        if int(t[1:]) > 64:
            ext = "trunc"
        self.emit_line("%s = %s %s %s to i64" % (r, ext, t, v))
        return r

    def field_of(self, c, shape, variant, field):
        if c[0] in ("arr", "simd"):
            el = self.p.layout(c[1])
            return field * el["size"], c[1]
        return shape["variants"][variant][field]

    # ---- assignment of a value to a local

    def set_local(self, i, c, val):
        """Stores a scalar SSA value into local i."""
        lay = self.p.layout(self.local_types[i])
        self.store_scalar(self.local_types[i], val, self.slot(i), lay["align"])

    # ---- statements

    def body(self, stmts):
        for s in stmts:
            try:
                self.statement(s)
            except Aborts as e:
                self.trap(str(e))

    def statement(self, s):
        k = s[0]
        if k == "Assign":
            self.assign(s[1], s[2])
        elif k == "Store":
            ptr, c, align = self.place(s[1])
            lay = self.p.layout(c)
            if llty(c) is not None:
                if lay["size"]:
                    _, v = self.scalar(s[2])
                    self.store_scalar(c, v, ptr, align)
            elif lay["size"]:
                src = self.operand_ptr(s[2], c)
                self.memcpy_al(ptr, src, lay["size"], align, lay["align"])
        elif k == "Call":
            self.call(s[1], s[2], s[3])
        elif k == "Bulk":
            self.bulk(s[1], s[2], s[3])
        elif k == "ReadConstant":
            self.read_constant(s[1], s[2], s[3], s[4])
        elif k == "WithStorage":
            c = self.ctype(s[2])
            lay = self.p.layout(c)
            tmp = "%%s%d" % self.n
            self.n += 1
            self.entry_lines.append("  %s = alloca [%d x i8], align %d" % (tmp, max(lay["size"], 1), lay["align"]))
            self.set_local(s[1], None, tmp)
            self.body(s[3])
        elif k == "Cond":
            _, v = self.scalar(s[1])
            lt, lf, le = self.label("then"), self.label("else"), self.label("endif")
            self.term("br i1 %s, label %%%s, label %%%s" % (v, lt, lf))
            self.lines.append("%s:" % lt)
            self.terminated = False
            self.body(s[2])
            if not self.terminated:
                self.term("br label %%%s" % le)
            self.lines.append("%s:" % lf)
            self.terminated = False
            self.body(s[3])
            self.start_block(le)
        elif k == "Switch":
            t, v = self.scalar(s[1])
            w = int(t[1:]) if t.startswith("i") else 64
            end = self.label("endsw")
            other = self.label("default")
            arms = []
            cases = []
            seen = set()
            for arm in s[2]:
                lab = self.label("arm")
                arms.append((lab, arm["body"]))
                for key in arm["keys"]:
                    kv = key % (1 << w)
                    if kv in seen:
                        continue
                    seen.add(kv)
                    cases.append("%s %d, label %%%s" % (t, self.signed_text(kv, w), lab))
            self.term("switch %s %s, label %%%s [%s]" % (t, v, other, " ".join(cases)))
            for lab, b in arms:
                self.lines.append("%s:" % lab)
                self.terminated = False
                self.body(b)
                if not self.terminated:
                    self.term("br label %%%s" % end)
            self.lines.append("%s:" % other)
            self.terminated = False
            self.body(s[3])
            self.start_block(end)
        elif k == "Block":
            end = self.label("endblk")
            self.targets.append(end)
            self.body(s[1])
            self.targets.pop()
            self.start_block(end)
        elif k == "Loop":
            top = self.label("loop")
            self.start_block(top)
            self.targets.append(top)
            self.body(s[1])
            self.targets.pop()
            if not self.terminated:
                self.term("br label %%%s" % top)
        elif k == "Exit":
            self.term("br label %%%s" % self.targets[-1 - s[1]])
        elif k == "Return":
            c = self.result
            lay = self.p.layout(c)
            if llty(c) is not None and llty(c) != "void":
                t, v = self.scalar(s[1])
                self.term("ret %s %s" % (t, v))
            else:
                if self.sret is not None:
                    self.operand_to_mem(s[1], self.sret, c)
                self.term("ret void")
        elif k == "Label":
            pass
        elif k == "Abort":
            self.trap(s[1][0])
        elif k == "Unreachable":
            if self.proved:
                self.term("unreachable")
            else:
                self.trap("UserAbort")
        elif k == "Vector":
            self.vector(s[1], s[2])
        elif k == "WithWitness":
            self.with_witness(s[1], s[2], s[3], s[4], s[5])
        else:
            raise Unsupported("statement " + k)

    # ---- tables

    def table_number(self, table):
        p, v = self.gep(table, 16), self.tmp()
        self.emit_line("%s = load i64, ptr %s, align 8" % (v, p))
        return v

    def ask(self, table, key, answer, null_kind):
        """What a row says about a table. If that is nothing, the program aborts."""
        row = self.m.row(key, answer)
        at, v = self.tmp(), self.tmp()
        self.emit_line("%s = getelementptr ptr, ptr %s, i64 %s" % (at, row, self.table_number(table)))
        self.emit_line("%s = load ptr, ptr %s, align 8" % (v, at))
        none, bad, ok = self.tmp(), self.label("none"), self.label("some")
        self.emit_line("%s = icmp eq ptr %s, null" % (none, v))
        self.term("br i1 %s, label %%%s, label %%%s" % (none, bad, ok))
        self.start_block(bad)
        self.trap(null_kind)
        self.start_block(ok)
        return v

    def table_of(self, g):
        """A pointer to the table of a GenericArg."""
        if g[0] == "Known":
            return self.m.table(self.p.look(self.env, g[1]))
        _, table = self.scalar(g[1])
        if g[0] == "TablePart":
            # A part is only missing if it is too deep (Expressions.antt, part_too_deep).
            index = g[2]
            table = self.ask(table, ("part", index), lambda c: self.m.part_table(c, index), "TypeOverflow")
        return table

    def can_enter(self, variables):
        """Whether every term has a value and every variable a layout (Denotation.antt)."""
        if None in self.env:
            return False
        try:
            for t in variables:
                self.p.layout(self.p.concrete_type(self.env, t))
        except NoLayout:
            return False
        return True

    def with_witness(self, table, trait, terms, variables, body):
        """One body for each table of the trait, since the whole program is here."""
        number = self.table_number(self.scalar(table)[1])
        known = [(i, c) for i, c in enumerate(self.m.tables) if self.m.is_whole(c, trait)]
        self.m.openers.setdefault(self.key, len(self.m.tables))
        self.m.openers[self.key] = min(self.m.openers[self.key], len(self.m.tables))
        end, other = self.label("closed"), self.label("nowitness")
        arms = [(self.label("open"), i, c) for i, c in known]
        self.term("switch i64 %s, label %%%s [%s]" % (
            number, other, " ".join("i64 %d, label %%%s" % (i, lab) for lab, i, _ in arms)))
        for lab, _, c in arms:
            self.bodies += 1
            if self.bodies > MAX_BODIES:
                raise Unsupported("a dyn opened in another again and again, for more than %d bodies" % MAX_BODIES)
            self.lines.append("%s:" % lab)
            self.terminated = False
            env, types, slots = self.env, self.local_types, dict(self.slots)
            # The witness is the next term, and then come the body's own (Denotation.antt, with_terms).
            self.env = list(env) + [c]
            for term in terms:
                try:
                    self.env.append(self.p.concrete_term(self.env, term, self.p.max_type_depth))
                except Unsupported:
                    self.env.append(None)
            if not self.can_enter(variables):
                self.env = env
                self.trap("TypeOverflow")
                continue
            self.local_types = types[:self.scope] + [self.p.concrete_type(self.env, t) for t in variables]
            self.slots = {i: slot for i, slot in slots.items() if i < self.scope}
            outer, self.scope = self.scope, len(self.local_types)
            self.body(body)
            self.scope = outer
            # A local that the body was the first to use has its alloca in the entry block, for later code too.
            self.slots = {i: slot for i, slot in self.slots.items() if i < outer}
            self.env, self.local_types = env, types[:outer]
            if not self.terminated:
                self.term("br label %%%s" % end)
        self.start_block(other)
        self.trap("UserAbort")
        self.lines.append("%s:" % end)
        self.terminated = False

    # ---- vectors, a lane at a time (Vectors.antt). LLVM's SLP vectorizer may put them back together;
    # this keeps the prototype small, and each lane's meaning is the scalar operation's.

    def lane_ptr(self, op, i):
        c = self.operand_type(op)
        if c[0] != "simd":
            return None
        el = self.p.layout(c[1])
        return c[1], self.gep(self.operand_ptr(op, c), i * el["size"])

    def locals_in(self, rv):
        out = set()

        def walk(x):
            if isinstance(x, tuple):
                if len(x) == 2 and x[0] == "Copy" and isinstance(x[1], int):
                    out.add(x[1])
                for y in x:
                    walk(y)
            elif isinstance(x, (list, dict)):
                for y in (x.values() if isinstance(x, dict) else x):
                    walk(y)
        walk(rv)
        return out

    def with_lanes(self, rv, i):
        """Points each vector local in rv at its lane i, for the scalar code."""
        saved = dict(self.lanes)
        for l in self.locals_in(rv):
            c = self.local_types[l]
            if c is not None and c[0] == "simd":
                el = self.p.layout(c[1])
                self.lanes[l] = (c[1], self.gep(self.slot(l), i * el["size"]))
        return saved

    def scratch_local(self, c):
        i = len(self.local_types)
        self.local_types.append(c)
        self.alloca(i)
        return i

    def mask_bit(self, mask, i, n):
        k = mask[0]
        op = mask[1]
        c = self.operand_type(op)
        if k == "TrueLanes":
            lc, p = self.lane_ptr(op, i)
            return self.load_scalar(lc, p, 1)
        if k == "TopBits":
            lc, p = self.lane_ptr(op, i)
            t, v = llty(lc), self.load_scalar(lc, p, 1)
            if t in ("float", "double"):
                b = self.tmp()
                self.emit_line("%s = bitcast %s %s to i%d" % (b, t, v, 32 if t == "float" else 64))
                t, v = "i%d" % (32 if t == "float" else 64), b
            r = self.tmp()
            self.emit_line("%s = icmp slt %s %s, 0" % (r, t, v))
            return r
        if k == "SetBits":
            t, v = self.scalar(op)
            sh, b = self.tmp(), self.tmp()
            self.emit_line("%s = lshr %s %s, %d" % (sh, t, v, i))
            self.emit_line("%s = trunc %s %s to i1" % (b, t, sh))
            return b
        if k == "FirstLanes":
            t, v = self.scalar(op)
            r = self.tmp()
            self.emit_line("%s = icmp ugt %s %s, %d" % (r, t, v, i))
            return r
        raise Unsupported("mask " + k)

    def vector(self, dest, vop):
        k = vop[0]
        dc = self.local_types[dest]
        dst = self.slot(dest)
        dl = self.p.layout(dc)
        if k in ("FromArray", "ToArray", "Reinterpret"):
            c = self.operand_type(vop[1])
            self.memcpy_al(dst, self.operand_ptr(vop[1], c), dl["size"], dl["align"], self.p.layout(c)["align"])
            return
        if k == "ToBitmask":
            c = self.operand_type(vop[1])
            n = c[2]
            acc = "0"
            for i in range(n):
                bit = self.mask_bit(("TopBits" if llty(c[1]) != "i1" else "TrueLanes", vop[1]), i, n)
                z, sh, o = self.tmp(), self.tmp(), self.tmp()
                self.emit_line("%s = zext i1 %s to i64" % (z, bit))
                self.emit_line("%s = shl i64 %s, %d" % (sh, z, i))
                self.emit_line("%s = or i64 %s, %s" % (o, acc, sh))
                acc = o
            self.set_local(dest, dc, acc)
            return
        if k == "Fold":
            vc = self.operand_type(vop[3])
            lane = vc[1]
            acc = self.scratch_local(lane)
            self.operand_to_mem(vop[2], self.slot(acc), lane)
            vl = self.scratch_local(lane)
            el = self.p.layout(lane)
            for i in range(vc[2]):
                self.memcpy(self.slot(vl), self.gep(self.operand_ptr(vop[3], vc), i * el["size"]), el["size"], 1)
                v = self.binary(vop[1], lane, ("Copy", acc), ("Copy", vl))
                self.set_local(acc, lane, v)
            self.memcpy(dst, self.slot(acc), el["size"], el["align"])
            return
        if dc[0] != "simd":
            raise Unsupported("vector operation %s into %s" % (k, show_c(dc)))
        lane, n = dc[1], dc[2]
        el = self.p.layout(lane)
        if k in ("EachLane", "AllOnesIf"):
            rv = vop[1]
            tmp = self.scratch_local(lane if k == "EachLane" else ("s", "Bool"))
            for i in range(n):
                saved = self.with_lanes(rv, i)
                self.assign(tmp, rv)
                self.lanes = saved
                if k == "EachLane":
                    self.memcpy(self.gep(dst, i * el["size"]), self.slot(tmp), el["size"], 1)
                else:
                    b = self.load_scalar(("s", "Bool"), self.slot(tmp), 1)
                    t = llty(lane)
                    v = self.tmp()
                    if t in ("float", "double"):
                        raise Unsupported("all_ones_if into float lanes")
                    self.emit_line("%s = sext i1 %s to %s" % (v, b, t))
                    self.store_scalar(lane, v, self.gep(dst, i * el["size"]), 1)
            return
        if k == "Select":
            mask, a, b = vop[1], vop[2], vop[3]
            for i in range(n):
                bit = self.mask_bit(mask, i, n)
                va = self.lane_value(a, i, lane)
                vb = self.lane_value(b, i, lane)
                v = self.tmp()
                t = llty(lane)
                self.emit_line("%s = select i1 %s, %s %s, %s %s" % (v, bit, t, va, t, vb))
                self.store_scalar(lane, v, self.gep(dst, i * el["size"]), 1)
            return
        if k == "Shuffle":
            a, b, idx = vop[1], vop[2], vop[3]
            ca = self.operand_type(a)
            na = ca[2]
            pa, pb = self.operand_ptr(a, ca), self.operand_ptr(b, self.operand_type(b))
            for j, src in enumerate(idx):
                p = self.gep(pa, src * el["size"]) if src < na else self.gep(pb, (src - na) * el["size"])
                self.memcpy(self.gep(dst, j * el["size"]), p, el["size"], 1)
            return
        if k == "LaneIndices":
            for i in range(n):
                self.store_scalar(lane, self.const_text(lane, i), self.gep(dst, i * el["size"]), 1)
            return
        if k == "GetLane":
            raise Unsupported("vector get_lane")
        raise Unsupported("vector operation " + k)

    def lane_value(self, op, i, lane):
        c = self.operand_type(op)
        if c[0] == "simd":
            lc, p = self.lane_ptr(op, i)
            return self.load_scalar(lc, p, 1)
        return self.scalar(op)[1]

    def signed_text(self, v, w):
        return v - (1 << w) if v >= 1 << (w - 1) else v

    def memcpy_al(self, dst, src, size, dst_align, src_align):
        self.m.declare("declare void @llvm.memcpy.p0.p0.i64(ptr, ptr, i64, i1)")
        self.emit_line("call void @llvm.memcpy.p0.p0.i64(ptr align %d %s, ptr align %d %s, i64 %d, i1 false)" % (
            dst_align, dst, src_align, src, size))

    def trap(self, kind):
        """A panic dies by SIGILL, the other aborts by SIGTRAP, as with Rattle's backends."""
        if self.m.wasm:
            # The host learns which abort it was (mir/src/body.rt, AbortKind).
            self.m.declare("declare void @rattle_rt_abort(i32) cold noreturn nounwind")
            self.emit_line("call void @rattle_rt_abort(i32 %d)" % ABORTS.index(kind or "UserAbort"))
        elif kind == "UserAbort" or kind is None:
            self.m.declare("declare void @rattle_rt_panic() noreturn nounwind")
            self.emit_line("call void @rattle_rt_panic()")
        else:
            self.m.declare("declare void @rattle_rt_overflow() noreturn nounwind")
            self.emit_line("call void @rattle_rt_overflow()")
        self.term("unreachable")

    # ---- calls

    def generic_arg(self, g):
        k = g[0]
        if k == "Known":
            return self.p.look(self.env, g[1])
        raise Unsupported("generic argument from a table (dyn)")

    def resolve(self, fref):
        """(LLVM callee, concrete params, result) of a FunctionRef."""
        k = fref[0]
        if k == "Function" and fref[1] in self.p.imports and fref[1] not in self.p.functions:
            return "@" + self.p.imports[fref[1]], None
        if k == "Function":
            args = [self.generic_arg(g) for g in fref[2]]
            return "@" + self.m.function(fref[1], args), (fref[1], args)
        if k == "Method" and fref[1][0] != "Known":
            trait, index = fref[2], fref[3]
            more = tuple(self.generic_arg(g) for g in fref[4])
            return self.ask(self.table_of(fref[1]), ("method", trait, index, more),
                            lambda c: self.m.method_of(c, trait, index, more), "TypeOverflow"), None
        if k == "Method":
            w = self.generic_arg(fref[1])
            callee = self.m.method_of(w, fref[2], fref[3], [self.generic_arg(g) for g in fref[4]])
            if callee is None:
                # Too deep to have a value if the impl declares it (Expressions.antt, callee_too_deep), or a fault.
                declared = self.m.is_whole(w, fref[2]) and fref[3] < len(self.p.impls[w[1]]["methods"])
                raise Aborts("TypeOverflow" if declared else "UserAbort")
            return callee, None
        if k in ("Indirect", "IndirectC"):
            _, v = self.scalar(fref[1])
            return v, None
        raise Unsupported("call " + k)

    def call(self, dest, fref, operands):
        by_pointer = fref[0] == "Function" and fref[1] in self.p.pointer_calls
        if by_pointer:
            # The adapter that the link would write calls its first argument, with the others.
            c = self.operand_type(operands[0])
            callee = self.load_scalar(self.m.c_scalar(c, "a call of a pointer"), self.operand_ptr(operands[0], c),
                                      self.p.layout(c)["align"])
            operands = operands[1:]
        else:
            callee, _ = self.resolve(fref)
        rc = self.local_types[dest]
        args = []
        rt = llty(rc)
        rlay = self.p.layout(rc)
        is_import = fref[0] == "Function" and fref[1] in self.p.imports and fref[1] not in self.p.functions
        is_c = is_import or by_pointer or fref[0] == "IndirectC"
        c_result = self.m.c_scalar(rc, callee) if is_c else rc
        if c_result != rc:
            rt = llty(c_result)
        if rt is None:
            if rlay["size"]:
                args.append("ptr " + self.slot(dest))
            rt = "void"
        fixed = None   # the types before a variadic call's `...`
        for op in operands:
            c = self.operand_type(op)
            t = llty(c)
            lay = self.p.layout(c)
            inner = self.m.c_scalar(c, callee) if is_c else c
            if inner != c:
                t, v = llty(inner), self.load_scalar(inner, self.operand_ptr(op, c), lay["align"])
                if t in ("i1", "i8", "i16", "i32"):
                    # A struct takes 8 bytes of the stack, where a scalar takes only its own.
                    word = self.tmp()
                    self.emit_line("%s = zext %s %s to i64" % (word, t, v))
                    t, v = "i64", word
                args.append("%s %s" % (t, v))
            elif t is None:
                if lay["size"]:
                    # A fresh copy, which the callee owns.
                    tmp = "%%a%d" % self.n
                    self.n += 1
                    self.entry_lines.append("  %s = alloca [%d x i8], align %d" % (tmp, lay["size"], lay["align"]))
                    self.operand_to_mem(op, tmp, c)
                    args.append("ptr " + tmp)
            elif t != "void":
                _, v = self.scalar(op)
                args.append(" ".join(x for x in (t, extension(c) if is_c else "", v) if x))
            elif is_c:
                # A `()` marks where the variadic arguments start (compiler/backend/abi/ffi/foreign/src/c.rt).
                fixed = [a.split(" ")[0] for a in args]
        cc = ""
        types = ", ".join([a.split(" ")[0] for a in args] if fixed is None else fixed + ["..."])
        if is_import and self.m.wasm:
            if fixed is not None:
                raise Unsupported("a variadic import")
            self.m.import_from_js(callee[1:])
        elif is_import:
            self.m.imported[callee] = "declare %s %s(%s)" % (rt, callee, types)
        if fixed is not None:
            callee = "(%s) %s" % (types, callee)
        if rt == "void":
            self.emit_line("call %svoid %s(%s)" % (cc, callee, ", ".join(args)))
        else:
            v = self.tmp()
            self.emit_line("%s = call %s%s %s(%s)" % (v, cc, rt, callee, ", ".join(args)))
            if c_result != rc:
                self.store_scalar(c_result, v, self.slot(dest), rlay["align"])
            else:
                self.set_local(dest, rc, v)

    # ---- bulk operations and constants of witnesses

    def bulk(self, dest, op, operands):
        vals = [self.scalar(o) for o in operands]
        k = op[0]
        if k in ("CopyBytes", "CopyNonoverlapping"):
            (_, d), (_, s), (tn, n) = vals
            n = self.to_i64(tn, n)
            fn = "memmove" if k == "CopyBytes" else "memcpy"
            self.m.declare("declare void @llvm.%s.p0.p0.i64(ptr, ptr, i64, i1)" % fn)
            self.emit_line("call void @llvm.%s.p0.p0.i64(ptr %s, ptr %s, i64 %s, i1 false)" % (fn, d, s, n))
        elif k == "FillBytes":
            (_, d), (tb, b), (tn, n) = vals
            n = self.to_i64(tn, n)
            if tb != "i8":
                bb = self.tmp()
                self.emit_line("%s = trunc %s %s to i8" % (bb, tb, b))
                b = bb
            self.m.declare("declare void @llvm.memset.p0.i64(ptr, i8, i64, i1)")
            self.emit_line("call void @llvm.memset.p0.i64(ptr %s, i8 %s, i64 %s, i1 false)" % (d, b, n))
        elif k == "CompareBytes":
            (_, a), (_, b), (tn, n) = vals
            n = self.to_i64(tn, n)
            self.m.declare("declare i32 @memcmp(ptr, ptr, i64)")
            r = self.tmp()
            self.emit_line("%s = call i32 @memcmp(ptr %s, ptr %s, i64 %s)" % (r, a, b, n))
            self.m.declare("declare i8 @llvm.scmp.i8.i32(i32, i32)")
            v = self.tmp()
            self.emit_line("%s = call i8 @llvm.scmp.i8.i32(i32 %s, i32 0)" % (v, r))
            self.set_local(dest, None, v)

    def to_i64(self, t, v):
        if t == "i64":
            return v
        r = self.tmp()
        self.emit_line("%s = zext %s %s to i64" % (r, t, v))
        return r

    def read_constant(self, dest, garg, trait, index):
        c = self.local_types[dest]
        lay = self.p.layout(c)
        if garg[0] == "Known":
            ptr = self.m.constant_of(self.generic_arg(garg), trait, index)
            if ptr is None:
                raise Aborts("UserAbort")   # a fault
        else:
            ptr = self.ask(self.table_of(garg), ("constant", trait, index),
                           lambda w: self.m.constant_of(w, trait, index), "TypeOverflow")
        if llty(c) is None:
            self.memcpy(self.slot(dest), ptr, lay["size"], lay["align"])
        elif lay["size"]:
            self.set_local(dest, c, self.load_scalar(c, ptr, lay["align"]))

    # ---- rvalues

    def assign(self, dest, rv):
        k = rv[0]
        dc = self.local_types[dest]
        if dc is None:
            raise Unsupported("local %d has no type" % dest)
        dl = self.p.layout(dc)
        if k == "Operand":
            if dl["size"]:
                if llty(dc) is not None:
                    _, v = self.scalar(rv[1])
                    self.set_local(dest, dc, v)
                else:
                    self.operand_to_mem(rv[1], self.slot(dest), dc)
            return
        if k == "Construct":
            c = self.ctype(rv[1])
            lay = self.p.layout(c)
            if llty(c) is not None:
                # A scalar "constructed" (unit): nothing to do.
                return
            dst = self.slot(dest)
            shape = lay["shape"]
            variant = rv[2]
            for j, op in enumerate(rv[3]):
                off, fc = self.field_of(c, shape, variant, j)
                self.operand_to_mem(op, self.gep(dst, off), fc)
            tags = shape["tags"]
            t = tags[variant] if variant < len(tags) else None
            if t is not None:
                start, size = shape["tag"]
                self.emit_line("store i%d %d, ptr %s, align 1" % (size * 8, self.signed_text(t, size * 8), self.gep(dst, start)))
            return
        if k == "Extract":
            c = self.operand_type(rv[1])
            lay = self.p.layout(c)
            off, fc = self.field_of(c, lay["shape"], rv[2], rv[3])
            src = self.gep(self.operand_ptr(rv[1], c), off)
            fl = self.p.layout(fc)
            if llty(fc) is not None:
                if fl["size"]:
                    self.set_local(dest, fc, self.load_scalar(fc, src, fl["align"]))
            else:
                self.memcpy_al(self.slot(dest), src, fl["size"], dl["align"], 1)
            return
        if k == "VariantOf":
            c = self.operand_type(rv[1])
            self.set_local(dest, dc, self.read_variant(c, self.operand_ptr(rv[1], c), self.p.layout(c)["align"]))
            return
        if k == "VariantAt":
            ptr, c, align = self.place(rv[1])
            self.set_local(dest, dc, self.read_variant(c, ptr, align))
            return
        if k == "Load":
            ptr, c, align = self.place(rv[1])
            lay = self.p.layout(c)
            if llty(c) is not None:
                if lay["size"]:
                    self.set_local(dest, c, self.load_scalar(c, ptr, align))
            elif lay["size"]:
                self.memcpy_al(self.slot(dest), ptr, lay["size"], dl["align"], align)
            return
        if k == "AddressOf":
            ptr, _, _ = self.place(rv[1])
            self.set_local(dest, dc, ptr)
            return
        if k in ("SizeOf", "AlignOf"):
            lay = self.p.layout(self.ctype(rv[1]))
            self.set_local(dest, dc, str(lay["size"] if k == "SizeOf" else lay["align"]))
            return
        if k in ("SizeFrom", "AlignFrom") and rv[1][0] != "Known":
            v = self.tmp()
            p = self.gep(self.table_of(rv[1]), 0 if k == "SizeFrom" else 8)
            self.emit_line("%s = load i64, ptr %s, align 8" % (v, p))
            self.set_local(dest, dc, v)
            return
        if k in ("SizeFrom", "AlignFrom"):
            lay = self.p.layout(self.generic_arg(rv[1]))
            self.set_local(dest, dc, str(lay["size"] if k == "SizeFrom" else lay["align"]))
            return
        if k == "ConstValue":
            self.set_local(dest, dc, str(self.p.look(self.env, rv[1])[1]))
            return
        if k == "IsSame" and "Known" not in (rv[1][0], rv[2][0]) or k == "IsSame" and rv[1][0] != rv[2][0]:
            a, b, v = self.table_of(rv[1]), self.table_of(rv[2]), self.tmp()
            self.emit_line("%s = icmp eq ptr %s, %s" % (v, a, b))
            self.set_local(dest, dc, v)
            return
        if k == "IsSame":
            a, b = self.generic_arg(rv[1]), self.generic_arg(rv[2])
            self.set_local(dest, dc, "true" if a == b else "false")
            return
        if k == "FunctionPointer":
            callee, _ = self.resolve(rv[1])
            self.set_local(dest, dc, callee)
            return
        if k == "CFunctionPointer":
            name = self.p.names.get(rv[1], "c%d" % rv[1])
            self.set_local(dest, dc, self.c_function(rv[1]))
            return
        if k == "StaticPointer":
            self.set_local(dest, dc, self.m.static(rv[1]))
            return
        if k == "ThreadLocalPointer":
            v = self.tmp()
            self.m.declare("declare ptr @llvm.threadlocal.address.p0(ptr)")
            self.emit_line("%s = call ptr @llvm.threadlocal.address.p0(ptr %s)" % (v, self.m.thread_local(rv[1])))
            self.set_local(dest, dc, v)
            return
        if k == "TablePointer":
            self.set_local(dest, dc, self.m.table(self.p.look(self.env, rv[1])))
            return
        if k == "Intrinsic":
            self.intrinsic(dest, dc, rv[1], rv[2])
            return
        v = self.arith(rv, dc)
        if v is not None:
            self.set_local(dest, dc, v)

    def c_function(self, cid):
        """An extern "C" function: an import keeps its link name; an export of ours is a Rattle function
        that this prototype calls directly (the C ABI and Rattle's agree for scalars)."""
        if cid in self.p.functions:
            return "@" + self.m.function(cid, [])
        name = self.p.names.get(cid, "c%d" % cid).split("::")[-1]
        self.m.declare("declare void @%s()" % name)
        return "@" + name

    def read_variant(self, c, ptr, align):
        lay = self.p.layout(c)
        shape = lay.get("shape")
        if shape is None or not shape["tags"] or all(t is None for t in shape["tags"]):
            u = shape["untagged"] if shape else 0
            return str(u if u is not None else 0)
        start, size = shape["tag"]
        p = self.gep(ptr, start)
        tv = self.tmp()
        self.emit_line("%s = load i%d, ptr %s, align 1" % (tv, size * 8, p))
        # The variant whose tag this is, or else the untagged one.
        u = shape["untagged"]
        res = str(u if u is not None else 0)
        for idx, t in enumerate(shape["tags"]):
            if t is None:
                continue
            e = self.tmp()
            self.emit_line("%s = icmp eq i%d %s, %d" % (e, size * 8, tv, self.signed_text(t, size * 8)))
            r = self.tmp()
            self.emit_line("%s = select i1 %s, i32 %d, i32 %s" % (r, e, idx, res))
            res = r
        return res

    # ---- intrinsics

    def intrinsic(self, dest, dc, intr, operands):
        k = intr[0]
        if k == "SystemCall":
            name = intr[1]
            vals = []
            for op in operands:
                c = self.operand_type(op)
                t, v = self.scalar(op)
                if t == "ptr":
                    r = self.tmp()
                    self.emit_line("%s = ptrtoint ptr %s to i64" % (r, v))
                    v = r
                elif t != "i64":
                    r = self.tmp()
                    ext = "sext" if c[1] in SIGNED else "zext"
                    self.emit_line("%s = %s %s %s to i64" % (r, ext, t, v))
                    v = r
                vals.append("i64 " + v)
            fn = "rattle_sys_" + name
            # A library has one import for a panic, which ../rt.c calls.
            ours = self.m.args.library and name == "report"
            where = " " + self.m.import_from("sys", name) if self.m.wasm and not ours else ""
            self.m.declare("declare i64 @%s(%s) nounwind%s" % (fn, ", ".join(["i64"] * len(vals)), where))
            self.m.syscalls = getattr(self.m, "syscalls", set()) | {(name, len(vals))}
            v = self.tmp()
            self.emit_line("%s = call i64 @%s(%s)" % (v, fn, ", ".join(vals)))
            self.set_local(dest, dc, v)
            return
        if k in ("AtomicLoad", "AtomicStore", "Swap", "CompareExchange", "Fetch"):
            self.atomic(dest, dc, intr, operands)
            return
        if k == "Wide":
            self.wide(dest, dc, intr[1][0], operands)
            return
        if k == "Select":
            (_, c), (t, a), (_, b) = [self.scalar(o) for o in operands]
            c_ty = self.ctype(intr[1])
            if t is None or t == "void":
                return
            v = self.tmp()
            self.emit_line("%s = select i1 %s, %s %s, %s %s" % (v, c, t, a, t, b))
            self.set_local(dest, dc, v)
            return
        if k == "Repeat":
            c = self.ctype(intr[1])
            e = c[1]
            el = self.p.layout(e)
            dst = self.slot(dest)
            for i in range(c[2]):
                self.operand_to_mem(operands[0], self.gep(dst, i * el["size"]), e)
            return
        if k == "BlackBox":
            c = self.operand_type(operands[0])
            if llty(c) is not None:
                if llty(c) != "void":
                    t, v = self.scalar(operands[0])
                    self.set_local(dest, dc, v)
            else:
                self.operand_to_mem(operands[0], self.slot(dest), c)
            return
        if k == "Transmute":
            a = self.ctype(intr[1])
            b = self.ctype(intr[2])
            la = self.p.layout(a)
            tmp = "%%x%d" % self.n
            self.n += 1
            self.entry_lines.append("  %s = alloca [%d x i8], align %d" % (tmp, max(la["size"], 1), max(la["align"], self.p.layout(b)["align"])))
            self.operand_to_mem(operands[0], tmp, a)
            lb = self.p.layout(b)
            if llty(b) is not None:
                if lb["size"]:
                    self.set_local(dest, dc, self.load_scalar(b, tmp, lb["align"]))
            else:
                self.memcpy(self.slot(dest), tmp, lb["size"], 1)
            return
        if k in ("Prefetch", "SpinLoop", "Fence"):
            if k == "Fence":
                self.emit_line("fence seq_cst")
            return
        if k == "Offset":
            (_, p), (t, n) = [self.scalar(o) for o in operands]
            v = self.tmp()
            self.emit_line("%s = getelementptr i8, ptr %s, %s %s" % (v, p, t, n))
            self.set_local(dest, dc, v)
            return
        if k == "Distance":
            (_, a), (_, b) = [self.scalar(o) for o in operands]
            x, y, v = self.tmp(), self.tmp(), self.tmp()
            self.emit_line("%s = ptrtoint ptr %s to i64" % (x, a))
            self.emit_line("%s = ptrtoint ptr %s to i64" % (y, b))
            self.emit_line("%s = sub i64 %s, %s" % (v, x, y))
            self.set_local(dest, dc, v)
            return
        if k in ("Addr", "ExposeProvenance"):
            _, p = self.scalar(operands[0])
            v = self.tmp()
            self.emit_line("%s = ptrtoint ptr %s to i64" % (v, p))
            self.set_local(dest, dc, v)
            return
        if k == "WithAddr":
            # Keeps the pointer's provenance: a gep by the difference of the addresses.
            (_, p), (_, a) = [self.scalar(o) for o in operands]
            old, d, v = self.tmp(), self.tmp(), self.tmp()
            self.emit_line("%s = ptrtoint ptr %s to i64" % (old, p))
            self.emit_line("%s = sub i64 %s, %s" % (d, a, old))
            self.emit_line("%s = getelementptr i8, ptr %s, i64 %s" % (v, p, d))
            self.set_local(dest, dc, v)
            return
        if k == "WithExposedProvenance":
            _, a = self.scalar(operands[0])
            v = self.tmp()
            self.emit_line("%s = inttoptr i64 %s to ptr" % (v, a))
            self.set_local(dest, dc, v)
            return
        if k in ("MapPages", "UnmapPages", "RemapPages", "Spawn", "Wait", "Wake"):
            vals = [self.scalar(o) for o in operands]
            sig = {"MapPages": "ptr", "UnmapPages": "void", "RemapPages": "ptr", "Spawn": "i1",
                   "Wait": "void", "Wake": "void"}[k]
            fn = "rattle_rt_%s%d" % (k.lower(), len(vals))
            self.m.declare("declare %s @%s(%s) nounwind" % (sig, fn, ", ".join(t for t, _ in vals)))
            args = ", ".join("%s %s" % tv for tv in vals)
            if self.m.wasm and k == "Spawn":
                raise Unsupported("a thread")
            if sig == "void":
                self.emit_line("call void @%s(%s)" % (fn, args))
            else:
                v = self.tmp()
                self.emit_line("%s = call %s @%s(%s)" % (v, sig, fn, args))
                self.set_local(dest, dc, v)
            return
        if k in ("FunnelShl", "FunnelShr"):
            (t, hi), (_, lo), (ta, n) = [self.scalar(o) for o in operands]
            n = self.cast_int(ta, n, t, False)
            v = self.tmp()
            fn = "fshl" if k == "FunnelShl" else "fshr"
            self.m.declare("declare %s @llvm.%s.%s(%s, %s, %s)" % (t, fn, t, t, t, t))
            if k == "FunnelShl":
                self.emit_line("%s = call %s @llvm.fshl.%s(%s %s, %s %s, %s %s)" % (v, t, t, t, hi, t, lo, t, n))
            else:
                self.emit_line("%s = call %s @llvm.fshr.%s(%s %s, %s %s, %s %s)" % (v, t, t, t, hi, t, lo, t, n))
            self.set_local(dest, dc, v)
            return
        raise Unsupported("intrinsic " + k)

    def atomic(self, dest, dc, intr, operands):
        k = intr[0]
        order = "seq_cst" if intr[-2][0] == "SeqCst" else None
        c = self.ctype(intr[-1])
        t = memty(c)
        al = self.p.layout(c)["size"]
        vals = [self.scalar(o) for o in operands]

        def ival(tv):
            ty, v = tv
            if ty == "i1":
                r = self.tmp()
                self.emit_line("%s = zext i1 %s to i8" % (r, v))
                return r
            return v

        def result(v):
            if llty(c) == "i1":
                r = self.tmp()
                self.emit_line("%s = trunc i8 %s to i1" % (r, v))
                v = r
            self.set_local(dest, dc, v)
        if k == "AtomicLoad":
            v = self.tmp()
            self.emit_line("%s = load atomic %s, ptr %s %s, align %d" % (v, t, vals[0][1], order or "acquire", al))
            result(v)
        elif k == "AtomicStore":
            self.emit_line("store atomic %s %s, ptr %s %s, align %d" % (t, ival(vals[1]), vals[0][1], order or "release", al))
        elif k == "Swap":
            v = self.tmp()
            self.emit_line("%s = atomicrmw xchg ptr %s, %s %s %s, align %d" % (v, vals[0][1], t, ival(vals[1]), order or "acq_rel", al))
            result(v)
        elif k == "CompareExchange":
            pair, v = self.tmp(), self.tmp()
            self.emit_line("%s = cmpxchg ptr %s, %s %s, %s %s %s %s, align %d" % (
                pair, vals[0][1], t, ival(vals[1]), t, ival(vals[2]), order or "acq_rel", order or "acquire", al))
            self.emit_line("%s = extractvalue { %s, i1 } %s, 0" % (v, t, pair))
            result(v)
        elif k == "Fetch":
            op = intr[1]
            signed = c[1] in SIGNED
            names = {"Add": "add", "Sub": "sub", "BitAnd": "and", "BitOr": "or", "BitXor": "xor",
                     "BitNand": "nand", "Min": "min" if signed else "umin", "Max": "max" if signed else "umax"}
            if op[0] not in names or (op[0] in ("Add", "Sub") and op[1][0] != "Wrapping" and False):
                raise Unsupported("fetch " + op[0])
            v = self.tmp()
            self.emit_line("%s = atomicrmw %s ptr %s, %s %s %s, align %d" % (
                v, names[op[0]], vals[0][1], t, ival(vals[1]), order or "acq_rel", al))
            result(v)

    def wide(self, dest, dc, op, operands):
        vals = [self.scalar(o) for o in operands]
        t = vals[0][0]
        a, b = vals[0][1], vals[1][1]
        c0 = self.operand_type(operands[0])
        signed = c0[1] in SIGNED
        dst = self.slot(dest)
        shape = self.p.layout(dc)["shape"]
        (o0, f0), (o1, f1) = shape["variants"][0]
        if op in ("OverflowingAdd", "OverflowingSub", "OverflowingMul"):
            base = {"OverflowingAdd": "add", "OverflowingSub": "sub", "OverflowingMul": "mul"}[op]
            fn = "llvm.%s%s.with.overflow.%s" % ("s" if signed else "u", base, t)
            self.m.declare("declare { %s, i1 } @%s(%s, %s)" % (t, fn, t, t))
            r = self.tmp()
            self.emit_line("%s = call { %s, i1 } @%s(%s %s, %s %s)" % (r, t, fn, t, a, t, b))
            v, o = self.tmp(), self.tmp()
            self.emit_line("%s = extractvalue { %s, i1 } %s, 0" % (v, t, r))
            self.emit_line("%s = extractvalue { %s, i1 } %s, 1" % (o, t, r))
            if len(vals) == 3:
                # With a carry (or borrow) in: a second step, and either step may overflow.
                cin = self.tmp()
                self.emit_line("%s = zext i1 %s to %s" % (cin, vals[2][1], t))
                r2 = self.tmp()
                self.emit_line("%s = call { %s, i1 } @%s(%s %s, %s %s)" % (r2, t, fn, t, v, t, cin))
                v2, o2, oo = self.tmp(), self.tmp(), self.tmp()
                self.emit_line("%s = extractvalue { %s, i1 } %s, 0" % (v2, t, r2))
                self.emit_line("%s = extractvalue { %s, i1 } %s, 1" % (o2, t, r2))
                if signed:
                    self.emit_line("%s = xor i1 %s, %s" % (oo, o, o2))
                else:
                    self.emit_line("%s = or i1 %s, %s" % (oo, o, o2))
                v, o = v2, oo
            self.store_scalar(f0, v, self.gep(dst, o0), 1)
            self.store_scalar(f1, o, self.gep(dst, o1), 1)
            return
        if op == "WideningMul":
            w = int(t[1:])
            t2 = "i%d" % (2 * w)
            ext = "sext" if signed else "zext"
            x, y, p = self.tmp(), self.tmp(), self.tmp()
            self.emit_line("%s = %s %s %s to %s" % (x, ext, t, a, t2))
            self.emit_line("%s = %s %s %s to %s" % (y, ext, t, b, t2))
            self.emit_line("%s = mul %s %s, %s" % (p, t2, x, y))
            for extra in vals[2:]:
                e, q = self.tmp(), self.tmp()
                self.emit_line("%s = %s %s %s to %s" % (e, ext, t, extra[1], t2))
                self.emit_line("%s = add %s %s, %s" % (q, t2, p, e))
                p = q
            lo, hs, hi = self.tmp(), self.tmp(), self.tmp()
            self.emit_line("%s = trunc %s %s to %s" % (lo, t2, p, t))
            self.emit_line("%s = %s %s %s, %d" % (hs, "ashr" if signed else "lshr", t2, p, w))
            self.emit_line("%s = trunc %s %s to %s" % (hi, t2, hs, t))
            self.store_scalar(f0, lo, self.gep(dst, o0), 1)
            self.store_scalar(f1, hi, self.gep(dst, o1), 1)
            return
        raise Unsupported("wide " + op)

    # ---- arithmetic (Operators.antt)

    def cast_int(self, tf, v, tt, signed):
        if tf == tt:
            return v
        r = self.tmp()
        wf, wt = int(tf[1:]), int(tt[1:])
        if wf > wt:
            self.emit_line("%s = trunc %s %s to %s" % (r, tf, v, tt))
        else:
            self.emit_line("%s = %s %s %s to %s" % (r, "sext" if signed else "zext", tf, v, tt))
        return r

    def arith(self, rv, dc):
        k = rv[0]
        if k == "Binary":
            return self.binary(rv[1], self.ctype(rv[2]), rv[3], rv[4])
        if k == "Unary":
            return self.unary(rv[1], self.ctype(rv[2]), rv[3])
        if k in ("Cast", "TruncatingCast", "SaturatingCast", "BitCast", "RoundingCast"):
            if k == "RoundingCast":
                return self.cast(k, self.ctype(rv[2]), self.ctype(rv[3]), rv[4])
            return self.cast(k, self.ctype(rv[1]), self.ctype(rv[2]), rv[3])
        if k == "ChooseBits":
            _, v = self.scalar(rv[2])
            return v
        if k == "MulAdd":
            c = self.ctype(rv[2])
            t = llty(c)
            (_, a), (_, b), (_, d) = [self.scalar(o) for o in rv[3:6]]
            if t in ("float", "double"):
                self.m.declare("declare %s @llvm.fma.%s(%s, %s, %s)" % (t, self.fsuf(t), t, t, t))
                v = self.tmp()
                self.emit_line("%s = call %s @llvm.fma.%s(%s %s, %s %s, %s %s)" % (v, t, self.fsuf(t), t, a, t, b, t, d))
                return v
            m, v = self.tmp(), self.tmp()
            self.emit_line("%s = mul %s %s, %s" % (m, t, a, b))
            self.emit_line("%s = add %s %s, %s" % (v, t, m, d))
            return v
        raise Unsupported("rvalue " + k)

    def fsuf(self, t):
        return "f32" if t == "float" else "f64"

    def binary(self, op, c, x, y):
        t = llty(c)
        name = op[0]
        mode = op[1][0] if len(op) > 1 and isinstance(op[1], tuple) else None
        tx, a = self.scalar(x)
        ty_, b = self.scalar(y)
        v = self.tmp()
        if t in ("float", "double"):
            fops = {"Add": "fadd", "Sub": "fsub", "Mul": "fmul", "Div": "fdiv", "Rem": "frem"}
            if name in fops:
                self.emit_line("%s = %s %s %s, %s" % (v, fops[name], t, a, b))
                return v
            cmps = {"Eq": "oeq", "Ne": "une", "Lt": "olt", "Le": "ole", "Gt": "ogt", "Ge": "oge"}
            if name in cmps:
                self.emit_line("%s = fcmp %s %s %s, %s" % (v, cmps[name], t, a, b))
                return v
            if name in ("Min", "Max"):
                # A tie gives the first, and a NaN gives way to a number (Syntax.antt).
                na, nb, better, pick, r = self.tmp(), self.tmp(), self.tmp(), self.tmp(), self.tmp()
                self.emit_line("%s = fcmp uno %s %s, %s" % (na, t, a, a))
                self.emit_line("%s = fcmp uno %s %s, %s" % (nb, t, b, b))
                self.emit_line("%s = fcmp %s %s %s, %s" % (better, "olt" if name == "Min" else "ogt", t, b, a))
                self.emit_line("%s = or i1 %s, %s" % (pick, na, better))
                q = self.tmp()
                self.emit_line("%s = select i1 %s, %s %s, %s %s" % (q, pick, t, b, t, a))
                self.emit_line("%s = select i1 %s, %s %s, %s %s" % (r, nb, t, a, t, q))
                return r
            if name in ("Minimum", "Maximum"):
                fn = "llvm.%s.%s" % (name.lower(), self.fsuf(t))
                self.m.declare("declare %s @%s(%s, %s)" % (t, fn, t, t))
                self.emit_line("%s = call %s @%s(%s %s, %s %s)" % (v, t, fn, t, a, t, b))
                return v
            if name == "CopySign":
                fn = "llvm.copysign.%s" % self.fsuf(t)
                self.m.declare("declare %s @%s(%s, %s)" % (t, fn, t, t))
                self.emit_line("%s = call %s @%s(%s %s, %s %s)" % (v, t, fn, t, a, t, b))
                return v
            raise Unsupported("float " + name)
        if t == "ptr":
            cmps = {"Eq": "eq", "Ne": "ne", "Lt": "ult", "Le": "ule", "Gt": "ugt", "Ge": "uge"}
            if name in cmps:
                self.emit_line("%s = icmp %s ptr %s, %s" % (v, cmps[name], a, b))
                return v
            raise Unsupported("pointer " + name)
        signed = c[1] in SIGNED
        w = int(t[1:])
        if name in ("Shl", "Shr", "RotateLeft", "RotateRight"):
            yc = self.operand_type(y)
            b = self.cast_int(ty_, b, t, yc[1] in SIGNED)
            if name in ("RotateLeft", "RotateRight"):
                fn = "llvm.%s.%s" % ("fshl" if name == "RotateLeft" else "fshr", t)
                self.m.declare("declare %s @%s(%s, %s, %s)" % (t, fn, t, t, t))
                self.emit_line("%s = call %s @%s(%s %s, %s %s, %s %s)" % (v, t, fn, t, a, t, a, t, b))
                return v
            if t == "i1":
                raise Unsupported("bool shift")
            if mode == "Wrapping" or not self.proved:
                m = self.tmp()
                self.emit_line("%s = and %s %s, %d" % (m, t, b, w - 1))
                b = m
            ins = "shl" if name == "Shl" else ("ashr" if signed else "lshr")
            self.emit_line("%s = %s %s %s, %s" % (v, ins, t, a, b))
            return v
        cmps = {"Eq": "eq", "Ne": "ne", "Lt": "slt" if signed else "ult", "Le": "sle" if signed else "ule",
                "Gt": "sgt" if signed else "ugt", "Ge": "sge" if signed else "uge"}
        if name in cmps:
            self.emit_line("%s = icmp %s %s %s, %s" % (v, cmps[name], t, a, b))
            return v
        bits = {"BitAnd": "and", "BitOr": "or", "BitXor": "xor"}
        if name in bits:
            self.emit_line("%s = %s %s %s, %s" % (v, bits[name], t, a, b))
            return v
        if name in ("Add", "Sub", "Mul"):
            ins = name.lower()
            if mode == "Saturating":
                if name == "Mul":
                    return self.sat_mul(t, a, b, signed)
                fn = "llvm.%s%s.sat.%s" % ("s" if signed else "u", "add" if name == "Add" else "sub", t)
                self.m.declare("declare %s @%s(%s, %s)" % (t, fn, t, t))
                self.emit_line("%s = call %s @%s(%s %s, %s %s)" % (v, t, fn, t, a, t, b))
                return v
            flag = ""
            if mode == "Strict" and self.proved:
                flag = " nsw" if signed else " nuw"
            self.emit_line("%s = %s%s %s %s, %s" % (v, ins, flag, t, a, b))
            return v
        if name in ("Div", "Rem"):
            return self.divide(name, mode, t, a, b, signed, w)
        if name in ("Min", "Max"):
            fn = "llvm.%s%s.%s" % ("s" if signed else "u", name.lower(), t)
            self.m.declare("declare %s @%s(%s, %s)" % (t, fn, t, t))
            self.emit_line("%s = call %s @%s(%s %s, %s %s)" % (v, t, fn, t, a, t, b))
            return v
        if name == "ThreeWay":
            fn = "llvm.%scmp.i8.%s" % ("s" if signed else "u", t)
            self.m.declare("declare i8 @%s(%s, %s)" % (fn, t, t))
            self.emit_line("%s = call i8 @%s(%s %s, %s %s)" % (v, fn, t, a, t, b))
            return v
        raise Unsupported("integer " + name)

    def sat_mul(self, t, a, b, signed):
        fn = "llvm.%smul.with.overflow.%s" % ("s" if signed else "u", t)
        self.m.declare("declare { %s, i1 } @%s(%s, %s)" % (t, fn, t, t))
        r, v, o, res = self.tmp(), self.tmp(), self.tmp(), self.tmp()
        self.emit_line("%s = call { %s, i1 } @%s(%s %s, %s %s)" % (r, t, fn, t, a, t, b))
        self.emit_line("%s = extractvalue { %s, i1 } %s, 0" % (v, t, r))
        self.emit_line("%s = extractvalue { %s, i1 } %s, 1" % (o, t, r))
        w = int(t[1:])
        if not signed:
            self.emit_line("%s = select i1 %s, %s -1, %s %s" % (res, o, t, t, v))
            return res
        x, neg, lim = self.tmp(), self.tmp(), self.tmp()
        self.emit_line("%s = xor %s %s, %s" % (x, t, a, b))
        self.emit_line("%s = icmp slt %s %s, 0" % (neg, t, x))
        self.emit_line("%s = select i1 %s, %s %d, %s %d" % (lim, neg, t, -(1 << (w - 1)), t, (1 << (w - 1)) - 1))
        self.emit_line("%s = select i1 %s, %s %s, %s %s" % (res, o, t, lim, t, v))
        return res

    def divide(self, name, mode, t, a, b, signed, w):
        ins = ("s" if signed else "u") + ("div" if name == "Div" else "rem")
        if not self.proved or mode != "Strict":
            # Division by zero is a fault in MIR, and an immediate UB in LLVM: trap on it, and give
            # MIN / -1 (wrapping, or a strict fault) its wrapped value, which LLVM would also call UB.
            z = self.tmp()
            self.emit_line("%s = icmp eq %s %s, 0" % (z, t, b))
            ok, bad = self.label("divok"), self.label("divzero")
            self.term("br i1 %s, label %%%s, label %%%s" % (z, bad, ok))
            self.lines.append("%s:" % bad)
            self.terminated = False
            self.trap("UserAbort")
            self.lines.append("%s:" % ok)
            self.terminated = False
            if signed:
                m1, mn, both, b2 = self.tmp(), self.tmp(), self.tmp(), self.tmp()
                self.emit_line("%s = icmp eq %s %s, -1" % (m1, t, b))
                self.emit_line("%s = icmp eq %s %s, %d" % (mn, t, a, -(1 << (w - 1))))
                self.emit_line("%s = and i1 %s, %s" % (both, m1, mn))
                self.emit_line("%s = select i1 %s, %s 1, %s %s" % (b2, both, t, t, b))
                q = self.tmp()
                self.emit_line("%s = %s %s %s, %s" % (q, ins, t, a, b2))
                r = self.tmp()
                if name == "Div":
                    na = self.tmp()
                    self.emit_line("%s = sub %s 0, %s" % (na, t, a))
                    self.emit_line("%s = select i1 %s, %s %s, %s %s" % (r, both, t, na, t, q))
                else:
                    self.emit_line("%s = select i1 %s, %s 0, %s %s" % (r, both, t, t, q))
                return r
        v = self.tmp()
        self.emit_line("%s = %s %s %s, %s" % (v, ins, t, a, b))
        return v

    def unary(self, op, c, x):
        t = llty(c)
        name = op[0]
        tx, a = self.scalar(x)
        v = self.tmp()
        if t in ("float", "double"):
            if name == "Neg":
                self.emit_line("%s = fneg %s %s" % (v, t, a))
                return v
            if name == "IsNan":
                self.emit_line("%s = fcmp uno %s %s, %s" % (v, t, a, a))
                return v
            fns = {"Abs": "fabs", "Sqrt": "sqrt"}
            if name == "ToWhole":
                fns["ToWhole"] = {"TowardZero": "trunc", "TowardNegative": "floor", "TowardPositive": "ceil",
                                  "TiesAway": "round", "TiesEven": "roundeven"}[op[2][0]]
            if name == "Canonical":
                fns["Canonical"] = "canonicalize"
            if name in fns:
                fn = "llvm.%s.%s" % (fns[name], self.fsuf(t))
                self.m.declare("declare %s @%s(%s)" % (t, fn, t))
                self.emit_line("%s = call %s @%s(%s %s)" % (v, t, fn, t, a))
                return v
            raise Unsupported("float unary " + name)
        if t == "i1":
            if name == "Not":
                self.emit_line("%s = xor i1 %s, true" % (v, a))
                return v
            raise Unsupported("bool unary " + name)
        if name == "Neg":
            self.emit_line("%s = sub %s 0, %s" % (v, t, a))
            return v
        if name == "Not":
            self.emit_line("%s = xor %s %s, -1" % (v, t, a))
            return v
        fns = {"LeadingZeros": "ctlz", "TrailingZeros": "cttz"}
        if name in fns:
            fn = "llvm.%s.%s" % (fns[name], t)
            self.m.declare("declare %s @%s(%s, i1)" % (t, fn, t))
            self.emit_line("%s = call %s @%s(%s %s, i1 false)" % (v, t, fn, t, a))
            return v
        fns = {"CountOnes": "ctpop", "SwapBytes": "bswap", "ReverseBits": "bitreverse"}
        if name in fns:
            if name == "SwapBytes" and t == "i8":
                return a
            fn = "llvm.%s.%s" % (fns[name], t)
            self.m.declare("declare %s @%s(%s)" % (t, fn, t))
            self.emit_line("%s = call %s @%s(%s %s)" % (v, t, fn, t, a))
            return v
        if name == "Abs":
            fn = "llvm.abs.%s" % t
            self.m.declare("declare %s @%s(%s, i1)" % (t, fn, t))
            self.emit_line("%s = call %s @%s(%s %s, i1 false)" % (v, t, fn, t, a))
            return v
        raise Unsupported("integer unary " + name)

    def cast(self, k, cf, ct, x):
        tf, tt = llty(cf), llty(ct)
        _, a = self.scalar(x)
        if tf == "void" or tt == "void":
            return None
        if tf == tt and tf in ("ptr", "float", "double"):
            return a
        v = self.tmp()
        sf = cf[1] in SIGNED
        st = ct[1] in SIGNED
        fl = ("float", "double")
        if k == "BitCast":
            if tf == "ptr" and tt != "ptr":
                self.emit_line("%s = ptrtoint ptr %s to %s" % (v, a, tt))
            elif tt == "ptr" and tf != "ptr":
                self.emit_line("%s = inttoptr %s %s to ptr" % (v, tf, a))
            elif tf == tt:
                return a
            else:
                self.emit_line("%s = bitcast %s %s to %s" % (v, tf, a, tt))
            return v
        if tf in fl and tt in fl:
            if tf == tt:
                return a
            self.emit_line("%s = %s %s %s to %s" % (v, "fpext" if tf == "float" else "fptrunc", tf, a, tt))
            return v
        if tf in fl:
            if k == "SaturatingCast":
                fn = "llvm.fpto%si.sat.%s.%s" % ("s" if st else "u", tt, self.fsuf(tf))
                self.m.declare("declare %s @%s(%s)" % (tt, fn, tf))
                self.emit_line("%s = call %s @%s(%s %s)" % (v, tt, fn, tf, a))
                return v
            self.emit_line("%s = fpto%si %s %s to %s" % (v, "s" if st else "u", tf, a, tt))
            return v
        if tt in fl:
            if tf == "i1":
                z = self.tmp()
                self.emit_line("%s = zext i1 %s to i8" % (z, a))
                a, tf = z, "i8"
            self.emit_line("%s = %stofp %s %s to %s" % (v, "si" if sf else "ui", tf, a, tt))
            return v
        if tf == "ptr" or tt == "ptr":
            if tf == tt:
                return a
            raise Unsupported("pointer cast")
        if tf == "i1":
            self.emit_line("%s = zext i1 %s to %s" % (v, a, tt))
            return v
        if tt == "i1":
            self.emit_line("%s = icmp ne %s %s, 0" % (v, tf, a))
            return v
        wf, wt = int(tf[1:]), int(tt[1:])
        if k == "SaturatingCast":
            return self.sat_int(tf, tt, a, sf, st, wf, wt)
        if wf == wt:
            return a
        if wf > wt:
            self.emit_line("%s = trunc %s %s to %s" % (v, tf, a, tt))
        else:
            self.emit_line("%s = %s %s %s to %s" % (v, "sext" if sf else "zext", tf, a, tt))
        return v

    def sat_int(self, tf, tt, a, sf, st, wf, wt):
        lo = -(1 << (wt - 1)) if st else 0
        hi = (1 << (wt - 1)) - 1 if st else (1 << wt) - 1
        w = max(wf, wt) + 1
        tw = "i%d" % w
        x = self.tmp()
        self.emit_line("%s = %s %s %s to %s" % (x, "sext" if sf else "zext", tf, a, tw))
        c1, c2, y, z, r = self.tmp(), self.tmp(), self.tmp(), self.tmp(), self.tmp()
        self.emit_line("%s = icmp slt %s %s, %d" % (c1, tw, x, lo))
        self.emit_line("%s = select i1 %s, %s %d, %s %s" % (y, c1, tw, lo, tw, x))
        self.emit_line("%s = icmp sgt %s %s, %d" % (c2, tw, y, hi))
        self.emit_line("%s = select i1 %s, %s %d, %s %s" % (z, c2, tw, hi, tw, y))
        self.emit_line("%s = trunc %s %s to %s" % (r, tw, z, tt))
        return r


def linux_numbers():
    """std's system calls by name: compiler/backend/runtime/src/calls.rt (Linux x86-64 numbers)."""
    import re
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "../../compiler/backend/runtime/src/calls.rt")
    return {m.group(1): int(m.group(2)) for m in re.finditer(r'\("([a-z0-9_]+)", (\d+), \d+\)', open(path).read())}


def write_sys_c(path, calls):
    numbers = linux_numbers()
    out = ["// Generated by mir2ll.py: one wrapper per system call that the program makes.",
           "#include <stdint.h>",
           "int64_t rattle_os_syscall(int64_t, int64_t, int64_t, int64_t, int64_t, int64_t, int64_t);"]
    for name, n in calls:
        params = ", ".join("int64_t a%d" % i for i in range(n)) or "void"
        a = ["a%d" % i for i in range(n)] + ["0"] * (6 - n)
        if name == "report":
            # A panic's message: as writev of one buffer to standard error (runtime/src/report.rt).
            body = "return rattle_os_syscall(1, 2, a0, a1, 0, 0, 0);"
        elif name in numbers:
            body = "return rattle_os_syscall(%d, %s);" % (numbers[name], ", ".join(a[:6]))
        else:
            body = "return -38; /* ENOSYS: not in calls.rt */"
        out.append("int64_t rattle_sys_%s(%s) { %s }" % (name, params, body))
    open(path, "w").write("\n".join(out) + "\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mir", nargs="+")
    ap.add_argument("-o", "--output", required=True)
    ap.add_argument("--main", help="the program's main, by its full name (default: the last crate's ::main)")
    ap.add_argument("--target", default="wasm64-unknown-unknown")
    ap.add_argument("--library", action="store_true", help="WebAssembly: no main, only the exported `extern \"C\" fn`s")
    ap.add_argument("--features", help="target-features for every function, such as +bulk-memory")
    ap.add_argument("--cpu", help="target-cpu for every function, as rustc and clang set it (so that LTO may inline across)")
    ap.add_argument("--verdict", action="store_true", help="read one whole-program MIR from a successful verdict --mir; implies --proved and --strict")
    ap.add_argument("--proved", action="store_true", help="the program has a verdict: emit nsw/nuw and unreachable")
    ap.add_argument("--strict", action="store_true", help="fail on anything unsupported")
    ap.add_argument("--export-all", action="store_true")
    ap.add_argument("--report", help="write a JSON report of what was lowered")
    ap.add_argument("--sys-c", help="write the C wrappers of the system calls that the program makes")
    args = ap.parse_args()
    verdict = None
    if args.library and not args.target.startswith("wasm"):
        ap.error("--library is for a WebAssembly target")
    if args.verdict:
        if len(args.mir) != 1 or args.main or args.export_all:
            ap.error("--verdict takes one MIR file and uses its own entry point")
        verdict = mirdec.load_verdict(args.mir[0])
        args.proved = args.strict = True
        main_id = verdict["main_id"]
    else:
        last = mirdec.load(args.mir[-1])
        main_id = None
        for item_id, name, f in last["functions"]:
            if (args.main and name == args.main) or (not args.main and name.endswith("::main") and name.count("::") == 1):
                main_id = item_id
    if args.library:
        main_id = None
    elif main_id is None:
        sys.exit("mir2ll: no main in %s" % args.mir[-1])
    prog = Program(args.mir, verdict)
    mod = Module(prog, args)
    entry = mod.run(main_id)
    if args.library and not mod.js_exports:
        sys.exit("mir2ll: a library exports something: #[unsafe(no_mangle)] pub extern \"C\" fn")
    with open(args.output, "w") as out:
        out.write("; Rattle MIR lowered by mir2ll.py\n")
        if mod.wasm:
            # Pointers of 64 bits, as Rattle's layouts have them: see ../build.sh.
            out.write('target datalayout = "e-m:e-p:64:64-p10:8:8-p20:8:8-i64:64-i128:128-n32:64-S128-ni:1:10:20"\n')
        out.write('target triple = "%s"\n\n' % args.target)
        if mod.js_exports:
            out.write("@llvm.used = appending global [%d x ptr] [%s], section \"llvm.metadata\"\n" % (
                len(mod.js_exports), ", ".join("ptr " + e for e in mod.js_exports)))
        for g in mod.globals:
            out.write(g + "\n")
        out.write("\n")
        for d in sorted(mod.decls) + sorted(set(mod.imported.values())):
            out.write(d + "\n")
        out.write("\n")
        for f in mod.out:
            out.write(f + "\n")
        if entry is not None:
            out.write("define i8 @rattle_main() #0 {\n  %%r = call i8 @%s()\n  ret i8 %%r\n}\n" % entry)
        cpu = ' "target-cpu"="%s"' % args.cpu if args.cpu else ""
        if args.features:
            cpu += ' "target-features"="%s"' % args.features
        # No mustprogress: a Rattle loop or recursion may run forever (logic/semantics: Terminates is
        # a precondition on the run, not a promise of the code), so LLVM may not assume it ends.
        shape = "" if mod.wasm else ' "probe-stack"="inline-asm" "frame-pointer"="non-leaf"'
        out.write("attributes #0 = { nounwind%s%s }\n" % (shape, cpu))
        for i, (module, name) in enumerate(mod.import_attributes):
            out.write('attributes #%d = { nounwind "wasm-import-module"="%s" "wasm-import-name"="%s" }\n' % (i + 1, module, name))
    if args.sys_c:
        write_sys_c(args.sys_c, sorted(getattr(mod, "syscalls", set())))
    for n in mod.notes:
        sys.stderr.write("mir2ll: %s\n" % n)
    if args.report:
        import json
        report = {"functions": len(mod.done), "unsupported": mod.unsupported, "notes": mod.notes,
                  "syscalls": sorted(getattr(mod, "syscalls", set()))}
        if verdict is not None:
            report["verdict_mir"] = {key: verdict[key] for key in ("sha256", "crate_count", "main_id", "max_type_depth")}
        with open(args.report, "w") as stream:
            json.dump(report, stream, indent=1)
    sys.stderr.write("mir2ll: %d functions, %d unsupported\n" % (len(mod.done), len(mod.unsupported)))


if __name__ == "__main__":
    # Types nest as deep as max_type_depth (tests/config); the walk over them recurses. A thread with a
    # large stack lets Python recurse that far.
    import threading
    sys.setrecursionlimit(200000)
    threading.stack_size(512 * 1024 * 1024)
    status = [1]

    def run():
        try:
            main()
            status[0] = 0
        except SystemExit as e:
            status[0] = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
            if isinstance(e.code, str):
                sys.stderr.write(e.code + "\n")
        except BaseException:
            import traceback
            traceback.print_exc()
    t = threading.Thread(target=run)
    t.start()
    t.join()
    sys.exit(status[0])

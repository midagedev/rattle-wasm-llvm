# Copyright 2026 Anthropic PBC
# SPDX-License-Identifier: Apache-2.0
#
# From punnerud/rattle-macos: see ../NOTICE.
"""Rattle's layouts, transcribed from logic/semantics/language/src/Layout/{Rules,Scalars,Shapes}.antt
and Layout.antt, for the target x86_64 of Target.antt (which aarch64-macos shares: 64-bit, little
endian, pointers aligned to 8, integers up to 16).

A Concrete type is a tuple:
  ('s', NAME)        a scalar: Unit Bool U8..U128 I8..I128 RawPointer NonNull F32 F64 MN32 MN64
  ('arr', C, n)      ('simd', C, n)    ('mu', C)  (maybe_uninit)
  ('inst', id, args) ('const', n)      ('wit', id, args)
A Layout is a dict: size align inhabited niche=(bstart, bsize, nstart, nsize), and for an aggregate
'shape' = dict(variants=[[(offset, C)]], tag=(start, size), tags=[n or None], untagged=index or None).
"""

POINTER = 8
INT_MAX_ALIGN = 16
MAX_TYPE_SIZE = 2 ** 63 - 1
NO_NICHE = (0, 0, 0, 0)

INT_BITS = {"U8": 8, "U16": 16, "U32": 32, "U64": 64, "U128": 128,
            "I8": 8, "I16": 16, "I32": 32, "I64": 64, "I128": 128}


class NoLayout(Exception):
    """A type with no layout: MIR aborts with type_overflow where one is needed."""


def int_align(size):
    return min(size, INT_MAX_ALIGN)


def round_up(n, a):
    return n + (a - n % a) % a


def scalar_layout(name):
    if name == "Unit":
        return dict(size=0, align=1, inhabited=True, niche=NO_NICHE)
    if name == "Bool":
        return dict(size=1, align=1, inhabited=True, niche=(0, 1, 2, 254))
    if name in INT_BITS:
        s = INT_BITS[name] // 8
        return dict(size=s, align=int_align(s), inhabited=True, niche=NO_NICHE)
    if name in ("F32", "MN32"):
        return dict(size=4, align=4, inhabited=True, niche=NO_NICHE)
    if name in ("F64", "MN64"):
        return dict(size=8, align=8, inhabited=True, niche=NO_NICHE)
    if name == "RawPointer":
        return dict(size=8, align=POINTER, inhabited=True, niche=NO_NICHE)
    if name == "NonNull":
        return dict(size=8, align=POINTER, inhabited=True, niche=(0, 8, 0, 1))
    raise NoLayout(name)


# ---- Rules.antt

def largest(f, xs):
    m = 0
    for x in xs:
        m = max(m, f(x))
    return m


def last_best(score, xs):
    best = None
    for x in xs:  # the last item with the highest score
        if best is None or not (score(x) < score(best)):
            best = x
    return best


def smallest(f, at_most, xs):
    m = at_most
    for x in xs:
        m = min(m, f(x))
    return m


def place_fields(start, extents):
    out = []
    for e in extents:
        off = round_up(start, e["align"])
        out.append((off, e))
        start = off + e["size"]
    return out


def fields_end(slots):
    return largest(lambda s: s[0] + s[1]["size"], slots)


def offset_in(extents, number, start, order):
    for nxt in order:
        if nxt >= len(extents):
            return start
        e = extents[nxt]
        off = round_up(start, e["align"])
        if nxt == number:
            return off
        start = off + e["size"]
    return start


def place_in_order(order, start, extents):
    if not order:
        return place_fields(start, extents)
    return [(offset_in(extents, i, start, order), e) for i, e in enumerate(extents)]


def moved_niche(offset, n):
    return (offset + n[0], n[1], n[2], n[3])


def best_niche(size, niches):
    most = largest(lambda g: g[3], niches)
    equals = [g for g in niches if not (g[3] < max(1, most))]
    first = last_best(lambda g: max(0, size - g[0]), equals)
    if first is None:
        return NO_NICHE
    last = last_best(lambda g: g[0], equals)
    if last is None:
        return first
    if 0 < first[0] and max(0, size - (first[0] + first[1])) < last[0]:
        return last
    return first


def case_of(repr_, index, extents):
    orders = repr_["orders"]
    order = orders[index] if index < len(orders) else []
    fields = place_in_order(order, 0, extents)
    align = max(max(1, repr_["align"]), largest(lambda e: e["align"], extents))
    size = round_up(fields_end(fields), align)
    discs = repr_["discriminants"]
    return dict(index=index, discriminant=discs[index] if index < len(discs) else index, order=order,
                extents=extents, size=size, align=align,
                niche=best_niche(size, [moved_niche(off, e["niche"]) for off, e in fields]))


def in_memory(case):
    order = case["order"]
    if order and all(i < len(case["extents"]) for i in order):
        return [case["extents"][i] for i in order]
    return case["extents"]


def has_no_values(case):
    return any(not e["inhabited"] for e in case["extents"])


def takes_no_room(e):
    return e["size"] == 0 and e["align"] == 1


def present(cases):
    return [c for c in cases if not (has_no_values(c) and all(takes_no_room(e) for e in c["extents"]))]


def fits_in(size, numbers):
    below = largest(lambda n: -n if n < 0 else 0, numbers)
    limit = 256 ** size if below == 0 else 256 ** size // 2
    return below <= limit and largest(lambda n: n if n > 0 else 0, numbers) < limit


def longest_gap(count, used):
    steps = lambda f, t: (t + count - f - 1) % count
    free_after = lambda n: smallest(lambda u: steps(n, u), count, used)
    greatest = largest(lambda n: n, used)
    best = last_best(lambda it: it[1] * count + steps(it[0], greatest), [(n, free_after(n)) for n in used])
    if best is None:
        return (1, count - 1)
    n, free = best
    return ((n + 1) % count, free)


def takes_the_end(gap, wanted):
    count = 256 ** gap[1]
    nstart, nsize = gap[2], gap[3]
    first_valid = (nstart + nsize) % count
    last_valid = (nstart + count - 1) % count
    from_zero = lambda n: min(n % count, count - n % count)
    is_like_bool = first_valid == 0 and last_valid == 1
    if wanted == 1 and not is_like_bool:
        return from_zero(max(0, nstart + nsize - 1)) <= from_zero(nstart)
    return first_valid <= last_valid and (
        (wanted <= first_valid) if (first_valid + last_valid) < count else (count < last_valid + wanted))


def arrangement(repr_, variants):
    """variants: list of list of extents. Returns size, align, inhabited, niche, offsets, tag, tags, untagged."""
    cases = [case_of(repr_, i, v) for i, v in enumerate(variants)]
    cases_align = max(1, largest(lambda c: c["align"], cases))

    def with_no_tag():
        pr = present(cases)
        only = pr[0] if pr else None
        return dict(size=round_up(largest(lambda c: c["size"], cases), cases_align), align=cases_align,
                    start=lambda c: 0, tag=(0, 0), tag_of=lambda c: None,
                    untagged=only["index"] if only else None, niche=only["niche"] if only else NO_NICHE)

    discriminants = [c["discriminant"] for c in cases if not has_no_values(c)]

    def tag_size():
        def first_field(c):
            for e in in_memory(c):
                if not takes_no_room(e):
                    return e
            return None
        room = smallest(lambda c: first_field(c)["align"] if first_field(c) else 32, 32, cases)
        narrowest = smallest(lambda s: s, 8, [s for s in (1, 2, 4) if fits_in(s, discriminants)])
        if room <= 16 and int_align(room) == room:
            return max(narrowest, min(room, 8))
        return narrowest

    def with_tag_in_front(size):
        align = max(int_align(size), cases_align)
        number = lambda d: d % (256 ** size)
        last_byte = largest(lambda c: fields_end(place_in_order(c["order"], size, c["extents"])), cases)
        lg = longest_gap(256 ** size, [number(d) for d in discriminants])
        return dict(size=round_up(max(size, last_byte), align), align=align, start=lambda c: size,
                    tag=(0, size), tag_of=lambda c: None if has_no_values(c) else number(c["discriminant"]),
                    untagged=None, niche=(0, size, lg[0], lg[1]))

    def with_tag_in_niche():
        host = last_best(lambda c: c["size"], cases)
        if host is None:
            return None
        gap = host["niche"]
        is_host = lambda c: c["index"] == host["index"]
        guests = [c["index"] for c in present(cases) if not is_host(c)]
        lowest = smallest(lambda n: n, len(cases), guests)
        isize_ = max(0, largest(lambda n: n, guests) + 1 - lowest)
        istart = lowest
        left = max(0, gap[3] - isize_)
        at_end = takes_the_end(gap, isize_)
        first_tag = gap[2] + (left if at_end else 0)
        size = round_up(host["size"], cases_align)

        def start(c):
            if is_host(c) or c["size"] <= gap[0]:
                return 0
            return round_up(gap[0] + gap[1], c["align"])
        if not (isize_ <= gap[3] and all(start(c) + c["size"] <= size for c in cases)):
            return None

        def tag_of(c):
            if istart <= c["index"] < istart + isize_ and not is_host(c):
                return (first_tag + c["index"] - lowest) % (256 ** gap[1])
            return None
        return dict(size=size, align=cases_align, start=start, tag=(gap[0], gap[1]), tag_of=tag_of,
                    untagged=host["index"], niche=(gap[0], gap[1], gap[2] + (0 if at_end else isize_), left))

    def best_plan():
        plain = with_tag_in_front(tag_size())
        if len(present(cases)) <= 1:
            return with_no_tag()
        other = with_tag_in_niche()
        if other is None:
            return plain
        better = other["size"] < plain["size"] or (
            other["size"] == plain["size"] and plain["niche"][3] < other["niche"][3])
        return other if better else plain

    if repr_["tag"] is not None:
        plan = with_tag_in_front(INT_BITS[repr_["tag"][0]] // 8)
    else:
        plan = best_plan()
    offsets = [[off for off, _ in place_in_order(c["order"], plan["start"](c), c["extents"])] for c in cases]
    return dict(size=plan["size"], align=plan["align"], inhabited=not all(has_no_values(c) for c in cases),
                niche=plan["niche"], offsets=offsets, tag=plan["tag"], tags=[plan["tag_of"](c) for c in cases],
                untagged=plan["untagged"])


def tags_differ(tags):
    seen = set()
    for t in tags:
        if t is not None:
            if t in seen:
                return False
            seen.add(t)
    return True

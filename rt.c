// Copyright 2026 Anthropic PBC
// SPDX-License-Identifier: Apache-2.0
//
// The runtime of a WebAssembly module that lower/mir2ll.py lowers: the start, the aborts, pages,
// and the few C functions that LLVM calls. It plays the part of the rt.c that
// rattle-macos has for macOS, with JavaScript in the place of an operating system. Nothing here is proved.
//
// It is compiled for wasm64, so an address has 64 bits here as in Rattle's layouts. build.sh lowers the
// module to a 32-bit memory at the end.

#include <stdint.h>

#define PAGE 4096ull
#define SEGMENT 0x200000ull
#define WASM_PAGE 65536ull
#define EXPORT(name) __attribute__((export_name(name), used))
#define IMPORT(name) __attribute__((import_module("rattle"), import_name(name)))

typedef uint64_t u64;

// ---- aborts

// The host throws, so neither function returns. If one does, the trap ends the call.
#ifdef LIBRARY
#ifndef PANIC_MODULE
#define PANIC_MODULE "rattle"
#endif
__attribute__((import_module(PANIC_MODULE), import_name("panic"))) void host_panic(uint32_t at, uint32_t size);

// A panic writes its message with system calls named `report` before it aborts. A longer one is cut.
static char message[4096];
static uint32_t message_size;
int64_t rattle_sys_report(int64_t at, int64_t size) {
    for (int64_t i = 0; i < size && message_size < sizeof message; i++) message[message_size++] = ((const char *)at)[i];
    return size;
}
__attribute__((noreturn, cold)) void rattle_rt_abort(int32_t kind) {
    static const char *const kinds[] = {"aborted",       "stack overflow", "heap overflow",
                                        "type overflow", "table overflow", "deadlock"};
    if (!message_size)
        for (const char *it = kinds[kind]; *it; it++) message[message_size++] = *it;
    while (message_size && message[message_size - 1] == '\n') message_size--;
    host_panic((uint32_t)(u64)message, message_size);
    __builtin_trap();
}
#else
IMPORT("abort") __attribute__((noreturn)) void host_abort(int32_t kind);
__attribute__((noreturn, cold)) void rattle_rt_abort(int32_t kind) {
    host_abort(kind);
    __builtin_trap();
}
#endif

// ---- pages

// The free blocks, in order of address. Each starts with the address of the next one and its own end.
struct block { struct block *next; u64 end; };

extern unsigned char __heap_base;
static struct block *free_blocks;
static u64 mapped_end;   // the end of the last mapping, where unmapped memory starts
static u64 touched_end;  // the highest end that a mapping ever had: memory above it is still zero

static u64 up(u64 value, u64 to) { return (value + to - 1) & -to; }

static void give_back(u64 start, u64 end) {
    if (start == end) return;
    struct block **at = &free_blocks;
    struct block *before = 0;
    while (*at && (u64)*at < start) before = *at, at = &before->next;
    struct block *after = *at;
    if (before && before->end == start) start = (u64)before;
    else before = 0;
    if (after && end == (u64)after) end = after->end, after = after->next;
    struct block *it = (struct block *)start;
    if (!before) *at = it;
    it->next = after;
    it->end = end;
    if (end == mapped_end) {
        // The last block: unmapped memory starts there again.
        for (at = &free_blocks; *at != it; at = &(*at)->next) {}
        *at = 0;
        mapped_end = start;
    }
}

// Zeroed memory, or null. The library's heap wants its segments of 2 MiB aligned to their size, and maps again if one
// isn't. Its large blocks are multiples of 512 KiB and need no alignment, which would leave gaps between them.
void *rattle_rt_mappages1(u64 size) {
    if (size == 0 || size > 1ull << 32) return 0;
    size = up(size, PAGE);
    u64 align = size % SEGMENT ? PAGE : SEGMENT;
    if (!mapped_end) mapped_end = touched_end = up((u64)&__heap_base, PAGE);
    for (struct block **at = &free_blocks; *at; at = &(*at)->next) {
        struct block *it = *at;
        u64 start = up((u64)it, align), first = (u64)it, end = it->end;
        if (start >= end || end - start < size) continue;
        *at = it->next;
        // Neither piece is the last block, or touches another free one.
        give_back(start + size, end);
        give_back(first, start);
        __builtin_memset((void *)start, 0, size);
        return (void *)start;
    }
    u64 start = up(mapped_end, align), end = start + size, now = (u64)__builtin_wasm_memory_size(0) * WASM_PAGE;
    if (end > now && __builtin_wasm_memory_grow(0, up(end - now, WASM_PAGE) / WASM_PAGE) == (__SIZE_TYPE__)-1) return 0;
    if (start < touched_end) __builtin_memset((void *)start, 0, (end < touched_end ? end : touched_end) - start);
    u64 gap = mapped_end;
    mapped_end = end;
    if (end > touched_end) touched_end = end;
    give_back(gap, start);
    return (void *)start;
}

void rattle_rt_unmappages2(void *p, u64 size) { give_back((u64)p, (u64)p + up(size, PAGE)); }

// MIR allows a remap to be refused for no reason, and then the library maps, copies and unmaps.
void *rattle_rt_remappages3(void *p, u64 old_size, u64 new_size) {
    (void)p, (void)old_size, (void)new_size;
    return 0;
}

// ---- waits. There is one thread, so nothing can end a wait: a lock that is held stays so.

void rattle_rt_wait2(uint32_t *p, uint32_t expected) {
    if (__atomic_load_n(p, __ATOMIC_SEQ_CST) == expected) rattle_rt_abort(5);
}
// Only time can end this one.
__attribute__((import_module("sys"), import_name("clock_gettime"))) int64_t host_clock(u64 clock, u64 to);
static u64 now(void) {
    u64 time[2] = {0, 0};
    host_clock(1, (u64)time);  // CLOCK_MONOTONIC
    return time[0] * 1000000000 + time[1];
}
void rattle_rt_wait3(uint32_t *p, uint32_t expected, u64 nanoseconds) {
    if (__atomic_load_n(p, __ATOMIC_SEQ_CST) != expected) return;
    u64 start = now();
    while (now() - start < nanoseconds) {}
}
void rattle_rt_wake1(uint32_t *p) { (void)p; }
void rattle_rt_wake2(uint32_t *p, uint32_t count) { (void)p, (void)count; }

// ---- what LLVM calls

u64 strlen(const char *text) {
    u64 size = 0;
    while (text[size]) size++;
    return size;
}

// Some builds of compiler-rt check their stack.
u64 __stack_chk_guard = 0x5bd1e995a3c59ac3;
__attribute__((noreturn)) void __stack_chk_fail(void) { __builtin_trap(); }

// Word by word, then the first byte that differs.
int memcmp(const void *a0, const void *b0, u64 size) {
    typedef u64 __attribute__((aligned(1), may_alias)) word;
    const unsigned char *a = a0, *b = b0;
    while (size >= 8) {
        u64 x = *(const word *)a, y = *(const word *)b;
        if (x != y) {
            x = __builtin_bswap64(x), y = __builtin_bswap64(y);
            return x < y ? -1 : 1;
        }
        a += 8, b += 8, size -= 8;
    }
    for (; size; a++, b++, size--)
        if (*a != *b) return *a < *b ? -1 : 1;
    return 0;
}
int bcmp(const void *a, const void *b, u64 size) { return memcmp(a, b, size); }

IMPORT("remainder") double host_remainder(double a, double b);
IMPORT("fused") double host_fused(double a, double b, double c);
IMPORT("fused_single") float host_fused_single(float a, float b, float c);
double fmod(double a, double b) { return host_remainder(a, b); }
float fmodf(float a, float b) { return (float)host_remainder(a, b); }
double fma(double a, double b, double c) { return host_fused(a, b, c); }
float fmaf(float a, float b, float c) { return host_fused_single(a, b, c); }

// To the nearest whole number, and half away from zero.
double round(double x) {
    double whole = __builtin_trunc(x);
    if (__builtin_fabs(x - whole) >= 0.5) whole += __builtin_copysign(1.0, x);
    return __builtin_copysign(whole, x);
}
float roundf(float x) {
    float whole = __builtin_truncf(x);
    if (__builtin_fabsf(x - whole) >= 0.5f) whole += __builtin_copysignf(1.0f, x);
    return __builtin_copysignf(whole, x);
}

// ---- the start

// ItemId::input_bounds (2001): the first argument, the first variable, the end of the strings, and the
// same three for the list of their addresses (compiler/backend/runtime/src/inputs.rt). The host fills it
// before `_start`; it is the shape that std::env reads. Without it there are no arguments: the list of
// each half is one null.
static u64 no_inputs[2];
static char no_strings[1];
u64 rattle_input_bounds[6] = {(u64)no_strings, (u64)no_strings, (u64)no_strings,
                              (u64)no_inputs,  (u64)(no_inputs + 1), (u64)(no_inputs + 2)};

#ifndef LIBRARY
extern uint8_t rattle_main(void);
EXPORT("_start") int32_t start(void) { return rattle_main(); }
EXPORT("rattle_map") void *map(u64 size) { return rattle_rt_mappages1(size); }
EXPORT("rattle_inputs_at") int32_t inputs_at(void) { return (int32_t)(u64)rattle_input_bounds; }
#endif

// A size or an address on its way to JavaScript. usize::MAX and small negative numbers arrive as they would from a
// 32-bit usize; anything else outside 32 bits would be another number there, so it traps.
uint32_t rattle_rt_narrow(u64 value) {
    if (value + 0x80000000u >= 0x180000000u) __builtin_trap();
    return (uint32_t)value;
}
uint32_t rattle_rt_narrow_address(void *at) { return rattle_rt_narrow((u64)at); }

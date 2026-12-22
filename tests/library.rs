//! What check.mjs calls.

use std::collections::BTreeMap;

#[global_allocator]
static HEAP: std::alloc::Heap = std::alloc::Heap;

unsafe extern "C" {
    fn ask(question: u32, wide: u64, sign: i16, flag: bool, scale: f64) -> i32;
}

pub struct Counter {
    seen: BTreeMap<u32, u64>,
    input: Vec<u32>,
}

#[unsafe(no_mangle)]
pub extern "C" fn counter_new() -> *mut Counter {
    Box::into_raw(Box::new(Counter { seen: BTreeMap::new(), input: Vec::new() }))
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn counter_input(it: *mut Counter, len: usize) -> *mut u32 {
    let it = unsafe { &mut *it };
    it.input.clear();
    it.input.resize(len, 0);
    it.input.as_mut_ptr()
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn counter_add(it: *mut Counter) -> usize {
    let it = unsafe { &mut *it };
    for &word in &it.input {
        *it.seen.entry(word).or_insert(0) += 1;
    }
    it.seen.len()
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn counter_of(it: *const Counter, word: u32) -> u64 {
    unsafe { &*it }.seen.get(&word).copied().unwrap_or(0)
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn counter_free(it: *mut Counter) {
    drop(unsafe { Box::from_raw(it) });
}

#[unsafe(no_mangle)]
pub extern "C" fn widths(a: u8, b: i8, c: u16, d: i16, e: i64, f: f32, g: bool) -> i64 {
    a as i64 + b as i64 * 1000 + c as i64 + d as i64 * 1000 + e + f as i64 + g as i64
}

#[unsafe(no_mangle)]
pub extern "C" fn negative(by: i16) -> i16 {
    by.wrapping_sub(1)
}

#[unsafe(no_mangle)]
pub extern "C" fn largest() -> u64 {
    u64::MAX
}

#[unsafe(no_mangle)]
pub extern "C" fn not(flag: bool) -> bool {
    !flag
}

#[unsafe(no_mangle)]
pub extern "C" fn asks(question: u32) -> i32 {
    unsafe { ask(question, 1 << 40, -2, true, 0.5) }
}

#[unsafe(no_mangle)]
pub extern "C" fn pick(index: usize) -> u32 {
    let values = [1, 2, 3];
    values[index]
}

#[unsafe(no_mangle)]
pub extern "C" fn deep(levels: u64) -> u64 {
    let here = std::hint::black_box([levels; 64]);
    if levels == 0 { 0 } else { deep(levels - 1) + here[levels as usize % 64] }
}

#[unsafe(no_mangle)]
pub extern "C" fn shifted(by: u32) -> usize {
    1usize.wrapping_shl(by)
}

#[unsafe(no_mangle)]
pub extern "C" fn no_place() -> usize {
    usize::MAX
}

//! A signature that has no meaning in JavaScript yet, so the build has to fail.

#[global_allocator]
static HEAP: std::alloc::Heap = std::alloc::Heap;

#[repr(C)]
pub struct Pair {
    a: u32,
    b: u32,
}

#[unsafe(no_mangle)]
pub extern "C" fn pair(a: u32) -> Pair {
    Pair { a, b: a }
}

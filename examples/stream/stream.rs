//! The crate for Rattle, which wants a library to name its allocator.
pub mod flow;

#[global_allocator]
static HEAP: std::alloc::Heap = std::alloc::Heap;

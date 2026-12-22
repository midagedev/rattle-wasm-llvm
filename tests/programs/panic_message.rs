//! Ends in a panic.
use std::hint::black_box;

fn main() {
    let n = black_box(41);
    println!("before");
    panic!("the answer is not {n}");
}

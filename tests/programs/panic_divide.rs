//! Ends in a panic.
use std::hint::black_box;

fn main() {
    println!("{}", 7 / black_box(0));
}

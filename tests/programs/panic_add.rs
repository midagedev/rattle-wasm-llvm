//! Ends in a panic.
use std::hint::black_box;

fn main() {
    println!("{}", black_box(255u8) + black_box(1));
}

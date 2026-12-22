//! Ends in a panic.
use std::hint::black_box;

fn main() {
    let values = vec![1, 2, 3];
    println!("{}", values[black_box(3)]);
}

//! Ends in a panic.
use std::hint::black_box;

fn main() {
    let none: Option<u32> = black_box(None);
    println!("{}", none.unwrap());
}

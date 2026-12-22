//! Enums and how they are laid out: niches, nesting, explicit numbers; and structs by value.
use std::hint::black_box;
use std::mem::size_of;

#[derive(Clone, Copy, Debug, PartialEq)]
enum Shape {
    Empty,
    Circle(u8),
    Box { width: u32, height: u64 },
    Named(&'static str),
}

#[derive(Clone, Copy, Debug, PartialEq)]
#[repr(i16)]
enum Number {
    Low = -300,
    Mid = 7,
    High = 30000,
}

#[derive(Clone, Copy, Debug)]
struct Small(u8, u16);

#[derive(Clone, Copy, Debug)]
struct Large {
    head: Small,
    body: [u64; 5],
    tail: Option<Option<bool>>,
}

#[inline(never)]
fn grow(mut it: Large, by: u64) -> Large {
    it.head.1 += 1;
    it.body[3] += by;
    it.tail = match it.tail {
        None => Some(None),
        Some(None) => Some(Some(true)),
        Some(Some(_)) => None,
    };
    it
}

#[inline(never)]
fn area(shape: Shape) -> u64 {
    match shape {
        Shape::Empty => 0,
        Shape::Circle(radius @ 0..=9) => radius as u64,
        Shape::Circle(radius) => radius as u64 * 1000,
        Shape::Box { width, height } if width > 5 => width as u64 * height,
        Shape::Box { height, .. } => height,
        Shape::Named(name) => name.len() as u64,
    }
}

fn main() {
    let shapes = [
        Shape::Empty,
        Shape::Circle(4),
        Shape::Circle(200),
        Shape::Box { width: 6, height: 1 << 40 },
        Shape::Box { width: 5, height: 11 },
        Shape::Named("square"),
    ];
    for shape in shapes {
        println!("{:?} {} {}", shape, area(black_box(shape)), shape == Shape::Circle(4));
    }
    for number in [Number::Low, Number::Mid, Number::High] {
        println!("{:?} {}", number, black_box(number) as i16);
    }
    println!("{} {}", size_of::<Option<&u8>>(), size_of::<Option<Box<u8>>>());
    println!("{} {} {}", size_of::<Option<char>>(), size_of::<Option<bool>>(), size_of::<Option<Option<bool>>>());
    let mut large = Large { head: Small(1, 2), body: [1, 2, 3, 4, 5], tail: None };
    for by in 0..5 {
        large = grow(black_box(large), by);
        println!("{:?}", large);
    }
    let nothing: Result<(), u8> = black_box(Err(3));
    println!("{:?} {:?}", nothing, black_box(Some(())));
}

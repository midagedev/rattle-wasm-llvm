//! Closures by reference, by value and boxed; function pointers; dyn methods, supertraits and constants.
use std::hint::black_box;

trait Animal {
    fn name(&self) -> String;
    fn legs(&self) -> u32 {
        4
    }
}

trait Pet: Animal {
    fn call(&mut self) -> String;
}

struct Dog {
    calls: u32,
}

struct Bird<T> {
    song: T,
}

impl Animal for Dog {
    fn name(&self) -> String {
        String::from("dog")
    }
}

impl Pet for Dog {
    fn call(&mut self) -> String {
        self.calls += 1;
        format!("wuff {}", self.calls)
    }
}

impl<T: std::fmt::Debug> Animal for Bird<T> {
    fn name(&self) -> String {
        format!("bird with {:?}", self.song)
    }

    fn legs(&self) -> u32 {
        2
    }
}

impl<T: std::fmt::Debug> Pet for Bird<T> {
    fn call(&mut self) -> String {
        format!("{:?}!", self.song)
    }
}

impl<T> Drop for Bird<T> {
    fn drop(&mut self) {
        println!("a bird flies away");
    }
}

fn apply(times: u32, act: &mut dyn FnMut(u32) -> u32) -> u32 {
    let mut last = 0;
    for i in 0..times {
        last = act(i);
    }
    last
}

fn adder(by: u32) -> Box<dyn Fn(u32) -> u32> {
    Box::new(move |n| n + by)
}

fn double(n: u32) -> u32 {
    n * 2
}

fn main() {
    let mut sum = 0;
    println!("{}", apply(black_box(5), &mut |n| {
        sum += n;
        sum
    }));
    println!("{sum}");
    let text = String::from("kept");
    let take = move || text.len();
    println!("{}", take());
    let steps = [adder(1), adder(10), Box::new(double)];
    println!("{}", steps.iter().fold(3, |n, step| step(n)));
    let by_pointer: fn(u32) -> u32 = black_box(double);
    println!("{}", by_pointer(21));
    let mut pets: Vec<Box<dyn Pet>> = vec![
        Box::new(Dog { calls: 0 }),
        Box::new(Bird { song: 7u8 }),
        Box::new(Bird { song: "la" }),
    ];
    for _ in 0..2 {
        for pet in pets.iter_mut() {
            println!("{} {} {}", pet.name(), pet.legs(), pet.call());
        }
    }
    pets.remove(1);
    println!("{}", pets.len());
}

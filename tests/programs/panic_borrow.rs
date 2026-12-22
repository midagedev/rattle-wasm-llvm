//! Ends in a panic.

fn main() {
    let cell = std::cell::RefCell::new(1);
    let _held = cell.borrow_mut();
    println!("{}", cell.borrow());
}

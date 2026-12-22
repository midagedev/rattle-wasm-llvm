//! Floats by their bits, and their casts.
use std::hint::black_box;

fn main() {
    let values = [0.0f64, -0.0, 1.0, -1.5, 0.1, 1e300, -1e-300, 5e-324, 4294967295.5, 1e19, f64::INFINITY, f64::NAN];
    for a in values {
        let a = black_box(a);
        for b in values {
            let b = black_box(b);
            for value in [a + b, a - b, a * b, a / b] {
                // The bits of a NaN that arithmetic makes are free.
                println!("{:x}", if value.is_nan() { 0 } else { value.to_bits() });
            }
            println!("{} {} {} {}", a < b, a <= b, a == b, a != b);
        }
        println!("{} {} {} {}", a as i8, a as u16, a as i32, a as u32);
        println!("{} {} {} {}", a as i64, a as u64, a.is_nan(), a.abs().to_bits());
        let single = a as f32;
        println!("{:x}", if single.is_nan() { 0 } else { single.to_bits() });
        println!("{} {}", single as u8, single as i64);
        if a >= 0.0 {
            println!("{:x}", a.sqrt().to_bits());
        }
    }
    for n in [0i64, 1, -1, i64::MAX, i64::MIN, 0x20_0000_0000_0001] {
        let n = black_box(n);
        println!("{:x} {:x}", (n as f64).to_bits(), (n as f32).to_bits());
        println!("{:x} {:x}", (n as u64 as f64).to_bits(), (n as u64 as f32).to_bits());
    }
}

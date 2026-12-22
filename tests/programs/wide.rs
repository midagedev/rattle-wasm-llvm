//! 128-bit integers.
use std::hint::black_box;

fn main() {
    let top = 1u128 << 127;
    for a in [0u128, 1, 7, u64::MAX as u128, 1 << 64, top, u128::MAX, 0x0123_4567_89ab_cdef_0011_2233_4455_6677] {
        for b in [0u128, 1, 3, 10, u64::MAX as u128, top, u128::MAX] {
            let (a, b) = (black_box(a), black_box(b));
            println!("{} {} {}", a.wrapping_add(b), a.wrapping_sub(b), a.wrapping_mul(b));
            println!("{:?} {:?} {:?}", a.checked_add(b), a.checked_sub(b), a.checked_mul(b));
            if b != 0 {
                println!("{} {}", a / b, a % b);
                println!("{} {}", (a as i128).wrapping_div(b as i128), (a as i128).wrapping_rem(b as i128));
            }
            println!("{} {} {}", a < b, (a as i128) < (b as i128), a == b);
            println!("{} {}", a.wrapping_shl(b as u32), (a as i128).wrapping_shr(b as u32));
        }
        println!("{} {} {}", a.leading_zeros(), a.trailing_zeros(), a.count_ones());
        println!("{:x} {} {}", a, a as u64, a as i8);
    }
}

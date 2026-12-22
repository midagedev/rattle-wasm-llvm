//! Every width: wrapping, checked, saturating and overflowing arithmetic, shifts, casts and bits.
use std::hint::black_box;

macro_rules! width {
    ($type:ident, $($value:expr),*) => {{
        let values = [$(black_box($value as $type)),*];
        println!("{}", stringify!($type));
        for a in values {
            for b in values {
                println!("{} {} {}", a.wrapping_add(b), a.wrapping_sub(b), a.wrapping_mul(b));
                println!("{:?} {:?} {:?}", a.checked_add(b), a.checked_sub(b), a.checked_mul(b));
                println!("{} {}", a.saturating_add(b), a.saturating_sub(b));
                println!("{:?} {:?}", a.overflowing_add(b), a.overflowing_mul(b));
                if b != 0 {
                    println!("{} {}", a.wrapping_div(b), a.wrapping_rem(b));
                }
                println!("{} {} {} {}", a & b, a | b, a ^ b, a < b);
            }
            for by in [0u32, 1, 7, 8, 31, 63, 200] {
                println!("{} {} {}", a.wrapping_shl(by), a.wrapping_shr(by), a.rotate_left(by % 8));
            }
            println!("{} {} {}", a.leading_zeros(), a.trailing_zeros(), a.count_ones());
            println!("{} {} {} {}", a as u8, a as i16, a as u32, a as i64);
            println!("{} {} {}", a as u64, a as i128, a as f64);
        }
    }};
}

fn main() {
    width!(u8, 0, 1, 2, 127, 128, 255);
    width!(i8, 0, 1, -1, 5, 127, -128);
    width!(u16, 0, 1, 255, 256, 32768, 65535);
    width!(i16, 0, 1, -1, 300, 32767, -32768);
    width!(u32, 0, 1, 65536, 0x8000_0000u32, 0xffff_ffffu32);
    width!(i32, 0, 1, -1, 70000, 0x7fff_ffff, -0x8000_0000i64);
    width!(u64, 0, 1, 0x1_0000_0000u64, 0x8000_0000_0000_0000u64, 0xffff_ffff_ffff_ffffu64);
    width!(i64, 0, 1, -1, 0x7fff_ffff_ffff_ffffi64, -0x7fff_ffff_ffff_ffffi64);
    width!(usize, 0, 3, 0xffff_ffffu64, 0xffff_ffff_ffff_ffffu64);
    width!(isize, 0, -3, 0x1_0000_0000i64);
}

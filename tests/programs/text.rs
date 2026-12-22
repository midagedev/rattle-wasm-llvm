//! Slices, strings and characters.
use std::hint::black_box;

fn main() {
    let numbers: Vec<u32> = (0..20).map(|n| n * 37 % 23).collect();
    println!("{:?}", &numbers[3..9]);
    let (left, right) = numbers.split_at(7);
    println!("{} {}", left.len(), right[0]);
    println!("{:?} {:?}", numbers.first(), numbers.get(black_box(20)));
    let mut sorted = numbers.clone();
    sorted.sort();
    println!("{:?} {:?}", sorted, sorted.binary_search(&5));
    println!("{:?}", numbers.iter().rev().step_by(3).collect::<Vec<_>>());
    println!("{:?}", numbers.windows(2).filter(|two| two[0] < two[1]).count());
    println!("{:?}", numbers.chunks(6).map(|some| some.iter().sum::<u32>()).collect::<Vec<_>>());
    let mut bytes = [1u8, 2, 3, 4, 5, 6, 7, 8, 9];
    bytes.copy_within(0..6, 2);
    println!("{:?}", bytes);
    println!("{:?} {}", b"abc".cmp(b"abd"), [1u8, 2][..] < [1u8, 2, 0][..]);

    let text = black_box("na\u{ef}ve \u{d55c}\u{ae00} \u{1f600} end");
    println!("{} {}", text.len(), text.chars().count());
    for (at, ch) in text.char_indices() {
        println!("{at} {ch} {}", ch.len_utf8());
    }
    println!("{:?} {:?}", text.find("end"), text.find('q'));
    println!("{:?}", text.split(' ').collect::<Vec<_>>());
    println!("{:?}", std::str::from_utf8(&[0x61, 0xff, 0x62]).is_err());
    println!("{} {}", "  trim ".trim(), "a-b-c".replace("-", "+"));
    println!("{:?} {:?}", "42".parse::<u8>(), "300".parse::<u8>().is_err());
    println!("[{:>6}] [{:<6}] [{:^6}] [{:06}] [{:#x}]", "ab", "cd", "ef", 42, 255);
}

//! The heap: growth, freeing, large blocks, and their use again.
use std::collections::BTreeMap;
use std::rc::Rc;

fn main() {
    let mut seed = 7u32;
    let mut next = move || {
        seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
        seed >> 8
    };
    let mut blocks: Vec<Vec<u32>> = Vec::new();
    let mut sum = 0u64;
    for round in 0..600u32 {
        let size = next() as usize % if round % 50 == 0 { 40000 } else { 300 };
        blocks.push((0..size as u32).map(|n| n ^ round).collect());
        if blocks.len() > 40 {
            let gone = blocks.swap_remove(next() as usize % 40);
            sum = sum.wrapping_add(gone.iter().map(|&n| n as u64).sum::<u64>());
        }
    }
    println!("{sum} {}", blocks.iter().map(Vec::len).sum::<usize>());

    let mut long = String::new();
    for n in 0..3000 {
        long.push_str(&n.to_string());
    }
    println!("{} {}", long.len(), &long[5000..5020]);
    long.truncate(3);
    long.shrink_to_fit();
    println!("{long}");

    let mut map = BTreeMap::new();
    for n in 0..500u32 {
        map.insert(n * 7919 % 1009, n);
    }
    for n in 0..400 {
        map.remove(&n);
    }
    println!("{} {:?}", map.len(), map.iter().next());

    let shared = Rc::new(vec![1, 2, 3]);
    let weak = Rc::downgrade(&shared);
    let more = [Rc::clone(&shared), shared];
    println!("{} {}", Rc::strong_count(&more[0]), weak.upgrade().is_some());
    drop(more);
    println!("{}", weak.upgrade().is_none());
}

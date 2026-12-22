//! Counts the words of a text. The page writes the text into `input` and reads the answer from `output`.

use std::collections::BTreeMap;

#[global_allocator]
static HEAP: std::alloc::Heap = std::alloc::Heap;

pub struct Words {
    text: Vec<u8>,
    answer: String,
}

#[unsafe(no_mangle)]
pub extern "C" fn words_new() -> *mut Words {
    Box::into_raw(Box::new(Words { text: Vec::new(), answer: String::new() }))
}

/// Room for a text of `len` bytes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn words_input(it: *mut Words, len: usize) -> *mut u8 {
    let it = unsafe { &mut *it };
    it.text.clear();
    it.text.resize(len, 0);
    it.text.as_mut_ptr()
}

/// Counts, and gives the length of the answer: a line for each word, the most frequent first.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn words_count(it: *mut Words) -> usize {
    let it = unsafe { &mut *it };
    let text = String::from_utf8_lossy(&it.text);
    let mut seen: BTreeMap<String, u32> = BTreeMap::new();
    for word in text.split(|c: char| !c.is_alphanumeric()).filter(|word| !word.is_empty()) {
        *seen.entry(word.to_lowercase()).or_insert(0) += 1;
    }
    let mut all: Vec<(String, u32)> = seen.into_iter().collect();
    all.sort_by(|a, b| b.1.cmp(&a.1));
    it.answer.clear();
    for (word, count) in &all {
        it.answer.push_str(&format!("{count} {word}\n"));
    }
    it.answer.len()
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn words_output(it: *const Words) -> *const u8 {
    unsafe { (*it).answer.as_ptr() }
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn words_free(it: *mut Words) {
    drop(unsafe { Box::from_raw(it) });
}

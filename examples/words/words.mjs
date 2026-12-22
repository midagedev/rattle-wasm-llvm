// node words.mjs WORDS.wasm TEXT...: how often each word is in the text. `count` works in a browser as it is.
import { load } from '../../module.mjs';

export async function count(source, text) {
  const { exports: it, memory } = await load(source);
  const words = it.words_new();
  const bytes = new TextEncoder().encode(text);
  const input = it.words_input(words, bytes.length);
  new Uint8Array(memory.buffer, input, bytes.length).set(bytes);
  const size = it.words_count(words);
  const answer = new TextDecoder().decode(new Uint8Array(memory.buffer, it.words_output(words), size));
  it.words_free(words);
  return answer;
}

if (typeof process !== 'undefined' && import.meta.url.endsWith('/words.mjs') && process.argv[1]?.endsWith('words.mjs')) {
  const { readFile } = await import('node:fs/promises');
  process.stdout.write(await count(await readFile(process.argv[2]), process.argv.slice(3).join(' ')));
}

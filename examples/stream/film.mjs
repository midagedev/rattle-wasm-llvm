// node film.mjs STREAM.wasm OUT: the frames of the picture in the README as OUT/0001.ppm and so on, 20 a second, and OUT/card.ppm.
// Then, with each frame as a PNG of 1000 by 450: img2webp -loop 0 -lossy -q 70 -m 4 -d 50 OUT/*.png -o stream.webp, for the
// branch `media`.
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { Stream, stones } from './stream.mjs';

const [file, out] = process.argv.slice(2);
mkdirSync(out, { recursive: true });
const save = (name, { width, height }, picture) => {
  const rgb = Buffer.alloc(width * height * 3);
  for (let at = 0; at < width * height; at++) for (let part = 0; part < 3; part++) rgb[at * 3 + part] = picture[at * 4 + part];
  writeFileSync(`${out}/${name}.ppm`, Buffer.concat([Buffer.from(`P6 ${width} ${height} 255\n`), rgb]));
};
const film = await Stream.open(readFileSync(file), 400, 180);
stones(film);
film.steps(5000);
for (let frame = 1; frame <= 200; frame++) {
  // Somebody draws a wall into the water, and takes it away later.
  if (frame > 50 && frame <= 70) film.put(215 + Math.round((frame - 50) * 0.8), 60 + (frame - 50) * 2, 3);
  if (frame > 140 && frame <= 160) film.put(215 + Math.round((frame - 140) * 0.8), 60 + (frame - 140) * 2, 6, false);
  film.steps(14);
  save(String(frame).padStart(4, '0'), film, film.draw());
}
const card = await Stream.open(readFileSync(file), 400, 200);
stones(card);
card.steps(5400);
save('card', card, card.draw());

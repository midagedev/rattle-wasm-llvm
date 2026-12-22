import { Stream, stones } from './stream.mjs';

const $ = (id) => document.getElementById(id);
const canvas = $('water');
const narrow = innerWidth < 640;
const [width, height] = narrow ? [240, 200] : [400, 180];
Object.assign(canvas, { width, height });
const paint = canvas.getContext('2d', { alpha: false });
const query = new URLSearchParams(location.search);
$('compiler').value = query.get('compiler') === 'rustc' ? 'rustc' : 'rattle';

let stream;
async function start(withStones = true) {
  const file = new URL(`stream-${$('compiler').value}.wasm`, import.meta.url);
  // A module of its own each time, so that nothing of the last one stays.
  const fresh = await Stream.open(fetch(file), width, height);
  if (withStones) stones(fresh);
  fresh.steps(query.has('at') ? Number(query.get('at')) : 600);
  stream = fresh;
}
$('again').onclick = () => start();
$('clear').onclick = () => start(false);
$('compiler').onchange = () => start();

let down = null;
function put(event) {
  const box = canvas.getBoundingClientRect();
  const x = Math.round(((event.clientX - box.left) / box.width) * width);
  const y = Math.round(((event.clientY - box.top) / box.height) * height);
  if (down && Math.hypot(x - down[0], y - down[1]) < 3) return;
  down = [x, y];
  stream?.put(x, y, $('away').checked ? 12 : 6, !$('away').checked);
}
canvas.onpointerdown = (event) => { canvas.setPointerCapture(event.pointerId); put(event); };
canvas.onpointermove = (event) => { if (down) put(event); };
canvas.onpointerup = canvas.onpointercancel = () => { down = null; };

// As many steps for a frame as fit into 9 ms, but not more than 10, which is fast enough to look at.
let count = 4, cost = 0;
function frame() {
  if (stream) {
    const start = performance.now();
    stream.steps(count);
    const one = (performance.now() - start) / count;
    cost = cost ? cost * 0.95 + one * 0.05 : one;
    count = Math.max(1, Math.min(10, Math.floor(9 / cost)));
    paint.putImageData(new ImageData(stream.draw(), width, height), 0, 0);
    $('speed').value = `${cost.toFixed(2)} ms for a step of ${(width * height).toLocaleString('en')} cells`;
  }
  requestAnimationFrame(frame);
}
await start();
if (!matchMedia('(prefers-reduced-motion: reduce)').matches) frame();
else paint.putImageData(new ImageData(stream.draw(), width, height), 0, 0);

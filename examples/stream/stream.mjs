// The module's functions as a class. In a browser and in Node.
import { load } from '../../module.mjs';

export class Stream {
  static async open(source, width, height) {
    const { exports, memory } = await load(source);
    return new Stream(exports, memory, width, height);
  }
  constructor(module, memory, width, height) {
    Object.assign(this, { module, memory, width, height, at: module.flow_new(width, height) });
  }
  steps(count) { this.module.flow_steps(this.at, count); }
  put(x, y, radius, stone = true) { this.module.flow_put(this.at, x, y, radius, stone); }
  /** The picture, as a view of the module's memory: use it before the next call. */
  draw() {
    const pixels = this.module.flow_draw(this.at);
    return new Uint8ClampedArray(this.memory.buffer, pixels, this.width * this.height * 4);
  }
}

/** A few stones to begin with. */
export function stones(stream) {
  const { width: w, height: h } = stream;
  for (const [x, y, r] of [[0.16, 0.5, 0.085], [0.36, 0.26, 0.06], [0.42, 0.74, 0.07], [0.64, 0.45, 0.05]]) {
    stream.put(Math.round(w * x), Math.round(h * y), Math.round(h * r));
  }
}

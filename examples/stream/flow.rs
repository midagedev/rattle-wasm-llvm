//! A stream around stones: a lattice Boltzmann simulation (D2Q9) and its picture.
//!
//! Each cell has nine numbers, the share of the water that moves in each direction. A step lets them move to the next cell,
//! then brings them closer to their balance there.

const DIRECTIONS: usize = 9;
const DX: [isize; DIRECTIONS] = [0, 1, 0, -1, 0, 1, -1, -1, 1];
const DY: [isize; DIRECTIONS] = [0, 0, 1, 0, -1, 1, 1, -1, -1];
const BACK: [usize; DIRECTIONS] = [0, 3, 4, 1, 2, 7, 8, 5, 6];
const WEIGHT: [f32; DIRECTIONS] =
    [4.0 / 9.0, 1.0 / 9.0, 1.0 / 9.0, 1.0 / 9.0, 1.0 / 9.0, 1.0 / 36.0, 1.0 / 36.0, 1.0 / 36.0, 1.0 / 36.0];
/// The stream's speed, in cells for a step.
const SPEED: f32 = 0.11;
/// How fast a cell gets to its balance. Near 2 the water is thin and swirls.
const RATE: f32 = 1.88;

pub struct Flow {
    width: usize,
    height: usize,
    now: Vec<f32>,
    next: Vec<f32>,
    /// The speed in both directions, for the picture.
    across: Vec<f32>,
    down: Vec<f32>,
    stone: Vec<bool>,
    pixels: Vec<u8>,
}

fn balance(density: f32, x: f32, y: f32) -> [f32; DIRECTIONS] {
    let still = 1.0 - 1.5 * (x * x + y * y);
    let mut all = [0.0; DIRECTIONS];
    for (at, it) in all.iter_mut().enumerate() {
        let along = 3.0 * (DX[at] as f32 * x + DY[at] as f32 * y);
        *it = WEIGHT[at] * density * (still + along + 0.5 * along * along);
    }
    all
}

impl Flow {
    fn new(width: usize, height: usize) -> Flow {
        let size = width * height;
        let mut now = Vec::with_capacity(size * DIRECTIONS);
        for at in 0..size {
            // A little uneven, or both sides of a round stone stay the same for long.
            let lean = if at / width * 7 / height % 2 == 0 { 0.004 } else { -0.004 };
            now.extend_from_slice(&balance(1.0, SPEED, lean));
        }
        Flow {
            width,
            height,
            next: now.clone(),
            now,
            across: vec![SPEED; size],
            down: vec![0.0; size],
            stone: vec![false; size],
            pixels: vec![255; size * 4],
        }
    }

    fn step(&mut self) {
        let (width, height) = (self.width, self.height);
        for y in 0..height {
            for x in 0..width {
                let at = y * width + x;
                if self.stone[at] {
                    self.across[at] = 0.0;
                    self.down[at] = 0.0;
                    continue;
                }
                let cell = if x == 0 {
                    // Where the stream comes in.
                    balance(1.0, SPEED, 0.0)
                } else {
                    // Where it leaves, a cell is as the one before it.
                    let at = if x == width - 1 { at - 1 } else { at };
                    let mut come = [0.0; DIRECTIONS];
                    for (way, it) in come.iter_mut().enumerate() {
                        let from_x = (at % width) as isize - DX[way];
                        // The banks are joined: what leaves below comes in above.
                        let from_y = (y as isize - DY[way] + height as isize) as usize % height;
                        let from = from_y * width + from_x as usize;
                        // A stone sends back what came to it.
                        *it = if self.stone[from] { self.now[at * DIRECTIONS + BACK[way]] } else { self.now[from * DIRECTIONS + way] };
                    }
                    let density: f32 = come.iter().sum();
                    let across = (come[1] + come[5] + come[8] - come[3] - come[6] - come[7]) / density;
                    let down = (come[2] + come[5] + come[6] - come[4] - come[7] - come[8]) / density;
                    self.across[at] = across;
                    self.down[at] = down;
                    let goal = balance(density, across, down);
                    if density > 0.3 && density < 3.0 && across * across + down * down < 0.16 {
                        for (it, goal) in come.iter_mut().zip(&goal) {
                            *it += RATE * (goal - *it);
                        }
                        come
                    } else {
                        // Too fast for this method, as between stones that nearly touch.
                        balance(1.0, SPEED, 0.0)
                    }
                };
                self.next[at * DIRECTIONS..(at + 1) * DIRECTIONS].copy_from_slice(&cell);
            }
        }
        std::mem::swap(&mut self.now, &mut self.next);
    }

    /// Puts a round stone at a place, or takes away what is there.
    fn put(&mut self, x: i32, y: i32, radius: i32, stone: bool) {
        for row in (y - radius).max(0)..(y + radius + 1).min(self.height as i32) {
            // The first and the last columns stay free, for the water to come and go.
            for col in (x - radius).max(3)..(x + radius + 1).min(self.width as i32 - 3) {
                if (col - x) * (col - x) + (row - y) * (row - y) > radius * radius {
                    continue;
                }
                let at = row as usize * self.width + col as usize;
                if self.stone[at] && !stone {
                    self.now[at * DIRECTIONS..(at + 1) * DIRECTIONS].copy_from_slice(&balance(1.0, 0.0, 0.0));
                }
                self.stone[at] = stone;
            }
        }
    }

    /// The water's swirl: teal one way, amber the other.
    fn draw(&mut self) {
        let width = self.width;
        for y in 0..self.height {
            let above = (y + self.height - 1) % self.height * width;
            let below = (y + 1) % self.height * width;
            for col in 0..width {
                // The last columns only let the water out, so they look as the one before them.
                let x = col.min(width - 4);
                let at = y * width + x;
                let color = if self.stone[at] {
                    [214.0, 220.0, 216.0]
                } else {
                    let (left, right) = (x.max(1) - 1, (x + 1).min(width - 1));
                    let turn = self.down[y * width + right] - self.down[y * width + left] - self.across[below + x] + self.across[above + x];
                    let much = (turn.abs() * 13.0).min(1.0);
                    let much = much * (2.0 - much);
                    let fast = (self.across[at] / SPEED - 1.0).max(-1.0).min(1.0) * 7.0;
                    let goal = if turn < 0.0 { [92.0, 214.0, 204.0] } else { [244.0, 166.0, 84.0] };
                    let deep = [11.0 + fast * 0.4, 22.0 + fast, 31.0 + fast * 1.2];
                    [deep[0] + (goal[0] - deep[0]) * much, deep[1] + (goal[1] - deep[1]) * much, deep[2] + (goal[2] - deep[2]) * much]
                };
                for part in 0..3 {
                    self.pixels[(y * width + col) * 4 + part] = color[part] as u8;
                }
            }
        }
    }
}

#[unsafe(no_mangle)]
pub extern "C" fn flow_new(width: usize, height: usize) -> *mut Flow {
    Box::into_raw(Box::new(Flow::new(width.max(8), height.max(8))))
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn flow_steps(it: *mut Flow, count: u32) {
    let it = unsafe { &mut *it };
    for _ in 0..count {
        it.step();
    }
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn flow_put(it: *mut Flow, x: i32, y: i32, radius: i32, stone: bool) {
    unsafe { &mut *it }.put(x, y, radius, stone);
}

/// Draws, and gives the address of the picture: red, green, blue and 255 for each cell.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn flow_draw(it: *mut Flow) -> *const u8 {
    let it = unsafe { &mut *it };
    it.draw();
    it.pixels.as_ptr()
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn flow_free(it: *mut Flow) {
    drop(unsafe { Box::from_raw(it) });
}

//! Native Rust implementation of the experimental motion CAPTCHA in the PoC.
//! The default is the original moving texture mode. The two ribbon modes retain
//! their per-frame and cumulative glyph-local coverage checks.
use fontdue::{Font, FontSettings};
use image::{imageops, GrayImage};
use rand::{rngs::OsRng, seq::SliceRandom, Rng};
use std::{collections::HashMap, error::Error, f32::consts::TAU, sync::OnceLock};

pub const CHARACTERS: &[u8] = b"PRVALMNTXY345";
pub const LENGTH: usize = 6;
pub const CHALLENGE_TTL: u64 = 11; // Seconds
const _: () = assert!(CHALLENGE_TTL >= 1 && CHALLENGE_TTL <= 86_400);

pub const WIDTH: usize = 320;
pub const HEIGHT: usize = 105;
const SCALE: usize = 2;
const W: usize = WIDTH * SCALE;
const H: usize = HEIGHT * SCALE;
const FRAMES: usize = 24;
const MAX_LAYOUT_ATTEMPTS: usize = 32;
const PALETTE_COLORS: usize = 96;
// Fraction of the distance from each ink tone to its corresponding background tone.
const MOTION_INK_BLEND: f64 = 0.45;

type Color = [u8; 3];
type GenResult<T> = Result<T, Box<dyn Error + Send + Sync>>;

#[derive(Clone, Copy, Debug, Default)]
pub enum Difficulty {
    #[default]
    Motion,
    Balanced,
    Advanced,
}
impl Difficulty {
    pub fn parse(name: &str) -> GenResult<Self> {
        match name {
            "motion" => Ok(Self::Motion),
            "balanced" => Ok(Self::Balanced),
            "advanced" => Ok(Self::Advanced),
            _ => Err(format!("Unknown CAPTCHA difficulty: {name}").into()),
        }
    }
}

#[derive(Clone, Copy)]
struct Profile {
    min: f32,
    max: f32,
    min_mean: f32,
    max_mean: f32,
    temporal: f32,
    band: (f32, f32),
    rotation: f32,
    shear: f32,
    jitter: f32,
    motion_x: f32,
    motion_y: f32,
    frame_ms: u16,
}

const BALANCED: Profile = Profile {
    min: 0.12,
    max: 0.73,
    min_mean: 0.25,
    max_mean: 0.58,
    temporal: 0.96,
    band: (9.5, 13.0),
    rotation: 9.0,
    shear: 0.07,
    jitter: 2.0,
    motion_x: 1.5,
    motion_y: 3.0,
    frame_ms: 110,
};
const ADVANCED: Profile = Profile {
    min: 0.20,
    max: 0.78,
    min_mean: 0.34,
    max_mean: 0.65,
    temporal: 0.96,
    band: (12.5, 15.0),
    rotation: 10.0,
    shear: 0.12,
    jitter: 3.0,
    motion_x: 1.5,
    motion_y: 3.0,
    frame_ms: 100,
};

#[derive(Clone, Copy)]
struct Palette {
    background: Color,
    ink: [Color; 3],
    foreground: [Color; 2],
    edge: Color,
    highlight: Color,
}
const PALETTES: [Palette; 3] = [
    Palette {
        background: [237, 242, 239],
        ink: [[28, 47, 48], [36, 46, 62], [27, 46, 61]],
        foreground: [[160, 185, 177], [184, 196, 187]],
        edge: [96, 120, 115],
        highlight: [222, 233, 226],
    },
    Palette {
        background: [236, 241, 247],
        ink: [[26, 39, 62], [34, 49, 73], [29, 43, 57]],
        foreground: [[153, 175, 204], [177, 192, 211]],
        edge: [99, 124, 151],
        highlight: [222, 231, 242],
    },
    Palette {
        background: [244, 239, 231],
        ink: [[54, 41, 34], [45, 46, 53], [47, 39, 58]],
        foreground: [[185, 166, 148], [200, 181, 160]],
        edge: [135, 111, 98],
        highlight: [237, 224, 203],
    },
];

fn fonts() -> &'static [Font] {
    static FONTS: OnceLock<Vec<Font>> = OnceLock::new();
    FONTS.get_or_init(|| {
        let files: [&[u8]; 6] = [
            include_bytes!("../fonts/DejaVuSans-Bold.ttf"),
            include_bytes!("../fonts/DejaVuSansMono-Bold.ttf"),
            include_bytes!("../fonts/DejaVuSerif-Bold.ttf"),
            include_bytes!("../fonts/LiberationSans-Bold.ttf"),
            include_bytes!("../fonts/LiberationMono-Bold.ttf"),
            include_bytes!("../fonts/LiberationSerif-Bold.ttf"),
        ];
        files
            .iter()
            .map(|bytes| {
                Font::from_bytes(*bytes, FontSettings::default())
                    .expect("bundled font must be valid")
            })
            .collect()
    })
}

fn px(v: f32) -> i32 {
    (v * SCALE as f32).round() as i32
}
fn random(rng: &mut impl Rng, a: f32, b: f32) -> f32 {
    rng.gen_range(a..=b)
}
fn tone(c: Color, n: i32) -> Color {
    c.map(|v| (v as i32 + n).clamp(0, 255) as u8)
}

struct Glyph {
    mask: GrayImage,
    cx: f32,
    cy: f32,
    mass: f64,
    phase_x: f32,
    phase_y: f32,
    band_phase: f32,
    band_offset: f32,
    upper_width: f32,
    lower_width: f32,
    ink: Color,
}

// Cubic sampling of the transformed, antialiased font coverage (zero beyond the bitmap).
fn cubic(t: f32) -> f32 {
    let x = t.abs();
    if x <= 1.0 {
        1.5 * x * x * x - 2.5 * x * x + 1.0
    } else if x < 2.0 {
        -0.5 * x * x * x + 2.5 * x * x - 4.0 * x + 2.0
    } else {
        0.0
    }
}
fn sample(mask: &[u8], w: usize, h: usize, x: f32, y: f32) -> u8 {
    let ix = x.floor() as i32;
    let iy = y.floor() as i32;
    let mut sum = 0.0;
    for yy in iy - 1..=iy + 2 {
        if yy < 0 || yy >= h as i32 {
            continue;
        }
        for xx in ix - 1..=ix + 2 {
            if xx < 0 || xx >= w as i32 {
                continue;
            }
            sum += mask[yy as usize * w + xx as usize] as f32
                * cubic(x - xx as f32)
                * cubic(y - yy as f32);
        }
    }
    sum.round().clamp(0.0, 255.0) as u8
}

fn glyph_mask(ch: u8, profile: Profile, rng: &mut impl Rng) -> GrayImage {
    let font = fonts().choose(rng).expect("fonts available");
    let (m, raw) = font.rasterize(ch as char, px(random(rng, 61.0, 69.0)) as f32);
    let shear = random(rng, -profile.shear, profile.shear);
    let angle = random(rng, -profile.rotation, profile.rotation).to_radians();
    let (sin, cos) = angle.sin_cos();
    // Transform into a padded canvas, crop to nonzero mass, then resize as in Pillow.
    let side = (m.width + m.height + 48) as u32;
    let center = (side as f32 - 1.0) / 2.0;
    let mut transformed = GrayImage::new(side, side);
    let mut x0 = side;
    let mut y0 = side;
    let mut x1 = 0;
    let mut y1 = 0;
    for y in 0..side {
        for x in 0..side {
            let dx = x as f32 - center;
            let dy = y as f32 - center;
            let sy = sin * dx + cos * dy;
            let sx = cos * dx - sin * dy + shear * sy;
            let value = sample(
                &raw,
                m.width,
                m.height,
                sx + (m.width as f32 - 1.0) / 2.0,
                sy + (m.height as f32 - 1.0) / 2.0,
            );
            if value != 0 {
                transformed.put_pixel(x, y, image::Luma([value]));
                x0 = x0.min(x);
                y0 = y0.min(y);
                x1 = x1.max(x);
                y1 = y1.max(y);
            }
        }
    }
    let cropped = imageops::crop_imm(&transformed, x0, y0, x1 - x0 + 1, y1 - y0 + 1).to_image();
    let height = px(random(rng, 54.0, 60.0)) as u32;
    let width = ((cropped.width() as f32 * height as f32 / cropped.height() as f32).round() as u32)
        .clamp(px(23.0) as u32, px(41.0) as u32);
    imageops::resize(&cropped, width, height, imageops::FilterType::Lanczos3)
}

// Only the ribbon modes need coverage weights and per-glyph motion parameters.
fn glyph(ch: u8, index: usize, profile: Profile, palette: Palette, rng: &mut impl Rng) -> Glyph {
    let mask = glyph_mask(ch, profile, rng);
    let mass = mask.as_raw().iter().map(|v| *v as f64).sum();
    Glyph {
        mask,
        mass,
        cx: WIDTH as f32 / LENGTH as f32 * (index as f32 + 0.5) + random(rng, -1.5, 1.5),
        cy: HEIGHT as f32 / 2.0 + random(rng, -profile.jitter, profile.jitter),
        phase_x: random(rng, 0.0, TAU),
        phase_y: random(rng, 0.0, TAU),
        band_phase: random(rng, 0.0, TAU),
        band_offset: random(rng, -0.40, 0.40),
        upper_width: random(rng, profile.band.0, profile.band.1),
        lower_width: random(rng, profile.band.0, profile.band.1),
        ink: *palette.ink.choose(rng).unwrap(),
    }
}

fn position(g: &Glyph, theta: f32, p: Profile) -> (i32, i32) {
    (
        px(g.cx + p.motion_x * (theta + g.phase_x).sin()) - g.mask.width() as i32 / 2,
        px(g.cy + p.motion_y * (theta + g.phase_y).sin()) - g.mask.height() as i32 / 2,
    )
}

type Anchor = (f32, f32, f32);
struct Ribbon {
    upper: Vec<i32>,
    lower: Vec<i32>,
}
impl Ribbon {
    fn hides(&self, x: usize, y: i32) -> bool {
        y >= self.upper[x] && y <= self.lower[x]
    }
}
struct Geometry {
    positions: Vec<(i32, i32)>,
    ribbons: [Ribbon; 2],
}

fn interpolate(a: &[Anchor], x: f32) -> (f32, f32) {
    if x <= a[0].0 {
        return (a[0].1, a[0].2);
    }
    for pair in a.windows(2) {
        let (x0, y0, w0) = pair[0];
        let (x1, y1, w1) = pair[1];
        if x <= x1 {
            let t = ((x - x0) / (x1 - x0)).clamp(0.0, 1.0);
            let t = t * t * (3.0 - 2.0 * t);
            return (y0 + (y1 - y0) * t, w0 + (w1 - w0) * t);
        }
    }
    let (_, y, w) = a[a.len() - 1];
    (y, w)
}
fn ribbon(a: &[Anchor]) -> Ribbon {
    let mut upper = Vec::with_capacity(W);
    let mut lower = Vec::with_capacity(W);
    for x in 0..W {
        let (y, w) = interpolate(a, x as f32 / SCALE as f32);
        upper.push(px(y - w / 2.0));
        lower.push(px(y + w / 2.0));
    }
    Ribbon { upper, lower }
}
fn geometry(glyphs: &[Glyph], theta: f32, p: Profile) -> Geometry {
    let positions: Vec<_> = glyphs.iter().map(|g| position(g, theta, p)).collect();
    let mut upper = Vec::new();
    let mut lower = Vec::new();
    for (g, &(x, y)) in glyphs.iter().zip(&positions) {
        let x = (x as f32 + g.mask.width() as f32 / 2.0) / SCALE as f32;
        let top = y as f32 / SCALE as f32;
        let h = g.mask.height() as f32 / SCALE as f32;
        let ph = theta + g.band_phase;
        let mut uy = top + h * (0.25 + 0.20 * ph.sin());
        let mut ly = top + h * (0.71 + 0.20 * (ph + g.band_offset).sin());
        let uw = g.upper_width + 0.9 * (ph + 0.6).sin();
        let lw = g.lower_width + 0.9 * (ph + 0.9).cos();
        let sep = (uw + lw) / 2.0 + 2.5;
        if ly - uy < sep {
            let d = (sep - (ly - uy)) / 2.0;
            uy -= d;
            ly += d;
        }
        upper.push((x, uy, uw));
        lower.push((x, ly, lw));
    }
    Geometry {
        positions,
        ribbons: [ribbon(&upper), ribbon(&lower)],
    }
}

fn validate(glyphs: &[Glyph], p: Profile, phase: f32) -> Option<Vec<Geometry>> {
    let mut counts: Vec<Vec<u8>> = glyphs
        .iter()
        .map(|g| vec![0; g.mask.as_raw().len()])
        .collect();
    let mut totals = [0.0; LENGTH];
    let mut sequence = Vec::with_capacity(FRAMES);
    for frame in 0..FRAMES {
        let geo = geometry(glyphs, phase + TAU * frame as f32 / FRAMES as f32, p);
        for (i, g) in glyphs.iter().enumerate() {
            let (x0, y0) = geo.positions[i];
            let mut hidden = 0.0;
            for (index, &alpha) in g.mask.as_raw().iter().enumerate() {
                if alpha == 0 {
                    continue;
                }
                let x = x0 + (index % g.mask.width() as usize) as i32;
                let y = y0 + (index / g.mask.width() as usize) as i32;
                let concealed = x >= 0
                    && x < W as i32
                    && y >= 0
                    && y < H as i32
                    && geo.ribbons.iter().any(|r| r.hides(x as usize, y));
                if concealed {
                    hidden += alpha as f64;
                } else {
                    counts[i][index] += 1;
                }
            }
            let fraction = hidden / g.mass;
            if fraction < p.min as f64 || fraction > p.max as f64 {
                return None;
            }
            totals[i] += fraction;
        }
        sequence.push(geo);
    }
    for (i, g) in glyphs.iter().enumerate() {
        let mean = totals[i] / FRAMES as f64;
        let repeated: f64 = g
            .mask
            .as_raw()
            .iter()
            .zip(&counts[i])
            .filter(|(_, n)| **n >= 3)
            .map(|(a, _)| *a as f64)
            .sum();
        if mean < p.min_mean as f64
            || mean > p.max_mean as f64
            || repeated / g.mass < p.temporal as f64
        {
            return None;
        }
    }
    Some(sequence)
}

fn blend(dst: Color, src: Color, alpha: u8) -> Color {
    let a = alpha as u32;
    std::array::from_fn(|i| ((dst[i] as u32 * (255 - a) + src[i] as u32 * a + 127) / 255) as u8)
}
fn background(p: Palette, rng: &mut impl Rng) -> Vec<Color> {
    let mut base = vec![p.background; W * H];
    for _ in 0..80 {
        let x = rng.gen_range(0..W);
        let y = rng.gen_range(0..H);
        let len = rng.gen_range(1..=6);
        let dy = rng.gen_range(-1..=1);
        let c = tone(p.background, rng.gen_range(-15..=6));
        for d in 0..=len {
            let yy = y as i32 + (dy as f32 * d as f32 / len as f32).round() as i32;
            if x + d < W && yy >= 0 && yy < H as i32 {
                base[yy as usize * W + x + d] = c;
            }
        }
    }
    base
}
fn texture(c: Color, rng: &mut impl Rng) -> Vec<Color> {
    let mut out = vec![c; W * H];
    let spacing = px(random(rng, 4.0, 7.0));
    for x in (-(H as i32)..(W + H) as i32).step_by(spacing as usize) {
        let shade = tone(c, rng.gen_range(-10..=10));
        for y in 0..H {
            let xx = x + (y as f32 / 2.0).round() as i32;
            if xx >= 0 && xx < W as i32 {
                out[y * W + xx as usize] = shade;
            }
        }
    }
    out
}
fn render(
    geo: &Geometry,
    glyphs: &[Glyph],
    base: &[Color],
    textures: &[Vec<Color>; 2],
    p: Palette,
) -> Vec<Color> {
    assert_eq!(glyphs.len(), geo.positions.len());
    let mut frame = base.to_vec();
    for (g, &(x0, y0)) in glyphs.iter().zip(&geo.positions) {
        for (i, &alpha) in g.mask.as_raw().iter().enumerate() {
            if alpha == 0 {
                continue;
            }
            let x = x0 + (i % g.mask.width() as usize) as i32;
            let y = y0 + (i / g.mask.width() as usize) as i32;
            if x >= 0 && x < W as i32 && y >= 0 && y < H as i32 {
                let k = y as usize * W + x as usize;
                frame[k] = blend(frame[k], g.ink, alpha);
            }
        }
    }
    for (r, tex) in geo.ribbons.iter().zip(textures) {
        // Blurred low-opacity shadow shifted one logical pixel down.
        for x in 0..W {
            let from = (r.upper[x] - 2).max(0);
            let to = (r.lower[x] + 4).min(H as i32 - 1);
            for y in from..=to {
                let mut sum = 0;
                for xx in (x.saturating_sub(2))..=(x + 2).min(W - 1) {
                    for yy in y - 2..=y + 2 {
                        if r.hides(xx, yy - 2) {
                            sum += 1;
                        }
                    }
                }
                let k = y as usize * W + x;
                frame[k] = blend(frame[k], p.edge, (30 * sum / 25) as u8);
            }
            for y in r.upper[x].max(0)..=r.lower[x].min(H as i32 - 1) {
                let k = y as usize * W + x;
                frame[k] = if y == r.upper[x] {
                    p.highlight
                } else if y == r.lower[x] {
                    p.edge
                } else {
                    tex[k]
                };
            }
        }
    }
    let bytes: Vec<u8> = frame.into_iter().flatten().collect();
    let rgb = image::RgbImage::from_raw(W as u32, H as u32, bytes).unwrap();
    imageops::resize(
        &rgb,
        WIDTH as u32,
        HEIGHT as u32,
        imageops::FilterType::Lanczos3,
    )
    .pixels()
    .map(|p| p.0)
    .collect()
}

// Split the first frame's color population into shared median-cut buckets.
fn quantize(first: &[Color]) -> Vec<Color> {
    let mut buckets = vec![first.to_vec()];
    while buckets.len() < PALETTE_COLORS {
        let candidate = buckets
            .iter()
            .enumerate()
            .filter(|(_, b)| b.len() > 1)
            .map(|(i, b)| {
                let mut lo = [255u8; 3];
                let mut hi = [0u8; 3];
                for c in b {
                    for ch in 0..3 {
                        lo[ch] = lo[ch].min(c[ch]);
                        hi[ch] = hi[ch].max(c[ch]);
                    }
                }
                let ch = (0..3).max_by_key(|&ch| hi[ch] - lo[ch]).unwrap();
                (i, ch, hi[ch] - lo[ch], b.len())
            })
            .filter(|(_, _, spread, _)| *spread > 0)
            .max_by_key(|(_, _, spread, len)| *spread as usize * *len);
        let Some((i, ch, _, _)) = candidate else {
            break;
        };
        let mut b = buckets.swap_remove(i);
        b.sort_unstable_by_key(|c| c[ch]);
        let other = b.split_off(b.len() / 2);
        buckets.push(b);
        buckets.push(other);
    }
    buckets
        .iter()
        .map(|b| {
            std::array::from_fn(|ch| {
                (b.iter().map(|c| c[ch] as usize).sum::<usize>() / b.len()) as u8
            })
        })
        .collect()
}

fn indexed(frames: &[Vec<Color>], palette: &[Color]) -> Vec<Vec<u8>> {
    let mut cache = HashMap::<Color, u8>::new();
    frames
        .iter()
        .map(|frame| {
            frame
                .iter()
                .map(|&c| {
                    *cache.entry(c).or_insert_with(|| {
                        palette
                            .iter()
                            .enumerate()
                            .min_by_key(|(_, p)| {
                                (0..3)
                                    .map(|i| {
                                        let d = c[i] as i32 - p[i] as i32;
                                        d * d
                                    })
                                    .sum::<i32>()
                            })
                            .unwrap()
                            .0 as u8
                    })
                })
                .collect()
        })
        .collect()
}

fn encode(
    frames: &[Vec<u8>],
    palette: &[Color],
    frame_ms: u16,
    two_bit: bool,
) -> GenResult<Vec<u8>> {
    let mut out = Vec::new();
    {
        let mut enc = png::Encoder::new(&mut out, WIDTH as u32, HEIGHT as u32);
        enc.set_color(png::ColorType::Indexed);
        enc.set_depth(if two_bit {
            png::BitDepth::Two
        } else {
            png::BitDepth::Eight
        });
        enc.set_palette(palette.iter().flatten().copied().collect::<Vec<_>>());
        enc.set_animated(frames.len() as u32, 0)?;
        let mut writer = enc.write_header()?;
        for frame in frames {
            writer.set_frame_delay(frame_ms, 1000)?;
            if two_bit {
                let packed: Vec<u8> = frame
                    .chunks_exact(4)
                    .map(|p| p[0] << 6 | p[1] << 4 | p[2] << 2 | p[3])
                    .collect();
                writer.write_image_data(&packed)?;
            } else {
                writer.write_image_data(frame)?;
            }
        }
        writer.finish()?;
    }
    Ok(out)
}

fn motion_colors(p: Palette, blend: f64) -> [Color; 4] {
    let paper = p.background;
    let noise = tone(paper, -70);
    let tint = |ink: Color, target: Color| -> Color {
        std::array::from_fn(|i| {
            let value = f64::from(ink[i]);
            // Match Python's round() for halfway values.
            (value + (f64::from(target[i]) - value) * blend).round_ties_even() as u8
        })
    };
    [
        paper,
        noise,
        tint(tone(paper, -45), paper),
        tint(tone(p.ink[0], 45), noise),
    ]
}

fn motion(answer: &str, p: Palette, rng: &mut impl Rng) -> GenResult<Vec<u8>> {
    const GW: usize = WIDTH / 2;
    const GH: usize = HEIGHT.div_ceil(2);
    let mut bg = vec![0u8; GW * GH];
    let mut ink = vec![0u8; GW * GH];
    rng.fill_bytes(&mut bg);
    rng.fill_bytes(&mut ink);
    bg.iter_mut().for_each(|v| *v = if *v < 99 { 1 } else { 0 });
    ink.iter_mut()
        .for_each(|v| *v = if *v < 135 { 3 } else { 2 });
    let colors = motion_colors(p, MOTION_INK_BLEND);
    let mut stencil = vec![false; WIDTH * HEIGHT];
    let mut phases = [0.0; LENGTH];
    for (i, ch) in answer.bytes().enumerate() {
        let mask = glyph_mask(ch, BALANCED, rng);
        let mask = imageops::resize(
            &mask,
            (mask.width() as f32 / SCALE as f32).round_ties_even() as u32,
            57,
            imageops::FilterType::Lanczos3,
        );
        let x = (WIDTH as f32 * (i as f32 + 0.5) / LENGTH as f32 - mask.width() as f32 / 2.0)
            .round_ties_even() as usize;
        for (xx, yy, v) in mask.enumerate_pixels() {
            stencil[(yy as usize + 24) * WIDTH + x + xx as usize] = v[0] >= 128;
        }
        phases[i] = random(rng, 0.0, TAU);
    }
    let mut frames = Vec::with_capacity(FRAMES);
    for i in 0..FRAMES {
        let theta = TAU * i as f32 / FRAMES as f32;
        let dx = (5.0 * theta.sin()).round() as i32;
        let dy = (3.0 * theta.cos()).round() as i32;
        let gaps: Vec<_> = phases
            .iter()
            .enumerate()
            .map(|(j, phase)| {
                let l = (j as f32 * WIDTH as f32 / LENGTH as f32).round() as usize;
                let r = ((j + 1) as f32 * WIDTH as f32 / LENGTH as f32).round() as usize;
                (l, r, (52.0 + 20.0 * (theta + phase).sin()).round())
            })
            .collect();
        let mut frame = vec![0; WIDTH * HEIGHT];
        for y in 0..HEIGHT {
            for x in 0..WIDTH {
                let k = y * WIDTH + x;
                let gx = ((2 * x + 1) * GW / (2 * WIDTH)).min(GW - 1);
                let gy = ((2 * y + 1) * GH / (2 * HEIGHT)).min(GH - 1);
                let visible = stencil[k]
                    && !gaps.iter().any(|&(l, r, cy)| {
                        if x < l || x > r {
                            return false;
                        }
                        let t = (x - l) as f32 / (r - l) as f32;
                        y as f32 >= cy - 10.0 + 5.0 * t && y as f32 <= cy + 5.0 + 5.0 * t
                    });
                frame[k] = if visible {
                    let sx = (gx as i32 - dx).rem_euclid(GW as i32) as usize;
                    let sy = (gy as i32 - dy).rem_euclid(GH as i32) as usize;
                    ink[sy * GW + sx]
                } else {
                    bg[gy * GW + gx]
                };
            }
        }
        frames.push(frame);
    }
    encode(&frames, &colors, 120, true)
}

pub fn create_captcha(difficulty: Difficulty) -> GenResult<(String, Vec<u8>)> {
    create_with_rng(difficulty, &mut OsRng)
}

fn create_with_rng(difficulty: Difficulty, rng: &mut impl Rng) -> GenResult<(String, Vec<u8>)> {
    let answer: String = (0..LENGTH)
        .map(|_| *CHARACTERS.choose(rng).unwrap() as char)
        .collect();
    let p = *PALETTES.choose(rng).unwrap();
    let profile = match difficulty {
        Difficulty::Motion => return Ok((answer.clone(), motion(&answer, p, rng)?)),
        Difficulty::Balanced => BALANCED,
        Difficulty::Advanced => ADVANCED,
    };
    // Preserve the same answer while rejecting invalid layouts, rather than
    // favoring glyphs that are easier to conceal.
    for _ in 0..MAX_LAYOUT_ATTEMPTS {
        let glyphs: Vec<_> = answer
            .bytes()
            .enumerate()
            .map(|(i, ch)| glyph(ch, i, profile, p, rng))
            .collect();
        if let Some(sequence) = validate(&glyphs, profile, random(rng, 0.0, TAU)) {
            let base = background(p, rng);
            let textures = [texture(p.foreground[0], rng), texture(p.foreground[1], rng)];
            let frames: Vec<_> = sequence
                .iter()
                .map(|geo| render(geo, &glyphs, &base, &textures, p))
                .collect();
            let palette = quantize(&frames[0]);
            return Ok((
                answer,
                encode(
                    &indexed(&frames, &palette),
                    &palette,
                    profile.frame_ms,
                    false,
                )?,
            ));
        }
    }
    Err("Unable to generate a valid temporal CAPTCHA layout.".into())
}

#[cfg(test)]
mod tests {
    use super::*;
    fn check_animation(bytes: &[u8], delay: u16, depth: png::BitDepth) {
        let decoder = png::Decoder::new(std::io::Cursor::new(bytes));
        let mut reader = decoder.read_info().unwrap();
        assert_eq!((reader.info().width, reader.info().height), (320, 105));
        assert_eq!(reader.info().bit_depth, depth);
        let control = reader.info().animation_control.unwrap();
        assert_eq!(control.num_frames, 24);
        assert_eq!(control.num_plays, 0);
        let mut buf = vec![0; reader.output_buffer_size()];
        let mut previous = Vec::new();
        let mut differing = 0;
        for _ in 0..24 {
            let out = reader.next_frame(&mut buf).unwrap();
            let fc = reader.info().frame_control.unwrap();
            assert_eq!((fc.delay_num, fc.delay_den), (delay, 1000));
            assert_eq!(fc.dispose_op, png::DisposeOp::None);
            assert_eq!(fc.blend_op, png::BlendOp::Source);
            let data = buf[..out.buffer_size()].to_vec();
            if data != previous {
                differing += 1;
            }
            previous = data;
        }
        assert!(differing > 1);
    }
    #[test]
    fn motion_palettes_match_poc() {
        // Reference ink values from poc/captcha.py with a 50% blend.
        let expected = [
            [[214, 220, 216], [120, 132, 131]],
            [[214, 218, 224], [118, 128, 142]],
            [[222, 216, 208], [136, 128, 120]],
        ];
        for (p, [light, dark]) in PALETTES.into_iter().zip(expected) {
            let paper = p.background;
            let noise = tone(paper, -70);
            assert_eq!(motion_colors(p, 0.5), [paper, noise, light, dark]);
            assert_eq!(motion_colors(p, 1.0), [paper, noise, paper, noise]);
        }
    }
    #[test]
    fn motion_apng_contract() {
        let (answer, bytes) = create_captcha(Difficulty::Motion).unwrap();
        assert_eq!(answer.len(), LENGTH);
        assert!(answer.bytes().all(|c| CHARACTERS.contains(&c)));
        check_animation(&bytes, 120, png::BitDepth::Two);
    }
    #[test]
    fn ribbon_apng_contract() {
        // Seed the test only; the public generator always uses OsRng.
        use rand::{rngs::StdRng, SeedableRng};
        let mut rng = StdRng::seed_from_u64(42);
        for (difficulty, delay) in [(Difficulty::Balanced, 110), (Difficulty::Advanced, 100)] {
            let (answer, bytes) = create_with_rng(difficulty, &mut rng).unwrap();
            assert_eq!(answer.len(), LENGTH);
            assert!(answer.bytes().all(|c| CHARACTERS.contains(&c)));
            check_animation(&bytes, delay, png::BitDepth::Eight);
        }
    }
}

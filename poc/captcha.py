"""Experimental motion CAPTCHA for FastAPI.

Default motion mode uses textured lettering and moving gaps. The original ribbon modes
remain available as "advanced" and "balanced". Requires Pillow.
No resistance to automated video analysis has been established.
"""

from __future__ import annotations

import io
import math
import secrets
from dataclasses import dataclass
from functools import lru_cache

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageStat

# includes characters that AI had the greatest difficulty to identify
# this could be tested more...
CHARACTERS = "PRVALMNTXY345"
LENGTH = 6
CHALLENGE_TTL = 11  # Seconds
if not 1 <= CHALLENGE_TTL <= 86400:
    raise ValueError("CHALLENGE_TTL must be between 1 and 86400 seconds.")

WIDTH = 320
HEIGHT = 105
SCALE = 2
DEFAULT_DIFFICULTY = "motion"
RNG = secrets.SystemRandom()
MAX_LAYOUT_ATTEMPTS = 32
PALETTE_COLORS = 96
# Fraction of the distance each ink tone moves toward its background tone.
# Set to 0.0 for the original colors. Larger values make the code fainter.
MOTION_INK_BLEND = 0.50

FONT_CANDIDATES = (
    "DejaVuSans-Bold.ttf",
    "DejaVuSansMono-Bold.ttf",
    "DejaVuSerif-Bold.ttf",
    "LiberationSans-Bold.ttf",
    "LiberationMono-Bold.ttf",
    "LiberationSerif-Bold.ttf",
    "arialbd.ttf",
    "segoeuib.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/System/Library/Fonts/Supplemental/Verdana Bold.ttf",
)


@dataclass(frozen=True)
class Difficulty:
    # Hard coverage limits for every glyph in every frame.
    min_occlusion: float
    max_occlusion: float

    # Mean coverage limits for each glyph across the entire animation.
    min_mean_occlusion: float
    max_mean_occlusion: float

    # Minimum repeatedly visible glyph mass across all frames.
    min_temporal_visibility: float

    band_width: tuple[float, float]
    rotation: float
    shear: float
    position_jitter: float
    motion_x: float
    motion_y: float
    frames: int
    frame_ms: int


DIFFICULTIES = {
    "balanced": Difficulty(
        min_occlusion=0.12,
        max_occlusion=0.73,
        min_mean_occlusion=0.25,
        max_mean_occlusion=0.58,
        min_temporal_visibility=0.96,
        band_width=(9.5, 13.0),
        rotation=9,
        shear=0.07,
        position_jitter=2,
        motion_x=1.5,
        motion_y=3.0,
        frames=24,
        frame_ms=110,
    ),
    "advanced": Difficulty(
        min_occlusion=0.20,
        max_occlusion=0.78,
        min_mean_occlusion=0.34,
        max_mean_occlusion=0.65,
        min_temporal_visibility=0.96,
        band_width=(12.5, 15.0),
        rotation=10,
        shear=0.12,
        position_jitter=3,
        motion_x=1.5,
        motion_y=3.0,
        frames=24,
        frame_ms=100,
    ),
}


@dataclass(frozen=True)
class Palette:
    background: tuple[int, int, int]
    ink: tuple[tuple[int, int, int], ...]
    foreground: tuple[tuple[int, int, int], ...]
    edge: tuple[int, int, int]
    highlight: tuple[int, int, int]


PALETTES = (
    Palette(
        (237, 242, 239),
        ((28, 47, 48), (36, 46, 62), (27, 46, 61)),
        ((160, 185, 177), (184, 196, 187)),
        (96, 120, 115), (222, 233, 226),
    ),
    Palette(
        (236, 241, 247),
        ((26, 39, 62), (34, 49, 73), (29, 43, 57)),
        ((153, 175, 204), (177, 192, 211)),
        (99, 124, 151), (222, 231, 242),
    ),
    Palette(
        (244, 239, 231),
        ((54, 41, 34), (45, 46, 53), (47, 39, 58)),
        ((185, 166, 148), (200, 181, 160)),
        (135, 111, 98), (237, 224, 203),
    ),
)


@dataclass
class Glyph:
    mask: Image.Image
    center_x: float
    center_y: float
    weight: float
    phase_x: float
    phase_y: float
    band_phase: float
    band_offset: float
    upper_width: float
    lower_width: float
    ink: tuple[int, int, int]


@dataclass
class Occluder:
    mask: Image.Image
    upper: list[tuple[int, int]]
    lower: list[tuple[int, int]]


@dataclass
class FrameGeometry:
    boxes: list[tuple[int, int, int, int]]
    occluders: tuple[Occluder, Occluder]


def _px(value: float) -> int:
    return round(value * SCALE)


def _mass(mask: Image.Image) -> float:
    """Sum antialiased glyph alpha rather than counting fringe pixels."""
    return ImageStat.Stat(mask).sum[0]


def _tone(color: tuple[int, int, int], delta: int) -> tuple[int, int, int]:
    return tuple(max(0, min(255, component + delta)) for component in color)


@lru_cache(maxsize=1)
def _available_fonts() -> tuple[str, ...]:
    names = []
    for name in FONT_CANDIDATES:
        try:
            font = ImageFont.truetype(name, size=32)
        except OSError:
            continue
        # Keep the resolved path so Pillow need not scan font directories per glyph.
        names.append(font.path)
    return tuple(names)


def _font(size: int) -> ImageFont.FreeTypeFont:
    names = _available_fonts()
    if names:
        return ImageFont.truetype(RNG.choice(names), size=size)
    return ImageFont.load_default(size=size)


def _glyph_mask(character: str, profile: Difficulty) -> Image.Image:
    """Render a fresh randomized mask for either animation style."""
    font = _font(_px(RNG.uniform(61, 69)))
    left, top, right, bottom = font.getbbox(character)
    padding = _px(10)
    mask = Image.new("L", (right - left + 2 * padding,
                           bottom - top + 2 * padding), 0)
    ImageDraw.Draw(mask).text(
        (padding - left, padding - top), character, font=font, fill=255
    )

    shear = RNG.uniform(-profile.shear, profile.shear)
    mask = mask.transform(
        mask.size,
        Image.Transform.AFFINE,
        (1, shear, -shear * mask.height / 2, 0, 1, 0),
        resample=Image.Resampling.BICUBIC,
        fillcolor=0,
    )
    mask = mask.rotate(
        RNG.uniform(-profile.rotation, profile.rotation),
        resample=Image.Resampling.BICUBIC,
        expand=True,
        fillcolor=0,
    )
    mask = mask.crop(mask.getbbox())

    target_h = _px(RNG.uniform(54, 60))
    target_w = min(_px(41), max(_px(23), round(mask.width * target_h / mask.height)))
    return mask.resize((target_w, target_h), Image.Resampling.LANCZOS)


def _glyph(character: str, index: int, profile: Difficulty, palette: Palette) -> Glyph:
    """Only the ribbon modes need per glyph motion parameters and coverage weights."""
    mask = _glyph_mask(character, profile)
    return Glyph(
        mask=mask,
        center_x=WIDTH / LENGTH * (index + 0.5) + RNG.uniform(-1.5, 1.5),
        center_y=HEIGHT / 2 + RNG.uniform(-profile.position_jitter,
                                         profile.position_jitter),
        weight=_mass(mask),
        phase_x=RNG.uniform(0, math.tau),
        phase_y=RNG.uniform(0, math.tau),
        band_phase=RNG.uniform(0, math.tau),
        band_offset=RNG.uniform(-0.40, 0.40),
        upper_width=RNG.uniform(*profile.band_width),
        lower_width=RNG.uniform(*profile.band_width),
        ink=RNG.choice(palette.ink),
    )


def _position(glyph: Glyph, theta: float, profile: Difficulty) -> tuple[int, int, int, int]:
    """A smooth periodic translation preserves a glyph's identity over time."""
    cx = glyph.center_x + profile.motion_x * math.sin(theta + glyph.phase_x)
    cy = glyph.center_y + profile.motion_y * math.sin(theta + glyph.phase_y)
    x = _px(cx) - glyph.mask.width // 2
    y = _px(cy) - glyph.mask.height // 2
    return x, y, x + glyph.mask.width, y + glyph.mask.height


def _interpolate(
    anchors: list[tuple[float, float, float]], x: float
) -> tuple[float, float]:
    """Construct a coherent ribbon using smooth interpolation."""
    for i in range(len(anchors) - 1):
        x0, y0, w0 = anchors[i]
        x1, y1, w1 = anchors[i + 1]
        if x <= x1:
            t = max(0.0, min(1.0, (x - x0) / (x1 - x0)))
            t = t * t * (3 - 2 * t)
            return y0 + (y1 - y0) * t, w0 + (w1 - w0) * t
    return anchors[-1][1], anchors[-1][2]


def _ribbon(anchors: list[tuple[float, float, float]]) -> Occluder:
    """Render the moving foreground object's own silhouette."""
    anchors = [
        (-6.0, anchors[0][1], anchors[0][2]),
        *anchors,
        (WIDTH + 6.0, anchors[-1][1], anchors[-1][2]),
    ]
    upper = []
    lower = []
    for x in range(-3, WIDTH + 4, 2):
        center, width = _interpolate(anchors, x)
        upper.append((_px(x), _px(center - width / 2)))
        lower.append((_px(x), _px(center + width / 2)))

    mask = Image.new("L", (_px(WIDTH), _px(HEIGHT)), 0)
    ImageDraw.Draw(mask).polygon(upper + lower[::-1], fill=255)
    return Occluder(mask, upper, lower)


def _frame_geometry(
    glyphs: list[Glyph], theta: float, profile: Difficulty
) -> FrameGeometry:
    """
    Compute independent, periodic foreground and glyph motion.

    The two occluders scan across different portions of each glyph.
    Their boundaries remain continuous, establishing foreground depth.
    """
    boxes = [_position(glyph, theta, profile) for glyph in glyphs]
    upper_anchors = []
    lower_anchors = []

    for glyph, box in zip(glyphs, boxes, strict=True):
        x = (box[0] + box[2]) / (2 * SCALE)
        top = box[1] / SCALE
        height = glyph.mask.height / SCALE
        phase = theta + glyph.band_phase

        upper_y = top + height * (0.25 + 0.20 * math.sin(phase))
        lower_y = top + height * (0.71 + 0.20 * math.sin(phase + glyph.band_offset))
        upper_w = glyph.upper_width + 0.9 * math.sin(phase + 0.6)
        lower_w = glyph.lower_width + 0.9 * math.cos(phase + 0.9)

        # Prevent the two objects merging into one solid rectangular mask.
        min_separation = (upper_w + lower_w) / 2 + 2.5
        if lower_y - upper_y < min_separation:
            adjust = (min_separation - (lower_y - upper_y)) / 2
            upper_y -= adjust
            lower_y += adjust

        upper_anchors.append((x, upper_y, upper_w))
        lower_anchors.append((x, lower_y, lower_w))

    return FrameGeometry(boxes, (_ribbon(upper_anchors), _ribbon(lower_anchors)))


def _validate_sequence(
    glyphs: list[Glyph], profile: Difficulty, phase: float
) -> list[FrameGeometry] | None:
    """
    Quantitatively validate temporal completion.

    1. Every character is partly concealed in every frame.
    2. No character is excessively concealed in any frame.
    3. Each character has adequate mean concealment across the sequence.
    4. The area visible in at least three frames exposes enough glyph detail.

    Cumulative masks are measured in glyph-local coordinates so character
    translation does not falsely count pixels as newly visible. Neither
    these masks nor the coverage statistics are sent to the browser.
    """
    counts = [Image.new("L", glyph.mask.size, 0) for glyph in glyphs]
    visible_unit = [1] + [0] * 255
    coverage_totals = [0.0] * len(glyphs)
    sequence = []

    for frame in range(profile.frames):
        theta = phase + math.tau * frame / profile.frames
        geometry = _frame_geometry(glyphs, theta, profile)
        obscured = ImageChops.lighter(
            geometry.occluders[0].mask, geometry.occluders[1].mask
        )

        for i, (glyph, box) in enumerate(zip(glyphs, geometry.boxes, strict=True)):
            local = obscured.crop(box)
            visible = ImageChops.multiply(glyph.mask, ImageChops.invert(local))
            hidden_fraction = 1.0 - _mass(visible) / glyph.weight

            if not profile.min_occlusion <= hidden_fraction <= profile.max_occlusion:
                return None

            coverage_totals[i] += hidden_fraction
            counts[i] = ImageChops.add(counts[i], local.point(visible_unit))

        sequence.append(geometry)

    for i, glyph in enumerate(glyphs):
        mean = coverage_totals[i] / profile.frames
        # A glimpse in a single frame is too brief. Require at least
        # three exposures per pixel, weighted by the original glyph alpha.
        repeated = counts[i].point(lambda n: 255 if n >= 3 else 0)
        cumulative = _mass(ImageChops.multiply(glyph.mask, repeated)) / glyph.weight

        if not profile.min_mean_occlusion <= mean <= profile.max_mean_occlusion:
            return None
        if cumulative < profile.min_temporal_visibility:
            return None

    return sequence


def _background(palette: Palette) -> Image.Image:
    """Use a stable, lightly textured background to avoid animation flicker."""
    canvas = Image.new("RGB", (_px(WIDTH), _px(HEIGHT)), palette.background)
    draw = ImageDraw.Draw(canvas)
    for _ in range(80):
        x = RNG.randrange(canvas.width)
        y = RNG.randrange(canvas.height)
        draw.line(
            (x, y, x + RNG.randint(1, _px(3)), y + RNG.randint(-1, 1)),
            fill=_tone(palette.background, RNG.randint(-15, 6)),
            width=1,
        )
    return canvas


def _foreground_texture(
    size: tuple[int, int], color: tuple[int, int, int]
) -> Image.Image:
    canvas = Image.new("RGB", size, color)
    draw = ImageDraw.Draw(canvas)
    spacing = _px(RNG.uniform(4, 7))
    for x in range(-size[1], size[0] + size[1], spacing):
        draw.line(
            (x, 0, x + size[1] // 2, size[1]),
            fill=_tone(color, RNG.randint(-10, 10)),
            width=1,
        )
    return canvas


def _render(
    geometry: FrameGeometry,
    glyphs: list[Glyph],
    base: Image.Image,
    textures: tuple[Image.Image, Image.Image],
    palette: Palette,
) -> Image.Image:
    """Flatten glyphs and foreground into one raster frame."""
    canvas = base.copy()
    for glyph, box in zip(glyphs, geometry.boxes, strict=True):
        canvas.paste(glyph.ink, box, glyph.mask)

    for occluder, texture in zip(geometry.occluders, textures, strict=True):
        # Depth cue: a subtle shadow beneath the opaque foreground object.
        shadow = ImageChops.offset(occluder.mask, 0, _px(1.0))
        shadow = shadow.filter(ImageFilter.BoxBlur(_px(0.75)))
        shadow = shadow.point(lambda value: round(value * 0.12))
        canvas.paste(palette.edge, (0, 0, *canvas.size), shadow)

        # Completely replace hidden glyph pixels with foreground pixels.
        canvas.paste(texture, (0, 0), occluder.mask)
        edges = ImageDraw.Draw(canvas)
        edges.line(occluder.upper, fill=palette.highlight, width=1)
        edges.line(occluder.lower, fill=palette.edge, width=1)

    return canvas.resize((WIDTH, HEIGHT), Image.Resampling.LANCZOS)


def _motion_colors(palette: Palette) -> list[int]:
    """Keep the noise unchanged and blend each ink tone toward the matching shade."""
    paper = palette.background
    noise = _tone(paper, -70)
    light = _tone(paper, -45)
    dark = _tone(palette.ink[0], 45)
    ink = [round(value + (target - value) * MOTION_INK_BLEND)
           for value, target in zip(light + dark, paper + noise, strict=True)]
    return [*paper, *noise, *ink]


def _motion_captcha(answer: str, palette: Palette) -> bytes:
    """Stationary characters with moving ink texture and a narrow traveling gap."""
    grid = (WIDTH // 2, (HEIGHT + 1) // 2)
    def field() -> Image.Image:
        return Image.frombytes("L", grid, secrets.token_bytes(grid[0] * grid[1]))

    # Keep the background still to reduce visual distraction.
    bg = field().point(lambda v: 1 if v < 99 else 0)
    ink = field().point(lambda v: 3 if v < 135 else 2)
    colors = _motion_colors(palette)
    stencil = Image.new("L", (WIDTH, HEIGHT))
    phases = []
    for i, ch in enumerate(answer):
        mask = _glyph_mask(ch, DIFFICULTIES["balanced"])
        mask = mask.resize((round(mask.width / SCALE), 57), Image.Resampling.LANCZOS)
        mask = mask.point(lambda v: 255 if v >= 128 else 0)
        x = round(WIDTH * (i + 0.5) / LENGTH - mask.width / 2)
        stencil.paste(mask, (x, 24))
        phases.append(RNG.uniform(0, math.tau))

    def expand(image: Image.Image) -> Image.Image:
        return image.resize((WIDTH, HEIGHT), Image.Resampling.NEAREST)

    base = expand(bg)
    frames = []
    for index in range(24):
        theta = math.tau * index / 24
        visible = stencil.copy()
        draw = ImageDraw.Draw(visible)
        for i, phase in enumerate(phases):
            left, right = round(i * WIDTH / LENGTH), round((i + 1) * WIDTH / LENGTH)
            y = round(52 + 20 * math.sin(theta + phase))
            draw.polygon([(left, y-10), (right, y-5), (right, y+10), (left, y+5)], fill=0)
        texture = expand(ImageChops.offset(ink, round(5 * math.sin(theta)),
                                          round(3 * math.cos(theta))))
        frame = Image.composite(texture, base, visible)
        frame.putpalette(colors)
        frames.append(frame)
    output = io.BytesIO()
    frames[0].save(output, format="PNG", save_all=True, append_images=frames[1:],
                   duration=120, loop=0, disposal=0, blend=0, bits=2)
    return output.getvalue()


def create_captcha(difficulty: str = DEFAULT_DIFFICULTY) -> tuple[str, bytes]:
    """
    Return (answer, animated PNG bytes).

    A full animation contains 24 distinct frames and repeats automatically.
    The answer is generated once and remains the same across all frames.
    Each complete character is inferred from complementary visible fragments.
    """
    if difficulty == "motion":
        answer = "".join(secrets.choice(CHARACTERS) for _ in range(LENGTH))
        return answer, _motion_captcha(answer, RNG.choice(PALETTES))

    try:
        profile = DIFFICULTIES[difficulty]
    except KeyError as error:
        raise ValueError(f"Unknown CAPTCHA difficulty: {difficulty!r}") from error

    answer = "".join(secrets.choice(CHARACTERS) for _ in range(LENGTH))
    palette = RNG.choice(PALETTES)

    # Keep the answer unchanged while rejecting invalid motion layouts,
    # preventing a bias toward easily drawn characters.
    for _ in range(MAX_LAYOUT_ATTEMPTS):
        glyphs = [
            _glyph(character, i, profile, palette)
            for i, character in enumerate(answer)
        ]
        sequence = _validate_sequence(glyphs, profile, RNG.uniform(0, math.tau))
        if sequence is not None:
            break
    else:
        raise RuntimeError("Unable to generate a valid temporal CAPTCHA layout.")

    base = _background(palette)
    textures = (
        _foreground_texture(base.size, palette.foreground[0]),
        _foreground_texture(base.size, palette.foreground[1]),
    )
    rendered = [_render(geometry, glyphs, base, textures, palette)
                for geometry in sequence]

    # Quantize every flattened frame using one shared color palette. Avoid
    # per-frame palettes and dithering, which can introduce distracting visual
    # flicker. This also limits the memory consumed by stored challenges.
    palette_reference = rendered[0].quantize(
        colors=PALETTE_COLORS,
        method=Image.Quantize.MEDIANCUT,
        dither=Image.Dither.NONE,
    )
    indexed = [
        frame.quantize(palette=palette_reference, dither=Image.Dither.NONE)
        for frame in rendered
    ]

    # APNG is supported by the original image/png route. Only the flattened
    # animation is encoded; no answer string or complete glyph masks are added.
    output = io.BytesIO()
    indexed[0].save(
        output,
        format="PNG",
        save_all=True,
        append_images=indexed[1:],
        duration=profile.frame_ms,
        loop=0,
        disposal=0,
        blend=0,
        compress_level=3,
    )
    return answer, output.getvalue()

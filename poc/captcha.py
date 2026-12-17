"""
Temporal Perceptual Completion CAPTCHA.

Six moving characters are partially hidden by two moving, opaque foreground
objects. Each animation frame contains incomplete visual information. Across
the sequence, different parts of the characters become visible, allowing a
viewer to integrate fragments over time.

FastAPI interface:
    answer, animated_png = create_captcha()

The output is an animated PNG (APNG) with the same 320 x 105 dimensions and
image/png media type as the original application. No JavaScript, additional
dependencies, or changes to main.py are required.

This is an experimental perceptual challenge, not a guarantee of resistance
to machine vision, video-capable AI, or automated multi-frame reconstruction.
"""

from __future__ import annotations

import io
import math
import secrets
from dataclasses import dataclass
from functools import lru_cache

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageStat


CHARACTERS = "PRVALMNTXY345"
LENGTH = 6
WIDTH = 320
HEIGHT = 105
SCALE = 2
DEFAULT_DIFFICULTY = "advanced"
RNG = secrets.SystemRandom()
MAX_LAYOUT_ATTEMPTS = 32
PALETTE_COLORS = 96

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

    # Minimum cumulative visible glyph mass across all frames.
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
        min_temporal_visibility=0.94,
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
        min_temporal_visibility=0.94,
        band_width=(13.5, 17.5),
        rotation=13,
        shear=0.12,
        position_jitter=3,
        motion_x=2.5,
        motion_y=4.5,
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
            ImageFont.truetype(name, size=32)
        except OSError:
            continue
        names.append(name)
    return tuple(names)


def _font(size: int) -> ImageFont.FreeTypeFont:
    names = _available_fonts()
    if names:
        return ImageFont.truetype(RNG.choice(names), size=size)
    return ImageFont.load_default(size=size)


def _glyph(character: str, index: int, profile: Difficulty, palette: Palette) -> Glyph:
    """Create a distinct glyph, then assign independent motion parameters."""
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
    mask = mask.resize((target_w, target_h), Image.Resampling.LANCZOS)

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

    for glyph, box in zip(glyphs, boxes):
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
    4. The cumulative union of visible fragments exposes enough glyph detail.

    Cumulative masks are measured in glyph-local coordinates so character
    translation does not falsely count pixels as newly visible. Neither
    these masks nor the coverage statistics are sent to the browser.
    """
    seen = [Image.new("L", glyph.mask.size, 0) for glyph in glyphs]
    coverage_totals = [0.0] * len(glyphs)
    sequence = []

    for frame in range(profile.frames):
        theta = phase + math.tau * frame / profile.frames
        geometry = _frame_geometry(glyphs, theta, profile)
        obscured = ImageChops.lighter(
            geometry.occluders[0].mask, geometry.occluders[1].mask
        )

        for i, (glyph, box) in enumerate(zip(glyphs, geometry.boxes)):
            local = obscured.crop(box)
            visible = ImageChops.multiply(glyph.mask, ImageChops.invert(local))
            hidden_fraction = 1.0 - _mass(visible) / glyph.weight

            if not profile.min_occlusion <= hidden_fraction <= profile.max_occlusion:
                return None

            coverage_totals[i] += hidden_fraction
            seen[i] = ImageChops.lighter(seen[i], visible)

        sequence.append(geometry)

    for i, glyph in enumerate(glyphs):
        mean = coverage_totals[i] / profile.frames
        cumulative = _mass(seen[i]) / glyph.weight

        if not profile.min_mean_occlusion <= mean <= profile.max_mean_occlusion:
            return None
        if cumulative < profile.min_temporal_visibility:
            return None

    return sequence


def _background(palette: Palette) -> Image.Image:
    """Use a stable, lightly textured background to avoid animation flicker."""
    canvas = Image.new("RGB", (_px(WIDTH), _px(HEIGHT)), palette.background)
    draw = ImageDraw.Draw(canvas)
    for _ in range(300):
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
    for glyph, box in zip(glyphs, geometry.boxes):
        canvas.paste(glyph.ink, box, glyph.mask)

    for occluder, texture in zip(geometry.occluders, textures):
        # Depth cue: a subtle shadow beneath the opaque foreground object.
        shadow = ImageChops.offset(occluder.mask, 0, _px(1.0))
        shadow = shadow.filter(ImageFilter.GaussianBlur(_px(0.75)))
        shadow = shadow.point(lambda value: round(value * 0.12))
        canvas.paste(palette.edge, (0, 0, *canvas.size), shadow)

        # Completely replace hidden glyph pixels with foreground pixels.
        canvas.paste(texture, (0, 0), occluder.mask)
        edges = ImageDraw.Draw(canvas)
        edges.line(occluder.upper, fill=palette.highlight, width=1)
        edges.line(occluder.lower, fill=palette.edge, width=1)

    return canvas.resize((WIDTH, HEIGHT), Image.Resampling.LANCZOS)


def create_captcha(difficulty: str = DEFAULT_DIFFICULTY) -> tuple[str, bytes]:
    """
    Return (answer, animated PNG bytes).

    A full animation contains 24 distinct frames and repeats automatically.
    The answer is generated once and remains the same across all frames.
    Each complete character is inferred from complementary visible fragments.
    """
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
        compress_level=6,
    )
    return answer, output.getvalue()

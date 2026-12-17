"""
Perceptual completion CAPTCHA generator.

Amodal completion: a viewer recognizes a whole shape even when an opaque
foreground object hides parts of it. Here, randomized foreground ribbons and angular slats
interrupt the contours of otherwise recognizable alphanumeric glyphs.

This module preserves the existing FastAPI interface:
    answer, png = create_captcha()

Pillow is the only external dependency. This is a research PoC, not a
guarantee of resistance to OCR or multimodal vision models.

Research background:
    https://pmc.ncbi.nlm.nih.gov/articles/PMC6457032/
    https://pmc.ncbi.nlm.nih.gov/articles/PMC10470034/
"""

from __future__ import annotations

import io
import math
import secrets
from dataclasses import dataclass
from functools import lru_cache

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageStat


# Avoid commonly confused pairs such as O/0, I/1, S/5, Z/2, B/8 and G/6.
# Uppercase letters and digits remain compatible with the existing HTML form.
ALPHABET = "ACDEFHJKMNPRTUVWXY3479"
LENGTH = 6
WIDTH = 320
HEIGHT = 105
SUPERSAMPLE = 3
DEFAULT_DIFFICULTY = "advanced"
RNG = secrets.SystemRandom()

# Common fonts on Linux, Windows and macOS. Pillow's packaged font is used
# automatically if none of these fonts is installed.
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
    min_occlusion: float
    max_occlusion: float
    target_occlusion: float
    band_width: tuple[float, float]
    rotation: float
    shear: float
    position_jitter: float


DIFFICULTIES = {
    "balanced": Difficulty(
        min_occlusion=0.27,
        max_occlusion=0.53,
        target_occlusion=0.40,
        band_width=(10.0, 14.0),
        rotation=14,
        shear=0.13,
        position_jitter=5,
    ),
    "advanced": Difficulty(
        min_occlusion=0.32,
        max_occlusion=0.60,
        target_occlusion=0.47,
        band_width=(12.0, 16.0),
        rotation=18,
        shear=0.17,
        position_jitter=7,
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
    Palette((238, 240, 236), ((27, 48, 52), (35, 45, 62), (31, 47, 65)),
            ((162, 186, 180), (184, 193, 183)), (101, 123, 121), (221, 230, 222)),
    Palette((237, 241, 247), ((24, 38, 63), (34, 51, 76), (31, 42, 58)),
            ((159, 180, 204), (176, 190, 207)), (100, 126, 151), (224, 232, 241)),
    Palette((244, 239, 230), ((58, 43, 35), (47, 48, 55), (45, 39, 58)),
            ((184, 164, 147), (199, 181, 159)), (137, 112, 100), (235, 223, 199)),
)


@dataclass
class Glyph:
    """A positioned, antialiased glyph mask, retained only on the server."""
    mask: Image.Image
    x: int
    y: int
    weight: float

    @property
    def box(self) -> tuple[int, int, int, int]:
        return (self.x, self.y, self.x + self.mask.width, self.y + self.mask.height)

    @property
    def center_x(self) -> float:
        return (self.x + self.mask.width / 2) / SUPERSAMPLE

    @property
    def top(self) -> float:
        return self.y / SUPERSAMPLE

    @property
    def height(self) -> float:
        return self.mask.height / SUPERSAMPLE


@dataclass
class Occluder:
    mask: Image.Image
    upper_edges: list[list[tuple[int, int]]]
    lower_edges: list[list[tuple[int, int]]]


def _px(value: float) -> int:
    return round(value * SUPERSAMPLE)


def _mass(mask: Image.Image) -> float:
    """Sum alpha intensities rather than counting antialias fringe pixels."""
    return ImageStat.Stat(mask).sum[0]


def _tone(color: tuple[int, int, int], delta: int) -> tuple[int, int, int]:
    return tuple(max(0, min(255, channel + delta)) for channel in color)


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


def _random_font(size: int) -> ImageFont.FreeTypeFont:
    names = _available_fonts()
    if names:
        return ImageFont.truetype(RNG.choice(names), size=size)
    return ImageFont.load_default(size=size)


def _glyph(character: str, index: int, difficulty: Difficulty) -> Glyph:
    """Render and transform one glyph before applying any occlusion."""
    font = _random_font(_px(RNG.uniform(59, 68)))
    left, top, right, bottom = font.getbbox(character)
    padding = _px(9)
    mask = Image.new(
        "L", (right - left + 2 * padding, bottom - top + 2 * padding), 0
    )
    ImageDraw.Draw(mask).text(
        (padding - left, padding - top), character, fill=255, font=font
    )

    # A small affine shear varies contour orientation without destroying it.
    shear = RNG.uniform(-difficulty.shear, difficulty.shear)
    mask = mask.transform(
        mask.size,
        Image.Transform.AFFINE,
        (1, shear, -shear * mask.height / 2, 0, 1, 0),
        resample=Image.Resampling.BICUBIC,
        fillcolor=0,
    )
    mask = mask.rotate(
        RNG.uniform(-difficulty.rotation, difficulty.rotation),
        resample=Image.Resampling.BICUBIC,
        expand=True,
        fillcolor=0,
    )
    mask = mask.crop(mask.getbbox())

    # Keep each glyph wide enough for recognition and inside its visual cell.
    target_h = _px(RNG.uniform(50, 60))
    target_w = min(_px(43), max(_px(22), round(mask.width * target_h / mask.height)))
    mask = mask.resize((target_w, target_h), Image.Resampling.LANCZOS)

    slot = WIDTH / LENGTH
    cx = slot * (index + 0.5) + RNG.uniform(-2.5, 2.5)
    cy = HEIGHT / 2 + RNG.uniform(-difficulty.position_jitter,
                                  difficulty.position_jitter)
    x = _px(cx) - mask.width // 2
    y = _px(cy) - mask.height // 2
    return Glyph(mask, x, y, _mass(mask))


def _interpolate(anchors: list[tuple[float, float, float]], x: float) -> tuple[float, float]:
    """Smoothly interpolate the center and width of one continuous occluder."""
    for index in range(len(anchors) - 1):
        x0, y0, w0 = anchors[index]
        x1, y1, w1 = anchors[index + 1]
        if x <= x1:
            t = max(0.0, min(1.0, (x - x0) / (x1 - x0)))
            t = t * t * (3.0 - 2.0 * t)
            return y0 + (y1 - y0) * t, w0 + (w1 - w0) * t
    return anchors[-1][1], anchors[-1][2]


def _ribbon(glyphs: list[Glyph], level: float, difficulty: Difficulty) -> Occluder:
    """
    Construct a continuous opaque foreground object.

    Visible boundary intersections provide ownership and continuation cues:
    the foreground contour remains continuous while each glyph terminates
    against it. The hidden glyph pixels are not placed in the output PNG.
    """
    anchors = []
    for glyph in glyphs:
        phase = RNG.uniform(-0.095, 0.095)
        center = glyph.top + glyph.height * (level + phase)
        width = RNG.uniform(*difficulty.band_width)
        anchors.append((glyph.center_x, center, width))

    # Extend beyond the left and right image edges to make the foreground
    # appear as one continuous object rather than six isolated cutouts.
    anchors.insert(0, (-5.0, anchors[0][1] + RNG.uniform(-4, 4), anchors[0][2]))
    anchors.append((WIDTH + 5.0, anchors[-1][1] + RNG.uniform(-4, 4), anchors[-1][2]))

    upper = []
    lower = []
    for x in range(-2, WIDTH + 3):
        center, thickness = _interpolate(anchors, x)
        upper.append((_px(x), _px(center - thickness / 2)))
        lower.append((_px(x), _px(center + thickness / 2)))

    mask = Image.new("L", (_px(WIDTH), _px(HEIGHT)), 0)
    ImageDraw.Draw(mask).polygon(upper + lower[::-1], fill=255)
    return Occluder(mask, [upper], [lower])


def _panels(glyphs: list[Glyph], level: float, difficulty: Difficulty) -> Occluder:
    """Generate staggered opaque slats, each spanning one to three glyphs."""
    mask = Image.new("L", (_px(WIDTH), _px(HEIGHT)), 0)
    draw = ImageDraw.Draw(mask)
    upper_edges = []
    lower_edges = []

    start = 0
    while start < len(glyphs):
        count = min(len(glyphs) - start, RNG.choice((1, 1, 2, 2, 3)))
        group = glyphs[start:start + count]
        left = group[0].x / SUPERSAMPLE - RNG.uniform(2, 9)
        right = (group[-1].x + group[-1].mask.width) / SUPERSAMPLE + RNG.uniform(2, 9)

        anchors = []
        for glyph in group:
            center = glyph.top + glyph.height * (level + RNG.uniform(-0.08, 0.08))
            anchors.append((glyph.center_x, center, RNG.uniform(*difficulty.band_width)))

        # Slanted ends and angular seams create a different visual topology
        # from smooth continuous ribbons.
        anchors.insert(0, (left, anchors[0][1] + RNG.uniform(-6, 6), anchors[0][2]))
        anchors.append((right, anchors[-1][1] + RNG.uniform(-6, 6), anchors[-1][2]))

        upper = [(_px(x), _px(y - width / 2)) for x, y, width in anchors]
        lower = [(_px(x), _px(y + width / 2)) for x, y, width in anchors]
        skew = _px(RNG.uniform(-3, 3))
        lower[0] = (lower[0][0] + skew, lower[0][1])
        lower[-1] = (lower[-1][0] + skew, lower[-1][1])

        draw.polygon(upper + lower[::-1], fill=255)
        upper_edges.append(upper)
        lower_edges.append(lower)
        start += count

    return Occluder(mask, upper_edges, lower_edges)


def _coverage(glyph: Glyph, occlusion: Image.Image) -> float:
    """Measure the fraction of the actual glyph ink hidden by an occluder."""
    overlap = ImageChops.multiply(glyph.mask, occlusion.crop(glyph.box))
    return _mass(overlap) / glyph.weight


def _choose_occluders(
    glyphs: list[Glyph], difficulty: Difficulty, style: str
) -> tuple[Occluder, Occluder] | None:
    """
    Use rejection sampling to enforce visibility bounds for every character.

    Both ribbons must intersect every glyph. Their combined coverage must be
    within the difficulty interval. A score favors balanced coverage rather
    than a single character that is disproportionately difficult.
    """
    best = None
    best_score = math.inf

    if style == "woven":
        upper_builder, lower_builder = _ribbon, _ribbon
    elif style == "mosaic":
        upper_builder, lower_builder = _panels, _panels
    else:
        upper_builder, lower_builder = RNG.choice(
            ((_ribbon, _panels), (_panels, _ribbon))
        )

    for _ in range(48):
        ribbons = (
            upper_builder(glyphs, RNG.uniform(0.26, 0.37), difficulty),
            lower_builder(glyphs, RNG.uniform(0.63, 0.74), difficulty),
        )
        combined = ImageChops.lighter(ribbons[0].mask, ribbons[1].mask)
        fractions = [_coverage(glyph, combined) for glyph in glyphs]

        if not all(difficulty.min_occlusion <= fraction <= difficulty.max_occlusion
                   for fraction in fractions):
            continue

        # Ensure two separate contour interruptions, not a single small nick.
        if not all(_coverage(glyph, ribbon.mask) >= 0.025
                   for glyph in glyphs for ribbon in ribbons):
            continue

        score = sum((fraction - difficulty.target_occlusion) ** 2
                    for fraction in fractions)
        if score < best_score:
            best, best_score = ribbons, score

        # Stop if coverage is already close to the target on every glyph.
        if all(abs(fraction - difficulty.target_occlusion) <= 0.055
               for fraction in fractions):
            return ribbons

    return best


def _background(palette: Palette) -> Image.Image:
    """Create a lightly textured backdrop without answer-like distractors."""
    size = (_px(WIDTH), _px(HEIGHT))
    image = Image.new("RGB", size, palette.background)
    draw = ImageDraw.Draw(image)

    # Random faint fibers and grain reduce dependence on flat backgrounds.
    for _ in range(420):
        x = RNG.randrange(size[0])
        y = RNG.randrange(size[1])
        color = _tone(palette.background, RNG.randint(-18, 7))
        draw.line((x, y, x + RNG.randint(1, _px(3)), y + RNG.randint(-2, 2)),
                  fill=color, width=1)
    return image


def _draw_foreground(
    canvas: Image.Image, ribbon: Occluder, palette: Palette, index: int
) -> None:
    """Composite an opaque textured occluder with subtle depth cues."""
    # Shadow reinforces the foreground/background ordering.
    shadow = ImageChops.offset(ribbon.mask, 0, _px(1.5))
    shadow = shadow.filter(ImageFilter.GaussianBlur(_px(1.1)))
    shadow = shadow.point(lambda value: round(value * 0.16))
    canvas.paste(palette.edge, (0, 0, *canvas.size), shadow)

    fill = palette.foreground[index]
    texture = Image.new("RGB", canvas.size, fill)
    draw = ImageDraw.Draw(texture)
    spacing = _px(RNG.uniform(3.5, 6.0))

    # The foreground has its own continuous material texture.
    for x in range(-canvas.height, canvas.width + canvas.height, spacing):
        delta = RNG.randint(-14, 14)
        draw.line((x, 0, x + canvas.height // 2, canvas.height),
                  fill=_tone(fill, delta), width=1)

    canvas.paste(texture, (0, 0), ribbon.mask)
    # Crisp upper and lower boundaries establish figure-ground separation.
    edges = ImageDraw.Draw(canvas)
    for upper, lower in zip(ribbon.upper_edges, ribbon.lower_edges):
        edges.line(upper, fill=palette.highlight, width=_px(0.7))
        edges.line(lower, fill=palette.edge, width=_px(0.55))


def create_captcha(difficulty: str = DEFAULT_DIFFICULTY) -> tuple[str, bytes]:
    """
    Return (answer, PNG bytes) for one new perceptual completion challenge.

    Existing callers can continue to use create_captcha() with no arguments.
    Optional difficulty values: "advanced" (default), "balanced".

    The returned PNG contains only flattened RGB pixels. Answer text,
    glyph masks, and occluder geometry are not embedded as metadata.
    """
    try:
        profile = DIFFICULTIES[difficulty]
    except KeyError as error:
        raise ValueError(f"Unknown CAPTCHA difficulty: {difficulty!r}") from error

    answer = "".join(secrets.choice(ALPHABET) for _ in range(LENGTH))
    palette = RNG.choice(PALETTES)
    style = RNG.choice(("woven", "hybrid", "mosaic"))

    # Keep the randomly chosen answer fixed when retrying layouts; do not bias
    # the answer distribution toward characters that are easier to render.
    # Never silently substitute an unobscured challenge.
    for _ in range(12):
        glyphs = [_glyph(character, i, profile) for i, character in enumerate(answer)]
        ribbons = _choose_occluders(glyphs, profile, style)
        if ribbons is not None:
            break
    else:
        raise RuntimeError("Unable to generate a CAPTCHA within visibility limits.")

    canvas = _background(palette)
    for glyph in glyphs:
        ink = RNG.choice(palette.ink)
        canvas.paste(ink, glyph.box, glyph.mask)

    for index, ribbon in enumerate(ribbons):
        _draw_foreground(canvas, ribbon, palette, index)

    # Supersampling yields smooth contours at the original application size.
    canvas = canvas.resize((WIDTH, HEIGHT), Image.Resampling.LANCZOS)
    output = io.BytesIO()
    canvas.save(output, format="PNG", optimize=True)
    return answer, output.getvalue()

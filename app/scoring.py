"""A cheap, deterministic brand check. It complements human review, not replaces it."""

import math

from PIL import Image

Lab = tuple[float, float, float]


def _to_lab(rgb: tuple[int, int, int]) -> Lab:
    def linear(channel: int) -> float:
        c = channel / 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    def f(t: float) -> float:
        return t ** (1 / 3) if t > 0.008856 else 7.787 * t + 16 / 116

    r, g, b = (linear(c) for c in rgb)
    x = f((0.4124 * r + 0.3576 * g + 0.1805 * b) / 0.95047)
    y = f(0.2126 * r + 0.7152 * g + 0.0722 * b)
    z = f((0.0193 * r + 0.1192 * g + 0.9505 * b) / 1.08883)
    return 116 * y - 16, 500 * (x - y), 200 * (y - z)


def brand_color_delta_e(image: Image.Image, hex_color: str) -> float:
    """CIE76 distance from the brand color to the closest 3% of pixels (lower is better).

    Using only the closest pixels keeps the score independent of how large the
    product appears, as long as it fills at least 3% of the frame.
    """
    target = _to_lab(tuple(int(hex_color[i : i + 2], 16) for i in (1, 3, 5)))
    small = image.convert("RGB").resize((96, 96))
    distances = sorted(
        distance
        for count, rgb in small.getcolors(maxcolors=96 * 96)
        for distance in [math.dist(_to_lab(rgb), target)] * count
    )
    closest = distances[: len(distances) * 3 // 100]
    return round(sum(closest) / len(closest), 1)

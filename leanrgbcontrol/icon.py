"""App icon: a glowing keycap in the current colour on a dark rounded tile.

The same image is used for the tray icon, the window title bar and the taskbar.
"""
from PIL import Image, ImageDraw, ImageFilter

_S = 256  # drawn at 256 px, downsampled for smaller sizes (smooth edges)


def _shade(rgb, f):
    return tuple(max(0, min(255, int(c * f))) for c in rgb)


def make_icon(rgb, size=64, dimmed=False):
    if dimmed:
        rgb = (110, 110, 118)
    img = Image.new("RGBA", (_S, _S), (0, 0, 0, 0))

    # dark tile
    tile = ImageDraw.Draw(img)
    tile.rounded_rectangle((8, 8, _S - 8, _S - 8), radius=56, fill=(26, 27, 31, 255), outline=(70, 72, 80, 255), width=6)

    # soft glow in the key colour
    glow = Image.new("RGBA", (_S, _S), (0, 0, 0, 0))
    ImageDraw.Draw(glow).rounded_rectangle((52, 70, 204, 206), radius=40, fill=rgb + (200 if not dimmed else 60,))
    glow = glow.filter(ImageFilter.GaussianBlur(22))
    img.alpha_composite(glow)

    d = ImageDraw.Draw(img)
    # keycap: darker skirt, then the top face, then a highlight
    d.rounded_rectangle((60, 74, 196, 198), radius=30, fill=_shade(rgb, 0.55) + (255,))
    d.rounded_rectangle((60, 60, 196, 176), radius=30, fill=rgb + (255,))
    d.rounded_rectangle((80, 74, 176, 92), radius=9, fill=(255, 255, 255, 90))

    return img.resize((size, size), Image.LANCZOS)


def save_ico(path, rgb=(0x00, 0x4D, 0xFF)):
    big = make_icon(rgb, 256)
    big.save(path, format="ICO", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])

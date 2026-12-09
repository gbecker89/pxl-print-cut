"""Generate crisp 1024x1024 PNG, macOS .icns, and Windows .ico app icons for PXL Print & Cut."""

from __future__ import annotations

import platform
import shutil
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
ASSETS.mkdir(parents=True, exist_ok=True)


def render_icon(size: int = 1024) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # macOS-style rounded squircle with margin
    pad = int(size * 0.085)
    box = [pad, pad, size - pad, size - pad]
    radius = int(size * 0.19)

    # Base gradient fill via vertical stripes clipped to rounded rect
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle(box, radius=radius, fill=255)

    grad = Image.new("RGBA", (size, size), (0, 0, 0, 255))
    gd = ImageDraw.Draw(grad)
    top_rgb = (24, 52, 128)
    bot_rgb = (13, 21, 42)
    for y in range(pad, size - pad):
        t = (y - pad) / max(1, (size - 2 * pad))
        r = int(top_rgb[0] * (1 - t) + bot_rgb[0] * t)
        g = int(top_rgb[1] * (1 - t) + bot_rgb[1] * t)
        b = int(top_rgb[2] * (1 - t) + bot_rgb[2] * t)
        gd.line([(pad, y), (size - pad, y)], fill=(r, g, b, 255))
    img.paste(grad, (0, 0), mask)
    draw = ImageDraw.Draw(img)

    # Subtle outer border highlight
    draw.rounded_rectangle(box, radius=radius, outline=(96, 165, 250, 95), width=max(4, size // 128))

    # 4 cyan registration L-marks inside corners
    m = int(size * 0.19)
    arm = int(size * 0.115)
    thick = max(8, int(size * 0.024))
    cyan = (34, 211, 238, 255)
    # Top-left
    draw.rectangle([m, m, m + arm, m + thick], fill=cyan)
    draw.rectangle([m, m, m + thick, m + arm], fill=cyan)
    # Top-right
    draw.rectangle([size - m - arm, m, size - m, m + thick], fill=cyan)
    draw.rectangle([size - m - thick, m, size - m, m + arm], fill=cyan)
    # Bottom-left
    draw.rectangle([m, size - m - thick, m + arm, size - m], fill=cyan)
    draw.rectangle([m, size - m - arm, m + thick, size - m], fill=cyan)
    # Bottom-right
    draw.rectangle([size - m - arm, size - m - thick, size - m, size - m], fill=cyan)
    draw.rectangle([size - m - thick, size - m - arm, size - m, size - m], fill=cyan)

    # Center dashed/solid cut ring
    ring_pad = int(size * 0.255)
    draw.ellipse(
        [ring_pad, ring_pad, size - ring_pad, size - ring_pad],
        fill=(37, 99, 235, 230),
        outline=(255, 255, 255, 235),
        width=max(6, int(size * 0.016)),
    )

    # Bold "PXL" centered
    font = None
    for fpath in (
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
    ):
        if Path(fpath).exists():
            try:
                font = ImageFont.truetype(fpath, int(size * 0.21))
                break
            except Exception:
                pass
    if font is None:
        font = ImageFont.load_default()

    text = "PXL"
    tb = draw.textbbox((0, 0), text, font=font)
    tw, th = tb[2] - tb[0], tb[3] - tb[1]
    tx = (size - tw) / 2 - tb[0]
    ty = (size - th) / 2 - tb[1] - int(size * 0.01)
    draw.text((tx, ty), text, fill=(255, 255, 255, 255), font=font)

    return img


def main() -> None:
    png_path = ASSETS / "icon.png"
    ico_path = ASSETS / "icon.ico"
    icns_path = ASSETS / "icon.icns"

    base = render_icon(1024)
    base.save(png_path, format="PNG")
    base.save(
        ico_path,
        format="ICO",
        sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    print(f"Wrote {png_path} and {ico_path}")

    if platform.system() == "Darwin" and shutil.which("iconutil"):
        iconset = ASSETS / "icon.iconset"
        if iconset.exists():
            shutil.rmtree(iconset)
        iconset.mkdir()
        for px in (16, 32, 128, 256, 512):
            base.resize((px, px), Image.LANCZOS).save(iconset / f"icon_{px}x{px}.png")
            base.resize((px * 2, px * 2), Image.LANCZOS).save(iconset / f"icon_{px}x{px}@2x.png")
        subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(icns_path)], check=True)
        shutil.rmtree(iconset)
        print(f"Wrote {icns_path}")


if __name__ == "__main__":
    main()

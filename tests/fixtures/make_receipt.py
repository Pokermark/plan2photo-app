"""Generate the synthetic Gulf Coast building-supply receipt used by the OCR tests.

    .venv/bin/python tests/fixtures/make_receipt.py
Pure SAMPLE data (fictional store, phone 555 number).
"""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

OUT = Path(__file__).resolve().parent / "gulf_coast_lumber_receipt.png"
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"

LINES = [
    ("GULF COAST LUMBER & SUPPLY", "bold", "c"),
    ("1420 Pass Road, Gulfport, MS 39501", "", "c"),
    ("(228) 555-0142", "", "c"),
    ("", "", "l"),
    ("Date: 12/09/2026      Time: 07:42 AM", "", "l"),
    ("Register 3            Cashier: TINA", "", "l"),
    ("Job/PO: BILOXI RETAIL", "", "l"),
    ("-" * 38, "", "l"),
    ("2X4X8 SYP #2 STUD", "", "l"),
    ("   24 @ 4.28                  102.72", "", "l"),
    ("1/2 CDX PLYWOOD 4X8", "", "l"),
    ("   10 @ 38.95                 389.50", "", "l"),
    ("2X10X16 SYP #2", "", "l"),
    ("   6 @ 21.40                  128.40", "", "l"),
    ("16D FRAMING NAILS 50LB         79.99", "", "l"),
    ("-" * 38, "", "l"),
    ("SUBTOTAL                      700.61", "", "l"),
    ("SALES TAX 7.000%               49.04", "", "l"),
    ("TOTAL                       $749.65", "bold", "l"),
    ("", "", "l"),
    ("VISA ************4417         749.65", "", "l"),
    ("", "", "l"),
    ("THANK YOU FOR YOUR BUSINESS", "", "c"),
]


def main() -> Path:
    W, size, pad = 760, 26, 40
    f, fb = ImageFont.truetype(FONT, size), ImageFont.truetype(BOLD, size)
    H = pad * 2 + len(LINES) * int(size * 1.55)
    img = Image.new("RGB", (W, H), (250, 248, 240))
    d = ImageDraw.Draw(img)
    y = pad
    for text, style, align in LINES:
        font = fb if style == "bold" else f
        w = d.textlength(text, font=font)
        x = (W - w) / 2 if align == "c" else pad
        d.text((x, y), text, fill=(30, 30, 35), font=font)
        y += int(size * 1.55)
    img = img.rotate(0.8, expand=True, fillcolor=(205, 200, 190)).filter(ImageFilter.GaussianBlur(0.6))
    img.save(OUT)
    return OUT


if __name__ == "__main__":
    print(main())

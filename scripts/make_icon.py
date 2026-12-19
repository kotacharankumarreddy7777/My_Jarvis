"""Generates assets/jarvis.ico (black, cyan reactor) with Pillow. Run by the release workflow."""
from pathlib import Path
from PIL import Image, ImageDraw

SIZES = [16, 24, 32, 48, 64, 128, 256]
img = Image.new("RGBA", (512, 512), (0, 0, 0, 255))
d = ImageDraw.Draw(img)
cyan, blue = (39, 217, 255, 255), (21, 101, 255, 255)
d.ellipse((24, 24, 488, 488), outline=cyan, width=18)
d.ellipse((90, 90, 422, 422), outline=blue, width=14)
for a in range(0, 360, 45):
    d.arc((140, 140, 372, 372), a, a + 25, fill=cyan, width=12)
d.ellipse((206, 206, 306, 306), fill=cyan)
out = Path(__file__).resolve().parent.parent / "assets"
out.mkdir(exist_ok=True)
img.save(out / "jarvis.ico", sizes=[(s, s) for s in SIZES])
print("wrote", out / "jarvis.ico")

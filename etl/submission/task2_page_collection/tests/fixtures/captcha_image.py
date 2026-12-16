"""Synthetic wiring sample derived from the installed MIT-licensed solver patterns.

This is NOT an independent CAPTCHA accuracy dataset or an Amazon response.
"""
import ast
from io import BytesIO
import json
from pathlib import Path
import zlib


def sample_png():
    import amazoncaptcha
    from PIL import Image
    from amazoncaptcha.utils import cut_the_white
    glyphs = []
    for char in "ABCEFG":
        patterns = json.loads((Path(amazoncaptcha.__file__).parent / "training_data" / (char + ".json")).read_text())
        chosen = None
        for encoded in patterns:
            bits = zlib.decompress(ast.literal_eval(encoded))
            for width in range(14, 34):
                if len(bits) % width or not 20 <= len(bits) // width <= 50:
                    continue
                image = Image.new("L", (width, len(bits) // width), 255)
                image.putdata([0 if b == 49 else 255 for b in bits])
                if (cut_the_white(image).size == image.size
                        and all(any(image.getpixel((x, y)) == 0 for y in range(image.height)) for x in range(width))):
                    chosen = image
                    break
            if chosen is not None:
                break
        if chosen is None:
            raise ValueError("installed_solver_patterns_cannot_build_synthetic_fixture")
        glyphs.append(chosen)
    canvas = Image.new("RGB", (sum(i.width + 6 for i in glyphs) + 6, 60), "white")
    x = 6
    for image in glyphs:
        canvas.paste(image, (x, 5))
        x += image.width + 6
    stream = BytesIO()
    canvas.save(stream, format="PNG")
    return stream.getvalue()

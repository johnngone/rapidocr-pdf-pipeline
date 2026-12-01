"""Regenerate public logo assets from the sanitized source SVG, entirely offline."""

import base64
import io
import json
import os
from pathlib import Path
import xml.etree.ElementTree as ET

from PIL import Image
from playwright.sync_api import sync_playwright


def main():
    root = Path(__file__).resolve().parents[1]
    source = root / "assets/branding/logo-source.svg"
    target = root / "src/folderocr/static"
    ns = "http://www.w3.org/2000/svg"
    ET.register_namespace("", ns)
    svg = ET.fromstring(source.read_text(encoding="utf-8"))
    tags = {"svg", "title", "g", "path", "rect"}
    attrs = {
        "width",
        "height",
        "viewBox",
        "role",
        "aria-labelledby",
        "id",
        "fill",
        "transform",
        "d",
        "x",
        "y",
        "rx",
    }
    for element in svg.iter():
        if (
            element.tag not in {f"{{{ns}}}{tag}" for tag in tags}
            or not set(element.attrib) <= attrs
        ):
            raise ValueError("Source SVG contains unsupported elements or metadata")
    # Preserve the source canvas; tighten runtime framing for small icon sizes.
    svg.set("viewBox", "45 45 510 510")
    ET.indent(svg)
    content = ET.tostring(svg, encoding="unicode") + "\n"
    (target / "logo.svg").write_text(content, encoding="utf-8", newline="\n")
    with sync_playwright() as playwright:
        launch = {"headless": True}
        if os.getenv("OCR_BROWSER"):
            launch["executable_path"] = os.environ["OCR_BROWSER"]
        browser = playwright.chromium.launch(**launch)
        page = browser.new_page()
        png = page.evaluate(
            """async svg => {
          const image = new Image();
          image.src = 'data:image/svg+xml;base64,' + btoa(svg);
          await image.decode();
          const canvas = document.createElement('canvas');
          canvas.width = canvas.height = 1024;
          canvas.getContext('2d').drawImage(image, 0, 0, 1024, 1024);
          return canvas.toDataURL('image/png').split(',')[1];
        }""",
            content,
        )
        browser.close()
    with Image.open(io.BytesIO(base64.b64decode(png))) as rendered:
        image = rendered.convert("RGBA")
    for name, size in {
        "favicon-16x16.png": 16,
        "favicon-32x32.png": 32,
        "apple-touch-icon.png": 180,
        "icon-192.png": 192,
        "icon-512.png": 512,
    }.items():
        icon = image.resize((size, size), Image.Resampling.LANCZOS)
        if name == "apple-touch-icon.png":
            background = Image.new("RGBA", icon.size, "white")
            background.alpha_composite(icon)
            icon = background.convert("RGB")
        icon.save(target / name)
    image.save(target / "favicon.ico", sizes=[(16, 16), (32, 32), (48, 48), (64, 64)])
    (target / "site.webmanifest").write_text(
        json.dumps(
            {
                "name": "RapidOCR PDF Pipeline",
                "short_name": "RapidOCR",
                "start_url": "/",
                "display": "standalone",
                "background_color": "#ffffff",
                "theme_color": "#ffffff",
                "icons": [
                    {
                        "src": f"/static/icon-{size}.png",
                        "sizes": f"{size}x{size}",
                        "type": "image/png",
                    }
                    for size in (192, 512)
                ],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
        newline="\n",
    )
    print("Generated logo, SVG/ICO/PNG favicons, touch icon and web manifest.")


if __name__ == "__main__":
    main()

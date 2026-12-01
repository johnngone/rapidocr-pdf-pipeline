`logo-source.svg` is the sanitized source artwork, with the original geometry
and canvas preserved. Comments and identifying metadata have been removed.

`src/folderocr/static/logo.svg` preserves the source framing and proportions.
Square icons center the artwork without stretching or cropping it. The generator
also updates asset versions in the header, favicon links and web manifest so
browsers load the regenerated images.
Run `python tools/prepare_branding.py` with the development dependencies and
Playwright Chromium installed to regenerate all public assets offline.
`OCR_BROWSER` can select an existing Chromium browser.

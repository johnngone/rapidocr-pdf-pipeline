`logo-source.svg` is the sanitized source artwork, with the original geometry
and canvas preserved. Comments and identifying metadata have been removed.

`src/folderocr/static/logo.svg` has tighter framing for the header and favicons.
Run `python tools/prepare_branding.py` with the development dependencies and
Playwright Chromium installed to regenerate all public assets offline.
`OCR_BROWSER` can select an existing Chromium browser.

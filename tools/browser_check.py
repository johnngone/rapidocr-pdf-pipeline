"""Synthetic desktop/mobile acceptance. Screenshots stay in ignored artifacts."""

import os
from pathlib import Path
import socket
import tempfile
import threading
import time

import pymupdf as fitz
from playwright.sync_api import sync_playwright
import uvicorn

from folderocr.config import Paths
from folderocr.db import Database
from folderocr.files import fingerprint
from folderocr.web import create_app
from folderocr.worker import process_job


def main():
    artifacts = Path("artifacts").absolute()
    artifacts.mkdir(exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="browser-", dir=artifacts))
    paths = Paths(root)
    paths.initialize()
    source = paths.input / "synthetic.pdf"
    doc = fitz.open()
    for number in range(2):
        page = doc.new_page(width=420, height=594)
        page.insert_text((30, 50), f"RAILWAY INSPECTION PAGE {number + 1}", fontsize=18)
        page.insert_text((30, 100), "Brake valve and piping", fontsize=14)
        page.insert_text((350, 400), "VERTICAL LABEL", fontsize=12, rotate=90)
        page.draw_rect((50, 160, 300, 350), color=(0, 0, 0))
    doc.save(source)
    doc.close()
    db = Database(paths.data / "state.sqlite3")
    job = db.enqueue(source, source.name, fingerprint(source))
    process_job(job["id"], paths)
    app = create_app(paths, background=False)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(app, log_level="warning", timeout_graceful_shutdown=2)
    )
    thread = threading.Thread(
        target=server.run, kwargs={"sockets": [sock]}, daemon=True
    )
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("Dashboard did not start")
        time.sleep(0.1)
    try:
        with sync_playwright() as p:
            launch = {"headless": True}
            if os.getenv("OCR_BROWSER"):
                launch["executable_path"] = os.environ["OCR_BROWSER"]
            browser = p.chromium.launch(**launch)
            errors = []
            for width, height, mode in [(1440, 1000, "desktop"), (390, 844, "mobile")]:
                page = browser.new_page(viewport={"width": width, "height": height})
                page.on("pageerror", lambda e: errors.append(str(e)))
                base = f"http://127.0.0.1:{port}"
                page.goto(base)
                page.wait_for_selector('#connection:text("Live")')
                page.get_by_role("button", name="Pause queue").click()
                page.get_by_role("button", name="Resume queue").wait_for()
                page.get_by_role("button", name="Resume queue").click()
                page.get_by_role("button", name="Pause queue").wait_for()
                page.goto(base + "/history")
                page.wait_for_selector(".job")
                assert page.locator(".job").count() == 1
                page.screenshot(path=str(root / f"{mode}-history.png"), full_page=True)
                page.goto(base + "/settings")
                page.wait_for_selector("[name=cpu_threads]")
                page.locator("[name=cpu_threads]").fill("3")
                page.get_by_role("button", name="Save settings", exact=True).click()
                page.wait_for_selector('#notice:text("Settings saved.")')
                assert db.settings().resources.cpu_threads == 3
                page.locator("#profile-picker").select_option("compact-grayscale")
                assert page.locator("[name=codec]").input_value() == "jpeg"
                page.screenshot(path=str(root / f"{mode}-settings.png"), full_page=True)
                page.goto(base + "/review/" + job["id"])
                page.wait_for_selector("#text-pane text", state="attached")
                page.locator("#boxes").check()
                page.locator("#overlay").check()
                page.locator("#next").click()
                page.wait_for_function(
                    "document.querySelector('#page-text').textContent.includes('PAGE 2')"
                )
                page.locator("#rotate").click()
                page.locator("#rotate").click()
                if mode == "mobile":
                    page.locator("[data-pane=text-side]").click()
                assert page.locator("#text-pane").is_visible()
                page.locator("#preview").click()
                page.wait_for_selector("#preview-images img", timeout=30000)
                assert page.locator("#preview-images img").count() == 2
                page.screenshot(path=str(root / f"{mode}-review.png"), full_page=True)
                assert page.evaluate(
                    "document.documentElement.scrollWidth <= innerWidth+1"
                ), "Horizontal page overflow"
                page.close()
            browser.close()
            assert not errors, errors
        print(
            "Browser acceptance passed: desktop/mobile, live events, settings persistence, page review, preview."
        )
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        sock.close()


if __name__ == "__main__":
    main()

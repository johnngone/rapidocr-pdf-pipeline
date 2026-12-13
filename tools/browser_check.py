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

from folderocr import __version__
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
                assert page.locator(".job").inner_text().find("PDF size: ") >= 0
                assert (
                    db.get(job["id"])["output_bytes"]
                    == Path(db.get(job["id"])["outputs"]["pdf"]).stat().st_size
                )
                clear = page.locator("#clear-history")
                assert (
                    clear.bounding_box()["y"]
                    >= page.locator("header").bounding_box()["y"]
                    + page.locator("header").bounding_box()["height"]
                    + 12
                )
                clear.click()
                assert "Confirm delete" in clear.text_content()
                assert (
                    clear.evaluate("e => getComputedStyle(e).backgroundColor")
                    == "rgb(170, 0, 0)"
                )
                page.wait_for_function(
                    "document.querySelector('#clear-history').textContent === 'Clear history'"
                )
                assert page.locator(".job").count() == 1
                page.screenshot(path=str(root / f"{mode}-history.png"), full_page=True)
                page.goto(base + "/settings")
                page.wait_for_selector("[name=cpu_threads]")
                folder_profile = page.get_by_label("Folder OCR profile")
                if mode == "desktop":
                    assert folder_profile.input_value() == ""
                folder_profile.select_option("medium-detailed")
                assert page.locator("[name=management]").input_value() in {
                    "auto",
                    "manual",
                }
                page.locator("[name=management]").select_option("auto")
                assert page.locator("[name=ocr_workers]").is_disabled()
                assert page.locator("[name=compression_workers]").is_disabled()
                page.locator("[name=management]").select_option("manual")
                assert page.locator("[name=ocr_workers]").is_enabled()
                page.locator("[name=cpu_threads]").fill("4")
                page.locator("[name=ocr_workers]").fill("3")
                page.locator("[name=compression_workers]").fill("2")
                page.locator("[name=concurrency]").fill("2")
                assert page.locator("#file-override-label").is_hidden()
                assert page.locator("#file-custom").is_visible()
                page.locator('[data-file-field="save_text"]').uncheck()
                page.locator('[data-file-field="save_json"]').uncheck()
                original_rule = page.locator('#file-rules [data-rule="originals"]')
                original_rule.locator('[data-file-field="destination"]').select_option(
                    "output"
                )
                original_rule.locator('[data-file-field="filename"]').fill(
                    "source_{date}_{name}"
                )
                page.wait_for_function(
                    "document.querySelector('#naming-preview').textContent.includes('source_')"
                )
                page.get_by_role("button", name="Save settings", exact=True).click()
                page.wait_for_selector('#notice:text("Settings saved.")')
                assert page.locator("header #notice").count() == 1
                assert (
                    page.locator("section#naming > h2").inner_text()
                    == "File Management"
                )
                assert page.locator("section#naming > legend").count() == 0
                assert not db.settings().files.ocr.save_text
                assert not db.settings().files.ocr.save_json
                assert db.settings().resources.ocr_workers == 3
                assert db.settings().resources.compression_workers == 2
                assert db.settings().resources.cpu_threads == 4
                assert db.settings().resources.concurrency == 2
                assert db.settings().folder_profile == "medium-detailed"
                page.reload()
                page.wait_for_selector("[name=cpu_threads]")
                assert folder_profile.input_value() == "medium-detailed"
                for key, value in {
                    "cpu_threads": "4",
                    "ocr_workers": "3",
                    "compression_workers": "2",
                    "concurrency": "2",
                }.items():
                    control = page.locator(f"[name={key}]")
                    assert control.is_enabled() and control.input_value() == value
                assert db.settings().files.originals.filename == "source_{date}_{name}"
                assert (
                    page.locator(
                        "#profile-picker, [name=ocr_dpi], [name=image_dpi]"
                    ).count()
                    == 0
                )
                page.screenshot(path=str(root / f"{mode}-settings.png"), full_page=True)
                page.goto(base)
                page.wait_for_selector("[name=ocr_dpi]")
                assert page.locator('nav [aria-current="page"]').inner_text() == "Home"
                assert page.locator("header > a").count() == 0
                assert page.get_by_role("heading", name="Home", exact=True).count() == 0
                assert page.locator("[name=cpu_threads], #settings-form").count() == 0
                page.locator("#profile-picker").select_option("small-standard")
                original_rule = page.locator('#file-rules [data-rule="originals"]')
                page.locator("#file-override").uncheck()
                assert original_rule.locator(
                    '[data-file-field="filename"]'
                ).is_disabled()
                assert (
                    original_rule.locator('[data-file-field="filename"]').input_value()
                    == "source_{date}_{name}"
                )
                assert page.locator("#file-custom").is_hidden()
                assert (
                    page.locator("#naming legend").first.inner_text()
                    == "File Management"
                )
                page.locator("#file-override").check()
                assert page.locator("#file-custom").is_visible()
                assert not page.locator('[data-file-field="save_text"]').is_checked()
                page.locator('[data-file-field="save_text"]').check()
                assert original_rule.locator(
                    '[data-file-field="filename"]'
                ).is_enabled()
                page.locator("#naming summary").click()
                assert page.locator("#naming-sample").is_visible()
                original_rule.locator('[data-file-field="filename"]').fill(
                    "private_{name}"
                )
                page.wait_for_function(
                    "document.querySelector('#naming-preview').textContent.includes('private_document.pdf')"
                )
                original_rule.locator('[data-file-field="filename"]').fill("{missing}")
                page.wait_for_selector("#naming-preview.error")
                original_rule.locator('[data-file-field="filename"]').fill(
                    "private_{name}"
                )
                page.wait_for_function(
                    "!document.querySelector('#naming-preview').classList.contains('error')"
                )
                page.locator("#file-override").uncheck()
                original = db.profiles()["small-standard"]["ocr_dpi"]
                assert page.locator("#save-profile").inner_text() == "Save Current"
                assert page.locator("#save-new").inner_text() == "Save New"
                dpi = "420" if mode == "desktop" else "480"
                page.locator("[name=ocr_dpi]").fill(str(original + 1))
                assert (
                    page.locator("#profile-picker option:checked")
                    .inner_text()
                    .endswith(" - modified")
                )
                assert (
                    page.locator("#profile-picker").evaluate(
                        "e => getComputedStyle(e).fontStyle"
                    )
                    == "italic"
                )
                assert page.locator("#reset-profile").is_enabled()
                page.locator("#reset-profile").click()
                assert page.locator("[name=ocr_dpi]").input_value() == str(original)
                assert page.locator("#reset-profile").is_disabled()
                assert (
                    not page.locator("#profile-picker option:checked")
                    .inner_text()
                    .endswith(" - modified")
                )
                assert page.locator("#save-profile").is_disabled()
                page.locator("[name=ocr_dpi]").fill(dpi)
                page.locator("[name=image_dpi]").fill("150")
                assert page.locator("#save-profile").is_enabled()
                payload = Path(db.get(job["id"])["archive"]).read_bytes()
                page.locator("#files").set_input_files(
                    {
                        "name": f"browse-{mode}.pdf",
                        "mimeType": "application/pdf",
                        "buffer": payload,
                    }
                )
                pending_uploads = []
                page.route("**/api/upload", lambda route: pending_uploads.append(route))
                page.locator("#upload-submit").click()
                page.wait_for_function(
                    "document.querySelector('#files').disabled && document.querySelector('#upload-submit').disabled"
                )
                page.locator("#upload").evaluate("form => form.requestSubmit()")
                assert len(pending_uploads) == 1
                pending_uploads.pop().continue_()
                page.unroute("**/api/upload")
                page.wait_for_selector('#upload-message:text("1 queued")')
                page.wait_for_function(
                    "!document.querySelector('#files').disabled && document.querySelector('#upload-progress').hidden"
                )
                queued = next(
                    j for j in db.jobs() if j["relative"] == f"browse-{mode}.pdf"
                )
                assert (
                    queued["profile"]["ocr_dpi"] == int(dpi)
                    and queued["image_dpi"] == 150
                )
                assert queued["resources"]["cpu_threads"] == 4
                assert (
                    queued["file_rules"]["originals"]["filename"]
                    == "source_{date}_{name}"
                )
                assert db.profiles()["small-standard"]["ocr_dpi"] == original
                page.locator("#files").set_input_files(
                    [
                        {
                            "name": f"partial-{mode}.pdf",
                            "mimeType": "application/pdf",
                            "buffer": payload,
                        },
                        {
                            "name": "unsupported.bin",
                            "mimeType": "application/octet-stream",
                            "buffer": b"invalid",
                        },
                    ]
                )
                page.locator("#upload-submit").click()
                page.wait_for_function(
                    "document.querySelector('#upload-message').textContent.includes('unsupported.bin') && !document.querySelector('#files').disabled"
                )
                assert page.locator("#files").evaluate(
                    "input => [...input.files].map(file => file.name)"
                ) == ["unsupported.bin"]
                assert page.locator("#upload-progress").is_hidden()
                page.locator("#save-profile").click()
                page.wait_for_selector('#notice:text("Profile saved.")')
                assert db.profiles()["small-standard"]["ocr_dpi"] == int(dpi)
                assert page.locator("#save-profile").is_disabled()
                assert (
                    not page.locator("#profile-picker option:checked")
                    .inner_text()
                    .endswith(" - modified")
                )
                page.locator("#profile-picker").select_option("compact-grayscale")
                assert page.locator("[name=codec]").input_value() == "jpeg"
                page.locator("[name=color]").select_option("palette64")
                page.locator("[name=codec]").select_option("jpeg")
                assert page.locator("[name=jpeg_quality]").is_enabled()
                assert page.locator("[name=jpeg2000_ratio]").is_disabled()
                page.locator("[name=codec]").select_option("jpeg2000")
                assert page.locator("[name=jpeg_quality]").is_disabled()
                assert page.locator("[name=jpeg2000_ratio]").is_enabled()
                page.locator("[name=jpeg2000_ratio]").fill("200")
                page.locator("[name=output_dpi]").fill("")
                assert db.settings().resources.cpu_threads == 4
                page.locator("#save-new").click()
                assert page.locator("#save-new").is_hidden()
                page.get_by_placeholder("Profile name").fill(mode + " profile")
                page.get_by_placeholder("Profile name").press("Enter")
                page.wait_for_function(
                    "name => document.querySelector('#profile-picker').selectedOptions[0].textContent === name",
                    arg=mode + " profile",
                )
                saved_id = page.locator("#profile-picker").input_value()
                assert db.profiles()[saved_id]["output_dpi"] is None
                assert db.profiles()[saved_id]["jpeg2000_ratio"] == 200
                page.wait_for_function(
                    "() => document.querySelector('#new-profile-name').hidden"
                )
                page.reload()
                page.wait_for_selector("[name=ocr_dpi]")
                assert page.locator("#profile-picker").input_value() == saved_id
                saved_dpi = db.profiles()[saved_id]["ocr_dpi"]
                page.locator("[name=ocr_dpi]").fill(str(saved_dpi + 1))
                page.get_by_role("link", name="History", exact=True).click()
                page.get_by_role("link", name="Home", exact=True).click()
                page.wait_for_selector("[name=ocr_dpi]")
                assert page.locator("#profile-picker").input_value() == saved_id
                assert page.locator("[name=ocr_dpi]").input_value() == str(saved_dpi)
                assert (
                    not page.locator("#profile-picker option:checked")
                    .inner_text()
                    .endswith(" - modified")
                )
                assert db.settings().resources.cpu_threads == 4
                page.locator("#rename-profile").click()
                assert page.locator("#rename-profile").is_hidden()
                page.locator("#rename-name").fill(mode + " renamed")
                page.locator("#rename-name").press("Enter")
                page.wait_for_function(
                    "name => document.querySelector('#profile-picker').selectedOptions[0].textContent === name",
                    arg=mode + " renamed",
                )
                assert db.profiles()[saved_id]["name"] == mode + " renamed"
                page.locator("#rename-profile").click()
                page.locator("#rename-name").fill("Discard this name")
                page.locator("#rename-cancel").click()
                assert db.profiles()[saved_id]["name"] == mode + " renamed"
                page.locator("#delete-profile").click()
                assert (
                    "Confirm delete (2s)"
                    == page.locator("#delete-profile").inner_text()
                )
                assert "confirming" in page.locator("#delete-profile").get_attribute(
                    "class"
                )
                page.wait_for_function(
                    "document.querySelector('#delete-profile').textContent === 'Delete'",
                    timeout=4000,
                )
                assert saved_id in db.profiles()
                transfer = page.evaluate_handle(
                    "([data,name]) => { const d = new DataTransfer(); d.items.add(new File([new Uint8Array(data)], name, {type:'application/pdf'})); return d; }",
                    [list(payload), f"drop-{mode}.pdf"],
                )
                page.locator("#drop-zone").dispatch_event(
                    "dragover", {"dataTransfer": transfer}
                )
                assert "dragging" in page.locator("#drop-zone").get_attribute("class")
                page.locator("#drop-zone").dispatch_event(
                    "drop", {"dataTransfer": transfer}
                )
                assert (
                    page.locator("#files").evaluate("e => e.files[0].name")
                    == f"drop-{mode}.pdf"
                )
                page.locator("#upload-submit").click()
                page.wait_for_selector('#upload-message:text("1 queued")')
                queued = next(
                    j for j in db.jobs() if j["relative"] == f"drop-{mode}.pdf"
                )
                assert (
                    queued["profile_id"] == saved_id
                    and queued["resources"]["cpu_threads"] == 4
                )
                assert (
                    page.locator("#drop-zone").evaluate(
                        "e => getComputedStyle(e).borderRadius"
                    )
                    == "0px"
                )
                assert page.locator("footer").count() == 0
                assert (
                    page.locator("header #version").get_attribute("href")
                    == "https://github.com/johnngone/rapidocr-pdf-pipeline"
                )
                assert page.locator(".header-status").evaluate(
                    "e => [...e.children].filter(n => n.id !== 'notice').map(n => n.textContent).join(' ')"
                ).replace("\n", " ").split() == ["Live", "·", f"v{__version__}"]
                assert page.locator(".home-layout > * > h2").all_text_contents() == [
                    "Upload",
                    "Profile",
                    "Queue",
                ]
                assert page.locator("select:enabled").evaluate_all(
                    "items => items.every(e => getComputedStyle(e).backgroundColor === 'rgb(255, 255, 255)')"
                )
                assert page.evaluate(
                    "document.documentElement.scrollWidth <= innerWidth+1"
                )
                if mode == "desktop":
                    assert page.evaluate(
                        "document.documentElement.scrollHeight <= innerHeight+1"
                    )
                    bounds = [
                        page.locator(selector).bounding_box()
                        for selector in ["#upload", "#profile-panel", "#queue-panel"]
                    ]
                    assert bounds[0]["x"] < bounds[1]["x"] < bounds[2]["x"]
                    assert max(b["y"] for b in bounds) - min(b["y"] for b in bounds) < 2
                    assert page.locator("#profile-panel").evaluate(
                        "e => e.scrollHeight > e.clientHeight"
                    )
                    assert page.locator("#queue-panel #upload-submit").is_visible()
                    headings = page.locator(".home-layout > * > h2").all()
                    assert (
                        max(h.bounding_box()["y"] for h in headings)
                        - min(h.bounding_box()["y"] for h in headings)
                        < 2
                    )
                    upload = page.locator("#upload-submit").bounding_box()
                    pause = page.locator("#pause").bounding_box()
                    assert (
                        abs(upload["y"] - pause["y"]) < 2 and upload["x"] < pause["x"]
                    )
                else:
                    assert (
                        page.locator("#upload").bounding_box()["y"]
                        < page.locator("#profile-panel").bounding_box()["y"]
                        < page.locator("#queue-panel").bounding_box()["y"]
                    )
                page.screenshot(path=str(root / f"{mode}-home.png"), full_page=True)
                page.locator("#clear-queue").click()
                page.locator("#clear-queue").click()
                page.wait_for_function(
                    "document.querySelector('#notice').textContent.includes('jobs cleared')"
                )
                assert db.get(queued["id"]) is None
                assert Path(queued["source"]).exists()
                page.get_by_role("button", name="Resume queue").wait_for()
                page.get_by_role("button", name="Resume queue").click()
                page.get_by_role("button", name="Pause queue").wait_for()
                page.locator("#delete-profile").click()
                page.locator("#delete-profile").click()
                page.wait_for_function(
                    "id => document.querySelector('#profile-picker').value !== id",
                    arg=saved_id,
                )
                assert saved_id not in db.profiles()
                assert (
                    db.settings().default_profile
                    == page.locator("#profile-picker").input_value()
                )
                page.goto(base + "/history?review=1")
                assert (
                    page.locator('nav [aria-current="page"]').inner_text() == "History"
                )
                failed_source = paths.input / f"retry-action-{mode}.pdf"
                failed_source.write_bytes(payload)
                failed = db.enqueue(
                    failed_source, failed_source.name, fingerprint(failed_source)
                )
                db.update(failed["id"], state="failed")
                page.evaluate("refresh()")
                pending_retries = []
                retry_url = f"**/api/jobs/{failed['id']}/retry"
                page.route(retry_url, lambda route: pending_retries.append(route))
                retry_button = page.locator(f'[data-job-action="{failed["id"]}:Retry"]')
                retry_button.click()
                page.evaluate("refresh()")
                assert retry_button.is_disabled()
                assert len(pending_retries) == 1
                pending_retries.pop().continue_()
                page.unroute(retry_url)
                page.wait_for_function(
                    "id => !document.querySelector(`[data-job-action='${id}:Retry']`)",
                    arg=failed["id"],
                )
                db.update(
                    failed["id"],
                    resource_paused=True,
                    stage="Paused after resource retries",
                    resource_retries=4,
                )
                page.goto(base + "/")
                resume = page.locator(f'[data-job-action="{failed["id"]}:Resume"]')
                resume.wait_for()
                resume.click()
                page.wait_for_function(
                    "id => !document.querySelector(`[data-job-action='${id}:Resume']`)",
                    arg=failed["id"],
                )
                assert not db.get(failed["id"])["resource_paused"]
                page.goto(base + "/review/" + job["id"])
                assert (
                    page.locator('nav [aria-current="page"]').inner_text() == "History"
                )
                page.wait_for_selector("#text-pane text", state="attached")
                page.locator("#boxes").check()
                page.locator("#overlay").check()
                assert page.locator("#source-pane .review-page").count() == 2
                page.locator("#source-page-2").evaluate(
                    "e => e.parentElement.scrollIntoView()"
                )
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
                db.update(job["id"], completed_pages=1, completed_page_numbers=[2])
                page.goto(base + "/review/" + job["id"])
                page.wait_for_selector("#text-page-2 text", state="attached")
                assert page.locator("#source-page-1").count() == 0
                assert page.locator("#page").input_value() == "2"
                db.update(job["id"], completed_pages=2, completed_page_numbers=[1, 2])
                page.close()
            browser.close()
            assert not errors, errors
        print(
            "Browser acceptance passed: desktop/mobile, drag/drop, browse, profile save/create/rename/delete, confirmation timeout, desktop panel scrolling, mobile flow, global resources, live events, review, preview."
        )
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        sock.close()


if __name__ == "__main__":
    main()

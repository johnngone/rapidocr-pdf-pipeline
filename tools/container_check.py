"""CPU-only, offline container smoke test. Requires running container named ocr."""

import json
import subprocess
import time
import urllib.request


BASE = "http://127.0.0.1:8080"


def get(path):
    with urllib.request.urlopen(BASE + path, timeout=10) as response:
        return json.load(response)


def main():
    deadline = time.monotonic() + 120
    while True:
        try:
            if get("/healthz")["ok"]:
                break
        except Exception:
            pass
        if time.monotonic() > deadline:
            raise RuntimeError("Container health check did not pass")
        time.sleep(2)
    code = "import io,sys; from PIL import Image,ImageDraw,ImageFont; im=Image.new('RGB',(1000,500),'white'); ImageDraw.Draw(im).text((40,100),'RAILWAY INSPECTION 12345',font=ImageFont.truetype('/app/src/folderocr/fonts/NotoSans-Regular.ttf',48),fill='black'); b=io.BytesIO(); im.save(b,'PNG'); sys.stdout.buffer.write(b.getvalue())"
    image = subprocess.check_output(
        ["docker", "exec", "ocr", "/opt/cpu/bin/python", "-c", code]
    )
    boundary = "ocr-synthetic-boundary"
    body = (
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="profile"\r\n\r\nsmall-standard\r\n--{boundary}\r\nContent-Disposition: form-data; name="files"; filename="synthetic.png"\r\nContent-Type: image/png\r\n\r\n'
        ).encode()
        + image
        + f"\r\n--{boundary}--\r\n".encode()
    )
    request = urllib.request.Request(
        BASE + "/api/upload",
        body,
        {"Content-Type": "multipart/form-data; boundary=" + boundary},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        result = json.load(response)
    assert not result["errors"], result["errors"]
    job = result["jobs"][0]
    # No internet is needed for the document job or bundled model loading.
    subprocess.run(["docker", "network", "disconnect", "bridge", "ocr"], check=True)
    # Port forwarding is unavailable after disconnect, so query via docker exec.
    deadline = time.monotonic() + 180
    while True:
        code = f"import urllib.request,sys; sys.stdout.buffer.write(urllib.request.urlopen('http://127.0.0.1:8080/api/jobs/{job['id']}').read())"
        j = json.loads(
            subprocess.check_output(
                ["docker", "exec", "ocr", "/opt/cpu/bin/python", "-c", code]
            )
        )
        if j["state"] == "failed":
            raise RuntimeError(j["error"])
        if j["state"] == "completed":
            break
        if time.monotonic() > deadline:
            raise RuntimeError("Document processing timed out")
        time.sleep(2)
    assert j["actual_device"] == "cpu" and j["fallback_reason"]
    assert j["outputs"] == {
        "pdf": "/output/synthetic.pdf",
        "text": "/output/synthetic.txt",
        "json": "/output/synthetic.json",
    }
    assert j["archive"] == "/originals/synthetic.original.png"
    code = f"import pathlib,json,hashlib; j=json.loads({json.dumps(json.dumps(j))}); p=pathlib.Path(j['archive']); assert hashlib.sha256(p.read_bytes()).hexdigest()==j['source_hash']; assert not pathlib.Path(j['source']).exists(); report=json.loads(pathlib.Path(j['outputs']['json']).read_text()); assert any('RAILWAY' in l['text'] for l in report['pages'][0]['lines']); print('Offline container OCR/archive passed')"
    subprocess.run(
        ["docker", "exec", "ocr", "/opt/cpu/bin/python", "-c", code], check=True
    )


if __name__ == "__main__":
    main()

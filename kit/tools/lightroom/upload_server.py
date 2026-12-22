import cgi
import hashlib
import html
import json
import os
import re
import shutil
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
INCOMING = ROOT / "incoming"
INCOMING.mkdir(parents=True, exist_ok=True)
META_PATH = INCOMING / "upload_meta.json"
HOST = os.environ.get("UPLOAD_HOST", "0.0.0.0")
PORT = int(os.environ.get("UPLOAD_PORT", "8791"))


def safe_name(name: str) -> str:
    name = os.path.basename(name or "upload.zip")
    name = re.sub(r"[^A-Za-z0-9._ -]+", "_", name).strip(" .") or "upload.zip"
    return name


def page(body: str, status: str = "200 OK") -> bytes:
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Golden Shadow Upload</title>
<style>
  body {{ font-family: Segoe UI, system-ui, sans-serif; background:#f4f5f7; color:#1c2430; margin:0; padding:40px; }}
  .card {{ max-width:720px; margin:0 auto; background:#fff; border:1px solid #d9dee7; border-radius:14px; padding:28px 32px; box-shadow:0 6px 24px rgba(20,30,50,.08); }}
  h1 {{ margin:0 0 6px; font-size:22px; }}
  p {{ color:#4a5568; line-height:1.5; }}
  form {{ margin-top:22px; display:flex; flex-direction:column; gap:16px; }}
  input[type=file] {{ padding:14px; border:2px dashed #b8c2d0; border-radius:10px; background:#fafbfd; }}
  button {{ align-self:flex-start; background:#1f6feb; color:#fff; border:0; border-radius:8px; padding:12px 22px; font-size:15px; cursor:pointer; }}
  button:hover {{ background:#1859c0; }}
  .ok {{ background:#e8f7ee; border:1px solid #a6dfbb; padding:14px 16px; border-radius:10px; margin:18px 0; }}
  .err {{ background:#fdecec; border:1px solid #f2b1b1; padding:14px 16px; border-radius:10px; margin:18px 0; }}
  code {{ background:#eef1f6; padding:2px 6px; border-radius:4px; word-break:break-all; }}
  a {{ color:#1f6feb; }}
  ul {{ padding-left:20px; }}
</style>
</head>
<body><div class="card">{body}</div></body></html>""".encode("utf-8")


def index_body(message: str = "", error: bool = False) -> str:
    existing = sorted(INCOMING.glob("*.zip"), key=lambda p: p.stat().st_mtime, reverse=True)
    listing = ""
    if existing:
        rows = "".join(
            f"<li><code>{html.escape(p.name)}</code> — {p.stat().st_size / 1048576:.2f} MB "
            f"({datetime.fromtimestamp(p.stat().st_mtime).strftime('%Y-%m-%d %H:%M:%S')})</li>"
            for p in existing
        )
        listing = f"<p>Already received:</p><ul>{rows}</ul>"
    banner = ""
    if message:
        cls = "err" if error else "ok"
        banner = f'<div class="{cls}">{html.escape(message)}</div>'
    return f"""
<h1>Golden Shadow Zip Upload</h1>
<p>Pick the golden shadow <code>.zip</code> file and upload it. It is saved locally under:</p>
<p><code>{html.escape(str(INCOMING))}</code></p>
{banner}
<form method="post" action="/upload" enctype="multipart/form-data">
  <input type="file" name="file" accept=".zip,application/zip" required>
  <button type="submit">Upload zip</button>
</form>
{listing}
"""


class Handler(BaseHTTPRequestHandler):
    server_version = "GoldenUpload/1.0"

    def _send(self, body: bytes, status: str = "200 OK", ctype: str = "text/html; charset=utf-8") -> None:
        self.send_response(int(status.split()[0]))
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            self._send(page(index_body()))
        elif path == "/health":
            self._send(json.dumps({"ok": True, "incoming": str(INCOMING)}).encode("utf-8"), ctype="application/json")
        else:
            self._send(page(index_body("Not found", error=True)), status="404 Not Found")

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path != "/upload":
            self._send(page(index_body("Not found", error=True)), status="404 Not Found")
            return
        ctype = self.headers.get("Content-Type", "")
        if "multipart/form-data" not in ctype.lower():
            self._send(page(index_body("Expected a multipart file upload.", error=True)), status="400 Bad Request")
            return
        try:
            form = cgi.FieldStorage(
                fp=self.rfile,
                headers=self.headers,
                environ={"REQUEST_METHOD": "POST", "CONTENT_TYPE": ctype},
            )
            if "file" not in form:
                raise ValueError("no file field in upload")
            field = form["file"]
            if isinstance(field, list):
                field = field[0]
            filename = safe_name(getattr(field, "filename", "") or "upload.zip")
            if not filename.lower().endswith(".zip"):
                raise ValueError("only .zip files are accepted")
            dst = INCOMING / filename
            if dst.exists():
                stem = dst.stem
                dst = INCOMING / f"{stem}_{datetime.now().strftime('%Y%m%d-%H%M%S')}.zip"
            sha = hashlib.sha256()
            size = 0
            with dst.open("wb") as out:
                if getattr(field, "file", None) is not None:
                    while True:
                        chunk = field.file.read(1024 * 1024)
                        if not chunk:
                            break
                        out.write(chunk)
                        sha.update(chunk)
                        size += len(chunk)
                else:
                    data = field.value
                    if isinstance(data, str):
                        data = data.encode("utf-8")
                    out.write(data)
                    sha.update(data)
                    size = len(data)
            meta = {
                "file": dst.name,
                "path": str(dst),
                "bytes": size,
                "sha256": sha.hexdigest(),
                "received_at": datetime.now().isoformat(timespec="seconds"),
            }
            META_PATH.write_text(json.dumps(meta, indent=2), encoding="utf-8")
            body = f"""
<h1>Upload received</h1>
<div class="ok">Saved <code>{html.escape(dst.name)}</code> — {size / 1048576:.2f} MB</div>
<p>Path: <code>{html.escape(str(dst))}</code></p>
<p>SHA-256: <code>{sha.hexdigest()}</code></p>
<p><a href="/">Upload another zip</a></p>
"""
            self._send(page(body))
        except Exception as exc:  # noqa: BLE001
            self._send(page(index_body(f"Upload failed: {exc}", error=True)), status="400 Bad Request")

    def log_message(self, fmt: str, *args) -> None:
        line = "%s - %s\n" % (self.address_string(), fmt % args)
        try:
            with (ROOT / "out" / "logs" / "upload-server.log").open("a", encoding="utf-8") as f:
                f.write(f"[{datetime.now().isoformat(timespec='seconds')}] {line}")
        except Exception:
            pass


def main() -> None:
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    server.daemon_threads = True
    print(f"[upload] serving http://{HOST}:{PORT}/ -> {INCOMING}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()

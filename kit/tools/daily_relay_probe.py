#!/usr/bin/env python
"""Single-photo end-of-day relay probe + item manifest packager.

Builds a tiny daily-style zip (one photo + manifest.csv + manifest.json with
getItem info, sha1 + sha256) and optionally uploads it to the home stage
service's ``/daily-batch`` endpoint with detailed connectivity diagnostics.
This mirrors the phone's "Send today's batch to home" path in seconds instead
of waiting on a multi-GB day zip.

Examples (run on a machine that can reach the home Tailscale endpoint):

  # dry run: build the photo + manifest zip only
  python kit\\tools\\daily_relay_probe.py --photo daily\\2026-12-16\\2026-12-16_0001.jpg ^
      --part NMB16350 --title "Set of 3 Dinner Plates" --spec "Brand=Nikko" --dry-run

  # check endpoint reachability only
  python kit\\tools\\daily_relay_probe.py --check

  # upload the single-photo zip (token from --token or PIPELINE_STAGE_TOKEN)
  python kit\\tools\\daily_relay_probe.py --photo ... --item-json getitem.json ^
      --base http://100.67.69.72:8789 --token SECRET
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import http.client
import json
import os
import re
import socket
import ssl
import sys
import time
import urllib.parse
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_BASE = os.environ.get("PIPELINE_STAGE_SERVER", "http://100.67.69.72:8789")
DEFAULT_TOKEN = os.environ.get("PIPELINE_STAGE_TOKEN", "")
DEFAULT_OUT = ROOT / ".ai" / "harness" / "daily-probe"

SPEC_KEYS = {
    "specifications",
    "specification",
    "itemspecifics",
    "item_specifics",
    "itemspecificslist",
    "item_specifics_list",
    "aspects",
    "attributes",
    "productdetails",
    "product_details",
    "specifics",
    "productinformation",
}
CATEGORY_ID_KEYS = (
    "CategoryId",
    "CategoryID",
    "PrimaryCategoryId",
    "EbayCategoryId",
    "EbayCategoryID",
)
CATEGORY_NAME_KEYS = (
    "CategoryName",
    "PrimaryCategoryName",
    "Category",
    "CategoryPath",
    "CategoryFullName",
    "EbayCategoryName",
)
PICTURE_KEYS = ("Pictures", "EbayPictures", "ImageUrl", "Image", "Images", "Picture")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _text(value: Any, limit: int = 0) -> str:
    if value is None:
        return ""
    text = re.sub(r"<[^>]+>", " ", str(value))
    text = re.sub(r"\s+", " ", text).strip()
    if limit > 0:
        return text[:limit]
    return text


def _sha1(path: Path) -> str:
    h = hashlib.sha1()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _pick(obj: Any, *names: str) -> Any:
    if not isinstance(obj, dict):
        return None
    wanted = {str(name).lower() for name in names}
    for key, value in obj.items():
        if str(key).lower() in wanted and value not in (None, ""):
            return value
    return None


def _find_key(obj: Any, names: set[str]) -> Any:
    if isinstance(obj, dict):
        for key, value in obj.items():
            if str(key).lower() in names and value not in (None, ""):
                return value
        for value in obj.values():
            found = _find_key(value, names)
            if found not in (None, ""):
                return found
    elif isinstance(obj, list):
        for value in obj:
            found = _find_key(value, names)
            if found not in (None, ""):
                return found
    return None


def _item_candidates(node: Any, out: list[dict[str, Any]], depth: int = 0) -> None:
    if depth > 6 or node is None:
        return
    if isinstance(node, list):
        for value in node:
            _item_candidates(value, out, depth + 1)
        return
    if not isinstance(node, dict):
        return
    direct = any(
        str(key).lower() in {"itemid"} and value not in (None, "", 0, "0")
        for key, value in node.items()
    )
    if direct:
        out.append(node)
    for value in node.values():
        _item_candidates(value, out, depth + 1)


def _unwrap_item(payload: Any, part_number: str = "") -> dict[str, Any]:
    if not isinstance(payload, (dict, list)):
        return {}
    candidates: list[dict[str, Any]] = []
    _item_candidates(payload, candidates)
    wanted = part_number.strip().lower()
    if wanted:
        for entry in candidates:
            value = _pick(entry, "Partnum", "PartNumber", "PartNo", "PartNum", "Sku")
            if value and _text(value, 80).lower() == wanted:
                return entry
    if candidates:
        return candidates[0]
    if isinstance(payload, dict):
        data = payload.get("Data", payload)
        if isinstance(data, list) and data and isinstance(data[0], dict):
            return data[0]
        if isinstance(data, dict):
            return data
    return {}


def _add_spec(out: dict[str, list[str]], name: Any, value: Any) -> None:
    label = _text(name, 160)
    if not label:
        return
    if isinstance(value, (list, tuple)):
        sequence = list(value)
    else:
        sequence = [value]
    for item in sequence:
        if isinstance(item, (dict, list)):
            _collect_specs(item, out, prefix="")
            continue
        text = _text(item, 600)
        if not text:
            continue
        bucket = out.setdefault(label, [])
        if text not in bucket:
            bucket.append(text)


def _collect_specs(node: Any, out: dict[str, list[str]], prefix: str = "") -> None:
    if node is None:
        return
    if isinstance(node, list):
        for item in node:
            _collect_specs(item, out, prefix=prefix)
        return
    if not isinstance(node, dict):
        return
    lower = {str(key).lower(): key for key in node}
    name_key = next(
        (lower[key] for key in ("name", "key", "property", "attribute", "label", "field") if key in lower),
        None,
    )
    value_key = next(
        (lower[key] for key in ("value", "values", "text", "content") if key in lower),
        None,
    )
    if name_key is not None and value_key is not None:
        _add_spec(out, f"{prefix}{node[name_key]}".strip(), node[value_key])
        return
    for key, value in node.items():
        label = str(key)
        if isinstance(value, dict):
            _collect_specs(value, out, prefix=f"{prefix}{label} " if prefix == "" else f"{prefix}{label} ")
        elif isinstance(value, list):
            if value and all(not isinstance(v, (dict, list)) for v in value):
                _add_spec(out, f"{prefix}{label}".strip(), value)
            else:
                for item in value:
                    if isinstance(item, dict):
                        _collect_specs(item, out, prefix="")
                    else:
                        _add_spec(out, f"{prefix}{label}".strip(), item)
        else:
            _add_spec(out, f"{prefix}{label}".strip(), value)


def _find_spec_nodes(node: Any, out: list[Any], depth: int = 0) -> None:
    if depth > 8 or node is None:
        return
    if isinstance(node, dict):
        for key, value in node.items():
            if str(key).lower() in SPEC_KEYS and value not in (None, "", [], {}):
                out.append(value)
            _find_spec_nodes(value, out, depth + 1)
    elif isinstance(node, list):
        for value in node:
            _find_spec_nodes(value, out, depth + 1)


def _specifications(item: dict[str, Any], payload: Any) -> dict[str, list[str]]:
    nodes: list[Any] = []
    _find_spec_nodes(item, nodes)
    if not nodes and payload is not item:
        _find_spec_nodes(payload, nodes)
    specs: dict[str, list[str]] = {}
    for node in nodes:
        _collect_specs(node, specs)
    return specs


def _urls_from(node: Any, out: list[str]) -> None:
    if node is None:
        return
    if isinstance(node, str):
        if node.startswith(("http://", "https://")) and node not in out:
            out.append(node)
        return
    if isinstance(node, list):
        for value in node:
            _urls_from(value, out)
        return
    if isinstance(node, dict):
        for key in ("Url", "URL", "Href", "Src", "ImageUrl"):
            found = _pick(node, key)
            if isinstance(found, str) and found.startswith(("http://", "https://")) and found not in out:
                out.append(found)
        for value in node.values():
            _urls_from(value, out)


def _pictures(item: dict[str, Any], payload: Any) -> list[str]:
    urls: list[str] = []
    for obj in (item, payload):
        if not isinstance(obj, dict):
            continue
        for key in PICTURE_KEYS:
            value = _pick(obj, key)
            if value is not None:
                _urls_from(value, urls)
        if urls:
            break
    return urls


def normalize_get_item(payload: Any, part_number: str = "") -> dict[str, Any]:
    """Extract a durable item summary from a raw GetItem / GetItemDetails payload."""
    item = _unwrap_item(payload, part_number)
    category_id = _pick(item, *CATEGORY_ID_KEYS) or _find_key(item, {k.lower() for k in CATEGORY_ID_KEYS})
    category_name = _pick(item, *CATEGORY_NAME_KEYS) or _find_key(item, {k.lower() for k in CATEGORY_NAME_KEYS})
    category = {
        "id": _text(category_id, 120),
        "name": _text(category_name, 240),
        "path": _text(_pick(item, "CategoryPath", "CategoryFullName"), 400),
    }
    result = {
        "itemId": _text(_pick(item, "ItemId", "Id"), 120),
        "partNumber": _text(_pick(item, "Partnum", "PartNumber", "PartNo", "PartNum", "Sku"), 80)
        or part_number,
        "title": _text(_pick(item, "Title", "ShortTitle"), 600),
        "shortDescription": _text(_pick(item, "ShortDescription"), 1200),
        "description": _text(_pick(item, "Description"), 12000),
        "condition": _text(_pick(item, "Condition"), 800),
        "conditionDescription": _text(
            _pick(item, "ConditionDescription", "ConditionDesc"), 4000
        ),
        "category": {key: value for key, value in category.items() if value},
        "specifications": _specifications(item, payload),
        "pictures": _pictures(item, payload),
    }
    return result


def _merge_cli_item(
    item: dict[str, Any],
    args: argparse.Namespace,
) -> dict[str, Any]:
    if args.part:
        item["partNumber"] = args.part.strip()
    if args.title:
        item["title"] = args.title.strip()
    if args.description:
        item["description"] = args.description.strip()
    if args.condition:
        item["conditionDescription"] = args.condition.strip()
    if args.category:
        item.setdefault("category", {})
        item["category"]["name"] = args.category.strip()
    specs = item.setdefault("specifications", {})
    for raw in args.spec or []:
        if "=" not in raw:
            continue
        name, value = raw.split("=", 1)
        label = name.strip()
        text = value.strip()
        if label and text:
            bucket = specs.setdefault(label, [])
            if text not in bucket:
                bucket.append(text)
    return item


def build_probe_zip(
    photo: Path,
    out_dir: Path,
    item: dict[str, Any],
    raw_item: Any = None,
    name: str = "",
    batch_date: str = "",
    source: str = "",
) -> dict[str, Any]:
    """Create the one-photo daily-style zip + manifests; return paths and metadata."""
    photo = photo.resolve()
    if not photo.is_file():
        raise FileNotFoundError(f"photo not found: {photo}")
    out_dir.mkdir(parents=True, exist_ok=True)
    date_key = (batch_date or datetime.now().strftime("%Y-%m-%d")).strip()
    zip_name = (name or f"daily-probe-{date_key}.zip").strip()
    if not zip_name.lower().endswith(".zip"):
        zip_name += ".zip"
    zip_path = out_dir / zip_name
    suffix = photo.suffix.lower() or ".jpg"
    entry_name = f"{date_key}_0001{suffix}"
    zip_entry = f"{date_key}/{entry_name}"
    sha1 = _sha1(photo)
    sha256 = _sha256(photo)
    stat = photo.stat()
    created = _now()
    part_number = str(item.get("partNumber") or "").strip()
    image_row = {
        "name": entry_name,
        "zipEntry": zip_entry,
        "originalName": photo.name,
        "sha1": sha1,
        "sha256": sha256,
        "bytes": stat.st_size,
        "mtime": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
        "partNumber": part_number,
        "item": item,
    }
    manifest = {
        "schemaVersion": 1,
        "kind": "photo-pipeline-daily-probe",
        "createdAt": created,
        "batchDate": date_key,
        "zipName": zip_name,
        "source": source or str(photo),
        "images": [image_row],
    }
    csv_fields = [
        "name",
        "originalName",
        "source",
        "sourceKey",
        "size",
        "mtime",
        "importedAt",
        "sha256",
        "sha1",
        "partNumber",
    ]
    csv_row = {
        "name": entry_name,
        "originalName": photo.name,
        "source": source or str(photo.parent),
        "sourceKey": photo.name,
        "size": str(stat.st_size),
        "mtime": image_row["mtime"],
        "importedAt": created,
        "sha256": sha256,
        "sha1": sha1,
        "partNumber": part_number,
    }
    manifest_json_path = out_dir / "manifest.json"
    manifest_csv_path = out_dir / "manifest.csv"
    manifest_json_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    with manifest_csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=csv_fields, lineterminator="\n")
        writer.writeheader()
        writer.writerow(csv_row)
    item_payload = raw_item if raw_item is not None else item
    item_json_path = out_dir / "item.json"
    item_json_path.write_text(json.dumps(item_payload, indent=2, ensure_ascii=False), encoding="utf-8")
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.write(photo, arcname=zip_entry)
        zf.write(manifest_csv_path, arcname=f"{date_key}/manifest.csv")
        zf.write(manifest_json_path, arcname=f"{date_key}/manifest.json")
        zf.write(item_json_path, arcname=f"{date_key}/item.json")
    return {
        "photo": str(photo),
        "zip": str(zip_path),
        "manifest": str(manifest_json_path),
        "manifestCsv": str(manifest_csv_path),
        "itemJson": str(item_json_path),
        "sha1": sha1,
        "sha256": sha256,
        "bytes": zip_path.stat().st_size,
        "entry": zip_entry,
        "image": image_row,
        "batchDate": date_key,
        "zipName": zip_name,
    }


def _parse_base(base: str) -> urllib.parse.ParseResult:
    value = base.strip().rstrip("/")
    if "://" not in value:
        value = "http://" + value
    parsed = urllib.parse.urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"invalid stage server URL: {base!r}")
    return parsed


def _request(
    base: str,
    method: str,
    path: str,
    timeout: float = 15.0,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
) -> dict[str, Any]:
    parsed = _parse_base(base)
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    prefix = parsed.path.rstrip("/")
    target = prefix + path
    started = time.perf_counter()
    if parsed.scheme == "https":
        context = ssl.create_default_context()
        conn: http.client.HTTPConnection = http.client.HTTPSConnection(
            parsed.hostname, port, timeout=timeout, context=context
        )
    else:
        conn = http.client.HTTPConnection(parsed.hostname, port, timeout=timeout)
    try:
        conn.request(method, target, body=body, headers=headers or {})
        response = conn.getresponse()
        payload = response.read()
        return {
            "ok": 200 <= response.status < 300,
            "status": response.status,
            "reason": response.reason,
            "body": payload,
            "elapsed_s": round(time.perf_counter() - started, 3),
        }
    finally:
        try:
            conn.close()
        except OSError:
            pass


def probe_endpoint(base: str, timeout: float = 5.0) -> dict[str, Any]:
    """DNS + TCP + HTTP health diagnostics for a stage service URL."""
    parsed = _parse_base(base)
    host = parsed.hostname or ""
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    result: dict[str, Any] = {
        "base": base,
        "scheme": parsed.scheme,
        "host": host,
        "port": port,
        "steps": [],
    }
    try:
        started = time.perf_counter()
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        addresses = sorted({info[4][0] for info in infos})
        result["steps"].append(
            {"step": "dns", "ok": True, "addresses": addresses, "ms": round((time.perf_counter() - started) * 1000, 1)}
        )
    except OSError as exc:
        result["steps"].append({"step": "dns", "ok": False, "error": str(exc)})
        return result
    try:
        started = time.perf_counter()
        sock = socket.create_connection((host, port), timeout=timeout)
        peer = sock.getpeername()
        sock.close()
        result["steps"].append(
            {
                "step": "tcp",
                "ok": True,
                "peer": str(peer),
                "ms": round((time.perf_counter() - started) * 1000, 1),
            }
        )
    except OSError as exc:
        result["steps"].append({"step": "tcp", "ok": False, "error": str(exc)})
        return result
    try:
        health = _request(base, "GET", "/health", timeout=timeout, headers={"Accept": "application/json"})
        body_text = health["body"].decode("utf-8", errors="replace")[:500]
        result["steps"].append(
            {
                "step": "health",
                "ok": health["ok"],
                "status": health["status"],
                "ms": round(health["elapsed_s"] * 1000, 1),
                "body": body_text,
            }
        )
    except Exception as exc:  # noqa: BLE001
        result["steps"].append({"step": "health", "ok": False, "error": str(exc)})
    try:
        batches = _request(base, "GET", "/daily-batches", timeout=timeout, headers={"Accept": "application/json"})
        count: Any = None
        try:
            payload = json.loads(batches["body"].decode("utf-8", errors="replace"))
            items = payload.get("items") if isinstance(payload, dict) else None
            count = len(items) if isinstance(items, list) else None
        except ValueError:
            pass
        result["steps"].append(
            {
                "step": "daily-batches",
                "ok": batches["ok"],
                "status": batches["status"],
                "items": count,
                "ms": round(batches["elapsed_s"] * 1000, 1),
            }
        )
    except Exception as exc:  # noqa: BLE001
        result["steps"].append({"step": "daily-batches", "ok": False, "error": str(exc)})
    result["ok"] = all(step.get("ok") for step in result["steps"])
    return result


def upload_probe(
    base: str,
    token: str,
    zip_path: Path,
    zip_name: str = "",
    endpoint: str = "/daily-batch",
    timeout: float = 120.0,
) -> dict[str, Any]:
    """POST the probe zip to the stage service; mimic the phone's multipart path."""
    parsed = _parse_base(base)
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    prefix = parsed.path.rstrip("/")
    raw_mode = endpoint.rstrip("/").endswith("/raw")
    if raw_mode:
        path = prefix + endpoint.rstrip("/") + "?name=" + urllib.parse.quote(zip_name or zip_path.name)
        headers = {
            "Content-Type": "application/zip",
            "Accept": "application/json",
            "X-Batch-Name": zip_name or zip_path.name,
            "X-Stage-Token": token,
        }
        body = zip_path.read_bytes()
        started = time.perf_counter()
        if parsed.scheme == "https":
            conn: http.client.HTTPConnection = http.client.HTTPSConnection(
                parsed.hostname, port, timeout=timeout, context=ssl.create_default_context()
            )
        else:
            conn = http.client.HTTPConnection(parsed.hostname, port, timeout=timeout)
        try:
            conn.request("POST", path, body=body, headers=headers)
            response = conn.getresponse()
            payload = response.read()
            elapsed = time.perf_counter() - started
        finally:
            try:
                conn.close()
            except OSError:
                pass
        status, reason = response.status, response.reason
        http_body = payload
    else:
        boundary = "----PipelineProbe" + hashlib.sha1(os.urandom(16)).hexdigest()
        header = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{zip_name or zip_path.name}"\r\n'
            "Content-Type: application/zip\r\n\r\n"
        ).encode("utf-8")
        footer = f"\r\n--{boundary}--\r\n".encode("utf-8")
        total = len(header) + zip_path.stat().st_size + len(footer)
        parsed = _parse_base(base)
        target = prefix + endpoint
        started = time.perf_counter()
        if parsed.scheme == "https":
            conn = http.client.HTTPSConnection(
                parsed.hostname, port, timeout=timeout, context=ssl.create_default_context()
            )
        else:
            conn = http.client.HTTPConnection(parsed.hostname, port, timeout=timeout)
        try:
            conn.putrequest("POST", target)
            conn.putheader("Content-Type", f"multipart/form-data; boundary={boundary}")
            conn.putheader("Content-Length", str(total))
            conn.putheader("Accept", "application/json")
            if token:
                conn.putheader("X-Stage-Token", token)
            conn.endheaders()
            conn.send(header)
            with zip_path.open("rb") as handle:
                while True:
                    chunk = handle.read(1 << 20)
                    if not chunk:
                        break
                    conn.send(chunk)
            conn.send(footer)
            response = conn.getresponse()
            http_body = response.read()
            status, reason = response.status, response.reason
            elapsed = time.perf_counter() - started
        finally:
            try:
                conn.close()
            except OSError:
                pass
    text = http_body.decode("utf-8", errors="replace")[:2000]
    try:
        parsed_body = json.loads(text) if text.strip() else {}
    except ValueError:
        parsed_body = {}
    return {
        "ok": 200 <= status < 300,
        "status": status,
        "reason": reason,
        "body": text,
        "json": parsed_body,
        "bytes": zip_path.stat().st_size,
        "elapsed_s": round(elapsed, 3),
        "endpoint": endpoint,
    }


def _diagnosis(result: dict[str, Any]) -> list[str]:
    hints: list[str] = []
    status = result.get("status")
    body = str(result.get("body") or "")
    error = str(result.get("error") or "")
    if status == 401 or "bad stage token" in body:
        hints.append("Token mismatch: the phone/home Stage token must equal stage_service --token.")
    elif status == 404:
        hints.append("Endpoint/path missing: check base URL/port (home stage service is :8789) and route.")
    elif status == 413:
        hints.append("Payload too large for the server/proxy.")
    elif status and status >= 500:
        hints.append("Server error: check home stage service log/disk space (PIPELINE_STAGE_LOG).")
    if any(word in (error + body).lower() for word in ("timeout", "timed out", "reset", "broken pipe", "unreachable", "refused")):
        hints.append(
            "Transport failure: test Tailscale from the sending device (phone VPN active) and "
            "try the same single-photo probe from the home PC against 100.67.69.72:8789."
        )
    return hints


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--photo", default="", help="single photo to package/upload")
    parser.add_argument("--base", default=DEFAULT_BASE, help="home stage service base URL")
    parser.add_argument("--token", default=DEFAULT_TOKEN, help="stage token (or PIPELINE_STAGE_TOKEN)")
    parser.add_argument("--endpoint", default="/daily-batch", help="upload path (/daily-batch or /daily-batch/raw)")
    parser.add_argument("--name", default="", help="zip name (default daily-probe-<date>.zip)")
    parser.add_argument("--date", default="", help="batch date YYYY-MM-DD (default today)")
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT), help="where to write probe zip/manifests")
    parser.add_argument("--item-json", default="", help="raw GetItem response JSON to include/normalize")
    parser.add_argument("--part", default="", help="part number")
    parser.add_argument("--title", default="", help="item title")
    parser.add_argument("--description", default="", help="item description")
    parser.add_argument("--condition", default="", help="condition description")
    parser.add_argument("--category", default="", help="category name")
    parser.add_argument("--spec", action="append", default=[], help="spec Name=Value (repeatable)")
    parser.add_argument("--timeout", type=float, default=120.0, help="HTTP timeout seconds")
    parser.add_argument("--check", action="store_true", help="only probe endpoint connectivity")
    parser.add_argument("--dry-run", action="store_true", help="build manifest/zip, do not upload")
    parser.add_argument("--result-json", default="", help="write the probe result JSON here")
    args = parser.parse_args(argv)

    token = str(args.token or "")
    if args.check:
        probe = probe_endpoint(args.base, timeout=min(args.timeout, 30.0))
        print(json.dumps(probe, indent=2))
        return 0 if probe.get("ok") else 2

    if not args.photo:
        parser.error("--photo is required unless --check is used")
    photo = Path(args.photo)
    raw_item: Any = None
    if args.item_json:
        raw_item = json.loads(Path(args.item_json).read_text(encoding="utf-8"))
    item = normalize_get_item(raw_item, args.part) if raw_item is not None else {
        "itemId": "",
        "partNumber": args.part.strip(),
        "title": "",
        "shortDescription": "",
        "description": "",
        "condition": "",
        "conditionDescription": "",
        "category": {},
        "specifications": {},
        "pictures": [],
    }
    item = _merge_cli_item(item, args)
    built = build_probe_zip(
        photo,
        Path(args.out_dir),
        item,
        raw_item=raw_item,
        name=args.name,
        batch_date=args.date,
    )
    print(f"photo        {built['photo']}")
    print(f"zip          {built['zip']} ({built['bytes']} bytes)")
    print(f"manifest     {built['manifest']}")
    print(f"sha1         {built['sha1']}")
    print(f"sha256       {built['sha256']}")
    print(f"part         {item.get('partNumber', '')}")
    print(f"title        {item.get('title', '')[:120]}")
    print(f"specs        {len(item.get('specifications') or {})} field(s)")
    if args.dry_run:
        return 0

    probe = probe_endpoint(args.base, timeout=min(args.timeout, 30.0))
    print("probe        " + json.dumps(probe, ensure_ascii=False))
    if not probe.get("ok"):
        print("endpoint check failed; skipping upload", file=sys.stderr)
        hints = _diagnosis({"error": " / ".join(str(s.get("error", "")) for s in probe.get("steps", []))})
        for hint in hints:
            print("hint: " + hint, file=sys.stderr)
        return 2
    try:
        upload = upload_probe(
            args.base,
            token,
            Path(built["zip"]),
            zip_name=built["zipName"],
            endpoint=args.endpoint,
            timeout=args.timeout,
        )
    except Exception as exc:  # noqa: BLE001
        upload = {"ok": False, "error": f"{type(exc).__name__}: {exc}", "bytes": built["bytes"]}
    print("upload       " + json.dumps(upload, ensure_ascii=False))
    if upload.get("ok"):
        listing = _request(
            args.base,
            "GET",
            "/daily-batches",
            timeout=min(args.timeout, 30.0),
            headers={"Accept": "application/json"},
        )
        print("daily-batches " + listing["body"].decode("utf-8", errors="replace")[:1000])
    else:
        for hint in _diagnosis(upload):
            print("hint: " + hint, file=sys.stderr)
    result_payload = {"probe": probe, "upload": upload, "package": built, "item": item}
    result_path = Path(args.result_json) if args.result_json else Path(args.out_dir) / "probe-result.json"
    result_path.write_text(json.dumps(result_payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return 0 if upload.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())

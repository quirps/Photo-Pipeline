"""Item info (GetItem/specifications) storage and normalization.

The Chrome extension fetches the logged-in station's GetItem payload in the
page session and POSTs the raw payload here. We keep the raw JSON alongside a
flat normalized summary so staging/reporting can use title, description,
condition, category and eBay-style category specifications (item specifics)
without depending on every category's exact schema.
"""
from __future__ import annotations

import json
import os
import re
import threading
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SPEC_KEYS = {
    "specifications",
    "specification",
    "itemspecifics",
    "itemspecs",
    "item_specs",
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
    return text[:limit] if limit > 0 else text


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


def _merge_spec(out: dict[str, list[str]], other: dict[str, list[str]]) -> None:
    for name, values in other.items():
        bucket = out.setdefault(name, [])
        for value in values:
            if value not in bucket:
                bucket.append(value)


def _xml_specs(text: Any) -> dict[str, list[str]]:
    """Parse eBay-style ItemSpecs XML (NameValueList with CDATA Name/Value)."""
    result: dict[str, list[str]] = {}
    if not isinstance(text, str):
        return result
    raw = text.strip()
    if not raw:
        return result

    def _add(name: Any, value: Any) -> None:
        label = _text(name, 160)
        val = _text(value, 600)
        if not label or not val:
            return
        bucket = result.setdefault(label, [])
        if val not in bucket:
            bucket.append(val)

    try:
        root = ET.fromstring(raw)
        for node in root.iter():
            tag = node.tag.split("}")[-1].lower()
            if tag != "namevaluelist":
                continue
            names: list[str] = []
            values: list[str] = []
            for child in list(node):
                ctag = child.tag.split("}")[-1].lower()
                if ctag == "name" and child.text:
                    names.append(child.text)
                elif ctag == "value" and child.text:
                    values.append(child.text)
            for name in names:
                for value in values:
                    _add(name, value)
        if result:
            return result
    except ET.ParseError:
        pass
    for block in re.findall(r"<NameValueList[^>]*>(.*?)</NameValueList>", raw, flags=re.I | re.S):
        names = re.findall(r"<Name[^>]*>(.*?)</Name>", block, flags=re.I | re.S)
        values = re.findall(r"<Value[^>]*>(.*?)</Value>", block, flags=re.I | re.S)
        for name in names:
            clean_name = re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", name, flags=re.S)
            for value in values:
                clean_value = re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", value, flags=re.S)
                _add(clean_name, clean_value)
    return result


def _add_spec(out: dict[str, list[str]], name: Any, value: Any) -> None:
    label = _text(name, 160)
    if not label:
        return
    sequence = list(value) if isinstance(value, (list, tuple)) else [value]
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
    if isinstance(node, str):
        _merge_spec(out, _xml_specs(node))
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
            _collect_specs(value, out, prefix=f"{prefix}{label} ")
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
    for key in ("ItemSpecs", "ItemSpecifics"):
        value = _pick(item, key)
        if isinstance(value, str):
            _merge_spec(specs, _xml_specs(value))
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


def _category_obj(node: Any) -> dict[str, Any]:
    if not isinstance(node, dict):
        return {}
    out = {
        "id": _text(_pick(node, "CategoryID", "CategoryId", "Id"), 120),
        "name": _text(_pick(node, "CategoryName", "Name"), 400),
        "level": _pick(node, "CategoryLevel"),
        "leaf": _pick(node, "LeafCategory"),
    }
    return {key: value for key, value in out.items() if value not in (None, "")}


def _plain(value: Any, limit: int = 2000) -> Any:
    if value is None:
        return ""
    if isinstance(value, (int, float, bool)):
        return value
    return _text(value, limit)


def normalize_get_item(payload: Any, part_number: str = "") -> dict[str, Any]:
    """Extract a durable item summary from a raw GetItem / GetItemDetails payload."""
    item = _unwrap_item(payload, part_number)
    ebay_category = _category_obj(_pick(item, "EbayCategory"))
    store_category = _category_obj(_pick(item, "StoreCategory"))
    category_id = (
        _pick(item, *CATEGORY_ID_KEYS)
        or (ebay_category or {}).get("id")
        or _find_key(item, {k.lower() for k in CATEGORY_ID_KEYS})
    )
    category_name = (
        _pick(item, *CATEGORY_NAME_KEYS)
        or (ebay_category or {}).get("name")
        or _find_key(item, {k.lower() for k in CATEGORY_NAME_KEYS})
    )
    category = {
        "id": _text(category_id, 120),
        "name": _text(category_name, 400),
        "path": _text(_pick(item, "CategoryPath", "CategoryFullName"), 400),
    }
    extra_names = (
        "Brand",
        "MPN",
        "UPC",
        "ISBN",
        "ConditionID",
        "ConditionName",
        "QtyAvailable",
        "StartPrice",
        "ItemLength",
        "ItemWidth",
        "ItemHeight",
        "ItemWeight",
        "PackageName",
        "PackageLength",
        "PackageWidth",
        "PackageHeight",
        "PackageWeight",
        "DescriptionBy",
        "FormattedDescriptionDate",
        "IntakeBy",
        "FormattedIntakeDate",
        "Notes",
        "ShippingCarrier",
        "ShippingCost",
        "PartnumPrefix",
        "UseCustomItemSpecs",
    )
    extra = {
        name: _plain(_pick(item, name))
        for name in extra_names
        if _pick(item, name) not in (None, "")
    }
    return {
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
        "conditionId": _plain(_pick(item, "ConditionID", "ConditionId")),
        "brand": _text(_pick(item, "Brand"), 160),
        "mpn": _text(_pick(item, "MPN"), 120),
        "upc": _text(_pick(item, "UPC"), 120),
        "isbn": _text(_pick(item, "ISBN"), 120),
        "qtyAvailable": _plain(_pick(item, "QtyAvailable")),
        "startPrice": _plain(_pick(item, "StartPrice")),
        "dimensions": {
            "length": _plain(_pick(item, "ItemLength")),
            "width": _plain(_pick(item, "ItemWidth")),
            "height": _plain(_pick(item, "ItemHeight")),
            "weight": _plain(_pick(item, "ItemWeight")),
        },
        "package": {
            "name": _text(_pick(item, "PackageName"), 160),
            "length": _plain(_pick(item, "PackageLength")),
            "width": _plain(_pick(item, "PackageWidth")),
            "height": _plain(_pick(item, "PackageHeight")),
            "weight": _plain(_pick(item, "PackageWeight")),
        },
        "category": {key: value for key, value in category.items() if value},
        "ebayCategory": ebay_category,
        "storeCategory": store_category,
        "specifications": _specifications(item, payload),
        "pictures": _pictures(item, payload),
        "extra": extra,
    }


def safe_part(part: str) -> str:
    value = re.sub(r"[^A-Za-z0-9._-]+", "_", str(part or "").strip()).strip("._")
    return value or "part"


class ItemInfoStore:
    SCHEMA_VERSION = 2

    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()

    def _path(self, part: str) -> Path:
        return self.root / f"{safe_part(part)}.json"

    def save(
        self, part: str, payload: Any, source: str = "", fetched_at: str = ""
    ) -> dict[str, Any]:
        part = str(part or "").strip()
        normalized = normalize_get_item(payload, part)
        record = {
            "schemaVersion": self.SCHEMA_VERSION,
            "partNumber": part,
            "fetchedAt": fetched_at or _now(),
            "source": source,
            "item": normalized,
            "raw": payload,
        }
        path = self._path(part)
        tmp = path.with_suffix(".json.tmp")
        with self.lock:
            self.root.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, path)
        return record

    def get(self, part: str) -> dict[str, Any] | None:
        path = self._path(part)
        with self.lock:
            if not path.is_file():
                return None
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return None
        if not isinstance(data, dict):
            return None
        if data.get("schemaVersion") != self.SCHEMA_VERSION and data.get("raw") is not None:
            # Re-normalize records saved by the first version (ItemSpecs XML /
            # extra fields were not parsed yet) without losing the raw payload.
            try:
                data = self.save(
                    part,
                    data.get("raw"),
                    str(data.get("source") or ""),
                    fetched_at=str(data.get("fetchedAt") or ""),
                )
            except Exception:  # noqa: BLE001 - stale summary is still usable
                pass
        return data

    def list(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for path in sorted(self.root.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict):
                out.append(data)
        return out

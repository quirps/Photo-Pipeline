"""Batch staging console: GetItem capture, session card images, exclude, package."""
from __future__ import annotations

import base64
import hashlib
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
E2E = ROOT / "kit" / "tools" / "e2e"
if str(E2E) not in sys.path:
    sys.path.insert(0, str(E2E))

import batch_stage
import iteminfo

SAMPLE_GETITEM = {
    "Data": {
        "ItemId": 4242,
        "Partnum": "BATCH1",
        "Title": "Set of 3 Blue Dinner Plates",
        "Description": "<b>Three</b> porcelain plates with scalloped rims.",
        "ConditionDescription": "Used, one rim chip",
        "CategoryName": "Dinnerware & Serveware",
        "PrimaryCategoryId": 99,
        "Specifications": [
            {"Name": "Brand", "Value": "Nikko"},
            {"Name": "Color", "Values": ["Blue", "White"]},
            {"Name": "Material", "Value": "Porcelain"},
        ],
        "EbayPictures": [{"Url": "https://np.swedemom.com/img/plate.jpg"}],
    }
}


def test_iteminfo_normalize_and_store(tmp_path):
    store = iteminfo.ItemInfoStore(tmp_path / "item_meta")
    record = store.save("BATCH1", SAMPLE_GETITEM, "test")
    item = record["item"]
    assert item["itemId"] == "4242"
    assert item["title"] == "Set of 3 Blue Dinner Plates"
    assert item["description"] == "Three porcelain plates with scalloped rims."
    assert item["conditionDescription"] == "Used, one rim chip"
    assert item["category"]["id"] == "99"
    assert item["category"]["name"] == "Dinnerware & Serveware"
    assert item["specifications"]["Brand"] == ["Nikko"]
    assert item["specifications"]["Color"] == ["Blue", "White"]
    assert item["pictures"] == ["https://np.swedemom.com/img/plate.jpg"]
    loaded = store.get("BATCH1")
    assert loaded and loaded["raw"]["Data"]["Partnum"] == "BATCH1"


def test_iteminfo_parses_itemspecs_xml_and_extra_fields(tmp_path):
    payload = {
        "Data": {
            "ItemID": 493627,
            "Partnum": "NRC25488",
            "Title": "Vintage Round Off-White Openwork Daisy Doily 11in",
            "Description": "Vintage round off-white doily with an openwork daisy design.",
            "ConditionDescription": "Good pre-owned condition",
            "ConditionID": 3000,
            "Brand": "Unbranded",
            "MPN": "",
            "UPC": "123456789012",
            "QtyAvailable": 2,
            "StartPrice": 12.99,
            "ItemLength": 11,
            "ItemWidth": 11,
            "ItemHeight": 0.1,
            "ItemWeight": 0.03,
            "PackageName": "S Poly",
            "PackageLength": 6,
            "PackageWidth": 9,
            "PackageHeight": 2,
            "PackageWeight": 0.08,
            "EbayCategory": {
                "CategoryID": "261736",
                "CategoryName": "Collectibles:Linens & Textiles:Kitchen Linens & Textiles:Doilies",
                "LeafCategory": False,
            },
            "StoreCategory": {
                "CategoryID": "11153398018",
                "CategoryName": "Kitchen Items, Collectibles and Decor",
            },
            "ItemSpecs": (
                "<ItemSpecifics>"
                "<NameValueList><Name><![CDATA[Color]]></Name><Value><![CDATA[Off-White]]></Value></NameValueList>"
                "<NameValueList><Name><![CDATA[Material]]></Name><Value><![CDATA[Cotton]]></Value></NameValueList>"
                "<NameValueList><Name><![CDATA[Type]]></Name><Value><![CDATA[Doily]]></Value></NameValueList>"
                "<NameValueList><Name><![CDATA[Brand]]></Name><Value><![CDATA[Unbranded]]></Value></NameValueList>"
                "</ItemSpecifics>"
            ),
        }
    }
    item = iteminfo.normalize_get_item(payload, "NRC25488")
    assert item["itemId"] == "493627"
    assert item["brand"] == "Unbranded"
    assert item["upc"] == "123456789012"
    assert item["qtyAvailable"] == 2
    assert item["startPrice"] == 12.99
    assert item["dimensions"]["length"] == 11
    assert item["package"]["name"] == "S Poly"
    assert item["ebayCategory"]["id"] == "261736"
    assert item["storeCategory"]["name"] == "Kitchen Items, Collectibles and Decor"
    assert item["specifications"]["Color"] == ["Off-White"]
    assert item["specifications"]["Material"] == ["Cotton"]
    assert item["specifications"]["Type"] == ["Doily"]
    assert item["specifications"]["Brand"] == ["Unbranded"]
    assert item["extra"]["ConditionID"] == 3000


def test_batch_stage_store_exclude_resets_and_restores(tmp_path):
    store = batch_stage.BatchStageStore(tmp_path / "batch_stage.json")
    assert store.excluded() == set()
    store.set_excluded("batch1", True)
    assert store.excluded() == {"BATCH1"}
    store.set_excluded("BATCH1", False)
    assert store.excluded() == set()


def test_batch_overview_exclude_and_package(client, appmod, tmp_path, monkeypatch):
    monkeypatch.setattr(appmod, "ITEM_INFO", iteminfo.ItemInfoStore(tmp_path / "item_meta"))
    monkeypatch.setattr(appmod, "BATCH_STAGE", batch_stage.BatchStageStore(tmp_path / "batch_stage.json"))
    monkeypatch.setattr(appmod, "BATCH_EXPORT_ROOT", tmp_path / "batch_exports")
    monkeypatch.setattr(appmod, "_item_snapped_today", lambda item, today: False)

    session = client.post("/api/sessions", json={}).json()["session"]
    sid = session["id"]
    image_bytes = b"fake-jpeg-bytes-batch-test"
    image_hash = hashlib.sha256(image_bytes).hexdigest()
    data_url = "data:image/jpeg;base64," + base64.b64encode(image_bytes).decode("ascii")
    put = client.put(f"/api/sessions/{sid}/image/{image_hash}", json={"dataUrl": data_url})
    assert put.status_code == 200
    snapshot = client.put(
        f"/api/sessions/{sid}",
        json={
            "cards": [
                {
                    "partNumber": "BATCH1",
                    "title": "Set of 3 Blue Dinner Plates",
                    "images": [{"hash": image_hash, "width": 40, "height": 30}],
                }
            ]
        },
    )
    assert snapshot.status_code == 200

    saved = client.post(
        "/api/items/BATCH1/item-info",
        json={"source": "extension", "raw": SAMPLE_GETITEM},
    )
    assert saved.status_code == 200
    assert saved.json()["item"]["specifications"]["Brand"] == ["Nikko"]
    fetched = client.get("/api/items/BATCH1/item-info").json()
    assert fetched["ok"] is True and fetched["item"]["title"].startswith("Set of 3")

    overview = client.get(f"/api/batch/overview?session={sid}").json()
    assert overview["sessionId"] == sid
    item = next(entry for entry in overview["items"] if entry["partNumber"] == "BATCH1")
    assert item["itemInfoAvailable"] is True
    assert item["imageCount"] == 1
    assert item["images"][0]["sha1"] == hashlib.sha1(image_bytes).hexdigest()
    assert item["images"][0]["sha256"] == image_hash
    assert overview["summary"]["includedCount"] == 1
    assert overview["summary"]["missingItemInfo"] == 0

    packaged = client.get(f"/api/batch/package.zip?session={sid}")
    assert packaged.status_code == 200
    zip_path = tmp_path / "packaged.zip"
    zip_path.write_bytes(packaged.content)
    with zipfile.ZipFile(zip_path) as zf:
        names = set(zf.namelist())
        manifest_name = next(name for name in names if name.endswith("/manifest.json"))
        manifest = json.loads(zf.read(manifest_name))
        assert manifest["kind"] == "photo-pipeline-batch"
        assert manifest["sessionId"] == sid
        assert len(manifest["images"]) == 1
        image_row = manifest["images"][0]
        assert image_row["partNumber"] == "BATCH1"
        assert image_row["sha1"] == item["images"][0]["sha1"]
        assert image_row["sha256"] == image_hash
        assert image_row["item"]["specifications"]["Color"] == ["Blue", "White"]
        assert image_row["zipEntry"] in names
        assert image_row["itemMetaPath"] in names
        csv_name = next(name for name in names if name.endswith("/manifest.csv"))
        assert "BATCH1" in zf.read(csv_name).decode("utf-8")

    import training_pipeline

    batch_root = tmp_path / "training-daily"
    state = {"zips": {}, "loose": {}, "batches": {}, "last_run": ""}
    extracted = training_pipeline._extract_zip(zip_path, batch_root, state)
    assert extracted["status"] == "ok" and extracted["added"] == 1
    assert extracted["itemMeta"] == 1
    batch_dirs = [p for p in batch_root.iterdir() if p.is_dir()]
    assert len(batch_dirs) == 1
    batch_dir = batch_dirs[0]
    batch_images = list((batch_dir / "images").glob("*_BATCH1.jpg"))
    assert len(batch_images) == 1
    meta_file = batch_dir / "item_meta" / "BATCH1.json"
    assert meta_file.is_file()
    meta_saved = json.loads(meta_file.read_text(encoding="utf-8"))
    assert meta_saved["raw"]["Data"]["Partnum"] == "BATCH1"
    assert meta_saved["item"]["specifications"]["Brand"] == ["Nikko"]

    excluded = client.post("/api/batch/exclude", json={"partNumber": "BATCH1", "excluded": True})
    assert excluded.status_code == 200
    overview2 = client.get(f"/api/batch/overview?session={sid}").json()
    item2 = next(entry for entry in overview2["items"] if entry["partNumber"] == "BATCH1")
    assert item2["excluded"] is True and overview2["summary"]["includedCount"] == 0
    assert client.get(f"/api/batch/package.zip?session={sid}").status_code == 404

    restored = client.post("/api/batch/exclude", json={"partNumber": "BATCH1", "excluded": False})
    assert restored.status_code == 200
    overview3 = client.get(f"/api/batch/overview?session={sid}").json()
    assert overview3["summary"]["includedCount"] == 1

"""实测本项目非 PDF 导入。只上传脚本生成或仓库已有的合成资料。"""
import argparse
import hashlib
import json
import re
import struct
import time
import zlib
from io import BytesIO
from pathlib import Path
from uuid import uuid4
from zipfile import ZipFile

import httpx

from app.config import Settings
from app.integrations.milvus import MilvusStorage
from app.workflows.ingestion.plain_text import markdown_to_text

ROOT = Path(__file__).resolve().parents[2]


def png(color):
    def chunk(name, data):
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))

    size = 128
    pixels = b"".join(
        b"\x00" + b"".join(color if 24 <= x < 104 and 36 <= y < 92 else b"\xff" * 3
                             for x in range(size))
        for y in range(size)
    )
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b"")
    )


class LiveImport:
    def __init__(self, report_name, *, resume=False):
        self.settings = Settings()
        self.client = httpx.Client(base_url="http://127.0.0.1:18500/api/v1", trust_env=False, timeout=25)
        self.report_path = ROOT / "evidence/stage4" / report_name
        self.report = (
            json.loads(self.report_path.read_text(encoding="utf-8")) if resume
            else {"marker": uuid4().hex[:10], "synthetic": True, "steps": {}}
        )
        self.marker = self.report["marker"]
        self.manager = self.login("curator")

    def login(self, username):
        response = self.client.post("/auth/login", json={
            "username": username, "password": self.settings.demo_password.get_secret_value(),
        })
        response.raise_for_status()
        return {"Authorization": "Bearer " + response.json()["access_token"]}

    def get(self, path, **kwargs):
        return self.client.get(path, headers=self.manager, **kwargs).raise_for_status()

    def post(self, path, **kwargs):
        return self.client.post(path, headers=self.manager, **kwargs).raise_for_status()

    def record(self, name, value):
        self.report["steps"][name] = value
        self.report_path.write_text(json.dumps(self.report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(name, json.dumps(value, ensure_ascii=False), flush=True)

    def submit(self, files, subkey="batch"):
        return self.post("/imports", files=files, data={
            "category_id": "default", "submission_id": f"{self.marker}-{subkey}", "synthetic": "true",
        }).json()

    def wait(self, item, status="completed", seconds=180):
        path = f"/tasks/{item['task_id']}"
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            task = self.get(path).json()
            if task["status"] in {"completed", "failed", "cancelled", "interrupted"}:
                assert task["status"] == status, (item["task_id"], task["status"], task["phase"],
                                                  task["error_code"], task["result"].get("error_message"))
                return task
            time.sleep(0.4)
        raise AssertionError(f"任务未在期限内完成：{item['task_id']}")

    def revision(self, item):
        unit = self.get(f"/knowledge/{item['document_id']}").json()
        return next(rev for rev in unit["revisions"] if rev["id"] == item["revision_id"])

    def preview(self, item, view="normalized"):
        return self.get(f"/knowledge/{item['document_id']}/revisions/{item['revision_id']}/preview",
                        params={"view": view})

    def verify_index(self, item, revision):
        storage = MilvusStorage.from_settings(self.settings)
        try:
            rows = storage._client.query(
                collection_name=self.settings.milvus_collection,
                filter="source_id == " + json.dumps(item["revision_id"]),
                output_fields=["chunk_id", "content_hash", "image_object_keys", "dense_vector", "sparse_vector"],
                limit=10001, consistency_level="Strong",
            )
        finally:
            storage.close()
        expected = {chunk["id"]: chunk["content_hash"] for chunk in revision["chunks"]}
        assert expected and len(rows) == len(expected)
        assert {row["chunk_id"]: row["content_hash"] for row in rows} == expected
        assert all(row.get("dense_vector") and row.get("sparse_vector") for row in rows)
        return rows

    def verify_sse(self, item):
        with self.client.stream("GET", f"/tasks/{item['task_id']}/events", headers=self.manager) as stream:
            stream.raise_for_status()
            events = [line[7:] for line in stream.iter_lines() if line.startswith("event: ")]
        assert events[0] == "task_started" and events[-1] == "task_completed" and "progress" in events
        return events


def unique_docx(content, marker, image=None):
    drawing = b"""
    <w:p><w:r><w:drawing><wp:inline
        xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
        xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
        xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"
        xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
      <wp:extent cx="1219200" cy="1219200"/><wp:docPr id="91" name="Synthetic panel" descr="Synthetic panel"/>
      <a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">
        <pic:pic><pic:blipFill><a:blip r:embed="rIdSyntheticPanel"/></pic:blipFill></pic:pic>
      </a:graphicData></a:graphic>
    </wp:inline></w:drawing></w:r></w:p>"""
    relationship = (
        b'<Relationship Id="rIdSyntheticPanel" Target="media/synthetic.png" '
        b'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"/>'
    )
    output = BytesIO()
    with ZipFile(BytesIO(content)) as before, ZipFile(output, "w") as after:
        for entry in before.infolist():
            data = before.read(entry)
            if entry.filename == "word/document.xml":
                data, count = re.subn(rb"<w:t(?: [^>]*)?>", lambda match: match[0] + marker.encode() + b" ",
                                      data, count=1)
                assert count == 1
                if image:
                    data = data.replace(b"<w:sectPr", drawing + b"<w:sectPr", 1)
            if image and entry.filename == "word/_rels/document.xml.rels":
                data = data.replace(b"</Relationships>", relationship + b"</Relationships>")
            if image and entry.filename == "[Content_Types].xml" and b'Extension="png"' not in data:
                data = data.replace(b"</Types>", b'<Default Extension="png" ContentType="image/png"/></Types>')
            after.writestr(entry, data)
        if image:
            after.writestr("word/media/synthetic.png", image)
    return output.getvalue()


def verify_formats(run):
    marker = run.marker
    image_a, image_b = png(b"\xef\x23\x23"), png(b"\x23\x67\xef")
    md = f"# 合成图示 {marker}\n\n请查看色板。\n\n![色板](images/same.png)\n".encode()
    literal = "# 字面标题\n![纯文字](images/not-a-file.png)\n<table>字面表格</table>\n" + ("内容保留。\n" * 280) + marker
    txt = ("\ufeff" + literal.replace("\n", "\r\n")).encode()
    template = (ROOT / "data/samples/合成交接流程.docx").read_bytes()
    recorded = run.report["steps"].get("batch_received")
    was_duplicate = recorded and any(e["file_index"] == 3 and e["status"] == 409 for e in recorded["errors"])
    docx = template if was_duplicate else unique_docx(template, marker)
    files = [
        ("files", (f"A-{marker}/说明.md", md, "text/markdown")),
        ("files", (f"B-{marker}/说明.md", md, "text/markdown")),
        ("files", (f"文字-{marker}.txt", txt, "text/plain")),
        ("files", (f"交接-{marker}.docx", docx)),
        ("files", (f"不支持-{marker}.doc", b"synthetic")),
        ("attachments", (f"A-{marker}/images/same.png", image_a, "image/png")),
        ("attachments", (f"B-{marker}/images/same.png", image_b, "image/png")),
    ]
    result = run.submit(files)
    run.record("batch_received", result)
    assert len(result["items"]) == (3 if was_duplicate else 4)
    assert len(result["errors"]) == (2 if was_duplicate else 1)
    assert result["errors"][-1]["file_index"] == 4 and result["errors"][-1]["status"] == 422
    assert run.submit(files) == result
    altered = files[:-1] + [("attachments", (f"B-{marker}/images/same.png", image_a, "image/png"))]
    changed = run.submit(altered)
    assert not changed["items"]
    assert [e["status"] for e in changed["errors"]] == [409, 409, 409, 409, 422]
    run.record("batch_idempotency", {"same_request_reuses_accepted_tasks": len(result["items"]),
                                      "changed_image_conflicts": True})

    for item, image in zip(result["items"][:2], (image_a, image_b), strict=True):
        task = run.wait(item)
        rev = run.revision(item)
        rows = run.verify_index(item, rev)
        assert run.preview(item, "original").content == md
        assert rev["images"] == ["same.png"]
        asset = run.get(f"/knowledge/{item['document_id']}/revisions/{item['revision_id']}/assets/same.png")
        assert asset.content == image
        processed = run.preview(item).content.decode("utf-8")
        image_result = task["result"]["images"][0]
        run.record(f"md{item['file_index']}_storage", {
            **item, "chunks": len(rows), "asset_sha256": hashlib.sha256(image).hexdigest(),
            "vision_status": image_result["status"], "warnings": rev["warnings"],
        })
        assert image_result["status"] == "described" and not rev["warnings"], rev["warnings"]
        description = image_result["description"]
        assert description and f"图片描述（自动生成）：{description}" in processed
        assert any(image_result["object_key"] in row["image_object_keys"] for row in rows)
        assert any(description in chunk["content"] for chunk in rev["chunks"])
        run.record(f"md{item['file_index']}_vision_index", {
            **item, "description": description, "dense_sparse_index_verified": True,
        })

    txt_item = result["items"][2]
    run.wait(txt_item)
    rev = run.revision(txt_item)
    assert markdown_to_text(run.preview(txt_item).content.decode()) == literal
    assert run.preview(txt_item, "original").content == txt
    assert not rev["images"] and len(rev["chunks"]) > 1 and all(not c["title_path"] for c in rev["chunks"])
    run.record("txt_literal_and_index", {**txt_item, "chunks": len(run.verify_index(txt_item, rev))})

    if was_duplicate:
        docx = unique_docx(template, marker)
        fresh = run.submit([("files", (f"交接复验-{marker}.docx", docx))], "docx-fresh")
        assert len(fresh["items"]) == 1 and not fresh["errors"], fresh
        docx_item = fresh["items"][0]
        run.record("docx_unique_received", docx_item)
    else:
        docx_item = result["items"][3]
    run.wait(docx_item)
    rev = run.revision(docx_item)
    assert run.preview(docx_item, "original").content == docx
    assert run.preview(docx_item).content.strip()
    run.record("docx_and_index", {**docx_item, "chunks": len(run.verify_index(docx_item, rev))})
    run.record("real_sse", {"task_id": result["items"][0]["task_id"], "events": run.verify_sse(result["items"][0])})


def verify_embedded_images(run):
    image = png(b"\x13\xaa\x59")
    md = f'# 合成绿板 {run.marker}\n\n<img src="images/sub/green.png" alt="测试色板">\n'.encode()
    docx = unique_docx((ROOT / "data/samples/合成交接流程.docx").read_bytes(), run.marker, image)
    prefix = f"相对路径-{run.marker}"
    result = run.submit([
        ("files", (f"{prefix}/图例.md", md, "text/markdown")),
        ("attachments", (f"{prefix}/images/sub/green.png", image, "image/png")),
        ("files", (f"内嵌图片-{run.marker}.docx", docx)),
        ("files", (f"缺附件-{run.marker}/图例.md", md, "text/markdown")),
        ("files", (f"无效编码-{run.marker}.txt", b"\xff")),
    ], "embedded")
    run.record("embedded_batch", result)
    assert len(result["items"]) == 2 and [error["status"] for error in result["errors"]] == [422, 422]
    assert "images/sub/green.png" in result["errors"][0]["message"]
    assert "UTF-8" in result["errors"][1]["message"]
    for item, source, name in zip(result["items"], (md, docx), ("sub/green.png", "image_1.png"), strict=True):
        task = run.wait(item)
        rev = run.revision(item)
        assert rev["images"] == [name] and not rev["warnings"]
        assert run.preview(item, "original").content == source
        entry = task["result"]["images"][0]
        assert entry["status"] == "described" and "绿" in entry["description"]
        processed = run.preview(item).content.decode()
        assert f"images/{name}" in processed and entry["description"] in processed
        rows = run.verify_index(item, rev)
        assert any(entry["object_key"] in row["image_object_keys"] for row in rows)
        assert run.get(f"/knowledge/{item['document_id']}/revisions/{item['revision_id']}/assets/{name}").content == image
        run.record("html_md" if source == md else "embedded_docx", {
            **item, "image": name, "description": entry["description"], "chunks": len(rows),
            "dense_sparse_index_verified": True,
        })


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--resume", action="store_true", help="核对已有合成批次，不重新产生已受理的任务")
    parser.add_argument("--embedded-images", action="store_true", help="实测 HTML 图片引用和 DOCX 内嵌图片")
    args = parser.parse_args()
    name = "t2-nonpdf-embedded-images-live.json" if args.embedded_images else "t2-nonpdf-formats-live.json"
    run = LiveImport(name, resume=args.resume)
    try:
        (verify_embedded_images if args.embedded_images else verify_formats)(run)
    finally:
        run.client.close()

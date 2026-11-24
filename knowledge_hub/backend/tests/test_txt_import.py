from pathlib import Path

import pytest
from markdown_it import MarkdownIt

from app.errors import ValidationBusinessError
from app.workflows.ingestion.graph import IngestionGraphRunner
from app.workflows.ingestion.nodes.detect_document_type import DetectDocumentType
from app.workflows.ingestion.nodes.convert_to_markdown import ConvertToMarkdown
from app.workflows.ingestion.nodes.split_document import SplitDocument
from app.workflows.ingestion.plain_text import decode_text, markdown_to_text
from test_knowledge import imports, upload


def source(tmp_path, content):
    task_dir = tmp_path / "20261123" / "txt-attempt"
    task_dir.mkdir(parents=True)
    path = task_dir / "说明.txt"
    path.write_bytes(content)
    return {"task_id": task_dir.name, "workspace_dir": str(tmp_path),
            "source_id": "txt-revision", "unit_id": "txt-unit",
            "local_file_path": str(path), "original_filename": path.name,
            "original_object_key": "original.txt", "images": [], "warnings": []}


def convert(state):
    detected = DetectDocumentType()(state)
    assert detected["document_type"] == "txt" and "markdown_path" not in detected
    assert not Path(state["local_file_path"]).with_suffix(".md").exists()
    assert IngestionGraphRunner.route_document(detected) == "convert_to_markdown"
    state.update(detected)
    state.update(ConvertToMarkdown()(state))
    return state


def test_txt_literal_content_and_graph_routing(tmp_path):
    text = '# 不是标题\n*字面星号*\n| A | B |\n| --- | --- |\n<script>alert(1)</script>\n![图片](images/a.png)\n```\n``````\n    缩进\n'
    raw = ("\ufeff" + text.replace("\n", "\r\n")).encode("utf-8")
    state = source(tmp_path, raw)
    # 执行真实Graph与本地转换/切片，仅替换外部存储和模型节点。
    runner = IngestionGraphRunner({
        "process_markdown_images": lambda s: {"images": []},
        "embed_chunks": lambda s: {}, "write_milvus": lambda s: {},
    })
    nodes = []
    for update in runner.graph.stream(state, stream_mode="updates"):
        for name, values in update.items():
            nodes.append(name)
            state.update(values or {})
    assert nodes == ["detect_document_type", "convert_to_markdown", "process_markdown_images",
                     "split_document", "attach_metadata", "embed_chunks", "write_milvus"]
    markdown = Path(state["markdown_path"]).read_text(encoding="utf-8")
    assert markdown_to_text(markdown) == text
    tokens = MarkdownIt().parse(markdown)
    assert len(tokens) == 1 and tokens[0].type == "fence" and tokens[0].content == text + "\n"
    html = MarkdownIt().render(markdown)
    assert "<script>" not in html and "<h1>" not in html and "<img" not in html
    assert len(state["chunks"]) == 1
    assert state["chunks"][0]["title_path"] == []
    assert state["chunks"][0]["image_object_keys"] == []
    assert markdown_to_text(state["chunks"][0]["content"]) == text
    assert Path(state["local_file_path"]).read_bytes() == raw


def test_txt_long_table_like_text_splits_and_cached_markdown_replays(tmp_path):
    text = "# 字面标题\n| A | B |\n| --- | --- |\n<table>字面内容</table>\n" + "正文`*#|<>\\保持原样\n" * 300
    state = convert(source(tmp_path, text.encode("utf-8")))
    first = SplitDocument()(state)["chunks"]
    assert len(first) > 1
    for chunk in first:
        part = markdown_to_text(chunk["content"])
        assert part in text and len(part) <= 800
        assert chunk["title_path"] == [] and chunk["image_object_keys"] == []
        assert [t.type for t in MarkdownIt().parse(chunk["content"])] == ["fence"]
    assert markdown_to_text(first[0]["content"]).startswith("# 字面标题")
    assert markdown_to_text(first[-1]["content"]).endswith("保持原样\n")
    # Worker重试使用缓存MD，仍按原始TXT类型切片，不二次封装。
    state.update(document_type="md")
    assert SplitDocument()(state)["chunks"] == first


@pytest.mark.parametrize("raw,code", [
    ("中文".encode("gbk"), "TEXT_ENCODING_INVALID"),
    (b"a\x00b", "TEXT_CONTENT_INVALID"),
    (b"\xef\xbb\xbf \r\n\t", "TEXT_CONTENT_EMPTY"),
])
def test_txt_invalid_content_has_explicit_error(raw, code):
    with pytest.raises(ValidationBusinessError) as error:
        decode_text(raw)
    assert error.value.code == code


def test_txt_upload_rejects_invalid_encoding_before_task_creation(imports, login):
    client, sessions = imports
    header = login("curator")
    result = upload(client, header, name="bad.txt", content="中文".encode("gbk"))
    assert not result["items"]
    assert result["errors"][0]["status"] == 422
    assert "UTF-8" in result["errors"][0]["message"]
    result = upload(client, header, name="valid.txt", content="\ufeff# 字面内容".encode("utf-8"))
    assert len(result["items"]) == 1 and not result["errors"]


def test_native_markdown_still_uses_headings(tmp_path):
    path = tmp_path / "original.md"
    path.write_text("# 一级\n正文\n## 二级\n其他正文", encoding="utf-8")
    detected = DetectDocumentType()({"task_id": "md", "local_file_path": str(path)})
    assert IngestionGraphRunner.route_document(detected) == "process_markdown_images"
    chunks = SplitDocument()({**detected, "task_id": "md", "source_id": "md"})["chunks"]
    assert [c["title_path"] for c in chunks] == [["一级"], ["一级", "二级"]]

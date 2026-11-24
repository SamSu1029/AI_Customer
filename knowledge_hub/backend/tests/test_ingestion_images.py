import asyncio
import base64
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from threading import Event, Lock, get_ident
from types import SimpleNamespace

import fakeredis
import pytest
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import select

from app import ingestion_service
from app.errors import ExternalServiceError, ValidationBusinessError
from app.models import Chunk, Revision, Task
from app.task_api import event_stream
from app.task_events import TaskEventPublisher, TaskEventReader, stream_key
from app.workflows.ingestion.graph import IngestionGraphRunner
from app.workflows.ingestion.nodes import process_markdown_images as image_node
from test_knowledge import imports
from test_tasks import StreamRequest


PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/"
    "ScLbtAAAAABJRU5ErkJggg=="
)


@pytest.mark.parametrize("second_reason", ["stop", "length"])
def test_vision_description_retries_only_once_after_truncation(second_reason):
    calls = []

    def truncated(messages, **options):
        calls.append(options)
        first = len(calls) == 1
        return SimpleNamespace(
            text="" if first else "第二次返回的描述",
            response_metadata={"finish_reason": "length" if first else second_reason},
            usage_metadata={"output_tokens": 1023 if first else 2047},
        )

    model = SimpleNamespace(invoke=truncated)
    checked = []
    args = (model, PNG, "image/png", "", "")
    if second_reason == "stop":
        assert image_node.ProcessMarkdownImages.describe(
            *args, before_retry=lambda: checked.append("checked"),
        ) == "第二次返回的描述"
    else:
        with pytest.raises(ExternalServiceError) as error:
            image_node.ProcessMarkdownImages.describe(*args, before_retry=lambda: checked.append("checked"))
        assert error.value.code == "VISION_DESCRIPTION_TRUNCATED"
        assert error.value.details == {"finish_reason": "length", "output_tokens": 2047}
    assert checked == ["checked"]
    assert calls == [{"max_tokens": 1024}, {"max_tokens": 2048}]


@pytest.fixture
def image_runtime(monkeypatch, tmp_path):
    class Storage:
        objects = {}
        downloads = []

        def upload_bytes(self, *, object_name, content, **kwargs):
            self.objects[object_name] = content

        def download_bytes(self, *, object_name):
            return self.objects[object_name]

        def download_file(self, *, object_name, file_path):
            self.downloads.append((object_name, file_path))
            file_path.write_bytes(self.download_bytes(object_name=object_name))

    storage = Storage()
    settings = SimpleNamespace(workspace_dir=tmp_path, vision_concurrency=1)
    monkeypatch.setattr(image_node.MinioStorage, "from_settings", lambda _: storage)
    monkeypatch.setattr(image_node, "get_settings", lambda: settings)
    monkeypatch.setattr(ingestion_service, "get_settings", lambda: settings)
    return storage


def test_vision_window_refills_after_completion_and_keeps_document_order(image_runtime, tmp_path, monkeypatch):
    image_node.get_settings().vision_concurrency = 2
    directory = tmp_path / "images"
    directory.mkdir()
    original = tmp_path / "source.md"
    names = ("first", "second", "third")
    for name in names:
        (directory / f"{name}.png").write_bytes(name.encode())
    original.write_text(
        "\n\n".join(f"![{name}](images/{name}.png)" for name in (*names, "second")),
        encoding="utf-8",
    )
    state = {"markdown_path": str(original), "unit_id": "unit", "source_id": "revision"}
    first_started, third_started = Event(), Event()
    calls, results, clients, snapshots = [], [], [], []
    lock = Lock()
    running = peak = 0
    snapshot = object()
    coordinator_id = get_ident()

    def vision_settings():
        snapshots.append(get_ident())
        return snapshot

    def create_model(settings):
        assert settings is snapshot
        worker_id = get_ident()
        clients.append(worker_id)

        def invoke(messages, **_):
            nonlocal running, peak
            assert get_ident() == worker_id
            url = messages[1]["content"][0]["image_url"]["url"]
            name = base64.b64decode(url.split(",", 1)[1]).decode()
            with lock:
                calls.append(name)
                running += 1
                peak = max(peak, running)
            try:
                if name == "first":
                    first_started.set()
                    assert third_started.wait(5)
                elif name == "second":
                    assert first_started.wait(5)
                else:
                    third_started.set()
                return SimpleNamespace(text=f"摘要 {name}")
            finally:
                with lock:
                    running -= 1

        return SimpleNamespace(invoke=invoke)

    def checkpoint(values, *, images=None):
        assert get_ident() == coordinator_id
        if images is not None:
            results.append((images, tuple(values.get("image_description_cache", ()))))

    monkeypatch.setattr(image_node, "create_vision_model", create_model)
    node = image_node.ProcessMarkdownImages(checkpoint=checkpoint, vision_settings=vision_settings)
    output = node.process(state)
    assert peak == 2 and sorted(calls) == list(names)
    assert len(clients) == len(set(clients)) == 2 and snapshots == [coordinator_id]
    assert [counts["processed"] for counts, _ in results] == [0, 1, 2, 3]
    assert results[1][1] == ("second.png",)
    assert all(counts["total"] == 3 and counts["described"] == counts["processed"] and counts["failed"] == 0
               for counts, _ in results)
    assert [item["image_name"] for item in output["images"]] == [f"{name}.png" for name in names]
    assert Path(output["markdown_path"]).read_text(encoding="utf-8").count("![摘要 second](images/second.png)") == 2
    assert set(image_runtime.objects) == {f"knowledge_hub/v1/unit/revision/images/{name}.png" for name in names}
    retry = image_node.ProcessMarkdownImages(
        description_cache=node.description_cache, vision_settings=vision_settings,
    ).process(state)
    assert retry == output and sorted(calls) == list(names) and snapshots == [coordinator_id]


def test_two_documents_share_vision_slots_and_cancelled_waiters_do_not_leak(image_runtime, tmp_path, monkeypatch):
    image_node.get_settings().vision_concurrency = 2

    def document(name):
        directory = tmp_path / name / "images"
        directory.mkdir(parents=True)
        source = directory.parent / "source.md"
        for number in (1, 2):
            (directory / f"{number}.png").write_bytes(f"{name}{number}".encode())
        source.write_text("![one](images/1.png)\n\n![two](images/2.png)", encoding="utf-8")
        return {"markdown_path": str(source), "unit_id": "unit", "source_id": name}

    live, cancelled = document("live"), document("cancelled")
    both_active, waiting, cancel, release = Event(), Event(), Event(), Event()
    lock = Lock()
    calls, checkpoints = [], []
    slots = image_node._shared_vision_slots(2)
    acquire = slots.acquire

    def observe_acquire(*args, **kwargs):
        acquired = acquire(*args, **kwargs)
        if not acquired and kwargs.get("timeout") is not None:
            waiting.set()
        return acquired

    def invoke(messages, **_):
        url = messages[1]["content"][0]["image_url"]["url"]
        name = base64.b64decode(url.split(",", 1)[1]).decode()
        with lock:
            calls.append(name)
            if len(calls) == 2:
                both_active.set()
        assert release.wait(8)
        if name == "live1":
            raise ExternalServiceError("模型请求失败替身")
        return SimpleNamespace(text="另一份文档正常完成")

    def verify_cancelled():
        if cancel.is_set():
            raise ingestion_service.ImportCancelled()

    def checkpoint(_, *, images=None):
        if images is not None:
            checkpoints.append(images["processed"])

    monkeypatch.setattr(slots, "acquire", observe_acquire)
    monkeypatch.setattr(image_node, "create_vision_model", lambda _: SimpleNamespace(invoke=invoke))
    other = image_node.ProcessMarkdownImages(checkpoint=checkpoint, verify_active=verify_cancelled)
    with ThreadPoolExecutor(max_workers=2) as documents:
        working = documents.submit(image_node.ProcessMarkdownImages().process, live)
        try:
            assert both_active.wait(5)
            queued = documents.submit(other.process, cancelled)
            assert waiting.wait(3)
            assert sorted(calls) == ["live1", "live2"]
            cancel.set()
            with pytest.raises(ingestion_service.ImportCancelled):
                queued.result(timeout=4)
            assert not working.done()
        finally:
            release.set()
        result = working.result(timeout=5)

    assert sorted(calls) == ["live1", "live2"]
    assert checkpoints == [0] and not other.description_cache
    assert not (tmp_path / "cancelled" / "source_processed.md").exists()
    assert [item["status"] for item in result["images"]] == ["description_unavailable", "described"]
    assert len(result["warnings"]) == 1
    returned = [acquire(blocking=False) for _ in range(2)]
    for acquired in returned:
        if acquired:
            slots.release()
    assert returned == [True, True]


@pytest.mark.parametrize("stop_error", [ingestion_service.ImportCancelled, PermissionError])
def test_vision_stop_during_wait_does_not_submit_or_retry(image_runtime, tmp_path, monkeypatch, stop_error):
    image_node.get_settings().vision_concurrency = 2
    directory = tmp_path / "images"
    directory.mkdir()
    source = tmp_path / "source.md"
    names = ("first", "second", "third")
    for name in names:
        (directory / f"{name}.png").write_bytes(name.encode())
    source.write_text("\n\n".join(f"![](images/{name}.png)" for name in names), encoding="utf-8")
    both_started, release, stop, coordinator_observed = Event(), Event(), Event(), Event()
    calls, counts, coordinator_id = [], [], []
    lock = Lock()

    def invoke(messages, *, max_tokens):
        url = messages[1]["content"][0]["image_url"]["url"]
        name = base64.b64decode(url.split(",", 1)[1]).decode()
        with lock:
            calls.append((name, max_tokens))
            if len(calls) == 2:
                both_started.set()
        assert release.wait(5)
        return SimpleNamespace(text="", response_metadata={"finish_reason": "length"})

    def verify_active():
        if stop.is_set():
            if get_ident() == coordinator_id[0]:
                coordinator_observed.set()
            raise stop_error()

    def checkpoint(_, *, images=None):
        if images is not None:
            counts.append(images["processed"])

    monkeypatch.setattr(image_node, "create_vision_model", lambda _: SimpleNamespace(invoke=invoke))
    node = image_node.ProcessMarkdownImages(checkpoint=checkpoint, verify_active=verify_active)

    def process():
        coordinator_id.append(get_ident())
        return node.process({"markdown_path": str(source), "unit_id": "unit", "source_id": "revision"})

    with ThreadPoolExecutor(max_workers=1) as executor:
        task = executor.submit(process)
        try:
            assert both_started.wait(5)
            stop.set()
            assert coordinator_observed.wait(3) and not task.done()
        finally:
            release.set()
        with pytest.raises(stop_error):
            task.result(timeout=5)
    assert sorted(calls) == [("first", 1024), ("second", 1024)]
    assert counts == [0] and not node.description_cache
    assert not (tmp_path / "source_processed.md").exists()
    assert set(image_runtime.objects) == {f"knowledge_hub/v1/unit/revision/images/{name}.png" for name in names[:2]}


def test_image_description_stays_with_original_reference_through_index_input(
    image_runtime, tmp_path, monkeypatch,
):
    images = tmp_path / "images" / "sub"
    images.mkdir(parents=True)
    (images / "a b.png").write_bytes(PNG)
    (images.parent / "unused.png").write_bytes(PNG)
    markdown = '![原说明](<images/sub/a b.png> "原题名")'
    html = """<IMG ALT='原HTML说明' src="./images/sub/a%20b.png" width='50' style="object-fit: contain" data-note="alt='原属性'" />"""
    html_no_alt = '<img src="images/sub/a%20b.png" height="20">'
    skipped = f'\x60{markdown}\x60\n\n\x60\x60\x60md\n{html}\n\x60\x60\x60\n\n<!-- {html_no_alt} -->'
    content = ("# 流程\n\n" + "前" * 760 + markdown + " 【图片描述（自动生成）：旧说明】"
               + "后" * 700 + f"\n\n{html}\n\n{html_no_alt}\n\n{skipped}")
    source = tmp_path / "source.md"
    source.write_text(content, encoding="utf-8")
    calls, embedded = [], []
    summary = """先断电 [A] "开关" '关闭' <svg> & \\ ` | 】"""

    def describe(messages, **_):
        calls.append(messages)
        return SimpleNamespace(text=summary)

    monkeypatch.setattr(image_node, "create_vision_model", lambda _: SimpleNamespace(invoke=describe))
    from app.workflows.ingestion.nodes import embed_chunks

    def capture(texts):
        embedded.extend(texts)
        return {"dense": [[0.0] for _ in texts], "sparse": [{} for _ in texts]}

    monkeypatch.setattr(embed_chunks, "get_bge_m3_embedding", capture)
    state = IngestionGraphRunner({"write_milvus": lambda _: {}}).run({
        "task_id": "test", "unit_id": "unit", "source_id": "revision",
        "local_file_path": str(source), "original_object_key": "original.md",
    })
    output = Path(state["markdown_path"]).read_text(encoding="utf-8")
    assert source.read_text(encoding="utf-8") == content
    markdown_alt = r'''先断电 \[A\] "开关" '关闭' \<svg\> \& \\ &#96; &#124; 】'''
    html_alt = r'先断电 [A] &quot;开关&quot; &#x27;关闭&#x27; &lt;svg&gt; &amp; \ &#96; &#124; 】'
    expected_markdown = markdown.replace("原说明", markdown_alt)
    expected_html = html.replace("原HTML说明", html_alt)
    expected_no_alt = html_no_alt[:-1] + f' alt="{html_alt}">'
    assert all(markup in output for markup in (expected_markdown, expected_html, expected_no_alt, skipped))
    assert "图片描述（自动生成）" not in output and "旧说明" not in output
    key = "knowledge_hub/v1/unit/revision/images/sub/a b.png"
    assert image_runtime.objects == {key: PNG}
    assert state["images"] == [{"image_name": "sub/a b.png", "object_key": key,
                                "description": summary, "status": "described"}]
    assert len(calls) == 1 and calls[0][1]["content"][0]["image_url"]["url"].startswith("data:image/png;base64,")
    assert "前" in calls[0][1]["content"][1]["text"] and "后" in calls[0][1]["content"][1]["text"]
    with_description = [c for c in state["chunks"] if "先断电" in c["content"]]
    assert with_description and all(any(markup in c["content"] for c in with_description)
                                    for markup in (expected_markdown, expected_html, expected_no_alt))
    assert all(c["image_object_keys"] == [key] and any(c["content"] in text for text in embedded)
               and c["content_hash"] == hashlib.sha256(c["content"].encode()).hexdigest()
               for c in with_description)
    edit = tmp_path / "edit" / "draft.md"
    edit.parent.mkdir()
    edited_text = with_description[0]["content"].replace("前", "上")
    edit.write_text(edited_text, encoding="utf-8")
    updated = image_node.ProcessMarkdownImages(
        inherited_images=state["images"], requested_chunks=[{"content": edited_text, "title_path": []}],
    ).process({"markdown_path": str(edit), "unit_id": "unit", "source_id": "next"})
    assert len(calls) == 2 and updated["chunks"][0]["content"].count(expected_markdown) == 1
    new_key = "knowledge_hub/v1/unit/next/images/sub/a b.png"
    assert updated["images"][0]["object_key"] == new_key and image_runtime.objects[new_key] == PNG


def test_invalid_local_reference_and_worker_retry_preserve_images_and_warning(
    imports, login, image_runtime, tmp_path, monkeypatch,
):
    client, sessions = imports
    # imports fixture安装的存储替身只覆盖API，统一改用本测试的内存存储。
    monkeypatch.setattr(image_node.MinioStorage, "from_settings", lambda _: image_runtime)
    attempts = []

    def describe(messages, **_):
        text = messages[1]["content"][1]["text"]
        name = "failed" if "故障标记" in text.split("图片后文：", 1)[0][-5:] else "good"
        attempts.append(name)
        if name == "failed":
            raise ExternalServiceError("mock")
        return SimpleNamespace(text="正常描述")

    monkeypatch.setattr(image_node, "create_vision_model", lambda _: SimpleNamespace(invoke=describe))
    source = tmp_path / "checks.md"
    for reference, code in [
        ("images/missing.png", "IMAGE_NOT_FOUND"),
        ("images/%2e%2e/outside.png", "IMAGE_PATH_INVALID"),
        ("images/unsupported.tiff", "IMAGE_FORMAT_UNSUPPORTED"),
    ]:
        source.write_text(f"![原说明]({reference})", encoding="utf-8")
        with pytest.raises(ValidationBusinessError) as error:
            image_node.ProcessMarkdownImages().process({"markdown_path": str(source)})
        assert error.value.code == code
    assert not attempts

    real_upload = image_runtime.upload_bytes
    failed_save = False

    def interrupt_before_freeze(*, object_name, content, **kwargs):
        nonlocal failed_save
        if object_name.endswith("/normalized.md") and not failed_save:
            failed_save = True
            raise ExternalServiceError("模拟正文保存中断")
        return real_upload(object_name=object_name, content=content, **kwargs)

    monkeypatch.setattr(image_runtime, "upload_bytes", interrupt_before_freeze)
    monkeypatch.setattr(IngestionGraphRunner, "add_nodes", _without_index_nodes(IngestionGraphRunner.add_nodes))
    user = login("curator")
    text = ("# 维修\n\n正常标记![原说明](images/good.png)\n\n故障标记![失败原说明](images/failed.png)"
            '\n\n![](images/failed.png)\n\n<img src="images/failed.png" />')
    document = ("files", ("教程/images.md", text.encode()))
    incomplete = client.post("/api/v1/imports", headers=user, data={"submission_id": "no-image"},
                             files=[document]).raise_for_status().json()
    assert incomplete["items"] == []
    assert incomplete["errors"][0]["relative_path"] == "教程/images.md"
    assert "images/good.png" in incomplete["errors"][0]["message"]
    item = client.post("/api/v1/imports", headers=user, data={"submission_id": "with-images"}, files=[
        document, ("attachments", ("教程/images/good.png", PNG)),
        ("attachments", ("教程/images/failed.png", PNG)),
        ("attachments", ("教程/images/unused.png", PNG)),
    ]).raise_for_status().json()["items"][0]
    task_id = item["task_id"]
    task_url = f"/api/v1/tasks/{task_id}"
    detail_url = f"/api/v1/knowledge/{item['document_id']}"
    publisher = SimpleNamespace(publish=lambda *args: None)

    first = client.get(task_url, headers=user).json()
    ingestion_service.execute_import(sessions, publisher, task_id, first["attempt_id"])
    detail = client.get(detail_url, headers=user).json()["revisions"][0]
    assert detail["job"]["status"] == "failed" and "未生成" in detail["warnings"][0]
    failed_stage = detail["job"]["result"]["ingestion_progress"]["stages"][-1]
    assert failed_stage["node"] == "attach_metadata" and failed_stage["status"] == "failed"
    assert failed_stage["finished_at"] is not None
    retry = client.post(task_url + "/retry", headers=user)
    retry.raise_for_status()
    assert retry.json()["result"]["ingestion_progress"] == {"attempt_id": retry.json()["attempt_id"], "stages": []}
    ingestion_service.execute_import(sessions, publisher, task_id, retry.json()["attempt_id"])
    detail = client.get(detail_url, headers=user).json()["revisions"][0]
    assert attempts == ["good", "failed", "failed"]
    assert detail["status"] == "ready" and detail["images"] == ["good.png", "failed.png"]
    assert "failed.png" in detail["warnings"][0]
    assert detail["job"]["result"]["ingestion_progress"]["images"] == {
        "processed": 2, "total": 2, "described": 1, "failed": 1,
    }
    with sessions() as db:
        revision = db.get(Revision, item["revision_id"])
        task = db.get(Task, task_id)
        assert revision.markdown.count("![正常描述](images/good.png)") == 1
        assert "图片描述（自动生成）" not in revision.markdown
        assert "![失败原说明](images/failed.png)" in revision.markdown
        assert '![](images/failed.png)' in revision.markdown and '<img src="images/failed.png" />' in revision.markdown
        assert revision.markdown.encode() == image_runtime.objects[revision.markdown_object_key]
        assert task.result["images"][1]["status"] == "description_unavailable"
        assert set(task.result["uploaded_images"]) == {"good.png", "failed.png"}
        image_key = task.result["uploaded_images"]["good.png"]["object_key"]
        assert any("正常描述" in c.content for c in db.scalars(
            select(Chunk).where(Chunk.revision_id == revision.id)
        ))
    downloads = [path for key, path in image_runtime.downloads if key == image_key]
    assert len(downloads) == 2 and downloads[0] != downloads[1]
    assert all(path.parent.name == "images" and path.read_bytes() == PNG for path in downloads)
    asset = detail_url + f"/revisions/{item['revision_id']}/assets/failed.png"
    assert client.get(asset, headers=user).content == PNG


def test_folder_same_named_images_are_isolated_and_part_of_idempotency(
    imports, login, image_runtime, monkeypatch,
):
    client, sessions = imports
    monkeypatch.setattr(image_node.MinioStorage, "from_settings", lambda _: image_runtime)
    curator = login("curator")
    markdown = b"![panel](images/same.png)"
    other_image = PNG + b"test second image bytes"
    files = [
        ("files", ("A/manual.md", markdown)), ("files", ("B/manual.md", markdown)),
        ("attachments", ("A/images/same.png", PNG)), ("attachments", ("B/images/same.png", other_image)),
    ]

    def upload(files, submission="folder-same"):
        return client.post("/api/v1/imports", headers=curator, data={"submission_id": submission},
                           files=files).raise_for_status().json()

    result = upload(files)
    assert len(result["items"]) == 2 and not result["errors"]
    assert upload(files) == result
    changed_attachment = ("attachments", ("B/images/same.png", PNG + b"changed"))
    assert {item["status"] for item in upload([*files[:-1], changed_attachment])["errors"]} == {409}
    with sessions() as db:
        tasks = [db.get(Task, item["task_id"]) for item in result["items"]]
        keys = [task.result["uploaded_images"]["same.png"]["object_key"] for task in tasks]
        assert keys[0] != keys[1]
        assert [image_runtime.objects[key] for key in keys] == [PNG, other_image]
    assert upload([files[0], files[2]], "new-key-same-content")["errors"][0]["status"] == 409


def _without_index_nodes(add_nodes):
    def stubbed(runner):
        runner.overrides.update(
            embed_chunks=lambda state: {"chunks": state["chunks"]},
            write_milvus=lambda state: {"inserted_count": len(state["chunks"])},
        )
        return add_nodes(runner)
    return stubbed


def test_running_picture_node_is_visible_in_snapshot_and_sse(imports, login, image_runtime, monkeypatch):
    client, sessions = imports
    monkeypatch.setattr(image_node.MinioStorage, "from_settings", lambda _: image_runtime)
    monkeypatch.setattr(IngestionGraphRunner, "add_nodes", _without_index_nodes(IngestionGraphRunner.add_nodes))
    entered, release = Event(), Event()
    count = 0

    def blocked_picture(*_, **__):
        nonlocal count
        count += 1
        if count == 2:
            entered.set()
            assert release.wait(15)
        return SimpleNamespace(text="合成描述")

    monkeypatch.setattr(image_node, "create_vision_model", lambda _: SimpleNamespace(invoke=blocked_picture))
    manager = login("curator")
    submitted = client.post("/api/v1/imports", headers=manager, data={"submission_id": "progress"}, files=[
        ("files", ("docs/source.md", b"![first](images/one.png)\n\n![second](images/two.png)")),
        ("attachments", ("docs/images/one.png", PNG)),
        ("attachments", ("docs/images/two.png", PNG)),
    ]).raise_for_status().json()
    item = submitted["items"][0]
    task_url = f"/api/v1/tasks/{item['task_id']}"
    attempt = client.get(task_url, headers=manager).json()["attempt_id"]
    server = fakeredis.FakeServer()
    redis = fakeredis.FakeRedis(server=server, decode_responses=True)
    publisher = TaskEventPublisher(redis, max_length=100, ttl_seconds=60)
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=manager["Authorization"][7:])

    async def read_running_events():
        connection = fakeredis.FakeAsyncRedis(server=server, decode_responses=True)
        stream = event_stream(StreamRequest(client.app), item["task_id"], attempt,
                              "0-0", credentials, TaskEventReader(connection))
        try:
            return [await asyncio.wait_for(anext(stream), timeout=3) for _ in range(6)]
        finally:
            await stream.aclose()
            await connection.aclose()

    with ThreadPoolExecutor(max_workers=1) as pool:
        job = pool.submit(ingestion_service.execute_import, sessions, publisher, item["task_id"], attempt)
        try:
            assert entered.wait(8) and not job.done()
            snapshot = client.get(task_url, headers=manager).json()
            assert snapshot["status"] == "running" and snapshot["phase"] == "process_markdown_images"
            progress = snapshot["result"]["ingestion_progress"]
            assert progress["attempt_id"] == attempt
            phase = progress["stages"][-1]
            assert phase["node"] == "process_markdown_images" and phase["status"] == "running"
            assert phase["finished_at"] is None and datetime.fromisoformat(phase["started_at"]).utcoffset().total_seconds() == 0
            assert progress["stages"][-2]["status"] == "completed" and progress["stages"][-2]["finished_at"]
            assert progress["images"] == {"processed": 1, "total": 2, "described": 1, "failed": 0}
            messages = asyncio.run(read_running_events())
            assert "event: task_started" in messages[0]
            data = next(line[6:] for line in messages[-1].splitlines() if line.startswith("data: "))
            assert "event: progress" in messages[-1]
            assert json.loads(data)["data"]["ingestion_progress"] == progress
        finally:
            release.set()
        job.result(timeout=8)
    completed = client.get(task_url, headers=manager).json()
    assert completed["status"] == "completed"
    progress = completed["result"]["ingestion_progress"]
    assert progress["images"] == {"processed": 2, "total": 2, "described": 2, "failed": 0}
    names = [stage["node"] for stage in progress["stages"]]
    assert names.count("process_markdown_images") == 1 and "convert_to_markdown" not in names
    assert all(stage["status"] == "completed" and
               datetime.fromisoformat(stage["finished_at"]) >= datetime.fromisoformat(stage["started_at"])
               for stage in progress["stages"])
    events = redis.xrange(stream_key(item["task_id"], attempt))
    node_events = [json.loads(fields["data"])["ingestion_progress"]["stages"][-1]["status"]
                   for _, fields in events if fields["type"] == "progress"
                   and json.loads(fields["data"])["node"] == "process_markdown_images"]
    assert node_events == ["running", "running", "running", "running", "completed"]


def test_code_remote_and_txt_do_not_create_a_vision_client(tmp_path, monkeypatch):
    def unexpected(*_):
        pytest.fail("没有真实本地引用时不应初始化视觉模型")

    monkeypatch.setattr(image_node, "create_vision_model", unexpected)
    monkeypatch.setattr(image_node.MinioStorage, "from_settings", unexpected)
    monkeypatch.setattr(image_node, "get_settings", unexpected)
    path = tmp_path / "cached.md"
    text = ('原文 \x60![行内](images/missing.png)\x60\n\n\x60\x60\x60md\n'
            '<img src="images/missing.png">\n\x60\x60\x60\n'
            '![远程](https://example.invalid/image.png)')
    path.write_text(text, encoding="utf-8")
    node = image_node.ProcessMarkdownImages()
    assert node.process({"markdown_path": str(path)}) == {
        "markdown_path": str(path), "images": [], "warnings": [],
    }
    from app.workflows.ingestion.plain_text import text_to_markdown

    literal = text_to_markdown("![字面图片](images/missing.png)\r\n".replace("\r\n", "\n"))
    path.write_text(literal, encoding="utf-8")
    for state in [{"document_type": "txt"}, {"document_type": "md", "original_filename": "source.txt"}]:
        updates = node.process({**state, "markdown_path": str(path)})
        assert not updates["images"] and path.read_text(encoding="utf-8") == literal

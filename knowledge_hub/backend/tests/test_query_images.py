import hashlib
import json
from types import SimpleNamespace
from urllib.parse import quote
from uuid import uuid4

import pytest
from sqlalchemy import delete

from app import query_service
from app.integrations.minio import MinioStorage
from app.models import Chunk, Task, UnitGrant
from test_query_foundation import finish, query_runtime
from test_query_streaming import replay, start, streaming


@pytest.mark.parametrize("name", ["安装 截图#1.png", "setup/安装 截图#1.png"])
def test_cited_images_match_current_revision_and_disappear_after_revoke(streaming, monkeypatch, name):
    runtime = streaming
    task = start(runtime)
    revision = runtime.hit["revision_id"]
    escaped = quote(name, safe="")
    prefix = f"knowledge_hub/v1/{runtime.unit}/{revision}/images/"
    key = prefix + name
    description = "Python 安装成功。"
    blobs = b"synthetic-png-bytes"
    calls = []

    def download_bytes(*, object_name):
        calls.append(object_name)
        assert object_name == key
        return blobs

    monkeypatch.setattr(MinioStorage, "from_settings", lambda _settings: SimpleNamespace(download_bytes=download_bytes))
    cited_again, unseen = uuid4().hex, uuid4().hex
    first = f"![{description}](<images/{escaped}>) `![](images/code.png)` ![](https://example.invalid/sample.png)"
    second = f'<img src="images/{escaped}" alt="{description}">'
    third = "![从未引用的图](images/other.png)"
    with runtime.sessions() as db:
        chunk = db.get(Chunk, runtime.chunk)
        chunk.content, chunk.content_hash = first, hashlib.sha256(first.encode()).hexdigest()
        for index, chunk_id, text in ((1, cited_again, second), (2, unseen, third)):
            db.add(Chunk(id=chunk_id, revision_id=revision, chunk_index=index, title_path=[],
                         content=text, content_hash=hashlib.sha256(text.encode()).hexdigest()))
        db.add(Task(id=str(uuid4()), attempt_id=str(uuid4()), owner_id="user-alice", owner_token_version=1,
                    revision_id=revision, kind="knowledge_import", queue="hub_ingestion", status="completed",
                    idempotency_key=uuid4().hex, result={"images": [{"image_name": name, "description": description,
                    "object_key": key}, *[{"image_name": other, "object_key": prefix + other}
                                          for other in ("code.png", "sample.png", "other.png")]]}))
        db.commit()

    tid, aid = task["task_id"], task["attempt_id"]
    assert query_service.claim_query(runtime.sessions, tid, aid)
    query_service.save_basis(runtime.sessions, tid, aid, [runtime.chunk, cited_again, unseen])
    query_service.complete_query(runtime.sessions, tid, aid, answer="安装成功[1][2]。", citations=[
        {"citation_id": 1, "chunk_id": runtime.chunk}, {"citation_id": 2, "chunk_id": cited_again},
    ])
    runtime.publisher.publish(tid, aid, "task_started", {})
    runtime.publisher.publish(tid, aid, "task_completed", {})

    image_url = f"/api/v1/knowledge/{runtime.unit}/revisions/{revision}/assets/{escaped}"
    expected = {"name": name, "description": description, "url": image_url, "citation_ids": [1, 2]}
    snapshot_url = f"/api/v1/tasks/{tid}"
    history_url = f"/api/v1/conversations/{runtime.cid}"
    source_url = f'/api/v1/turns/{task["turn_id"]}/sources/{runtime.chunk}'
    assert runtime.client.get(snapshot_url, headers=runtime.header).json()["result"]["images"] == [expected]
    assert runtime.client.get(history_url, headers=runtime.header).json()["turns"][0]["images"] == [expected]
    assert runtime.client.get(source_url, headers=runtime.header).json()["images"] == [{**expected, "citation_ids": [1]}]
    terminal = json.loads(replay(runtime, task)[-1].strip().split("data: ", 1)[1])["data"]
    assert terminal["result"]["images"] == [expected] and key not in str(terminal)
    asset = runtime.client.get(image_url, headers=runtime.header)
    assert asset.content == blobs and asset.headers["content-type"] == "image/png"

    with runtime.sessions() as db:
        db.execute(delete(UnitGrant).where(UnitGrant.unit_id == runtime.unit))
        db.commit()
    assert runtime.client.get(snapshot_url, headers=runtime.header).json()["result"]["images"] == []
    assert runtime.client.get(history_url, headers=runtime.header).json()["turns"][0]["images"] == []
    assert runtime.client.get(source_url, headers=runtime.header).status_code == 404
    assert runtime.client.get(image_url, headers=runtime.header).status_code == 404 and calls == [key]
    message = replay(runtime, task)[-1]
    assert "access_revoked" in message and image_url not in message


def test_text_only_answer_includes_empty_image_lists(streaming):
    runtime = streaming
    task = start(runtime)
    finish(runtime.sessions, task, [runtime.chunk])
    snapshot = runtime.client.get(f'/api/v1/tasks/{task["task_id"]}', headers=runtime.header).json()
    assert snapshot["result"]["images"] == [] and snapshot["result"]["citations"]
    history = runtime.client.get(f"/api/v1/conversations/{runtime.cid}", headers=runtime.header).json()["turns"][0]
    assert history["images"] == []
    assert runtime.client.get(history["citations"][0]["url"], headers=runtime.header).json()["images"] == []

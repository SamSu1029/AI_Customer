from uuid import uuid4
import pytest
from pydantic import SecretStr
from sqlalchemy import select, func

from app.models import Revision, Task, KnowledgeUnit


@pytest.fixture
def imports(setup, monkeypatch):
    from app.integrations.minio import MinioStorage
    client, settings, sessions = setup
    client.app.state.settings = settings.model_copy(update={"redis_url": SecretStr("redis://localhost:6379/15")})
    class Sender:
        def send_task(self, *args, **kwargs): pass
    client.app.state.task_sender = Sender()
    class Storage:
        objects = {}
        def upload_bytes(self, *, object_name, content, **kwargs): self.objects[object_name] = content
        def download_bytes(self, *, object_name): return self.objects[object_name]
    monkeypatch.setattr(MinioStorage, "from_settings", lambda settings: Storage())
    return client, sessions


def upload(client, headers, name="sample.md", content=b"# sample\n\noriginal", key=None):
    result = client.post("/api/v1/imports", headers=headers,
        data={"category_id": "default", "submission_id": key or uuid4().hex},
        files=[("files", (name, content))])
    assert result.status_code == 202, result.text
    return result.json()


def ready(sessions, item, text="original"):
    with sessions() as db:
        rev = db.get(Revision, item["revision_id"])
        rev.status, rev.markdown = "ready", text
        db.get(Task, item["task_id"]).status = "completed"
        db.commit()


def test_batch_partial_errors_and_idempotency(imports, login):
    client, sessions = imports
    header = login("curator")
    response = client.post("/api/v1/imports", headers=header, data={"submission_id": "batch"},
        files=[("files", ("old.doc", b"unsupported")), ("files", ("folder/valid.md", b"# allowed"))])
    data = response.json()
    assert len(data["items"]) == 1 and data["errors"][0]["status"] == 422
    item = upload(client, header, key="same-request")["items"][0]
    assert upload(client, header, key="same-request")["items"][0] == item
    assert upload(client, header)["errors"][0]["status"] == 409
    assert upload(client, header, content=b"changed", key="same-request")["errors"][0]["status"] == 409
    with sessions() as db:
        assert db.scalar(select(func.count()).select_from(Task)) == 2
        assert db.scalar(select(func.count()).select_from(KnowledgeUnit)) == 2


def test_manual_publish_admin_access_and_grant_revocation(imports, login):
    client, sessions = imports
    manager, alice, admin = login("curator"), login("alice"), login("admin")
    item = upload(client, manager)["items"][0]
    url = "/api/v1/knowledge/"+item["document_id"]
    assert client.get("/api/v1/tasks/"+item["task_id"], headers=alice).status_code == 403
    body={"revision_id": item["revision_id"], "expected_row_version": 1}
    assert client.post(url+"/publish", headers=manager, json=body).status_code == 409
    ready(sessions, item)
    assert client.get(url+"/source", headers=admin).status_code == 404
    assert client.post(url+"/publish", headers=manager, json=body).status_code == 200
    assert client.get(url+"/source", headers=admin).status_code == 200
    assert client.get(url+"/source", headers=alice).status_code == 404
    response=client.put(url+"/grants", headers=manager, json={"grants":[{"kind":"global"}],"expected_row_version":2})
    assert response.status_code == 200
    assert client.get(url+"/source", headers=alice).text == "original"
    from app.integrations.minio import MinioStorage
    key = f'knowledge_hub/v1/{item["document_id"]}/{item["revision_id"]}/images/test.png'
    MinioStorage.from_settings(None).upload_bytes(object_name=key, content=b"test-image")
    with sessions() as db:
        db.get(Task, item["task_id"]).result = {"images": [{"image_name": "test.png", "object_key": key}]}
        db.commit()
    asset_url = url+f'/revisions/{item["revision_id"]}/assets/test.png'
    assert client.get(asset_url, headers=alice).content == b"test-image"
    assert client.put(url+"/grants", headers=manager, json={"grants":[],"expected_row_version":3}).status_code == 200
    assert client.get(url+"/source", headers=alice).status_code == 404
    assert client.get(asset_url, headers=alice).status_code == 404


def test_edit_keeps_old_publication_and_checks_version(imports, login):
    client,sessions=imports
    manager,admin=login("curator"),login("admin")
    item=upload(client,manager)["items"][0];ready(sessions,item)
    url="/api/v1/knowledge/"+item["document_id"]
    client.post(url+"/publish",headers=manager,json={"revision_id":item["revision_id"],"expected_row_version":1}).raise_for_status()
    edit={"provenance_revision_id":item["revision_id"],"chunks":[{"content":"new content","title_path":[]}],"expected_row_version":2}
    response=client.post(url+"/revisions",headers=manager,json=edit)
    assert response.status_code==202,response.text
    assert client.get(url+"/source",headers=admin).text=="original"
    assert client.post(url+"/revisions",headers=manager,json=edit).status_code==409
    revised=response.json();ready(sessions,revised,"new content")
    assert client.get(url+"/source",headers=admin).text=="original"
    assert client.post(url+"/publish",headers=manager,json={"revision_id":revised["revision_id"],"expected_row_version":3}).status_code==200
    assert client.get(url+"/source",headers=admin).text=="new content"

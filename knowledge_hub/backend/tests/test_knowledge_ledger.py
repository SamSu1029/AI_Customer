from datetime import datetime, timezone
from pathlib import Path

from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, select, text

from app.models import KnowledgeUnit, Revision, Task
from test_knowledge import imports, ready, upload


def test_manage_ledger_tracks_the_display_revision_and_keeps_read_acl_separate(imports, login):
    client, sessions = imports
    curator, alice = login("curator"), login("alice")
    root = "/api/v1/knowledge"
    original = upload(client, curator, name="Travel 100%.TXT", content=b"first")["items"][0]
    unit_id = original["document_id"]
    url = f"{root}/{unit_id}"
    assert client.get(root, headers=curator).json()[0]["updated_at"] is not None
    with sessions() as db:
        db.get(KnowledgeUnit, unit_id).updated_at = None
        db.commit()
    legacy = client.get(root, headers=curator).json()[0]
    assert legacy["updated_at"] is None and legacy["processing_status"] == "queued"
    assert legacy["display_format"] == "txt" and legacy["publication_status"] == "unpublished"

    category = client.post("/api/v1/categories", headers=curator, json={"name": "制度"}).raise_for_status().json()
    metadata = {"title": "Travel 100% 手册", "enabled": True, "category_id": category["id"],
                "expected_row_version": 1}
    changed = client.put(url, headers=curator, json=metadata).raise_for_status().json()
    after_update = client.get(root, headers=curator).json()[0]
    assert after_update["category_id"] == category["id"]
    assert datetime.fromisoformat(after_update["updated_at"]).tzinfo == timezone.utc
    metadata["expected_row_version"] = changed["row_version"]
    assert client.put(url, headers=curator, json=metadata).json()["row_version"] == changed["row_version"]
    assert client.get(root, headers=curator).json()[0]["updated_at"] == after_update["updated_at"]

    ready(sessions, original, text="原文")
    client.post(url + "/publish", headers=curator, json={
        "revision_id": original["revision_id"], "expected_row_version": 2,
    }).raise_for_status()
    revised = client.post(url + "/revisions", headers=curator, json={
        "provenance_revision_id": original["revision_id"], "expected_row_version": 3,
        "chunks": [{"content": "新修订"}],
    }).raise_for_status().json()
    client.put(url + "/grants", headers=curator, json={
        "grants": [{"kind": "department", "subject_id": "dept-root"}], "expected_row_version": 4,
    }).raise_for_status()
    departments = client.get(root + "/principals", headers=curator).json()["departments"]
    assert next(row for row in departments if row["id"] == "dept-sales")["parent_id"] == "dept-root"
    read = root + "?mode=read"
    assert client.get(read, headers=alice).json() == []
    assert client.get(root, headers=alice).json() == []

    filters = {"category_id": category["id"], "title": "travel 100%", "format": "md", "enabled": "true",
               "publication_status": "published"}
    rows = client.get(root, headers=curator, params=filters).raise_for_status().json()
    assert len(rows) == 1
    row = rows[0]
    assert row["active_revision_id"] == original["revision_id"]
    assert row["display_revision_id"] == revised["revision_id"]
    assert row["display_format"] == "md" and row["processing_status"] == "queued"
    assert row["grant_labels"] == [{"kind": "department", "subject_id": "dept-root", "label": "演示公司"}]
    for overrides in ({"format": "txt"}, {"title": "_"}, {"enabled": "false"},
                      {"publication_status": "unpublished"}):
        assert client.get(root, headers=curator, params={**filters, **overrides}).json() == []

    client.put(url + "/grants", headers=curator, json={
        "grants": [{"kind": "global"}], "expected_row_version": 5,
    }).raise_for_status()
    ordinary = client.get(read, headers=alice).json()[0]
    assert ordinary["active_revision_id"] == original["revision_id"]
    assert not {"grant_labels", "display_revision_id", "updated_at"} & ordinary.keys()


def test_batch_preserves_same_basename_positions_and_only_replays_original_request(imports, login):
    client, sessions = imports
    curator = login("curator")

    def submit(key, files):
        return client.post("/api/v1/imports", headers=curator, data={"submission_id": key},
                           files=files).raise_for_status().json()

    files = [
        ("files", ("a/same.txt", b"first")),
        ("files", ("b/same.txt", b"\xff")),
        ("files", ("c/same.txt", b"third")),
    ]
    first = submit("folder", files)
    assert [(item["file_index"], item["relative_path"]) for item in first["items"]] == [
        (0, "a/same.txt"), (2, "c/same.txt"),
    ]
    assert first["errors"][0] == {
        "file_index": 1, "relative_path": "b/same.txt", "filename": "same.txt",
        "status": 422, "message": "TXT须为UTF-8编码，请转换编码后上传",
    }
    assert submit("folder", files) == first
    assert {x["status"] for x in submit("folder", files[::2])["errors"]} == {409}
    renamed = [("files", ("other/same.txt", b"first")), *files[1:]]
    assert submit("folder", renamed)["items"] == []
    fixed = submit("folder-fix", [("files", ("b/same.txt", b"corrected"))])
    assert fixed["items"][0]["relative_path"] == "b/same.txt"
    invalid = submit("windows-reserved", [("files", ("nested/CON.txt", b"invalid name"))])
    assert invalid["errors"][0]["status"] == 422
    task_id = first["items"][0]["task_id"]
    with sessions() as db:
        tasks = db.scalars(select(Task).where(Task.kind == "knowledge_import")).all()
        assert len(tasks) == 3
        task = db.get(Task, task_id)
        assert task.result["relative_path"] == "a/same.txt"
        task.status = "failed"
        db.get(Revision, task.revision_id).status = "failed"
        db.commit()
    client.post(f"/api/v1/tasks/{task_id}/retry", headers=login("admin")).raise_for_status()
    assert submit("folder", files) == first


def test_updated_at_migration_extends_the_existing_head_without_backfill():
    backend = Path(__file__).resolve().parents[1]
    config = Config()
    config.set_main_option("script_location", (backend / "migrations_v1").as_posix())
    directory = ScriptDirectory.from_config(config)
    assert len(directory.get_heads()) == 1
    revision = directory.get_revision("86bc902d14e7")
    assert revision.down_revision == "3a91c27d0e54"
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text("ATTACH DATABASE ':memory:' AS hub_v1"))
        conn.execute(text("CREATE TABLE hub_v1.knowledge_units (id TEXT PRIMARY KEY)"))
        conn.execute(text("INSERT INTO hub_v1.knowledge_units VALUES ('legacy')"))
        conn.execute(text("CREATE TABLE knowledge_units (id TEXT PRIMARY KEY)"))
        with Operations.context(MigrationContext.configure(conn)):
            revision.module.upgrade()
            assert conn.execute(text("SELECT id, updated_at FROM hub_v1.knowledge_units")).one() == ("legacy", None)
            assert [column["name"] for column in inspect(conn).get_columns("knowledge_units")] == ["id"]
            revision.module.downgrade()
            assert conn.scalar(text("SELECT id FROM hub_v1.knowledge_units")) == "legacy"
    engine.dispose()

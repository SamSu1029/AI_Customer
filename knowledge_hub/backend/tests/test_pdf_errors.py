from pathlib import Path
import zipfile

import pytest
import httpx

from app.config import Settings
from app.errors import ExternalServiceError
from app.models import Revision, Task
from app.workflows.ingestion.nodes.convert_to_markdown import ConvertToMarkdown
from test_knowledge import imports, upload


def test_mineru_parse_failure_preserves_reason_and_stage(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, database_url="sqlite://",
                        jwt_secret="test-only-not-a-live-secret-0123456789", mineru_token="test-only")
    task_dir = tmp_path / "20261123" / "test-attempt"
    task_dir.mkdir(parents=True)
    pdf = task_dir / "document.pdf"
    pdf.write_bytes(b"%PDF-1.7")
    response = httpx.Response(200, json={"code": 0, "data": {"extract_result": [
        {"state": "failed", "err_msg": "retry limit reached (5 attempts), please replace the file"}]}})
    monkeypatch.setattr(httpx, "get", lambda *args, **kwargs: response)
    node = ConvertToMarkdown(settings, batch_id="existing-batch")
    with pytest.raises(ExternalServiceError) as error:
        node({"task_id": "test-attempt", "workspace_dir": str(tmp_path),
              "local_file_path": str(pdf), "document_type": "pdf"})
    assert error.value.code == "MINERU_PARSE_FAILED"
    assert "retry limit reached (5 attempts)" in error.value.message
    assert error.value.details["node"] == "convert_to_markdown"


@pytest.mark.parametrize("error_code,expected_batch", [
    ("MINERU_PARSE_FAILED", "new-batch"),
    ("EXTERNAL_SERVICE_ERROR", "existing-batch"),
])
def test_pdf_retry_resubmits_only_terminal_failed_batch(
    imports, login, tmp_path, monkeypatch, error_code, expected_batch,
):
    client, sessions = imports
    headers = login("curator")
    original = b"%PDF-1.7 test document"
    item = upload(client, headers, name="document.pdf", content=original)["items"][0]
    with sessions() as db:
        task = db.get(Task, item["task_id"])
        old_attempt = task.attempt_id
        task.status, task.phase, task.error_code = "failed", "convert_to_markdown", error_code
        task.result = {**task.result, "mineru_batch_id": "existing-batch", "error_message": "old failure"}
        revision = db.get(Revision, item["revision_id"])
        original_key = revision.original_object_key
        revision.status = "failed"
        db.commit()

    retry = client.post(f"/api/v1/tasks/{item['task_id']}/retry", headers=headers).raise_for_status().json()
    assert retry["attempt_id"] != old_attempt and retry["status"] == "queued"
    assert retry["error_code"] is None and "error_message" not in retry["result"]
    with sessions() as db:
        revision = db.get(Revision, item["revision_id"])
        assert revision.status == "pending" and revision.original_object_key == original_key
        batch_id = db.get(Task, item["task_id"]).result.get("mineru_batch_id")

    task_dir = tmp_path / "20261123" / retry["attempt_id"]
    task_dir.mkdir(parents=True)
    pdf = task_dir / "document.pdf"
    pdf.write_bytes(original)
    result_zip = task_dir / "result.zip"
    with zipfile.ZipFile(result_zip, "w") as archive:
        archive.writestr("full.md", "# converted")
    uploads, queried, checkpoints = [], [], []

    def upload_pdf(self, path):
        uploads.append(path.read_bytes())
        return "new-batch"

    def wait_for_result(self, batch):
        queried.append(batch)
        return "https://mineru.invalid/result.zip"

    monkeypatch.setattr(ConvertToMarkdown, "upload_pdf_to_mineru", upload_pdf)
    monkeypatch.setattr(ConvertToMarkdown, "wait_for_mineru_result", wait_for_result)
    monkeypatch.setattr(ConvertToMarkdown, "download_zip", staticmethod(lambda *args: result_zip))
    node = ConvertToMarkdown(batch_id=batch_id, checkpoint=checkpoints.append)
    result = node({"task_id": retry["attempt_id"], "workspace_dir": str(tmp_path),
                   "local_file_path": str(pdf), "document_type": "pdf"})
    assert queried == [expected_batch]
    assert uploads == ([original] if expected_batch == "new-batch" else [])
    assert checkpoints == ([{"mineru_batch_id": "new-batch"}] if uploads else [])
    assert Path(result["markdown_path"]).read_text(encoding="utf-8") == "# converted"

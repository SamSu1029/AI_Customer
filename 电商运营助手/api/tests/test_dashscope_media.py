import json
from pathlib import Path

import httpx
import pytest

from app.core.config import Settings
from app.models import CreativePlan, CreativePlanType
from app.services import image_generation as image, video_generation as video
from app.services import image_generation_qwen as qwen, video_generation_qwen as wan
from app.services.dashscope_settings import resolve_media_settings


@pytest.fixture(autouse=True)
def forbid_real_http(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Real HTTP is forbidden in media tests")
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)


def settings(**overrides):
    values = dict(_env_file=None, DATABASE_URL="sqlite://", LLM_API_KEY="test-key",
                  LLM_BASE_URL="https://workspace.example/compatible-mode/v1",
                  IMAGE_PROVIDER="dashscope", VIDEO_PROVIDER="dashscope",
                  QWEN_IMAGE_BASE_URL=None, QWEN_IMAGE_API_KEY=None,
                  WAN_VIDEO_BASE_URL=None, WAN_VIDEO_API_KEY=None)
    return Settings(**(values | overrides))


@pytest.mark.parametrize("prefix", ["qwen_image", "wan_video"])
def test_credentials_fallback_and_override(prefix):
    result = resolve_media_settings(settings(), prefix)
    assert getattr(result, prefix + "_base_url") == "https://workspace.example/api/v1"
    assert getattr(result, prefix + "_api_key") == "test-key"
    s = settings(**{prefix.upper() + "_BASE_URL": "https://other.example/api/v1",
                    prefix.upper() + "_API_KEY": "other-key"})
    result = resolve_media_settings(s, prefix)
    assert getattr(result, prefix + "_api_key") == "other-key"
    assert getattr(result, prefix + "_base_url") == "https://other.example/api/v1"


@pytest.mark.parametrize("kind,model", [("image", "qwen-image-3.0"), ("image", "qwen-image-3.0-pro"),
                                       ("video", "wan3.0-video-prime"), ("video", "wan3.0-video")])
def test_submit_poll_download_and_provider_dispatch(monkeypatch, tmp_path, kind, model):
    calls = []
    def handler(request):
        calls.append(request)
        if request.method == "POST":
            body = json.loads(request.content)
            assert body["model"] == model
            assert request.headers["Authorization"] == "Bearer test-key"
            assert request.headers["X-DashScope-Async"] == "enable"
            if kind == "image":
                assert request.url.path == "/api/v1/services/aigc/image-generation/generation"
                assert body["input"]["messages"][0]["content"] == [{"text": "商品特写"}]
            else:
                assert request.url.path == "/api/v1/services/aigc/video-generation/video-synthesis"
                assert body["parameters"]["duration"] == 5
                assert body["parameters"]["resolution"] == "720P"
            return httpx.Response(200, json={"output": {"task_id": "test-task"}})
        if request.url.path == "/api/v1/tasks/test-task":
            assert "X-DashScope-Async" not in request.headers
            output = {"task_status": "SUCCEEDED"}
            if kind == "image":
                output["choices"] = [{"message": {"content": [{"image": "https://asset.example/result"}]}}]
            else:
                output["video_url"] = "https://asset.example/result"
            return httpx.Response(200, json={"output": output})
        assert str(request.url) == "https://asset.example/result"
        assert "Authorization" not in request.headers
        return httpx.Response(200, content=b"fake-media")
    real_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(qwen, "GENERATED_IMAGES_DIR", tmp_path)
    monkeypatch.setattr(wan, "GENERATED_VIDEOS_DIR", tmp_path)
    plan = CreativePlan(id=1, title="测试", type=CreativePlanType.MAIN_IMAGE if kind == "image" else CreativePlanType.VIDEO_SCRIPT,
                        content={"image_prompt": "商品特写", "video_prompt": "商品特写"})
    s = settings(**{("QWEN_IMAGE_MODEL" if kind == "image" else "WAN_VIDEO_MODEL"): model})
    result = (qwen.generate_main_image_asset_by_qwen if kind == "image" else video.generate_video_asset)(plan, settings=s)
    assert result["model"] == model and result["provider"] == "dashscope"
    assert len(calls) == 3
    assert (tmp_path / Path(result["url"]).name).read_bytes() == b"fake-media"


@pytest.mark.parametrize("module,poll,prefix,error", [
    (qwen, "_poll_qwen_image_task", "qwen_image", image.ImageGenerationError),
    (wan, "poll_wan_video_task", "wan_video", video.VideoGenerationError),
])
@pytest.mark.parametrize("status", ["FAILED", "CANCELED", "UNKNOWN", "SUCCEEDED", "RUNNING"])
def test_poll_failure_missing_url_and_timeout(monkeypatch, module, poll, prefix, error, status):
    request_name = "_request_qwen_json" if module is qwen else "_request_wan_json"
    monkeypatch.setattr(module, request_name, lambda **kw: {"output": {"task_status": status}})
    monkeypatch.setattr(module.time, "sleep", lambda _: None)
    s = resolve_media_settings(settings(**{prefix.upper() + "_POLL_MAX_ATTEMPTS": 1}), prefix)
    with pytest.raises(error):
        getattr(module, poll)("test-task", s)


def test_unknown_model_rejected_before_http():
    plan = CreativePlan(id=1, type=CreativePlanType.MAIN_IMAGE, title="测试", content={})
    with pytest.raises(image.ImageGenerationNotConfiguredError):
        qwen.generate_main_image_asset_by_qwen(plan, settings=settings(QWEN_IMAGE_MODEL="jimeng_t2i_v30"))


def test_video_references_rejected_before_http():
    plan = CreativePlan(id=1, type=CreativePlanType.VIDEO_SCRIPT, title="测试",
                        content={"reference_images": ["https://asset.example/a.png"]})
    with pytest.raises(video.VideoGenerationError, match="reference_images"):
        video.generate_video_asset(plan, settings=settings())


@pytest.mark.parametrize("provider,expected", [("jimeng", "jimeng"), ("qwen", "qwen"),
                                              ("dashscope", "qwen"), ("aliyun", "qwen")])
def test_job_selects_image_service_and_saves_asset(monkeypatch, provider, expected):
    from types import SimpleNamespace
    from app.models import GenerationJobKind
    from app.services import generation_jobs as jobs

    calls = []
    saved = []
    monkeypatch.setattr(jobs, "get_settings", lambda: SimpleNamespace(image_provider=provider))
    def fake(name):
        def generate(plan):
            calls.append(name)
            return {"url": "/uploads/test.png", "provider": name}
        return generate
    monkeypatch.setattr(jobs, "generate_main_image_asset", fake("jimeng"))
    monkeypatch.setattr(jobs, "generate_main_image_asset_by_qwen", fake("qwen"))
    monkeypatch.setattr(jobs, "create_generated_asset", lambda *args: saved.append(args))
    plan = CreativePlan(id=1, type=CreativePlanType.MAIN_IMAGE, title="测试", content={})
    job = SimpleNamespace(id=10, kind=GenerationJobKind.MAIN_IMAGE_ASSET)
    result = jobs._generate_asset(None, job, plan)
    assert calls == [expected]
    assert plan.content["generated_images"] == [result]
    assert len(saved) == 1 and saved[0][2:] == ("image", result, 10)


def test_job_unknown_image_provider_does_not_write(monkeypatch):
    from types import SimpleNamespace
    from app.models import GenerationJobKind
    from app.services import generation_jobs as jobs
    monkeypatch.setattr(jobs, "get_settings", lambda: SimpleNamespace(image_provider="unknown"))
    monkeypatch.setattr(jobs, "create_generated_asset", lambda *args: pytest.fail("Unexpected write"))
    plan = CreativePlan(id=1, type=CreativePlanType.MAIN_IMAGE, title="测试", content={})
    with pytest.raises(image.ImageGenerationNotConfiguredError):
        jobs._generate_asset(None, SimpleNamespace(id=10, kind=GenerationJobKind.MAIN_IMAGE_ASSET), plan)
    assert plan.content == {}

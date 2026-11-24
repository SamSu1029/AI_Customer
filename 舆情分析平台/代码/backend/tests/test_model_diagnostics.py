"""仅使用合成HTTP响应验证失败留存；不调用真实模型，不重标历史结果。"""
import json
from pathlib import Path
import httpx
import pytest
from app import db
from app.llm import ModelClient,ModelError,FIXTURES

@pytest.fixture
def boundary(monkeypatch,tmp_path):
    monkeypatch.setattr(db,"RUNTIME",tmp_path)
    for key,value in {"OPINION_LLM_KEY":"unit-test-secret-never-a-real-key","OPINION_LLM_BASE_URL":"https://offline.invalid/v1","OPINION_LLM_MODEL":"offline-stub","OPINION_ALLOW_PAID":"1"}.items():monkeypatch.setenv(key,value)
    item=json.loads((FIXTURES/"raw.jsonl").read_text(encoding="utf-8").splitlines()[0])
    entry=json.loads((FIXTURES/"semantic_mock.json").read_text(encoding="utf-8"))["M01"]
    valid={k:v for k,v in entry.items() if k not in ["fixture_group","fixture_event","review_status","label_origin"]}
    return tmp_path,item,valid

def response(value):
    text=value if isinstance(value,str) else json.dumps(value,ensure_ascii=False)
    return httpx.Response(200,json={"choices":[{"message":{"content":text}}],"usage":{"prompt_tokens":100,"completion_tokens":100}})

def records(path):
    return sorted([json.loads(p.read_text(encoding="utf-8")) for p in (path/"diagnostics").glob("*.json")],key=lambda x:x["attempt"])

def test_invalid_span_kept_rejected_and_secret_redacted(boundary,monkeypatch):
    path,item,valid=boundary
    invalid={**valid,"entities":[{"type":"product","name":"unit-test-secret-never-a-real-key","span":"澄星X1"}]}
    sent=[]
    def post(*args,**kwargs):
        sent.append(kwargs["json"]);return response(invalid)
    monkeypatch.setattr(httpx,"post",post)
    client=ModelClient("live",{"max_calls":2,"max_input_tokens":80000,"max_output_tokens":20000})
    with pytest.raises(ModelError,match="INVALID_ENTITY_SPAN"):client.semantic(item)
    assert client.calls==2 and len(client.diagnostic_refs)==2 and not list((path/"cache").glob("*.json"))
    for record in records(path):
        assert record["status"]=="rejected" and record["error_code"]=="INVALID_ENTITY_SPAN"
        assert "澄星X1" in record["response_text"] and "<redacted>" in record["response_text"]
        assert "unit-test-secret-never-a-real-key" not in json.dumps(record)
        assert "offline.invalid" not in json.dumps(record)
    assert "校验失败" in sent[1]["messages"][1]["content"]
    assert item["raw_text"].startswith("澄星 X1")

def test_bad_json_diagnostic_then_valid_cache(boundary,monkeypatch):
    path,item,valid=boundary
    replies=iter([response("{bad-json"),response(valid)])
    monkeypatch.setattr(httpx,"post",lambda *a,**k:next(replies))
    client=ModelClient("live",{"max_calls":2,"max_input_tokens":80000,"max_output_tokens":20000})
    first=client.semantic(item)
    assert first["content_id"]=="M01"
    assert records(path)[0]["response_text"]=="{bad-json"
    assert records(path)[0]["parsed_response_text"] is None
    assert client.semantic(item)==first and client.calls==2

def test_http_failure_does_not_reuse_prior_response(boundary,monkeypatch):
    path,item,valid=boundary
    invalid={**valid,"entities":[{"type":"product","name":"澄星 X1","span":"不在正文"}]}
    replies=iter([response(invalid),httpx.Response(401,text="private remote error must not be retained")])
    monkeypatch.setattr(httpx,"post",lambda *a,**k:next(replies))
    client=ModelClient("live",{"max_calls":4,"max_input_tokens":80000,"max_output_tokens":20000})
    with pytest.raises(ModelError,match="MODEL_HTTP_401"):client.semantic(item)
    entries=records(path)
    assert len(entries)==2 and entries[0]["response_text"]
    assert entries[1]["response_text"] is None and entries[1]["parsed_response_text"] is None
    assert "private remote error" not in json.dumps(entries)
    assert client.calls==2 and client.fatal_error=="MODEL_HTTP_401"

def test_only_raw_source_reaches_semantic_and_narrative(boundary,monkeypatch):
    _,item,valid=boundary
    polluted={**item,"author_alias":"仅元数据中的人名","clean_text":"仅清洗字段的改写","opinion_summary":"前序模型断言产品已确认有缺陷","claims":[{"text":"未经核实的上游结论"}]}
    prompts=[]
    def post(*a,**kw):
        prompt=json.loads(kw["json"]["messages"][1]["content"]);prompts.append(prompt)
        return response(valid if "source" in prompt else {"paragraphs":[{"text":"样本记录了用户反馈，原因待核实。","evidence_ids":["M01"]}]})
    monkeypatch.setattr(httpx,"post",post)
    client=ModelClient("live",{"max_calls":2,"max_input_tokens":80000,"max_output_tokens":20000})
    assert client.semantic(polluted)["content_id"]=="M01"
    assert client.narrative([polluted])["paragraphs"][0]["evidence_ids"]==["M01"]
    for prompt in prompts:
        encoded=json.dumps(prompt,ensure_ascii=False)
        assert item["raw_text"] in encoded
        for unrelated in ["仅元数据中的人名","仅清洗字段的改写","前序模型断言产品已确认有缺陷","未经核实的上游结论"]:
            assert unrelated not in encoded

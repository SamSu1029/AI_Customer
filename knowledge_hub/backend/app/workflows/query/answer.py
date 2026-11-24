"""按编号组装真实切片，流式读取答案并解析引用。"""
import json
import re
from contextlib import closing

from app.errors import ExternalServiceError
from app.integrations.models import create_chat_model
from app.workflows.query.prompts import ANSWER_SYSTEM_PROMPT


def answer_messages(state):
    evidence = "\n\n".join(
        f"资料 [{number}]\n文件：{chunk['file_title']}\n章节：{' > '.join(chunk['title_path'])}\n正文：\n{chunk['content']}"
        for number, chunk in enumerate(state["reranked_chunks"], start=1)
    )
    history = [{"question": row["question"], "answer": row["answer"]} for row in state["history"]]
    return [{"role": "system", "content": ANSWER_SYSTEM_PROMPT},
            {"role": "user", "content": (
                f"历史对话（仅用于理解问题）：\n{json.dumps(history, ensure_ascii=False)}\n\n"
                f"用户原问题：\n{state['original_query']}\n\n"
                f"补全上下文后的问题：\n{state['rewritten_query']}\n\n本次编号参考资料：\n{evidence}"
            )}]


def stream_chat(settings, messages, **limits):
    from openai import APIError

    try:
        with closing(create_chat_model(settings).stream(messages, stream_usage=True, **limits)) as response:
            yield from response
    except APIError:
        raise ExternalServiceError("回答模型调用失败", code="QUERY_ANSWER_REQUEST") from None


def stream_answer(state, settings, on_delta, usage, *, stream_info=None, **limits):
    chunks = state["reranked_chunks"]
    if not chunks:
        return None, []  # 无授权依据的提示随终态发送，不进入答案正文。

    usage["answer"] = None
    parts = []
    with closing(stream_chat(settings, answer_messages(state), **limits)) as response:
        for packet in response:
            metadata = getattr(packet, "response_metadata", None)
            if stream_info is not None and isinstance(metadata, dict) and isinstance(metadata.get("finish_reason"), str):
                stream_info["finish_reason"] = metadata["finish_reason"]
            if getattr(packet, "usage_metadata", None) is not None:
                usage["answer"] = packet.usage_metadata
            if not isinstance(packet.content, str):
                raise ExternalServiceError("回答模型返回非文本", code="QUERY_ANSWER_RESPONSE")
            if packet.content:
                on_delta(packet.content)
                parts.append(packet.content)
    answer = "".join(parts)
    if not answer.strip():
        if stream_info and stream_info.get("finish_reason") == "length":
            raise ExternalServiceError("回答达到长度上限且无可用结果", code="QUERY_ANSWER_TRUNCATED")
        raise ExternalServiceError("回答模型返回空内容", code="QUERY_ANSWER_RESPONSE")
    return answer, answer_citations(answer, chunks)


def answer_citations(answer, chunks):
    matches = dict.fromkeys(re.findall(r"\[([1-9][0-9]{0,2})\]", answer))
    return [{"citation_id": int(number), "chunk_id": chunks[int(number) - 1]["chunk_id"]}
            for number in matches if int(number) <= len(chunks)]


def usage_summary(usage):
    if not usage:
        return None
    fields = ("input_tokens", "output_tokens", "total_tokens")
    stages = {}
    for stage, reported in usage.items():
        values = {}
        if isinstance(reported, dict):
            for key in fields:
                value = reported.get(key)
                if type(value) is int and value >= 0:
                    values[key] = value
        stages[stage] = values or None
    totals = [values.get("total_tokens") if values else None for values in stages.values()]
    # DashScope重排和对话端点分别计量，未确认口径兼容前不合并其总量。
    comparable = "rerank" not in stages or len(stages) == 1
    total = sum(totals) if comparable and all(n is not None for n in totals) else None
    return {"stages": stages, "total_tokens": total}

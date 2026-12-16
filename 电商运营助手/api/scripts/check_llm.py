"""手动测试 api/.env 中的模型配置；每次运行发送一次真实 API 请求。"""

from pathlib import Path
from time import perf_counter

import httpx
from dotenv import dotenv_values


def main() -> int:
    env_path = Path(__file__).resolve().parents[1] / ".env"
    config = dotenv_values(env_path, encoding="utf-8-sig")
    required = ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL")
    missing = [name for name in required if not config.get(name)]
    if missing:
        print(f"配置缺失：{', '.join(missing)}；请检查 {env_path}")
        return 1

    base_url = config["LLM_BASE_URL"].rstrip("/")
    api_key = config["LLM_API_KEY"]
    model = config["LLM_MODEL"]
    print(f"测试模型：{model}", flush=True)
    started = perf_counter()
    try:
        response = httpx.post(
            f"{base_url}/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json={
                "model": model,
                "messages": [{"role": "user", "content": "请只回复：连接成功"}],
                "max_tokens": 32,
                "enable_thinking": False,
                "stream": False,
            },
            timeout=httpx.Timeout(60.0, connect=10.0),
            follow_redirects=False,
        )
        response.raise_for_status()
        data = response.json()
        reply = data["choices"][0]["message"]["content"]
        if not isinstance(reply, str) or not reply.strip():
            raise ValueError("接口未返回有效的文本回复")
    except httpx.HTTPStatusError as exc:
        detail = exc.response.text.replace(api_key, "<redacted>")[:500]
        print(f"调用失败，HTTP {exc.response.status_code}：{detail}")
        return 1
    except httpx.RequestError as exc:
        print(f"网络请求失败：{str(exc).replace(api_key, '<redacted>')}")
        return 1
    except (ValueError, KeyError, IndexError, TypeError):
        print("调用失败：接口响应不是预期的 Chat Completions 文本格式")
        return 1

    print(f"调用成功，耗时 {perf_counter() - started:.2f} 秒")
    print(f"模型回复：{reply.strip().replace(api_key, '<redacted>')}")
    print(f"Token 用量：{data.get('usage', {})}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

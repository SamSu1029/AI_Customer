"""读取指定的模型连接配置。配置文件保持原样，密钥不写入日志。"""
import os
from pathlib import Path

DEFAULT_LLM_MODEL = "qwen3.8-max"


def load_model_config(path, *, model: str | None = None):
    selected_model = DEFAULT_LLM_MODEL if model is None else model.strip()
    if not selected_model:
        raise ValueError("MODEL_NAME_REQUIRED")
    wanted = {
        "model_base_url": "OPINION_LLM_BASE_URL",
        "model_api_key": "OPINION_LLM_KEY",
        "embedding_model": "OPINION_EMBEDDING_PATH",
    }
    for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        if "=" not in line or line.lstrip().startswith("#"):continue
        name,value=line.split("=",1);name=name.strip().lower()
        if name in wanted:
            os.environ[wanted[name]]=value.strip().strip('"').strip("'")
    os.environ["OPINION_LLM_MODEL"] = selected_model
    return {"model":selected_model,"key_present":bool(os.getenv("OPINION_LLM_KEY")),"embedding_exists":Path(os.getenv("OPINION_EMBEDDING_PATH","__missing__")).exists()}

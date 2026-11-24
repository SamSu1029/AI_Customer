"""BGE-M3 模型加载与批量向量化封装。"""

from typing import List
from threading import RLock

from pymilvus.model.hybrid import BGEM3EmbeddingFunction

from app.config import get_settings


# 每个 Worker 进程只保留一个模型实例，避免每个节点或批次重复加载模型。
bge_m3_model = None
# 同一进程内，模型初始化和编码共用这把锁。
_bge_m3_lock = RLock()


def get_bge_m3_model():
    """首次安全加载模型，后续复用同一个实例。"""

    global bge_m3_model

    with _bge_m3_lock:
        if bge_m3_model is None:
            settings = get_settings()
            bge_m3_model = BGEM3EmbeddingFunction(
                model_name=settings.embedding_model,
                device=settings.embedding_device,
                use_fp16=settings.embedding_device.startswith("cuda"),
            )

        return bge_m3_model


def get_bge_m3_embedding(texts: List[str]):
    """批量生成 Dense 与 Sparse 向量，并转换为可序列化的数据。"""
    with _bge_m3_lock:
        bge_m3_model = get_bge_m3_model()
        embedding = bge_m3_model.encode_documents(texts)
        # print(embedding)
        # print(embedding.get("dense"),type(embedding.get("dense"))) # <class 'list'>
        # print(embedding.get("dense")[0],type(embedding.get("dense")[0])) #<class 'numpy.ndarray'>
        # print(embedding.get("dense")[0][0],type(embedding.get("dense")[0][0])) #<class 'numpy.float16'>
        # print(embedding.get("dense",[])[0].tolist()[0],type(embedding.get("dense",[])[0].tolist()[0])) # <class 'float'>

        # print(embedding.get("sparse"),type(embedding.get("sparse"))) # <class 'scipy.sparse._csr.csr_array'>
        # print(embedding.get("sparse").__dict__) #'_shape': (2, 250002) embedding.get("sparse")可遍历出每个对象
        """CSR
        indices [     6,   6128,  16363,      6,   1516, 243972]
        indptr  [0, 3, 6]
        data    [0.05813599, 0.22033691, 0.35668945, 0.03918457, 0.28320312, 0.26513672]
        """

        return {
            "dense": [
                dense_item.tolist() for dense_item in embedding.get("dense", [])
            ],  # [[阿宝],[驴本]]
            "sparse": [
                dict(zip(sparse_item.indices.tolist(), sparse_item.data.tolist()))
                for sparse_item in embedding.get("sparse")
            ],  # [{indices:data},{}]
        }





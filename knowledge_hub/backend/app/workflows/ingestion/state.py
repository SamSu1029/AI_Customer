"""文档导入工作流的共享状态。"""

from typing import Any, Literal, TypedDict

DocumentType = Literal["pdf", "md", "docx", "txt"]


class IngestionState(TypedDict, total=False):
    """各导入节点之间传递的可序列化数据。

    State 只保存字符串、列表和字典等普通数据，不放入客户端、
    文件对象或模型实例，确保数据便于记录、重试和跨进程传递。
    """

    # 任务与来源标识
    unit_id: str
    task_id: str  # Celery 任务 ID，用于关联日志和实时进度事件
    source_id: str  # 文档来源 ID，用于幂等处理并关联 MinIO 与 Milvus 数据

    # 文档基础信息
    original_filename: str  # 用户上传的原始文件名，包含扩展名
    file_title: str | None  # 检测节点根据实际输入文件名生成的稳定标题
    version: str | None  # App 版本号；非上线记录可以为空
    created_at: str | None  # 内容记录或发布时间；未知时为空
    tags: list[str]  # 用户提供或后续节点补充的标签

    # MinIO 与 Worker 本地路径
    original_object_key: str  # 原始文件在 MinIO 中的对象名称
    workspace_dir: str  # 固定工作区根目录；本次任务目录由 Worker 在其下创建
    local_file_path: str  # Worker 从 MinIO 下载后的原始文件路径
    document_type: DocumentType | None  # 检测出的 PDF、Markdown、DOCX 或 TXT 类型
    markdown_path: str | None  # 转换后或直接输入的 Markdown 文件路径

    # 节点处理结果
    images: list[dict[str, Any]]  # 图片对象路径、摘要及关联信息
    chunks: list[dict[str, Any]]  # 文档切片、元数据以及后续生成的向量
    warnings: list[str]  # 不阻断任务但需要记录的处理警告

    # Milvus 写入结果
    inserted_count: int  # 本次实际写入的切片数量
    collection_name: str  # 切片写入的 Milvus Collection 名称

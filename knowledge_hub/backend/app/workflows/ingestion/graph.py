"""文档导入 LangGraph 的类式骨架。"""

from langgraph.graph import StateGraph

from app.workflows.ingestion.nodes import (
    AttachMetadata,
    ConvertToMarkdown,
    DetectDocumentType,
    EmbedChunks,
    ProcessMarkdownImages,
    SplitDocument,
    WriteMilvus,
)
from app.workflows.ingestion.state import IngestionState


class IngestionGraphRunner:
    """注册导入节点、连接执行路径并运行 Graph。"""

    def __init__(self, overrides=None, *, on_node_start=None) -> None:
        self.overrides = overrides or {}
        self.on_node_start = on_node_start
        self.builder = StateGraph(IngestionState)
        self.add_nodes()
        self.add_edges()
        # 编译后的对象可以重复处理不同文件。
        self.graph = self.builder.compile()

    def add_nodes(self) -> None:
        """把各个可调用的 Node 实例注册到 Graph。"""

        for node in (
            DetectDocumentType(),
            ConvertToMarkdown(),
            ProcessMarkdownImages(),
            SplitDocument(),
            AttachMetadata(),
            EmbedChunks(),
            WriteMilvus(),
        ):
            handler = self.overrides.get(node.name, node)
            if self.on_node_start is not None:
                handler = self.report_start(node.name, handler)
            self.builder.add_node(node.name, handler)

    def report_start(self, name, handler):
        def run_node(state: IngestionState):
            self.on_node_start(name, state)
            return handler(state)

        return run_node

    def add_edges(self) -> None:
        """定义文件格式分支和后续公共处理链。"""

        self.builder.set_entry_point(DetectDocumentType.name)
        self.builder.add_conditional_edges(
            DetectDocumentType.name,
            self.route_document,
            # 路由直接返回节点名；显式列出候选目标，供 LangGraph 正确绘图。
            {
                ConvertToMarkdown.name: ConvertToMarkdown.name,
                ProcessMarkdownImages.name: ProcessMarkdownImages.name,
            },
        )
        self.builder.add_edge(ConvertToMarkdown.name, ProcessMarkdownImages.name)
        self.builder.add_edge(ProcessMarkdownImages.name, SplitDocument.name)
        self.builder.add_edge(SplitDocument.name, AttachMetadata.name)
        self.builder.add_edge(AttachMetadata.name, EmbedChunks.name)
        self.builder.add_edge(EmbedChunks.name, WriteMilvus.name)
        self.builder.set_finish_point(WriteMilvus.name)

    @staticmethod
    def route_document(state: IngestionState) -> str:
        """PDF、DOCX、TXT先转换；Markdown直接进入公共处理链。"""

        document_type = state["document_type"]
        if document_type in {"pdf", "docx", "txt"}:
            return ConvertToMarkdown.name
        if document_type == "md":
            return ProcessMarkdownImages.name
        raise ValueError("文档类型检测节点没有返回有效结果")

    def run(self, state: IngestionState) -> IngestionState:
        """执行一次导入流程并返回最终 State。"""

        return self.graph.invoke(state)

    @classmethod
    def create_and_run(cls, state: IngestionState) -> IngestionState:
        """创建 Runner 并执行一次导入流程。"""
        return cls().run(state)

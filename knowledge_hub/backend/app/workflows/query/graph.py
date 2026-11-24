"""旧问答图的检索部分。两个并行分支结束后只触发一次RRF。"""
from langgraph.graph import START, END, StateGraph

from app.workflows.query.nodes import LoadContextAndRewrite, SearchMilvus, SearchHyde, FuseRRF, Rerank
from app.workflows.query.state import QueryState


class QueryGraphRunner:
    def __init__(self, sessions, settings, *, record_rerank_usage=None, agent=None):
        builder = StateGraph(QueryState)
        for node in (SearchMilvus(settings, agent), SearchHyde(sessions, settings, agent), FuseRRF(),
                     Rerank(sessions, settings, record_rerank_usage, agent)):
            builder.add_node(node.name, node)
        entry = START
        if agent is None:
            builder.add_node(LoadContextAndRewrite.name, LoadContextAndRewrite(sessions, settings))
            builder.add_edge(START, LoadContextAndRewrite.name)
            entry = LoadContextAndRewrite.name
        builder.add_edge(entry, SearchMilvus.name)
        builder.add_edge(entry, SearchHyde.name)
        builder.add_edge([SearchMilvus.name, SearchHyde.name], FuseRRF.name)
        builder.add_edge(FuseRRF.name, Rerank.name)
        builder.add_edge(Rerank.name, END)
        self.graph = builder.compile()

    def run(self, task_id: str, attempt_id: str) -> QueryState:
        return self.graph.invoke({"task_id": task_id, "attempt_id": attempt_id})

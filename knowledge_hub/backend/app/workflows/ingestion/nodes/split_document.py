"""把统一格式的 Markdown 切分为可供检索和向量化的文档块。"""

import hashlib
import json
import logging
from pathlib import Path
import re
from typing import Any

from langchain_text_splitters import RecursiveCharacterTextSplitter

from app.errors import ValidationBusinessError
from app.workflows.ingestion.base import NodeBase
from app.workflows.ingestion.markdown_images import image_object_keys, image_spans
from app.workflows.ingestion.state import IngestionState
from app.workflows.ingestion.plain_text import markdown_to_text, text_to_markdown


logger = logging.getLogger(__name__)
MARKDOWN_SPLIT_OPTIONS = {
    "chunk_size": 800,
    "chunk_overlap": 100,
    "separators": ["\n\n", "\n", "。", "！", "？", "；", "!", "?", ";", " ", ""],
}


class SplitDocument(NodeBase):
    """按照 Markdown 标题结构切分章节，并继续拆分超长章节。"""

    name = "split_document"

    @staticmethod
    def check_and_get_markdown(
        state: IngestionState,
    ) -> tuple[str, Path]:
        """校验并读取 Markdown，同时统一不同操作系统的换行符。"""

        # PDF、DOCX 和原生 Markdown 最终都会通过该字段进入切片节点。
        markdown_path = state.get("markdown_path")
        if not markdown_path:
            raise ValidationBusinessError("Markdown 文件路径不能为空")

        # is_file() 同时完成“路径存在”和“它是普通文件”两项检查。
        md_path_obj = Path(markdown_path)
        if not md_path_obj.is_file():
            raise ValidationBusinessError("Markdown 路径不是普通文件或文件不存在")

        # Markdown 全流程统一使用 UTF-8；只有空白字符的文件也视为空文件。
        with open(md_path_obj, "r", encoding="utf-8") as f:
            md_content = f.read()
        # 判空时忽略零宽空格和 BOM；保留原始正文供后续处理。
        content_for_check = md_content.replace("\u200b", "").replace("\ufeff", "")
        if not content_for_check.strip():
            raise ValidationBusinessError("Markdown 文件内容为空")

        # Windows、Linux 和旧式 Mac 换行统一为 \n，避免按行解析出现差异。
        md_content = md_content.replace("\r\n", "\n").replace("\r", "\n")
        return md_content, md_path_obj

    @staticmethod
    def get_section_list(md_content: str) -> list[dict[str, Any]]:
        """按 Markdown 标题划分章节，并保存每个章节的完整标题路径。"""

        # 第一层只按 Markdown 标题划分章节，不在这里处理章节长度。
        line_split_list = md_content.split("\n")
        code_pattern = r"^(`{3,}|~{3,})"  # 代码块正则
        title_pattern = r"^\s*(#{1,6})\s+(.+?)\s*$"  # 标题正则

        # 代码块中也可能出现以 # 开头的代码或注释，不能把它识别成标题。
        in_code_block = False
        marker = None

        # current_index 指向当前章节在原始行列表中的起始位置。
        current_index = 0
        section_list = []

        # 保存实际标题级别和名称，例如 [(1, "A"), (3, "B")]。
        title_stack: list[tuple[int, str]] = []
        title_path = []

        for idx, line in enumerate(line_split_list):
            line = line.strip()
            code_match = re.match(code_pattern, line)
            title_match = re.match(title_pattern, line)

            # 使用相同的 ``` 或 ~~~ 围栏切换代码块状态。
            if code_match:
                if in_code_block:
                    if marker == code_match.group(1):
                        marker = None
                        in_code_block = False
                else:
                    marker = code_match.group(1)
                    in_code_block = True

            if not in_code_block and title_match:
                # 遇到新标题时，先把新标题之前的内容保存为上一个章节。
                tmp_list = line_split_list[current_index:idx]
                section_content = "\n".join(tmp_list)

                if section_content.strip():
                    section_list.append(
                        {
                            # 标题前存在正文时 title_path 为空，标题使用“无标题”。
                            "title": title_path[-1] if title_path else "无标题",
                            # 保存独立副本，避免后续标题层级变化影响已经保存的章节。
                            "title_path": title_path.copy(),
                            "content": section_content,
                        }
                    )

                # 保存完上一个章节后，再处理当前新标题。
                title_level = len(title_match.group(1))  # 层级
                title_text = title_match.group(2).strip()  # 标题名

                # 同级标题互相替换；返回上级时，移除旧的下级标题。
                while title_stack and title_stack[-1][0] >= title_level:
                    title_stack.pop()

                title_stack.append((title_level, title_text))

                # 对外仍只提供标题名称列表，不改变切片字段结构。
                title_path = [text for _, text in title_stack]

                # 新章节需要把当前标题行本身包含进 content。
                current_index = idx

        # 遍历结束后不会再遇到新标题，因此需要单独保存最后一个章节。
        tmp_list = line_split_list[current_index:]
        section_content = "\n".join(tmp_list)

        if section_content.strip():
            section_list.append(
                {
                    "title": title_path[-1] if title_path else "无标题",
                    "title_path": title_path.copy(),
                    "content": section_content,
                }
            )
        return section_list

    @staticmethod
    def contains_markdown_table(content: str) -> bool:
        """通过表头和分隔行判断正文中是否包含标准 Markdown 表格。"""

        lines = content.splitlines()

        # Markdown 表格的第二行通常是：
        # | --- | --- |
        # 也支持对齐格式：
        # | :--- | :---: | ---: |
        separator_pattern = re.compile(
            r"^\s*\|?\s*:?-{3,}:?\s*"
            r"(?:\|\s*:?-{3,}:?\s*)+\|?\s*$"
        )

        for index in range(len(lines) - 1):
            header_line = lines[index]
            separator_line = lines[index + 1]

            # 当前行包含列分隔符，下一行符合表头分隔线格式，
            # 两行同时满足才认为发现了 Markdown 表格。
            if "|" in header_line and separator_pattern.match(separator_line):
                return True

        return False

    @staticmethod
    def split_with_images(text, images, splitter):
        """长正文切片时把图片引用及生成的描述按一个整体处理。"""
        spans = list(image_spans(text, images))
        if not spans:
            return splitter.split_text(text)
        used = set(text)
        markers = (char for code in range(0xF0000, 0xFFFFE) if (char := chr(code)) not in used)
        parts, originals, weights = [], {}, {}
        previous = 0
        for start, end, _ in spans:
            marker = next(markers)
            parts.extend((text[previous:start], marker))
            originals[ord(marker)] = text[start:end]
            weights[marker] = end - start
            previous = end
        parts.append(text[previous:])
        image_splitter = RecursiveCharacterTextSplitter(
            **MARKDOWN_SPLIT_OPTIONS,
            length_function=lambda part: sum(weights.get(char, 1) for char in part),
        )
        return [part.translate(originals) for part in image_splitter.split_text("".join(parts))]

    @staticmethod
    def get_chunks_list(
        section_list: list[dict[str, Any]],
        source_id: str,
        images: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """拆分超长章节，并补充稳定 ID、全局顺序和图片关联。"""

        final_chunks_list = []
        max_chunk_size = MARKDOWN_SPLIT_OPTIONS["chunk_size"]

        # 普通正文达到 800 字时进入第二层切分，目标正文长度 800、重叠 100 字。
        # 后续补回的标题不计入该长度；表格章节仍按完整保留策略处理。
        # 分隔符按语义完整程度排序，优先在段落、行和中文标点处切分。
        # 最后的空字符串兜底按字符切分，避免没有分隔符的长正文整段保留。
        splitter = RecursiveCharacterTextSplitter(**MARKDOWN_SPLIT_OPTIONS)

        for section in section_list:
            # 第一层生成的字段固定存在，这里直接用于构造最终 chunk。
            section_content = section.get("content")
            title = section.get("title")
            title_path = section.get("title_path")

            # 长度判断不计算章节标题，但最终 chunk 仍保留标题上下文。
            if section_content.lstrip().startswith("#"):
                first_newline = section_content.find("\n")
                real_content = (
                    section_content[first_newline + 1 :]
                    if first_newline != -1
                    else section_content
                )
            else:
                real_content = section_content

            # 第一版优先保证表格完整：包含 HTML 或 Markdown 表格的章节不再二次切分。
            # 如果后续出现特别大的表格，再单独增加“表格作为独立 chunk”的策略。
            contains_table = (
                "<table" in real_content.lower()
                or SplitDocument.contains_markdown_table(real_content)
            )

            # 短章节和表格章节直接保留第一层切分结果。
            if len(real_content) < max_chunk_size or contains_table:
                final_chunks_list.append(
                    {
                        **section,
                    }
                )
            else:
                # 普通超长章节继续递归切分，并为每个子块补回当前标题。
                chunks = SplitDocument.split_with_images(real_content, images, splitter)
                for idx, chunk in enumerate(chunks, start=1):
                    final_chunks_list.append(
                        {
                            "title": title,
                            "content": title + "\n\n" + chunk,
                            "title_path": title_path,
                        }
                    )

        # 所有章节处理结束后统一编号，避免每个章节的 chunk_index 重复从零开始。
        for chunk_index, chunk in enumerate(final_chunks_list):
            # ID 同时包含文档来源、全局顺序和正文。
            # 相同文档重复导入时 ID 保持不变，正文或顺序变化时 ID 随之变化。
            chunk_id_source = f"{source_id}:{chunk_index}:{chunk['content']}"

            chunk["chunk_index"] = chunk_index
            chunk["chunk_id"] = hashlib.sha256(
                chunk_id_source.encode("utf-8")
            ).hexdigest()

            chunk["image_object_keys"] = image_object_keys(chunk["content"], images)

        return final_chunks_list

    def process(self, state: IngestionState) -> dict[str, Any]:
        """编排 Markdown 读取、章节划分、长度切分和图片关联。"""

        # source_id 是生成稳定 chunk_id 的文档级幂等键。
        source_id = state.get("source_id")
        if not source_id:
            raise ValidationBusinessError("文档来源 ID 不能为空")

        # 无图片文档使用空列表，切片结构中的 image_object_keys 仍保持为空列表。
        images = state.get("images", [])

        md_content, md_path_obj = self.check_and_get_markdown(state)
        # TXT不解释Markdown标题/表格；原文件名在缓存MD重试时仍然保留。
        if state.get("document_type") == "txt" or Path(state.get("original_filename", "")).suffix.lower() == ".txt":
            text = markdown_to_text(md_content)
            splitter = RecursiveCharacterTextSplitter(
                chunk_size=800, chunk_overlap=100,
                separators=["\n\n", "\n", "。", "！", "？", "；", " ", ""],
                strip_whitespace=False,
            )
            chunks = []
            for index, part in enumerate(splitter.split_text(text)):
                content = text_to_markdown(part)
                chunks.append({"title": "无标题", "title_path": [], "content": content,
                    "chunk_index": index, "image_object_keys": [],
                    "chunk_id": hashlib.sha256(f"{source_id}:{index}:{content}".encode("utf-8")).hexdigest()})
            return {"chunks": chunks}
        section_list = self.get_section_list(md_content)
        final_chunks_list = self.get_chunks_list(section_list, source_id, images)

        return {"chunks": final_chunks_list}


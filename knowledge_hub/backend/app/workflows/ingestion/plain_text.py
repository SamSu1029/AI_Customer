"""TXT 的 Markdown 表示：用纯文本围栏保留字面内容，不推断标题或表格。"""
import re

from app.errors import ValidationBusinessError


def decode_text(content: bytes) -> str:
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValidationBusinessError("TXT须为UTF-8编码，请转换编码后上传", code="TEXT_ENCODING_INVALID") from None
    if "\x00" in text:
        raise ValidationBusinessError("TXT包含无效文本字符，请保存为UTF-8纯文本后上传", code="TEXT_CONTENT_INVALID")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if not text.replace("\u200b", "").strip():
        raise ValidationBusinessError("TXT文件内容为空", code="TEXT_CONTENT_EMPTY")
    return text


def text_to_markdown(text: str) -> str:
    # 围栏比正文中最长的反引号串更长，正文不能提前关闭纯文本块。
    width = max(3, max((len(m[0]) + 1 for m in re.finditer(r"`+", text)), default=0))
    fence = "`" * width
    return f"{fence}text\n{text}\n{fence}\n"


def markdown_to_text(markdown: str) -> str:
    """只解封本项目生成的TXT表示；重试读取已保存的MD时采用相同规则。"""
    match = re.fullmatch(r"(`{3,})text\n([\s\S]*)\n\1\n", markdown)
    if not match:
        raise ValidationBusinessError("TXT转换结果格式无效", code="TEXT_MARKDOWN_INVALID")
    return match[2]

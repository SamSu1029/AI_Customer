"""识别图片标记，保留匹配位置以便写回原 Markdown。"""
import re
from html import escape
from html.parser import HTMLParser
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit

from app.errors import ValidationBusinessError


IMAGE_MIME_TYPES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".webp": "image/webp",
}
IMAGE_MARKUP = re.compile(
    r'''(?<!\\)!\[(?P<alt>(?:\\.|[^\]\\\r\n])*)\]\([ \t]*(?:<(?P<angle>[^>\r\n]*)>|'''
    r'''(?P<path>(?:\\.|[^()\\\s]|\([^()\r\n]*\))*?))'''
    r'''(?:[ \t]+(?:"[^"\r\n]*"|'[^'\r\n]*'|\([^)\r\n]*\)))?[ \t]*\)'''
    r'''|(?P<tag><img\b(?:[^'">]|"[^"]*"|'[^']*')*>)''',
    re.IGNORECASE,
)
HTML_ATTRIBUTE = re.compile(
    r'''(?P<name>[^\s="'<>/]+)(?:\s*=\s*(?P<value>"[^"]*"|'[^']*'|[^\s"'=<>]+))?'''
)
DESCRIPTION_PREFIX = " 【图片描述（自动生成）："
DESCRIPTION = re.compile(re.escape(DESCRIPTION_PREFIX) + r"[^】\r\n]*】")


def mask_code(text: str) -> str:
    """沿用 KB2.0 的围栏及单行行内代码遮蔽，保留字符偏移。"""
    lines = []
    fence = None
    for line in text.splitlines(keepends=True):
        if fence is None:
            opening = re.match(r" {0,3}(\x60{3,}|~{3,})", line)
            if not opening:
                lines.append(line)
                continue
            fence = opening[1]
        else:
            closing = re.fullmatch(r" {0,3}(\x60{3,}|~{3,})[ \t]*", line.rstrip("\r\n"))
            if closing and closing[1][0] == fence[0] and len(closing[1]) >= len(fence):
                fence = None
        lines.append("".join(char if char in "\r\n" else " " for char in line))
    masked = "".join(lines)
    masked = re.sub(r"<!--[\s\S]*?(?:-->|$)", lambda m: " " * len(m[0]), masked)
    return re.sub(r"(?<!\x60)(\x60+)(?!\x60)[^\r\n]*?(?<!\x60)\1(?!\x60)",
                  lambda m: " " * len(m[0]), masked)


class _ImageTag(HTMLParser):
    src = ""

    def handle_starttag(self, tag, attrs):
        if tag == "img":
            self.src = next((value for key, value in attrs if key == "src" and value), "")


def image_alt_references(text: str):
    """同时返回 Markdown alt 在标记内的偏移，HTML 标记的偏移为 None。"""
    for match in IMAGE_MARKUP.finditer(mask_code(text)):
        if match["tag"]:
            parser = _ImageTag()
            parser.feed(text[match.start():match.end()])
            path = parser.src
        else:
            group = "angle" if match["angle"] is not None else "path"
            start, end = match.span(group)
            path = re.sub(r"\\([() ])", r"\1", text[start:end])
        if path:
            alt = None if match["tag"] else (match.start("alt") - match.start(), match.end("alt") - match.start())
            yield match.start(), match.end(), path, alt


def image_references(text: str):
    for start, end, path, _ in image_alt_references(text):
        yield start, end, path


def replace_image_alt(markup: str, description: str, markdown_alt: tuple[int, int] | None) -> str:
    if markdown_alt is not None:
        start, end = markdown_alt
        # 实体避免新 backtick 被代码遮蔽误认为行内代码。
        value = re.sub(r"([\\*_\[\]<>!&~])", r"\\\1", description).replace("\x60", "&#96;").replace("|", "&#124;")
        return markup[:start] + value + markup[end:]

    value = escape(description, quote=True).replace("\x60", "&#96;").replace("|", "&#124;")
    for attribute in HTML_ATTRIBUTE.finditer(markup, 4):
        if attribute["name"].lower() != "alt":
            continue
        original = attribute["value"]
        if original is None:
            start = end = attribute.end("name")
            value = f'="{value}"'
        else:
            start, end = attribute.span("value")
            if original.startswith(('"', "'")):
                start, end = start + 1, end - 1
            else:
                value = f'"{value}"'
        return markup[:start] + value + markup[end:]
    closing = -2 if markup.endswith("/>") else -1
    start = len(markup[:closing].rstrip())
    return markup[:start] + f' alt="{value}"' + markup[start:]


def attachment_name(path: str) -> str | None:
    """返回 images 下的相对文件名，远程引用无需处理。"""
    try:
        url = urlsplit(path)
        # 驱动器路径与 file: URI 属于本地路径，必须拒绝。
        if (url.scheme and url.scheme.lower() != "file" and len(url.scheme) > 1) or path.startswith("//"):
            return None
        decoded = unquote(url.path)
        parts = PurePosixPath(decoded).parts
        if url.scheme or decoded.startswith("/") or "\\" in decoded or ":" in decoded or "\0" in decoded or ".." in parts:
            raise ValueError
    except ValueError:
        raise ValidationBusinessError(f"图片路径超出附件目录：{path[:120]}", code="IMAGE_PATH_INVALID") from None
    if len(parts) < 2 or parts[0] != "images":
        raise ValidationBusinessError(f"图片不在同级 images 附件目录：{path[:120]}", code="IMAGE_PATH_INVALID")
    return "/".join(parts[1:])


def image_spans(text: str, images: list[dict]):
    """匹配完整图片标记，旧版本紧跟的自动描述也保留在同一片段。"""
    keys = {image["image_name"]: image["object_key"] for image in images}
    if not keys:
        return
    for start, end, path in image_references(text):
        try:
            name = attachment_name(path)
        except ValidationBusinessError:
            continue  # 已冻结的旧正文可能含旧规则接受但未保存的引用。
        if name in keys:
            description = DESCRIPTION.match(text, end)
            yield start, description.end() if description else end, keys[name]


def image_object_keys(text: str, images: list[dict]) -> list[str]:
    return list(dict.fromkeys(key for _, _, key in image_spans(text, images)))

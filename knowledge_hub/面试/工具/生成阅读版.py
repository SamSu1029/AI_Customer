"""将面试 Markdown 材料生成可离线阅读的单文件 HTML。"""
from __future__ import annotations

import base64
import html
import json
import mimetypes
import os
import re
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from bs4 import BeautifulSoup
from markdown_it import MarkdownIt


ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT.parent
OUTPUT = ROOT / "Knowledge-Hub-面试阅读版.html"
DOCUMENTS = [
    ("guide", "业务与系统地图", "01-企业项目讲解.md", "01"),
    ("data", "数据模型与权限", "04-数据模型与权限.md", "02"),
    ("ingestion", "导入 Graph 逐节点", "05-导入Graph逐节点.md", "03"),
    ("query", "检索 Graph 与问答 Agent", "06-检索Graph与问答Agent.md", "04"),
    ("operations", "知识运营与对外集成", "07-知识运营与对外集成.md", "05"),
    ("engineering", "工程运行与生产设计", "08-工程运行与生产设计.md", "06"),
    ("practice", "源码导读与实战演练", "09-源码导读与实战演练.md", "07"),
    ("interview", "面试口述与追问", "02-面试口述与追问.md", "08"),
    ("resume", "简历项目描述", "03-简历项目描述.md", "09"),
]


def load_flows():
    source = ROOT / "图解" / "流程讲解.json"
    if not source.is_file():
        return {}
    entries = json.loads(source.read_text(encoding="utf-8")).get("flows", [])
    flows = {}
    for flow in entries:
        flow_id = flow.get("id", "")
        if not re.fullmatch(r"[a-z][a-z0-9_-]*", flow_id) or flow_id in flows:
            raise ValueError(f"流程 ID 无效或重复：{flow_id}")
        if not isinstance(flow.get("steps"), list) or not flow["steps"]:
            raise ValueError(f"流程没有讲解步骤：{flow_id}")
        flows[flow_id] = flow
    return flows


def walkthrough_markup(flow, instance):
    """Render authored examples as static HTML, enhanced by the local reader JS."""
    escape = lambda value: html.escape(str(value), quote=True)
    buttons, panels = [], []
    for index, step in enumerate(flow["steps"]):
        title = str(step.get("title") or step.get("id") or f"步骤 {index + 1}")
        tab_id, panel_id = f"{instance}-tab-{index}", f"{instance}-panel-{index}"
        buttons.append(
            f'<button type="button" class="walkthrough-step" role="tab" '
            f'id="{tab_id}" aria-controls="{panel_id}" aria-selected="{str(index == 0).lower()}" '
            f'tabindex="{0 if index == 0 else -1}" data-step-index="{index}">'
            f'<span>{index + 1:02d}</span>{escape(title)}</button>'
        )
        fields = "".join(
            f'<div class="walkthrough-field"><dt>{label}</dt><dd>{escape(step.get(field, "未提供"))}</dd></div>'
            for field, label in (("input", "输入"), ("action", "处理"), ("output", "输出"), ("failure", "失败与边界"))
        )
        code = str(step.get("code", "")).strip()
        code_link = ""
        if code:
            path = (WORKSPACE / code).resolve()
            if not path.is_relative_to(WORKSPACE) or not path.is_file():
                raise ValueError(f"流程源码必须是工作区中存在的文件：{code}")
            href = quote(Path(os.path.relpath(path, OUTPUT.parent)).as_posix(), safe="/")
            code_link = f'<p class="walkthrough-source">源码入口：<a class="source-link" href="{href}">{escape(code)}</a></p>'
        snapshot = json.dumps(step.get("snapshot", {}), ensure_ascii=False, indent=2)
        panels.append(
            f'<section class="walkthrough-panel" role="tabpanel" id="{panel_id}" '
            f'aria-labelledby="{tab_id}" tabindex="0" data-step-panel="{index}"'
            + (' hidden' if index else '') + '>'
            f'<h4>{index + 1:02d} · {escape(title)}</h4><dl>{fields}</dl>{code_link}'
            '<details class="walkthrough-snapshot"><summary>查看此步骤的示例状态</summary>'
            f'<pre><code class="language-json">{escape(snapshot)}</code></pre></details></section>'
        )
    return (
        f'<div class="walkthrough-intro"><strong>{escape(flow.get("title", flow["id"]))}</strong>'
        f'<p>{escape(flow.get("description", ""))}</p>'
        '<p class="walkthrough-note">教学示例，非运行日志。按步骤查看数据怎样变化；分支与并行关系以配套 Graph 图及正文为准。</p></div>'
        f'<div class="walkthrough-tabs" role="tablist" aria-label="{escape(flow.get("title", "流程"))}讲解步骤">'
        + "".join(buttons) + '</div><div class="walkthrough-panels">' + "".join(panels) + '</div>'
        '<div class="walkthrough-controls"><button type="button" class="tool-button" data-step-prev disabled>← 上一步</button>'
        f'<span class="walkthrough-position" aria-live="polite">1 / {len(panels)}</span>'
        '<button type="button" class="tool-button" data-step-next'
        + (' disabled' if len(panels) == 1 else '') + '>下一步 →</button></div>'
    )


def local_path(reference: str, source: Path) -> Path | None:
    reference = unquote(reference)
    if re.match(r"^[A-Za-z]:[/\\]", reference):
        return Path(reference.split("#", 1)[0]).resolve()
    parts = urlsplit(reference)
    if parts.scheme or parts.netloc or not parts.path:
        return None
    return (source.parent / parts.path).resolve()


def clean_document(source: Path, key: str, ordinal: str, flows=None):
    renderer = MarkdownIt("commonmark", {"html": True, "breaks": False}).enable("table")
    soup = BeautifulSoup(renderer.render(source.read_text(encoding="utf-8")), "html.parser")
    for node in soup.find_all(["script", "iframe", "object", "embed", "style", "link", "base", "form", "input"]):
        node.decompose()
    for node in soup.find_all(True):
        for attr in list(node.attrs):
            if attr.lower().startswith("on") or attr in {"style", "srcdoc"}:
                del node[attr]
        for attr in ("href", "src"):
            value = str(node.get(attr, "")).strip()
            if re.match(r"(?i)^\s*(javascript|vbscript|data):", value):
                del node[attr]

    for index, node in enumerate(soup.select("[data-walkthrough]")):
        flow_id = str(node.get("data-walkthrough", ""))
        flow = (flows or {}).get(flow_id)
        if flow is None:
            raise ValueError(f"正文引用了未定义的流程：{source.name}: {flow_id}")
        node["class"] = [*node.get("class", []), "walkthrough"]
        node["aria-label"] = str(flow.get("title", flow_id))
        node.clear()
        fragment = BeautifulSoup(walkthrough_markup(flow, f"{key}-flow-{index}"), "html.parser")
        for child in list(fragment.contents):
            node.append(child.extract())

    for img in soup.find_all("img"):
        reference = str(img.get("src", ""))
        path = local_path(reference, source)
        if path is None or not path.is_relative_to(WORKSPACE) or not path.is_file():
            raise ValueError(f"图片必须是工作区中存在的本地文件：{source.name}: {reference}")
        kind = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if kind not in {"image/svg+xml", "image/png", "image/jpeg", "image/webp", "image/gif"}:
            raise ValueError(f"不支持的图片格式：{path.name}")
        img["src"] = f"data:{kind};base64," + base64.b64encode(path.read_bytes()).decode("ascii")
        img["loading"] = "lazy"
        img["decoding"] = "async"
        img["class"] = [*img.get("class", []), "diagram-image"]
        label = str(img.get("alt", "")).strip()
        parent = img.parent
        if parent and parent.name == "p" and len(parent.find_all(True, recursive=False)) == 1 and parent.get_text(strip=True) == "":
            parent.name = "figure"
            if label:
                caption = soup.new_tag("figcaption")
                caption.string = label
                parent.append(caption)

    known_paths = {(ROOT / filename).resolve(): target for target, _, filename, _ in DOCUMENTS}
    for link in soup.find_all("a", href=True):
        href = str(link["href"])
        if href.startswith("#"):
            continue
        path = local_path(href, source)
        if "walkthrough-source" in str(link.parent.get("class", [])):
            continue  # These source links were already made relative to OUTPUT.
        if path in known_paths:
            link["href"] = f"#{known_paths[path]}"
            link["data-document-link"] = known_paths[path]
        elif path:
            anchor = href.split("#", 1)[1] if "#" in href else ""
            if path.is_relative_to(WORKSPACE):
                relative = Path(os.path.relpath(path, OUTPUT.parent)).as_posix()
                target = quote(relative, safe="/")
            else:
                target = path.as_uri()
            link["href"] = target + ("#" + anchor if anchor else "")
            link["class"] = [*link.get("class", []), "source-link"]
        elif href.startswith(("https://", "http://")):
            link["target"] = "_blank"
            link["rel"] = "noopener noreferrer"

    for table in soup.find_all("table"):
        box = soup.new_tag("div", attrs={"class": "table-scroll", "tabindex": "0", "role": "region", "aria-label": "横向滚动表格"})
        table.wrap(box)

    for pre in soup.find_all("pre"):
        if pre.find_parent("details"):
            continue
        details = soup.new_tag("details", attrs={"class": "code-details"})
        summary = soup.new_tag("summary")
        code = pre.find("code")
        classes = code.get("class", []) if code else []
        language = next((x.removeprefix("language-") for x in classes if x.startswith("language-")), "")
        summary.string = "查看代码" + (f" · {language}" if language else "")
        pre.wrap(details)
        details.insert(0, summary)

    title_node = soup.find("h1")
    title = title_node.get_text(" ", strip=True) if title_node else source.stem
    if title_node:
        title_node["class"] = ["document-title"]
        eyebrow = soup.new_tag("p", attrs={"class": "eyebrow"})
        eyebrow.string = f"KNOWLEDGE HUB / {ordinal}"
        title_node.insert_before(eyebrow)

    navigation = []
    for number, heading in enumerate(soup.find_all(["h2", "h3"]), 1):
        heading_id = f"{key}-section-{number}"
        heading["id"] = heading_id
        heading["tabindex"] = "-1"
        label = heading.get_text(" ", strip=True)
        if not heading.find_parent("details"):
            navigation.append({"id": heading_id, "title": label, "level": int(heading.name[1:])})

    # 将每个二级章节整理为可导航的阅读单元。
    container = BeautifulSoup("", "html.parser")
    current = container.new_tag("section", attrs={"class": "intro", "id": f"{key}-intro"})
    container.append(current)
    sections = []
    current_info = {"id": f"{key}-intro", "title": title, "document": key}
    for child in list(soup.contents):
        if getattr(child, "name", None) == "h2":
            current_info["text"] = current.get_text(" ", strip=True)
            sections.append(current_info)
            current = container.new_tag("section", attrs={"class": "chapter", "data-section": str(child["id"])})
            container.append(current)
            current_info = {"id": str(child["id"]), "title": child.get_text(" ", strip=True), "document": key}
        current.append(child.extract())
    current_info["text"] = current.get_text(" ", strip=True)
    sections.append(current_info)
    return str(container), title, navigation, sections


CSS = r"""
:root{--ink:#142d49;--muted:#62768b;--accent:#087f80;--accent-soft:#e7f5f2;--blue:#315ea8;--line:#dce5ed;--paper:#fff;--bg:#f1f5f8;--side:288px;--shadow:0 14px 45px rgba(25,47,73,.055)}
*{box-sizing:border-box}html{scroll-behavior:smooth;scroll-padding-top:104px}body{margin:0;color:var(--ink);background:var(--bg);font:16px/1.85 "Segoe UI","Microsoft YaHei","PingFang SC",sans-serif}button,input{font:inherit}button,a,input,summary{-webkit-tap-highlight-color:transparent}button{cursor:pointer}a{color:var(--blue);text-decoration:none}a:hover{text-decoration:underline}button:focus-visible,a:focus-visible,input:focus-visible,summary:focus-visible{outline:3px solid #37b6b0;outline-offset:3px}button:disabled{cursor:default}svg{flex-shrink:0}[hidden]{display:none!important}
.sidebar{position:fixed;inset:0 auto 0 0;width:var(--side);z-index:30;background:#f8fafc;border-right:1px solid var(--line);display:flex;flex-direction:column}.brand{padding:30px 26px 24px;border-bottom:1px solid var(--line)}.brand-line{display:flex;align-items:center;gap:12px}.brand-icon{display:grid;place-items:center;width:40px;height:40px;border-radius:12px;background:var(--ink);color:white}.brand h1{font-size:19px;letter-spacing:-.5px;margin:0;font-weight:750}.brand p{font-size:12px;color:var(--muted);margin:5px 0 0 52px;letter-spacing:2px}.nav-label{margin:22px 26px 9px;color:#6a7c8e;font-size:11px;font-weight:700;letter-spacing:1.7px}.document-list{display:grid;gap:7px;padding:0 16px}.document-button{display:flex;align-items:center;gap:11px;border:1px solid transparent;background:transparent;text-align:left;color:var(--muted);border-radius:10px;padding:10px 12px;font-size:14px;line-height:1.5}.document-button .number{font-size:11px;font-weight:700;letter-spacing:1px;opacity:.7}.document-button[aria-current=true]{color:var(--accent);background:var(--accent-soft);border-color:#cde7e1;font-weight:700}.toc{flex:1;overflow:auto;padding:0 16px 28px;scrollbar-width:thin}.toc a{display:block;padding:7px 12px;margin:2px 0;border-radius:7px;color:#5a6e82;font-size:12.5px;line-height:1.65;text-decoration:none;border-left:2px solid transparent}.toc a:hover{background:#edf2f6;color:var(--ink)}.toc a.sub{padding-left:23px;font-size:12px}.toc a.active{background:#e9eef5;border-left-color:var(--accent);color:var(--ink);font-weight:650}.sidebar-foot{border-top:1px solid var(--line);padding:13px 26px;color:#728395;font-size:11px;display:flex;gap:7px;align-items:center}.status-dot{width:6px;height:6px;display:inline-block;background:#22a68e;border-radius:50%}
.main{margin-left:var(--side)}.topbar{position:sticky;top:0;z-index:20;height:76px;display:flex;align-items:center;justify-content:space-between;gap:16px;padding:0 46px;background:rgba(248,250,252,.96);border-bottom:1px solid var(--line);backdrop-filter:blur(14px)}.breadcrumb{font-size:12px;letter-spacing:.3px;color:var(--muted);white-space:nowrap}.breadcrumb b{color:var(--ink);font-weight:600}.top-actions{display:flex;gap:10px;align-items:center}.search-wrap{position:relative}.search-icon{position:absolute;left:12px;top:50%;transform:translateY(-50%);color:#74869b;pointer-events:none}#search{width:250px;padding:8px 35px 8px 36px;border:1px solid #d6e1e9;background:white;border-radius:9px;font-size:12px;color:var(--ink);line-height:1.8}#search::placeholder{color:#7c8c9b}.search-key{position:absolute;right:11px;top:50%;transform:translateY(-50%);font-size:11px;color:#8393a2;border:1px solid #e2e8ed;border-radius:4px;padding:0 4px;line-height:1.5;pointer-events:none}.tool-button{border:1px solid #d6e1e9;border-radius:9px;color:#52677d;background:white;padding:7px 11px;font-size:12px;white-space:nowrap;line-height:1.8}.tool-button:hover{background:#eef4f6}.mobile-menu{display:none}.progress-track{position:fixed;top:0;left:var(--side);right:0;height:3px;z-index:40;background:transparent}.progress-bar{height:100%;width:0;background:linear-gradient(90deg,#169c93,#55bca1);transition:width .1s linear}
.reading-shell{max-width:1210px;margin:auto;padding:37px 45px 80px}.document-meta{display:flex;align-items:center;justify-content:space-between;font-size:11px;color:#7c8b9b;margin-bottom:18px;gap:12px}.document-meta .pill{color:var(--accent);background:#e4f1ef;padding:3px 10px;border-radius:99px;font-weight:650}.document-meta .right{display:flex;gap:18px}.intro,.chapter{background:var(--paper);border:1px solid var(--line);border-radius:15px;padding:34px 39px;margin-bottom:23px;box-shadow:var(--shadow);overflow:hidden}.intro{border-top:4px solid var(--accent);padding-top:29px}.eyebrow{font-size:10px!important;letter-spacing:2.2px;color:var(--accent)!important;font-weight:750;margin:0 0 12px!important}.document-title{font-size:34px;letter-spacing:-1px;line-height:1.45;margin:0 0 22px;color:#17324f;font-weight:750}.intro>p{color:#62758a;font-size:14px}.intro>p:last-child{margin-bottom:0}.chapter>h2:first-child{margin-top:0}.chapter h2{font-size:24px;line-height:1.5;letter-spacing:-.35px;margin:5px 0 25px;padding-bottom:17px;border-bottom:1px solid #e5ebf0}.chapter h3{font-size:18px;line-height:1.65;margin:30px 0 14px;color:#1e4563}.chapter h4{font-size:16px;line-height:1.7;margin:24px 0 11px}.chapter p{margin:12px 0;color:#344e66}.chapter li{margin:6px 0;color:#344e66}.chapter ul,.chapter ol{padding-left:24px;margin:15px 0 19px}.chapter strong{color:#143955;font-weight:700}.chapter hr{height:1px;border:0;background:#e1e9ef;margin:28px 0}.chapter blockquote,.intro blockquote{margin:21px 0;padding:16px 21px;border-left:3px solid #239c92;border-radius:0 10px 10px 0;background:#f0f8f6;color:#295c5b}.chapter blockquote p,.intro blockquote p{color:#295c5b;font-size:14px;margin:5px 0}.chapter :not(pre)>code,.intro :not(pre)>code{background:#edf2f7;border:1px solid #e0e7ef;color:#315675;padding:2px 5px;border-radius:4px;font:12.5px/1.6 Consolas,"Cascadia Code",monospace;overflow-wrap:anywhere}.table-scroll{overflow:auto;border:1px solid #dce6ed;border-radius:9px;margin:21px 0;scrollbar-width:thin}.table-scroll table{border-collapse:collapse;width:100%;font-size:12.5px;line-height:1.85;min-width:460px;text-align:left}.table-scroll th{background:#edf3f7;color:#315069;padding:11px 14px;border-bottom:1px solid #d6e2e9;font-weight:650;white-space:nowrap}.table-scroll td{padding:12px 14px;border-bottom:1px solid #e6edf2;vertical-align:top;color:#3a5268;overflow-wrap:anywhere;min-width:110px}.table-scroll tr:last-child td{border-bottom:0}.table-scroll tbody tr:nth-child(even){background:#fafcfd}.table-scroll td:first-child{color:#25465f;font-weight:550}.table-scroll td p{margin:0}
figure{margin:27px 0;border:1px solid #deE8ed;border-radius:10px;background:#f9fcfd;padding:13px;overflow:auto}figure img{display:block;width:100%;height:auto;min-width:0;border-radius:5px;cursor:zoom-in}img.diagram-image{max-width:100%;height:auto;cursor:zoom-in}figcaption{font-size:11px;color:#748599;text-align:center;line-height:1.8;padding:12px 6px 0}.source-link{overflow-wrap:anywhere}details{margin:17px 0;border:1px solid #dce5ed;background:#fcfdfe;border-radius:10px;overflow:hidden}summary{cursor:pointer;padding:14px 18px;font-size:14px;font-weight:650;line-height:1.7;color:#244b66;list-style:none;display:flex;gap:12px;align-items:flex-start;background:#f6f9fb}summary::-webkit-details-marker{display:none}summary::before{content:'+';font:20px/1.25 Consolas,monospace;font-weight:400;color:#198d85}details[open]>summary{border-bottom:1px solid #e3ebf0;background:#f0f7f6}details[open]>summary::before{content:'−'}details>*:not(summary){margin-left:20px!important;margin-right:20px!important}details>:last-child:not(summary){margin-bottom:19px!important}details>p,details>ul,details>ol{font-size:14px}.code-details>pre{margin:0!important;border-radius:0;border:0}.code-details summary{font-size:12px}.code-details pre,pre{background:#172c43;color:#deebf4;padding:21px;overflow:auto;font:12px/1.9 Consolas,"Cascadia Code",monospace;tab-size:4}.code-details pre code{font:inherit;white-space:pre}p>a,li>a{overflow-wrap:anywhere}.reading-end{display:flex;justify-content:space-between;gap:15px;border-top:1px solid var(--line);padding:23px 0 0;color:#8390a0;font-size:12px}.reading-end button{border:0;background:none;color:var(--accent);font-size:12px;padding:0}
.search-results{position:fixed;top:65px;right:46px;width:min(660px,calc(100vw - var(--side) - 70px));max-height:72vh;overflow:auto;z-index:50;background:white;border:1px solid #d6e2ea;border-radius:13px;box-shadow:0 20px 80px #203e6533;padding:8px}.search-heading{font-size:11px;color:#75869a;padding:10px 12px;border-bottom:1px solid #edf1f5}.search-result{display:block;width:100%;text-align:left;padding:13px 12px;border:0;background:white;border-bottom:1px solid #edf1f5;border-radius:5px}.search-result:hover,.search-result:focus-visible{background:#edf7f4}.search-result strong{display:block;color:#23445f;font-size:13px}.search-result span{display:block;color:#6b7e91;font-size:11px;line-height:1.8;margin-top:5px}.search-result em{font-style:normal;font-size:10px;letter-spacing:.4px;color:#16857c}.search-results mark{background:#ffe8a3;color:#284451;padding:0 1px;border-radius:2px}.search-empty{padding:25px 15px;font-size:13px;color:#75869a}.backdrop{display:none}.zoom-dialog{padding:0;border:0;width:min(1500px,96vw);max-width:96vw;max-height:94vh;border-radius:14px;background:#f7fafc;box-shadow:0 20px 90px #0005}.zoom-dialog::backdrop{background:rgba(17,35,55,.72)}.zoom-head{display:flex;align-items:center;justify-content:space-between;padding:12px 18px;background:white;border-bottom:1px solid var(--line);font-size:12px;color:#566d80;gap:20px}.zoom-body{overflow:auto;padding:18px;max-height:84vh}.zoom-body img{display:block;max-width:none;width:100%;height:auto;background:white}.zoom-note{font-size:11px;color:#8a98a6}.toast{position:fixed;bottom:28px;right:28px;border:1px solid #c9dedc;border-radius:9px;background:#ecf8f4;padding:11px 17px;font-size:12px;color:#216f67;box-shadow:var(--shadow);z-index:60}
@media(min-width:1650px){.reading-shell{max-width:1320px}.chapter,.intro{padding-left:50px;padding-right:50px}.chapter p,.chapter li{font-size:16px}.table-scroll table{font-size:13px}}
@media(max-width:1190px){:root{--side:252px}.topbar{padding:0 27px}.reading-shell{padding:27px 27px 65px}.chapter,.intro{padding:28px}.breadcrumb{display:none}.top-actions{margin-left:auto}.document-title{font-size:29px}.search-results{right:27px}.brand{padding-left:22px;padding-right:22px}.brand h1{font-size:17px}.brand p{font-size:10px}}
@media(max-width:850px){:root{--side:0px}.sidebar{width:288px;transform:translateX(-100%);transition:transform .18s ease}.sidebar.open{transform:none}.main{margin-left:0}.topbar{height:65px;padding:0 18px}.mobile-menu{display:block;padding:7px 10px}.top-actions{margin-left:0;flex:1;justify-content:flex-end}.search-wrap{flex:1;max-width:300px}#search{width:100%}.breadcrumb{display:none}.reading-shell{padding:20px 18px 50px}.document-title{font-size:28px}.chapter,.intro{padding:25px 23px}.chapter h2{font-size:22px}.chapter p,.chapter li{font-size:14px}.chapter h3{font-size:17px}.backdrop.visible{display:block;position:fixed;inset:0;background:#142b4960;z-index:25}.search-results{top:60px;right:16px;width:calc(100vw - 32px)}html{scroll-padding-top:85px}.sidebar-foot{font-size:11px}.document-meta .right{gap:10px}.progress-track{left:0}}
@media(max-width:500px){.topbar{padding:0 12px;gap:8px}.top-actions{gap:6px}.tool-button{padding:6px 8px;font-size:11px}#toggle-details{display:none}#search{font-size:11px}.search-key{display:none}.reading-shell{padding:16px 11px 40px}.chapter,.intro{padding:23px 18px;border-radius:12px}.document-title{font-size:25px}.document-meta{font-size:10px}.document-meta .right span:first-child{display:none}.chapter h2{font-size:20px}.table-scroll th,.table-scroll td{padding:10px}.table-scroll table{min-width:420px}figure{padding:6px}.chapter blockquote{padding:13px 15px}.reading-end{font-size:11px}.zoom-body{padding:6px}.zoom-body img{width:950px}.zoom-note{display:none}}
@media(prefers-reduced-motion:reduce){html{scroll-behavior:auto}*{transition:none!important}}
@media print{@page{margin:17mm 14mm}body{background:white;font-size:10pt;line-height:1.6}.sidebar,.topbar,.document-meta,.progress-track,.reading-end,.search-results,.toast,.backdrop,.zoom-dialog{display:none!important}.main{margin:0}.reading-shell{max-width:none;padding:0}.article[hidden]{display:none!important}.intro,.chapter{padding:0;margin:0 0 20px;border:0;border-radius:0;box-shadow:none;overflow:visible}.intro{border:0}.document-title{font-size:23pt}.eyebrow{font-size:8pt!important}.chapter h2{font-size:16pt;break-after:avoid;margin-top:26px}.chapter h3{font-size:12pt;break-after:avoid}.chapter p,.chapter li,details>p{font-size:10pt}.chapter blockquote{background:#f5f8f8;border-left:2px solid #59958b;padding:9px 13px}.table-scroll{overflow:visible}.table-scroll table{min-width:0;font-size:8pt}.table-scroll th{white-space:normal}.table-scroll td{min-width:0}figure{break-inside:avoid}figure img{max-height:21cm;object-fit:contain}details{break-inside:auto}details>*:not(summary){margin-left:12px!important;margin-right:12px!important}summary{font-size:10pt}pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:8pt;color:#253d50;background:#f2f5f7}pre code{white-space:pre-wrap!important}a{color:inherit;text-decoration:none}.chapter h2,.chapter h3{scroll-margin:0}}
"""


CSS += r"""
.document-list{display:block;padding:0}.document-picker{padding:0 16px 5px;flex-shrink:0}.document-picker label{display:block;font-size:11px;color:var(--muted);margin:0 10px 7px}.document-picker select{width:100%;padding:11px 31px 11px 12px;border:1px solid #b9d9d3;border-radius:9px;background:#eaf6f2;color:#205e59;font:600 13px/1.5 "Segoe UI","Microsoft YaHei",sans-serif;cursor:pointer}.toc{min-height:100px}.sidebar .brand{flex-shrink:0}.walkthrough{margin:26px 0;border:1px solid #bcdad6;border-radius:12px;background:#f9fcfb;overflow:hidden}.walkthrough-intro{padding:20px 22px 12px;border-bottom:1px solid #d7e7e2}.walkthrough-intro>strong{font-size:17px}.walkthrough-intro p{font-size:13px!important;line-height:1.8;margin:8px 0!important}.walkthrough-intro .walkthrough-note{color:#59766c;font-size:12px!important}.walkthrough-tabs{display:flex;gap:7px;padding:13px 17px;background:#edf6f3;overflow-x:auto;scrollbar-width:thin}.walkthrough-step{flex:0 0 auto;display:flex;align-items:center;gap:7px;max-width:235px;text-align:left;border:1px solid #ccddd8;border-radius:8px;padding:9px 11px;background:white;color:#496b64;font-size:12px;line-height:1.5}.walkthrough-step>span{font:700 11px Consolas,monospace;opacity:.75}.walkthrough-step[aria-selected=true]{background:#167c72;color:white;border-color:#167c72}.walkthrough-panel{padding:19px 22px 7px}.walkthrough-panel>h4{margin:0 0 16px!important;font-size:17px!important}.walkthrough-panel dl{display:grid;gap:12px;margin:0}.walkthrough-field{display:grid;grid-template-columns:82px minmax(0,1fr);gap:12px;font-size:13px;line-height:1.85}.walkthrough-field dt{font-weight:700;color:#247265}.walkthrough-field dd{margin:0;color:#355269;white-space:pre-wrap;overflow-wrap:anywhere}.walkthrough-source{font-size:12px!important;margin-top:17px!important}.walkthrough-snapshot{margin:13px 0!important}.walkthrough-snapshot pre{margin:0!important;border-radius:0}.walkthrough-controls{display:flex;align-items:center;justify-content:space-between;gap:15px;padding:13px 20px;border-top:1px solid #dce9e5;background:#f2f8f5}.walkthrough-position{font-size:12px;color:#557c70;font-variant-numeric:tabular-nums}.walkthrough-controls button:disabled{opacity:.4}.walkthrough-panel:focus-visible{outline:2px solid #53a99a;outline-offset:-3px}
@media(max-width:500px){.walkthrough-intro,.walkthrough-panel{padding-left:15px;padding-right:15px}.walkthrough-field{grid-template-columns:1fr;gap:1px}.walkthrough-tabs{padding-left:12px;padding-right:12px}.walkthrough-controls{padding-left:14px;padding-right:14px}.walkthrough-step{max-width:195px}.document-picker{padding-bottom:0}.document-meta .right .updated-date{display:none}}
@media print{.walkthrough{border:1px solid #aaa;overflow:visible;background:white;break-inside:auto}.walkthrough-tabs,.walkthrough-controls{display:none!important}.walkthrough-panel,.walkthrough-panel[hidden]{display:block!important;padding:14px;border-top:1px solid #ddd;break-inside:auto}.walkthrough-intro{padding:14px}.walkthrough-field{font-size:9pt;grid-template-columns:70px minmax(0,1fr)}.walkthrough-panel h4{break-after:avoid}.walkthrough-snapshot{break-inside:auto}.walkthrough-source{font-size:8pt!important}}
"""


SCRIPT = r"""
(() => {
  'use strict';
  const documents = JSON.parse(document.querySelector('#reader-document-metadata').textContent);
  const searchIndex = JSON.parse(document.querySelector('#reader-search-index').textContent);
  const articles = [...document.querySelectorAll('.article')];
  const search = document.querySelector('#search');
  const results = document.querySelector('#search-results');
  const sidebar = document.querySelector('.sidebar');
  const backdrop = document.querySelector('.backdrop');
  const toc = document.querySelector('#toc');
  let current = documents[0].id;
  let frame = false;
  let searchTimer;
  const escape = value => String(value).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const normalize = value => String(value).toLocaleLowerCase();
  function closeMenu(){sidebar.classList.remove('open');backdrop.classList.remove('visible');document.querySelector('#menu-toggle').setAttribute('aria-expanded','false');}
  function activeArticle(){return document.querySelector('#document-'+current);}
  function detailsState(){const all=[...activeArticle().querySelectorAll('details')];const open=all.length&&all.every(x=>x.open);document.querySelector('#toggle-details').textContent=open?'收起展开内容':'展开全部';}
  function openDocument(id, target, replace = false){
    if(!documents.some(x=>x.id===id))return;
    current=id;
    articles.forEach(x=>x.hidden=x.id!=='document-'+id);
    document.querySelectorAll('.document-button').forEach(x=>x.setAttribute('aria-current',String(x.dataset.document===id)));
    document.querySelector('#document-select').value=id;
    const info=documents.find(x=>x.id===id);
    document.querySelector('#current-label').textContent=info.label;
    document.querySelector('#section-count').textContent=info.navigation.filter(x=>x.level===2).length+' 个章节';
    toc.innerHTML=info.navigation.map(x=>`<a href="#${x.id}" data-target="${x.id}" class="${x.level===3?'sub':''}">${escape(x.title)}</a>`).join('');
    const hash='#'+(target||id);
    if(location.hash!==hash){if(replace)history.replaceState(null,'',hash);else history.pushState(null,'',hash);}
    closeMenu();
    const destination=target&&document.getElementById(target);
    if(destination){for(let p=destination.parentElement;p;p=p.parentElement)if(p.tagName==='DETAILS')p.open=true;destination.scrollIntoView({block:'start'});}
    else window.scrollTo({top:0,behavior:'instant'});
    detailsState();updateProgress();
  }
  function followHash(){let value='';try{value=decodeURIComponent(location.hash.slice(1));}catch{return false;}const info=documents.find(x=>value===x.id||value.startsWith(x.id+'-'));if(info){openDocument(info.id,value===info.id?null:value,true);return true;}return false;}
  function updateProgress(){
    const article=activeArticle();
    const start=article.getBoundingClientRect().top+window.scrollY;
    const height=Math.max(1,article.offsetHeight-window.innerHeight+95);
    const pct=Math.max(0,Math.min(100,(window.scrollY-start+85)/height*100));
    document.querySelector('#progress').style.width=pct+'%';
    document.querySelector('#progress-label').textContent=Math.round(pct)+'%';
    const headings=[...article.querySelectorAll('h2[id],h3[id]')].filter(x=>!x.closest('details'));
    let active=headings[0];for(const heading of headings){if(heading.getBoundingClientRect().top<=140)active=heading;else break;}
    toc.querySelectorAll('a').forEach(link=>{const selected=active&&link.dataset.target===active.id;link.classList.toggle('active',!!selected);if(selected)link.setAttribute('aria-current','location');else link.removeAttribute('aria-current');});
    frame=false;
  }
  function highlight(text, words){
    const lowered=normalize(text);const ranges=[];
    words.forEach(word=>{let pos=0;while((pos=lowered.indexOf(word,pos))!==-1){ranges.push([pos,pos+word.length]);pos+=word.length;}});
    ranges.sort((a,b)=>a[0]-b[0]);let output='',last=0;for(const [start,end] of ranges){if(start<last)continue;output+=escape(text.slice(last,start))+'<mark>'+escape(text.slice(start,end))+'</mark>';last=end;}return output+escape(text.slice(last));
  }
  function renderSearch(){
    const query=search.value.trim();if(!query){results.hidden=true;return;}
    const words=normalize(query).split(/\s+/).filter(Boolean);
    const hits=searchIndex.filter(x=>words.every(w=>normalize(x.title+' '+x.text).includes(w))).sort((a,b)=>Number(words.some(w=>normalize(b.title).includes(w)))-Number(words.some(w=>normalize(a.title).includes(w))));
    results.hidden=false;
    let markup=`<div class="search-heading">搜索全部资料 · ${hits.length} 个相关章节</div>`;
    markup+=hits.slice(0,25).map(hit=>{
      const info=documents.find(d=>d.id===hit.document);const lower=normalize(hit.text);let pos=Math.min(...words.map(w=>lower.indexOf(w)).filter(x=>x>=0));if(!Number.isFinite(pos))pos=0;const start=Math.max(0,pos-35);const snippet=(start?'…':'')+hit.text.slice(start,start+170)+(start+170<hit.text.length?'…':'');
      return `<button class="search-result" data-document="${hit.document}" data-result-target="${hit.id}"><em>${escape(info.label)}</em><strong>${highlight(hit.title,words)}</strong><span>${highlight(snippet,words)}</span></button>`;
    }).join('');
    if(!hits.length)markup+='<p class="search-empty">没有找到对应内容，试试“权限”“发布”或“成本”。</p>';
    results.innerHTML=markup;
  }
  function selectStep(box, index, focus=false){
    const tabs=[...box.querySelectorAll('.walkthrough-step')];
    if(index<0||index>=tabs.length)return;
    tabs.forEach((tab,i)=>{tab.setAttribute('aria-selected',String(i===index));tab.tabIndex=i===index?0:-1;});
    box.querySelectorAll('.walkthrough-panel').forEach((panel,i)=>panel.hidden=i!==index);
    box.dataset.currentStep=String(index);
    box.querySelector('[data-step-prev]').disabled=index===0;
    box.querySelector('[data-step-next]').disabled=index===tabs.length-1;
    box.querySelector('.walkthrough-position').textContent=(index+1)+' / '+tabs.length;
    if(focus){tabs[index].focus();tabs[index].scrollIntoView({block:'nearest',inline:'nearest'});}
    updateProgress();
  }
  document.querySelectorAll('.walkthrough').forEach(box=>{
    box.dataset.currentStep='0';
    box.addEventListener('click',event=>{
      const tab=event.target.closest('.walkthrough-step');
      if(tab){selectStep(box,Number(tab.dataset.stepIndex));return;}
      if(event.target.closest('[data-step-prev]'))selectStep(box,Number(box.dataset.currentStep)-1);
      if(event.target.closest('[data-step-next]'))selectStep(box,Number(box.dataset.currentStep)+1);
    });
    box.addEventListener('keydown',event=>{
      if(!event.target.closest('.walkthrough-step'))return;
      const count=box.querySelectorAll('.walkthrough-step').length;
      const current=Number(box.dataset.currentStep);
      const next={ArrowRight:(current+1)%count,ArrowLeft:(current-1+count)%count,Home:0,End:count-1}[event.key];
      if(next!==undefined){event.preventDefault();selectStep(box,next,true);}
    });
  });
  document.querySelector('#document-select').addEventListener('change',event=>openDocument(event.target.value));
  document.addEventListener('click',event=>{
    const doc=event.target.closest('[data-document-link]');if(doc){event.preventDefault();openDocument(doc.dataset.documentLink);return;}
    const button=event.target.closest('.document-button');if(button){openDocument(button.dataset.document);return;}
    const nav=event.target.closest('#toc a');if(nav){event.preventDefault();openDocument(current,nav.dataset.target);return;}
    const result=event.target.closest('.search-result');if(result){
      const words=normalize(search.value).trim().split(/\s+/).filter(Boolean);openDocument(result.dataset.document,result.dataset.resultTarget);const target=document.getElementById(result.dataset.resultTarget);const section=target?.closest('section');if(section){section.querySelectorAll('details').forEach(x=>{if(words.every(w=>normalize(x.textContent).includes(w)))x.open=true;});section.querySelectorAll('.walkthrough').forEach(box=>{const panels=[...box.querySelectorAll('.walkthrough-panel')];const index=panels.findIndex(panel=>words.every(w=>normalize(panel.textContent).includes(w)));if(index>=0)selectStep(box,index);});}results.hidden=true;detailsState();return;
    }
    const img=event.target.closest('img.diagram-image');if(img){const dialog=document.querySelector('#zoom');document.querySelector('#zoom-image').src=img.src;document.querySelector('#zoom-image').alt=img.alt;document.querySelector('#zoom-caption').textContent=img.alt||'图解';dialog.showModal();return;}
    if(!event.target.closest('.search-wrap')&&!event.target.closest('.search-results'))results.hidden=true;
  });
  search.addEventListener('input',()=>{clearTimeout(searchTimer);searchTimer=setTimeout(renderSearch,100);});
  search.addEventListener('focus',()=>{if(search.value.trim())renderSearch();});
  search.addEventListener('keydown',event=>{if(event.key==='Enter'){const first=results.querySelector('.search-result');if(first){event.preventDefault();first.click();}}if(event.key==='Escape'){results.hidden=true;search.blur();}});
  document.addEventListener('keydown',event=>{if(event.key==='/'&&!/INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName)){event.preventDefault();search.focus();}if(event.key==='Escape'){results.hidden=true;closeMenu();}});
  document.querySelector('#menu-toggle').addEventListener('click',()=>{const open=sidebar.classList.toggle('open');backdrop.classList.toggle('visible',open);document.querySelector('#menu-toggle').setAttribute('aria-expanded',String(open));});
  backdrop.addEventListener('click',closeMenu);
  document.querySelector('#toggle-details').addEventListener('click',()=>{const nodes=[...activeArticle().querySelectorAll('details')];const close=nodes.length&&nodes.every(x=>x.open);nodes.forEach(x=>x.open=!close);detailsState();});
  document.addEventListener('toggle',event=>{if(event.target.tagName==='DETAILS'){detailsState();updateProgress();}},true);
  document.querySelector('#print').addEventListener('click',()=>window.print());
  let printState=[];
  window.addEventListener('beforeprint',()=>{printState=[...activeArticle().querySelectorAll('details')].map(x=>[x,x.open]);printState.forEach(([x])=>x.open=true);});
  window.addEventListener('afterprint',()=>{printState.forEach(([x,open])=>x.open=open);printState=[];detailsState();});
  document.querySelector('#to-top').addEventListener('click',()=>window.scrollTo({top:0,behavior:'smooth'}));
  document.querySelector('#zoom-close').addEventListener('click',()=>document.querySelector('#zoom').close());
  document.querySelector('#zoom').addEventListener('click',event=>{if(event.target===event.currentTarget)event.currentTarget.close();});
  window.addEventListener('scroll',()=>{if(!frame){requestAnimationFrame(updateProgress);frame=true;}},{passive:true});
  window.addEventListener('resize',updateProgress);
  window.addEventListener('popstate',followHash);
  if(!followHash())openDocument(current,null,true);
})();
"""


def safe_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c").replace("&", "\\u0026")


def build():
    articles, metadata, search_data = [], [], []
    flows = load_flows()
    for key, label, filename, ordinal in DOCUMENTS:
        source = ROOT / filename
        if not source.is_file():
            raise FileNotFoundError(f"尚未找到正文：{source}")
        body, title, navigation, sections = clean_document(source, key, ordinal, flows)
        metadata.append({"id": key, "label": label, "title": title, "navigation": navigation})
        search_data.extend(sections)
        articles.append(f'<article class="article" id="document-{key}" aria-label="{html.escape(label)}"'+(' hidden' if key != DOCUMENTS[0][0] else '')+'>'+body+'</article>')
    doc_options = "".join(f'<option value="{key}">{ordinal} · {html.escape(label)}</option>' for key, label, _, ordinal in DOCUMENTS)
    doc_buttons = ('<div class="document-picker"><label for="document-select">按学习顺序选择一篇</label>'
                   f'<select id="document-select" aria-label="选择阅读材料">{doc_options}</select></div>')
    page = f'''<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="light"><title>Knowledge Hub · 项目全解</title><style>{CSS}</style></head>
<body><div class="progress-track" aria-hidden="true"><div class="progress-bar" id="progress"></div></div>
<aside class="sidebar" aria-label="阅读导航"><div class="brand"><div class="brand-line"><span class="brand-icon" aria-hidden="true"><svg width="23" height="23" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M4 4h6a3 3 0 0 1 3 3v14a4 4 0 0 0-4-3H4V4Z"/><path d="M20 4h-4a3 3 0 0 0-3 3v14a4 4 0 0 1 4-3h3V4Z"/><path d="M7 8h3M7 11h3M16 8h1M16 11h1"/></svg></span><h1>Knowledge Hub</h1></div><p>企业项目 · 面试资料</p></div><div class="nav-label">阅读材料</div><nav class="document-list" aria-label="材料切换">{doc_buttons}</nav><div class="nav-label">本篇目录</div><nav id="toc" class="toc" aria-label="章节目录"></nav><div class="sidebar-foot"><span class="status-dot"></span>离线阅读 · 点击图解可放大</div></aside>
<div class="backdrop"></div><main class="main"><header class="topbar"><button class="tool-button mobile-menu" id="menu-toggle" aria-label="打开阅读目录" aria-expanded="false">☰ 目录</button><div class="breadcrumb">面试资料 <span aria-hidden="true"> / </span> <b id="current-label">企业项目讲解</b></div><div class="top-actions"><div class="search-wrap"><span class="search-icon" aria-hidden="true"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="10" cy="10" r="6"/><path d="m15 15 5 5"/></svg></span><input id="search" type="search" placeholder="搜索资料中的内容" aria-label="搜索全部资料" autocomplete="off"><span class="search-key" aria-hidden="true">/</span></div><button class="tool-button" id="toggle-details">展开全部</button><button class="tool-button" id="print">打印本篇</button></div></header><div class="search-results" id="search-results" aria-live="polite" hidden></div><div class="reading-shell"><div class="document-meta"><span class="pill">业务 · 设计 · 实现 · 演进</span><div class="right"><span id="section-count"></span><span>阅读进度 <b id="progress-label">0%</b></span></div></div>{''.join(articles)}<footer class="reading-end"><span>Knowledge Hub · 企业知识管理与智能问答</span><button id="to-top">回到顶部 ↑</button></footer></div></main>
<dialog class="zoom-dialog" id="zoom" aria-label="查看图解"><div class="zoom-head"><span id="zoom-caption">图解</span><span class="zoom-note">小屏幕可横向滚动查看</span><button id="zoom-close" class="tool-button">关闭 ✕</button></div><div class="zoom-body"><img id="zoom-image" alt=""></div></dialog>
<script type="application/json" id="reader-document-metadata">{safe_json(metadata)}</script><script type="application/json" id="reader-search-index">{safe_json(search_data)}</script><script>{SCRIPT}</script></body></html>'''
    page = page.replace("企业项目 · 面试资料", "项目全解 · 学习与面试")
    page = page.replace('面试资料 <span aria-hidden="true"> / </span>', '项目全解 <span aria-hidden="true"> / </span>')
    page = page.replace('<b id="current-label">企业项目讲解</b>', '<b id="current-label">业务与系统地图</b>')
    page = page.replace('<span id="section-count"></span>', '<span class="updated-date">更新于 2026-12-02</span><span id="section-count"></span>')
    OUTPUT.write_text(page, encoding="utf-8")
    print(json.dumps({"output": str(OUTPUT), "bytes": OUTPUT.stat().st_size, "documents": len(metadata), "chapters": len(search_data), "embedded_images": page.count('class="diagram-image"') + page.count('class="diagram-image ')}, ensure_ascii=True))


if __name__ == "__main__":
    build()

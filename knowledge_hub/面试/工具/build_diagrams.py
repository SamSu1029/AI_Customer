#!/usr/bin/env python3
"""Render the interview's authored diagram definitions into standalone SVGs.

No third-party libraries, network assets, or application imports are required.
Run from any directory: python build_diagrams.py [--source path/to/definitions.json]
All diagram text and layout data are owned by the Markdown author, not this script.
"""
from __future__ import annotations

import argparse
from html import escape
import json
from pathlib import Path
import re
import sys
import unicodedata
import xml.etree.ElementTree as ET


FONT = "'Microsoft YaHei','PingFang SC','Noto Sans CJK SC',Arial,sans-serif"
INK = "#17324d"
MUTED = "#60748a"
CURRENT = "#148778"
PLANNED = "#c98529"
PALETTE = {
    "current": ("#ebf8f4", "#7cbdb2", INK),
    "planned": ("#fff7e9", "#dba451", "#704c1b"),
    "neutral": ("#f3f6fa", "#bdcbd9", INK),
    "storage": ("#eef4ff", "#93aed8", INK),
    "decision": ("#fff7e9", "#dba451", "#704c1b"),
    "lane": ("#f7f9fc", "#dde5ed", MUTED),
}


def approximate_width(text: str, font_size: float = 16) -> float:
    """Conservative width estimate for mixed CJK / Latin text."""
    result = 0.0
    for char in text:
        if unicodedata.combining(char):
            continue
        if unicodedata.east_asian_width(char) in "WF":
            result += font_size
        elif char.isspace():
            result += font_size * 0.34
        elif char in "ilI1.,:;'`|![](){}":
            result += font_size * 0.40
        elif char in "MW@%#":
            result += font_size * 0.82
        else:
            result += font_size * 0.61
    return result


def wrap_text(text: str, width: float, font_size: float = 16) -> list[str]:
    if width <= font_size:
        raise ValueError("Text area is too narrow")
    lines = []
    for paragraph in str(text).split("\n"):
        if not paragraph:
            lines.append("")
            continue
        current = ""
        for char in paragraph:
            if current and approximate_width(current + char, font_size) > width:
                lines.append(current.rstrip())
                current = char.lstrip()
            else:
                current += char
        lines.append(current.rstrip())
    return lines


def fmt(number: float) -> str:
    return f"{number:g}"


def text_block(text, x, y, width, *, font_size=16, line_height=None,
               color=INK, weight=400, align="start", center_y=False):
    lines = wrap_text(str(text), width, font_size)
    line_height = line_height or font_size * 1.48
    if center_y:
        y -= (len(lines) - 1) * line_height / 2
        y += font_size * 0.34
    spans = []
    for index, line in enumerate(lines):
        spans.append(f'<tspan x="{fmt(x)}" y="{fmt(y + index * line_height)}">{escape(line)}</tspan>')
    return (f'<text font-size="{fmt(font_size)}" fill="{color}" font-weight="{weight}" '
            f'text-anchor="{align}">' + "".join(spans) + "</text>"), len(lines) * line_height


def svg_header(width, height, title, subtitle=""):
    accessible_description = f"{title}。{subtitle}".rstrip("。")
    return [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" aria-labelledby="diagram-title diagram-description">',
        f'<title id="diagram-title">{escape(title)}</title>',
        f'<desc id="diagram-description">{escape(accessible_description)}</desc>',
        '<defs>',
        f'<marker id="arrow-current" markerWidth="10" markerHeight="10" refX="8" refY="5" '
        f'orient="auto" markerUnits="userSpaceOnUse"><path d="M1 1 L9 5 L1 9 Z" fill="{CURRENT}"/></marker>',
        f'<marker id="arrow-planned" markerWidth="10" markerHeight="10" refX="8" refY="5" '
        f'orient="auto" markerUnits="userSpaceOnUse"><path d="M1 1 L9 5 L1 9 Z" fill="{PLANNED}"/></marker>',
        '</defs>',
        '<rect width="100%" height="100%" rx="20" fill="#ffffff"/>',
        f'<g font-family="{escape(FONT, quote=True)}">',
        '<rect x="28" y="29" width="5" height="29" rx="2.5" fill="#148778"/>',
        text_block(title, 47, 53, width - 78, font_size=26, weight=700)[0],
        text_block(subtitle, 47, 83, width - 78, font_size=14, color=MUTED)[0] if subtitle else "",
    ]


def box_path(node):
    x, y, w, h = (float(node[key]) for key in ("x", "y", "w", "h"))
    kind = node.get("kind", "current")
    fill, border, _ = PALETTE.get(kind, PALETTE["current"])
    dash = ' stroke-dasharray="6 4"' if kind == "planned" else ""
    if kind == "storage":
        depth = min(12, h * .15)
        d = (f"M{x} {y+depth} C{x} {y-depth/3} {x+w} {y-depth/3} {x+w} {y+depth} "
             f"L{x+w} {y+h-depth} C{x+w} {y+h+depth/3} {x} {y+h+depth/3} {x} {y+h-depth} Z")
        return (f'<path d="{d}" fill="{fill}" stroke="{border}" stroke-width="1.6"/>'
                f'<path d="M{x} {y+depth} C{x} {y+depth*2.3} {x+w} {y+depth*2.3} '
                f'{x+w} {y+depth}" fill="none" stroke="{border}" stroke-width="1.4"/>')
    return (f'<rect x="{fmt(x)}" y="{fmt(y)}" width="{fmt(w)}" height="{fmt(h)}" '
            f'rx="12" fill="{fill}" stroke="{border}" stroke-width="1.6"{dash}/>')


def anchor(node, side):
    x, y, w, h = (float(node[key]) for key in ("x", "y", "w", "h"))
    return {"left": (x, y+h/2), "right": (x+w, y+h/2),
            "top": (x+w/2, y), "bottom": (x+w/2, y+h)}[side]


def default_sides(source, target):
    sx, sy = anchor(source, "bottom")[0], source["y"] + source["h"] / 2
    tx, ty = anchor(target, "bottom")[0], target["y"] + target["h"] / 2
    if abs(tx-sx) > abs(ty-sy):
        return ("right", "left") if tx >= sx else ("left", "right")
    return ("bottom", "top") if ty >= sy else ("top", "bottom")


def edge_points(edge, source, target):
    auto_from, auto_to = default_sides(source, target)
    from_side, to_side = edge.get("from_side", auto_from), edge.get("to_side", auto_to)
    start, end = anchor(source, from_side), anchor(target, to_side)
    if "points" in edge:
        return [start, *[tuple(float(v) for v in pair) for pair in edge["points"]], end]
    if start[0] == end[0] or start[1] == end[1]:
        return [start, end]
    if from_side in {"left", "right"} and to_side in {"left", "right"}:
        middle = (start[0]+end[0])/2
        return [start, (middle, start[1]), (middle, end[1]), end]
    if from_side in {"top", "bottom"} and to_side in {"top", "bottom"}:
        middle = (start[1]+end[1])/2
        return [start, (start[0], middle), (end[0], middle), end]
    if from_side in {"left", "right"}:
        return [start, (end[0], start[1]), end]
    return [start, (start[0], end[1]), end]


def polyline(points, kind="current", *, arrow=True):
    planned = kind == "planned"
    stroke = PLANNED if planned else CURRENT
    dash = ' stroke-dasharray="7 5"' if planned else ""
    marker = f' marker-end="url(#arrow-{ "planned" if planned else "current"})"' if arrow else ""
    coords = " ".join(f"{fmt(x)},{fmt(y)}" for x, y in points)
    return (f'<polyline points="{coords}" fill="none" stroke="{stroke}" stroke-width="1.8" '
            f'stroke-linecap="round" stroke-linejoin="round"{dash}{marker}/>')


def edge_label(edge, points):
    label = edge.get("label")
    if not label:
        return ""
    # Prefer the longest line segment, leaving authored coordinates as an override.
    segments = [(a, b) for a, b in zip(points, points[1:]) if a != b]
    a, b = max(segments, key=lambda pair: abs(pair[0][0]-pair[1][0]) + abs(pair[0][1]-pair[1][1]))
    x = float(edge.get("label_x", (a[0]+b[0])/2))
    y = float(edge.get("label_y", (a[1]+b[1])/2-8))
    width = float(edge.get("label_width", min(250, max(84, abs(a[0]-b[0])-14))))
    font_size = 14
    lines = wrap_text(label, width, font_size)
    h = len(lines)*21 + 6
    actual_w = min(width, max(approximate_width(line, font_size) for line in lines)) + 14
    background = (f'<rect x="{fmt(x-actual_w/2)}" y="{fmt(y-16)}" width="{fmt(actual_w)}" '
                  f'height="{fmt(h)}" rx="4" fill="#ffffff" fill-opacity=".97"/>')
    return background + text_block(label, x, y, width, font_size=font_size, color=MUTED, align="middle")[0]


def render_graph(diagram):
    width, height = int(diagram.get("width", 1200)), int(diagram.get("height", 760))
    nodes = {node["id"]: node for node in diagram.get("nodes", [])}
    if len(nodes) != len(diagram.get("nodes", [])):
        raise ValueError("Duplicate node IDs")
    svg = svg_header(width, height, diagram["title"], diagram.get("subtitle", ""))
    for group in diagram.get("groups", []):
        kind = group.get("kind", "lane")
        fill, border, color = PALETTE.get(kind, PALETTE["lane"])
        dash = ' stroke-dasharray="7 5"' if kind == "planned" else ""
        svg.append(f'<rect x="{group["x"]}" y="{group["y"]}" width="{group["w"]}" '
                   f'height="{group["h"]}" rx="15" fill="{fill}" stroke="{border}"{dash}/>')
        svg.append(text_block(group.get("label", ""), group["x"]+17, group["y"]+26,
                              group["w"]-34, font_size=15, weight=600, color=color)[0])
    labels = []
    for edge in diagram.get("edges", []):
        if edge["from"] not in nodes or edge["to"] not in nodes:
            raise ValueError(f"Unknown edge endpoint: {edge}")
        points = edge_points(edge, nodes[edge["from"]], nodes[edge["to"]])
        svg.append(polyline(points, edge.get("kind", "current")))
        labels.append(edge_label(edge, points))
    for node in nodes.values():
        for key in ("x", "y", "w", "h"):
            if key not in node:
                raise ValueError(f"Node {node['id']} missing {key}")
        if node["x"] < 0 or node["y"] < 95 or node["x"]+node["w"] > width or node["y"]+node["h"] > height:
            raise ValueError(f"Node outside diagram bounds: {node['id']}")
        font_size = max(14, float(node.get("font_size", 16)))
        content = node.get("label", "")
        padding = 24
        content_width = node["w"] - padding
        color = PALETTE.get(node.get("kind", "current"), PALETTE["current"])[2]
        text, text_height = text_block(content, node["x"]+node["w"]/2,
                                      node["y"]+node["h"]/2, content_width,
                                      font_size=font_size, color=color,
                                      weight=node.get("weight", 500), align="middle", center_y=True)
        extra = 16 if node.get("kind") == "storage" else 10
        if text_height+extra > node["h"]:
            raise ValueError(f"Text overflows node {node['id']}: needs {text_height+extra:.0f}px, has {node['h']}px")
        svg.extend([box_path(node), text])
    svg.extend(labels)
    for note in diagram.get("notes", []):
        x, y, w = note.get("x", 35), note.get("y", height-35), note.get("w", width-70)
        svg.append(text_block(note["text"], x, y, w, font_size=max(14, note.get("font_size", 14)),
                              color=note.get("color", MUTED))[0])
    svg.append('</g></svg>')
    return "\n".join(svg)


def render_sequence(diagram):
    width = int(diagram.get("width", 1200))
    participants = diagram.get("participants", [])
    if len(participants) < 2:
        raise ValueError("A sequence diagram needs at least two participants")
    xs = {person["id"]: 100+(width-200)*i/(len(participants)-1) for i, person in enumerate(participants)}
    box_width = min(184, (width-100)/len(participants)-20)
    row_y = 234
    rows = []
    for index, message in enumerate(diagram.get("messages", []), 1):
        source, target = message["from"], message["to"]
        if source not in xs or target not in xs:
            raise ValueError(f"Unknown sequence endpoint: {message}")
        distance = abs(xs[source]-xs[target])
        label_width = min(width-70, max(180, distance-18))
        label = f"{index:02d}  {message['label']}" if diagram.get("number_messages") else message["label"]
        label_lines = wrap_text(label, label_width, 15)
        row_height = max(70, 30 + len(label_lines)*23)
        rows.append((message, row_y, label_width, label))
        row_y += row_height
    height = max(int(diagram.get("height", 0)), row_y+55)
    svg = svg_header(width, height, diagram["title"], diagram.get("subtitle", ""))
    for person in participants:
        x = xs[person["id"]]
        svg.append(f'<line x1="{fmt(x)}" x2="{fmt(x)}" y1="177" y2="{height-45}" '
                   'stroke="#cfdae5" stroke-width="1.4" stroke-dasharray="5 6"/>')
        node = {"x": x-box_width/2, "y": 113, "w": box_width, "h": 65, "kind": person.get("kind", "neutral")}
        svg.append(box_path(node))
        svg.append(text_block(person["label"], x, 145, box_width-18,
                              font_size=16, align="middle", center_y=True, weight=600)[0])
    for message, y, label_width, label in rows:
        source_x, target_x = xs[message["from"]], xs[message["to"]]
        lines = wrap_text(label, label_width, 15)
        arrow_y = y + (len(lines)-1)*23 + 13
        if source_x == target_x:
            points = [(source_x, arrow_y), (source_x+65, arrow_y),
                      (source_x+65, arrow_y+18), (source_x, arrow_y+18)]
            text_x = min(width-label_width/2-28, source_x+label_width/2+16)
        else:
            points = [(source_x, arrow_y), (target_x, arrow_y)]
            text_x = (source_x+target_x)/2
        svg.append(polyline(points, message.get("kind", "current")))
        svg.append(f'<rect x="{fmt(text_x-label_width/2-7)}" y="{fmt(y-17)}" '
                   f'width="{fmt(label_width+14)}" height="{len(lines)*23}" rx="4" fill="#ffffff"/>')
        svg.append(text_block(label, text_x, y, label_width, font_size=15,
                              color=INK, align="middle", line_height=23)[0])
    for note in diagram.get("notes", []):
        svg.append(text_block(note["text"], note.get("x", 35), note.get("y", height-17),
                              note.get("w", width-70), font_size=14, color=MUTED)[0])
    svg.append('</g></svg>')
    return "\n".join(svg)


def build(source: Path):
    definition = json.loads(source.read_text(encoding="utf-8-sig"))
    diagrams = definition["diagrams"] if isinstance(definition, dict) else definition
    written = []
    for diagram in diagrams:
        filename = diagram["filename"]
        if not re.fullmatch(r"[^/\\]+\.svg", filename) or filename in {".svg", "..svg"}:
            raise ValueError(f"Invalid output filename: {filename}")
        markup = render_sequence(diagram) if diagram.get("mode") == "sequence" else render_graph(diagram)
        ET.fromstring(markup)
        destination = source.parent/filename
        destination.write_text(markup, encoding="utf-8")
        written.append(destination)
    return written


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path,
                        default=Path(__file__).resolve().parents[1]/"图解"/"图解定义.json")
    args = parser.parse_args()
    for path in build(args.source):
        print(str(path))


if __name__ == "__main__":
    try:
        main()
    except (KeyError, ValueError, OSError, ET.ParseError) as exc:
        print(f"Diagram build failed: {exc}", file=sys.stderr)
        sys.exit(1)

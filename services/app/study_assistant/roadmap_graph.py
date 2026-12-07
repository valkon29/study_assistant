"""Render the published lesson graph for delivery in Telegram."""

from html import escape
from struct import unpack_from
from subprocess import run
from textwrap import wrap
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from .roadmap import LessonPrerequisite

ROADMAP_STATUS_LABELS = {
    "locked": "заблокировано",
    "pending": "доступно",
    "in_progress": "в процессе",
    "review_needed": "нужно повторить",
    "completed": "завершено",
    "needs_sources": "нужны источники",
}
_STATUS_COLORS = {
    "locked": ("#F1F5F9", "#94A3B8"),
    "pending": ("#DBEAFE", "#3B82F6"),
    "in_progress": ("#EDE9FE", "#8B5CF6"),
    "review_needed": ("#FFE4E6", "#E11D48"),
    "completed": ("#DCFCE7", "#16A34A"),
    "needs_sources": ("#FEF3C7", "#B45309"),
}


class RoadmapGraphLesson(BaseModel):
    id: UUID
    title: str
    status: Literal[
        "locked", "pending", "in_progress", "review_needed", "completed", "needs_sources"
    ]


class RoadmapGraph(BaseModel):
    heading: str
    lessons: list[RoadmapGraphLesson]
    prerequisites: list[LessonPrerequisite]


def _roadmap_dot(graph: RoadmapGraph) -> str:
    lines = [
        "digraph roadmap {",
        '  graph [bgcolor="#F8FAFC", pad=0.18, nodesep=0.23, ranksep=0.4,'
        ' dpi=120, size="32,32", outputorder=edgesfirst, pack=18, packmode="array"];',
        '  node [shape=box, style="rounded,filled", fontname="DejaVu Sans",'
        ' fontsize=13, fontcolor="#0F172A", margin="0.18,0.10"];',
        '  edge [color="#64748B", arrowsize=0.7, penwidth=1.2];',
    ]
    node_names = {}
    for index, lesson in enumerate(graph.lessons):
        node = f"lesson_{index}"
        node_names[lesson.id] = node
        title = " ".join(lesson.title.split())
        title = "".join(char for char in title if char.isprintable()) or "Урок"
        label = "<BR/>".join(
            escape(line) for line in wrap(title, width=30, max_lines=4, placeholder="…")
        )
        status = ROADMAP_STATUS_LABELS[lesson.status].capitalize()
        fill, border = _STATUS_COLORS[lesson.status]
        lines.append(
            f'  {node} [label=<<B>{label}</B><BR/>'
            f'<FONT POINT-SIZE="11">{status}</FONT>>,'
            f' fillcolor="{fill}", color="{border}"];'
        )
    for edge in graph.prerequisites:
        prerequisite = node_names[edge.prerequisite_lesson_id]
        dependent = node_names[edge.lesson_id]
        lines.append(f"  {prerequisite} -> {dependent};")
    lines.append("}")
    return "\n".join(lines)


def render_roadmap_graph(graph: RoadmapGraph) -> tuple[bytes, int, int]:
    png = run(
        ["dot", "-Tpng"],
        input=_roadmap_dot(graph).encode(),
        capture_output=True,
        check=True,
        timeout=5,
    ).stdout
    if len(png) < 24 or png[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR":
        raise ValueError("Graphviz did not render a PNG")
    width, height = unpack_from(">II", png, 16)
    return png, width, height

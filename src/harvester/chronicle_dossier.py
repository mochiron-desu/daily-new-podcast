"""Markdown and PDF research dossier generator for long-format chronicle episodes."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from ..utils import atomic_write_bytes, atomic_write_text, ensure_dir
from .chronicle_engine import CATEGORY_DISPLAY_NAMES, ChronicleTopic
from .dossier_builder import DossierArtifacts, render_dossier_pdf_bytes

_INVESTIGATIVE_LENSES: dict[str, list[str]] = {
    "folklore": [
        "Trace the earliest documented historical records, regional variations, and oral traditions.",
        "Examine the social, religious, or environmental anxieties that shaped the account.",
        "Compare primary eyewitness testimonies or archival records against later folklore embellishments.",
        "Explore rational, psychological, or sociological explanations alongside the enduring mystery.",
    ],
    "cold_cases": [
        "Establish a clear, factual chronology of the last known movements, discovery, and investigation.",
        "Highlight key physical, forensic, and circumstantial details documented in case files.",
        "Outline the leading investigative theories without sensationalizing or inventing unverified claims.",
        "Note what remains unresolved and what developments (e.g., forensic genealogy, witness tips) could break the case.",
    ],
    "historical_mysteries": [
        "Separate primary contemporary documentation from later speculation and myth-making.",
        "Walk through the sequence of documented events, key figures, and anomalous evidence.",
        "Evaluate the strongest competing historical, scientific, or forensic hypotheses.",
        "Reflect on why this incident continues to resist a single consensus explanation.",
    ],
}


def render_chronicle_dossier_markdown(
    topic: ChronicleTopic,
    episode_date: date,
    show_title: str,
) -> str:
    """Render a structured long-form research dossier in Markdown."""
    date_str = episode_date.strftime("%B %d, %Y")
    cat_label = CATEGORY_DISPLAY_NAMES.get(topic.category, topic.category.replace("_", " ").title())
    lenses = _INVESTIGATIVE_LENSES.get(topic.category, _INVESTIGATIVE_LENSES["historical_mysteries"])

    lines: list[str] = [
        f"# {show_title} Case & Research Dossier",
        f"**Date:** {date_str} | **Segment:** {cat_label} | **Topic ID:** `{topic.id}` | **Source:** {topic.source_name}",
        "",
        f"## Subject: {topic.title}",
        "",
        "### Overview",
        topic.summary or f"An in-depth examination of {topic.title}.",
        "",
        "### Investigative & Narrative Angles",
    ]
    for angle in lenses:
        lines.append(f"- {angle}")

    lines.extend(
        [
            "",
            "## Documented Account & Source Material",
            topic.body or topic.summary or "No extended body text provided.",
            "",
            "## Primary References",
        ]
    )
    if topic.source_urls:
        for url in topic.source_urls:
            lines.append(f"- {url}")
    else:
        lines.append(f"- {topic.source_name}")

    lines.append("")
    return "\n".join(lines).strip() + "\n"


def build_chronicle_dossier(
    topic: ChronicleTopic,
    episode_date: date,
    show_title: str,
    dossiers_dir: Path,
) -> DossierArtifacts:
    """Create both Markdown and PDF chronicle dossiers on disk atomically."""
    ensure_dir(dossiers_dir)
    date_str = episode_date.isoformat()
    md_path = dossiers_dir / f"dossier_{date_str}_{topic.id}.md"
    pdf_path = dossiers_dir / f"dossier_{date_str}_{topic.id}.pdf"

    md_text = render_chronicle_dossier_markdown(
        topic=topic,
        episode_date=episode_date,
        show_title=show_title,
    )
    pdf_bytes = render_dossier_pdf_bytes(md_text, title=f"{show_title} - {topic.title}")

    atomic_write_text(md_path, md_text)
    atomic_write_bytes(pdf_path, pdf_bytes)

    return DossierArtifacts(
        episode_date=episode_date,
        markdown_path=md_path,
        pdf_path=pdf_path,
        markdown_text=md_text,
    )

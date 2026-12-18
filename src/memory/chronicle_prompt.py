"""Long-format narrative prompt synthesizer for NotebookLM Deep-Dive Audio Overview."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from ..harvester.chronicle_engine import CATEGORY_DISPLAY_NAMES, ChronicleTopic
from ..utils import atomic_write_text, ensure_dir

_TONE_GUIDANCE: dict[str, str] = {
    "folklore": (
        "Adopt an atmospheric, historically grounded storytelling tone. Explore how local history, "
        "cultural fears, and documented primary accounts intertwine with paranormal lore, without "
        "breaking character or dismissing the subject with cheap jokes."
    ),
    "cold_cases": (
        "Adopt a respectful, investigative, documentary tone. Treat victims, missing persons, and "
        "unidentified decedents with dignity. Focus rigorously on timelines, verified case details, "
        "forensic clues, and competing investigative theories without inventing unverified facts."
    ),
    "historical_mysteries": (
        "Adopt an analytical, immersive historical-mystery tone. Lay out the documented primary "
        "evidence first, walk step-by-step through the anomaly, and critically weigh the leading "
        "competing explanations."
    ),
}

_CATEGORY_STORY_ARCS: dict[str, str] = {
    "folklore": (
        "1. The legend and its earliest known appearance.\n"
        "2. The historical world in which it emerged.\n"
        "3. How the story evolved across communities and generations.\n"
        "4. Different versions, accounts, and cultural interpretations.\n"
        "5. The documented events and unexplained elements behind the legend.\n"
        "6. Why the story continues to survive."
    ),
    "cold_cases": (
        "1. The victim's life and circumstances before the incident.\n"
        "2. The events surrounding the disappearance or crime.\n"
        "3. The verified investigative timeline.\n"
        "4. Physical evidence, witness accounts, and investigative developments.\n"
        "5. Competing leads and theories, including their weaknesses.\n"
        "6. The current status of the case and unanswered questions."
    ),
    "historical_mysteries": (
        "1. The historical setting and established background.\n"
        "2. The original discovery or historical event.\n"
        "3. The surviving records and primary evidence.\n"
        "4. The contradictions, anomalies, and missing information.\n"
        "5. Competing historical explanations.\n"
        "6. What historians can establish and what remains unresolved."
    ),
}

_LENGTH_GUIDANCE: dict[str, str] = {
    "short": "Keep the episode tight and focused, covering only the essential chronology and core tension.",
    "default": "Develop the narrative at a measured pace with clear transitions and room for key evidence.",
    "long": (
        "Give important developments, primary records, and competing interpretations full narrative space. "
        "Sustain depth through concrete detail rather than repeating summaries or padding."
    ),
}


def build_chronicle_prompt(
    *,
    episode_date: date,
    show_title: str,
    topic: ChronicleTopic,
    prompts_dir: Path,
    audio_format: str = "deep-dive",
    audio_length: str = "long",
) -> tuple[str, Path]:
    """Generate and persist NotebookLM long-format deep-dive instructions."""
    ensure_dir(prompts_dir)
    date_label = episode_date.strftime("%B %d, %Y")
    cat_label = CATEGORY_DISPLAY_NAMES.get(topic.category, topic.category.replace("_", " ").title())
    tone_note = _TONE_GUIDANCE.get(topic.category, _TONE_GUIDANCE["historical_mysteries"])
    story_arc = _CATEGORY_STORY_ARCS.get(topic.category, _CATEGORY_STORY_ARCS["historical_mysteries"])
    format_label = audio_format.strip().lower() or "deep-dive"
    length_key = audio_length.strip().lower() or "long"
    length_note = _LENGTH_GUIDANCE.get(length_key, _LENGTH_GUIDANCE["long"])
    prompt_file = prompts_dir / f"prompt_{episode_date.isoformat()}_{topic.id}.txt"

    lines: list[str] = [
        f"You are the two co-hosts of the investigative and historical storytelling podcast '{show_title}' for {date_label}.",
        f"Show Title: '{show_title}'",
        f"Tonight's Segment: {cat_label}",
        f"Episode Subject: '{topic.title}'",
        f"Primary Source: {topic.source_name}",
        "",
        "SHOW IDENTITY & OPENING:",
        f"• The podcast is called '{show_title}'. Host 1 MUST open by welcoming listeners specifically to '{show_title}' (e.g. 'Welcome to {show_title}').",
        "• Immediately introduce tonight's subject with a vivid, grounded narrative hook drawn from the dossier.",
        "• Never refer to the program generically as 'this podcast', 'the deep dive', or an AI overview.",
        "",
        "HOST ROLES & CONVERSATIONAL DYNAMIC:",
        "• Host 1 (Narrative Lead): Guides the chronology, grounds the listener in historical setting, and introduces primary records and witness accounts.",
        "• Host 2 (Analytical Questioner): Probes timelines, surfaces contradictions across conflicting accounts, and stress-tests competing explanations.",
        "• Speak like a carefully researched radio documentary in conversation, not two people reading a report aloud.",
        "",
        "RESEARCH INTEGRITY & UNCERTAINTY:",
        f"• {tone_note}",
        "• Explicitly distinguish between established fact, allegation, folklore/oral tradition, and speculation.",
        "• When sources conflict or evidence is insufficient, say so directly rather than smoothing over gaps.",
        "• Stick strictly to documented facts, dates, locations, and theories in the dossier. Never fabricate quotes, witnesses, or forensic details.",
        "",
        "EPISODE-SPECIFIC STORYTELLING STRUCTURE:",
        story_arc,
        "",
        "CLOSING:",
        f"• Close with a thoughtful reflection on what is established, what remains disputed, and sign off cleanly from '{show_title}'.",
        "• Leave the listener with one meaningful unresolved question where appropriate. Do not manufacture a mysterious ending or invent teasers for future episodes.",
        "",
        "PACING AND LENGTH:",
        f"Requested format: {format_label} | Requested length preference: {length_key}",
        length_note,
        "Prioritize narrative continuity and concrete detail over repetitive summaries or artificial banter.",
        "",
        "FINAL REQUIREMENTS:",
        f"- Always identify the show as '{show_title}'.",
        "- Do not repeat the opening hook verbatim in the conclusion.",
        "- Never sacrifice factual accuracy for suspense.",
    ]

    prompt_text = "\n".join(lines).strip() + "\n"
    atomic_write_text(prompt_file, prompt_text)
    return prompt_text, prompt_file

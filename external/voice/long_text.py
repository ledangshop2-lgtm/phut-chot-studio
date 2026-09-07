"""Long-form text loading and sentence-aware chunking helpers."""
from __future__ import annotations

import html
import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree

MAX_CHARS_PER_CHUNK = 3000
MIN_GAP_SECONDS = 0.70
MAX_GAP_SECONDS = 1.15

_CLOSING_PUNCTUATION = '"\'”’»)]}'
_SENTENCE_END = re.compile(
    rf"[.!?…]+[{re.escape(_CLOSING_PUNCTUATION)}]*(?=\s|$)"
)
_SUBTITLE_TIME = re.compile(
    r"^\s*(?:\d{1,2}:)?\d{1,2}:\d{2}[,.]\d{3}\s*-->\s*"
    r"(?:\d{1,2}:)?\d{1,2}:\d{2}[,.]\d{3}"
)
_HTML_TAG = re.compile(r"<[^>]+>")


def _clean_text(text: str) -> str:
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[\t\f\v ]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def split_sentences(text: str) -> list[str]:
    """Split text at sentence punctuation or paragraph boundaries.

    Punctuation stays attached to its sentence. A paragraph without terminal
    punctuation is kept as one sentence-like unit so chunk boundaries remain
    natural for narration.
    """
    text = _clean_text(text)
    if not text:
        return []

    units: list[str] = []
    # Paragraphs are always safe narration boundaries, including when the
    # author omitted terminal punctuation.
    for paragraph in re.split(r"\n{2,}", text):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        start = 0
        for match in _SENTENCE_END.finditer(paragraph):
            end = match.end()
            unit = paragraph[start:end].strip()
            if unit:
                units.append(unit)
            start = end
        tail = paragraph[start:].strip()
        if tail:
            units.append(tail)
    return units


def _split_oversized_unit(text: str, max_chars: int) -> list[str]:
    """Split a sentence longer than the hard limit at clauses, then words."""
    remaining = text.strip()
    pieces: list[str] = []
    while len(remaining) > max_chars:
        window = remaining[: max_chars + 1]
        candidates = [
            window.rfind(mark, 0, max_chars + 1)
            for mark in ("; ", ": ", ", ", " — ", " – ", " - ", "\n", " ")
        ]
        cut = max(candidates)
        if cut < max_chars // 2:
            cut = max_chars
        elif window[cut:cut + 2] in {"; ", ": ", ", "}:
            cut += 1
        piece = remaining[:cut].strip()
        if not piece:
            piece = remaining[:max_chars]
            cut = max_chars
        pieces.append(piece)
        remaining = remaining[cut:].strip()
    if remaining:
        pieces.append(remaining)
    return pieces


def split_text_for_tts(text: str, max_chars: int = MAX_CHARS_PER_CHUNK) -> list[dict]:
    """Pack complete sentences into chunks no longer than ``max_chars``.

    Returns dictionaries so the UI and engine can show exact character and
    sentence ranges without independently reimplementing the split rules.
    """
    if max_chars < 100:
        raise ValueError("max_chars phải từ 100 trở lên")

    raw_sentences = split_sentences(text)
    if not raw_sentences:
        return []

    expanded: list[tuple[str, int]] = []
    for sentence_no, sentence in enumerate(raw_sentences, 1):
        for piece in _split_oversized_unit(sentence, max_chars):
            expanded.append((piece, sentence_no))

    chunks: list[dict] = []
    current: list[str] = []
    current_len = 0
    start_sentence = expanded[0][1]
    end_sentence = start_sentence

    def flush() -> None:
        nonlocal current, current_len, start_sentence, end_sentence
        if not current:
            return
        chunk_text = " ".join(current).strip()
        chunks.append({
            "text": chunk_text,
            "chars": len(chunk_text),
            "sentence_start": start_sentence,
            "sentence_end": end_sentence,
        })
        current = []
        current_len = 0

    for piece, sentence_no in expanded:
        added_len = len(piece) + (1 if current else 0)
        if current and current_len + added_len > max_chars:
            flush()
            start_sentence = sentence_no
        if not current:
            start_sentence = sentence_no
        current.append(piece)
        current_len += len(piece) + (1 if len(current) > 1 else 0)
        end_sentence = sentence_no
    flush()
    return chunks


def _read_plain_text(path: Path) -> str:
    data = path.read_bytes()
    for encoding in ("utf-8-sig", "utf-16", "cp1258", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError("Không nhận diện được bảng mã của file văn bản")


def _read_docx(path: Path) -> str:
    with zipfile.ZipFile(path) as archive:
        xml = archive.read("word/document.xml")
    root = ElementTree.fromstring(xml)
    namespace = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    paragraphs: list[str] = []
    for paragraph in root.iter(namespace + "p"):
        parts: list[str] = []
        for node in paragraph.iter():
            if node.tag == namespace + "t" and node.text:
                parts.append(node.text)
            elif node.tag == namespace + "tab":
                parts.append("\t")
            elif node.tag in {namespace + "br", namespace + "cr"}:
                parts.append("\n")
        value = "".join(parts).strip()
        if value:
            paragraphs.append(value)
    return "\n\n".join(paragraphs)


def _read_subtitle(path: Path) -> str:
    raw = _read_plain_text(path)
    spoken: list[str] = []
    for line in raw.splitlines():
        value = line.strip()
        if not value or value.upper() == "WEBVTT" or value.isdigit():
            continue
        if value.startswith(("NOTE ", "STYLE", "REGION")) or _SUBTITLE_TIME.match(value):
            continue
        value = html.unescape(_HTML_TAG.sub("", value)).strip()
        if value:
            spoken.append(value)
    return " ".join(spoken)


def read_text_file(filename: str) -> str:
    """Load narration text from TXT/Markdown/subtitle/DOCX files."""
    path = Path(filename)
    if not path.is_file():
        raise FileNotFoundError(path)
    suffix = path.suffix.lower()
    if suffix == ".docx":
        text = _read_docx(path)
    elif suffix in {".srt", ".vtt"}:
        text = _read_subtitle(path)
    elif suffix in {".txt", ".md"}:
        text = _read_plain_text(path)
    else:
        raise ValueError("Chỉ hỗ trợ TXT, MD, SRT, VTT và DOCX")
    text = _clean_text(text)
    if not text:
        raise ValueError("File không có văn bản để đọc")
    return text

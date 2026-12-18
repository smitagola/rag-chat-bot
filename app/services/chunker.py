import re
from dataclasses import dataclass


@dataclass
class DocumentChunk:
    section_path: str
    content: str
    chunk_index: int


_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*$")


def _split_paragraphs_with_overlap(
    text: str, chunk_size: int, overlap: int
) -> list[str]:
    """Split text along paragraph/sentence boundaries preserving overlap."""
    text = text.strip()
    if not text:
        return []
    if len(text) <= chunk_size:
        return [text]

    paragraphs = [p.strip() for p in re.split(r"\n{2,}", text) if p.strip()]
    units: list[str] = []
    for para in paragraphs:
        if len(para) <= chunk_size:
            units.append(para)
        else:
            # Break long paragraph on sentences or lines
            parts = re.split(r"(?<=[.!?])\s+|\n", para)
            buf = ""
            for part in parts:
                part = part.strip()
                if not part:
                    continue
                if len(buf) + len(part) + 1 <= chunk_size:
                    buf = f"{buf} {part}".strip()
                else:
                    if buf:
                        units.append(buf)
                    if len(part) <= chunk_size:
                        buf = part
                    else:
                        # Hard wrap very long unbroken text
                        for i in range(0, len(part), max(1, chunk_size - overlap)):
                            units.append(part[i : i + chunk_size])
                        buf = ""
            if buf:
                units.append(buf)

    chunks: list[str] = []
    current = ""
    for unit in units:
        if not current:
            current = unit
        elif len(current) + len(unit) + 2 <= chunk_size:
            current = f"{current}\n\n{unit}"
        else:
            chunks.append(current)
            tail = current[-overlap:].strip() if overlap > 0 else ""
            # Start overlap cleanly at word boundary if possible
            if tail and " " in tail:
                tail = tail.split(" ", 1)[-1]
            current = f"{tail}\n\n{unit}".strip() if tail else unit
            if len(current) > chunk_size * 1.35:
                current = unit
    if current:
        chunks.append(current)
    return chunks


def chunk_text(
    text: str,
    source_name: str,
    chunk_size: int = 850,
    chunk_overlap: int = 120,
) -> list[DocumentChunk]:
    """Structure-aware chunker that preserves Markdown heading breadcrumbs."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        return []

    lines = normalized.split("\n")
    sections: list[tuple[str, str]] = []
    heading_stack: list[tuple[int, str]] = []
    buffer: list[str] = []
    has_headings = False

    def flush_buffer() -> None:
        body = "\n".join(buffer).strip()
        buffer.clear()
        if not body:
            return
        breadcrumb = " > ".join(title for _, title in heading_stack) or source_name
        sections.append((breadcrumb, body))

    for line in lines:
        m = _HEADING_RE.match(line)
        if m:
            has_headings = True
            flush_buffer()
            level = len(m.group(1))
            title = m.group(2).strip().rstrip(":")
            while heading_stack and heading_stack[-1][0] >= level:
                heading_stack.pop()
            heading_stack.append((level, title))
        else:
            buffer.append(line)

    flush_buffer()

    if not has_headings or not sections:
        sections = [(source_name, normalized)]

    # Merge tiny intro-only chunks with the following section if very short
    merged_sections: list[tuple[str, str]] = []
    for path, body in sections:
        if merged_sections and len(merged_sections[-1][1]) < 120 and len(body) < chunk_size // 2:
            prev_path, prev_body = merged_sections[-1]
            merged_sections[-1] = (path, f"{prev_path}\n{prev_body}\n\n{body}")
        else:
            merged_sections.append((path, body))

    results: list[DocumentChunk] = []
    idx = 0
    for section_path, body in merged_sections:
        header_prefix = f"[{section_path}]\n" if section_path and section_path != source_name else ""
        budget = max(200, chunk_size - len(header_prefix))
        pieces = _split_paragraphs_with_overlap(body, budget, chunk_overlap)
        for piece in pieces:
            full_text = f"{header_prefix}{piece}".strip()
            results.append(
                DocumentChunk(
                    section_path=section_path,
                    content=full_text,
                    chunk_index=idx,
                )
            )
            idx += 1

    return results

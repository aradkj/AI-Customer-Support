"""Deterministic, structure-aware document chunking."""

import hashlib
import re
from dataclasses import dataclass

from app.core.types import BlockType
from app.infrastructure.parsers import ExtractedDocument

CHUNKING_STRATEGY = "structure_aware"
CHUNKING_VERSION = "1.0.0"

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?؟。])\s+")


@dataclass(frozen=True)
class ChunkDraft:
    """Immutable chunk output ready for embedding and persistence."""

    sequence: int
    content: str
    content_checksum: str
    heading_path: tuple[str, ...]
    page_number: int | None
    char_count: int
    token_estimate: int
    strategy: str
    strategy_version: str
    metadata: dict[str, object]


def _estimate_tokens(text: str) -> int:
    # Conservative multilingual approximation (~4 chars/token).
    return max(1, (len(text) + 3) // 4)


def _checksum(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _split_oversized_text(text: str, max_chars: int, overlap_chars: int) -> list[str]:
    """Split a long block along sentence boundaries first, falling back to hard slices."""
    if len(text) <= max_chars:
        return [text]

    sentences = _SENTENCE_SPLIT_RE.split(text)
    parts: list[str] = []
    current = ""

    for sentence in sentences:
        s = sentence.strip()
        if not s:
            continue
        if len(s) > max_chars:
            if current:
                parts.append(current)
                current = ""
            step = max(1, max_chars - overlap_chars)
            for start in range(0, len(s), step):
                piece = s[start : start + max_chars].strip()
                if piece:
                    parts.append(piece)
                if start + max_chars >= len(s):
                    break
            continue
        candidate = f"{current} {s}".strip() if current else s
        if len(candidate) <= max_chars:
            current = candidate
        else:
            if current:
                parts.append(current)
            if overlap_chars > 0 and current:
                tail = current[-overlap_chars:].strip()
                combined = f"{tail} {s}".strip()
                current = combined if len(combined) <= max_chars else s
            else:
                current = s
    if current:
        parts.append(current)
    return parts


def chunk_document(
    extracted: ExtractedDocument,
    *,
    max_chars: int = 1200,
    overlap_chars: int = 150,
    max_chunks: int = 5000,
) -> list[ChunkDraft]:
    """Split an ExtractedDocument into deterministic, structure-aware ChunkDrafts.

    Preserves section boundaries, heading paths, page numbers, lists, and tables.
    Never emits empty chunks or mixes unrelated sections.
    """
    if max_chars < 50:
        raise ValueError("max_chars must be >= 50")
    safe_overlap = min(max(0, overlap_chars), max_chars // 2)

    chunks: list[ChunkDraft] = []

    for section in extracted.sections:
        buffer: list[str] = []
        buffer_len = 0
        block_types: list[str] = []

        def flush_buffer(
            *,
            buf: list[str] = buffer,
            types: list[str] = block_types,
            heading_path: tuple[str, ...] = section.heading_path,
            page_number: int | None = section.page_number,
        ) -> None:
            nonlocal buffer_len
            if not buf:
                return
            content = "\n\n".join(buf).strip()
            buf.clear()
            buffer_len = 0
            types_snapshot = sorted(set(types))
            types.clear()
            if not content:
                return
            if len(chunks) >= max_chunks:
                raise ValueError(f"Document exceeds maximum chunk limit ({max_chunks}).")
            chunks.append(
                ChunkDraft(
                    sequence=len(chunks),
                    content=content,
                    content_checksum=_checksum(content),
                    heading_path=heading_path,
                    page_number=page_number,
                    char_count=len(content),
                    token_estimate=_estimate_tokens(content),
                    strategy=CHUNKING_STRATEGY,
                    strategy_version=CHUNKING_VERSION,
                    metadata={
                        "heading_path": list(heading_path),
                        "block_types": types_snapshot,
                    },
                )
            )

        for block in section.blocks:
            text = block.text.strip()
            if not text:
                continue

            # Keep tables isolated where possible to preserve tabular context.
            if block.block_type == BlockType.TABLE:
                flush_buffer()
                for part in _split_oversized_text(text, max_chars, safe_overlap):
                    buffer.append(part)
                    block_types.append(block.block_type.value)
                    flush_buffer()
                continue

            pieces = _split_oversized_text(text, max_chars, safe_overlap)
            for piece in pieces:
                projected = buffer_len + (2 if buffer else 0) + len(piece)
                if buffer and projected > max_chars:
                    prev_tail = buffer[-1][-safe_overlap:].strip() if safe_overlap > 0 else ""
                    flush_buffer()
                    if prev_tail and len(prev_tail) + 2 + len(piece) <= max_chars:
                        buffer.append(prev_tail)
                        buffer_len = len(prev_tail)
                buffer.append(piece)
                buffer_len += (2 if len(buffer) > 1 else 0) + len(piece)
                block_types.append(block.block_type.value)

        flush_buffer()

    return chunks

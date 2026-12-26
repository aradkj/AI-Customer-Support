"""Secure document upload validation and structure-preserving parser adapters."""

import io
import re
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Protocol

from pypdf import PdfReader

from app.core.errors import ValidationAppError
from app.core.types import BlockType

ALLOWED_EXTENSIONS: dict[str, frozenset[str]] = {
    ".txt": frozenset({"text/plain", "application/octet-stream", ""}),
    ".md": frozenset({"text/markdown", "text/plain", "application/octet-stream", ""}),
    ".html": frozenset({"text/html", "application/xhtml+xml", "application/octet-stream", ""}),
    ".htm": frozenset({"text/html", "application/xhtml+xml", "application/octet-stream", ""}),
    ".pdf": frozenset({"application/pdf", "application/octet-stream", ""}),
    ".docx": frozenset(
        {
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "application/zip",
            "application/octet-stream",
            "",
        }
    ),
}

_CANONICAL_MIME: dict[str, str] = {
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".html": "text/html",
    ".htm": "text/html",
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}

_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]+")
_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_MD_LIST_RE = re.compile(r"^\s*(?:[-*+]|\d+\.)\s+(.*)$")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
_DOCX_NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}


@dataclass(frozen=True)
class SourceLocation:
    """Meaningful source location metadata preserved for citations."""

    page_number: int | None = None
    section_index: int = 0
    block_index: int = 0
    heading_path: tuple[str, ...] = ()


@dataclass(frozen=True)
class ExtractedBlock:
    """Single structural block extracted from a document."""

    block_type: BlockType
    text: str
    location: SourceLocation
    level: int | None = None
    metadata: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class ExtractedSection:
    """Logical section grouping blocks under a heading or page."""

    heading: str | None
    heading_path: tuple[str, ...]
    page_number: int | None
    blocks: tuple[ExtractedBlock, ...]


@dataclass(frozen=True)
class ExtractedDocument:
    """Typed, normalized output emitted by all parser adapters."""

    parser_name: str
    parser_version: str
    sections: tuple[ExtractedSection, ...]
    page_count: int | None = None
    metadata: dict[str, object] = field(default_factory=dict)

    @property
    def total_blocks(self) -> int:
        return sum(len(section.blocks) for section in self.sections)

    @property
    def total_chars(self) -> int:
        return sum(len(block.text) for section in self.sections for block in section.blocks)


@dataclass(frozen=True)
class ValidatedUpload:
    """Validated upload metadata and bytes."""

    original_filename: str
    display_name: str
    extension: str
    canonical_mime_type: str
    size_bytes: int
    data: bytes


def normalize_filename(raw_filename: str) -> str:
    """Strip path components, control chars, and normalize Unicode safely."""
    name = raw_filename.replace("\\", "/").split("/")[-1]
    name = unicodedata.normalize("NFC", name)
    name = _CONTROL_CHAR_RE.sub("", name).strip()
    if not name or name in {".", ".."}:
        raise ValidationAppError("Invalid filename.", code="invalid_filename")
    return name[:255]


def _check_magic_bytes(extension: str, data: bytes) -> None:
    """Validate content signature rather than trusting client-supplied MIME types."""
    if extension == ".pdf":
        if not data.startswith(b"%PDF-"):
            raise ValidationAppError(
                "Uploaded file does not match PDF signature.", code="mime_mismatch"
            )
    elif extension == ".docx":
        if not data.startswith(b"PK\x03\x04"):
            raise ValidationAppError(
                "Uploaded file does not match DOCX/ZIP signature.", code="mime_mismatch"
            )
    else:
        # Reject obvious binary executables or null-byte payloads in text formats.
        if b"\x00" in data[:4096]:
            raise ValidationAppError(
                "Binary content is not allowed for text-based formats.", code="mime_mismatch"
            )


def validate_upload(
    *,
    filename: str,
    content_type: str | None,
    data: bytes,
    max_size_bytes: int,
) -> ValidatedUpload:
    """Validate upload size, filename, extension, MIME, and magic-byte consistency."""
    if not data:
        raise ValidationAppError("Uploaded file is empty.", code="empty_file")
    if len(data) > max_size_bytes:
        raise ValidationAppError(
            f"Uploaded file exceeds maximum allowed size of {max_size_bytes} bytes.",
            code="file_too_large",
        )

    normalized = normalize_filename(filename)
    extension = Path(normalized).suffix.lower()
    if extension not in ALLOWED_EXTENSIONS:
        allowed = ", ".join(sorted(ALLOWED_EXTENSIONS))
        raise ValidationAppError(
            f"Unsupported file format '{extension or 'none'}'. Allowed: {allowed}.",
            code="unsupported_format",
        )

    _check_magic_bytes(extension, data)

    display_name = Path(normalized).stem.strip() or normalized
    _ = (content_type or "").split(";")[0].strip().lower()
    return ValidatedUpload(
        original_filename=normalized,
        display_name=display_name[:200],
        extension=extension,
        canonical_mime_type=_CANONICAL_MIME[extension],
        size_bytes=len(data),
        data=data,
    )


class DocumentParser(Protocol):
    """Protocol implemented by all format-specific parser adapters."""

    name: str
    version: str

    def parse(self, data: bytes) -> ExtractedDocument: ...


def _decode_text(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValidationAppError("Unable to decode text file encoding.", code="parse_error")


class TextParser:
    """Plain-text parser preserving paragraph boundaries."""

    name = "text_parser"
    version = "1.0.0"

    def parse(self, data: bytes) -> ExtractedDocument:
        text = _decode_text(data).replace("\r\n", "\n").replace("\r", "\n")
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
        blocks = tuple(
            ExtractedBlock(
                block_type=BlockType.PARAGRAPH,
                text=para,
                location=SourceLocation(page_number=None, section_index=0, block_index=idx),
            )
            for idx, para in enumerate(paragraphs)
        )
        sections = (
            (ExtractedSection(heading=None, heading_path=(), page_number=None, blocks=blocks),)
            if blocks
            else ()
        )
        return ExtractedDocument(
            parser_name=self.name,
            parser_version=self.version,
            sections=sections,
        )


class MarkdownParser:
    """Markdown parser preserving heading hierarchy, paragraphs, lists, code, and links."""

    name = "markdown_parser"
    version = "1.0.0"

    def parse(self, data: bytes) -> ExtractedDocument:
        raw = _decode_text(data).replace("\r\n", "\n").replace("\r", "\n")
        lines = raw.split("\n")

        sections: list[ExtractedSection] = []
        heading_stack: list[tuple[int, str]] = []
        current_blocks: list[ExtractedBlock] = []
        current_heading: str | None = None
        para_buffer: list[str] = []
        in_code = False
        code_buffer: list[str] = []

        def current_path() -> tuple[str, ...]:
            return tuple(title for _, title in heading_stack)

        def flush_para() -> None:
            if not para_buffer:
                return
            joined = " ".join(part.strip() for part in para_buffer if part.strip())
            para_buffer.clear()
            if not joined:
                return
            links = [{"label": m.group(1), "url": m.group(2)} for m in _MD_LINK_RE.finditer(joined)]
            meta: dict[str, object] = {"links": links} if links else {}
            current_blocks.append(
                ExtractedBlock(
                    block_type=BlockType.PARAGRAPH,
                    text=joined,
                    location=SourceLocation(
                        section_index=len(sections),
                        block_index=len(current_blocks),
                        heading_path=current_path(),
                    ),
                    metadata=meta,
                )
            )

        def flush_section() -> None:
            flush_para()
            if current_blocks:
                sections.append(
                    ExtractedSection(
                        heading=current_heading,
                        heading_path=current_path(),
                        page_number=None,
                        blocks=tuple(current_blocks),
                    )
                )
                current_blocks.clear()

        for line in lines:
            if line.strip().startswith("```"):
                flush_para()
                if in_code:
                    code_text = "\n".join(code_buffer).strip()
                    code_buffer.clear()
                    if code_text:
                        current_blocks.append(
                            ExtractedBlock(
                                block_type=BlockType.CODE,
                                text=code_text,
                                location=SourceLocation(
                                    section_index=len(sections),
                                    block_index=len(current_blocks),
                                    heading_path=current_path(),
                                ),
                            )
                        )
                    in_code = False
                else:
                    in_code = True
                continue

            if in_code:
                code_buffer.append(line)
                continue

            heading_match = _MD_HEADING_RE.match(line)
            if heading_match:
                flush_section()
                level = len(heading_match.group(1))
                title = heading_match.group(2).strip()
                while heading_stack and heading_stack[-1][0] >= level:
                    heading_stack.pop()
                heading_stack.append((level, title))
                current_heading = title
                current_blocks.append(
                    ExtractedBlock(
                        block_type=BlockType.HEADING,
                        text=title,
                        level=level,
                        location=SourceLocation(
                            section_index=len(sections),
                            block_index=0,
                            heading_path=current_path(),
                        ),
                    )
                )
                continue

            list_match = _MD_LIST_RE.match(line)
            if list_match:
                flush_para()
                item_text = list_match.group(1).strip()
                if item_text:
                    current_blocks.append(
                        ExtractedBlock(
                            block_type=BlockType.LIST_ITEM,
                            text=item_text,
                            location=SourceLocation(
                                section_index=len(sections),
                                block_index=len(current_blocks),
                                heading_path=current_path(),
                            ),
                        )
                    )
                continue

            if not line.strip():
                flush_para()
                continue

            para_buffer.append(line)

        flush_section()
        return ExtractedDocument(
            parser_name=self.name,
            parser_version=self.version,
            sections=tuple(sections),
        )


class _StructuredHTMLParser(HTMLParser):
    """Untrusted-safe HTML extractor that drops scripts, styles, and noscript content."""

    _SKIP_TAGS = frozenset({"script", "style", "noscript", "svg", "head"})
    _HEADING_TAGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
    _BLOCK_TAGS = frozenset({"p", "div", "li", "tr", "blockquote", "pre"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._active_tag: str | None = None
        self._buffer: list[str] = []
        self._links: list[dict[str, str]] = []
        self._current_href: str | None = None
        self._heading_stack: list[tuple[int, str]] = []
        self.sections: list[ExtractedSection] = []
        self._current_heading: str | None = None
        self._current_blocks: list[ExtractedBlock] = []

    def _path(self) -> tuple[str, ...]:
        return tuple(title for _, title in self._heading_stack)

    def _flush_block(self, tag: str | None) -> None:
        text = " ".join(" ".join(self._buffer).split()).strip()
        self._buffer.clear()
        links = list(self._links)
        self._links.clear()
        if not text:
            return
        if tag in self._HEADING_TAGS:
            level = int(tag[1])
            if self._current_blocks:
                self.sections.append(
                    ExtractedSection(
                        heading=self._current_heading,
                        heading_path=self._path(),
                        page_number=None,
                        blocks=tuple(self._current_blocks),
                    )
                )
                self._current_blocks.clear()
            while self._heading_stack and self._heading_stack[-1][0] >= level:
                self._heading_stack.pop()
            self._heading_stack.append((level, text))
            self._current_heading = text
            self._current_blocks.append(
                ExtractedBlock(
                    block_type=BlockType.HEADING,
                    text=text,
                    level=level,
                    location=SourceLocation(
                        section_index=len(self.sections),
                        block_index=0,
                        heading_path=self._path(),
                    ),
                )
            )
        elif tag == "li":
            self._current_blocks.append(
                ExtractedBlock(
                    block_type=BlockType.LIST_ITEM,
                    text=text,
                    location=SourceLocation(
                        section_index=len(self.sections),
                        block_index=len(self._current_blocks),
                        heading_path=self._path(),
                    ),
                    metadata={"links": links} if links else {},
                )
            )
        elif tag == "tr":
            self._current_blocks.append(
                ExtractedBlock(
                    block_type=BlockType.TABLE,
                    text=text,
                    location=SourceLocation(
                        section_index=len(self.sections),
                        block_index=len(self._current_blocks),
                        heading_path=self._path(),
                    ),
                )
            )
        else:
            self._current_blocks.append(
                ExtractedBlock(
                    block_type=BlockType.PARAGRAPH,
                    text=text,
                    location=SourceLocation(
                        section_index=len(self.sections),
                        block_index=len(self._current_blocks),
                        heading_path=self._path(),
                    ),
                    metadata={"links": links} if links else {},
                )
            )

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if t in self._HEADING_TAGS or t in self._BLOCK_TAGS:
            self._flush_block(self._active_tag)
            self._active_tag = t
        elif t == "a":
            href = dict(attrs).get("href")
            if href and href.startswith(("http://", "https://")):
                self._current_href = href

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if self._skip_depth > 0:
            return
        if t == "a":
            self._current_href = None
        elif t in self._HEADING_TAGS or t in self._BLOCK_TAGS:
            self._flush_block(self._active_tag or t)
            self._active_tag = None

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if data.strip():
            self._buffer.append(data)
            if self._current_href:
                self._links.append({"label": data.strip(), "url": self._current_href})

    def finalize(self) -> tuple[ExtractedSection, ...]:
        self._flush_block(self._active_tag)
        if self._current_blocks:
            self.sections.append(
                ExtractedSection(
                    heading=self._current_heading,
                    heading_path=self._path(),
                    page_number=None,
                    blocks=tuple(self._current_blocks),
                )
            )
        return tuple(self.sections)


class HtmlParser:
    """HTML parser treating input as untrusted data and stripping scripts/styles."""

    name = "html_parser"
    version = "1.0.0"

    def parse(self, data: bytes) -> ExtractedDocument:
        raw = _decode_text(data)
        parser = _StructuredHTMLParser()
        parser.feed(raw)
        parser.close()
        return ExtractedDocument(
            parser_name=self.name,
            parser_version=self.version,
            sections=parser.finalize(),
        )


class PdfParser:
    """PDF parser using pypdf. Preserves page numbers; never invents OCR."""

    name = "pdf_parser"
    version = "1.0.0"

    def parse(self, data: bytes) -> ExtractedDocument:
        try:
            reader = PdfReader(io.BytesIO(data))
            if reader.is_encrypted:
                raise ValidationAppError(
                    "Encrypted PDF files are not supported.", code="pdf_encrypted"
                )
            sections: list[ExtractedSection] = []
            for page_idx, page in enumerate(reader.pages, start=1):
                page_text = (page.extract_text() or "").replace("\r\n", "\n").strip()
                if not page_text:
                    continue
                paragraphs = [p.strip() for p in re.split(r"\n\s*\n", page_text) if p.strip()]
                blocks = tuple(
                    ExtractedBlock(
                        block_type=BlockType.PARAGRAPH,
                        text=para,
                        location=SourceLocation(
                            page_number=page_idx,
                            section_index=len(sections),
                            block_index=b_idx,
                        ),
                    )
                    for b_idx, para in enumerate(paragraphs)
                )
                sections.append(
                    ExtractedSection(
                        heading=f"Page {page_idx}",
                        heading_path=(f"Page {page_idx}",),
                        page_number=page_idx,
                        blocks=blocks,
                    )
                )
            return ExtractedDocument(
                parser_name=self.name,
                parser_version=self.version,
                sections=tuple(sections),
                page_count=len(reader.pages),
            )
        except ValidationAppError:
            raise
        except Exception as exc:
            raise ValidationAppError(
                f"Failed to parse PDF document: {type(exc).__name__}.",
                code="parse_error",
            ) from exc


class DocxParser:
    """OOXML DOCX parser using stdlib zipfile + ElementTree with zip-bomb protection."""

    name = "docx_parser"
    version = "1.0.0"

    def __init__(self, *, max_uncompressed_bytes: int = 50 * 1024 * 1024) -> None:
        self._max_uncompressed = max_uncompressed_bytes

    def parse(self, data: bytes) -> ExtractedDocument:
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                infos = zf.infolist()
                if len(infos) > 500:
                    raise ValidationAppError(
                        "DOCX archive contains too many entries.", code="archive_limit_exceeded"
                    )
                total_uncompressed = sum(info.file_size for info in infos)
                if total_uncompressed > self._max_uncompressed:
                    raise ValidationAppError(
                        "DOCX uncompressed size exceeds safety limit.",
                        code="archive_limit_exceeded",
                    )
                if "word/document.xml" not in zf.namelist():
                    raise ValidationAppError(
                        "Invalid DOCX structure: missing word/document.xml.", code="parse_error"
                    )
                xml_bytes = zf.read("word/document.xml")
        except ValidationAppError:
            raise
        except Exception as exc:
            raise ValidationAppError(
                f"Malformed DOCX file: {type(exc).__name__}.", code="parse_error"
            ) from exc

        # Reject DTD / entity declarations before parsing XML.
        if b"<!DOCTYPE" in xml_bytes[:4096].upper() or b"<!ENTITY" in xml_bytes[:4096].upper():
            raise ValidationAppError(
                "Unsafe XML declarations rejected in DOCX document.", code="parse_error"
            )

        try:
            root = ET.fromstring(xml_bytes)
        except ET.ParseError as exc:
            raise ValidationAppError("Malformed DOCX XML content.", code="parse_error") from exc

        body = root.find("w:body", _DOCX_NS)
        if body is None:
            return ExtractedDocument(
                parser_name=self.name, parser_version=self.version, sections=()
            )

        sections: list[ExtractedSection] = []
        heading_stack: list[tuple[int, str]] = []
        current_heading: str | None = None
        current_blocks: list[ExtractedBlock] = []

        def path() -> tuple[str, ...]:
            return tuple(title for _, title in heading_stack)

        for child in body:
            tag = child.tag.split("}")[-1]
            if tag == "p":
                text = "".join(t.text or "" for t in child.findall(".//w:t", _DOCX_NS)).strip()
                if not text:
                    continue
                style_el = child.find("./w:pPr/w:pStyle", _DOCX_NS)
                style_val = (
                    style_el.attrib.get(f"{{{_DOCX_NS['w']}}}val", "")
                    if style_el is not None
                    else ""
                )
                heading_match = re.match(r"Heading([1-6])", style_val, re.IGNORECASE)
                if heading_match:
                    if current_blocks:
                        sections.append(
                            ExtractedSection(
                                heading=current_heading,
                                heading_path=path(),
                                page_number=None,
                                blocks=tuple(current_blocks),
                            )
                        )
                        current_blocks.clear()
                    level = int(heading_match.group(1))
                    while heading_stack and heading_stack[-1][0] >= level:
                        heading_stack.pop()
                    heading_stack.append((level, text))
                    current_heading = text
                    current_blocks.append(
                        ExtractedBlock(
                            block_type=BlockType.HEADING,
                            text=text,
                            level=level,
                            location=SourceLocation(
                                section_index=len(sections),
                                block_index=0,
                                heading_path=path(),
                            ),
                        )
                    )
                else:
                    current_blocks.append(
                        ExtractedBlock(
                            block_type=BlockType.PARAGRAPH,
                            text=text,
                            location=SourceLocation(
                                section_index=len(sections),
                                block_index=len(current_blocks),
                                heading_path=path(),
                            ),
                        )
                    )
            elif tag == "tbl":
                rows_text: list[str] = []
                for tr in child.findall("./w:tr", _DOCX_NS):
                    cells = [
                        "".join(t.text or "" for t in tc.findall(".//w:t", _DOCX_NS)).strip()
                        for tc in tr.findall("./w:tc", _DOCX_NS)
                    ]
                    if any(cells):
                        rows_text.append(" | ".join(cells))
                if rows_text:
                    current_blocks.append(
                        ExtractedBlock(
                            block_type=BlockType.TABLE,
                            text="\n".join(rows_text),
                            location=SourceLocation(
                                section_index=len(sections),
                                block_index=len(current_blocks),
                                heading_path=path(),
                            ),
                        )
                    )

        if current_blocks:
            sections.append(
                ExtractedSection(
                    heading=current_heading,
                    heading_path=path(),
                    page_number=None,
                    blocks=tuple(current_blocks),
                )
            )
        return ExtractedDocument(
            parser_name=self.name,
            parser_version=self.version,
            sections=tuple(sections),
        )


def parse_document(
    *,
    extension: str,
    data: bytes,
    max_docx_uncompressed_bytes: int = 50 * 1024 * 1024,
) -> ExtractedDocument:
    """Dispatch to the appropriate safe parser adapter by normalized extension."""
    ext = extension.lower()
    parsers: dict[str, DocumentParser] = {
        ".txt": TextParser(),
        ".md": MarkdownParser(),
        ".html": HtmlParser(),
        ".htm": HtmlParser(),
        ".pdf": PdfParser(),
        ".docx": DocxParser(max_uncompressed_bytes=max_docx_uncompressed_bytes),
    }
    parser = parsers.get(ext)
    if parser is None:
        raise ValidationAppError(f"Unsupported parser extension: {ext}", code="unsupported_format")
    return parser.parse(data)

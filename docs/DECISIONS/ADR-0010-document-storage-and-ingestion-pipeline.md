# ADR-0010: Secure File Storage, Parsing, and Document Processing Lifecycle

- **Status**: Accepted
- **Date**: 2026-12-26

## Context

Organizations upload untrusted documents (PDF, DOCX, HTML, Markdown, TXT) that must be stored, parsed, versioned, and indexed without risking path traversal, zip bombs, XSS/script execution, or corrupting active indexed versions.

## Decision

1. **Storage Abstraction**: `StorageBackend` protocol implemented by `LocalFilesystemStorage` using UUID-generated org-scoped keys, atomic temp-file writes, SHA-256 checksums, and strict root-containment path validation. Absolute filesystem paths and storage keys are never exposed via APIs.
2. **Untrusted-Safe Parsers**:
   - **PDF**: `pypdf` (pure Python), preserving page numbers, rejecting encrypted/malformed PDFs, never inventing OCR.
   - **DOCX**: stdlib `zipfile` + `xml.etree.ElementTree` with entry-count and uncompressed-size zip-bomb limits and DTD/entity rejection.
   - **HTML**: stdlib `HTMLParser` dropping `<script>`, `<style>`, `<noscript>`, `<svg>`, `<head>`.
   - **Markdown / TXT**: stdlib parsers preserving heading paths, lists, code fences, links, and UTF-8/UTF-8-SIG/Latin-1 decoding.
3. **Immutable Versioning**: Logical `Document` is separated from immutable `DocumentVersion` snapshots. Failed processing of a new version never overwrites or destroys a previously valid indexed version.
4. **Bounded In-Process Processing**: `DocumentProcessingJob` tracks explicit states (`pending`, `running`, `succeeded`, `failed`), bounded retries (`max_attempts`), timestamps, and sanitized errors without introducing Celery/RQ prematurely.

## Consequences

- Zero native C-extension wheel risk for parsing on Python 3.15.
- Production deployments requiring asynchronous multi-worker queues or S3 object storage can swap implementations behind `StorageBackend` and `DocumentProcessor` without changing API or domain logic.

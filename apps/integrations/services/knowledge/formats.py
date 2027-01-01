"""Allowlisted knowledge upload formats backed by Docling InputFormat."""

from dataclasses import dataclass

MAX_UPLOAD_BYTES = 10 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class KnowledgeFormat:
    key: str
    label: str
    extensions: tuple[str, ...]
    mime_types: tuple[str, ...]
    docling_format: str
    notes: str = ""
    image: bool = False


# Docling InputFormat names (string keys) for the v1 document allowlist.
KNOWLEDGE_FORMATS: tuple[KnowledgeFormat, ...] = (
    KnowledgeFormat(
        key="pdf",
        label="PDF",
        extensions=(".pdf",),
        mime_types=("application/pdf",),
        docling_format="pdf",
        notes="OCR off by default for PDFs",
    ),
    KnowledgeFormat(
        key="docx",
        label="Word",
        extensions=(".docx",),
        mime_types=(
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ),
        docling_format="docx",
    ),
    KnowledgeFormat(
        key="pptx",
        label="PowerPoint",
        extensions=(".pptx",),
        mime_types=(
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        ),
        docling_format="pptx",
    ),
    KnowledgeFormat(
        key="xlsx",
        label="Excel",
        extensions=(".xlsx",),
        mime_types=(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ),
        docling_format="xlsx",
    ),
    KnowledgeFormat(
        key="odt",
        label="OpenDocument Text",
        extensions=(".odt",),
        mime_types=("application/vnd.oasis.opendocument.text",),
        docling_format="odt",
    ),
    KnowledgeFormat(
        key="ods",
        label="OpenDocument Spreadsheet",
        extensions=(".ods",),
        mime_types=("application/vnd.oasis.opendocument.spreadsheet",),
        docling_format="ods",
    ),
    KnowledgeFormat(
        key="odp",
        label="OpenDocument Presentation",
        extensions=(".odp",),
        mime_types=("application/vnd.oasis.opendocument.presentation",),
        docling_format="odp",
    ),
    KnowledgeFormat(
        key="html",
        label="HTML",
        extensions=(".html", ".htm", ".xhtml"),
        mime_types=("text/html", "application/xhtml+xml"),
        docling_format="html",
    ),
    KnowledgeFormat(
        key="markdown",
        label="Markdown",
        extensions=(".md", ".markdown", ".qmd", ".rmd"),
        mime_types=("text/markdown", "text/x-markdown"),
        docling_format="md",
    ),
    KnowledgeFormat(
        key="text",
        label="Plain text",
        extensions=(".txt", ".text"),
        mime_types=("text/plain",),
        docling_format="md",  # docling has no plain-text input
    ),
    KnowledgeFormat(
        key="csv",
        label="CSV",
        extensions=(".csv",),
        mime_types=("text/csv", "application/csv"),
        docling_format="csv",
    ),
    KnowledgeFormat(
        key="asciidoc",
        label="AsciiDoc",
        extensions=(".adoc", ".asciidoc"),
        mime_types=("text/asciidoc", "text/x-asciidoc"),
        docling_format="asciidoc",
    ),
    KnowledgeFormat(
        key="latex",
        label="LaTeX",
        extensions=(".tex", ".latex"),
        mime_types=("application/x-tex", "text/x-tex"),
        docling_format="latex",
    ),
    KnowledgeFormat(
        key="epub",
        label="EPUB",
        extensions=(".epub",),
        mime_types=("application/epub+zip",),
        docling_format="epub",
    ),
    KnowledgeFormat(
        key="email",
        label="Email",
        extensions=(".eml", ".msg"),
        mime_types=("message/rfc822", "application/vnd.ms-outlook"),
        docling_format="email",
    ),
    KnowledgeFormat(
        key="ics",
        label="Calendar",
        extensions=(".ics", ".ical", ".icalendar", ".ifb"),
        mime_types=("text/calendar",),
        docling_format="calendar",
    ),
    KnowledgeFormat(
        key="image",
        label="Image",
        extensions=(".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"),
        mime_types=(
            "image/png",
            "image/jpeg",
            "image/tiff",
            "image/bmp",
            "image/webp",
        ),
        docling_format="image",
        notes="OCR enabled for images",
        image=True,
    ),
)


def list_formats() -> list[dict]:
    return [
        {
            "key": row.key,
            "label": row.label,
            "extensions": list(row.extensions),
            "mime_types": list(row.mime_types),
            "notes": row.notes,
            "image": row.image,
        }
        for row in KNOWLEDGE_FORMATS
    ]


def accept_attribute() -> str:
    parts: list[str] = []
    for row in KNOWLEDGE_FORMATS:
        parts.extend(row.extensions)
        parts.extend(row.mime_types)

    return ",".join(parts)


def resolve_format(*, filename: str = "", content_type: str = "") -> KnowledgeFormat:
    """Pick the format of an uploaded file.

    The extension wins over the content type, because browsers often send a vague
    one.
    """

    name = (filename or "").strip().lower()
    mime = (content_type or "").split(";")[0].strip().lower()

    for row in KNOWLEDGE_FORMATS:
        if any(name.endswith(ext) for ext in row.extensions):
            return row

    if mime:
        for row in KNOWLEDGE_FORMATS:
            if mime in row.mime_types:
                return row

    raise LookupError("Unsupported knowledge file type.")


def is_allowed(*, filename: str = "", content_type: str = "") -> bool:
    try:
        resolve_format(filename=filename, content_type=content_type)
        return True
    except LookupError:
        return False

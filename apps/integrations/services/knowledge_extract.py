"""Extract markdown from uploaded knowledge files via Docling."""

import logging
import tempfile
from pathlib import Path

from apps.common.exceptions import ValidationError
from apps.integrations.services.knowledge_formats import KnowledgeFormat, resolve_format

logger = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_PDF_PAGES = 100

# Map our registry keys → Docling InputFormat enum member names.
_DOCLING_INPUT: dict[str, str] = {
    "pdf": "PDF",
    "docx": "DOCX",
    "pptx": "PPTX",
    "xlsx": "XLSX",
    "odt": "ODT",
    "ods": "ODS",
    "odp": "ODP",
    "html": "HTML",
    "markdown": "MD",
    "text": "MD",  # plain text treated as markdown source
    "csv": "CSV",
    "asciidoc": "ASCIIDOC",
    "latex": "LATEX",
    "epub": "EPUB",
    "email": "EMAIL",
    "ics": "CALENDAR",
    "image": "IMAGE",
}


def extract_markdown_from_bytes(
    *,
    data: bytes,
    filename: str,
    content_type: str = "",
) -> tuple[str, KnowledgeFormat]:
    if not data:
        raise ValidationError("Uploaded file is empty.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise ValidationError("File exceeds the 10 MB upload limit.")
    try:
        fmt = resolve_format(filename=filename, content_type=content_type)
    except LookupError as exc:
        raise ValidationError(
            "Unsupported file type. Use a format listed under Knowledge formats."
        ) from exc

    suffix = Path(filename or f"upload{fmt.extensions[0]}").suffix or fmt.extensions[0]
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as handle:
            handle.write(data)
            tmp_path = Path(handle.name)
        markdown = _convert_path(tmp_path, fmt)
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                logger.exception("Failed to remove temp knowledge upload %s", tmp_path)

    cleaned = (markdown or "").strip()
    if not cleaned:
        raise ValidationError(
            "No extractable text found in this file (OCR is off for PDFs)."
        )
    return cleaned, fmt


def extract_markdown_from_url(*, url: str) -> tuple[str, str]:
    cleaned_url = (url or "").strip()
    if not cleaned_url:
        raise ValidationError("URL is required.")
    if not cleaned_url.startswith(("http://", "https://")):
        raise ValidationError("URL must start with http:// or https://.")
    markdown = _convert_source(cleaned_url, fmt=None, enable_image_ocr=False)
    text = (markdown or "").strip()
    if not text:
        raise ValidationError("No extractable text found at that URL.")
    # Infer a filename stem from the URL path for titles.
    name = Path(cleaned_url.split("?", 1)[0]).name or "document"
    return text, name


def _convert_path(path: Path, fmt: KnowledgeFormat) -> str:
    return _convert_source(
        str(path),
        fmt=fmt,
        enable_image_ocr=fmt.image,
    )


def _convert_source(
    source: str,
    *,
    fmt: KnowledgeFormat | None,
    enable_image_ocr: bool,
) -> str:
    try:
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import PdfPipelineOptions
        from docling.document_converter import DocumentConverter, PdfFormatOption
    except ImportError as exc:
        raise ValidationError(
            "Document conversion is not available (Docling is not installed)."
        ) from exc

    allowed = _allowed_input_formats(InputFormat)
    format_options: dict = {}
    pdf_opts = PdfPipelineOptions()
    pdf_opts.do_ocr = False
    if hasattr(pdf_opts, "generate_parsed_pages"):
        pdf_opts.generate_parsed_pages = False
    if InputFormat.PDF in allowed:
        format_options[InputFormat.PDF] = PdfFormatOption(pipeline_options=pdf_opts)

    # Image OCR: Docling image pipeline uses OCR by default when images are allowed.
    # PDF OCR stays off via pdf_opts above.
    _ = enable_image_ocr  # reserved for future image-specific pipeline options

    try:
        converter = DocumentConverter(
            allowed_formats=allowed,
            format_options=format_options or None,
        )
        result = converter.convert(source)
        if fmt and fmt.key == "pdf":
            _enforce_pdf_page_limit(result)
        document = result.document
        if hasattr(document, "export_to_markdown"):
            return document.export_to_markdown()
        return str(document)
    except ValidationError:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.exception("Docling conversion failed source=%s", source[:200])
        raise ValidationError(f"Could not convert document: {exc}") from exc


def _allowed_input_formats(InputFormat) -> list:
    names = set(_DOCLING_INPUT.values())
    # Docling versions differ on EMAIL vs EML/MSG and ICS naming.
    aliases = {
        "EMAIL": ("EMAIL", "EML", "MSG"),
        "CALENDAR": ("CALENDAR", "ICS", "ICALENDAR"),
        "ASCIIDOC": ("ASCIIDOC", "ASCIIDOC_FILE"),
        "IMAGE": ("IMAGE", "PNG", "JPEG", "TIFF", "BMP", "WEBP"),
        "MD": ("MD", "MARKDOWN", "TXT", "TEXT"),
        "LATEX": ("LATEX", "TEX"),
    }
    resolved = []
    seen = set()
    for name in names:
        candidates = aliases.get(name, (name,))
        for candidate in candidates:
            member = getattr(InputFormat, candidate, None)
            if member is not None and member not in seen:
                resolved.append(member)
                seen.add(member)
                break
    if not resolved:
        # Fall back to Docling defaults if enum names drifted.
        return list(InputFormat)
    return resolved


def _enforce_pdf_page_limit(result) -> None:
    document = getattr(result, "document", None)
    pages = getattr(document, "pages", None) or getattr(document, "num_pages", None)
    count = None
    if isinstance(pages, int):
        count = pages
    elif pages is not None:
        try:
            count = len(pages)
        except TypeError:
            count = None
    if count is None:
        meta = getattr(result, "input", None)
        page_count = getattr(meta, "page_count", None)
        if isinstance(page_count, int):
            count = page_count
    if count is not None and count > MAX_PDF_PAGES:
        raise ValidationError(f"PDF exceeds the {MAX_PDF_PAGES}-page limit.")

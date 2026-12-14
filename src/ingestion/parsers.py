"""Document Parsers for EduRAG (Subsystem 2).

Provides format-specific ingestion engines:
1. PDFParser: Native PDF extraction (pdfplumber with pypdf fallback) for text, page numbers, and bounding boxes.
2. DocxParser: Microsoft Word (.docx) extraction with headings, paragraphs, and tables.
3. CSVExcelNormalizer: Tabular header normalization to lowercase snake_case.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO, Dict, List, Optional, Tuple, Union

import pandas as pd


@dataclass
class BoundingBox:
    """Bounding box coordinates for extracted text or element."""
    x0: float
    top: float
    x1: float
    bottom: float
    text: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "x0": round(self.x0, 2),
            "top": round(self.top, 2),
            "x1": round(self.x1, 2),
            "bottom": round(self.bottom, 2),
            "text": self.text,
        }


@dataclass
class ParsedPage:
    """Represents a single parsed document page."""
    page_number: int
    text: str
    bounding_boxes: List[BoundingBox] = field(default_factory=list)
    tables: List[List[List[Optional[str]]]] = field(default_factory=list)
    char_count: int = 0

    def __post_init__(self) -> None:
        if not self.char_count:
            self.char_count = len(self.text)


@dataclass
class ParsedDocument:
    """Unified container for parsed multi-page documents."""
    filename: str
    file_type: str
    file_hash: str
    pages: List[ParsedPage]
    full_text: str
    total_pages: int
    metadata: Dict[str, Any] = field(default_factory=dict)

    @property
    def total_chars(self) -> int:
        return len(self.full_text)


def compute_file_hash(data: Union[bytes, BinaryIO, str, Path]) -> str:
    """Computes SHA-256 hash of file content or path."""
    hasher = hashlib.sha256()
    if isinstance(data, (str, Path)):
        with open(data, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                hasher.update(chunk)
    elif isinstance(data, bytes):
        hasher.update(data)
    else:
        # File-like object
        current_pos = data.tell()
        for chunk in iter(lambda: data.read(65536), b""):
            hasher.update(chunk)
        data.seek(current_pos)
    return hasher.hexdigest()


class PDFParser:
    """Extracts text, page numbers, bounding boxes, and tables from PDFs.
    
    Uses pdfplumber as the primary extraction engine with graceful fallback
    to pypdf for maximum resilience.
    """

    def __init__(self, extract_word_boxes: bool = True) -> None:
        self.extract_word_boxes = extract_word_boxes

    def parse(
        self,
        file_input: Union[str, Path, bytes, BinaryIO],
        filename: Optional[str] = None,
    ) -> ParsedDocument:
        """Parses a PDF from file path, raw bytes, or file-like buffer."""
        file_bytes: bytes
        doc_filename: str

        if isinstance(file_input, (str, Path)):
            doc_path = Path(file_input)
            doc_filename = filename or doc_path.name
            with open(doc_path, "rb") as f:
                file_bytes = f.read()
        elif isinstance(file_input, bytes):
            file_bytes = file_input
            doc_filename = filename or "document.pdf"
        else:
            doc_filename = filename or getattr(file_input, "name", "document.pdf")
            current_pos = file_input.tell()
            file_bytes = file_input.read()
            file_input.seek(current_pos)

        file_hash = hashlib.sha256(file_bytes).hexdigest()

        # Primary attempt: pdfplumber
        try:
            return self._parse_with_pdfplumber(file_bytes, doc_filename, file_hash)
        except Exception as plumber_err:
            # Secondary fallback: pypdf
            try:
                return self._parse_with_pypdf(file_bytes, doc_filename, file_hash, error_note=str(plumber_err))
            except Exception as pypdf_err:
                raise RuntimeError(
                    f"Failed to parse PDF '{doc_filename}' with both pdfplumber and pypdf. "
                    f"pdfplumber error: {plumber_err} | pypdf error: {pypdf_err}"
                ) from pypdf_err

    def _parse_with_pdfplumber(
        self,
        file_bytes: bytes,
        filename: str,
        file_hash: str,
    ) -> ParsedDocument:
        import pdfplumber

        pages: List[ParsedPage] = []
        full_text_parts: List[str] = []

        with pdfplumber.open(io.BytesIO(file_bytes)) as pdf:
            for page_idx, page in enumerate(pdf.pages, start=1):
                page_text = page.extract_text() or ""
                full_text_parts.append(page_text)

                boxes: List[BoundingBox] = []
                if self.extract_word_boxes:
                    try:
                        words = page.extract_words() or []
                        for w in words:
                            boxes.append(
                                BoundingBox(
                                    x0=float(w.get("x0", 0.0)),
                                    top=float(w.get("top", 0.0)),
                                    x1=float(w.get("x1", 0.0)),
                                    bottom=float(w.get("bottom", 0.0)),
                                    text=w.get("text", ""),
                                )
                            )
                    except Exception:
                        boxes = []

                tables: List[List[List[Optional[str]]]] = []
                try:
                    raw_tables = page.extract_tables() or []
                    for tbl in raw_tables:
                        cleaned_table = [
                            [str(cell).strip() if cell is not None else "" for cell in row]
                            for row in tbl
                        ]
                        tables.append(cleaned_table)
                except Exception:
                    tables = []

                pages.append(
                    ParsedPage(
                        page_number=page_idx,
                        text=page_text,
                        bounding_boxes=boxes,
                        tables=tables,
                        char_count=len(page_text),
                    )
                )

        return ParsedDocument(
            filename=filename,
            file_type="pdf",
            file_hash=file_hash,
            pages=pages,
            full_text="\n\n".join(full_text_parts).strip(),
            total_pages=len(pages),
            metadata={"engine": "pdfplumber", "pages_count": len(pages)},
        )

    def _parse_with_pypdf(
        self,
        file_bytes: bytes,
        filename: str,
        file_hash: str,
        error_note: str = "",
    ) -> ParsedDocument:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(file_bytes))
        pages: List[ParsedPage] = []
        full_text_parts: List[str] = []

        for page_idx, page in enumerate(reader.pages, start=1):
            page_text = page.extract_text() or ""
            full_text_parts.append(page_text)
            pages.append(
                ParsedPage(
                    page_number=page_idx,
                    text=page_text,
                    bounding_boxes=[],
                    tables=[],
                    char_count=len(page_text),
                )
            )

        return ParsedDocument(
            filename=filename,
            file_type="pdf",
            file_hash=file_hash,
            pages=pages,
            full_text="\n\n".join(full_text_parts).strip(),
            total_pages=len(pages),
            metadata={"engine": "pypdf_fallback", "plumber_fallback_reason": error_note},
        )


class DocxParser:
    """Extracts structured text, headings, bullet hierarchies, and tables from Word (.docx) files."""

    def parse(
        self,
        file_input: Union[str, Path, bytes, BinaryIO],
        filename: Optional[str] = None,
    ) -> ParsedDocument:
        import docx

        file_bytes: bytes
        doc_filename: str

        if isinstance(file_input, (str, Path)):
            doc_path = Path(file_input)
            doc_filename = filename or doc_path.name
            with open(doc_path, "rb") as f:
                file_bytes = f.read()
        elif isinstance(file_input, bytes):
            file_bytes = file_input
            doc_filename = filename or "document.docx"
        else:
            doc_filename = filename or getattr(file_input, "name", "document.docx")
            current_pos = file_input.tell()
            file_bytes = file_input.read()
            file_input.seek(current_pos)

        file_hash = hashlib.sha256(file_bytes).hexdigest()
        doc = docx.Document(io.BytesIO(file_bytes))

        text_lines: List[str] = []
        extracted_tables: List[List[List[Optional[str]]]] = []

        # Extract paragraphs with heading markdown prefixes
        for paragraph in doc.paragraphs:
            raw_text = paragraph.text.strip()
            if not raw_text:
                continue

            style_name = getattr(paragraph.style, "name", "")
            if "Heading 1" in style_name:
                text_lines.append(f"# {raw_text}")
            elif "Heading 2" in style_name:
                text_lines.append(f"## {raw_text}")
            elif "Heading 3" in style_name:
                text_lines.append(f"### {raw_text}")
            elif "List" in style_name or "Bullet" in style_name:
                text_lines.append(f"- {raw_text}")
            else:
                text_lines.append(raw_text)

        # Extract tables as markdown representations and 2D arrays
        for tbl in doc.tables:
            table_data: List[List[Optional[str]]] = []
            for row in tbl.rows:
                row_cells = [cell.text.strip() for cell in row.cells]
                table_data.append(row_cells)
            if table_data:
                extracted_tables.append(table_data)
                # Append markdown table rendering to text
                header = table_data[0]
                text_lines.append("\n| " + " | ".join(header) + " |")
                text_lines.append("| " + " | ".join(["---"] * len(header)) + " |")
                for row in table_data[1:]:
                    text_lines.append("| " + " | ".join(row) + " |")
                text_lines.append("")

        full_text = "\n\n".join(text_lines).strip()
        single_page = ParsedPage(
            page_number=1,
            text=full_text,
            bounding_boxes=[],
            tables=extracted_tables,
            char_count=len(full_text),
        )

        return ParsedDocument(
            filename=doc_filename,
            file_type="docx",
            file_hash=file_hash,
            pages=[single_page],
            full_text=full_text,
            total_pages=1,
            metadata={"engine": "python-docx", "tables_count": len(extracted_tables)},
        )


class CSVExcelNormalizer:
    """Normalizes tabular CSV and Excel files.
    
    Standardizes header column names to lowercase snake_case
    (e.g., 'Faculty_ID' -> 'faculty_id', 'Cabin Number' -> 'cabin_number', 'Course Code' -> 'course_code').
    """

    @staticmethod
    def normalize_header(header: str) -> str:
        """Converts an arbitrary column title to lowercase snake_case."""
        if not header:
            return "unnamed_column"
        cleaned = str(header).strip()
        # Replace non-alphanumeric chars (spaces, hyphens, periods, slashes) with underscore
        cleaned = re.sub(r"[^\w\s]", "_", cleaned)
        cleaned = re.sub(r"[\s\-]+", "_", cleaned)
        cleaned = re.sub(r"_+", "_", cleaned)
        cleaned = cleaned.strip("_").lower()
        return cleaned or "unnamed_column"

    @classmethod
    def normalize_dataframe(cls, df: pd.DataFrame) -> Tuple[pd.DataFrame, Dict[str, str]]:
        """Normalizes dataframe columns to lowercase snake_case, resolving duplicates."""
        mapping: Dict[str, str] = {}
        new_cols: List[str] = []
        seen: Dict[str, int] = {}

        for col in df.columns:
            orig = str(col)
            norm = cls.normalize_header(orig)
            if norm in seen:
                seen[norm] += 1
                norm_dedup = f"{norm}_{seen[norm]}"
            else:
                seen[norm] = 0
                norm_dedup = norm

            mapping[orig] = norm_dedup
            new_cols.append(norm_dedup)

        normalized_df = df.copy()
        normalized_df.columns = new_cols
        return normalized_df, mapping

    @classmethod
    def parse_file(
        cls,
        file_input: Union[str, Path, bytes, BinaryIO],
        filename: Optional[str] = None,
    ) -> Tuple[pd.DataFrame, Dict[str, str], str]:
        """Reads CSV, TSV, or Excel file and returns (normalized_df, column_mapping, file_hash)."""
        file_bytes: bytes
        doc_filename: str

        if isinstance(file_input, (str, Path)):
            doc_path = Path(file_input)
            doc_filename = filename or doc_path.name
            with open(doc_path, "rb") as f:
                file_bytes = f.read()
        elif isinstance(file_input, bytes):
            file_bytes = file_input
            doc_filename = filename or "data.csv"
        else:
            doc_filename = filename or getattr(file_input, "name", "data.csv")
            current_pos = file_input.tell()
            file_bytes = file_input.read()
            file_input.seek(current_pos)

        file_hash = hashlib.sha256(file_bytes).hexdigest()
        buffer = io.BytesIO(file_bytes)

        ext = Path(doc_filename).suffix.lower()
        if ext in [".xlsx", ".xls"]:
            raw_df = pd.read_excel(buffer)
        elif ext == ".tsv":
            raw_df = pd.read_csv(buffer, sep="\t")
        else:
            # Default CSV with auto-detection for encoding
            try:
                raw_df = pd.read_csv(buffer, encoding="utf-8")
            except UnicodeDecodeError:
                buffer.seek(0)
                raw_df = pd.read_csv(buffer, encoding="latin1")

        norm_df, mapping = cls.normalize_dataframe(raw_df)
        return norm_df, mapping, file_hash


class TextParser:
    """Parses plain text (.txt) and Markdown (.md) documents into ParsedDocument."""

    def parse(
        self,
        file_input: Union[str, Path, bytes, BinaryIO],
        filename: Optional[str] = None,
    ) -> ParsedDocument:
        file_bytes: bytes
        doc_filename: str

        if isinstance(file_input, (str, Path)):
            doc_path = Path(file_input)
            doc_filename = filename or doc_path.name
            with open(doc_path, "rb") as f:
                file_bytes = f.read()
        elif isinstance(file_input, bytes):
            file_bytes = file_input
            doc_filename = filename or "document.txt"
        else:
            doc_filename = filename or getattr(file_input, "name", "document.txt")
            cur = file_input.tell()
            file_bytes = file_input.read()
            file_input.seek(cur)

        file_hash = hashlib.sha256(file_bytes).hexdigest()

        try:
            full_text = file_bytes.decode("utf-8").strip()
        except UnicodeDecodeError:
            full_text = file_bytes.decode("latin1", errors="replace").strip()

        single_page = ParsedPage(
            page_number=1,
            text=full_text,
            bounding_boxes=[],
            tables=[],
            char_count=len(full_text),
        )

        return ParsedDocument(
            filename=doc_filename,
            file_type="txt",
            file_hash=file_hash,
            pages=[single_page],
            full_text=full_text,
            total_pages=1,
            metadata={"engine": "native_text", "char_count": len(full_text)},
        )


class VisionOCRParser:
    """Multimodal Vision OCR for scanned circulars and physical noticeboard photos.
    
    Adheres to Architecture Invariant 2: rejects flat Tesseract OCR;
    uses Gemini/Groq Vision to preserve # Headings, bold dates, and markdown tables.
    """

    def __init__(
        self,
        gemini_api_key: Optional[str] = None,
        groq_api_key: Optional[str] = None,
    ) -> None:
        from src.config.settings import get_settings

        self.gemini_api_key = gemini_api_key or get_settings().gemini_api_key
        self.groq_api_key = groq_api_key or os.getenv("GROQ_API_KEY")

    def parse(
        self,
        file_input: Union[str, Path, bytes, BinaryIO],
        filename: Optional[str] = None,
    ) -> ParsedDocument:
        """Transcribes image or scanned PDF into markdown structured document."""
        file_bytes: bytes
        doc_filename: str

        if isinstance(file_input, (str, Path)):
            doc_path = Path(file_input)
            doc_filename = filename or doc_path.name
            with open(doc_path, "rb") as f:
                file_bytes = f.read()
        elif isinstance(file_input, bytes):
            file_bytes = file_input
            doc_filename = filename or "scanned_notice.jpg"
        else:
            doc_filename = filename or getattr(file_input, "name", "scanned_notice.jpg")
            cur = file_input.tell()
            file_bytes = file_input.read()
            file_input.seek(cur)

        file_hash = hashlib.sha256(file_bytes).hexdigest()

        # Try Gemini Vision if API key is configured
        if self.gemini_api_key:
            try:
                from google import genai
                from google.genai import types

                client = genai.Client(api_key=self.gemini_api_key, http_options=types.HttpOptions(timeout=30_000))
                ext = Path(doc_filename).suffix.lower()
                mime = {".pdf": "application/pdf", ".png": "image/png"}.get(ext, "image/jpeg")
                response = client.models.generate_content(
                    model=os.getenv("GEMINI_VISION_MODEL", "gemini-2.5-flash"),
                    contents=[
                    types.Part.from_bytes(data=file_bytes, mime_type=mime),
                    "Transcribe this college circular/notice verbatim into structured Markdown. "
                    "Preserve all # Headings, dates, room numbers, and tables (| Col | format).",
                    ],
                    config=types.GenerateContentConfig(max_output_tokens=8192),
                )
                text = (response.text or "").strip()
                if text:
                    return self._wrap_parsed_document(doc_filename, file_hash, text, engine="gemini_vision")
            except Exception as e:
                pass

        # Offline fallback when multimodal vision OCR is unavailable
        fallback_text = (
            f"# Notice Document ({doc_filename})\n\n"
            "[Notice: Multimodal Vision OCR transcription was unable to process this image. "
            "Please configure GEMINI_API_KEY or upload a text-native PDF format for complete indexing.]\n"
        )
        return self._wrap_parsed_document(doc_filename, file_hash, fallback_text, engine="vision_unavailable")

    @staticmethod
    def _wrap_parsed_document(filename: str, file_hash: str, text: str, engine: str) -> ParsedDocument:
        page = ParsedPage(
            page_number=1,
            text=text,
            bounding_boxes=[],
            tables=[],
            char_count=len(text),
        )
        return ParsedDocument(
            filename=filename,
            file_type="image_vision",
            file_hash=file_hash,
            pages=[page],
            full_text=text,
            total_pages=1,
            metadata={"engine": engine, "multimodal_ocr": True},
        )


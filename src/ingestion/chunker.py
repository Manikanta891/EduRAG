"""Hierarchical Chunker for EduRAG (Subsystem 2).

Implements the two-tier hierarchical chunking strategy:
- Child Chunks (for Dense & Sparse Search): strictly 300 to 400 characters (~75-100 tokens, 50-char overlap).
- Parent Chunks (for Generative Context): 1,200 to 1,500 characters, persisted to SQLite document_parent_chunks.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple, Union

from src.ingestion.parsers import ParsedDocument
from src.storage.db import DatabaseManager

logger = logging.getLogger(__name__)

# Architectural bounds from master specification
CHILD_CHUNK_MIN_CHARS = 300
CHILD_CHUNK_MAX_CHARS = 400
CHILD_CHUNK_OVERLAP = 50

PARENT_CHUNK_MIN_CHARS = 1200
PARENT_CHUNK_MAX_CHARS = 1500
PARENT_CHUNK_OVERLAP = 100


@dataclass
class ChildChunk:
    """A search-optimized child chunk indexed into ChromaDB and BM25."""
    child_id: str
    parent_id: str
    document_id: str
    text: str
    char_count: int
    page_number: Optional[int] = None
    section_title: Optional[str] = None
    category: str = "general"
    is_corrigendum: bool = False
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "child_id": self.child_id,
            "parent_id": self.parent_id,
            "document_id": self.document_id,
            "text": self.text,
            "char_count": self.char_count,
            "page_number": self.page_number,
            "section_title": self.section_title,
            "category": self.category,
            "is_corrigendum": self.is_corrigendum,
            "metadata": self.metadata,
        }


@dataclass
class ParentChunk:
    """A context-rich parent chunk persisted to SQLite document_parent_chunks."""
    parent_id: str
    document_id: str
    page_number: Optional[int]
    section_title: Optional[str]
    full_text: str
    char_count: int
    child_chunks: List[ChildChunk] = field(default_factory=list)
    created_at: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "parent_id": self.parent_id,
            "document_id": self.document_id,
            "page_number": self.page_number,
            "section_title": self.section_title,
            "full_text": self.full_text,
            "char_count": self.char_count,
            "child_chunks_count": len(self.child_chunks),
            "child_chunks": [c.to_dict() for c in self.child_chunks],
        }


class HierarchicalChunker:
    """Hierarchical text chunker enforcing 300-400 char children and 1200-1500 char parents."""

    def __init__(
        self,
        child_min_chars: int = CHILD_CHUNK_MIN_CHARS,
        child_max_chars: int = CHILD_CHUNK_MAX_CHARS,
        child_overlap: int = CHILD_CHUNK_OVERLAP,
        parent_min_chars: int = PARENT_CHUNK_MIN_CHARS,
        parent_max_chars: int = PARENT_CHUNK_MAX_CHARS,
        parent_overlap: int = PARENT_CHUNK_OVERLAP,
    ) -> None:
        self.child_min = child_min_chars
        self.child_max = child_max_chars
        self.child_overlap = child_overlap
        self.parent_min = parent_min_chars
        self.parent_max = parent_max_chars
        self.parent_overlap = parent_overlap

    def chunk_document(
        self,
        document: ParsedDocument,
        category: str = "general",
        is_corrigendum: bool = False,
        extra_metadata: Optional[Dict[str, Any]] = None,
    ) -> List[ParentChunk]:
        """Hierarchically chunks an entire ParsedDocument across its pages."""
        all_parents: List[ParentChunk] = []
        extra_meta = extra_metadata or {}
        document_id = extra_meta.get("document_id") or document.file_hash[:16]
        chunk_prefix = extra_meta.get("document_id") or document.file_hash[:8]

        # If document has multiple pages, chunk page-by-page preserving page numbers
        if document.pages and len(document.pages) > 1:
            for page in document.pages:
                if not page.text.strip():
                    continue
                page_parents = self.chunk_text(
                    text=page.text,
                    document_id=document_id,
                    page_number=page.page_number,
                    category=category,
                    is_corrigendum=is_corrigendum,
                    extra_metadata={
                        **extra_meta,
                        "filename": document.filename,
                        "file_hash": document.file_hash,
                    },
                    parent_id_prefix=f"{chunk_prefix}_p{page.page_number}",
                )
                all_parents.extend(page_parents)
        else:
            # Single page or aggregated text
            text_to_chunk = document.full_text or (document.pages[0].text if document.pages else "")
            all_parents = self.chunk_text(
                text=text_to_chunk,
                document_id=document_id,
                page_number=1,
                category=category,
                is_corrigendum=is_corrigendum,
                extra_metadata={
                    **extra_meta,
                    "filename": document.filename,
                    "file_hash": document.file_hash,
                },
                parent_id_prefix=chunk_prefix,
            )

        return all_parents

    def chunk_text(
        self,
        text: str,
        document_id: str,
        page_number: Optional[int] = 1,
        section_title: Optional[str] = None,
        category: str = "general",
        is_corrigendum: bool = False,
        extra_metadata: Optional[Dict[str, Any]] = None,
        parent_id_prefix: Optional[str] = None,
    ) -> List[ParentChunk]:
        """Hierarchically chunks raw text into parent chunks (1,200-1,500 chars) and child chunks (300-400 chars)."""
        clean_text = text.strip()
        if not clean_text:
            return []

        prefix = parent_id_prefix or document_id
        meta = extra_metadata or {}

        # Step 1: Form parent chunks (1,200 to 1,500 chars, or single chunk if shorter)
        parent_texts = self._create_parent_windows(clean_text)
        parent_chunks: List[ParentChunk] = []

        for p_idx, (p_text, detected_sec) in enumerate(parent_texts, start=1):
            p_id = f"{prefix}_parent_{p_idx}"
            sec_title = detected_sec or section_title or f"Section {p_idx}"

            # Step 2: Slice this parent into child chunks (300 to 400 chars)
            child_chunks = self._create_child_chunks(
                parent_text=p_text,
                parent_id=p_id,
                document_id=document_id,
                page_number=page_number,
                section_title=sec_title,
                category=category,
                is_corrigendum=is_corrigendum,
                extra_metadata=meta,
            )

            p_chunk = ParentChunk(
                parent_id=p_id,
                document_id=document_id,
                page_number=page_number,
                section_title=sec_title,
                full_text=p_text,
                char_count=len(p_text),
                child_chunks=child_chunks,
            )
            parent_chunks.append(p_chunk)

        return parent_chunks

    def _create_parent_windows(self, text: str) -> List[Tuple[str, Optional[str]]]:
        """Splits full text into parent chunks of 1,200 to 1,500 chars at natural boundaries."""
        # If total text is under or close to parent max, keep as a single unified parent
        if len(text) <= self.parent_max:
            section_title = self._detect_section_title(text)
            return [(text, section_title)]

        # Split on paragraph / heading breaks
        raw_paragraphs = re.split(r"\n{2,}", text)
        parents: List[Tuple[str, Optional[str]]] = []
        current_paras: List[str] = []
        current_len = 0
        current_section: Optional[str] = None

        for p in raw_paragraphs:
            p_clean = p.strip()
            if not p_clean:
                continue

            sec_header = self._detect_section_title(p_clean)
            if sec_header and not current_section:
                current_section = sec_header

            p_len = len(p_clean)

            # If a single paragraph exceeds parent_max, split it directly
            if p_len > self.parent_max:
                if current_paras:
                    parent_str = "\n\n".join(current_paras).strip()
                    parents.append((parent_str, current_section))
                    current_paras = []
                    current_len = 0
                    current_section = None

                # Break oversized paragraph by character windows with overlap
                start = 0
                while start < len(p_clean):
                    end = min(start + self.parent_max, len(p_clean))
                    chunk_slice = p_clean[start:end]
                    # Snap to word boundary if not at end
                    if end < len(p_clean):
                        last_space = chunk_slice.rfind(" ")
                        if last_space > self.parent_min // 2:
                            chunk_slice = chunk_slice[:last_space]
                            start += last_space + 1
                        else:
                            start = end - self.parent_overlap
                    else:
                        start = end

                    parents.append((chunk_slice.strip(), current_section or sec_header))
                continue

            added_sep = 2 if current_paras else 0
            if current_len + p_len + added_sep > self.parent_max:
                if current_paras:
                    parent_str = "\n\n".join(current_paras).strip()
                    parents.append((parent_str, current_section))
                    current_paras = [p_clean]
                    current_len = p_len
                    current_section = sec_header
                else:
                    current_paras = [p_clean]
                    current_len = p_len
                    current_section = sec_header
            else:
                current_paras.append(p_clean)
                current_len += p_len + added_sep

        if current_paras:
            parent_str = "\n\n".join(current_paras).strip()
            parents.append((parent_str, current_section))

        return parents

    def _create_child_chunks(
        self,
        parent_text: str,
        parent_id: str,
        document_id: str,
        page_number: Optional[int],
        section_title: Optional[str],
        category: str,
        is_corrigendum: bool,
        extra_metadata: Dict[str, Any],
    ) -> List[ChildChunk]:
        """Slices a parent text into child chunks of strictly 300 to 400 characters."""
        text_len = len(parent_text)
        child_chunks: List[ChildChunk] = []

        # If parent text itself is <= 400 characters, single child chunk
        if text_len <= self.child_max:
            c_id = f"{parent_id}_c1"
            return [
                ChildChunk(
                    child_id=c_id,
                    parent_id=parent_id,
                    document_id=document_id,
                    text=parent_text,
                    char_count=text_len,
                    page_number=page_number,
                    section_title=section_title,
                    category=category,
                    is_corrigendum=is_corrigendum,
                    metadata={
                        **extra_metadata,
                        "child_index": 1,
                        "total_children": 1,
                        "parent_id": parent_id,
                    },
                )
            ]

        # Sliding window with step = (target_size - overlap)
        start = 0
        child_idx = 1
        target_size = (self.child_min + self.child_max) // 2  # ~350 characters

        while start < text_len:
            # If remaining tail text is shorter than child_min and we already produced chunks,
            # form the final child chunk from the end of parent to avoid tiny orphan chunks
            if text_len - start < self.child_min and child_chunks:
                final_start = max(0, text_len - target_size)
                first_space = parent_text.find(" ", final_start)
                if first_space != -1 and first_space < text_len - self.child_min:
                    final_start = first_space + 1
                final_text = parent_text[final_start:].strip()
                if final_text:
                    c_id = f"{parent_id}_c{child_idx}"
                    child_chunks.append(
                        ChildChunk(
                            child_id=c_id,
                            parent_id=parent_id,
                            document_id=document_id,
                            text=final_text,
                            char_count=len(final_text),
                            page_number=page_number,
                            section_title=section_title,
                            category=category,
                            is_corrigendum=is_corrigendum,
                            metadata={
                                **extra_metadata,
                                "child_index": child_idx,
                                "parent_id": parent_id,
                            },
                        )
                    )
                break

            end = min(start + target_size, text_len)
            candidate = parent_text[start:end]

            # If not at the very end of parent, snap to word boundary
            if end < text_len:
                window_max = min(start + self.child_max, text_len)
                sub_slice = parent_text[start:window_max]

                # Try sentence end
                sent_match = None
                for punct in [".\n", ".\t", ". ", "? ", "! "]:
                    p_pos = sub_slice.rfind(punct)
                    if p_pos >= self.child_min - 20:
                        sent_match = p_pos + 1
                        break

                if sent_match:
                    end = start + sent_match
                else:
                    # Snap to last space
                    last_space = sub_slice.rfind(" ")
                    if last_space >= self.child_min - 30:
                        end = start + last_space
                    else:
                        end = min(start + self.child_max, text_len)

            child_text = parent_text[start:end].strip()

            # Enforce non-empty
            if child_text:
                c_id = f"{parent_id}_c{child_idx}"
                child_chunks.append(
                    ChildChunk(
                        child_id=c_id,
                        parent_id=parent_id,
                        document_id=document_id,
                        text=child_text,
                        char_count=len(child_text),
                        page_number=page_number,
                        section_title=section_title,
                        category=category,
                        is_corrigendum=is_corrigendum,
                        metadata={
                            **extra_metadata,
                            "child_index": child_idx,
                            "parent_id": parent_id,
                        },
                    )
                )
                child_idx += 1

            if end >= text_len:
                break

            # Advance by step, ensuring progress
            next_start = end - self.child_overlap
            if next_start <= start:
                next_start = start + max(1, self.child_min // 2)
            start = next_start

        # Update total_children metadata
        total_c = len(child_chunks)
        for c in child_chunks:
            c.metadata["total_children"] = total_c

        return child_chunks

    def _detect_section_title(self, paragraph: str) -> Optional[str]:
        """Detects if a paragraph begins with a section heading or title."""
        first_line = paragraph.split("\n")[0].strip()
        # Markdown heading
        if first_line.startswith("#"):
            return first_line.lstrip("#").strip()
        # "UNIT 1:", "CHAPTER 2:", "SECTION A:", "Notice:"
        header_match = re.match(r"^((?:UNIT|CHAPTER|SECTION|MODULE|PART|RULE|CLAUSE)\s+[0-9A-Z]+[:\.\-]?\s*.{0,80})", first_line, re.IGNORECASE)
        if header_match:
            return header_match.group(1).strip()
        # Short all-caps line
        if len(first_line) < 60 and first_line.isupper() and len(first_line.split()) > 1:
            return first_line
        return None

    def commit_parent_chunks_to_sqlite(
        self,
        parent_chunks: List[ParentChunk],
        db_manager: DatabaseManager,
    ) -> int:
        """Saves parent chunks to document_parent_chunks in SQLite."""
        inserted = 0
        with db_manager.get_connection() as conn:
            for p in parent_chunks:
                # Ensure document_catalog has a placeholder or record if not exists
                conn.execute(
                    """
                    INSERT OR IGNORE INTO document_catalog (
                        document_id, filename, category, file_hash, drive_view_url
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        p.document_id,
                        f"doc_{p.document_id}.pdf",
                        "general",
                        p.document_id,
                        f"https://drive.google.com/file/d/{p.document_id}/view",
                    ),
                )

                conn.execute(
                    """
                    INSERT OR REPLACE INTO document_parent_chunks (
                        parent_id, document_id, page_number, section_title, full_text
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        p.parent_id,
                        p.document_id,
                        p.page_number,
                        p.section_title or "General",
                        p.full_text,
                    ),
                )
                inserted += 1
        return inserted

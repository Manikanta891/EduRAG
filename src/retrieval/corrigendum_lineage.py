"""Multi-Version Corrigendum Lineage Resolver for EduRAG (Subsystem 4).

Traverses supersedes_doc_id chains in Python:
- Given a multi-corrigendum chain (e.g. Oct 10 -> Oct 12 -> Oct 15):
  1. Identifies the terminal active amendment (e.g. Oct 15, is_latest_corrigendum = 1).
  2. Automatically suppresses obsolete circulars (Oct 10, Oct 12).
  3. Tags only the terminal active amendment as AUTHORITATIVE with the explicit banner:
     [AUTHORITATIVE ACTIVE CORRIGENDUM - DATED <DATE>]
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from src.retrieval.contracts import ParentDocumentPassage

logger = logging.getLogger(__name__)


def format_override_banner(date_str: Optional[str] = None) -> str:
    """Formats the standardized official authoritative override banner."""
    if not date_str:
        return "[AUTHORITATIVE ACTIVE CORRIGENDUM / AMENDMENT]"
    
    # Try formatting to uppercase month name e.g. "OCT 15, 2026"
    date_clean = date_str.strip()
    formatted_date = date_clean.upper()
    for fmt in ("%Y-%m-%d", "%d-%b-%Y", "%d-%B-%Y", "%d/%m/%Y"):
        try:
            dt = datetime.strptime(date_clean, fmt)
            formatted_date = dt.strftime("%b %d, %Y").upper()
            break
        except ValueError:
            pass

    return f"[AUTHORITATIVE ACTIVE CORRIGENDUM - DATED {formatted_date}]"


@dataclass
class LineageNode:
    """Represents a document node in the lineage graph."""
    document_id: str
    supersedes_doc_id: Optional[str] = None
    is_corrigendum: bool = False
    is_latest_corrigendum: bool = True
    effective_date: Optional[str] = None
    uploaded_at: Optional[str] = None
    filename: str = ""
    is_active: bool = True
    predecessors: List[str] = field(default_factory=list)  # Docs superseded by this node
    successors: List[str] = field(default_factory=list)    # Docs that supersede this node


@dataclass
class LineageResolutionResult:
    """Outcome of corrigendum lineage resolution across candidate passages."""
    authoritative_passages: List[Any]
    suppressed_passages: List[Dict[str, Any]]
    chains: List[str]
    terminal_corrigendum_ids: Set[str]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "authoritative_count": len(self.authoritative_passages),
            "suppressed_count": len(self.suppressed_passages),
            "chains": self.chains,
            "terminal_corrigendum_ids": list(self.terminal_corrigendum_ids),
        }

    @property
    def active_passages(self) -> List[Any]:
        """Alias for authoritative_passages for backward compatibility."""
        return self.authoritative_passages


class CorrigendumLineageResolver:
    """Builds and resolves supersedes_doc_id lineage graphs to prevent obsolete circular conflicts."""

    def __init__(self, db_conn: Optional[sqlite3.Connection] = None) -> None:
        self.db_conn = db_conn

    def load_catalog_lineage(self, conn: Optional[sqlite3.Connection] = None) -> Dict[str, LineageNode]:
        """Loads all active documents from document_catalog into an in-memory lineage graph."""
        c = conn or self.db_conn
        if c is None:
            return {}

        try:
            cursor = c.cursor()
            cursor.execute(
                """
                SELECT document_id, supersedes_doc_id, is_corrigendum, is_latest_corrigendum,
                       effective_date, uploaded_at, filename, is_active
                FROM document_catalog
                WHERE is_active = 1
                """
            )
            rows = cursor.fetchall()
            nodes: Dict[str, LineageNode] = {}
            for r in rows:
                doc_id = r[0]
                nodes[doc_id] = LineageNode(
                    document_id=doc_id,
                    supersedes_doc_id=r[1],
                    is_corrigendum=bool(r[2]),
                    is_latest_corrigendum=bool(r[3]),
                    effective_date=r[4],
                    uploaded_at=r[5],
                    filename=r[6] or "",
                    is_active=bool(r[7]),
                )

            # Link predecessor and successor pointers
            for doc_id, node in nodes.items():
                if node.supersedes_doc_id and node.supersedes_doc_id in nodes:
                    older_node = nodes[node.supersedes_doc_id]
                    older_node.successors.append(doc_id)
                    node.predecessors.append(node.supersedes_doc_id)

            return nodes
        except Exception as e:
            logger.warning(f"Could not load catalog lineage from SQLite: {e}")
            return {}

    def find_terminal_active_node(
        self,
        doc_id: str,
        graph: Dict[str, LineageNode],
    ) -> Tuple[LineageNode, List[str]]:
        """Walks forward through the supersession chain to find the latest active terminal amendment.

        Returns (terminal_node, chain_path).
        """
        curr_id = doc_id
        path = [curr_id]
        visited = {curr_id}

        while curr_id in graph and graph[curr_id].successors:
            # Pick active successor
            next_id = None
            for s_id in graph[curr_id].successors:
                if s_id in graph and graph[s_id].is_active:
                    next_id = s_id
                    break

            if not next_id or next_id in visited:
                break

            visited.add(next_id)
            path.append(next_id)
            curr_id = next_id

        terminal_node = graph.get(curr_id, LineageNode(document_id=curr_id))
        return terminal_node, path

    def resolve_lineage(
        self,
        passages: Sequence[Any],
        db_conn: Optional[sqlite3.Connection] = None,
    ) -> LineageResolutionResult:
        """Resolves supersession conflicts in the candidate passages.

        1. Traces supersedes_doc_id chains.
        2. Suppresses obsolete passages that are superseded by a newer version.
        3. Tags active corrigendums as AUTHORITATIVE with banner.
        """
        conn = db_conn or self.db_conn
        catalog_graph = self.load_catalog_lineage(conn) if conn else {}

        # Also incorporate any lineage relationships explicitly present in passage objects/dicts
        local_nodes: Dict[str, LineageNode] = dict(catalog_graph)
        for p in passages:
            doc_id = getattr(p, "document_id", None) or (p.get("document_id") if isinstance(p, dict) else None)
            if not doc_id:
                continue

            supersedes = getattr(p, "supersedes_doc_id", None) or (
                p.get("supersedes_doc_id") if isinstance(p, dict) else None
            )
            is_corr = getattr(p, "is_corrigendum", False) or (
                p.get("is_corrigendum", False) if isinstance(p, dict) else False
            )
            eff_date = getattr(p, "effective_date", None) or (
                p.get("effective_date") if isinstance(p, dict) else None
            )
            fname = getattr(p, "filename", "") or (p.get("filename", "") if isinstance(p, dict) else "")

            if doc_id not in local_nodes:
                local_nodes[doc_id] = LineageNode(
                    document_id=doc_id,
                    supersedes_doc_id=supersedes,
                    is_corrigendum=bool(is_corr),
                    effective_date=eff_date,
                    filename=fname,
                )
            else:
                if supersedes and not local_nodes[doc_id].supersedes_doc_id:
                    local_nodes[doc_id].supersedes_doc_id = supersedes
                if is_corr:
                    local_nodes[doc_id].is_corrigendum = True
                if eff_date and not local_nodes[doc_id].effective_date:
                    local_nodes[doc_id].effective_date = eff_date

        # Re-link successors in local graph
        for doc_id, node in local_nodes.items():
            if node.supersedes_doc_id and node.supersedes_doc_id in local_nodes:
                older = local_nodes[node.supersedes_doc_id]
                if doc_id not in older.successors:
                    older.successors.append(doc_id)
                if node.supersedes_doc_id not in node.predecessors:
                    node.predecessors.append(node.supersedes_doc_id)

        # Build set of all obsolete documents (any doc that is in predecessors of a known successor)
        obsolete_doc_ids: Set[str] = set()
        doc_to_terminal: Dict[str, str] = {}
        chains_discovered: List[str] = []
        terminal_ids: Set[str] = set()

        for doc_id in local_nodes.keys():
            terminal, chain_path = self.find_terminal_active_node(doc_id, local_nodes)
            if len(chain_path) > 1:
                # All elements in chain except terminal are obsolete!
                for obs_id in chain_path[:-1]:
                    obsolete_doc_ids.add(obs_id)
                    doc_to_terminal[obs_id] = terminal.document_id

                chain_str = " -> ".join(chain_path) + f" [AUTHORITATIVE: {terminal.document_id}]"
                if chain_str not in chains_discovered:
                    chains_discovered.append(chain_str)

            if terminal.is_corrigendum or len(chain_path) > 1:
                terminal_ids.add(terminal.document_id)

        authoritative_passages: List[Any] = []
        suppressed_passages: List[Dict[str, Any]] = []

        for p in passages:
            doc_id = getattr(p, "document_id", None) or (p.get("document_id") if isinstance(p, dict) else "")
            
            # Check if this passage belongs to an obsolete document
            if doc_id in obsolete_doc_ids:
                term_id = doc_to_terminal.get(doc_id, "Latest Corrigendum")
                suppressed_passages.append({
                    "passage": p,
                    "document_id": doc_id,
                    "superseded_by": term_id,
                    "reason": f"Superseded by terminal active amendment '{term_id}'.",
                })
                continue

            # Passage is active and non-obsolete!
            # If it is a corrigendum or terminal amendment in a chain, apply authoritative banner
            node = local_nodes.get(doc_id)
            is_corr = (
                getattr(p, "is_corrigendum", False)
                or (p.get("is_corrigendum", False) if isinstance(p, dict) else False)
                or (node.is_corrigendum if node else False)
                or (doc_id in terminal_ids)
            )
            eff_date = (
                getattr(p, "effective_date", None)
                or (p.get("effective_date") if isinstance(p, dict) else None)
                or (node.effective_date if node else None)
            )

            if is_corr:
                banner = format_override_banner(eff_date)
                if isinstance(p, ParentDocumentPassage):
                    p.is_authoritative = True
                    p.override_banner = banner
                    p.is_corrigendum = True
                elif isinstance(p, dict):
                    p["is_authoritative"] = True
                    p["override_banner"] = banner
                    p["is_corrigendum"] = True
                else:
                    try:
                        setattr(p, "is_authoritative", True)
                        setattr(p, "override_banner", banner)
                        setattr(p, "is_corrigendum", True)
                    except AttributeError:
                        pass

            authoritative_passages.append(p)

        return LineageResolutionResult(
            authoritative_passages=authoritative_passages,
            suppressed_passages=suppressed_passages,
            chains=chains_discovered,
            terminal_corrigendum_ids=terminal_ids,
        )

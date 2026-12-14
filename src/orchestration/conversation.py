"""Fit persistent exchanges and trusted prompt material into a bounded model request."""

import re
import json
from dataclasses import dataclass

from src.config.model_budget import fits_prompt
from src.retrieval.access import visible_document

SUMMARY_LIMIT = 2_400
RECENT_EXCHANGES = 5


def load_recent_evidence(db, request):
    """Reuse cited material only while its source is still published and accessible."""
    evidence = {}
    with db.get_connection() as conn:
        rows = conn.execute(
            "SELECT m.citations_json FROM chat_messages m JOIN chat_sessions s ON s.session_id = m.session_id "
            "WHERE s.session_id = ? AND s.student_id = ? AND s.removed_at IS NULL AND m.sender = 'assistant' "
            "ORDER BY m.rowid DESC LIMIT ?",
            (request.session_id, request.student.student_id, RECENT_EXCHANGES),
        ).fetchall()
        for row in rows:
            for source in json.loads(row["citations_json"] or "[]"):
                doc_id = source.get("doc_id") or source.get("id")
                if not isinstance(doc_id, str) or doc_id in evidence:
                    continue
                doc = conn.execute("SELECT * FROM document_catalog WHERE document_id = ?", (doc_id,)).fetchone()
                if not visible_document(doc, request.student.to_profile_dict()):
                    continue
                parts = conn.execute(
                    "SELECT full_text FROM document_parent_chunks WHERE document_id = ? ORDER BY rowid LIMIT 3",
                    (doc_id,),
                ).fetchall()
                text = _shorten("\n".join(part["full_text"] for part in parts), 2400)
                if text:
                    evidence[doc_id] = {"doc_id": doc_id, "title": doc["filename"], "excerpt": text}
                if len(evidence) == 3:
                    return evidence
    return evidence


def _shorten(text, size):
    return text.encode("utf-8")[:size].decode("utf-8", errors="ignore")


def _summary(summary, exchanges):
    notes = summary.splitlines()
    for _, question, answer in exchanges:
        question = _shorten(" ".join(question.split()), 180)
        answer = re.split(r"\s+\*\*Official Sources:\*\*", answer, maxsplit=1)[0]
        answer = _shorten(" ".join(answer.split()), 380)
        notes.append(f"Student asked {question} | EduRAG replied {answer}")
    while len("\n".join(notes).encode("utf-8")) > SUMMARY_LIMIT and len(notes) > 1:
        notes.pop(0)
    return _shorten("\n".join(notes), SUMMARY_LIMIT)


@dataclass
class Conversation:
    summary: str
    exchanges: list

    def messages(self):
        messages = []
        if self.summary:
            messages.append({
                "role": "user",
                "content": "Prior conversation summary, for context only:\n" + self.summary,
            })
        for _, question, answer in self.exchanges:
            messages.extend(({"role": "user", "content": question}, {"role": "assistant", "content": answer}))
        return messages

    def fit(self, prefix, suffix, extra=()):
        summary, exchanges = self.summary, list(self.exchanges)
        while True:
            history = Conversation(summary, exchanges).messages()
            if fits_prompt([*prefix, *history, *suffix], extra):
                return history
            if exchanges:
                summary = _summary(summary, exchanges[:1])
                exchanges.pop(0)
            elif summary:
                summary = ""
            else:
                raise ValueError("The question or source records exceed the model context budget.")


def load_context(db, request, prefix=(), suffix=(), extra=()):
    while True:
        summary, cursor, exchanges = db.load_conversation(request.session_id, request.student.student_id)
        count = max(0, len(exchanges) - RECENT_EXCHANGES)
        count -= count % RECENT_EXCHANGES
        original = Conversation(summary, exchanges)
        while count < len(exchanges):
            candidate = Conversation(_summary(summary, exchanges[:count]) if count else summary, exchanges[count:])
            if fits_prompt([*prefix, *candidate.messages(), *suffix], extra):
                break
            count += 1
        if not count:
            return original
        updated = _summary(summary, exchanges[:count])
        if db.update_rolling_summary(
            request.session_id, request.student.student_id, cursor, exchanges[count - 1][0], updated,
        ):
            return Conversation(updated, exchanges[count:])

"""Durable student chat history and separate restricted audit records."""

import json

from src.storage.pilot import audit, redact


def start_exchange(db, req, exchange_id, *, create):
    session, student = req.session_id, req.student.student_id
    question = redact(req.user_message.strip())
    with db.get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if create:
            conn.execute("INSERT OR IGNORE INTO chat_sessions (session_id, student_id) VALUES (?, ?)", (session, student))
        updated = conn.execute(
            "UPDATE chat_sessions SET session_title = COALESCE(session_title, ?), updated_at = CURRENT_TIMESTAMP "
            "WHERE session_id = ? AND student_id = ? AND removed_at IS NULL",
            (" ".join(question.split())[:200], session, student),
        )
        if updated.rowcount != 1:
            return False
        conn.execute(
            "INSERT INTO pilot_exchanges (exchange_id, session_id, user_message) VALUES (?, ?, ?)",
            (exchange_id, session, question),
        )
        audit(conn, "chat.submit", student, exchange_id, "accepted", session_id=session, question=question)
    return True


def complete_exchange(db, req, answer, citations, sources, verified, trace, metrics):
    with db.get_connection() as conn:
        db.save_chat_exchange(
            req.session_id, req.student.student_id, redact(req.user_message.strip()), redact(answer),
            redact(citations), redact(trace.to_dict()), conn=conn,
        )
        conn.execute(
            "UPDATE pilot_exchanges SET status = 'complete', answer_markdown = ?, sources_json = ?, "
            "verified_results_json = ? WHERE exchange_id = ?",
            (redact(answer), json.dumps(redact(sources)), json.dumps(verified), trace.exchange_id),
        )
        audit(conn, "chat.complete", req.student.student_id, trace.exchange_id, "complete",
              session_id=req.session_id, answer=answer, source_ids=[source["id"] for source in sources],
              **_diagnostics(trace, metrics))


def record_incomplete(db, req, exchange_id, partial, error, trace, metrics):
    with db.get_connection() as conn:
        updated = conn.execute(
            "UPDATE pilot_exchanges SET answer_markdown = ? WHERE exchange_id = ? AND status = 'incomplete'",
            (redact(partial), exchange_id),
        )
        if updated.rowcount:
            audit(conn, "chat.incomplete", req.student.student_id, exchange_id, "incomplete",
                  session_id=req.session_id, reason=error, **_diagnostics(trace, metrics))


def _diagnostics(trace, metrics):
    if not trace:
        return {}
    return {"decision": trace.decision_type, "tool": trace.retrieval_tool_called,
            "llm_calls": trace.llm_calls_used, "tool_calls": trace.tool_calls_used,
            "lookup_attempts": trace.lookup_attempts, "provider_error": trace.error_note,
            "timing": metrics.to_dict() if metrics else {}}


_CHATS = (
    "SELECT session_id, COALESCE(session_title, "
    "(SELECT substr(message_text, 1, 200) FROM chat_messages m WHERE m.session_id = s.session_id "
    "AND sender = 'user' ORDER BY m.rowid LIMIT 1), 'Conversation') AS title, "
    "strftime('%Y-%m-%dT%H:%M:%fZ', updated_at) AS updated_at FROM chat_sessions s "
    "WHERE student_id = ? AND removed_at IS NULL"
)


def list_chats(db, student):
    with db.get_connection() as conn:
        return [dict(row) for row in conn.execute(_CHATS + " ORDER BY updated_at DESC, s.rowid DESC", (student,))]


def read_chat(db, student, session):
    with db.get_connection() as conn:
        conn.execute("BEGIN")
        chat = conn.execute(_CHATS + " AND session_id = ?", (student, session)).fetchone()
        if chat is None:
            return None
        exchanges = []
        for row in conn.execute(
            "SELECT exchange_id, user_message, answer_markdown, status, sources_json, verified_results_json, "
            "created_at FROM pilot_exchanges WHERE session_id = ? ORDER BY rowid", (session,),
        ):
            exchange = dict(row)
            exchange["sources"] = json.loads(exchange.pop("sources_json"))
            exchange["verified_results"] = json.loads(exchange.pop("verified_results_json"))
            exchanges.append(exchange)
        # Paired legacy turns predate pilot exchange metadata.
        legacy = conn.execute(
            "SELECT a.message_id AS exchange_id, u.message_text AS user_message, a.message_text AS answer_markdown, "
            "strftime('%Y-%m-%dT%H:%M:%fZ', u.created_at) AS created_at "
            "FROM chat_messages a JOIN chat_messages u ON u.message_id = substr(a.message_id, 1, length(a.message_id) - 10) || '-user' "
            "AND a.session_id = u.session_id WHERE a.session_id = ? AND a.sender = 'assistant' "
            "AND NOT EXISTS (SELECT 1 FROM pilot_exchanges p WHERE a.message_id = p.exchange_id || '-assistant') "
            "ORDER BY u.rowid", (session,),
        )
        exchanges.extend(dict(row, status="complete", sources=[], verified_results=[]) for row in legacy)
    exchanges.sort(key=lambda exchange: exchange["created_at"])
    return {**chat, "exchanges": exchanges}


def remove_chat(db, student, session):
    with db.get_connection() as conn:
        removed = conn.execute(
            "UPDATE chat_sessions SET removed_at = CURRENT_TIMESTAMP "
            "WHERE session_id = ? AND student_id = ? AND removed_at IS NULL", (session, student),
        )
        if removed.rowcount:
            audit(conn, "chat.remove", student, session, "success")
            return True
    return False

import logging
from typing import Any
import json
import queue
import threading
import weakref

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.access import assert_repo_access, is_uuid, upsert_user
from app.core.audit import audit_log
from app.core.database import SessionLocal, get_db
from app.core.inflight import ai_slots
from app.core.security import UserContext, get_current_user
from app.services.ai_service import AIService, contains_no_file_claim
from app.services.agent_service import AgentUnavailable, RepoAgentTools, history_from_memory, run_agent
from app.services.memory_service import (
    append_chat_message,
    build_memory_context,
    delete_repository_conversations,
    ensure_chat_conversation,
    extract_turn_memory_items,
    get_conversation_with_messages,
    list_conversations,
    upsert_memory_items,
)


from app.services.retrieval_service import (
    ChatQuery,
    _build_live_file_sources,
    _build_repo_overview_context,
    _build_requested_file_answer,
    _build_sources_from_pr_metadata,
    _code_intent_from_files,
    _extract_requested_file_path,
    _fetch_candidate_entries,
    _fetch_repo_overview_entries,
    _merge_sources,
    _resolve_requested_file,
)

router = APIRouter(prefix="/chat", tags=["chat"])
logger = logging.getLogger(__name__)


def _ensure_user_id(db: Session, current_user: UserContext) -> str:
    return str(upsert_user(db, current_user)["id"])


def _resolve_mode(query: str, mode: str | None) -> str:
    if mode and mode.strip().lower() in {"default", "repo_overview"}:
        return mode.strip().lower()

    normalized_query = query.strip().lower()
    overview_phrases = {
        "explain entire repo",
        "explain the entire repo",
        "repo overview",
        "project overview",
        "full repo overview",
        "explain repository",
    }
    if any(phrase in normalized_query for phrase in overview_phrases):
        return "repo_overview"
    if "entire repo" in normalized_query or "whole repo" in normalized_query:
        return "repo_overview"
    return "default"

@router.get("/conversations")
def list_chat_conversations(
    repo_id: str = Query(...),
    limit: int = Query(20, ge=1, le=100),
    current_user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    assert_repo_access(db, repo_id, current_user.sub)
    user_id = _ensure_user_id(db, current_user)
    db.commit()
    conversations = list_conversations(db, user_id=user_id, repo_id=repo_id, limit=limit)
    audit_log(
        "chat.conversations.listed",
        auth0_sub=current_user.sub,
        repo_id=repo_id,
        count=len(conversations),
    )
    return {"conversations": conversations}


@router.delete("/conversations")
def clear_chat_conversations(
    repo_id: str = Query(...),
    current_user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Clear all of the signed-in user's chats in one repository."""
    assert_repo_access(db, repo_id, current_user.sub)
    user_id = _ensure_user_id(db, current_user)
    deleted = delete_repository_conversations(db, user_id=user_id, repo_id=repo_id)
    db.commit()
    audit_log("chat.conversations.cleared", auth0_sub=current_user.sub, repo_id=repo_id, count=deleted)
    return {"deleted": deleted}


@router.get("/conversations/{conversation_id}")
def chat_conversation_detail(
    conversation_id: str,
    limit: int = Query(200, ge=1, le=800),
    current_user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not is_uuid(conversation_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")
    user_id = _ensure_user_id(db, current_user)
    db.commit()
    payload = get_conversation_with_messages(
        db,
        user_id=user_id,
        conversation_id=conversation_id,
        limit=limit,
    )
    if not payload:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")

    repo_id = str((payload.get("conversation") or {}).get("repo_id") or "")
    if not repo_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation repository not found")
    assert_repo_access(db, repo_id, current_user.sub)

    audit_log(
        "chat.conversation.detail",
        auth0_sub=current_user.sub,
        repo_id=repo_id,
        conversation_id=conversation_id,
        message_count=len(payload.get("messages") or []),
    )
    return payload


@router.post("/query")
def chat_query(
    payload: ChatQuery,
    current_user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    with ai_slots.hold(current_user.sub):
        return _chat_query(payload, current_user, db)


def _chat_query(payload: "ChatQuery", current_user: UserContext, db: Session) -> dict[str, Any]:
    """The classic (non-agent) answer. The stream's fallback calls this directly: it already holds a slot."""
    query_text = payload.query.strip()
    if not query_text:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Query cannot be empty")

    mode = _resolve_mode(query_text, payload.mode)
    repo_meta = assert_repo_access(db, payload.repo_id, current_user.sub)
    user_id = _ensure_user_id(db, current_user)
    db.commit()

    conversation: dict[str, Any] | None = None
    user_message_id: str | None = None
    memory_context: dict[str, Any] | None = None
    try:
        conversation = ensure_chat_conversation(
            db,
            user_id=user_id,
            repo_id=payload.repo_id,
            conversation_id=payload.conversation_id,
            seed_query=query_text,
        )
        user_message = append_chat_message(
            db,
            conversation_id=str(conversation.get("id") or ""),
            user_id=user_id,
            repo_id=payload.repo_id,
            role="user",
            content=query_text,
            mode=mode,
        )
        user_message_id = str(user_message.get("id") or "")
        db.commit()
        memory_context = build_memory_context(
            db,
            user_id=user_id,
            repo_id=payload.repo_id,
            conversation=conversation,
            query=query_text,
            exclude_message_ids=[user_message_id] if user_message_id else None,
            recent_limit=12,
            relevant_limit=8,
            memory_limit=16,
        )
    except Exception:
        db.rollback()
        logger.warning("Chat memory context unavailable; continuing without persisted memory", exc_info=True)
        conversation = conversation or {
            # Never the client-supplied id: ownership was not verified, so nothing may be written to it.
            "id": None,
            "repo_id": payload.repo_id,
            "title": None,
            "status": "active",
            "message_count": 0,
            "last_message_at": None,
        }
        memory_context = None

    entries = (
        _fetch_repo_overview_entries(db, payload.repo_id, limit=max(payload.limit, 18), as_of=payload.as_of)
        if mode == "repo_overview"
        else _fetch_candidate_entries(db, payload)
    )

    repo_overview_context = None
    metadata_sources: list[dict[str, Any]] = []
    if mode == "repo_overview":
        repo_overview_context = _build_repo_overview_context(db, payload.repo_id, current_user, repo_meta)
    elif not entries:
        # If knowledge enrichment rows are absent, still provide repository metadata
        # so chat can answer from PR-level context instead of returning empty.
        repo_overview_context = _build_repo_overview_context(
            db,
            payload.repo_id,
            current_user,
            repo_meta,
            include_live_inventory=False,
        )
        metadata_sources = _build_sources_from_pr_metadata(db, payload.repo_id, query_text, payload.limit)

    entry_ids = [row["id"] for row in entries]
    files = []
    if entry_ids:
        files = db.execute(
            text(
                """
                SELECT knowledge_entry_id, file_path, start_line, end_line, confidence
                FROM (
                    SELECT
                        knowledge_entry_id,
                        file_path,
                        start_line,
                        end_line,
                        confidence,
                        ROW_NUMBER() OVER (
                            PARTITION BY knowledge_entry_id
                            ORDER BY confidence DESC, file_path ASC
                        ) AS row_no
                    FROM file_mappings
                    WHERE knowledge_entry_id = ANY(:entry_ids)
                ) ranked
                WHERE row_no <= 8
                ORDER BY knowledge_entry_id, row_no
                """
            ),
            {"entry_ids": entry_ids},
        ).mappings().all()

    files_by_entry: dict[str, list[dict]] = {}
    for file_mapping in files:
        key = str(file_mapping["knowledge_entry_id"])
        files_by_entry.setdefault(key, []).append(
            {k: str(v) if hasattr(v, "hex") else v for k, v in dict(file_mapping).items()}
        )

    sources = []
    for entry in entries:
        entry_id = str(entry["id"])
        entry_files = files_by_entry.get(entry_id, [])
        summary_text = str(entry["summary"] or "")
        intent_text = str(entry["intent"] or "")
        derived_code_intent = _code_intent_from_files(entry.get("pr_title"), entry.get("github_pr_number"), entry_files)
        if derived_code_intent:
            if contains_no_file_claim(summary_text):
                summary_text = derived_code_intent
            if contains_no_file_claim(intent_text) or not intent_text.strip():
                intent_text = derived_code_intent

        sources.append(
            {
                "entry_id": entry_id,
                "pr_number": entry["github_pr_number"],
                "pr_title": entry["pr_title"],
                "pr_url": entry["pr_url"],
                "pr_created_at": entry.get("pr_created_at"),
                "pr_updated_at": entry.get("pr_updated_at"),
                "pr_merged_at": entry.get("pr_merged_at"),
                "summary": summary_text,
                "intent": intent_text,
                "files": entry_files,
                "rank": float(entry["rank"] or 0),
            }
        )

    if not sources and metadata_sources:
        sources = metadata_sources

    requested_file_path = _extract_requested_file_path(query_text)
    if requested_file_path:
        resolution = _resolve_requested_file(
            db,
            requested_file_path,
            current_user,
            repo_meta,
        )
        file_answer = _build_requested_file_answer(requested_file_path, resolution)
        sources = file_answer["sources"]
        ai_payload = {
            "answer": file_answer["answer"],
            "structured": file_answer["structured"],
        }
    else:
        live_file_sources = _build_live_file_sources(
            db,
            payload.repo_id,
            query_text,
            current_user,
            repo_meta,
            max_files=2,
            existing_sources=sources,
        )
        if live_file_sources:
            sources = _merge_sources(
                live_file_sources,
                sources,
                limit=max(12, max(payload.limit, 8) + len(live_file_sources)),
            )

        if not sources and not repo_overview_context:
            audit_log("chat.query.empty_context", auth0_sub=current_user.sub, repo_id=payload.repo_id, mode=mode)

        ai_service = AIService()
        ai_payload = ai_service.generate_chat_payload(query_text, sources, repo_overview_context, memory_context=memory_context)
    answer = str(ai_payload.get("answer") or "")
    answer_structured = ai_payload.get("structured")

    assistant_message_id: str | None = None
    if conversation and str(conversation.get("id") or "").strip():
        try:
            assistant_message = append_chat_message(
                db,
                conversation_id=str(conversation.get("id")),
                user_id=user_id,
                repo_id=payload.repo_id,
                role="assistant",
                content=answer,
                mode=mode,
                answer_structured=answer_structured if isinstance(answer_structured, dict) else None,
                sources=sources,
            )
            assistant_message_id = str(assistant_message.get("id") or "")

            memory_items = extract_turn_memory_items(
                query=query_text,
                answer=answer,
                structured=answer_structured if isinstance(answer_structured, dict) else None,
                sources=sources,
                repo_meta=repo_meta,
            )
            upsert_memory_items(
                db,
                user_id=user_id,
                repo_id=payload.repo_id,
                conversation_id=str(conversation.get("id")),
                source_message_id=assistant_message_id or user_message_id,
                memory_items=memory_items,
            )
            db.commit()
            refreshed_conversation = ensure_chat_conversation(
                db,
                user_id=user_id,
                repo_id=payload.repo_id,
                conversation_id=str(conversation.get("id")),
            )
            if refreshed_conversation:
                conversation = refreshed_conversation
        except Exception:
            db.rollback()
            logger.warning("Unable to persist assistant memory payload", exc_info=True)

    audit_log(
        "chat.query.completed",
        auth0_sub=current_user.sub,
        repo_id=payload.repo_id,
        source_count=len(sources),
        mode=mode,
        conversation_id=str((conversation or {}).get("id") or ""),
        memory_applied=bool(memory_context),
    )

    conversation_payload = _conversation_payload(conversation, payload.repo_id)

    return {
        "answer": answer,
        "answer_structured": answer_structured,
        "sources": sources,
        "mode": mode,
        "conversation_id": (conversation_payload or {}).get("id"),
        "conversation": conversation_payload,
        "memory_applied": bool(memory_context),
        "assistant_message_id": assistant_message_id,
    }


def _sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


def _conversation_payload(conversation: dict[str, Any] | None, repo_id: str) -> dict[str, Any] | None:
    if not conversation or not str(conversation.get("id") or "").strip():
        return None
    return {
        "id": str(conversation.get("id")),
        "repo_id": str(conversation.get("repo_id") or repo_id),
        "title": str(conversation.get("title") or "").strip() or "Conversation",
        "status": str(conversation.get("status") or "active"),
        "message_count": int(conversation.get("message_count") or 0),
        "last_message_at": conversation.get("last_message_at"),
    }


def _close_after(thread: threading.Thread | None, session, slot_id: str | None = None) -> None:
    """Close the stream's DB session, then free its answer slot, once the agent thread has stopped.

    No timeout: closing the session while the agent still uses it would hand a busy connection
    back to the pool. Runs on a daemon helper thread, so waiting here blocks nothing; a slot whose
    agent never ends still expires (inflight.SLOT_TTL_SECONDS).
    """
    try:
        if thread is not None:
            thread.join()
        session.close()
    finally:
        if slot_id is not None:
            ai_slots.release(slot_id)


class _StreamCancelled(Exception):
    """Raised inside the agent thread when the browser has gone away."""


def _cancellable_emit(outbox: "queue.Queue[tuple[str, dict[str, Any]] | None]", cancelled: threading.Event):
    """emit() for run_agent: stops the agent at its next event once the stream is cancelled."""

    def emit(name: str, data: dict[str, Any]) -> None:
        if cancelled.is_set():
            raise _StreamCancelled()
        outbox.put((name, data))

    return emit


@router.post("/stream")
def chat_stream(
    payload: ChatQuery,
    current_user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Agentic, streaming chat (Server-Sent Events).

    Events: ``meta`` (conversation), ``step`` (tool calls), ``note`` (working notes),
    ``token`` (answer text), ``legacy`` (full non-streamed answer when the agent is
    unavailable), ``done`` (sources + persisted ids), ``error``.
    """
    query_text = payload.query.strip()
    if not query_text:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Query cannot be empty")
    repo_meta = assert_repo_access(db, payload.repo_id, current_user.sub)
    user_id = _ensure_user_id(db, current_user)
    db.commit()
    mode = _resolve_mode(query_text, payload.mode)
    # Taken before the stream opens so a refusal is a plain 429; released when the stream ends.
    slot_id = ai_slots.acquire(current_user.sub)

    def generate():
        cancelled = threading.Event()
        thread: threading.Thread | None = None
        session = SessionLocal()
        try:
            if not AIService().can_use_gemini():
                legacy = _chat_query(payload, current_user, session)
                yield _sse("legacy", legacy)
                yield _sse("done", {"conversation": legacy.get("conversation"), "sources": legacy.get("sources", [])})
                return

            conversation: dict[str, Any] | None = None
            memory_context: dict[str, Any] | None = None
            try:
                conversation = ensure_chat_conversation(
                    session,
                    user_id=user_id,
                    repo_id=payload.repo_id,
                    conversation_id=payload.conversation_id,
                    seed_query=query_text,
                )
                session.commit()
                memory_context = build_memory_context(
                    session,
                    user_id=user_id,
                    repo_id=payload.repo_id,
                    conversation=conversation,
                    query=query_text,
                    recent_limit=10,
                    relevant_limit=4,
                    memory_limit=12,
                )
            except Exception:
                session.rollback()
                logger.warning("Chat memory unavailable for streaming chat", exc_info=True)

            yield _sse("meta", {"conversation": _conversation_payload(conversation, payload.repo_id), "mode": mode, "as_of": payload.as_of})

            tools = RepoAgentTools(session, repo_meta, current_user, as_of=payload.as_of)
            history, memory_note = history_from_memory(memory_context)

            # The agent emits events synchronously from a worker thread; the generator
            # drains them as they arrive so tokens reach the browser immediately.
            outbox: "queue.Queue[tuple[str, dict[str, Any]] | None]" = queue.Queue()
            outcome: dict[str, Any] = {}

            def _worker() -> None:
                try:
                    outcome["result"] = run_agent(
                        query_text,
                        tools=tools,
                        history=history,
                        memory_note=memory_note,
                        emit=_cancellable_emit(outbox, cancelled),
                    )
                except AgentUnavailable as exc:
                    outcome["unavailable"] = str(exc)
                except _StreamCancelled:
                    outcome["cancelled"] = True
                except Exception as exc:  # pragma: no cover - defensive
                    logger.exception("Agent crashed")
                    outcome["crashed"] = str(exc)
                finally:
                    outbox.put(None)

            thread = threading.Thread(target=_worker, daemon=True)
            thread.start()
            while True:
                item = outbox.get()
                if item is None:
                    break
                yield _sse(item[0], item[1])
            thread.join(timeout=1)

            if "unavailable" in outcome or "crashed" in outcome:
                # Nothing was produced: answer with the original pipeline instead.
                fallback_payload = payload.model_copy(
                    update={"conversation_id": str((conversation or {}).get("id") or "") or payload.conversation_id}
                )
                legacy = _chat_query(fallback_payload, current_user, session)
                yield _sse("legacy", legacy)
                yield _sse("done", {"conversation": legacy.get("conversation"), "sources": legacy.get("sources", [])})
                return

            result = outcome.get("result") or {"answer": "", "trace": []}
            answer = result["answer"] or "I couldn't find enough evidence to answer that."
            sources = sorted(tools.sources.values(), key=lambda item: float(item.get("rank") or 0), reverse=True)[:16]
            structured = {"format": "markdown", "summary": answer[:400], "trace": result["trace"], "as_of": payload.as_of}

            assistant_message_id = None
            if conversation and str(conversation.get("id") or "").strip():
                try:
                    append_chat_message(
                        session,
                        conversation_id=str(conversation["id"]),
                        user_id=user_id,
                        repo_id=payload.repo_id,
                        role="user",
                        content=query_text,
                        mode=mode,
                    )
                    assistant = append_chat_message(
                        session,
                        conversation_id=str(conversation["id"]),
                        user_id=user_id,
                        repo_id=payload.repo_id,
                        role="assistant",
                        content=answer,
                        mode=mode,
                        answer_structured=structured,
                        sources=sources,
                    )
                    assistant_message_id = str(assistant.get("id") or "")
                    upsert_memory_items(
                        session,
                        user_id=user_id,
                        repo_id=payload.repo_id,
                        conversation_id=str(conversation["id"]),
                        source_message_id=assistant_message_id,
                        memory_items=extract_turn_memory_items(
                            query=query_text, answer=answer, structured=None, sources=sources, repo_meta=repo_meta
                        ),
                    )
                    session.commit()
                    conversation = ensure_chat_conversation(
                        session, user_id=user_id, repo_id=payload.repo_id, conversation_id=str(conversation["id"])
                    ) or conversation
                except Exception:
                    session.rollback()
                    logger.warning("Unable to persist streamed chat turn", exc_info=True)

            audit_log(
                "chat.stream.completed",
                auth0_sub=current_user.sub,
                repo_id=payload.repo_id,
                tool_calls=len(result["trace"]),
                source_count=len(sources),
            )
            yield _sse(
                "done",
                {
                    "conversation": _conversation_payload(conversation, payload.repo_id),
                    "sources": sources,
                    "trace": result["trace"],
                    "answer": answer,
                    "assistant_message_id": assistant_message_id,
                },
            )
        except Exception:
            logger.exception("Streaming chat failed")
            yield _sse("error", {"message": "Something went wrong while answering. Please try again."})
        finally:
            # The browser may have disconnected mid-answer: stop the agent (no more Gemini calls)
            # and let it finish with the session before the session is closed under it.
            # Starlette does not close this generator itself, so this block can run on the event-loop
            # thread: never wait there. If the agent is still mid-call, a helper thread waits for it.
            cancelled.set()
            # Always on a helper thread: session.close() can block on a hung connection, and this
            # block may be running on the event loop. The slot stays taken until the agent really
            # stops, so abort-and-retry cannot run more agents at once than the cap allows.
            threading.Thread(target=_close_after, args=(thread, session, slot_id), daemon=True).start()

    stream = generate()
    # If the browser leaves before the first chunk, the generator never starts and its finally
    # never runs: free the slot when the generator object is collected instead.
    weakref.finalize(stream, ai_slots.release, slot_id)
    return StreamingResponse(
        stream,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )



class FeedbackRequest(BaseModel):
    rating: int = Field(ge=-1, le=1)
    reason: str | None = Field(default=None, max_length=500)


@router.post("/messages/{message_id}/feedback")
def chat_message_feedback(
    message_id: str,
    payload: FeedbackRequest,
    current_user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Rate an assistant answer (1 helpful, -1 not helpful, 0 clears the rating)."""
    if not is_uuid(message_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Message not found")
    user_id = _ensure_user_id(db, current_user)
    message = db.execute(
        text(
            """
            SELECT id, repo_id FROM chat_messages
            WHERE id = CAST(:id AS uuid) AND user_id = :user_id AND role = 'assistant'
            """
        ),
        {"id": message_id, "user_id": user_id},
    ).mappings().first()
    if not message:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Message not found")
    if payload.rating == 0:
        db.execute(
            text("DELETE FROM chat_feedback WHERE message_id = CAST(:id AS uuid) AND user_id = :user_id"),
            {"id": message_id, "user_id": user_id},
        )
    else:
        db.execute(
            text(
                """
                INSERT INTO chat_feedback (message_id, user_id, repo_id, rating, reason)
                VALUES (CAST(:id AS uuid), :user_id, :repo_id, :rating, :reason)
                ON CONFLICT (message_id, user_id)
                DO UPDATE SET rating = EXCLUDED.rating, reason = EXCLUDED.reason, updated_at = NOW()
                """
            ),
            {"id": message_id, "user_id": user_id, "repo_id": str(message["repo_id"]), "rating": payload.rating, "reason": payload.reason},
        )
    db.commit()
    audit_log("chat.feedback", auth0_sub=current_user.sub, message_id=message_id, rating=payload.rating)
    return {"status": "ok", "rating": payload.rating}

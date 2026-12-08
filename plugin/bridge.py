"""JSON bridge between the dsh-memory-local Host plugin and the Python memory engine.

The Host half speaks one protocol: a command, a vault path, and one JSON object on
stdin; one JSON object on stdout.  Keeping the graph traversal, status filtering, and
the read-modify-write of a checkpoint note in Python means the plugin uses the same
vault boundary as the CLI and MCP adapter instead of reimplementing Markdown writes.

The module deliberately imports only ``memory`` (and the standard library).  It runs
under the interpreter configured on the Host side, with ``PYTHONPATH`` pointing at the
memory package's ``src`` directory when the package is not installed.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from memory import vault as notes
from memory.api.tools import (
    note_delete,
    note_doctor,
    note_edit,
    note_read,
    note_reindex,
    note_search,
    note_write,
)
from memory.archive import catalog as archive_catalog
from memory.archive import document as archive_document
from memory.archive import paths as archive_paths
from memory.archive import pending as archive_pending
from memory.archive import project as archive_project
from memory.archive import readme as archive_readme
from memory.archive import writer as archive_writer
from memory.archive.errors import ArchiveConflict
from memory.markdown.parser import split_frontmatter
from memory.index.project import iter_markdown_files
from memory.retrieval.context import build_context
from memory.retrieval.query import SearchItemType, SearchQuery, parse_since
from memory.retrieval.search import search as run_search
from memory.retrieval.timeline import recent_changes
from memory.store.db import connect, index_path
from memory.store.projects import (
    ROOT_PROJECT,
    ProjectLayout,
    config_path,
    load_layout,
    project_id_by_name,
)
from memory.store.settings import read_settings, write_settings
from memory.stdio import utf8_when_redirected
from memory.vault import atomic_write

DONE_WORDS = re.compile(
    r"(?i)(?:^|\b)(?:done|complete|completed|closed|cancelled|canceled|archived)(?:\b|$)"
    r"|(?<!未)(?:已完成|完成|关闭|取消|归档)"
)
DONE_NOTE_TYPES = {"done", "completed", "archive", "archived", "closed"}
STATUS_CATEGORIES = {"status", "state"}
CHECKPOINT_MARKER = re.compile(r"<!--\s*dsh-memory-local:seq=(\d+)\s*-->")
CHECKPOINT_SECTION = "Checkpoints"


def _utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _json_default(value: Any) -> Any:
    if isinstance(value, Path):
        return str(value)
    return str(value)


def _tags(value: Any) -> list[str]:
    if not value:
        return []
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    return [str(part).strip() for part in value if str(part).strip()]


def _metadata(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    return {}


def _decode_json(value: Any) -> Any:
    if not isinstance(value, str) or not value:
        return {}
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return {}


def _is_done_text(value: Any) -> bool:
    text = str(value or "").strip()
    if not text:
        return False
    if re.search(r"(?i)\bnot\s+(?:done|completed?|closed)\b", text):
        return False
    return bool(DONE_WORDS.search(text))


def _is_done(connection, entity_id: int, note_type: str, metadata: dict[str, Any]) -> bool:
    """A task is inactive when the note says so, in the way a task note naturally can."""
    if (note_type or "").strip().lower() in DONE_NOTE_TYPES:
        return True
    status = str(metadata.get("status") or "").strip()
    if status and _is_done_text(status):
        return True

    rows = connection.execute(
        "SELECT category, content FROM observation WHERE entity_id = ? ORDER BY ord",
        (entity_id,),
    ).fetchall()
    statuses = [
        str(row["content"] or "")
        for row in rows
        if str(row["category"] or "").strip().lower() in STATUS_CATEGORIES
    ]
    return bool(statuses and _is_done_text(statuses[-1]))


def _observation_payload(connection, entity_id: int, categories: set[str]) -> list[dict[str, Any]]:
    rows = connection.execute(
        "SELECT category, content, context, tags FROM observation "
        "WHERE entity_id = ? ORDER BY ord",
        (entity_id,),
    ).fetchall()
    selected = [
        row
        for row in rows
        if str(row["category"] or "").strip().lower() in categories
    ]
    # Every status line is useful for reading a task's state; keep the last one.
    statuses = [
        row
        for row in rows
        if str(row["category"] or "").strip().lower() in STATUS_CATEGORIES
    ]
    if statuses:
        selected.append(statuses[-1])
    # A note typed `task`/`plan` may describe itself with ordinary observations
    # only; keep the first few so the briefing has something to show.
    if not selected:
        selected = list(rows[:4])
    return [
        {
            "category": str(row["category"]),
            "content": str(row["content"]),
            "context": row["context"],
            "tags": _decode_json(row["tags"]) or [],
        }
        for row in selected[:6]
    ]


def _active_tasks(
    connection,
    *,
    categories: list[str],
    note_types: list[str],
    limit: int,
    project_ids: tuple[int, ...] | None = None,
) -> list[dict[str, Any]]:
    wanted = {category.strip().lower() for category in categories if category.strip()}
    typed = {note_type.strip().lower() for note_type in note_types if note_type.strip()}
    hits = run_search(
        connection,
        SearchQuery(
            item_types=(SearchItemType.OBSERVATIONS,),
            categories=tuple(sorted(wanted)),
            limit=max(limit * 4, 32),
            project_ids=project_ids,
        ),
    )

    grouped: dict[int, list[Any]] = {}
    for hit in hits:
        grouped.setdefault(hit.entity_id, []).append(hit)
    if typed:
        typed_hits = run_search(
            connection,
            SearchQuery(
                item_types=(SearchItemType.NOTES,),
                note_types=tuple(sorted(typed)),
                limit=max(limit * 4, 32),
                project_ids=project_ids,
            ),
        )
        for hit in typed_hits:
            grouped.setdefault(hit.entity_id, [])

    tasks: list[dict[str, Any]] = []
    for entity_id in grouped:
        row = connection.execute(
            "SELECT id, file_path, permalink, title, note_type, metadata, updated_at "
            "FROM entity WHERE id = ?",
            (entity_id,),
        ).fetchone()
        if row is None:
            continue
        note_type = str(row["note_type"] or "").strip().lower()
        if note_type not in typed and not grouped[entity_id]:
            continue
        metadata = _decode_json(row["metadata"])
        if _is_done(connection, entity_id, note_type, metadata):
            continue
        observations = _observation_payload(connection, entity_id, wanted)
        tasks.append(
            {
                "file_path": row["file_path"],
                "permalink": row["permalink"],
                "title": row["title"],
                "note_type": row["note_type"],
                "updated_at": row["updated_at"],
                "observations": observations,
            }
        )

    tasks.sort(key=lambda item: str(item["updated_at"]), reverse=True)
    return tasks[:limit]


def _graph(connection, vault: Path, tasks: list[dict[str, Any]], *, depth: int, related: int) -> list[dict[str, Any]]:
    graphs: list[dict[str, Any]] = []
    for task in tasks:
        try:
            payload = build_context(
                connection,
                vault,
                str(task["file_path"]),
                depth=depth,
                max_related=related,
            )
        except (LookupError, ValueError):
            continue
        graphs.append(
            {
                "root": task["file_path"],
                "title": task["title"],
                "related": [
                    {
                        "file_path": item["file_path"],
                        "title": item["title"],
                        "permalink": item["permalink"],
                        "relation_type": item["relation_type"],
                        "direction": item["direction"],
                        "depth": item["depth"],
                    }
                    for item in payload["related"]
                ],
                "dangling": [
                    {
                        "relation_type": item["relation_type"],
                        "to_name": item["to_name"],
                    }
                    for item in payload["dangling"]
                ],
            }
        )
    return graphs


def _last_checkpoint_summary(body: str, limit: int = 3) -> str:
    """A compact recap of the newest checkpoint section.

    The briefing carries this text so a session can recover the previous turn's
    shape even when the model's file tools cannot read the vault directory.
    """
    blocks = re.split(r"^### ", body or "", flags=re.MULTILINE)
    section = blocks[-1] if len(blocks) > 1 else body
    useful = []
    for line in section.splitlines():
        stripped = line.strip()
        if not stripped.startswith("- ["):
            continue
        if re.match(r"- \[(?:轮次|turn)\]", stripped):
            continue
        useful.append(stripped)
        if len(useful) >= limit:
            break
    text = "；".join(useful)
    return text if len(text) <= 500 else f"{text[:499]}…"


def _recent_checkpoints(vault: Path, limit: int) -> list[dict[str, Any]]:
    """The newest session-continuity notes, newest first.

    Checkpoints are excluded from the ordinary recent-work feed so a turn's
    bookkeeping cannot crowd out real notes.  They still need to reach the next
    session, so the briefing carries a small dedicated list and a recap of the
    latest section.
    """
    connection = connect(index_path(vault))
    try:
        rows = connection.execute(
            "SELECT file_path, permalink, title, updated_at FROM entity "
            "WHERE note_type = 'session' ORDER BY updated_at DESC LIMIT ?",
            (max(1, limit),),
        ).fetchall()
    finally:
        connection.close()

    checkpoints: list[dict[str, Any]] = []
    for row in rows:
        summary = ""
        try:
            # The newest section lives at the end; a bounded tail keeps session
            # start cheap even when one session note has grown for a long time.
            text = (vault / str(row["file_path"])).read_text(encoding="utf-8")
            summary = _last_checkpoint_summary(text[-20000:])
        except Exception:  # noqa: BLE001 - a missing recap must not hide the note
            summary = ""
        checkpoints.append(
            {
                "file_path": row["file_path"],
                "permalink": row["permalink"],
                "title": row["title"],
                "updated_at": row["updated_at"],
                "summary": summary,
            }
        )
    return checkpoints


def _recall_layout(vault: Path) -> ProjectLayout:
    """The layout the plugin reads the vault with.

    The plugin writes checkpoints to ``sessions/`` and captures to ``captures/``. Under the
    bare default rule each of those is its own project, so a briefing that searched for
    tasks would never see a checkpoint and a checkpoint would never link to the note it
    belongs to. They are tooling directories, not knowledge boundaries, so the briefing
    reads the vault as one project.

    A ``config.toml`` that already merges the directories wins outright: it is the user's
    answer to this same question, and overriding it here would make the plugin the authority
    on where knowledge is filed.

    The merge is *written* to ``config.toml`` rather than applied only at read time. The
    layout decides which project a note's rows belong to, and those rows are written by
    ``reindex_vault``; a briefing that read with a merge the index never wrote would filter
    on a project id nothing is filed under.
    """
    configured = load_layout(vault)
    if configured.groups:
        return configured
    directories = sorted(
        {
            path.split("/", 1)[0]
            for path in iter_markdown_files(vault)
            if "/" in path
        }
    )
    merged = [
        name for name in ("notes", "sessions", "captures") if name in directories
    ]
    # One directory is already one project; merging it would only rename it to the root
    # project and change how its notes are addressed. There is nothing to join, so the
    # default rule stands.
    if len(merged) < 2:
        return configured
    layout = ProjectLayout(groups={ROOT_PROJECT: tuple(merged)})
    _remember_layout(vault, layout)
    return layout


def _remember_layout(vault: Path, layout: ProjectLayout) -> None:
    """Record the merged layout so indexing files notes the way the briefing reads them."""
    path = config_path(vault)
    prefixes = layout.groups.get(ROOT_PROJECT)
    if not prefixes or path.exists():
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        rendered = "[projects]\n{} = [{}]\n".format(
            _toml_key(ROOT_PROJECT),
            ", ".join(f'"{prefix}"' for prefix in prefixes),
        )
        atomic_write(path, rendered.encode("utf-8"))
    except OSError:
        # A vault that cannot record the merge still gets a briefing; it just reads every
        # project, which is the pre-project behaviour and never wrong, only broader.
        return


def _toml_key(name: str) -> str:
    """Quote a TOML key, including the empty one standing for the vault root."""
    return f'"{name}"'


def _recall_scope(connection, vault: Path) -> tuple[int, ...] | None:
    """The project ids a briefing may read, resolved through the plugin's layout.

    Returns ``None`` (every project) when the merged layout found nothing to merge, so a
    vault the plugin cannot classify still produces a briefing rather than an empty one.
    """
    layout = _recall_layout(vault)
    if not layout.groups:
        return None
    project_id = project_id_by_name(connection, ROOT_PROJECT)
    if project_id is None:
        return None
    return (project_id,)


def command_recall(vault: Path, payload: dict[str, Any]) -> dict[str, Any]:
    since = payload.get("since") or "14d"
    categories = _tags(payload.get("active_categories")) or ["goal", "task", "next", "todo", "open"]
    note_types = _tags(payload.get("active_note_types")) or ["task", "plan"]
    active_limit = max(1, int(payload.get("active_limit") or 6))
    recent_limit = max(1, int(payload.get("recent_limit") or 12))
    context_roots = max(0, int(payload.get("context_roots") or 3))
    context_depth = max(0, min(5, int(payload.get("context_depth") or 1)))
    context_related = max(1, int(payload.get("context_related") or 4))
    checkpoint_setting = payload.get("checkpoint_limit")
    checkpoint_limit = 3 if checkpoint_setting is None else max(0, int(checkpoint_setting))

    connection = connect(index_path(vault))
    try:
        scope = _recall_scope(connection, vault)
        active = _active_tasks(
            connection,
            categories=categories,
            note_types=note_types,
            limit=active_limit,
            project_ids=scope,
        )
        graphs = _graph(
            connection,
            vault,
            active[:context_roots],
            depth=context_depth,
            related=context_related,
        )
        recent = recent_changes(
            connection,
            since=parse_since(since),
            limit=recent_limit,
            project_ids=scope,
        )
        checkpoints = _recent_checkpoints(vault, checkpoint_limit) if checkpoint_limit else []
    finally:
        connection.close()

    return {
        "vault": str(vault),
        "generated_at": _utc_now(),
        "since": since,
        "active_tasks": active,
        "graph": graphs,
        "recent": recent,
        "checkpoints": checkpoints,
        "stats": {
            "active_tasks": len(active),
            "recent": len(recent),
            "graph_roots": len(graphs),
            "checkpoints": len(checkpoints),
        },
    }


def _last_checkpoint_seq(body: str) -> int:
    """Read the highest capture watermark outside fenced code blocks.

    Transcript text is fenced, and a conversation can quote a marker-looking
    string.  Only real marker lines advance the watermark, so a quoted comment
    cannot make every later checkpoint look like a duplicate.  Fences are
    matched by character and length, so a shorter fence inside a longer one is
    content rather than a close.
    """
    highest = -1
    fence_char: str | None = None
    fence_length = 0
    for line in (body or "").splitlines():
        stripped = line.strip()
        fence = re.match(r"^(`{3,}|~{3,})", stripped)
        if fence_char is None:
            if fence is not None:
                fence_char = fence.group(1)[0]
                fence_length = len(fence.group(1))
                continue
        else:
            if (fence is not None
                    and fence.group(1)[0] == fence_char
                    and len(fence.group(1)) >= fence_length
                    and stripped[len(fence.group(1)):].strip() == ""):
                fence_char = None
                fence_length = 0
                continue
            continue
        for match in CHECKPOINT_MARKER.finditer(line):
            highest = max(highest, int(match.group(1)))
    return highest


def _checkpoint_content(header: str, section: str) -> str:
    return f"{header.rstrip()}\n\n## {CHECKPOINT_SECTION}\n\n{section.rstrip()}\n"


def _append_section(body: str, section: str) -> str:
    return f"{body.rstrip()}\n\n## {CHECKPOINT_SECTION}\n\n{section.rstrip()}\n"


def command_append_checkpoint(vault: Path, payload: dict[str, Any]) -> dict[str, Any]:
    path = str(payload.get("path") or "").strip().replace("\\", "/").strip("/")
    header = str(payload.get("header") or "").strip()
    section = str(payload.get("section") or "").strip()
    title = str(payload.get("title") or "").strip()
    note_type = str(payload.get("note_type") or "session").strip() or "session"
    tags = _tags(payload.get("tags")) or ["dsh-memory-local", "session"]
    metadata = _metadata(payload.get("metadata"))
    seq = int(payload.get("seq") or 0)

    if not path:
        raise ValueError("append-checkpoint requires a path")
    if not section:
        raise ValueError("append-checkpoint requires a section body")

    last_error: Exception | None = None
    for _attempt in range(3):
        try:
            existing = note_read(vault, path)
        except notes.NoteNotFound:
            try:
                result = note_write(
                    vault,
                    content=_checkpoint_content(header, section),
                    identifier=path,
                    title=title or None,
                    note_type=note_type,
                    tags=tags,
                    metadata=metadata,
                    overwrite=False,
                )
            except notes.NoteExists:
                # A file exists on disk but was never projected. Index it first so
                # the next pass appends to the existing note instead of replacing it.
                note_reindex(vault)
                continue
            return {
                "status": "created",
                "file_path": result["file_path"],
                "permalink": result["permalink"],
                "checksum": result["checksum"],
                "last_seq": seq,
            }

        body = str(existing.get("body") or "")
        previous_seq = _last_checkpoint_seq(body)
        if previous_seq >= seq:
            return {
                "status": "skipped",
                "file_path": existing["file_path"],
                "permalink": existing["permalink"],
                "checksum": existing["checksum"],
                "last_seq": previous_seq,
            }

        try:
            edited = note_edit(
                vault,
                path,
                section=CHECKPOINT_SECTION,
                content=section,
                mode="append",
                expected_checksum=existing["checksum"],
            )
        except notes.ChecksumConflict as error:
            # A manual edit can leave the projection's checksum stale. Re-index so
            # the next read compares the file's current bytes, then retry.
            last_error = error
            note_reindex(vault)
            continue
        except notes.NoteNotFound as error:
            last_error = error
            continue
        except notes.NoteContentError:
            # A human removed or renamed the section. Rewriting the body keeps the
            # checkpoint history and restores the section without touching frontmatter.
            note_reindex(vault)
            fresh = note_read(vault, path)
            rewritten = note_write(
                vault,
                content=_append_section(str(fresh.get("body") or ""), section),
                identifier=path,
                title=title or None,
                note_type=note_type,
                tags=tags,
                metadata=metadata,
                overwrite=True,
                expected_checksum=fresh["checksum"],
            )
            return {
                "status": "rewritten",
                "file_path": rewritten["file_path"],
                "permalink": rewritten["permalink"],
                "checksum": rewritten["checksum"],
                "last_seq": seq,
            }
        else:
            return {
                "status": "appended",
                "file_path": edited["file_path"],
                "permalink": edited["permalink"],
                "checksum": edited["checksum"],
                "last_seq": seq,
            }

    raise notes.ChecksumConflict(
        "checkpoint note kept changing; re-read it and retry",
        expected=str(payload.get("checksum") or ""),
        actual="",
    ) from last_error


def command_capture(vault: Path, payload: dict[str, Any]) -> dict[str, Any]:
    path = str(payload.get("path") or "").strip().replace("\\", "/").strip("/")
    title = str(payload.get("title") or "").strip()
    content = str(payload.get("content") or "").strip()
    note_type = str(payload.get("note_type") or "capture").strip() or "capture"
    tags = _tags(payload.get("tags")) or ["capture", "dsh-memory-local"]
    metadata = _metadata(payload.get("metadata"))

    if not path:
        raise ValueError("capture requires a path")
    if not content:
        raise ValueError("capture requires content")

    for attempt in range(6):
        candidate = path
        if attempt:
            stem = path[:-3] if path.endswith(".md") else path
            candidate = f"{stem}-{attempt + 1}.md"
        try:
            result = note_write(
                vault,
                content=content,
                identifier=candidate,
                title=title or None,
                note_type=note_type,
                tags=tags,
                metadata=metadata,
                overwrite=False,
            )
        except notes.NoteExists:
            continue
        return {
            "status": "created",
            "file_path": result["file_path"],
            "permalink": result["permalink"],
            "checksum": result["checksum"],
        }
    raise notes.NoteExists(f"could not find a free capture path near {path!r}")


def command_read(vault: Path, payload: dict[str, Any]) -> dict[str, Any]:
    identifier = str(payload.get("identifier") or "").strip()
    if not identifier:
        raise ValueError("read requires an identifier")
    return note_read(vault, identifier)


def command_search(vault: Path, payload: dict[str, Any]) -> dict[str, Any]:
    return note_search(
        vault,
        query=payload.get("query"),
        mode=str(payload.get("mode") or "text"),
        items=_tags(payload.get("items")) or None,
        note_types=_tags(payload.get("note_types")) or None,
        categories=_tags(payload.get("categories")) or None,
        since=payload.get("since"),
        limit=max(1, int(payload.get("limit") or 10)),
        offset=max(0, int(payload.get("offset") or 0)),
    )


def command_reindex(vault: Path, payload: dict[str, Any]) -> dict[str, Any]:
    return note_reindex(vault, prune=bool(payload.get("prune", True)))


def command_doctor(vault: Path, payload: dict[str, Any]) -> dict[str, Any]:
    return note_doctor(vault, verify=bool(payload.get("verify", False)))


def _safe_vault_path(vault: Path, relative: str) -> Path:
    cleaned = str(relative or "").replace("\\", "/").strip("/")
    if not cleaned:
        raise ValueError("path must not be empty")
    target = (vault / cleaned).resolve()
    if not target.is_relative_to(vault.resolve()):
        raise ValueError("path escapes the vault")
    return target


def command_read_note(vault: Path, payload: dict[str, Any]) -> dict[str, Any]:
    """Read one note without treating a missing note as a command failure.

    ``body`` is returned without frontmatter, so the settings editor can save
    the body back through ``note_write`` and let the engine preserve metadata.
    """
    identifier = str(payload.get("identifier") or "").strip()
    if not identifier:
        raise ValueError("read-note requires an identifier")
    try:
        note = note_read(vault, identifier)
    except notes.NoteNotFound:
        return {"exists": False}
    _, body = split_frontmatter(str(note.get("body") or ""))
    return {"exists": True, **note, "body": body}


def command_read_file(vault: Path, payload: dict[str, Any]) -> dict[str, Any]:
    """Read a raw vault file; used for profile/instruction files before projection."""
    target = _safe_vault_path(vault, str(payload.get("path") or ""))
    if not target.exists() or not target.is_file():
        return {"exists": False, "content": ""}
    content = target.read_text(encoding="utf-8")
    if bool(payload.get("strip_frontmatter", False)):
        _, content = split_frontmatter(content)
    return {
        "exists": True,
        "content": content,
        "path": target.relative_to(vault.resolve()).as_posix(),
    }


def command_write(vault: Path, payload: dict[str, Any]) -> dict[str, Any]:
    """Create or replace one note through the engine's write boundary."""
    identifier = str(payload.get("identifier") or "").strip()
    if not identifier:
        raise ValueError("write requires an identifier")
    if ".." in identifier.replace("\\", "/").split("/"):
        raise ValueError("identifier escapes the vault")
    content = str(payload.get("content") or "")
    metadata = _metadata(payload.get("metadata"))
    tags = _tags(payload.get("tags"))
    return note_write(
        vault,
        content=content,
        identifier=identifier,
        title=str(payload.get("title") or "") or None,
        note_type=str(payload.get("note_type") or "") or None,
        tags=tags or None,
        metadata=metadata or None,
        overwrite=bool(payload.get("overwrite", False)),
        expected_checksum=payload.get("expected_checksum") or None,
    )


def command_delete(vault: Path, payload: dict[str, Any]) -> dict[str, Any]:
    identifier = str(payload.get("identifier") or "").strip()
    if not identifier:
        raise ValueError("delete requires an identifier")
    return note_delete(vault, identifier, keep_file=bool(payload.get("keep_file", False)))


def command_list_notes(vault: Path, payload: dict[str, Any]) -> dict[str, Any]:
    query = str(payload.get("query") or "").strip()
    exclude = [
        str(item).replace("\\", "/").strip("/")
        for item in (payload.get("exclude_paths") or [])
        if str(item).strip()
    ]
    limit = max(1, min(200, int(payload.get("limit") or 50)))
    offset = max(0, int(payload.get("offset") or 0))
    connection = connect(index_path(vault))
    try:
        conditions = []
        params: dict[str, Any] = {}
        if query:
            conditions.append(
                "(file_path LIKE :like OR title LIKE :like OR id IN "
                "(SELECT entity_id FROM search_row WHERE snippet LIKE :like))"
            )
            params["like"] = f"%{query}%"
        if exclude:
            placeholders = ", ".join(f":ex_{index}" for index in range(len(exclude)))
            for index, value in enumerate(exclude):
                params[f"ex_{index}"] = value
            conditions.append(f"file_path NOT IN ({placeholders})")
        where = f" WHERE {' AND '.join(conditions)}" if conditions else ""
        total = int(
            connection.execute(f"SELECT COUNT(*) AS n FROM entity{where}", params).fetchone()["n"]
        )
        rows = connection.execute(
            "SELECT id, file_path, permalink, title, note_type, updated_at "
            f"FROM entity{where} ORDER BY updated_at DESC LIMIT :limit OFFSET :offset",
            {**params, "limit": limit, "offset": offset},
        ).fetchall()
    finally:
        connection.close()
    return {
        "items": [
            {
                "id": int(row["id"]),
                "file_path": row["file_path"],
                "permalink": row["permalink"],
                "title": row["title"],
                "note_type": row["note_type"],
                "updated_at": row["updated_at"],
            }
            for row in rows
        ],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


def command_graph(vault: Path, payload: dict[str, Any]) -> dict[str, Any]:
    limit = max(10, min(400, int(payload.get("limit") or 180)))
    connection = connect(index_path(vault))
    try:
        total = int(connection.execute("SELECT COUNT(*) AS n FROM entity").fetchone()["n"])
        rows = connection.execute(
            "SELECT id, file_path, permalink, title, note_type, updated_at "
            "FROM entity ORDER BY updated_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        ids = {int(row["id"]) for row in rows}
        relations = connection.execute(
            "SELECT from_id, to_id, to_name, relation_type FROM relation ORDER BY ord"
        ).fetchall()
    finally:
        connection.close()

    edges = []
    for relation in relations:
        source = int(relation["from_id"])
        if source not in ids:
            continue
        target = relation["to_id"]
        if target is not None and int(target) not in ids:
            continue
        edges.append(
            {
                "from": source,
                "to": int(target) if target is not None else None,
                "toName": relation["to_name"],
                "type": relation["relation_type"],
            }
        )

    return {
        "nodes": [
            {
                "id": int(row["id"]),
                "file_path": row["file_path"],
                "permalink": row["permalink"],
                "title": row["title"],
                "note_type": row["note_type"],
                "updated_at": row["updated_at"],
            }
            for row in rows
        ],
        "edges": edges,
        "total": total,
        "truncated": total > len(rows),
    }


def command_overview(vault: Path, payload: dict[str, Any]) -> dict[str, Any]:
    connection = connect(index_path(vault))
    try:
        counts = {
            "notes": int(connection.execute("SELECT COUNT(*) AS n FROM entity").fetchone()["n"]),
            "observations": int(
                connection.execute("SELECT COUNT(*) AS n FROM observation").fetchone()["n"]
            ),
            "relations": int(
                connection.execute("SELECT COUNT(*) AS n FROM relation").fetchone()["n"]
            ),
            "unresolved": int(
                connection.execute(
                    "SELECT COUNT(*) AS n FROM relation WHERE to_id IS NULL"
                ).fetchone()["n"]
            ),
        }
        type_rows = connection.execute(
            "SELECT note_type, COUNT(*) AS n FROM entity GROUP BY note_type ORDER BY n DESC"
        ).fetchall()
    finally:
        connection.close()
    return {
        "vault": str(vault),
        "counts": counts,
        "note_types": {str(row["note_type"]): int(row["n"]) for row in type_rows},
        "profile_exists": (vault / "user.md").exists(),
        "instructions_exists": (vault / "instructions.md").exists(),
    }


# --- Project archive ---------------------------------------------------------------
#
# Three commands, one step each: journal a turn, ask what a merge would read, apply the
# result. The model call stays on the Host side, so this stays a deterministic boundary --
# it decides what may change on disk, never what the text says.


def _archive_project(payload: dict[str, Any]) -> Path:
    raw = str(payload.get("project") or "").strip()
    if not raw:
        raise ValueError("archive commands require a project directory")
    return Path(raw).expanduser().resolve()


def _archive_session(payload: dict[str, Any]) -> str:
    session_id = str(payload.get("session_id") or "").strip()
    if not session_id:
        raise ValueError("archive commands require a session_id")
    return session_id


def _archive_day(payload: dict[str, Any]) -> date:
    raw = str(payload.get("day") or "").strip()
    if not raw:
        return datetime.now(UTC).astimezone().date()
    return date.fromisoformat(raw)


def command_settings_read(vault: Path, payload: dict[str, Any]) -> dict[str, Any]:
    """The plugin's recorded choices: machine state beside the index, not vault notes."""
    return {"settings": read_settings(vault)}


def command_settings_write(vault: Path, payload: dict[str, Any]) -> dict[str, Any]:
    """Merge a patch; a null value removes a key, which is how a choice is unset."""
    patch = payload.get("settings")
    if not isinstance(patch, dict) or not patch:
        raise ValueError("settings-write requires a non-empty settings object")
    return {"settings": write_settings(vault, patch)}


def command_archive_append(vault: Path | None, payload: dict[str, Any]) -> dict[str, Any]:
    """Journal one turn before anything has summarized it.

    Cheap and model-free on purpose: this is the write that makes the idle timer affordable,
    because what the timer defers is never the only copy of the turn.
    """
    project = _archive_project(payload)
    session_id = _archive_session(payload)
    text = str(payload.get("text") or "").strip()
    if not text:
        raise ValueError("archive-append requires text")

    turn = archive_pending.PendingTurn.record(session_id, text, day=_archive_day(payload))
    path = archive_pending.append(project, turn)
    return {
        "status": "recorded",
        "path": str(path),
        "session_id": turn.session_id,
        "day": turn.day,
        "recorded_at": turn.recorded_at,
        "pending": len(archive_pending.read(project, session_id=session_id)),
    }


def command_archive_pending(vault: Path | None, payload: dict[str, Any]) -> dict[str, Any]:
    """Sessions the archive or the journal knows about, newest first.

    Includes sessions with nothing pending: re-merging an existing segment on purpose (after a
    bad or truncated answer) is the repair path, and it needs those sessions listed too.
    """
    project = _archive_project(payload)
    return {
        "status": "ok",
        "project": str(project),
        "sessions": archive_catalog.sessions(project),
    }


def command_archive_context(vault: Path | None, payload: dict[str, Any]) -> dict[str, Any]:
    """What one merge would read, in one round trip.

    Both sides of a merge are returned: the segment as it stands (the thing to revise, not
    append to) and the journalled turns (the only copy of what happened since). Returns
    ``watermark`` as well, so the merge can clear exactly the turns it consumed.
    """
    project = _archive_project(payload)
    session_id = _archive_session(payload)
    day = _archive_day(payload)

    day_path = archive_paths.day_document(project, day)
    text = day_path.read_text(encoding="utf-8") if day_path.exists() else ""
    segment = archive_document.find_segment(text, session_id) if text.strip() else None
    turns = archive_pending.read(project, session_id=session_id)

    project_path = archive_paths.project_document(project)
    project_text = project_path.read_text(encoding="utf-8") if project_path.exists() else ""
    return {
        "status": "ok",
        "day": day.isoformat(),
        "day_path": str(day_path),
        "checksum": archive_writer.segment_checksum(project, day),
        "segment": text[segment.start_offset : segment.end_offset] if segment else "",
        "pending": [turn.text for turn in turns],
        "pending_count": len(turns),
        "watermark": turns[-1].recorded_at if turns else None,
        "project_path": str(project_path),
        "project_body": archive_document.read_body(project_text),
        "project_checksum": notes.file_checksum(project_path),
        "project_due": archive_project.is_due(project, day),
    }


def command_archive_merge(vault: Path | None, payload: dict[str, Any]) -> dict[str, Any]:
    """Apply a consolidated segment, then forget only the turns it consumed.

    Order is the contract: the day file is written before the journal is cleared, so a crash
    between the two costs a repeated merge and never a lost turn. A conflict is a normal
    outcome of an optimistic write, so it is reported as a status the Host can retry from
    rather than as a bridge failure.
    """
    project = _archive_project(payload)
    session_id = _archive_session(payload)
    day = _archive_day(payload)
    body = str(payload.get("body") or "").strip()
    if not body:
        raise ValueError("archive-merge requires a body")

    try:
        merged = archive_writer.merge_session(
            project,
            day,
            session_id,
            body,
            expected_checksum=payload.get("expected_checksum") or None,
        )
    except ArchiveConflict as error:
        return {
            "status": "conflict",
            "day": day.isoformat(),
            "expected": error.expected,
            "actual": error.actual,
        }

    cleared = archive_pending.clear(
        project, session_id, upto=payload.get("watermark") or None
    )
    pointer = archive_readme.ensure_readme(project)

    folded: dict[str, Any] | None = None
    project_body = str(payload.get("project_body") or "").strip()
    if project_body:
        try:
            result = archive_project.merge_project(
                project,
                day,
                project_body,
                expected_checksum=payload.get("project_checksum") or None,
                # A forced repair re-folds even when the day is already folded: the section the
                # digest was written from just changed, so the watermark is not a reason to keep
                # the old wording.
                force=payload.get("force") is True,
            )
        except ArchiveConflict as error:
            # The session segment is already safe; a stale digest is worth reporting, not
            # worth failing the merge that carried it.
            folded = {"status": "conflict", "expected": error.expected, "actual": error.actual}
        else:
            folded = {
                "status": "folded" if result.changed else "unchanged",
                "changed": result.changed,
                "created": result.created,
                "skipped": result.skipped,
                "checksum": result.checksum,
                "snapshot": str(result.snapshot) if result.snapshot else None,
            }

    return {
        "status": "merged",
        "day": day.isoformat(),
        "path": str(merged.path),
        "checksum": merged.checksum,
        "changed": merged.changed,
        "created": merged.created,
        "snapshot": str(merged.snapshot) if merged.snapshot else None,
        "cleared": cleared,
        "readme": str(pointer) if pointer else None,
        "project": folded,
    }


COMMANDS = {
    "recall": command_recall,
    "append-checkpoint": command_append_checkpoint,
    "capture": command_capture,
    "read": command_read,
    "read-note": command_read_note,
    "read-file": command_read_file,
    "write": command_write,
    "delete": command_delete,
    "list-notes": command_list_notes,
    "graph": command_graph,
    "overview": command_overview,
    "search": command_search,
    "reindex": command_reindex,
    "doctor": command_doctor,
    "settings-read": command_settings_read,
    "settings-write": command_settings_write,
    "archive-append": command_archive_append,
    "archive-pending": command_archive_pending,
    "archive-context": command_archive_context,
    "archive-merge": command_archive_merge,
}

# Commands that address a project directory instead of a vault. They must not be made to
# create a vault on the way past: the archive lives in the project, and a session in a
# project the user never gave a vault to should still be able to leave a record.
ARCHIVE_COMMANDS = {
    "archive-append",
    "archive-pending",
    "archive-context",
    "archive-merge",
}


def main(argv: list[str] | None = None) -> int:
    # Before the first read: a redirected stdin decoded with the locale codec cannot be
    # recovered, and an already-read stream refuses to be reconfigured.
    utf8_when_redirected()
    parser = argparse.ArgumentParser(prog="dsh-memory-local-bridge")
    parser.add_argument("command", choices=sorted(COMMANDS))
    # Vault-scoped commands need a vault; archive commands address a project directory and
    # must not create a vault as a side effect of leaving a record.
    parser.add_argument("--vault")
    args = parser.parse_args(argv)

    raw = sys.stdin.read()
    payload: dict[str, Any] = {}
    if raw.strip():
        loaded = json.loads(raw)
        if not isinstance(loaded, dict):
            raise ValueError("bridge input must be a JSON object")
        payload = loaded

    if args.command in ARCHIVE_COMMANDS:
        vault = Path(args.vault).expanduser().resolve() if args.vault else None
    else:
        if not args.vault:
            parser.error(f"{args.command} requires --vault")
        vault = Path(args.vault).expanduser().resolve()
        vault.mkdir(parents=True, exist_ok=True)

    result = COMMANDS[args.command](vault, payload)
    sys.stdout.write(json.dumps(result, ensure_ascii=False, default=_json_default))
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:  # noqa: BLE001 - the CLI boundary reports every failure
        import traceback

        traceback.print_exc()
        print(f"dsh-memory-local bridge: {error}", file=sys.stderr)
        raise SystemExit(1)

"""Command line entrypoint.

M2 makes the index answerable: rebuild it, read through the graph, search it by text and
by authored validity time, and check it against the files. The write path and the file
watcher arrive later.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import threading
from pathlib import Path

from memory.api.tools import note_payload, window_label
from memory.index.project import reindex_vault
from memory.retrieval.context import MAX_DEPTH, build_context, project_subgraph
from memory.retrieval.query import (
    SearchItemType,
    SearchMode,
    SearchQuery,
    parse_since,
    resolve_mode,
)
from memory.retrieval.search import search as run_search
from memory.retrieval.semantic import create_semantic_index
from memory.retrieval.timeline import recent_changes
from memory.store.db import connect, index_path, memory_dir
from memory.store.projects import resolve_project_scope
from memory.stdio import utf8_when_redirected
from memory.sync.reconcile import detect_drift
from memory.sync.watch import WatchOutcome, watch_vault
from memory.temporal import TemporalQualifierError, parse_temporal_filter
from memory.vault import (
    NoteError,
    delete_note,
    edit_note,
    move_note,
    resolve_note,
    write_note,
)


def resolve_vault(explicit: str | None) -> Path:
    return Path(explicit).expanduser().resolve() if explicit else Path.cwd()


def open_index(vault_root: Path) -> sqlite3.Connection:
    memory_dir(vault_root).mkdir(parents=True, exist_ok=True)
    return connect(index_path(vault_root))


def command_reindex(args: argparse.Namespace) -> int:
    vault_root = resolve_vault(args.vault)
    connection = open_index(vault_root)
    try:
        result = reindex_vault(connection, vault_root, prune=not args.no_prune)
    finally:
        connection.close()
    print(
        f"scanned {result.scanned}  created {result.created}  updated {result.updated}  "
        f"unchanged {result.unchanged}  pruned {result.pruned}  "
        f"intervals {result.temporal_rows}  relations resolved {result.resolved}"
    )
    for warning in result.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    return 0


def command_read(args: argparse.Namespace) -> int:
    vault_root = resolve_vault(args.vault)
    connection = open_index(vault_root)
    try:
        row = resolve_note(connection, args.identifier)
        if row is None:
            print(f"no note matches {args.identifier!r}", file=sys.stderr)
            return 1
        absolute = vault_root / row["file_path"]
        body = absolute.read_text(encoding="utf-8") if absolute.exists() else ""
        payload = note_payload(connection, row, body)
    finally:
        connection.close()

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    print(f"{payload['file_path']}  ({payload['permalink']})")
    print(f"title: {payload['title']}   type: {payload['note_type']}")
    for observation in payload["observations"]:
        tags = " ".join(f"#{tag}" for tag in observation["tags"])
        context = f" ({observation['context']})" if observation["context"] else ""
        window = (
            f"  @{observation['valid_time']}" if observation["valid_time"] else ""
        )
        print(
            f"  [{observation['category']}] {observation['content']} {tags}{context}{window}"
        )
    for relation in payload["relations"]:
        target = relation["to_permalink"] or "unresolved"
        print(f"  {relation['relation_type']} [[{relation['to_name']}]] -> {target}")
    return 0


def _split(value: str | None) -> tuple[str, ...]:
    if not value:
        return ()
    return tuple(part.strip() for part in value.split(",") if part.strip())


def command_search(args: argparse.Namespace) -> int:
    vault_root = resolve_vault(args.vault)
    try:
        temporal = parse_temporal_filter(
            valid_at=args.valid_at,
            valid_overlaps=args.valid_overlaps,
            time_kind=args.time_kind,
        )
        since = parse_since(args.since)
    except TemporalQualifierError as error:
        print(str(error), file=sys.stderr)
        return 2

    item_types = tuple(SearchItemType(value) for value in _split(args.items))
    requested = SearchMode(args.mode)

    connection = open_index(vault_root)
    try:
        project_ids = resolve_project_scope(connection, getattr(args, "project", None))
        query = SearchQuery(
            text=args.query,
            item_types=item_types or None,
            note_types=_split(args.note_types),
            categories=_split(args.categories),
            since=since,
            temporal=temporal,
            mode=requested,
            limit=args.limit,
            offset=args.offset,
            project_ids=project_ids,
        )
        semantic = (
            create_semantic_index(connection) if requested is not SearchMode.TEXT else None
        )
        effective = resolve_mode(requested, semantic is not None)
        if effective is not requested:
            print(
                f"note: semantic search is unavailable (install .[semantic]); "
                f"searching with {effective.value} instead",
                file=sys.stderr,
            )
        hits = run_search(connection, query, semantic=semantic)
        labels = [window_label(connection, hit.row_type, hit.ref_id) for hit in hits]
    finally:
        connection.close()

    if args.json:
        print(
            json.dumps(
                [
                    {
                        "row_type": hit.row_type,
                        "title": hit.title,
                        "file_path": hit.file_path,
                        "permalink": hit.permalink,
                        "snippet": hit.snippet,
                        "score": hit.score,
                        "metadata": hit.metadata,
                        "valid_time": label,
                    }
                    for hit, label in zip(hits, labels)
                ],
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if not hits:
        print("no matches")
        return 0
    for hit, label in zip(hits, labels):
        score = f"  score {hit.score:.4f}" if hit.score is not None else ""
        window = f"  @{label}" if label else ""
        print(f"{hit.file_path} | {hit.title}{score}{window}")
        if hit.snippet:
            print(f"    {hit.snippet.strip().splitlines()[0][:120]}")
    return 0


def command_doctor(args: argparse.Namespace) -> int:
    """Report drift between the files on disk and the index."""
    vault_root = resolve_vault(args.vault)
    connection = open_index(vault_root)
    try:
        report = detect_drift(connection, vault_root, verify=args.verify)
    finally:
        connection.close()

    for path in report.missing_on_disk:
        print(f"indexed but missing on disk: {path}")
    for path in report.not_indexed:
        print(f"on disk but not indexed: {path}")
    for path in report.checksum_mismatch:
        print(f"file changed without the index following: {path}")

    if report.unresolved_relations:
        print(
            f"unresolved relations: {report.unresolved_relations} "
            "(links to notes not yet written)"
        )

    print(
        f"projections: {report.search_rows} search rows, {report.fts_rows} fts rows, "
        f"{report.intervals} validity intervals"
    )
    if report.search_rows != report.fts_rows:
        print("search rows and fts rows disagree; reindex")

    if not args.verify:
        print("note: run with --verify to re-hash every file and catch silent drift")
    print("index matches files" if report.is_clean else f"{report.problems} problem(s)")
    return 0 if report.is_clean else 1


def command_watch(args: argparse.Namespace) -> int:
    vault_root = resolve_vault(args.vault)
    connection = open_index(vault_root)
    stop = threading.Event()
    try:
        if args.once:
            result = reindex_vault(connection, vault_root)
            print(
                f"scanned {result.scanned}  created {result.created}  "
                f"updated {result.updated}  unchanged {result.unchanged}  "
                f"pruned {result.pruned}  intervals {result.temporal_rows}"
            )
            return 0

        print(f"watching {vault_root} — press Ctrl+C to stop")

        def report(outcome: WatchOutcome) -> None:
            summary = outcome.result
            if outcome.changed:
                print(
                    f"  created {summary.created}  updated {summary.updated}  "
                    f"pruned {summary.pruned}  ({len(outcome.paths)} event(s))"
                )

        watch_vault(
            connection,
            vault_root,
            debounce_ms=args.debounce,
            stop=stop,
            on_reconcile=report,
        )
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        stop.set()
        connection.close()
    return 0


def _read_content(args: argparse.Namespace) -> str:
    """Note text from --content, from a file, or from stdin."""
    if getattr(args, "content", None) is not None:
        return args.content
    if getattr(args, "from_file", None):
        return Path(args.from_file).read_text(encoding="utf-8")
    if not sys.stdin.isatty():
        return sys.stdin.read()
    raise NoteError("give --content, --from-file, or pipe the note on stdin")


def command_write(args: argparse.Namespace) -> int:
    vault_root = resolve_vault(args.vault)
    metadata = json.loads(args.metadata) if args.metadata else None
    tags = [tag.strip() for tag in args.tags.split(",")] if args.tags else None
    connection = open_index(vault_root)
    try:
        result = write_note(
            connection,
            vault_root,
            content=_read_content(args),
            identifier=args.identifier,
            title=args.title,
            directory=args.directory,
            note_type=args.note_type,
            tags=tags,
            metadata=metadata,
            overwrite=args.overwrite,
            expected_checksum=args.expected_checksum,
        )
    finally:
        connection.close()

    print(f"{result.operation} {result.file_path}")
    print(f"permalink: {result.permalink}")
    print(f"checksum: {result.checksum}")
    return 0


def command_edit(args: argparse.Namespace) -> int:
    vault_root = resolve_vault(args.vault)
    connection = open_index(vault_root)
    try:
        result = edit_note(
            connection,
            vault_root,
            args.identifier,
            section=args.section,
            content=_read_content(args),
            mode=args.mode,
            expected_checksum=args.expected_checksum,
        )
    finally:
        connection.close()

    print(f"edited {result.file_path} (section {args.section!r}, {args.mode})")
    print(f"checksum: {result.checksum}")
    return 0


def command_move(args: argparse.Namespace) -> int:
    vault_root = resolve_vault(args.vault)
    connection = open_index(vault_root)
    try:
        result = move_note(connection, vault_root, args.identifier, to_path=args.to)
    finally:
        connection.close()

    print(f"moved to {result.file_path}")
    print(f"permalink: {result.permalink}")
    return 0


def command_embed(args: argparse.Namespace) -> int:
    """Build or refresh the vectors semantic search needs."""
    vault_root = resolve_vault(args.vault)
    connection = open_index(vault_root)
    try:
        semantic = create_semantic_index(connection)
        if semantic is None:
            print(
                "semantic search is not installed; run: uv pip install -e '.[semantic]'",
                file=sys.stderr,
            )
            return 1
        stale = semantic.stale_entity_ids()
        written = semantic.reindex_all()
    finally:
        connection.close()

    print(f"embedded {written} chunk(s) across {len(stale)} note(s)")
    return 0


def command_context(args: argparse.Namespace) -> int:
    vault_root = resolve_vault(args.vault)
    connection = open_index(vault_root)
    try:
        payload = build_context(
            connection,
            vault_root,
            args.identifier,
            depth=args.depth,
            since=parse_since(args.since),
            max_related=args.max_related,
            relation_types=_split(args.relation_types),
        )
    finally:
        connection.close()

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    note = payload["note"]
    print(f"{note['file_path']}  ({note['permalink']})")
    for observation in payload["observations"]:
        print(f"  [{observation['category']}] {observation['content']}")
    for item in payload["related"]:
        arrow = "->" if item["direction"] == "out" else "<-"
        print(
            f"  {arrow} {item['relation_type']} {item['file_path']}  (depth {item['depth']})"
        )
    for item in payload["dangling"]:
        print(f"  -> {item['relation_type']} [[{item['to_name']}]] (not created yet)")
    return 0


def command_recent(args: argparse.Namespace) -> int:
    vault_root = resolve_vault(args.vault)
    connection = open_index(vault_root)
    try:
        changes = recent_changes(
            connection, since=parse_since(args.since), limit=args.limit
        )
    finally:
        connection.close()

    if args.json:
        print(json.dumps({"changes": changes}, ensure_ascii=False, indent=2))
        return 0
    for change in changes:
        target = change["file_path"]
        if change["operation"] == "moved":
            target = f"{change['previous_file_path']} -> {change['file_path']}"
        print(f"{change['at']}  {change['operation']:<8} {target}")
    return 0


def command_graph(args: argparse.Namespace) -> int:
    """Print one project's subgraph: its notes and the edges between them."""
    vault_root = resolve_vault(args.vault)
    connection = open_index(vault_root)
    try:
        payload = project_subgraph(
            connection,
            args.project_name,
            limit=args.limit,
            offset=args.offset,
            connected_only=args.connected_only,
            relation_types=_split(args.relation_types),
        )
    finally:
        connection.close()

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    project = payload["project"]
    label = project["name"] or "(vault root)"
    print(f"project {label}  ({project['root_path'] or '.'})")
    shown = len(payload["nodes"])
    print(f"  notes {shown}/{payload['total_nodes']}   edges {payload['total_edges']}")
    if not payload["nodes"]:
        print("  no notes in this project")
        return 0
    for node in payload["nodes"]:
        print(f"  {node['file_path']}  ({node['title']})")
    for edge in payload["edges"]:
        print(f"  {edge['from_path']} --{edge['relation_type']}--> {edge['to_path']}")
    for item in payload["dangling"]:
        print(f"  {item['from_path']} --{item['relation_type']}--> [[{item['to_name']}]] (dangling)")
    return 0


def command_mcp(args: argparse.Namespace) -> int:
    vault_root = resolve_vault(args.vault)
    from memory.api.mcp import serve

    try:
        serve(vault_root)
    except RuntimeError as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


def command_delete(args: argparse.Namespace) -> int:
    vault_root = resolve_vault(args.vault)
    connection = open_index(vault_root)
    try:
        removed = delete_note(
            connection, vault_root, args.target, keep_file=args.index_only
        )
    finally:
        connection.close()
    scope = "index" if args.index_only else "note and index"
    print(f"removed {removed} from {scope}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mem", description=__doc__)
    parser.add_argument("--vault", help="vault root (default: current directory)")
    parser.add_argument(
        "--project",
        help="limit this command to one project (default: every project in the vault)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    reindex = sub.add_parser("reindex", help="rebuild the index from Markdown files")
    reindex.add_argument("--no-prune", action="store_true", help="keep rows for deleted files")
    reindex.set_defaults(handler=command_reindex)

    read = sub.add_parser("read", help="read one note through the index")
    read.add_argument("identifier", help="path, permalink, or title")
    read.add_argument("--json", action="store_true", help="emit the structured payload")
    read.set_defaults(handler=command_read)

    find = sub.add_parser("search", help="search notes, observations, and relations")
    find.add_argument("query", nargs="?", help="text to look for; omit to filter only")
    find.add_argument("--items", help="notes,observations,relations")
    find.add_argument("--note-types", help="comma-separated frontmatter types")
    find.add_argument("--categories", help="comma-separated observation categories")
    find.add_argument("--since", help="7d, 24h, 'last week', or a date")
    find.add_argument("--valid-at", help="only statements true on this date")
    find.add_argument("--valid-overlaps", help="only statements overlapping this range")
    find.add_argument("--time-kind", help="effective, valid, occurred, due, mentioned")
    find.add_argument(
        "--mode",
        default="text",
        choices=("text", "semantic", "hybrid"),
        help="how relevance is decided; semantic and hybrid rank whole notes",
    )
    find.add_argument("--limit", type=int, default=10)
    find.add_argument("--offset", type=int, default=0)
    find.add_argument("--json", action="store_true", help="emit results as JSON")
    find.set_defaults(handler=command_search)

    doctor = sub.add_parser("doctor", help="report drift between files and the index")
    doctor.add_argument(
        "--verify", action="store_true", help="re-hash every file to catch silent drift"
    )
    doctor.set_defaults(handler=command_doctor)

    watch = sub.add_parser("watch", help="keep the index converged as files change")
    watch.add_argument(
        "--once", action="store_true", help="reconcile the whole vault and exit"
    )
    watch.add_argument(
        "--debounce", type=int, default=400, help="milliseconds to collapse a burst of events"
    )
    watch.set_defaults(handler=command_watch)

    embed = sub.add_parser(
        "embed", help="build or refresh vectors for semantic search (optional feature)"
    )
    embed.set_defaults(handler=command_embed)

    context = sub.add_parser("context", help="follow the graph from one note")
    context.add_argument("identifier", help="path, permalink, or title")
    context.add_argument("--depth", type=int, default=1, help=f"hops to follow (0-{MAX_DEPTH})")
    context.add_argument("--since", help="only related notes changed this recently")
    context.add_argument("--max-related", type=int, default=10)
    context.add_argument(
        "--relation-types",
        help="comma-separated relation types to follow; excludes inferred links_to",
    )
    context.add_argument("--json", action="store_true")
    context.set_defaults(handler=command_context)

    graph = sub.add_parser(
        "graph", help="one project's notes and the edges between them"
    )
    graph.add_argument("project_name", help="project name or the directory it owns")
    graph.add_argument("--limit", type=int, help="at most this many notes")
    graph.add_argument("--offset", type=int, default=0)
    graph.add_argument(
        "--connected-only",
        action="store_true",
        help="omit notes that no relation touches",
    )
    graph.add_argument(
        "--relation-types",
        help="comma-separated relation types to include; excludes inferred links_to",
    )
    graph.add_argument("--json", action="store_true")
    graph.set_defaults(handler=command_graph)

    recent = sub.add_parser("recent", help="what changed lately")
    recent.add_argument("--since", help="7d, 24h, or a date")
    recent.add_argument("--limit", type=int, default=20)
    recent.add_argument("--json", action="store_true")
    recent.set_defaults(handler=command_recent)

    mcp = sub.add_parser("mcp", help="serve the tools over MCP on stdio (optional feature)")
    mcp.set_defaults(handler=command_mcp)

    write = sub.add_parser("write", help="create or replace a note")
    write.add_argument("identifier", nargs="?", help="path, e.g. notes/plan.md")
    write.add_argument("--title", help="title, when addressing by title and directory")
    write.add_argument("--directory", help="folder for a note addressed by title")
    write.add_argument("--content", help="the note's Markdown")
    write.add_argument("--from-file", help="read the note's Markdown from this file")
    write.add_argument("--note-type", help="frontmatter type")
    write.add_argument("--tags", help="comma-separated tags")
    write.add_argument("--metadata", help="extra frontmatter as JSON")
    write.add_argument("--overwrite", action="store_true", help="replace an existing note")
    write.add_argument(
        "--expected-checksum",
        help="replace only while the note is still this revision",
    )
    write.set_defaults(handler=command_write)

    edit = sub.add_parser("edit", help="change one section of a note")
    edit.add_argument("identifier", help="path, permalink, or title")
    edit.add_argument("--section", required=True, help="heading or full heading path")
    edit.add_argument("--content", help="replacement Markdown for the section body")
    edit.add_argument("--from-file", help="read the section body from this file")
    edit.add_argument(
        "--mode",
        default="replace",
        choices=("replace", "append", "prepend"),
        help="how to combine content with the existing section body",
    )
    edit.add_argument("--expected-checksum", help="edit only while still this revision")
    edit.set_defaults(handler=command_edit)

    move = sub.add_parser("move", help="relocate a note, keeping its identity")
    move.add_argument("identifier", help="path, permalink, or title")
    move.add_argument("--to", required=True, help="new vault-relative path")
    move.set_defaults(handler=command_move)

    delete = sub.add_parser("delete", help="remove a note")
    delete.add_argument("target", help="path, permalink, or title")
    delete.add_argument(
        "--index-only",
        action="store_true",
        help="drop the index rows but leave the file on disk",
    )
    delete.set_defaults(handler=command_delete)

    return parser


def main(argv: list[str] | None = None) -> int:
    utf8_when_redirected()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.handler(args))
    except LookupError as error:
        print(str(error), file=sys.stderr)
        return 2
    except UnicodeDecodeError as error:
        print(
            f"stdin is not valid UTF-8 ({error}); write the note to a file and pass --from-file",
            file=sys.stderr,
        )
        return 2
    except NoteError as error:
        print(str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

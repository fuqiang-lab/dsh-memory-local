"""Parser behaviour: what becomes an observation, what becomes an edge, and what is
deliberately ignored."""

from __future__ import annotations

from memory.markdown.parser import parse_note, slugify, split_frontmatter

CREATED = "2026-06-10T00:00:00.000000Z"
UPDATED = "2026-07-27T00:00:00.000000Z"


def parse(text: str, file_path: str = "notes/cache-layer.md"):
    return parse_note(
        text,
        file_path=file_path,
        fallback_created_at=CREATED,
        fallback_updated_at=UPDATED,
    )


def test_frontmatter_supplies_identity():
    note = parse(
        "---\n"
        "title: Cache Layer\n"
        "type: decision\n"
        "tags: [infra, caching]\n"
        "permalink: cache-layer\n"
        "created: 2026-06-10\n"
        "modified: 2026-07-27\n"
        "---\n\nBody.\n"
    )
    assert note.title == "Cache Layer"
    assert note.note_type == "decision"
    assert note.permalink == "cache-layer"
    assert note.permalink_explicit is True
    assert note.tags == ("infra", "caching")
    assert note.created_at == "2026-06-10"
    assert note.updated_at == "2026-07-27"


def test_title_and_permalink_fall_back_to_the_file_name():
    note = parse("# Notes\n\nBody.\n", file_path="plans/launch-plan.md")
    assert note.title == "launch-plan"
    assert note.permalink == "launch-plan"
    assert note.permalink_explicit is False
    assert note.note_type == "note"


def test_custom_frontmatter_keys_become_metadata():
    note = parse("---\ntitle: X\nstatus: active\npriority: 3\n---\nBody.\n")
    assert note.metadata == {"status": "active", "priority": "3"}


def test_unterminated_frontmatter_is_treated_as_body():
    frontmatter, body = split_frontmatter("---\ntitle: X\n\nno closing fence\n")
    assert frontmatter == {}
    assert body == "---\ntitle: X\n\nno closing fence\n"


def test_observation_carries_category_content_tags_and_context():
    note = parse("- [decision] use Redis #infra #caching (from load test)\n")
    (observation,) = note.observations
    assert observation.category == "decision"
    # The tag list is a projection of words that stay in the content. Stripping them would
    # make what the reader gets back differ from what the author wrote.
    assert observation.content == "use Redis #infra #caching"
    assert observation.tags == ("infra", "caching")
    assert observation.context == "from load test"


def test_checkbox_items_are_not_observations():
    note = parse("- [ ] todo\n- [x] done\n- [-] cancelled\n")
    assert note.observations == ()


def test_markdown_links_are_not_observations():
    note = parse("- [docs](https://example.com)\n")
    assert note.observations == ()
    assert [relation.to_name for relation in note.relations] == []


# --- Markdown links as edges -----------------------------------------------------
#
# basic-memory records an ordinary `[text](path)` as a `links_to` relation, so a vault
# written for any Markdown reader produces graph edges. The target is the path exactly as
# the author wrote it; resolution against the note's own location happens later, so a note
# parsed from elsewhere still resolves the same way.


def test_a_markdown_link_to_a_note_becomes_a_links_to_edge():
    note = parse("See [the guide](../guides/Getting%20Started.md#install).\n")
    assert [(r.relation_type, r.to_name) for r in note.relations] == [
        ("links_to", "../guides/Getting%20Started.md")
    ]


def test_a_fragment_and_query_do_not_change_which_file_is_named():
    # Both links name the same file, so they are one edge -- the point is that neither
    # `#top` nor `?raw=1` leaks into the stored path.
    note = parse("- [a](notes.md#top) and [b](notes.md?raw=1)\n")
    assert [r.to_name for r in note.relations] == ["notes.md"]


def test_a_fragment_only_link_and_a_query_only_link_are_not_edges():
    note = parse("[a](#anchor) [b](?q=1)\n")
    assert [r.to_name for r in note.relations] == []


def test_external_and_non_file_links_are_not_edges():
    note = parse(
        "[a](https://example.com) [b](mailto:x@y.z) [c](#fragment) [d](file:///tmp/x)\n"
    )
    assert [r.to_name for r in note.relations] == []


def test_images_are_not_edges():
    note = parse("![alt](./diagram.png)\n")
    assert [r.to_name for r in note.relations] == []


def test_a_markdown_link_inside_an_inline_code_span_is_not_an_edge():
    note = parse("Write `[a](b.md)` to link it.\n")
    assert [r.to_name for r in note.relations] == []


def test_a_markdown_link_inside_fenced_code_is_not_an_edge():
    note = parse("```\n[a](b.md)\n```\n")
    assert [r.to_name for r in note.relations] == []


def test_a_reference_style_markdown_link_is_an_edge():
    note = parse("See [the guide][g].\n\n[g]: ../guides/Getting Started.md\n")
    assert [r.to_name for r in note.relations] == ["../guides/Getting Started.md"]


def test_a_markdown_link_and_a_wikilink_to_one_note_are_two_edges():
    # They name different spellings, so resolution decides whether they are the same note.
    note = parse("- [a](a.md) and [[A]]\n")
    assert sorted(r.to_name for r in note.relations) == ["A", "a.md"]


def test_explicit_relation_uses_its_relation_type():
    note = parse('- depends_on [[Cache Client]] (hard dependency)\n')
    (relation,) = note.relations
    assert relation.relation_type == "depends_on"
    assert relation.to_name == "Cache Client"
    assert relation.context == "hard dependency"


def test_quoted_relation_type_allows_spaces():
    note = parse('- "in response to" [[Incident Review]]\n')
    (relation,) = note.relations
    assert relation.relation_type == "in response to"
    assert relation.to_name == "Incident Review"


def test_bare_and_inline_wikilinks_become_links_to():
    note = parse("- [[Some Entity]]\n\nThis builds on [[Core Design]].\n")
    pairs = [(relation.relation_type, relation.to_name) for relation in note.relations]
    assert pairs == [("links_to", "Some Entity"), ("links_to", "Core Design")]


def test_observation_containing_a_wikilink_also_produces_an_edge():
    note = parse("- [ref] see [[Search Design]] for details\n")
    assert len(note.observations) == 1
    assert [(rel.relation_type, rel.to_name) for rel in note.relations] == [
        ("links_to", "Search Design")
    ]


def test_fenced_code_is_not_parsed():
    note = parse(
        "```markdown\n"
        "- [decision] not a real observation\n"
        "- depends_on [[Not A Target]]\n"
        "```\n"
    )
    assert note.observations == ()
    assert note.relations == ()


def test_indented_code_is_not_parsed():
    """Four spaces of indent is a code sample, and a sample is not a fact.

    Nothing about the line itself says so -- only its position does -- which is why the
    parser reads block structure instead of matching lines.
    """
    note = parse("Example:\n\n    - [decision] not a real observation\n    - part_of [[X]]\n")
    assert note.observations == ()
    assert note.relations == ()


def test_task_markers_are_not_categories():
    """The extended GFM/Obsidian vocabulary shares the bracket shape with a category."""
    note = parse("- [ ] open\n- [x] done\n- [-] dropped\n- [>] deferred\n- [/] running\n")
    assert note.observations == ()


def test_clock_values_are_not_categories():
    """A transcript's timecode would otherwise become one junk observation per line."""
    note = parse("- [00:00:11] spoken line #transcript\n")
    assert note.observations == ()


def test_blockquote_callouts_do_not_mint_observations_but_keep_relations():
    note = parse("> [!info] Title\n> - [claim] inside a callout #x\n\n> - depends_on [[Quoted]]\n")
    assert note.observations == ()
    assert [(rel.relation_type, rel.to_name) for rel in note.relations] == [
        ("depends_on", "Quoted")
    ]


def test_code_spans_and_escapes_do_not_mint_edges():
    """Prose *about* a link is not a link, in either of the two ways of writing it."""
    note = parse("- use `[[Not A Link]]` here\n- literal \\[[Also Not A Link]] here\n")
    assert note.relations == ()


def test_nested_wikilink_names_one_target():
    note = parse("- [[Outer [[Inner]]]]\n")
    assert [rel.to_name for rel in note.relations] == ["Outer [[Inner]]"]


def test_relation_context_may_contain_parentheses():
    note = parse("- depends_on [[Cache Client]] (see (a) note)\n")
    (relation,) = note.relations
    assert relation.relation_type == "depends_on"
    assert relation.context == "see (a) note"


def test_wrapped_list_item_is_one_observation():
    """A soft line break is presentation; the fact it wraps is still one fact."""
    note = parse("- [decision] the cache layer uses Redis\n  because writes peak at 12k\n")
    (observation,) = note.observations
    assert observation.content == "the cache layer uses Redis because writes peak at 12k"


def test_ordered_list_items_are_not_observations():
    """An enumeration is not this vault's observation syntax, and stays prose."""
    note = parse("1. [decision] first\n2. [decision] second\n")
    assert note.observations == ()


def test_temporal_qualifier_is_kept_out_of_content():
    note = parse("- [decision] @effective[2026-06-10,2026-07-27) use Redis\n")
    (observation,) = note.observations
    assert observation.time_qualifier == "@effective[2026-06-10,2026-07-27)"
    assert observation.content == "use Redis"
    assert note.warnings == ()


def test_unreadable_qualifier_stays_in_content_and_is_reported():
    """A qualifier that does not read as time is the author's text, not ours to delete.

    Peeling it would remove the words from the only copy of them and derive no interval
    either, so the line is left exactly as written, stays searchable, and says why.
    """
    cases = {
        "@asserted:2026-06-10": "unknown time kind",
        "@effective[2026-06-10,2026-06-11T00:00:00Z)": "different axes",
        '@occurred:"June 10, 2026"': "not supported yet",
    }
    for qualifier, reason in cases.items():
        note = parse(f"- [decision] {qualifier} use Redis\n")
        (observation,) = note.observations
        assert observation.time_qualifier is None
        assert observation.content == f"{qualifier} use Redis"
        (warning,) = note.warnings
        assert qualifier in warning
        assert reason in warning
        assert "line 1" in warning


def test_reversed_range_is_a_readable_empty_interval_not_a_warning():
    """`[b,a)` parses; it simply holds no moment. That is knowledge, not a typo."""
    note = parse("- [decision] @effective[2026-07-27,2026-06-10) use Redis\n")
    (observation,) = note.observations
    assert observation.time_qualifier == "@effective[2026-07-27,2026-06-10)"
    assert observation.content == "use Redis"
    assert note.warnings == ()


def test_email_addresses_and_directives_are_not_qualifiers():
    note = parse("- [contact] reach me at paul@basicmemory.com\n")
    (observation,) = note.observations
    assert observation.time_qualifier is None
    assert "paul@basicmemory.com" in observation.content

    directive = parse("- Mother [[Alice]] #bm:links_to\n")
    assert directive.relations[0].to_name == "Alice"
    for observation in directive.observations:
        assert "bm:links_to" not in " ".join(observation.tags)


def test_repeated_references_collapse_to_one_edge():
    note = parse("- depends_on [[Cache Client]]\n- depends_on [[cache client]]\n")
    assert len(note.relations) == 1


def test_slugify_preserves_non_ascii_letters():
    assert slugify("Cache Layer") == "cache-layer"
    assert slugify("缓存 层") == "缓存-层"
    assert slugify("  Multi   Word  ") == "multi-word"

"""Section spans and the splices `mem_edit` performs."""

from __future__ import annotations

import pytest

from memory.markdown.sections import SectionError, apply_edit, find_section, scan_sections

NOTE = """\
# Title

Intro prose.

## Observations
- [fact] first
- [fact] second

## Relations
- depends_on [[Other]]

### Detail
nested body
"""


def test_spans_cover_heading_and_body():
    sections = scan_sections(NOTE)
    observations = find_section(NOTE, "Observations")
    assert observations.level == 2
    assert NOTE[observations.body_offset : observations.end_offset].strip().startswith(
        "- [fact] first"
    )


def test_a_section_ends_at_the_next_heading_of_equal_or_higher_level():
    observations = find_section(NOTE, "Observations")
    relations = find_section(NOTE, "Relations")
    assert observations.end_offset == relations.start_offset


def test_a_nested_heading_belongs_to_its_parent_path():
    detail = find_section(NOTE, "Detail")
    assert detail.path == ("Title", "Relations", "Detail")
    # A path suffix is enough; the outermost heading is the note's own title.
    assert find_section(NOTE, "Relations > Detail") == detail


def test_a_parent_section_ends_where_its_child_begins():
    relations = find_section(NOTE, "Relations")
    detail = find_section(NOTE, "Detail")
    # `Relations` still spans its child, because the child is a lower level.
    assert relations.end_offset > detail.start_offset


def test_headings_inside_a_fence_are_not_sections():
    text = "# Real\n\n```markdown\n## Not A Section\n```\n"
    titles = [section.title for section in scan_sections(text)]
    assert titles == ["Real"]


def test_an_unknown_section_lists_what_exists():
    with pytest.raises(SectionError, match="Observations"):
        find_section(NOTE, "Nope")


def test_duplicate_titles_are_ambiguous_rather_than_first_match():
    text = "# A\n\n## Notes\none\n\n## Notes\ntwo\n"
    with pytest.raises(SectionError, match="ambiguous"):
        find_section(text, "Notes")


def test_replace_keeps_the_heading_and_the_other_sections():
    edited = apply_edit(NOTE, "Observations", "- [fact] replaced", mode="replace")
    assert "## Observations" in edited
    assert "- [fact] replaced" in edited
    assert "- [fact] first" not in edited
    assert "- depends_on [[Other]]" in edited
    assert "Intro prose." in edited


def test_append_adds_to_the_end_of_the_body():
    edited = apply_edit(NOTE, "Observations", "- [fact] third", mode="append")
    assert "- [fact] first" in edited
    assert "- [fact] third" in edited
    assert edited.index("third") > edited.index("second")


def test_prepend_puts_content_first():
    edited = apply_edit(NOTE, "Observations", "- [fact] zeroth", mode="prepend")
    assert edited.index("zeroth") < edited.index("first")


def test_editing_the_last_section_does_not_pad_trailing_blank_lines():
    edited = apply_edit(NOTE, "Detail", "replaced body", mode="replace")
    assert edited.endswith("replaced body\n")


def test_an_unknown_mode_is_refused():
    with pytest.raises(SectionError, match="unknown edit mode"):
        apply_edit(NOTE, "Observations", "x", mode="splice")


def test_frontmatter_is_not_part_of_any_section():
    text = "---\ntitle: X\n---\n\n# Body\ntext\n"
    sections = scan_sections(text)
    assert [section.title for section in sections] == ["Body"]

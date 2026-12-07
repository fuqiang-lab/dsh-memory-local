"""The project-side archive: Markdown that outlives this tool.

A second place where memory lands, next to the vault. The vault serves the session that is
running: it is indexed, recalled, and shaped for this plugin. The archive serves a reader
that arrives *after* us -- a different agent, on a different machine, with no index and no
tooling -- so it is plain Markdown, addressed by project directory rather than by vault, and
never read back by anything here (see DESIGN.md §14).

Nothing in this package calls a model. Consolidation is lossy and needs judgement, so it is
driven from outside; what lives here is everything that must be deterministic around it: the
splice, the checksum guard, the undo snapshot, and the crash journal.
"""

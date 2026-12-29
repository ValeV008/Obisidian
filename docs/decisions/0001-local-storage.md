# ADR 0001 — SQLite with a derived Markdown projection

Accepted for Phase 1.

Use the standard library SQLite driver with explicit transactions and a schema version. The
single-user usage model, small number of stage queries, and row-level provenance make direct SQL
and Pydantic payloads maintainable. The database holds stage outputs, lookups, and canonical
relationships. Obsidian reads and navigates generated Markdown. A database-specific vault marker,
a generated-note digest, and atomic replacement protect authored files. Bidirectional vault
editing and schema migrations will need explicit designs as persistent features evolve.

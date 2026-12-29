# ADR 0004 — Durable extraction responses per segment

Accepted.

Stage validated extraction responses in SQLite using the source ID and segment ordinal. Commit
each response, including empty results, with its provider and prompt identity. Check for completion
under the same write lock that protects the request and its checkpoint. On restart, extract only
missing segments. Once every checkpoint exists, publish claims, occurrences, concept associations
and research work together with the source's completion marker. This retains atomic publication
and lets a failed publication retry use the saved responses.

Migration 002 adds the table without rebuilding existing claims or manufacturing checkpoints from
legacy occurrences. A completed version 1 job already indicates that every segment was processed.
A version 1 failed job rolled back its responses and starts from its first segment. Interruptions
between a provider response and the checkpoint commit can still cause that request to be repeated.

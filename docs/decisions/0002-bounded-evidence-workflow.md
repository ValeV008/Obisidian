# ADR 0002 — Structured provider adapters and bounded evidence

Accepted for Phase 1.

Use separate contracts for reasoning and literature. HTTPX makes OpenAI Responses and Europe PMC
requests observable and testable with mock transports. Application code selects stages, validates
source and abstract excerpts, records publication identities, and assigns verdicts using appraisal
directions. The first release intentionally limits review to MED abstracts and a very-low certainty
ceiling. This permits testing the complete pipeline offline and keeps the model outside the
trusted path for publication metadata and vault writes.

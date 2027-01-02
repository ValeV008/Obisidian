# 0005 · Scope-aware verdicts

Status: accepted

## Decision

Use the stated population, intervention, dose, comparator, outcome, and time horizon as
applicability gates when interpreting abstract appraisals. An explicitly different human or animal
population or a clearly mismatched dimension is indirect evidence and cannot decide the verdict.
Missing scope details remain unknown. Matching uses conservative literal and token checks.

The rule is versioned as `scope-aware-1` in application code. It does not raise the current
abstract-only certainty ceiling. Indirect and unknown-scope evidence remains visible in the
assessment history; a lack of directly applicable appraisals yields `UNVERIFIED`.

## Consequences

The assessment conclusion identifies the stated population and notes indirect or unknown-scope
appraisals. Directly applicable appraisals alone determine direction and supporting or conflicting
evidence links. A later policy change must preserve the evidence snapshots used by prior
assessments.

Study overlap and study-design or quality weighting remain follow-up work. Comparator and time
horizon stay unknown when the claim or abstract does not report them.

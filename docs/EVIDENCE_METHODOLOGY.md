# Evidence methodology

## Extraction and search

The extraction prompt requests one proposition per claim with a literal source excerpt and original
span. Application code checks both against the stored transcript segment. Opinion, anecdote,
questions and bare problems bypass empirical review. Testable proposals and hypotheses can proceed
when marked empirical.

Validated segment responses, including empty results, are saved with their model and prompt
identity before another segment is sent for extraction. If a retry uses a different model or prompt,
the original identity stays attached to each already-saved response.

For each researchable claim the model proposes a question and three distinct Europe PMC searches
with neutral, supporting and contradicting intent. The workflow retains every returned ranked hit
and interleaves result lists by rank for appraisal. It deduplicates by accepted PMID and then by
case-insensitive DOI. Retraction-related publication types and matching DOI records are excluded.
Records without abstracts and records over the appraisal cap are retained as exclusions. A
systematic coverage claim would require additional sources, documented screening, and reproducible
search methods.

## Appraisal and synthesis

Appraisal uses the reported abstract only. It collects relevance, direction, design, sample size,
population, methods, intervention, comparator, outcomes, effects, uncertainty, bias, conflicts, and
limitations where reported. Potential directional findings must include a literal quote from the
retrieved abstract text. Europe PMC abstract markup is converted to plain text before citation
checks. Metadata, including journal, year, authors and identifiers, comes from the provider. The
appraisal model has no authority to create publication records. An exact quote verifies provenance
of the span. Its interpretation and applicability still need human review.

| Verdict | Rule |
| --- | --- |
| `NOT_EMPIRICALLY_VERIFIABLE` | Claim is outside empirical verification as stated |
| `UNVERIFIED` | No directly applicable relevant publication in the bounded results |
| `INCONCLUSIVE` | Directly applicable evidence is mixed, direction is unclear across the appraisals, or support and contradiction both appear |
| `CONTRADICTED` | Directly applicable appraisals report contradiction with no recorded support or mixed result |
| `SUPPORTED` | At least one directly applicable appraisal reports support with no recorded contradiction or mixed result |
| `PARTIALLY_SUPPORTED` | Directly applicable appraisals report partial support with no recorded support, contradiction or mixed result |

Verdict assignment is deterministic. A short conclusion template is tied to the verdict and the
claim scope. Relevant appraisals under this limited workflow receive `VERY_LOW` provisional
certainty. Assessments without them receive `NOT_ASSESSED`. The schema reserves `LOW`,
`MODERATE`, and `HIGH` for future evidence workflows. Every result needs human review. Human review
should check methods, scope, conflicting findings, study independence and missing evidence before
relying on a conclusion. The current workflow is abstract-based research support. It provides no
formal GRADE assessment or treatment recommendation.

Provider results can change. Query text, intent, provider, time, hit rank, snapshots, exact quotes,
reasoner identity, prompt version, and assessment time are retained for audit. Human interpretation
and the underlying live search can vary across runs.

Decision policy `scope-aware-1` gates direction on population, intervention, dose, comparator,
outcome, and time horizon. If a stated dimension is clearly mismatched, the appraisal remains in the
evidence record but cannot determine the verdict. Missing details stay unknown. If the claim leaves
a dimension unstated, that dimension does not exclude an appraisal. This policy does not yet weight
study overlap, design quality, or risk of bias.

# Roadmap

| Phase | Status | Scope |
| --- | --- | --- |
| 1. Working MVP | Implemented | Text, Markdown and SRT ingestion; OpenAI Responses; Europe PMC MED; abstract appraisal and provisional verdicts; SQLite jobs and resumable extraction; linked Obsidian export; offline demonstration and tests |
| 2. Ingestion expansion | Planned | YouTube and podcast RSS metadata adapters, optional audio transcription, speaker attribution, article and PDF extraction |
| 3. Scientific research | Planned | Full-text access where permitted, screening and domain appraisal, stronger citation checks, systematic retraction metadata |
| 4. Knowledge intelligence | Planned | Embedding and graph retrieval with contextual equivalence checks, curator-approved links, deeper evidence and concept versioning |
| 5. Automation | Planned | Scheduled discovery and reassessment, per-period budgets, human review resolution, monitoring |
| 6. Research assistant | Planned | Citation-grounded queries across local knowledge, optional fresh research, and a web interface |

Next, add a sidecar-backed transcript adapter for long sources. Test restart behavior using the
existing extraction checkpoints with overlapping context and literal source offsets. That creates a
stable input for authorized podcast and audio adapters. For review automation,
version research runs and stage keys first so reruns can preserve previous searches and appraisals.

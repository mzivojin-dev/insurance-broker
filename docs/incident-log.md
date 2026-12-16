# Incident log

Everything that broke, newest first. Each entry links to the eval case that now guards it.
This becomes episode 14.

| Date | Agent | What broke | Eval case added | Episode |
| --- | --- | --- | --- | --- |
| 2026-11-19 | submission_intake | Every extraction returned 400: forced `tool_choice` is rejected by current models. Switched to structured outputs (`messages.parse`). | si-007 | 8 |
| 2026-11-19 | submission_intake | A loss run with one faxed page lost that page: the text check was per document. Now decided per page, scanned pages read by Claude. | si-023 | 8 |
| 2026-11-19 | submission_intake | A 3-page scanned loss run could not be read: synchronous Textract takes one page. Replaced by Claude per page (`packages/docreader`). | si-022 | 8 |
| 2026-11-19 | submission_intake | A blank FEIN had to come back null, and a malformed one crashed validation. Now null plus a "FEIN missing" issue. | si-008 | 8 |
| 2026-11-19 | submission_intake | `queue_for_review` was only appended to the transcript, so the grader passed with nothing queued. Now an MCP tool writing `review_queue`, recorded after the write. | unit: `test_queue_is_recorded_only_when_the_write_happened` | 8 |
| 2026-11-19 | client_service | Keyword search needed every word of the question (`plainto_tsquery`), so natural questions matched nothing by keyword. Words are now ORed. | unit: `test_keyword_side_matches_any_word_not_every_word` | 6 |
| 2026-11-19 | client_service | Each ingest re-embedded every chunk and hit the Voyage rate limit. Unchanged chunks now reuse their stored embedding. | none (ingest prints "embedded N new, reused M") | 6 |
| 2026-11-18 | all | PR #7's ep07 commit left out every new file; CI's seed failed on `ModuleNotFoundError: data.docs.small_policies`. | none (CI unit job) | 7 |
| 2026-11-18 | all | The identity stack's state went to a bucket named after the wrong account, so prod's plan could not find it. Migrated. | none (CI terraform-plan job) | 7 |

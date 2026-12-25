# Evals — Groww Weekly Review Pulse

Evaluation spec for building and accepting the weekly pulse. Requirements come from [problemStatement.md](problemStatement.md). The pipeline and the validation gate come from [architecture.md](architecture.md). Phase order, planned tests, and the acceptance checklist come from [implementation-plan.md](implementation-plan.md). Case ids come from [edge-case.md](edge-case.md). This file maps evals to those ids.

Evals follow the phases. A phase is scored when its behavior exists. Spec documents are the rubric, not eval targets.

## Two kinds of eval

**Gate evals** (`EV-GATE`, and delivery checks `EV-DEL`) are binary. Automated tests grade them where the implementation plan names a test file. Delivery checks are graded by the operator against the Doc, the draft, and the run record. A model does not grade gate evals. Quote wording is proved by exact substring containment. Action counts must match cluster stats. The note must be at or under 250 words. Identifiers must be absent. Themes must stay inside Onboarding, KYC, Payments, Statements, and Withdrawals.

**Quality evals** (`EV-QUAL`) cover judgments the gate cannot prove: the theme fits the review, the quote represents that theme, the action is a concrete next step for Product, Support, or Leadership, and the note can be scanned in about a minute. A human scores these. A model may suggest a score only as a draft for that human. A passing quality score cannot override a failed gate.

`EV-MOD` is optional. Phase 8 can pass with it skipped.

A gate eval passes only when every related assertion passes. One failed assertion fails that eval and fails the run at the phase that owns the stop.

## 1. Config and ingest

| Id | Phase | Measures | Input | Grader | Pass threshold | Edge cases | Planned test |
| --- | --- | --- | --- | --- | --- | --- | --- |
| EV-GATE-01 | 1 | `window_weeks` stays in 8–12, default 12. `max_themes` stays 5. A missing column map is rejected. `package_id` is `com.nextbillion.groww`. `default_run_mode` is `local` or `deliver`. Packaging templates include `{week}`. | `config/pipeline.yaml` | Automated test | 7, 13, `max_themes` 4, `max_themes` 6, a missing map, and an unknown run mode each fail the loader. 8, 12, and an omitted window load, and the omitted window is 12. Default mode is `local`. | EC-WIN-01, EC-WIN-02, EC-THM-06, EC-EXP-03 | `tests/test_config.py` |
| EV-GATE-02 | 2 | Fetch writes a local public export for `com.nextbillion.groww`. A missing export or unmapped required columns stop ingest. Offline tests may use a fixture instead of a live pull. | Fixture export or mocked fetch | Automated test | Mocked fetch writes inbox CSV with mapped columns. Ingest stops with a named reason and writes no partial note when the export is missing or unmapped. | EC-EXP-01, EC-EXP-02, EC-EXP-10 | `tests/test_fetch.py`, `tests/test_ingest.py` |
| EV-GATE-03 | 2 | Row skips, optional title, dedupe, identity-column drop, emoji strip, short-text and non-English skips, and the default inbox path. | Fixture export, processed reviews | Automated test | A blank rating, blank text, and bad date are counted and skipped. A missing title stays blank. A present title is kept. Duplicate date, rating, and text collapse to one id. Reviewer name, profile name, and device or user id are absent from processed data and logs. Emojis are removed while words remain. Text under 8 words is skipped. Non-English text is skipped and English text is kept. The default `export_path` is `data/inbox/`. | EC-EXP-04, EC-EXP-05, EC-EXP-06, EC-EXP-07, EC-EXP-08, EC-EXP-09, EC-EXP-11, EC-EXP-12, EC-EXP-13 | `tests/test_ingest.py` |

## 2. Window and privacy

| Id | Phase | Measures | Input | Grader | Pass threshold | Edge cases | Planned test |
| --- | --- | --- | --- | --- | --- | --- | --- |
| EV-GATE-04 | 2 | The date window drops and counts older reviews. An empty window writes no placeholder pulse. A span under 8 weeks stops unless config marks it as the full export. A marked short span keeps the actual dates and adds no invented reviews. | Fixture export, processed reviews | Automated test | An in-window review is kept and an older one is counted outside. An all-old file writes no `pulse.txt`. An unmarked 6-week file stops. A marked short file keeps its real count, and the later header shows those dates. | EC-WIN-03, EC-WIN-04, EC-WIN-05, EC-WIN-06, EC-GATE-01 | `tests/test_ingest.py` |
| EV-GATE-05 | 3 | Emails, phones, `@handles`, and long account-like tokens are removed before classification, quoting, and any model call. | Processed reviews | Automated test | Each pattern is removed and surrounding words remain. An identifier-only review is dropped. The redacted id is stable. Theme-stage input contains no raw email and no reviewer name. | EC-PRI-01, EC-PRI-02, EC-PRI-03, EC-PRI-04, EC-PRI-05, EC-PRI-06, EC-PRI-07 | `tests/test_privacy.py` |
| EV-GATE-06 | 6 | Identifiers in the note fail the gate. `source_id` stays in `pulse.json` and stays out of `pulse.txt`. Phase 7 repeats the artifact check for the Doc and the draft. | `pulse.json`, `pulse.txt` | Automated test | A note that contains an email fails and does not call Google. A search finds `source_id` only in `pulse.json`. | EC-PRI-09, EC-PRI-11, EC-GATE-03 | `tests/test_validate.py` |

## 3. Themes

| Id | Phase | Measures | Input | Grader | Pass threshold | Edge cases | Planned test |
| --- | --- | --- | --- | --- | --- | --- | --- |
| EV-GATE-07 | 4 | At most five codebook themes. Unthemed reviews stay out of the ranking. Hit ties follow codebook order. Equal counts rank the lower average rating first. Cluster stats match the reviews. | Processed reviews | Automated test | A zero-hit review is `unthemed` and uncounted. Equal KYC and Payments hits assign KYC. Equal counts rank the lower average first. A sixth name cannot be stored. The KYC examples assign KYC. `count`, `average_rating`, and `low_rating_count` match a hand count. | EC-THM-01, EC-THM-02, EC-THM-03, EC-THM-05, EC-THM-07, EC-THM-08 | `tests/test_themes.py` |
| EV-GATE-08 | 6 | Fewer than three populated themes set the short-corpus flag and fail the gate unless config allows that flag. Allowing the flag still requires exactly 3 quotes and 3 actions. | Processed reviews, `pulse.json` | Automated test | A one-theme fixture sets the flag and does not pad. With the flag disallowed, the gate fails and reports that theme. With the flag allowed, one theme and one quote still fail. A fourth theme, a wrong rank order, or six names fails. | EC-THM-04, EC-GATE-04, EC-GATE-05, EC-GATE-09, EC-GATE-10 | `tests/test_themes.py`, `tests/test_validate.py` |

## 4. Quotes and actions

| Id | Phase | Measures | Input | Grader | Pass threshold | Edge cases | Planned test |
| --- | --- | --- | --- | --- | --- | --- | --- |
| EV-GATE-09 | 5 | Exactly 3 quotes, one per top theme, each an exact contiguous span of 8–30 words from that theme’s redacted reviews, preferring whole sentences. A theme with no safe span stops the run with no stand-in sentence. | Processed reviews, `pulse.json` | Automated test | Spans under 8 or over 30 words are skipped. Unsafe or duplicate spans are skipped. A title span may be copied whole. A whole sentence wins over a fragment when one fits. Three quotes each sit inside a review of the matching theme. A theme with no safe span produces no generated sentence. | EC-QA-01, EC-QA-02, EC-QA-03, EC-QA-04, EC-QA-05, EC-QA-10, EC-PRI-08 | `tests/test_quotes.py`, `tests/test_narrative.py` |
| EV-GATE-13 | 5 | LLM-worded summary, theme insights, and actions (Groq `openai/gpt-oss-120b`) are grounded or replaced. The LLM sees only cluster stats and trimmed redacted reviews, and never writes quotes, counts, ratings, theme names, or the title line. | `pulse.json`, captured prompt | Automated test | A grounded response fills all three. A summary with an out-of-data number, trend claim, or hype word is dropped. An insight with a number or outside theme is dropped. An action with a wrong count, extra number, missing owner or theme, or out-of-pulse theme falls back to the template. No key or unreachable LLM gives code-built text and the note still composes. Over the word cap, LLM prose is shed before quotes change. Quotes stay exact substrings. | EC-QA-11, EC-QA-12, EC-QA-13, EC-QA-14, EC-QA-15 | `tests/test_narrative.py` |
| EV-GATE-10 | 6 | Exactly 3 actions. Each names one top theme and copies a count from that cluster. A paraphrase fails containment. | `pulse.json`, redacted reviews | Automated test | A changed word fails. A cited count that disagrees with the cluster fails. An action that names a theme outside the top 3 fails. A tightened action that drops the theme or the count fails. The good fixture passes. | EC-QA-06, EC-QA-07, EC-QA-08, EC-QA-09, EC-GATE-08 | `tests/test_quotes.py`, `tests/test_validate.py` |

## 5. Note

| Id | Phase | Measures | Input | Grader | Pass threshold | Edge cases | Planned test |
| --- | --- | --- | --- | --- | --- | --- | --- |
| EV-GATE-11 | 5 | The note has the architecture’s shape. The header counts toward 250 words. The Doc title, email subject, and run log do not. Over 250 words shortens actions first, then reruns quote selection at a lower maximum, and never edits a quote in place. Still over 250 fails and does not call MCP. | `pulse.txt` | Automated test | Shape matches the header, theme lines, three quote bullets, and three actions. `word_count` equals the words in `pulse.txt` and includes the header. Quotes are unchanged on the action-shortening pass. A shorter replacement quote is a new verbatim span. 251 words, and a note still over 250 after the shorter pass, fail with no Google call. | EC-LEN-01, EC-LEN-02, EC-LEN-03, EC-LEN-04, EC-LEN-05, EC-GATE-02 | `tests/test_validate.py` |

## 6. Local run

| Id | Phase | Measures | Input | Grader | Pass threshold | Edge cases | Planned test |
| --- | --- | --- | --- | --- | --- | --- | --- |
| EV-GATE-12 | 6 | A passing local run writes the artifacts and leaves delivery ids empty. A failing gate preserves a previous good note and does not call Google. `--mode local` / `--no-deliver` never delivers even when MCP is present. | `pulse.json`, `pulse.txt`, RunRecord stub | Automated test | A pass writes both files. `doc_id`, `doc_url`, and `draft_id` are empty. Mode is `local`. The payload has no send flag. `run.py` loads no HTTP client. A failed gate leaves the previous `pulse.txt` bytes unchanged and writes no placeholder. | EC-GATE-01, EC-GATE-06, EC-GATE-07, EC-GATE-11 | `tests/test_validate.py` |

## 7. Delivery

These start in Phase 7, after Docs and Gmail MCP tools are connected. The grader is the operator. No delivery test file is named in the plan. A missing connector does not add a REST client.

| Id | Phase | Measures | Input | Grader | Pass threshold | Edge cases | Planned test |
| --- | --- | --- | --- | --- | --- | --- | --- |
| EV-DEL-00 | 0 | Readiness for the intended mode. Local needs config and export path. Deliver needs authenticated Docs and Gmail MCP with create, update, URL, and create-draft (no send). | Environment, `pipeline.yaml` | Human | Local checklist true before Phases 1–6 on a fresh machine. Deliver checklist true before Phase 7. | EC-DEL-10 | None named |
| EV-DEL-01 | 7 | Docs or Gmail capability missing keeps the local artifact. | `pulse.txt` | Human | Preflight stops. `data/out/` is unchanged. No draft is created. `src/` has no Google REST client. | EC-DEL-01, EC-DEL-10 | None named |
| EV-DEL-02 | 7 | A Docs failure creates no draft. | Doc | Human | A failed create or update makes no Gmail create-draft call and stores no URL the publisher did not return. | EC-DEL-02 | None named |
| EV-DEL-03 | 7 | The Doc body matches `pulse.txt`. The first run creates the doc. A same-week rerun updates that doc and creates a new draft. | Doc, `pulse.txt` | Human | The Doc body equals `pulse.txt`. The rerun keeps the same `doc_id`, writes a new `draft_id`, and does not send the previous draft. | EC-DEL-03, EC-DEL-04 | None named |
| EV-DEL-04 | 7 | The draft is to the configured recipient, subject from `email_subject_template`, and is not sent. A short-body connector gets the URL plus one pointer sentence. The Doc still holds the full note. No identifier or `source_id` appears. | Draft, Doc, `pulse.txt` | Human | The mailbox shows a draft with that To and subject. The body is the note plus the URL, or the short pointer. The Doc still equals `pulse.txt`. No send, schedule, or forward call ran. | EC-DEL-05, EC-DEL-06, EC-PRI-10, EC-PRI-11 | None named |
| EV-DEL-05 | 7 | The completed run record holds audit fields after both calls succeed. | `data/runs/{week}.json` | Human | The file has week, mode `deliver`, timestamps, gate result, window, counts, `doc_id`, `doc_url`, and `draft_id`. | EC-DEL-07, EC-DEL-09 | None named |
| EV-DEL-06 | 1 | Credentials stay out of config, the repo, and the publish prompt. | `config/pipeline.yaml`, repo, publish prompt | Human | A search finds no token or client secret. The prompt carries the validated note and the recipient. | EC-DEL-08 | None named |
| EV-DEL-07 | 7 | Resume paths work: deliver-only from validated artifacts; draft-only after Docs success. Deliver without a gate pass is refused. | `data/out/`, RunRecord | Human | Deliver-only does not require refetch. Draft-only keeps `doc_id`. Ungated deliver creates no Doc. | EC-DEL-11, EC-DEL-12, EC-DEL-13 | None named |
| EV-DEL-08 | 8 | Privacy spot-check on note, Doc, and draft; packaging titles match templates; operator runbook exists. | Note, Doc, draft, runbook | Human | No identifier pattern or `source_id` in stakeholder artifacts. Titles match templates. Runbook lists local, deliver, and resume. | EC-DEL-14, EC-DEL-09 | None named |

## Quality

Phase 5 owns these rubrics. Phase 8 repeats them on the real weekly note and, for scannability, on the Doc. The human marks each item fit or not fit. The pass threshold is every item fit. A model suggestion is a draft for the human and is not the score.

| Id | Phase | Measures | Input | Grader | Pass threshold | Edge cases | Planned test |
| --- | --- | --- | --- | --- | --- | --- | --- |
| EV-QUAL-01 | 5 | The theme label fits the review behind each quote. | `pulse.json`, redacted reviews | Human | All 3 source reviews fit the theme named on that quote. | None. The gate proves the label is in the codebook, not that it fits. Nearest case: EC-THM-07. | None named |
| EV-QUAL-02 | 5 | Each quote represents its theme, beyond being a verbatim span. | `pulse.txt`, redacted reviews | Human | All 3 quotes are representative of the named theme. | None. Containment is EV-GATE-09. Nearest case: EC-QA-05. | None named |
| EV-QUAL-03 | 5 | Each action is a concrete next step for Product, Support, or Leadership. | `pulse.txt` | Human | All 3 actions are concrete and usable by one of those audiences. Count honesty stays on EV-GATE-10. | None. Nearest case: EC-QA-06. | None named |
| EV-QUAL-04 | 5 | The note is scannable in about a minute. | `pulse.txt`. On Phase 8, the Doc. | Human | After one read of about a minute, the reader can restate the 3 themes, the 3 quotes, and the 3 actions. | None. Shape is EV-GATE-11. Nearest case: EC-LEN-04. | None named |

## 8. Acceptance scorecard

Run this once after a weekly fetch into `data/inbox/`, Phase 6 passes, and Phase 7 has published. Fill Pass or Fail for that week. The week is accepted only when every `EV-GATE` and every `EV-DEL` for that run passes, and every `EV-QUAL` meets its threshold. `EV-MOD` may be skipped.

Pending means this export has not been scored yet. `python src/acceptance.py` grades the automated part and writes `data/runs/{week}.acceptance.json`; the operator steps are in [runbook.md](runbook.md).

Scored week: **2026-W52** (export 2026-09-30 to 2026-12-22, 1444 reviews in window, LLM-worded note, draft `r1800818757444958072` to `aiawtomation@gmail.com`). Automated checks: 14 of 14 pass. Operator: EV-QUAL-01 to 04 all fit; Doc opened in the browser; draft confirmed to `aiawtomation@gmail.com` and not sent. **Week accepted.** Launch close-out reran the same window from the localhost console (`skip-fetch`, run date 2026-12-23), updated the stored Doc in place, and created this new unsent draft.

Earlier W52 attempts failed EV-QUAL-02 on the Payments quote (a withdrawal-style "settlement" mention, then a rare UPI-restriction complaint, then a messy run-on naming a competitor). Fixes: tighter theme lexicons, quote ranking for single-theme, tidy, competitor-free, typical complaints, and passing the chosen quotes into the LLM prompt so insights match them.

| Acceptance checklist item | Eval ids | Result (2026-W52) |
| --- | --- | --- |
| Reviews are the Groww app `com.nextbillion.groww`, from the pipeline-fetched public export, inside 8–12 weeks | EV-GATE-01, EV-GATE-02, EV-GATE-04 | Pass (11.9 weeks) |
| The note shows the top 3 themes from at most 5 clustered themes | EV-GATE-07, EV-GATE-08, EV-QUAL-01 | Pass (quotes sourced from Withdrawals, Payments, and KYC reviews) |
| The note shows 3 verbatim quotes, each traceable to a redacted review | EV-GATE-09, EV-GATE-10, EV-QUAL-02 | Pass |
| The note shows 3 actions whose counts match the clusters | EV-GATE-10, EV-QUAL-03 | Pass |
| The note is one page and ≤ 250 words | EV-GATE-11, EV-QUAL-04 | Pass (226 words) |
| The Doc a stakeholder opens matches that note | EV-DEL-03 | Pass (MCP read-back, and operator opened the Doc) |
| A Gmail draft to self or an alias contains the note or links to the Doc | EV-DEL-04 | Pass (draft to `aiawtomation@gmail.com`) |
| The draft was not sent | EV-DEL-04 | Pass (operator confirmed the Gmail draft) |
| No username, email, device id, or reviewer name appears in the processed data, the note, the Doc, or the draft | EV-GATE-03, EV-GATE-05, EV-GATE-06, EV-DEL-04 | Pass |
| No OAuth or Google REST client exists in `src/` | EV-DEL-01, EV-DEL-06 | Pass |
| Doc title and email subject match packaging templates | EV-DEL-04, EV-DEL-08 | Pass |
| Privacy spot-check on note, Doc, and draft passes | EV-DEL-08 | Pass |
| Run record has mode, timestamps, gate result, doc URL, and draft id | EV-DEL-05 | Pass |

Phase 8 also requires `data/runs/{week}.json` to hold a doc URL and a draft id. That exit check is EV-DEL-05. Privacy spot-check and packaging are EV-DEL-08.

## 9. Optional model labels

Run these only after EV-GATE-07 passes. They are off the acceptance path. Phase 8 can pass with this whole section skipped.

| Id | Phase | Measures | Input | Grader | Pass threshold | Edge cases | Planned test |
| --- | --- | --- | --- | --- | --- | --- | --- |
| EV-MOD-01 | Optional | Label agreement with the closed set. Labels outside the five themes are rejected. A codebook label may replace the rule assignment. | Processed reviews | Automated test | A returned Other leaves the lexicon label in place. A returned KYC on a codebook member may be stored. No sixth theme is stored. | EC-MOD-01, EC-MOD-02 | None named |
| EV-MOD-02 | Optional | The model writes no quote text and sees no unredacted review. With the model off, the rule path still passes the local gate. | Model input, `pulse.json` | Automated test | Every quote remains an exact substring of a redacted review. Raw emails, phones, handles, and reviewer names are absent from the model input. A rule-only run still passes EV-GATE-12. | EC-MOD-03, EC-MOD-04, EC-MOD-05 | `tests/test_quotes.py`, `tests/test_validate.py` for the rule-only path |

## Gate evals and edge cases

| Gate eval | Edge cases |
| --- | --- |
| EV-GATE-01 | EC-WIN-01, EC-WIN-02, EC-THM-06, EC-EXP-03 |
| EV-GATE-02 | EC-EXP-01, EC-EXP-02, EC-EXP-10 |
| EV-GATE-03 | EC-EXP-04, EC-EXP-05, EC-EXP-06, EC-EXP-07, EC-EXP-08, EC-EXP-09, EC-EXP-11, EC-EXP-12, EC-EXP-13 |
| EV-GATE-04 | EC-WIN-03, EC-WIN-04, EC-WIN-05, EC-WIN-06, EC-GATE-01 |
| EV-GATE-05 | EC-PRI-01, EC-PRI-02, EC-PRI-03, EC-PRI-04, EC-PRI-05, EC-PRI-06, EC-PRI-07 |
| EV-GATE-06 | EC-PRI-09, EC-PRI-11, EC-GATE-03 |
| EV-GATE-07 | EC-THM-01, EC-THM-02, EC-THM-03, EC-THM-05, EC-THM-07, EC-THM-08 |
| EV-GATE-08 | EC-THM-04, EC-GATE-04, EC-GATE-05, EC-GATE-09, EC-GATE-10 |
| EV-GATE-09 | EC-QA-01, EC-QA-02, EC-QA-03, EC-QA-04, EC-QA-05, EC-QA-10, EC-PRI-08 |
| EV-GATE-13 | EC-QA-11, EC-QA-12, EC-QA-13, EC-QA-14, EC-QA-15 |
| EV-GATE-10 | EC-QA-06, EC-QA-07, EC-QA-08, EC-QA-09, EC-GATE-08 |
| EV-GATE-11 | EC-LEN-01, EC-LEN-02, EC-LEN-03, EC-LEN-04, EC-LEN-05, EC-GATE-02 |
| EV-GATE-12 | EC-GATE-01, EC-GATE-06, EC-GATE-07, EC-GATE-11 |

## Failure conditions and the evals that fail the run

| Implementation-plan failure | Evals that fail the run |
| --- | --- |
| Export missing or columns unmapped | EV-GATE-02 |
| No reviews in the window | EV-GATE-04 |
| Fewer than 3 themes, and short-corpus is not allowed | EV-GATE-08 |
| A top theme has no safe quote | EV-GATE-09 |
| Note still over 250 words after shorter quotes | EV-GATE-11 |
| Identifier pattern in the note | EV-GATE-06 |
| Docs or Gmail tool missing | EV-DEL-01, EV-DEL-00 |
| Docs call fails | EV-DEL-02 |
| Same week rerun | EV-DEL-03 fails the run when a second doc is created or the previous draft is sent |
| Deliver without gate / resume misuse | EV-DEL-07 |
| Privacy spot-check or packaging failure | EV-DEL-08 |

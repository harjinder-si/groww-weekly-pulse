# Implementation Plan — Groww Weekly Review Pulse

Phase-wise build plan for [architecture.md](architecture.md), scoped to [problemStatement.md](problemStatement.md).

Build the local pipeline first. Publish only after a note passes the validation gate. Google Docs and Gmail are reached by the agent through MCP tools. This plan never adds an OAuth client or a Google REST client for Docs/Gmail. Reviews are pulled by a pipeline fetch stage (public, no store login) into a local export under `data/inbox/`.

Operator runs have explicit modes: **local** (note only, no MCP) and **deliver** (Docs + Gmail after the gate). Same-week reruns are idempotent on the Doc and resumable when only one delivery step failed. A scheduler, a public web app, and a database are out of scope. The operator may start the same weekly path from the CLI or from a localhost console (`python src/web.py`). Professional weekly delivery comes from those modes, packaging templates, a rich run record, and a privacy spot-check. Mail is never sent.

Docs and Gmail connectors are not available in the current workspace. Phases 0–6 can finish without them. Phase 7 starts only after both connectors are connected and Phase 0’s delivery checklist passes.

## How to use this plan

Complete the phases in order. A phase is done when its exit checks pass. Leave that phase’s files in place and start the next one. The optional phase stays off the critical path.

| Phase | Name | Architecture stages | Blocks |
| --- | --- | --- | --- |
| 0 | Prerequisites | Readiness only | Live deliver and acceptance |
| 1 | Foundation | Config, layout, shared records | Everything else |
| 2 | Fetch, ingest and window | 2, 3, 4 | Theme and quote work |
| 3 | Privacy | 5 | Classification and quoting |
| 4 | Themes | 6, 7 | Quote, action, and note work |
| 5 | Note | 8, 9, 10 | The gate |
| 6 | Gate and local run | 11, local half of 14 | Delivery |
| 7 | Docs and Gmail | 1, 12, 13, rest of 14 | Acceptance |
| 8 | Acceptance | Weekly run in the architecture | Project done |
| Optional | Model theme labels | Optional classifier only | Nothing |

```mermaid
flowchart LR
  p0[0 Prerequisites] --> p1[1 Foundation]
  p1 --> p2[2 Ingest and window]
  p2 --> p3[3 Privacy]
  p3 --> p4[4 Themes]
  p4 --> p5[5 Note]
  p5 --> p6[6 Gate and local run]
  p6 --> p7[7 Docs and Gmail]
  p7 --> p8[8 Acceptance]
```

## Phase 0 — Prerequisites

**Goal.** Confirm the operator can run a weekly pulse without guessing keys, paths, or MCP readiness.

**Checklist (no code required to mark Phase 0 done for local-only work)**

- `config/pipeline.yaml` exists with `package_id`, `recipient`, `export_path`, and column map.
- Review source path is known: weekly path fetches into `data/inbox/`; offline tests may use `tests/fixtures/`.
- For **local** mode only: no Docs/Gmail MCP required. Phases 1–6 proceed.
- For **deliver** mode and Phase 7+: Docs MCP exposes create, update, and URL return; Gmail MCP exposes create-draft with no send in the called path; both connectors are authenticated in the environment.
- `recipient` is a real operator mailbox or alias (not a placeholder) before the first live deliver.
- Optional model theme labels need an LLM key only if that optional phase is enabled. The critical path does not require one.

**Exit checks**

- Local checklist items are true before Phase 1 continues on a fresh machine.
- Deliver checklist items are true before Phase 7 starts. Missing MCP keeps Phase 6 artifacts and does not add a REST fallback.

**Done when.** EV-DEL-00 (readiness) passes for the intended mode. Scoring is in [evals.md](evals.md).

## Phase 1 — Foundation

**Goal.** Create the project skeleton, the config the rest of the pipeline reads, and the shared data records.

**Build**

- Add the directories from the architecture layout: `data/inbox/`, `data/processed/`, `data/out/`, `data/runs/`, `src/`, `config/`, `tests/`.
- Add `config/pipeline.yaml` with the architecture defaults:
  - `package_id`: `com.nextbillion.groww`
  - `window_weeks`: `12` (allowed range 8–12)
  - `max_themes`: `5`
  - `pulse_theme_count`: `3`
  - `quote_count`: `3`
  - `action_count`: `3`
  - `max_words`: `250`
  - `recipient`: operator or alias
  - `export_path`: `data/inbox/`
  - `locale`: `en_IN`, `country`: `in`, `fetch_count`: max public reviews to pull
  - `default_run_mode`: `local` (allowed: `local`, `deliver`)
  - `doc_title_template`: `Groww weekly pulse — {week}`
  - `email_subject_template`: `Groww weekly pulse — {week}`
  - an explicit column map for rating, title, text, and date
  - a list of identity columns to drop (reviewer name, profile name, device or user ids)
- Add a config loader that rejects a window outside 8–12, a theme cap other than 5, a missing column map, and an unknown `default_run_mode`.
- Add shared records for Review, Cluster, Pulse, and RunRecord using the fields in the architecture. `source_id` stays on the local Pulse and is omitted from any text meant for Docs or Gmail. RunRecord holds week, mode, timestamps, gate result, window, counts, and delivery ids.
- Add a small synthetic export fixture under `tests/fixtures/` for later phases. Label it as fixture data. Offline tests may point at the fixture. The weekly run fetches into `data/inbox/` then ingests that file.
- Pin the Python version and a dependency file. Keep the dependency set limited to what fetch, ingest, dates, and tests need.
- Plan a thin operator CLI surface for later phases (`run --mode local|deliver`, `deliver` resume). Implementation lands in Phase 6–7; Phase 1 only reserves config keys and record fields.

**Exit checks**

- The directories exist and config loads, including `default_run_mode` and packaging templates.
- An out-of-range `window_weeks` fails the loader with a named reason.
- An unknown run mode fails the loader with a named reason.
- The fixture is never read as the production export unless a test points at it.

**Done when.** EV-GATE-01 and EV-DEL-06 pass. Scoring is in [evals.md](evals.md). The situations behind those ids are in [edge-case.md](edge-case.md).

## Phase 2 — Fetch, ingest and window

**Goal.** Pull public Groww reviews into a local export, then turn that export into reviews inside the date window, with identity columns already gone.

**Covers.** Review fetch, export ingest, and date window. Architecture stages 2, 3, and 4.

**Build**

- Implement `src/fetch.py`.
  - Pull public reviews for `package_id` (no Play Console login / no store OAuth) using `google-play-scraper`.
  - Write one CSV under `export_path` (`data/inbox/`) using the configured column names (rating, title, text, date). Omit reviewer identity columns from the written file.
  - Stop with a named reason on network failure or zero reviews (`fetch_failed:…`, `fetch_empty:…`).
- Implement `src/ingest.py`.
- Accept one CSV or JSON file from `export_path` (the file fetch wrote, or a fixture path in tests).
- Map columns only through the config map. An unmapped required field (rating, text, date) stops ingest. Title is optional.
- Drop identity columns at read time. Do not write them to `data/processed/` or logs.
- Parse dates and ratings. A row with an unusable date or empty text is counted and skipped.
- After mapping, clean and filter text in this order before id hash, dedupe, and window:
  1. Strip emojis from title and text.
  2. Discard a review whose remaining text has fewer than 8 words (count and skip with reason `short_text`).
  3. Discard a review that is not English (count and skip with reason `non_english`).
- Build each review id as a hash of date, rating, and cleaned text. Deduplicate on that id.
- Apply the window: default 12 weeks ending on the run date. Keep reviews inside the window. Record how many fell outside it, plus the actual earliest and latest date kept.
- If the export spans fewer than 8 weeks, continue only when config marks that span as the full export. The header in Phase 5 must show those actual dates.
- Write the windowed reviews to `data/processed/`.

**Tests.** `tests/test_fetch.py` and `tests/test_ingest.py`

- Fetch (mocked) writes a CSV under inbox with the configured columns and no reviewer-name column.
- Fetch uses `package_id` from config; empty or failed pull raises a named reason.
- Known columns map into rating, title, text, and date.
- An unknown file shape fails and writes no partial note.
- A reviewer-name column is absent from the output file.
- Rows older than the window are dropped and counted.
- A window set below 8 or above 12 never reaches ingest; Phase 1 already rejects it.
- Two identical reviews collapse to one id.
- Emojis are stripped from title and text while surrounding words are kept.
- A review with fewer than 8 words after emoji strip is skipped.
- A non-English review is skipped; an English review is kept.

**Exit checks**

- A weekly path can fetch into `data/inbox/` then ingest; offline tests may skip live fetch and point ingest at the fixture.
- A fixture export produces a processed file whose records contain only id, rating, title, text, and date.
- A missing export (after fetch did not run or failed to write) stops at ingest with a named reason.
- Processed review text has no emojis, at least 8 words, and is English.

**Done when.** EV-GATE-02, EV-GATE-03, and EV-GATE-04 pass. Scoring is in [evals.md](evals.md). The situations behind those ids are in [edge-case.md](edge-case.md).

## Phase 3 — Privacy

**Goal.** Later stages only ever see redacted text.

**Covers.** Redaction. Architecture stage 5. Runs before classification, quote selection, and any model call.

**Build**

- Implement `src/privacy.py`.
- Redact, in title and text:
  - email addresses
  - phone numbers
  - `@handles`
  - long hex or numeric tokens that look like device or account ids
- Drop a review whose title and text are empty after redaction.
- Recompute the review id from date, rating, and redacted text, matching the architecture rule for the stored id.
- Write redacted reviews to `data/processed/`. Raw windowed output from Phase 2 is input to this stage, not the input to themes.

**Tests.** `tests/test_privacy.py`

- An email, a phone number, an `@handle`, and a long account-like token are removed.
- A review that is only an email is dropped.
- Redaction output contains none of the dropped identity columns from Phase 2.
- The same review redacted twice yields the same id.

**Exit checks**

- A fixture row that mixes a sentence with an email keeps the sentence and loses the email.
- Processed files used downstream have no identifier pattern from this phase’s rules.

**Done when.** EV-GATE-05 passes. Scoring is in [evals.md](evals.md). The situations behind those ids are in [edge-case.md](edge-case.md).

## Phase 4 — Themes

**Goal.** Assign every review to one of five themes, or leave it unthemed, then rank the themes that actually occur.

**Covers.** Classifier and ranker. Architecture stages 6 and 7.

**Build**

- Implement `src/themes.py`.
- Codebook, in this order: Onboarding, KYC, Payments, Statements, Withdrawals. The list length is `max_themes` (5). There is no Other theme.
- Add a lexicon per theme using phrases a Groww review would use. Seed KYC with the architecture examples (`kyc`, `pan`, `verification`, `rejected documents`) and give the other four themes the same kind of list.
- Assign the theme with the most lexicon hits. A generic phrase such as purchase, payout, or order history cannot assign a theme on its own. Ties break by codebook order. Zero eligible hits stay `unthemed`.
- Unthemed reviews stay in the processed set and stay out of the ranking.
- Build a cluster per assigned theme with `count`, `average_rating`, and `low_rating_count` (ratings 1 and 2).
- Sort clusters by count descending, then by lower average rating.
- Select the first three clusters when at least three themes have reviews. If fewer than three themes have reviews, return only those clusters and a short-corpus flag. Do not invent empty themes.
- Write themed reviews and clusters to `data/processed/`.

**Tests.** `tests/test_themes.py`

- A review with only KYC phrases is KYC.
- A review with no lexicon hits is `unthemed` and is absent from clusters.
- A tie follows codebook order.
- Six distinct labels cannot appear. The codebook refuses a sixth name.
- Equal counts rank the lower average rating first.
- One or two populated themes set the short-corpus flag and do not pad to three.

**Exit checks**

- Distinct assigned themes on a fixture run are ≤ 5.
- Cluster counts equal the number of reviews tagged with that theme.

**Done when.** EV-GATE-07 passes. Scoring is in [evals.md](evals.md). The situations behind those ids are in [edge-case.md](edge-case.md).

## Phase 5 — Note

**Goal.** Produce the one-page note: top 3 themes, 3 verbatim quotes, 3 grounded actions, within 250 words.

**Covers.** Quote selector, action writer, and composer. Architecture stages 8, 9, and 10.

**Build**

- Implement `src/quotes.py`.
  - For each of the top three themes, search that theme’s redacted reviews.
  - First pass: whole sentences, or runs of consecutive sentences, of 8–30 words. Rank them by: names no competitor app, mentions the theme’s lexicon, mentions no other theme’s lexicon, tidy (capitalised, not a comma run-on, no trailing dots or star-rating chatter), complaint over wish-list phrasing (“should provide”, “please add”), a 1–2 star source, typicality per sentence (uses the words most over-represented in that theme’s reviews, so the quote shows the theme’s most common problem), lower source rating, fewer sentences, length closest to about 18 words. This avoids mid-sentence fragments in a note read by management.
  - Second pass, only when no sentence qualifies: contiguous word windows, shortest first.
  - Take the first span that is a contiguous slice of the redacted title or text, is 8–30 words, contains a lexicon phrase from that same theme, has no redaction marker and no leftover identifier pattern, and is not a duplicate of a quote already chosen.
  - Copy the span. Do not paraphrase it.
  - Store `theme`, `text`, and `source_id` on each quote.
  - If a top theme has no safe span, stop with a named reason. Do not write a stand-in sentence.
- Implement `src/actions.py`.
  - Template action per top theme (always built; it is the fallback).
  - The action names that theme and includes a next step for Product, Support, or Leadership.
  - The count in the action is `count` or `low_rating_count` from that cluster, copied from the cluster record.
  - The action names no theme outside the top three.
- LLM-worded prose (`llm` in config; `src/llm.py`, `src/narrative.py`). Provider: Groq, model `openai/gpt-oss-120b`, key from `GROQ_API_KEY`, `reasoning_effort: low`. The LLM words three things: the summary line, one insight per top theme, and the three actions. Quotes, counts, ratings, theme names, ranking, and the title line are never model-written.
  - One call per run to Groq’s OpenAI-compatible `/chat/completions` endpoint, using the Python standard library (no SDK). The key is read from the env var named in config and never stored.
  - Quotes are selected before the LLM call. The prompt has only the window dates, the review and matched counts, the top three clusters (theme, counts, average rating, 1–2 star count, owner, the verbatim quote shown for that theme so the insight describes the same problem), and up to `sample_reviews_per_theme` redacted reviews per theme, trimmed to 60 words. About 3–5k tokens per weekly run.
  - Summary (≤ `max_summary_words`): numbers may only be the review count, matched count, or a top theme’s count, 1–2 star count, or average rating. No trend or comparison claims (there is no prior-week data), no hype words, no theme outside the top three, no identifiers. Fails → code-built “Biggest theme this period” line.
  - Theme insight (≤ `max_insight_words`): no numbers, same word and theme rules. Fails → the theme line shows stats only.
  - Action (≤ `max_action_words`): starts with Product, Support, or Leadership; names its own theme; cites the cluster’s evidence count as digits; contains no other number; names no codebook theme outside the top three; no identifiers. Fails → template action.
  - No key, timeout, or unparseable response → all code-built text. Every rejection reason is recorded.
  - `pulse.json` records `summary`, `summary_source`, `theme_insights`, and `source: llm | template` on each action.
- Implement `src/compose.py`.
  - The note is the body of the management email and the Google Doc, so it reads as one. It is written once as `pulse.md` in the Markdown subset the Docs MCP tools accept (`format="markdown"`: `#`/`##`/`###` headings, `- ` bullets, `N. ` numbered items, `**bold**`), built by `src/note_markdown.py`:
  - Title (heading 1): product and “weekly review pulse”.
  - Subtitle line: actual date span, reviews in the window, and how many matched a theme, joined by “ · ”. Always code-built.
  - “Summary” (heading 2): the grounded LLM summary, or “Biggest theme this period: …” when there is none.
  - “Top themes” (heading 2): per top theme, a heading 3 with the theme name, a stats line (count · average rating · number rated 1–2 stars), and the LLM insight line when it passed its checks.
  - “What users said” (heading 2): three quoted bullets, each starting with its theme name in bold.
  - “Recommended actions” (heading 2): three numbered actions.
  - `pulse.txt` is `pulse.md` with the markers removed, exactly what `get_google_doc` reads back from the Doc (list numbers and bullets are list formatting, not text). The gate, word count, privacy checks, and fingerprint use `pulse.txt`.
  - Every line, headings included, counts toward the 250 words.
  - Count words. If the note is over 250, drop the LLM insights, then the LLM summary, then use full template actions, then short template actions. Do not edit quotes.
  - If it is still over 250, rerun quote selection with a lower maximum snippet length.
  - If it still cannot fit, stop. The failure is reported in Phase 6 and nothing is published.
  - Write `data/out/pulse.json`, `data/out/pulse.txt`, and `data/out/pulse.md` only when compose finishes. `pulse.json` keeps `source_id`. `pulse.txt` and `pulse.md` are the note stakeholders will read and do not include `source_id`. Compose stops if the Markdown would alter a quote.

**Tests.** `tests/test_quotes.py` and compose coverage in `tests/test_validate.py` once Phase 6 exists. Until then, quote tests live with this phase.

- A chosen quote is an exact substring of its source review.
- A quote is a whole sentence when one fits, not a mid-sentence fragment. `tests/test_narrative.py`
- A grounded LLM response fills the summary, insights, and actions. `tests/test_narrative.py`
- A summary with a number not in the data, a trend claim, or a hype word is dropped. An insight with a number or an outside theme is dropped. An action with a wrong count, an extra number, a missing owner or theme, or a theme outside the pulse falls back to its template.
- No API key, an unreachable LLM, or unparseable output produces code-built text and still composes a note.
- Over the word cap, LLM prose is shed in order before any quote changes.
- A quote containing an email-shaped token is skipped for the next span.
- A theme with no eligible span fails the selector.
- An action’s number matches the cluster, and the action text names that theme.
- A note over the word cap shrinks actions before any quote character changes.
- The composed note has 3 themes, 3 quotes, and 3 actions when the corpus is full.

**Exit checks**

- `data/out/pulse.txt` from the fixture is scannable, ≤ 250 words, and contains only copied quote text.
- `source_id` is in `pulse.json` and absent from `pulse.txt`.

**Done when.** EV-GATE-09, EV-GATE-11, EV-GATE-13, and the first human pass of EV-QUAL-01, EV-QUAL-02, EV-QUAL-03, and EV-QUAL-04 pass. Scoring is in [evals.md](evals.md). The situations behind those ids are in [edge-case.md](edge-case.md).

## Phase 6 — Gate and local run

**Goal.** One command runs stages 2–10 and refuses to hand off a note that breaks the pulse rules. Local mode never calls MCP.

**Covers.** Validation gate and `src/run.py`. Architecture stage 11, and the local portion of stage 14.

**Build**

- Implement `src/validate.py`. The gate receives the note, the pulse record, and the redacted source reviews. It passes only when every rule below holds.

| Rule | Pass condition |
| --- | --- |
| Themes clustered | Distinct assigned themes ≤ 5 |
| Pulse themes | Exactly 3, each present in the clusters, in ranker order. A short-corpus run fails this rule unless config explicitly allows the short-corpus flag |
| Quotes | Exactly 3, each an exact substring of a redacted review in the matching theme |
| Quote wording | Containment is the proof. A quote that is not a substring fails |
| Actions | Exactly 3. Each names one of the top 3 themes. Each cited count equals that cluster’s stats |
| Length | Note ≤ 250 words |
| Privacy | Note text matches none of the Phase 3 identifier patterns |
| Empty input | Zero in-window reviews fails. No placeholder pulse is written |
| Delivery scope | The local payload has no send flag |

- Implement `src/run.py` to execute fetch, ingest, window, redact, classify, rank, select, actions, and compose, then call the gate.
- Support explicit run modes (CLI and/or config `default_run_mode`):
  - `local` / `--mode local` / `--no-deliver`: run through the gate only. Never call Docs or Gmail.
  - `deliver`: after a gate pass, hand off to Phase 7. If MCP is missing, keep local artifacts and stop with a named reason.
- On failure, print the failed rules and write no publishable note over a previous good `pulse.txt`. Leave Google untouched.
- On success, leave `data/out/pulse.json` and `data/out/pulse.txt` for the agent. Write a local RunRecord stub under `data/runs/` with week, mode (`local`), timestamps, gate result (`pass`), window, counts, and empty `doc_id` / `doc_url` / `draft_id`.
- `run.py` returns after the local pass or the local failure when mode is `local`. It does not import a Google HTTP client. The only outbound call besides review fetch is the optional LLM action call in `src/llm.py`.

**Tests.** `tests/test_validate.py`

- A good fixture pulse passes.
- A paraphrased quote fails.
- A fourth theme on the note fails.
- A 251-word note fails.
- An email inside the note fails.
- An action count that disagrees with the cluster fails.
- An empty window fails and does not write a placeholder note.
- A passing run in `local` mode leaves Docs and Gmail uncalled. Assert the run function’s result stops at the local artifact.
- `--mode local` / `--no-deliver` never invokes delivery even when MCP tools are present.

**Exit checks**

- `python src/run.py --mode local` on the fixture either passes the gate or stops with a named rule.
- A passing run’s `pulse.txt` is the only text eligible for Phase 7.
- The local RunRecord stub exists with mode `local` and empty delivery ids.

**Done when.** EV-GATE-06, EV-GATE-08, EV-GATE-10, and EV-GATE-12 pass. Scoring is in [evals.md](evals.md). The situations behind those ids are in [edge-case.md](edge-case.md).

## Phase 7 — Docs and Gmail

**Goal.** Put a passing note in a Google Doc, then create a Gmail draft that contains the note or a clear pointer to that doc. Support resume and same-week idempotency so delivery is professional and safe to retry.

**Covers.** Preflight, Docs publisher, Gmail drafter, and the rest of the run record. Architecture stages 1, 12, and 13.

**Start condition.** Phase 0 deliver checklist passes. Docs MCP exposes create and update. Gmail MCP exposes create-draft. If either capability is missing, keep the local artifact from Phase 6 and stop. Do not add a REST fallback.

**Build**

- Preflight lists connected MCP tools and checks for:
  - create a document with a title and body
  - update a document body by id
  - return a document URL
  - create a draft with to, subject, and body
- Confirm create-draft has no send step in the path this phase calls.
- The agent reads `data/out/pulse.txt` and `data/out/pulse.json` only after Phase 6 passes.
- Support resume paths without refetching reviews:
  - `deliver` / `--mode deliver` after a gate-passed local run: publish from existing `data/out/` artifacts.
  - If Docs succeeded and Gmail failed: retry draft only, reusing stored `doc_id` and `doc_url`.
  - If gate has not passed, refuse deliver and point the operator at local mode first.
- Publish the note as the document body without rewriting it: `pulse.md` with `format="markdown"`, so the Doc has real headings, bold, and lists and reads back as `pulse.txt`.
  - Document title from `doc_title_template` (default `Groww weekly pulse — {week}`).
  - No prior doc id for that week: create the document.
  - A doc id already stored for that week: update that document.
- Read the returned document id and URL into the run record before drafting.
- If the Docs call fails, do not create a draft. Record partial status (`docs_failed`) without inventing a URL.
- Create a draft to `recipient`.
  - Subject from `email_subject_template` (default `Groww weekly pulse — {week}`).
  - Body: the note, then the document URL on its own line. This is the plain-text part.
  - `html_body`: the same note rendered from `pulse.md` as HTML (headings, bold theme names, lists), ending with a link to the Doc. The draft is multipart/alternative.
  - If the connector only accepts a short body, send the URL plus one sentence pointing at the doc. The doc still holds the full note.
- Do not call send, schedule, or forward.
- Write `data/runs/{week}.json` as a full RunRecord: week, mode (`deliver`), started/finished timestamps, gate result, window, counts, `doc_id`, `doc_url`, `draft_id`, and last step status.
- Same-week idempotency: update the stored doc; create a new draft; never send the previous draft.
- Credentials stay in the MCP connector. They do not appear in `config/pipeline.yaml`, the repo, or the publish prompt.

**Exit checks**

- Preflight with both connectors missing leaves `data/out/` unchanged and creates no draft.
- A passing note produces a Doc whose body matches `pulse.txt`, and a draft whose body is that note plus the URL, or the short pointer plus the URL.
- The draft remains a draft.
- `source_id` is not in the Doc or the draft.
- A second run in the same week updates the same doc id.
- Deliver-only after a local pass does not refetch or recompose when artifacts are already valid.
- Draft-only resume after Docs success does not create a second doc for that week.

**Done when.** EV-DEL-01, EV-DEL-02, EV-DEL-03, EV-DEL-04, EV-DEL-05, and EV-DEL-07 pass. Scoring is in [evals.md](evals.md). The situations behind those ids are in [edge-case.md](edge-case.md).

## Phase 8 — Acceptance

**Goal.** Show the definition of done on one real weekly export, with a privacy spot-check and a short operator runbook.

**Build**

- Run the pipeline so fetch pulls public Groww reviews into `data/inbox/`, then Phase 6 (`local` then `deliver`) and Phase 7 complete on that export.
- Confirm the pulled package is `com.nextbillion.groww` and the window is 8–12 weeks.
- Open the Google Doc and the Gmail draft and compare them with the local note.
- Privacy spot-check: scan `pulse.txt`, Doc body, and draft body for Phase 3 identifier patterns and for `source_id`. Fail acceptance if any match.
- Add a short operator runbook (in docs or README section): how to run local, how to deliver, how to resume after a partial failure, and that mail is never auto-sent.

**Acceptance checklist**

| Done when | Source |
| --- | --- |
| Reviews are the Groww app `com.nextbillion.groww`, from the pipeline-fetched public export, inside 8–12 weeks | Problem statement, definition of done 1 |
| The note shows the top 3 themes from at most 5 clustered themes | Pulse specification |
| The note shows 3 verbatim quotes, each traceable to a redacted review | Pulse specification |
| The note shows 3 actions whose counts match the clusters | Pulse specification |
| The note is one page and ≤ 250 words | Pulse specification |
| The Doc a stakeholder opens matches that note | Definition of done 3 |
| A Gmail draft to self or an alias contains the note or links to the Doc | Definition of done 4 |
| Doc title and email subject match the packaging templates for that week | Delivery packaging |
| The draft was not sent | Problem statement, out of scope |
| No username, email, device id, or reviewer name appears in the processed data, the note, the Doc, or the draft | Privacy constraint |
| Privacy spot-check on note, Doc, and draft passes | Phase 8 hardening |
| No OAuth or Google REST client exists in `src/` | Integrations |
| Run record has mode, timestamps, gate result, doc URL, and draft id | Professional delivery audit |

Product, Growth, Support, and Leadership all read this same note. Product and Support use the three actions. Leadership uses the one-page length.

**Exit checks**

- Every row in the checklist is true for the same week.
- The run record for that week has a doc URL and a draft id.
- The operator runbook exists and matches the commands that worked for that week.

**Done when.** Every EV-GATE and every EV-DEL for that weekly export passes (including EV-DEL-00 readiness, EV-DEL-07 resume, and EV-DEL-08 spot-check/packaging), plus EV-QUAL-01, EV-QUAL-02, EV-QUAL-03, and EV-QUAL-04 on the real note. EV-MOD may be skipped. Scoring is in [evals.md](evals.md). The situations behind those ids are in [edge-case.md](edge-case.md).

## Optional phase — Model theme labels

Do this only after Phase 4’s rule classifier passes its tests. It is not required for acceptance.

- A model may return one of the five codebook labels.
- Any other label is discarded and the rule assignment is kept.
- The model does not receive unredacted text and does not write quote text.
- Quote selection, actions, the gate, and delivery stay on the Phase 5–7 path.

**Exit checks**

**Done when.** EV-MOD-01 and EV-MOD-02 pass. Phase 8 can pass without this phase. Scoring is in [evals.md](evals.md). The situations behind those ids are in [edge-case.md](edge-case.md).

## Failure handling during implementation

Implement these stops in the phase that owns them. Later phases should not weaken them.

| Condition | Stop in | Result |
| --- | --- | --- |
| Phase 0 deliver checklist incomplete | Phase 7 | Keep local artifact. No MCP call |
| Fetch fails or returns no reviews | Phase 2 | No partial note |
| Export missing or columns unmapped | Phase 2 | No partial note |
| No reviews in the window | Phase 2, confirmed by Phase 6 | No placeholder pulse |
| Fewer than 3 themes, and short-corpus is not allowed | Phase 4 and Phase 6 | Report the clusters that exist. Do not publish |
| A top theme has no safe quote | Phase 5 | No stand-in wording |
| LLM summary, insight, or action fails a check, or the LLM is unavailable | Phase 5 | Code-built text for that piece. Reason recorded |
| Note still over 250 words after shorter quotes | Phase 5 and Phase 6 | No MCP call |
| Identifier pattern in the note | Phase 6 | No MCP call |
| Mode is `local` / `--no-deliver` | Phase 6 | Stop after gate. No MCP call |
| Deliver requested but gate has not passed | Phase 7 | Refuse deliver. Point operator at local mode |
| Docs or Gmail tool missing | Phase 7 | Keep the local artifact |
| Docs call fails | Phase 7 | No draft. Record `docs_failed` |
| Gmail fails after Docs success | Phase 7 | Keep doc ids. Allow draft-only resume |
| Same week rerun | Phase 7 | Update the stored doc. Create a new draft |
| Privacy spot-check fails on Doc or draft | Phase 8 | Acceptance fails. Do not treat as done |

## File checklist

| File | Phase |
| --- | --- |
| Phase 0 readiness checklist (in this plan) | 0 |
| `config/pipeline.yaml` (incl. run mode + packaging templates) | 1 |
| `src/records.py` (Review, Cluster, Pulse, RunRecord) | 1 |
| `tests/fixtures/` export | 1 |
| `src/fetch.py` | 2 |
| `tests/test_fetch.py` | 2 |
| `src/ingest.py` | 2 |
| `tests/test_ingest.py` | 2 |
| `src/privacy.py` | 3 |
| `tests/test_privacy.py` | 3 |
| `src/themes.py` | 4 |
| `tests/test_themes.py` | 4 |
| `src/quotes.py`, `src/actions.py`, `src/compose.py`, `src/llm.py`, `src/narrative.py` | 5 |
| `tests/test_quotes.py`, `tests/test_narrative.py` | 5 |
| `src/validate.py`, `src/run.py` (modes: local / deliver) | 6 |
| `tests/test_validate.py` | 6 |
| `data/out/pulse.json`, `data/out/pulse.txt` | 6 |
| `data/runs/{week}.json` (full RunRecord) | 6–7 |
| Docs create or update, Gmail draft, resume paths | 7 |
| Operator runbook (`docs/runbook.md`) + privacy spot-check (`src/acceptance.py`, `tests/test_acceptance.py`) | 8 |

## Stay out of every phase

- Play Console login, logged-in browsing, and store OAuth / developer API credentials
- OAuth, token storage, and Google REST clients for Docs or Gmail
- Sending or scheduling mail
- A theme outside the five-name codebook
- Writing reviewer names or device ids to disk
- A scheduler, a public or hosted web app, and a database for weekly bookkeeping (JSON run records are enough). A localhost operator console is in scope and does not call Google or send mail
- LLM-written quotes, counts, ratings, theme names, ranking, or title line. The LLM words only the summary, theme insights, and actions, under the Phase 5 checks
- LLM theme generation or classification on the critical path (token cost; the optional phase is off by default)

# Edge Cases — Groww Weekly Review Pulse

Build and test reference for the weekly pulse. The source of truth is [problemstatement.txt](problemstatement.txt), [problemStatement.md](problemStatement.md), [architecture.md](architecture.md), and [implementation-plan.md](implementation-plan.md).

Each case has an id, the phase that owns it, the condition, the required behavior, the stage that enforces it, and a pass/fail check. Phases match the implementation plan: 0 prerequisites, 1 foundation, 2 ingest and window, 3 privacy, 4 themes, 5 note, 6 gate and local run, 7 Docs and Gmail, 8 acceptance. The model-label work is the optional phase and is off the acceptance path.

A check passes only when the required behavior happens. The same check fails when the pipeline publishes, invents wording, or writes identifiers anyway.

## 1. Export shape

| Id | Phase | Condition | Required behavior | Enforced by | Pass/fail check |
| --- | --- | --- | --- | --- | --- |
| EC-EXP-01 | 2 | `export_path` has no file after fetch did not write one | Ingest stops with a named reason. No partial note is written. | ingest, run | Pass: empty `data/inbox/` stops at ingest and leaves `data/out/` without a new note. Fail: a pulse file appears. |
| EC-EXP-02 | 2 | CSV or JSON headers do not map onto a required field (rating, text, or date) | Ingest stops. No partial note is written. | ingest | Pass: an unknown header row fails ingest and writes no processed reviews. Fail: the loader guesses a column and continues. |
| EC-EXP-03 | 1 | `pipeline.yaml` has no column map | The config loader rejects the file before ingest. | config loader | Pass: loading that config fails with a named reason. Fail: ingest starts. |
| EC-EXP-04 | 2 | A row is missing rating, text, or a usable date | That row is counted and skipped. The rest of a mapped file can continue. | ingest | Pass: one blank-text row, one bad date, and one blank rating raise the skip count by three and are absent from the processed file. Fail: the whole export is dropped, or a skipped row is kept. |
| EC-EXP-05 | 2 | The export has no title column | Ingest succeeds. Title stays empty. | ingest | Pass: reviews exist and `title` is blank. Fail: ingest treats a missing title as a missing required column. |
| EC-EXP-06 | 2 | The export includes a title | Title is kept on the review for later redaction. | ingest | Pass: the pre-privacy record contains the title cell. Fail: title is discarded at read time. |
| EC-EXP-07 | 2 | Two rows share the same date, rating, and text | One review remains. The id is the hash of those three fields. | ingest | Pass: a duplicated fixture yields one id. Fail: both rows are stored. |
| EC-EXP-08 | 2 | The export includes reviewer name, profile name, or a device or user id column | Those columns are dropped at read time and are absent from `data/processed/` and from logs. | ingest | Pass: a fixture name and device id appear in the source file and in neither the processed file nor the log. Fail: either value is stored or logged. |
| EC-EXP-09 | 1 | A test points at `tests/fixtures/` | Only that test reads the fixture. A weekly run fetches into `data/inbox/` then ingests that file. | config, run | Pass: default `export_path` is `data/inbox/`. Fail: `run.py` reads the fixture without an explicit test path. |
| EC-EXP-10 | 2 | A weekly run needs recent Groww reviews | Fetch pulls public reviews for `package_id` (no store login) and writes a local CSV under `data/inbox/`. Ingest then reads that export. | fetch, ingest, run | Pass: mocked or live fetch writes mapped columns for `com.nextbillion.groww` and omits reviewer identity columns. Fail: weekly path expects a hand-dropped file and never calls fetch. |
| EC-EXP-11 | 2 | Title or text contains emojis | Emojis are stripped before word count, language check, and id hash. Surrounding words stay. | ingest | Pass: a review with emoji in title and text is stored without those emoji characters. Fail: emoji remains in processed text or title. |
| EC-EXP-12 | 2 | Remaining text after emoji strip has fewer than 8 words | The row is counted and skipped with reason `short_text`. | ingest | Pass: a 4-word English body raises `short_text` by one and is absent from processed output. Fail: the short review is kept. |
| EC-EXP-13 | 2 | Remaining text after emoji strip is not English | The row is counted and skipped with reason `non_english`. An English body is kept. | ingest | Pass: a Hindi body is skipped and an English body of 8+ words is kept. Fail: the non-English review is stored, or the English one is dropped. |

## 2. Window

| Id | Phase | Condition | Required behavior | Enforced by | Pass/fail check |
| --- | --- | --- | --- | --- | --- |
| EC-WIN-01 | 1 | `window_weeks` is below 8 or above 12 | The config loader rejects it. Ingest does not start. | config loader | Pass: 7 and 13 each fail with a named reason. Fail: either value reaches ingest. |
| EC-WIN-02 | 1 | `window_weeks` is 8 or 12 | The config loads. 12 is the default. | config loader | Pass: 8, 12, and an omitted value (treated as 12) load. Fail: 12 is rejected or the default is some other number. |
| EC-WIN-03 | 2 | A review is older than the window, which ends on the run date | The review is dropped from the kept set and counted as outside the window. The earliest and latest kept dates are recorded. | ingest | Pass: one review from today is kept, one from 13 weeks ago is counted as outside, and the record stores the kept dates. Fail: the old review is kept or the outside count stays 0. |
| EC-WIN-04 | 2 | Every review falls outside the window | Ingest stops. No placeholder pulse is written. Phase 6 confirms the empty kept set and writes none either. | ingest, validate, run | Pass: an all-old fixture stops with a named reason and no placeholder `pulse.txt`. Fail: an empty note is published or written as a stand-in. |
| EC-WIN-05 | 2 | The export spans fewer than 8 weeks, and config does not mark that span as the full export | The run stops with a named reason. | ingest | Pass: a 6-week file without that setting stops before a note. Fail: the short span is treated as a normal 8–12 week window. |
| EC-WIN-06 | 2 | The export spans fewer than 8 weeks, and config marks that span as the full export | The run continues. The note header states the actual earliest and latest dates. No reviews are invented to fill 8 weeks. | ingest, compose | Pass: kept count equals the file, and the header shows those actual dates. Fail: the header shows a padded 8-week span or extra reviews appear. |

## 3. Privacy

| Id | Phase | Condition | Required behavior | Enforced by | Pass/fail check |
| --- | --- | --- | --- | --- | --- |
| EC-PRI-01 | 3 | Title or text contains an email address | The email is removed. The surrounding sentence remains. | privacy | Pass: the sentence is intact and the email is gone. Fail: the email remains or the whole sentence is dropped. |
| EC-PRI-02 | 3 | Title or text contains a phone number | The phone number is removed. | privacy | Pass: the digits are gone and the rest of the text remains. Fail: the number remains. |
| EC-PRI-03 | 3 | Title or text contains an `@handle` | The handle is removed. | privacy | Pass: the handle is gone. Fail: `@name` remains. |
| EC-PRI-04 | 3 | Title or text contains a long hex or numeric token that looks like a device or account id | The token is removed. | privacy | Pass: the token is gone. Fail: the token remains in the redacted review. |
| EC-PRI-05 | 3 | The review text is only an email, or title and text are empty after redaction | The review is dropped. | privacy | Pass: that review is absent from the redacted file. Fail: an empty or identifier-only review is kept. |
| EC-PRI-06 | 3 | The same review is redacted twice | The id is stable. It is the hash of date, rating, and redacted text. | privacy | Pass: both passes return the same id. Fail: the id changes across passes or still hashes the raw email. |
| EC-PRI-07 | 3 | A later stage runs | Classification, quote selection, and any model call read the redacted file. Identity columns are already gone from Phase 2. | privacy, themes, quotes | Pass: a raw email and a reviewer name are absent from the theme-stage input. Fail: either value is in that input. |
| EC-PRI-08 | 5 | A quote candidate still matches an identifier pattern or contains a redaction marker | The selector skips that span and takes the next eligible snippet. | quotes | Pass: the chosen quote is the later clean span. Fail: the span that still holds an email or a redaction marker is the published quote. |
| EC-PRI-09 | 6 | The composed note matches an identifier pattern | The gate fails. No MCP call is made. | validate | Pass: a note containing an email fails the privacy rule and Google is uncalled. Fail: the note passes or a Doc is created. |
| EC-PRI-10 | 7 | A passing note is published | The Doc body and the draft body contain no username, email, phone, handle, or device id. | Docs MCP, Gmail MCP | Pass: both artifacts match `pulse.txt` and contain none of those values. Fail: any identifier from the raw export appears in either artifact. |
| EC-PRI-11 | 5 | A quote is stored on the pulse | `source_id` is in `pulse.json` only. It is absent from `pulse.txt`, the Doc, and the draft. | compose, Docs MCP, Gmail MCP | Pass: a search finds `source_id` only in `pulse.json`. Fail: it appears in the note, the Doc, or the draft. |

## 4. Themes

The codebook order is Onboarding, KYC, Payments, Statements, Withdrawals. There is no sixth theme.

| Id | Phase | Condition | Required behavior | Enforced by | Pass/fail check |
| --- | --- | --- | --- | --- | --- |
| EC-THM-01 | 4 | A review matches no lexicon phrase | The theme is `unthemed`. The review stays in the processed set and stays out of the ranking. | themes | Pass: the review is tagged `unthemed` and every cluster count excludes it. Fail: it is ranked or labeled Other. |
| EC-THM-02 | 4 | Two themes have the same number of lexicon hits | The earlier codebook theme wins. | themes | Pass: equal hits for KYC and Payments assign KYC. Fail: Payments wins the tie. |
| EC-THM-03 | 4 | Two themes have the same review count | The theme with the lower average rating ranks first. | themes | Pass: equal counts rank average 2.0 ahead of average 4.0. Fail: the higher average ranks first, or the order is arbitrary. |
| EC-THM-04 | 4 | Fewer than three themes have any reviews | The ranker returns only those clusters and sets the short-corpus flag. It does not add empty themes. | themes | Pass: a KYC-only fixture returns one cluster and the flag. Fail: the result is padded to three. |
| EC-THM-05 | 4 | A label outside the five names is requested, including Other | The codebook refuses it. Distinct assigned themes stay at most 5. | themes | Pass: the allowed set is the five names, and a sixth label cannot be stored. Fail: a review is tagged with any other name. |
| EC-THM-06 | 1 | `max_themes` is any value other than 5 | The config loader rejects it. | config loader | Pass: 4 and 6 fail the loader. Fail: a sixth slot reaches the classifier. |
| EC-THM-07 | 4 | Text contains `kyc`, `pan`, `verification`, or `rejected documents` | The review is KYC when that lexicon has the most hits. | themes | Pass: each of those phrases alone assigns KYC. Fail: any of them stays `unthemed`. |
| EC-THM-08 | 4 | Clusters are written | Each cluster has `count`, `average_rating`, and `low_rating_count` for ratings 1 and 2, matching its reviews. | themes | Pass: hand-counted fixture stats match the cluster record. Fail: `low_rating_count` includes a rating of 3 or higher. |

## 5. Quotes and actions

| Id | Phase | Condition | Required behavior | Enforced by | Pass/fail check |
| --- | --- | --- | --- | --- | --- |
| EC-QA-01 | 5 | A candidate span is under 8 words or over 30 words | That span is not selected while the selector is on its normal pass. | quotes | Pass: a 7-word span and a 31-word span are skipped, and an eligible 12-word span from the same theme is chosen. Fail: the 7-word or 31-word span is the quote. |
| EC-QA-02 | 5 | The only spans in a top theme are under 8 words, over 30 words, contain an identifier or redaction marker, or are already used | The selector stops with a named reason. No stand-in sentence is written. | quotes | Pass: that theme produces no quote and compose does not invent one. Fail: a generated sentence is stored as the quote. |
| EC-QA-03 | 5 | The same span was already chosen for an earlier theme | The selector takes the next eligible span. | quotes | Pass: the second quote is a different substring. Fail: the same text is used twice. |
| EC-QA-04 | 5 | An eligible span is the redacted title, and the body has no eligible span | The title span can be the quote. It is copied as a contiguous slice. | quotes | Pass: the quote equals that title slice and the source id points at that review. Fail: the quote is a paraphrase of the title. |
| EC-QA-05 | 5 | Quotes are chosen for a full corpus | There is one quote per top theme, taken from that theme’s own redacted reviews. | quotes | Pass: three quotes, each a substring of a review with the matching theme. Fail: a quote comes from an unthemed review or from a theme outside the top 3. |
| EC-QA-06 | 5 | An action is written | It names its top theme and copies `count` or `low_rating_count` from that cluster. It names no other theme. | actions | Pass: the action’s theme and `evidence_count` match the cluster field it cites. Fail: the number is any other value, or a fourth theme is named. |
| EC-QA-07 | 5 | A model tightens an action inside the length budget | The theme name and the cluster count remain. The gate checks both again. | actions, validate | Pass: a tightened sentence that keeps the theme and the count passes that check. Fail: a tightened sentence that drops or changes either one passes the gate. |
| EC-QA-08 | 6 | A quote in the pulse is not an exact contiguous substring of the matching redacted review, including a paraphrase | The gate fails the containment rule. | validate | Pass: one changed word fails the gate. Fail: the paraphrased quote passes. |
| EC-QA-09 | 6 | An action’s cited count disagrees with the cluster, or the action names a theme outside the top 3 | The gate fails. | validate | Pass: a count of 9 against a cluster count of 4 fails, and so does an action that names a fourth theme. Fail: either one passes. |
| EC-QA-10 | 5 | A review has a whole sentence of 8–30 words that is safe | The quote is that sentence (or a run of sentences), not a mid-sentence fragment. Sentences mentioning the theme and from lower-rated reviews win. | quotes | Pass: “It would be great if daily SIP is supported for all mutual funds here.” is chosen over “it would be great if daily SIP is”. Fail: a fragment is chosen while a whole sentence fits. |
| EC-QA-11 | 5 | An LLM action cites a wrong count, an extra number, names a theme outside the pulse, lacks an owner, or omits its theme | That action is replaced by its template. The reason is recorded. | actions | Pass: “40 low-rated reviews” against a cluster of 11 yields the template action; “within 24 hours” is rejected. Fail: the LLM text reaches the note. |
| EC-QA-12 | 5 | No API key (`GROQ_API_KEY`), the LLM times out, or the response is not parseable JSON | Summary, insights, and actions are all code-built. The note still composes. | narrative, llm | Pass: code-built text with a named reason. Fail: compose stops or invents text. |
| EC-QA-13 | 5 | The LLM is called | Its input is the window, review and matched counts, the top three clusters’ stats, and trimmed redacted reviews only. It never writes quotes, counts, ratings, theme names, or the title line. | narrative, compose | Pass: the captured prompt has only those fields, and every quote stays an exact substring. Fail: raw review text or a quote is model-written. |
| EC-QA-14 | 5 | The LLM summary cites a number not in the note, claims a trend or comparison, uses a hype word, or names a theme outside the top three | The summary is dropped and the code-built “Biggest theme this period” line is used. | narrative | Pass: “complaints hit 40” and “rising sharply” are dropped; “709 reviews … 2.1” is kept. Fail: the unsupported summary reaches the note. |
| EC-QA-15 | 5 | An LLM theme insight contains a number, names a theme outside the top three, or is missing | That theme line shows stats only. Other insights are kept. | narrative | Pass: “OTP loops take 3 tries” is dropped and other themes keep their insight. Fail: the insight reaches the note. |

## 6. Note length

| Id | Phase | Condition | Required behavior | Enforced by | Pass/fail check |
| --- | --- | --- | --- | --- | --- |
| EC-LEN-01 | 5 | The composed note is over 250 words because the actions are long | The composer shortens action sentences first. Quote characters stay unchanged on this pass. | compose | Pass: the word count drops, and each quote string is byte-for-byte the same. Fail: a quote is edited to save words. |
| EC-LEN-02 | 5 | The note is still over 250 words after the actions are shortened | Quote selection runs again with a lower maximum snippet length. Any new quote is still a verbatim shorter span. | compose, quotes | Pass: the replacement quote is a shorter exact substring, not an edited copy of the old quote. Fail: the original quote is trimmed in place. |
| EC-LEN-03 | 5 | The note is still over 250 words after the shorter-snippet pass | Compose stops. Phase 6 fails the length rule. No MCP call is made. | compose, validate | Pass: the run stops with a named length failure and Google is uncalled. Fail: a note over 250 words is written as publishable or sent to Docs. |
| EC-LEN-04 | 5 | The note is composed | The shape is: title heading; subtitle (actual date span, in-window review count, matched-theme count); “Summary” (grounded LLM summary or biggest theme); “Top themes” with a sub-heading per theme, its count, average rating, 1–2 star count, and optional insight; “What users said” with three quote bullets, theme name in bold; “Recommended actions” with three numbered actions. `pulse.md` carries the headings, bold, and list markers; `pulse.txt` is the same text without them. Every line counts toward the 250 words. | compose | Pass: `pulse.txt` matches that shape and the word count includes the title, summary, and headings. Fail: any line is omitted from the count or a section is missing. |
| EC-LEN-05 | 5 | The Doc title, the email subject, and the run log sit beside the note | Those strings are outside the 250-word note. | compose | Pass: the counted words equal the words in `pulse.txt` only. Fail: the subject or the doc title is included in `word_count`. |

## 7. Gate

| Id | Phase | Condition | Required behavior | Enforced by | Pass/fail check |
| --- | --- | --- | --- | --- | --- |
| EC-GATE-01 | 6 | Zero reviews remain in the window | The gate fails. No placeholder pulse is written. | validate, run | Pass: the empty kept set fails and `data/out/` has no stand-in note. Fail: a placeholder pulse is written. |
| EC-GATE-02 | 6 | The note is 251 words | The gate fails the length rule. | validate | Pass: that note fails. Fail: 251 words passes. |
| EC-GATE-03 | 6 | The note contains an email address | The gate fails the privacy rule. No MCP call is made. | validate | Pass: the email fails the gate and Google is uncalled. Fail: the note passes. |
| EC-GATE-04 | 6 | Fewer than three themes have reviews, and config does not allow the short-corpus flag | The gate fails the top-3 rule. The clusters that exist are reported. Nothing is published. | validate, themes | Pass: a one-theme run fails and the report names that theme. Fail: the run publishes a padded top 3. |
| EC-GATE-05 | 6 | Config allows the short-corpus flag | The top-3 theme-count rule is waived. The quote rule and the action rule still require exactly three. | validate | Pass: a one-theme corpus still fails on quote count or action count. Fail: one theme, one quote, and one action pass the gate. |
| EC-GATE-06 | 6 | The local run passes or fails | `run.py` in `local` / `--no-deliver` mode stops at the local artifact. It makes no Docs or Gmail call and loads no HTTP client. On a pass, `doc_id`, `doc_url`, and `draft_id` stay empty, the payload has no send flag, and the RunRecord stub records mode `local`. | run | Pass: a fixture pass writes `pulse.json` and `pulse.txt`, the stub holds week, mode, window, and counts, the three ids are empty, and the process never calls Google. Fail: a doc id is filled or an HTTP client is imported. |
| EC-GATE-11 | 6 | Operator passes `--mode local` or `--no-deliver` while MCP tools are connected | Delivery is still skipped. Gate artifacts are written as in a normal local pass. | run | Pass: Docs and Gmail are uncalled. Fail: a Doc or draft is created. |
| EC-GATE-07 | 6 | The gate fails and a previous good `pulse.txt` is already on disk | That good file is left unchanged. | run, validate | Pass: after a forced failure, the previous file’s bytes match. Fail: a failed run overwrites it. |
| EC-GATE-08 | 6 | The fixture pulse meets every gate rule | The gate passes. | validate | Pass: distinct themes ≤ 5, the top 3 follow ranker order, quotes are substrings, actions match cluster counts, the note is ≤ 250 words, and no identifier pattern is present. Fail: any one of those rules fails on that fixture. |
| EC-GATE-09 | 6 | The note lists a fourth theme, or lists the top 3 out of ranker order | The gate fails. | validate | Pass: both fixtures fail. Fail: either one passes. |
| EC-GATE-10 | 6 | The assigned-theme set on the pulse input has more than five names | The gate fails the cluster cap. | validate | Pass: six names fail the gate. Fail: the gate passes a sixth name. |

## 8. Delivery

Phase 7 owns these cases. Phase 8 runs the same weekly export and confirms the Doc, the draft, and the run record against the acceptance checklist.

| Id | Phase | Condition | Required behavior | Enforced by | Pass/fail check |
| --- | --- | --- | --- | --- | --- |
| EC-DEL-01 | 7 | Docs or Gmail is missing any required capability: create a document with title and body, update a body by id, return a document URL, or create a draft with to, subject, and body | Preflight stops. `data/out/` stays as Phase 6 left it. No Google REST call is added. | preflight, Docs MCP, Gmail MCP | Pass: removing update, or removing create-draft, leaves `pulse.txt` unchanged and creates no draft. Fail: the run calls a REST client instead. |
| EC-DEL-02 | 7 | The Docs create or update call fails | No draft is created. The run record stores no URL that Docs did not return. | Docs MCP | Pass: a forced Docs error produces no Gmail create-draft call and no invented URL. Fail: a draft is created that points at a URL the publisher did not return. |
| EC-DEL-03 | 7 | This week has no stored doc id | The agent creates the document and stores the returned id and URL. The body is the validated `pulse.txt`, unchanged. | Docs MCP | Pass: create is called, update is not, and the Doc body equals `pulse.txt`. Fail: the body is rewritten during the tool call. |
| EC-DEL-04 | 7 | A same-week rerun already has a doc id | That document is updated. A new draft is created. The previous draft is not sent. | Docs MCP, Gmail MCP | Pass: the stored doc id is unchanged, the draft id is new, and no send call runs. Fail: a second document is created for the same week, or the old draft is sent. |
| EC-DEL-05 | 7 | Gmail can take the full body | The draft is addressed to the configured recipient. The subject is `Groww weekly pulse — {week}`. The body is the note, then the document URL on its own line. The message stays a draft. | Gmail MCP | Pass: To, subject, and body match, and the mailbox shows a draft. Fail: the message is sent, scheduled, or forwarded. |
| EC-DEL-06 | 7 | The Gmail connector accepts only a short body | The draft body is the document URL plus one sentence pointing at the doc. The Doc still holds the full note. | Gmail MCP, Docs MCP | Pass: the draft is the short pointer and the Doc equals `pulse.txt`. Fail: the full note is dropped from both. |
| EC-DEL-07 | 7 | Publish and draft both succeed | `data/runs/{week}.json` records week, mode `deliver`, timestamps, gate result, window, counts, `doc_id`, `doc_url`, `draft_id`, and last step `complete`. | run record | Pass: those fields are present after both calls. Fail: the draft id is written when Docs did not return a URL. |
| EC-DEL-08 | 1 | Config, the repo, or the publish prompt is inspected | Google credentials stay in the MCP connector. They are absent from `pipeline.yaml`, the repo, and the prompt. The prompt carries the validated note and the recipient. | config, agent publish step | Pass: a search of config, source, and the prompt finds no token or client secret. Fail: a credential is committed or pasted into the prompt. |
| EC-DEL-09 | 8 | One operator export completes Phases 6 and 7 | The Doc a stakeholder opens matches the note. The draft to self or an alias contains that note or links to the Doc. The same week’s run record has a doc URL and a draft id. Packaging titles match the templates. | Docs MCP, Gmail MCP, run record | Pass: every acceptance-checklist row holds for that week. Fail: the Doc, the draft, or the run record disagrees with `pulse.txt`. |
| EC-DEL-10 | 0 | Operator intends `deliver` mode but Docs or Gmail MCP is not authenticated | Phase 7 does not start. Local artifacts from Phase 6 may remain. No REST fallback. | preflight | Pass: deliver preflight fails with a named readiness reason. Fail: a Google REST client is added. |
| EC-DEL-11 | 7 | Gate has not passed and operator requests deliver | Deliver is refused. Google is uncalled. | run, preflight | Pass: named refusal, no Doc, no draft. Fail: deliver runs on an unvalidated note. |
| EC-DEL-12 | 7 | Validated `data/out/` artifacts already exist and operator runs deliver-only | No refetch or recompose is required. Publish uses the existing note. | run, Docs MCP | Pass: Doc body equals existing `pulse.txt` and fetch is not required. Fail: deliver forces a full pipeline rewrite without cause. |
| EC-DEL-13 | 7 | Docs succeeded earlier; Gmail failed; operator resumes draft-only | A new draft is created using stored `doc_id` / `doc_url`. No second doc for that week. | Gmail MCP, run record | Pass: same `doc_id`, new `draft_id`. Fail: a second document is created. |
| EC-DEL-14 | 8 | Privacy spot-check runs on `pulse.txt`, Doc body, and draft body | Any Phase 3 identifier pattern or `source_id` fails acceptance. | privacy spot-check | Pass: clean artifacts pass; a planted email fails. Fail: identifier in Doc or draft is accepted. |

## 9. Optional model classifier

This phase starts only after the Phase 4 rule classifier passes its tests. Acceptance does not require it.

| Id | Phase | Condition | Required behavior | Enforced by | Pass/fail check |
| --- | --- | --- | --- | --- | --- |
| EC-MOD-01 | Optional | The model returns a label outside Onboarding, KYC, Payments, Statements, and Withdrawals | That label is discarded. The rule-lexicon assignment is kept. | themes | Pass: a returned Other leaves the stored theme equal to the lexicon result. Fail: Other is stored. |
| EC-MOD-02 | Optional | The model returns one of the five codebook labels | That label may replace the rule assignment. | themes | Pass: a returned KYC on a codebook member stores KYC. Fail: a valid label is ignored, or an invalid label is stored. |
| EC-MOD-03 | Optional | The model runs | It does not write quote text. Quotes still come from the quote selector as copied spans. | themes, quotes | Pass: every quote remains an exact substring of a redacted review. Fail: quote text differs from the source span after the model runs. |
| EC-MOD-04 | Optional | The model is called | Its input is redacted text. Raw emails, phones, handles, and reviewer names are absent. | privacy, themes | Pass: the captured model input has none of those raw values. Fail: an email from the export is in the model input. |
| EC-MOD-05 | Optional | The model step is turned off | Phases 5–7 still select quotes, write actions, validate, and deliver from the rule labels. | themes, run | Pass: a rule-only run meets the Phase 6 gate. Fail: the gate or the note requires a model label. |

## Failure map

These are the failure conditions in the implementation plan, and the cases that cover them.

| Implementation-plan failure | Edge cases |
| --- | --- |
| Export missing or columns unmapped | EC-EXP-01, EC-EXP-02, EC-EXP-03 |
| No reviews in the window | EC-WIN-04, EC-GATE-01 |
| Fewer than 3 themes, and short-corpus is not allowed | EC-THM-04, EC-GATE-04 |
| A top theme has no safe quote | EC-QA-02 |
| LLM prose ungrounded or LLM unavailable | EC-QA-11, EC-QA-12, EC-QA-14, EC-QA-15 |
| Note still over 250 words after shorter quotes | EC-LEN-03, EC-GATE-02 |
| Identifier pattern in the note | EC-PRI-09, EC-GATE-03 |
| Docs or Gmail tool missing | EC-DEL-01, EC-DEL-10 |
| Docs call fails | EC-DEL-02 |
| Same week rerun | EC-DEL-04 |
| Deliver without gate pass | EC-DEL-11 |
| Deliver-only / draft-only resume | EC-DEL-12, EC-DEL-13 |
| Privacy spot-check fails | EC-DEL-14 |

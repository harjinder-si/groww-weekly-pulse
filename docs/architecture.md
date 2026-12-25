# Architecture — Groww Weekly Review Pulse

This is the build architecture for [problemStatement.md](problemStatement.md). It covers how reviews become a one-page pulse, how that pulse is checked, and how it reaches Google Docs and Gmail.

Google is only reached through MCP tools the environment already provides. This workspace does not currently expose a Docs or Gmail connector, so delivery is a tool contract plus a preflight check. The pipeline does not grow an OAuth client or a Google REST client to fill that gap.

## Design in one pass

A local pipeline **pulls** public Groww Play Store reviews (no store login), writes them as a local public review export under `data/inbox/`, keeps the last 8–12 weeks, strips identifiers, and assigns each review to at most one of five fixed themes. It ranks those themes by how many reviews mention them, keeps the top three, and builds a note with three verbatim quotes and three actions. A validation gate checks the note against the problem statement. Only a note that passes is handed to the agent, which calls Docs MCP to create or update the pulse and Gmail MCP to create a draft. Nothing in this system sends the email.

```mermaid
flowchart TD
  fetch[Fetch public reviews] --> export[Local export in data/inbox]
  export --> ingest[Ingest and date window]
  ingest --> redact[Drop identifiers and redact PII]
  redact --> classify[Assign at most 5 themes]
  classify --> rank[Rank by volume and keep top 3]
  rank --> compose[Pick 3 quotes and 3 actions]
  compose --> gate[Validation gate]
  gate -->|pass| doc[Docs MCP: create or update]
  doc --> draft[Gmail MCP: create draft]
  gate -->|fail| stop[Stop. Do not call Google]
```

## Decisions

| Decision | Choice | Why |
| --- | --- | --- |
| Who talks to Google Docs/Gmail | The agent, through Docs and Gmail MCP tools | The brief forbids a bespoke OAuth and REST client for Docs/Gmail. MCP owns auth and HTTP. |
| Who builds the note | A local, testable pipeline | Quotes, theme caps, word count, and privacy have to be checked in code. An unconstrained model pass can invent wording. |
| Where an LLM is used | Groq `openai/gpt-oss-120b` words the summary, theme insights, and actions; one call, gated | Management needs a readable, specific email. Quotes, counts, ratings, theme names, and ranking stay code-built. Each LLM piece is checked against the data or replaced by code-built text. |
| Where reviews come from | Pipeline fetch of public reviews into a local export, then ingest | The brief requires pulling recent Play Store reviews and using public review exports only—no store-login or ToS-violating logged-in scraping. |
| How themes are chosen | A closed set of five Groww themes | The cap is five. A closed set cannot accidentally emit a sixth theme. |
| How a quote is trusted | Exact substring of a redacted review | The brief requires verbatim snippets and no invented wording. |
| When Google Docs/Gmail is called | After the gate passes, and only in `deliver` mode | A failed note must not become a Doc or a draft. `local` / `--no-deliver` never calls MCP. |
| What the email step does | Create a draft to self or an alias | The required artifact is a draft. Sending is out of scope. |
| How often it runs | Operator starts one weekly run from the CLI or the localhost console | The product is a weekly pulse. A scheduler is not required to meet the brief. |
| How delivery is retried | Resume from validated artifacts; same-week doc update | Professional weekly ops without refetch when only publish failed. |
| How packaging is titled | Config templates for Doc title and email subject | Consistent stakeholder-facing labels every week. |

## System context

```mermaid
flowchart LR
  operator[Operator] --> console[Localhost operator console]
  console --> pipeline[Local pulse pipeline]
  operator --> pipeline
  pipeline --> fetch[Fetch public reviews]
  fetch --> exportFile[Local export in data/inbox]
  exportFile --> ingest[Ingest window redact themes]
  ingest --> artifact[Validated pulse artifact]
  artifact --> agent[Agent]
  agent --> docsMcp[Docs MCP tools]
  agent --> gmailMcp[Gmail MCP tools]
  docsMcp --> doc[Google Doc]
  gmailMcp --> gmailDraft[Gmail draft]
  operator --> doc
  operator --> gmailDraft
```

The operator can start that pipeline from the CLI or from the localhost console at `http://127.0.0.1:8765/`. Stakeholders can read the same gated note at `http://127.0.0.1:8765/pulse`. The console is a local surface only. The pipeline fetches public reviews for the Groww listing (no Play Console login, no store OAuth) and writes a CSV export under `data/inbox/`. Ingest reads that export. Docs and Gmail credentials stay in MCP connectors only—never in config or the repo. Mail is never sent.

Listing: `https://play.google.com/store/apps/details?id=com.nextbillion.groww&hl=en_IN`

Package: `com.nextbillion.groww`. Locale: `en_IN`.

## Pipeline

Each stage writes its own output. A later stage reads the previous stage’s file. A stage that cannot do its job stops the run and names the reason.

| Stage | Reads | Writes | Job |
| --- | --- | --- | --- |
| 1. Preflight | Config, MCP availability, run mode | Preflight result | Confirm package/window bounds. For `deliver` mode, confirm Docs plus Gmail tools before any publish attempt. Analysis (`local` mode) can still run if MCP is missing. Publish cannot. |
| 2. Fetch | Config (`package_id`, locale, country, fetch count) | Local CSV export under `data/inbox/` | Pull public reviews for Groww (no store login). Normalize to the configured column map. |
| 3. Ingest | Export CSV or JSON | Raw reviews, with reviewer identity columns already discarded | Map whatever columns the export has into rating, title, text, and date. |
| 4. Window | Raw reviews | Reviews inside the window | Keep reviews from the last N weeks, default 12, minimum span considered useful is 8 weeks. Record the actual earliest and latest date. |
| 5. Redact | Windowed reviews | Redacted reviews | Remove emails, phone numbers, handles, device-like ids, and long account-like tokens. Drop a review whose remaining text is empty. |
| 6. Classify | Redacted reviews | Themed reviews | Assign one theme from the closed set, or leave the review unthemed. |
| 7. Rank | Themed reviews | Up to 5 clusters, ordered by count | Count reviews per theme. Unthemed reviews stay out of the ranking. |
| 8. Select | Top 3 clusters and their reviews | 3 quotes | One verbatim quote per top theme, taken from that theme’s reviews. |
| 9. Actions | Top 3 clusters | 3 actions | One concrete next step per top theme, using that theme’s counts and recurring wording. |
| 10. Compose | Themes, quotes, actions, window | Note text | Fill the one-page template and count words. |
| 11. Validate | Note plus source reviews | Pass or a list of failures | Enforce every pulse rule below. |
| 12. Publish | Passed note | Doc id and URL | Agent calls Docs MCP: create the week’s doc, or update it when this week already has a doc id. |
| 13. Draft | Passed note and doc URL | Draft id | Agent calls Gmail MCP to create a draft. No send tool is called. |
| 14. Run record | Ids, window, counts, mode, timestamps, gate result | `runs/{week}.json` | Audit trail so a rerun updates the same doc and a partial failure can resume. |

Stages 3–11 are deterministic given the same export, config, and theme lexicon. Fetch is the network side effect for reviews. Stages 12–13 are the Docs/Gmail side effects, in that order so the draft can link to the doc. Operator modes: `local` stops after stage 11; `deliver` continues through 12–14 when the gate passes.

## Components

### Review fetch

Pulls public reviews for `package_id` using a no-login public client (`google-play-scraper`). Writes one CSV under `export_path` (`data/inbox/`) with the configured column names. Reviewer identity fields are omitted from the written export. Failure to fetch or an empty result stops with a named reason before ingest.

### Export ingest

Accepts a CSV or JSON file (from fetch, or a fixture in tests). Required logical fields are rating, text, and date. Title is kept when the export has it. Column names are mapped in config because exports differ. The mapping is explicit: an unknown file shape fails ingest instead of guessing.

Columns that can identify a person are dropped at read time and never written to disk. That includes reviewer name, profile name, and any id that points at a person or device. The internal review id is a hash of date, rating, and redacted text, so the pipeline can dedupe without keeping a store user id.

### Date window

Default window is 12 weeks ending on the run date. Config may set 8 through 12. Reviews outside the window are counted in the run record and then discarded. If the export covers fewer than 8 weeks, the run continues only when the operator config says the available span is the full export, and the note’s header states the actual dates. The pipeline does not invent reviews to fill the window.

### Theme classifier

The allowed themes, in codebook order:

1. Onboarding
2. KYC
3. Payments
4. Statements
5. Withdrawals

These are the examples in the brief, and they match the product. The codebook size is the maximum of five. There is no sixth “Other” theme. A review that matches none of the five is `unthemed` and does not appear in the pulse.

Classification is rule-first. Each theme has a lexicon of phrases a Groww review would actually use (for example KYC: “kyc”, “pan”, “verification”, “rejected documents”). A review is assigned to the lexicon with the most hits. A generic phrase such as “purchase”, “payout”, or “order history” can add a hit, but it cannot assign a theme on its own. Ties break by codebook order. A review with zero eligible hits stays unthemed.

An optional model classifier may replace the rule assignment only when it returns one of the five labels. Any other label is rejected and the rule result is kept. The model never writes quote text.

### Ranker

Sort themed clusters by review count, then by lower average rating, so a large unhappy theme outranks a large mild one when counts tie. The pulse uses the first three clusters that exist. If fewer than three themes have any reviews, the note reports only those themes, and validation fails the “top 3” rule unless the run is explicitly marked as a short-corpus run. A normal weekly export is expected to fill three themes. The architecture does not pad the list with empty themes.

### Quote selector

For each of the top three themes, look first at whole sentences (or runs of consecutive sentences) in that theme’s reviews, ranked by: mentions the theme’s lexicon, lower source rating, fewer sentences, length closest to about 18 words. Only when no sentence qualifies, fall back to contiguous word windows, shortest first. Take the first candidate that:

- is a contiguous span of the redacted title or text
- is at least 8 words and at most 30 words, so three quotes still fit the note
- contains a lexicon phrase from that same theme
- contains no redaction marker and no leftover identifier pattern
- is not a duplicate of a quote already chosen

The published quote is copied from the review string. It is not passed through a paraphraser. The selector stores the source review id next to the quote so the gate can re-check containment.

### Action writer

One action per top theme. Each action names the theme and a next step a Product, Support, or Leadership reader can act on. The supporting number in the action (review count, or the share of low ratings) is copied from the cluster stats. The writer cannot introduce a theme outside the top three, and cannot cite a count that is not in the cluster.

A template action is always built and is the fallback. When `llm.enabled` is true, the narrative step (`src/narrative.py`) makes one call to Groq (`openai/gpt-oss-120b`, OpenAI-compatible endpoint) that words the summary, one insight per top theme, and all three actions. The prompt holds only the window, the review and matched counts, the top three clusters’ stats, and a few trimmed redacted reviews per theme.

Each piece is checked on its own:

| Piece | Accepted only when | Fallback |
| --- | --- | --- |
| Summary | ≤ `max_summary_words`; numbers only from the review count, matched count, or a top theme’s count, 1–2 star count, or average rating; no trend or comparison claim; no hype word; no theme outside the top three; no identifier | “Biggest theme this period: …” |
| Theme insight | ≤ `max_insight_words`; no numbers; same word, theme, and identifier rules | Stats-only theme line |
| Action | Starts with Product, Support, or Leadership; names its own theme; cites the cluster’s evidence count as digits; repeats a lexicon phrase from that theme’s quote or reviews; no other number; no theme outside the top three; ≤ `max_action_words`; no identifier | Template action that names the same theme phrase |

A missing key, timeout, or bad response means all code-built text. `pulse.json` records `summary`, `summary_source`, `theme_insights`, and `source: llm | template` on each action.

### Composer

The note has a fixed shape, written to be read as the management email and the Doc body. It is composed once as `pulse.md` in the Docs connector's Markdown subset (`#`/`##`/`###` headings, `- ` bullets, `N. ` numbered items, `**bold**`):

- Title (heading 1): product, “weekly review pulse”
- Subtitle: actual date span · reviews in the window · how many matched a theme (always code-built)
- “Summary” (heading 2): grounded LLM summary, or “Biggest theme this period: …”
- “Top themes” (heading 2): per theme, a heading 3 with its name, a stats line (count · average rating · number rated 1–2 stars), and the LLM insight when it passed its checks
- “What users said” (heading 2): three quoted bullets, each starting with its theme name in bold
- “Recommended actions” (heading 2): three numbered steps

`pulse.txt` is the same note with the markers removed, which is exactly what the Docs connector reads back. The Doc gets `pulse.md` (real headings, bold, lists); the Gmail draft gets `pulse.txt` plus the Doc URL as its plain-text part and an HTML part rendered from `pulse.md`. The gate, word count, and privacy checks run on `pulse.txt`, and the gate also requires each quote verbatim in it.

Every line, including headings, is in the 250-word ceiling. Run logs, the Google Doc title, and the email subject are not part of the note.

If the draft is over 250 words, the composer drops the LLM insights, then the LLM summary, then uses full template actions, then short template actions. It never edits a quote. If the note is still over the limit, quote selection is rerun with a lower maximum snippet length. If it still cannot fit, validation fails and nothing is published.

### Validation gate

All of these must be true before MCP is called:

| Rule | Check |
| --- | --- |
| Themes clustered | Distinct assigned themes ≤ 5 |
| Pulse themes | Exactly 3, each one of the clustered themes, ordered by the ranker |
| Quotes | Exactly 3, each an exact substring of a redacted review in the matching theme |
| Quote wording | No quote was generated or paraphrased. Containment is the proof |
| Actions | Exactly 3, each names one of the top 3 themes, each count matches cluster stats |
| Length | Note is ≤ 250 words |
| Privacy | Note and draft body match none of the identifier patterns, and contain no reviewer names |
| Empty input | Zero in-window reviews fails the run. No placeholder pulse is written |
| Delivery scope | The draft payload has no send flag |

### Run modes

| Mode | Behavior |
| --- | --- |
| `local` (`--mode local`, `--no-deliver`) | Fetch through validate. Write `pulse.json` / `pulse.txt` and a RunRecord stub. Do not call Docs or Gmail. |
| `deliver` | Requires a gate pass (from this run or a prior local run’s artifacts). Preflight MCP, publish Doc, create draft, complete RunRecord. |

Deliver may resume without refetching: publish from existing validated `data/out/` artifacts; if Docs already succeeded and Gmail failed, create the draft only and reuse stored `doc_id` / `doc_url`.

### Docs publisher

The agent looks up the tool on the Docs connector that can create a document and the tool that can update an existing document’s body. The week’s run record stores the document id. A rerun in the same week updates that document. A new week creates a new document. The tool’s returned URL is the pointer used in the draft.

Document title comes from `doc_title_template` (default `Groww weekly pulse — {week}`). The publisher sends the validated note as the document body. It does not ask the model to rewrite the note during the tool call.

### Gmail drafter

The agent looks up the tool that creates a draft. The draft is addressed to the configured recipient, which is the operator or an alias. Subject comes from `email_subject_template` (default `Groww weekly pulse — {week}`). Body: the note, then the document URL on its own line. If the connector can only take a short body, the body is the URL and one sentence pointing at the doc, and the doc still holds the full note.

The drafter does not call a send, send-draft, or modify-and-send tool.

## Data

### Review

| Field | Rule |
| --- | --- |
| `id` | Hash of date, rating, and redacted text. Not a store user id |
| `rating` | Integer 1–5 when the export provides it |
| `title` | Optional. Redacted |
| `text` | Required. Redacted |
| `date` | Review date from the export |
| `theme` | One of the five names, or `unthemed` |

### Cluster

| Field | Rule |
| --- | --- |
| `theme` | Codebook name |
| `count` | Reviews assigned to this theme |
| `average_rating` | Mean rating of those reviews |
| `low_rating_count` | Reviews with rating 1 or 2 |

### Pulse

| Field | Rule |
| --- | --- |
| `window_start`, `window_end` | Actual dates used |
| `review_count` | Reviews inside the window after redaction |
| `themes` | The top 3 clusters |
| `quotes` | Three items: `theme`, `text`, `source_id` |
| `actions` | Three items: `theme`, `text`, `evidence_count` |
| `word_count` | Words in the composed note |
| `doc_id`, `doc_url` | Filled after publish |
| `draft_id` | Filled after the draft is created |

`source_id` stays in the local artifact so the gate can audit quotes. It is not copied into the Doc or the email.

### RunRecord

| Field | Rule |
| --- | --- |
| `week` | ISO week key used in filenames and titles |
| `mode` | `local` or `deliver` |
| `started_at`, `finished_at` | Timestamps for the operator audit trail |
| `gate_result` | `pass` or `fail` (plus failed rule names when fail) |
| `window_start`, `window_end`, `review_count` | Window facts from the run |
| `theme_counts` | Optional summary of clustered theme sizes |
| `doc_id`, `doc_url`, `draft_id` | Empty in local mode; filled as delivery steps succeed |
| `last_step` | e.g. `validate`, `docs`, `gmail`, `complete`, or a named failure |

## Privacy

Redaction runs before classification, quote selection, and any model call. Later stages only see redacted text.

Patterns removed from title and text:

- Email addresses
- Phone numbers
- `@handles`
- Long hex or numeric tokens that look like device or account ids

Reviewer name columns are not redacted in place. They are dropped at ingest so they never enter the pipeline. Quotes that still match an identifier pattern after redaction are skipped, and the selector takes the next snippet. The Doc, the draft, and the note embed no usernames, emails, or device ids.

## MCP contract

Connectors are whatever this environment provides for Docs and Gmail. The pipeline names capabilities, not a vendor SDK.

| Capability | Used for | Not used |
| --- | --- | --- |
| Create a document with a title and body | First publish of a week | — |
| Update a document’s body by id | Rerun of the same week | — |
| Return a document URL | Link in the draft | — |
| Create an email draft with to, subject, and body | The weekly draft | Send, schedule, or forward |

Preflight lists the connected MCP tools and checks that both capabilities exist. If either is missing, stages 2–11 may still produce a local note for inspection. Stages 12–13 do not run, and they do not fall back to the Google REST APIs.

Tool arguments are the validated note and the recipient from config. Credentials never appear in config, in the repo, or in the prompt that asks the agent to publish.

## Config

| Key | Default | Bound |
| --- | --- | --- |
| `package_id` | `com.nextbillion.groww` | Fixed for this project |
| `window_weeks` | `12` | 8–12 |
| `max_themes` | `5` | Hard cap, equal to the codebook |
| `pulse_theme_count` | `3` | The written pulse |
| `quote_count` | `3` | One per pulse theme |
| `action_count` | `3` | One per pulse theme |
| `max_words` | `250` | The composed note |
| `recipient` | Operator or alias | Draft recipient only |
| `default_run_mode` | `local` | `local` or `deliver` |
| `doc_title_template` | `Groww weekly pulse — {week}` | Docs title; `{week}` required |
| `email_subject_template` | `Groww weekly pulse — {week}` | Gmail subject; `{week}` required |
| `export_path` | `data/inbox/` | Local export written by fetch, read by ingest |
| `locale` | `en_IN` | Play listing language |
| `country` | `in` | Play country for public reviews |
| `fetch_count` | `200` | Max public reviews to pull per run |
| `llm.enabled` | `false` in code, `true` in `pipeline.yaml` | Summary, insights, actions only |
| `llm.base_url`, `model`, `api_key_env` | `https://api.groq.com/openai/v1`, `openai/gpt-oss-120b`, `GROQ_API_KEY` | Any OpenAI-compatible endpoint. Key from env only |
| `llm.reasoning_effort` | `low` | `low`, `medium`, `high`, or omitted |
| `llm.sample_reviews_per_theme` | `5` | 1–10 |
| `llm.max_summary_words` | `45` | 15–80 |
| `llm.max_insight_words` | `15` | 5–30 |
| `llm.max_action_words` | `30` | 10–60 |
| `llm.timeout_seconds` | `60` | 5–120 |

## Repository layout

```text
docs/
  problemStatement.md      context and requirements
  architecture.md          this document
data/
  inbox/                   local public export written by fetch
  processed/               redacted reviews and clusters
  out/                     validated pulse.json, pulse.txt, and pulse.md
  runs/                    week, doc id, draft id, counts
src/
  fetch.py                 public review pull into data/inbox/
  ingest.py                column map, identity-column drop, window
  privacy.py               identifier redaction
  themes.py                codebook, lexicon, classifier, ranker
  quotes.py                verbatim snippet selection
  actions.py               template actions, LLM action checks
  narrative.py             one LLM call for summary, insights, actions; checks
  llm.py                   OpenAI-compatible chat call to Groq (stdlib)
  compose.py               template and word count
  validate.py              gate
  run.py                   fetch through validate; modes local / deliver
  web.py                   localhost operator console and stakeholder page
  web_data.py              console payloads; hybrid config; stakeholder privacy
web/
  index.html               operator desk
  pulse.html               stakeholder page
  static/                  console styles and scripts
config/
  pipeline.yaml            window, fetch knobs, recipient, run mode, packaging, column map, paths
tests/
  test_fetch.py
  test_privacy.py
  test_themes.py
  test_quotes.py
  test_validate.py
  test_web.py
```

`run.py` in `local` mode stops after a local pass or a local failure. In `deliver` mode, after a gate pass the agent performs publish and draft using MCP tools (or resumes a partial RunRecord), then writes the returned ids into `data/runs/`. The operator may start the same local or deliver path from `python src/web.py` at `http://127.0.0.1:8765/`. That console binds to localhost only. Pulse-contract config keys stay read-only in the UI. Docs and Gmail still go through the agent and MCP. Mail is never sent.

## Weekly run

```mermaid
sequenceDiagram
  participant Op as Operator
  participant Pipe as Pipeline
  participant Gate as Validation gate
  participant Agent as Agent
  participant Docs as Docs MCP
  participant Gmail as Gmail MCP

  Op->>Pipe: Start weekly run (local or deliver)
  Pipe->>Pipe: Fetch public reviews into data/inbox
  Pipe->>Pipe: Ingest, window, redact, classify, rank
  Pipe->>Pipe: Select quotes, write actions, compose
  Pipe->>Gate: Note plus source reviews
  alt Gate fails
    Gate-->>Op: Failures. No Doc, no draft
  else Gate passes and mode is local
    Gate-->>Op: pulse.txt, pulse.json, RunRecord stub
  else Gate passes and mode is deliver
    Gate-->>Agent: pulse.txt and pulse.json
    Agent->>Docs: Create or update the weekly doc
    Docs-->>Agent: Doc id and URL
    Agent->>Gmail: Create draft to self or alias
    Gmail-->>Agent: Draft id
    Agent-->>Op: Doc link, draft id, completed RunRecord
  end
```

## Requirement trace

| Requirement | Where it is enforced |
| --- | --- |
| Pull recent Play Store reviews within the rules | Fetch stage: public no-login pull into a local export, then ingest |
| Last 8–12 weeks, fields such as rating, title, text, date | Window stage and column map |
| At most 5 themes | Closed codebook in the classifier |
| Top 3 themes, 3 quotes, 3 actions | Ranker, selector, action writer, gate |
| Verbatim quotes, no invented wording | Substring check against redacted source |
| One-page note stakeholders can read | Composer output published through Docs MCP |
| Draft to self or an alias, containing the note or a pointer | Gmail drafter. Send is not called |
| MCP-first Docs and Gmail, including update and create | Publisher and drafter. No Google REST client for Docs/Gmail |
| Course tooling, tools called by the agent or app | Agent calls the environment’s MCP tools. The app stops at the artifact |
| Scannable and ≤250 words | Composer and gate |
| No PII in any artifact | Ingest drop, redaction, quote skip, gate |
| Concrete actions grounded in the themes | Action writer uses cluster stats only |
| Audiences: Product / Growth, Support, Leadership | One note for all three. Actions are concrete enough for Product and Support. Length suits Leadership |

## Failure behavior

| Condition | Result |
| --- | --- |
| Fetch fails or returns no reviews | Stop at fetch. No partial note |
| Export missing or columns unmapped | Stop at ingest. No partial note |
| No reviews in the window | Stop. Do not publish an empty pulse |
| Fewer than 3 themes with reviews | Stop before publish and report the clusters that exist |
| A top theme has no safe verbatim quote | Stop. Do not generate stand-in wording |
| LLM action ungrounded, or LLM unavailable | Use the template action for that theme |
| Note over 250 words after quote shortening | Stop before MCP |
| Identifier pattern in the note | Stop before MCP |
| Docs or Gmail tool missing | Keep the local artifact. Do not call Google APIs instead |
| Docs call fails | Do not create a draft that claims a URL the publisher did not return |
| Same week rerun | Update the stored doc id. Create a new draft. Do not send the previous draft |
| Local / `--no-deliver` mode | Stop after validate. Write RunRecord stub only |
| Deliver without a gate pass | Refuse. Keep Google untouched |
| Docs success, Gmail failure | Keep doc ids. Allow draft-only resume |

## Out of scope

- Play Console login, logged-in browsing, or store OAuth / developer API credentials
- OAuth, token storage, and Google REST clients for Docs or Gmail
- Sending, scheduling, or deleting mail
- A theme outside the five-name codebook
- Persisting reviewer names or device identifiers
- A scheduler, a public or hosted web app, and a database for weekly bookkeeping. A localhost operator console and stakeholder pulse page are in scope; they do not call Google
- LLM-generated quotes, theme lines, counts, or header (the LLM words the actions only)
- LLM theme generation on the critical path

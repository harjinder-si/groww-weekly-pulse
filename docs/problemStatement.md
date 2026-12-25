# Problem Statement — Groww Weekly Review Pulse

This document is the project context. It restates the assignment in `problemstatement.txt` so later work can treat it as the source of truth.

## Project

Build a weekly pulse for the **Groww** platform. Groww is the stocks, mutual fund, and IPO app on Google Play. The job is to turn public Play Store reviews into a one-page note a team can scan in minutes: what users care about, what they actually said, and what to do next.

Reviews are already public. The work is to aggregate, theme, summarize, and deliver that insight through familiar surfaces:

- **Google Docs** for the written pulse
- **Gmail** for a draft the operator can send to themselves

Credentials and REST wiring are out of scope. Google Docs and Gmail are reached through MCP servers, not a custom OAuth or REST client. The operator builds the note locally first, then delivers a Doc and an unsent Gmail draft with consistent weekly packaging (title/subject templates, resumable same-week updates).

## Product

| Field | Value |
| --- | --- |
| Product | Groww (Stocks, Mutual Fund, IPO) |
| Store | Google Play |
| Package | `com.nextbillion.groww` |
| Listing | https://play.google.com/store/apps/details?id=com.nextbillion.groww&hl=en_IN |
| Locale | `en_IN` |

## Goal

Give Product, Growth, Support, and Leadership a weekly health check grounded in real reviews, without anyone reading the raw review stream.

## Definition of done

The end-to-end flow is complete when all four steps have happened:

1. Pull recent Play Store reviews for Groww, within the constraints below.
2. Cluster those reviews into a small set of themes and distill a one-page weekly note.
3. Put that note in a Google Doc stakeholders can read.
4. Create a Gmail draft to yourself (or an alias) that contains the pulse or a clear pointer to it.

## Deliverables

### Weekly one-page pulse

The note must include:

- **Top themes** — what people are talking about most
- **Real user quotes** — verbatim snippets from reviews, with no invented wording
- **Three action ideas** — concrete next steps grounded in the themes

### Email draft

A Gmail draft to yourself or an alias that contains the weekly note, or a clear pointer to the Google Doc.

## Who this helps

| Audience | Why |
| --- | --- |
| Product / Growth | Prioritize fixes and improvements from real signals |
| Support | Align messaging with what users are actually saying |
| Leadership | One-page health check without drowning in raw reviews |

## What to build

1. **Import reviews** from roughly the last 8–12 weeks. Use the fields the export provides, such as rating, title, text, and date. In this repo, import means the pipeline **fetches** public Groww reviews into a local export under `data/inbox/`, then ingests that file (see [architecture.md](architecture.md)).
2. **Group reviews** into at most 5 themes. Example themes from the brief (use only what fits Groww): onboarding, KYC, payments, statements, withdrawals.
3. **Generate a weekly one-page note** with:
   - Top 3 themes (a subset of the clustered themes)
   - 3 user quotes
   - 3 action ideas
4. **Draft an email** with the note to yourself or an alias.

## Pulse specification

| Item | Rule |
| --- | --- |
| Clustering | At most 5 themes |
| Written pulse | Highlights the top 3 of those themes |
| Quotes | Exactly 3, copied from reviews, never paraphrased into new wording |
| Actions | Exactly 3, concrete, and grounded in the themes |
| Length | Scannable, and ≤250 words where that limit applies |
| Voice | Anonymous. Strip anything that identifies a reviewer |

## Integrations

Google Docs and Gmail are **MCP-first**.

- Use MCP (Model Context Protocol) servers to create or update the pulse document and to create the draft message.
- Do not build a bespoke OAuth client and REST client as the primary integration path.
- Use the Docs and Gmail MCP servers or connectors the environment already provides.
- MCP tools own auth and HTTP so this project does not duplicate that plumbing.

## Constraints

- **Reviews.** Public review exports only. No scraping behind store logins, and no automation that violates the store’s terms.
- **Themes.** Maximum 5 themes for clustering. The written pulse highlights the top 3.
- **Length.** Keep the note scannable and at or under 250 words where applicable.
- **Privacy.** No PII in any artifact. That includes usernames, emails, device IDs, and any other identifiable reviewer data. Quotes stay anonymous and are stripped when needed.
- **Quotes.** Verbatim only. Do not invent review wording.
- **Actions.** Grounded in the themes that actually appear in the reviews.

## Out of scope

- Handling Google credentials directly
- Custom OAuth plus REST clients for Docs or Gmail
- Logged-in or terms-violating Play Store scraping
- Publishing or sending the email (a draft is the required artifact)
- Storing identifiable reviewer data

## Success check

The project is done when a stakeholder can open one Google Doc and read, in about a minute:

- the three themes users are talking about most
- three real quotes that support those themes
- three concrete next steps

and the operator has a Gmail draft to themselves (or an alias) that contains that note or links to it.

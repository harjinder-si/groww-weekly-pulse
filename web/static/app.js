const view = document.getElementById("view");
const nav = document.getElementById("nav");
const gatePill = document.getElementById("gate-pill");
const runPill = document.getElementById("run-pill");
const topWeek = document.getElementById("top-week");
const topTitle = document.getElementById("top-title");
const refreshBtn = document.getElementById("refresh-btn");
const refreshStamp = document.getElementById("refresh-stamp");
const flow = document.getElementById("flow");

const state = {
  overview: null,
  reviews: { page: 1, theme: "", rating: "", q: "" },
  pollTimer: null,
  lastRefreshedAt: null,
  qualitySavedAt: null,
  hosted: false,
};

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function rating(value) {
  const number = Number(value);
  return Number.isFinite(number) ? number.toFixed(1) : "—";
}

function formatWhen(iso) {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return String(iso);
  return date.toLocaleString();
}

function elapsedLabel(start, end) {
  if (!start) return "—";
  const from = new Date(start).getTime();
  const to = end ? new Date(end).getTime() : Date.now();
  if (Number.isNaN(from) || Number.isNaN(to) || to < from) return "—";
  const seconds = Math.round((to - from) / 1000);
  if (seconds < 60) return `${seconds}s`;
  const minutes = Math.floor(seconds / 60);
  return `${minutes}m ${seconds % 60}s`;
}

function tokenLabel(record) {
  if (!record) return "not recorded";
  if (record.llm_total_tokens == null && record.llm_used == null) return "not recorded on this run";
  if (record.llm_used === false && !record.llm_total_tokens) return "0 · LLM off or unused";
  if (record.llm_total_tokens == null) return "LLM ran · usage not returned";
  const prompt = record.llm_prompt_tokens ?? "—";
  const completion = record.llm_completion_tokens ?? "—";
  return `${record.llm_total_tokens} total · ${prompt} prompt · ${completion} completion`;
}

function setRefreshStamp(when) {
  if (!refreshStamp) return;
  if (!when) {
    refreshStamp.textContent = "Not refreshed yet";
    return;
  }
  refreshStamp.textContent = `Last refreshed ${when.toLocaleString()}`;
}

function setRunPill(run) {
  if (!runPill) return;
  if (!run || run.status === "idle") {
    runPill.textContent = "No run in progress";
    runPill.className = "pill idle";
    return;
  }
  if (run.status === "running") {
    runPill.textContent = `Running · ${elapsedLabel(run.started_at)}`;
    runPill.className = "pill running";
    return;
  }
  runPill.textContent = run.status === "ok" ? "Last run finished" : "Last run failed";
  runPill.className = "pill" + (run.status === "fail" ? " fail" : "");
}

async function api(path, options) {
  const response = await fetch(path, {
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const payload = await response.json();
  if (!response.ok) {
    throw new Error(payload.error || `request_failed:${response.status}`);
  }
  return payload;
}

const STEP_WORDS = {
  docs_failed: "the last Doc attempt was marked failed",
  gmail_failed: "the last draft attempt was marked failed",
  docs_pending: "the Doc has not been recorded yet",
  docs_done: "the Doc is already recorded",
  complete: "the Doc and draft are already recorded",
  validate: "delivery has not been prepared yet",
};

function friendlyError(code) {
  const text = String(code || "");
  const [area, reason, detail] = text.split(":");
  const why = STEP_WORDS[detail] || (detail ? detail.replaceAll("_", " ") : "");
  if (area === "docs" && reason === "not_pending") {
    return `Can't record the Doc right now because ${why}. Click Prepare delivery first.`;
  }
  if (area === "gmail" && reason === "docs_not_done") {
    return `Can't record the draft right now because ${why}. The Doc has to be recorded first.`;
  }
  if (text === "docs:empty_doc_id") return "Enter the Doc id before clicking Record Doc.";
  if (text === "docs:doc_id_changed_on_update") {
    return "This week already has a Doc. Record that same Doc id; update the existing Doc instead of creating a new one.";
  }
  if (text === "docs:url_does_not_match_doc_id") {
    return "The Doc link doesn't match the Doc id. Paste the link that contains that id (https://docs.google.com/document/d/<id>/edit).";
  }
  if (text === "gmail:empty_draft_id") return "Enter the draft id before clicking Record draft.";
  if (text === "run_already_in_progress") return "A run is already in progress. Wait for it to finish.";
  if (text === "job:already_in_progress") return "The delivery worker is already working on this step. Wait for it to finish.";
  if (text === "job:score_the_note_first") return "Score the note on the Gate tab first.";
  if (text === "job:delivery_payload_missing") return "Prepare delivery first so the worker has this week's instructions.";
  if (text.startsWith("job:docs_not_pending")) return "Create Doc is only available after delivery is prepared and before the Doc is recorded.";
  if (text.startsWith("job:docs_not_done")) return "Create draft is only available after the Doc is recorded.";
  if (area === "gate_not_passed") {
    return `The note has not passed the gate (${(reason || "").replaceAll("_", " ")}). Start a run on This week first.`;
  }
  return text;
}

function showError(error) {
  document.getElementById("action-error")?.remove();
  view.insertAdjacentHTML(
    "afterbegin",
    `<div class="notice bad" id="action-error">${escapeHtml(friendlyError(error.message))}</div>`
  );
  view.scrollIntoView({ block: "start" });
}

function currentView() {
  return (location.hash || "#week").replace("#", "") || "week";
}

function setNav() {
  const active = currentView();
  for (const link of nav.querySelectorAll("a")) {
    link.classList.toggle("active", link.dataset.view === active);
  }
}

function setHeader(overview) {
  const week = overview.week || "No week yet";
  const record = overview.run_record || {};
  topWeek.textContent = week;
  topTitle.textContent = "Operator console";
  const gate = record.gate_result;
  gatePill.textContent = gate ? `Gate ${gate}` : "No gate yet";
  gatePill.className = "pill" + (gate === "fail" ? " fail" : gate === "pass" ? "" : " idle");
}

function empty(message) {
  return `<section class="card"><p>${escapeHtml(message)}</p></section>`;
}

function storeNotice(overview) {
  if (!overview.hosted) return "";
  return `<div class="notice">Hosted volume store: weekly files stay on the Railway volume at /app/data across sleep, restart, and redeploy. Download is optional. Wake the service and /pulse still shows the gated note. Mail is never sent from this desk.</div>`;
}

function renderArtifacts(overview) {
  const artifacts = overview.artifacts || {};
  const files = artifacts.files || [];
  if (!files.length) return "";
  const rows = files
    .map((file) => {
      const action = file.present && artifacts.ready
        ? `<a class="btn ghost" href="${escapeHtml(file.download)}">Download</a>`
        : `<span class="muted">${file.present ? "Gate not ready" : "Not on the volume yet"}</span>`;
      return `<tr>
        <td>${escapeHtml(file.name)}</td>
        <td>${escapeHtml(file.path)}</td>
        <td>${action}</td>
      </tr>`;
    })
    .join("");
  const bundle = artifacts.bundle
    ? `<div class="row" style="margin-top:12px"><a class="btn" href="${escapeHtml(artifacts.bundle)}">Download gated set</a></div>`
    : `<p>Download opens after the gate passes. Prepare delivery first if you also need delivery.json.</p>`;
  return `
    <section class="card" style="margin-top:14px">
      <h2>This week's files</h2>
      <p>The volume already holds the week. Download is optional. Give the agent pulse.md and delivery.json from this desk or a download. Mail is never sent from this desk.</p>
      <table>
        <thead><tr><th>File</th><th>Path</th><th></th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
      ${bundle}
    </section>
  `;
}

function renderWeek(overview) {
  const pulse = overview.pulse;
  const record = overview.run_record || {};
  const windowMeta = overview.window || {};
  const run = overview.run || {};
  if (!pulse) {
    return `
      ${storeNotice(overview)}
      ${runBanner(run)}
      ${empty("No gated pulse yet. Run this week to build the note.")}
      ${runPanel(overview)}
      ${renderArtifacts(overview)}
    `;
  }
  return `
    ${storeNotice(overview)}
    ${runBanner(run)}
    <section class="grid metrics">
      <article class="card metric"><div class="label">Window</div><div class="value nowrap">${escapeHtml(pulse.window_start)} → ${escapeHtml(pulse.window_end)}</div></article>
      <article class="card metric"><div class="label">Reviews in window</div><div class="value">${pulse.review_count}</div></article>
      <article class="card metric"><div class="label">Matched a theme</div><div class="value">${overview.matched_theme_count ?? "—"}</div></article>
      <article class="card metric"><div class="label">Word count</div><div class="value">${pulse.word_count} / ${overview.config_summary.max_words}</div></article>
    </section>
    <section class="grid two" style="margin-top:14px">
      <article class="card">
        <h2>Run record</h2>
        <p>Mode <strong>${escapeHtml(record.mode || "—")}</strong> · last step <strong>${escapeHtml(record.last_step || "—")}</strong></p>
        <p>Started ${escapeHtml(formatWhen(record.started_at))}<br>Finished ${escapeHtml(formatWhen(record.finished_at))}<br>Duration ${escapeHtml(elapsedLabel(record.started_at, record.finished_at))}</p>
        <p>LLM tokens: ${escapeHtml(tokenLabel(record))}</p>
        <p>Unmatched reviews: ${windowMeta.unthemed_count ?? "—"} · skipped at ingest: ${windowMeta.skipped_rows ?? "—"}</p>
      </article>
      ${runPanel(overview)}
    </section>
    ${renderArtifacts(overview)}
  `;
}

function runBanner(run) {
  if (!run || run.status === "idle") return "";
  const kind = run.status === "ok" ? "ok" : run.status === "fail" ? "bad" : "running";
  const fetchMode = run.skip_fetch === true ? "inbox export reused" : run.skip_fetch === false ? "fresh review pull" : "";
  const windowEnd = run.run_date ? `window end ${run.run_date}` : run.status === "running" ? "window end today" : "";
  return `<div class="notice ${kind}" id="run-banner">
    <strong>${escapeHtml(run.message || run.status)}</strong>
    <div class="run-meta">
      <span>Started ${escapeHtml(formatWhen(run.started_at))}</span>
      <span>Finished ${escapeHtml(run.status === "running" ? "still running" : formatWhen(run.finished_at))}</span>
      <span>Elapsed ${escapeHtml(elapsedLabel(run.started_at, run.status === "running" ? null : run.finished_at))}</span>
      ${fetchMode ? `<span>${escapeHtml(fetchMode)}</span>` : ""}
      ${windowEnd ? `<span>${escapeHtml(windowEnd)}</span>` : ""}
      ${run.status !== "running" ? `<span>LLM tokens: ${escapeHtml(tokenLabel(run))}</span>` : "<span>Working… keep this page open</span>"}
    </div>
  </div>`;
}

function runPanel(overview) {
  const skipDefault = overview.inbox_export_present ? "checked" : "";
  return `
    <article class="card">
      <h2>Run this week</h2>
      <p>A local run rebuilds the note and leaves Google untouched. Mail is never sent.</p>
      <div class="grid" style="gap:10px">
        <label class="check"><input type="checkbox" id="skip-fetch" ${skipDefault}> Skip fetch and reuse the inbox export</label>
        <label class="check"><input type="checkbox" id="no-llm"> Template wording only (no LLM)</label>
        <label class="field">Run date (window end)<input type="date" id="run-date"></label>
        <label class="field">Mode
          <select id="run-mode">
            <option value="local">Build note only (local)</option>
            <option value="deliver">Build note and prepare delivery (deliver)</option>
          </select>
        </label>
        <p class="muted">Neither mode creates the Google Doc or the Gmail draft. After the run, follow the next step shown at the top of the page.</p>
        <div class="row">
          <button class="btn" id="run-btn" type="button" ${overview.run && overview.run.status === "running" ? "disabled" : ""}>Start run</button>
        </div>
      </div>
    </article>
  `;
}

function renderPulse(pulse) {
  if (!pulse) return empty("No pulse artifact yet.");
  const themes = (pulse.themes || [])
    .map((theme) => {
      const insight = (pulse.theme_insights || {})[theme.theme] || "";
      return `<article class="theme-card">
        <h3>${escapeHtml(theme.theme)}</h3>
        <p>${theme.count} reviews · avg ${rating(theme.average_rating)} · ${theme.low_rating_count} low-rated</p>
        <p>${escapeHtml(insight)}</p>
      </article>`;
    })
    .join("");
  const quotes = (pulse.quotes || [])
    .map((quote) => {
      const source = quote.source_review
        ? `${quote.source_review.date} · ${quote.source_review.rating}★ · ${quote.source_review.theme}<br>${escapeHtml(quote.source_review.text)}`
        : "Source review not in the current themed file.";
      return `<article class="quote">
        <strong>${escapeHtml(quote.theme)}</strong>
        <p>“${escapeHtml(quote.text)}”</p>
        <small>source_id ${escapeHtml(quote.source_id)}</small>
        <div class="source">${source}</div>
      </article>`;
    })
    .join("");
  const actions = (pulse.actions || [])
    .map(
      (action) =>
        `<article class="action"><strong>${escapeHtml(action.theme)}</strong> · ${escapeHtml(action.source || "template")} · evidence ${action.evidence_count}<p>${escapeHtml(action.text)}</p></article>`
    )
    .join("");
  return `
    <section class="card">
      <h2>${escapeHtml(pulse.week || "")} pulse</h2>
      <p>Summary source: ${escapeHtml(pulse.summary_source || "template")}</p>
      <p>${escapeHtml(pulse.summary || "")}</p>
    </section>
    <section class="card" style="margin-top:14px"><h2>Top themes</h2><div class="theme-grid">${themes}</div></section>
    <section class="card" style="margin-top:14px"><h2>Quotes</h2>${quotes}</section>
    <section class="card" style="margin-top:14px"><h2>Actions</h2>${actions}</section>
  `;
}

function scoreSelect(item) {
  const options = ["pending", "fit", "unfit", "pass", "fail"]
    .map(
      (value) =>
        `<option value="${value}" ${item.result === value ? "selected" : ""}>${value}</option>`
    )
    .join("");
  return `<label class="field score-field">Score<select data-eval="${escapeHtml(item.eval)}">${options}</select></label>`;
}

function reviewSnippet(review) {
  if (!review) return "<p class='muted'>Source review not in the current themed file.</p>";
  return `<p class="evidence-meta">${escapeHtml(review.date)} · ${review.rating}★ · ${escapeHtml(review.theme)}</p>
    <p>${review.title ? `<strong>${escapeHtml(review.title)}</strong><br>` : ""}${escapeHtml(review.text)}</p>`;
}

function evalDeskCard(evalId, item, decide, evidenceHtml) {
  return `<article class="eval-card">
    <div class="eval-head">
      <div>
        <strong>${escapeHtml(evalId)}</strong>
        <p>${escapeHtml(item ? item.item : "")}</p>
        <p class="decide">Operator only decides: ${escapeHtml(decide)}</p>
      </div>
    </div>
    <div class="eval-evidence">${evidenceHtml}</div>
    ${item ? `<div class="score-row">${scoreSelect(item)}</div>` : ""}
  </article>`;
}

function renderReviewDesk(gate) {
  const desk = gate.review_desk || {};
  const items = Object.fromEntries(((gate.quality || {}).items || []).map((item) => [item.eval, item]));
  const quotes = desk.quotes || [];
  const qual01 = quotes
    .map(
      (quote) => `<div class="evidence">
        <h3>${escapeHtml(quote.theme)} · assigned theme</h3>
        <p class="quote-line">“${escapeHtml(quote.text)}”</p>
        <strong>Source review</strong>
        ${reviewSnippet(quote.source_review)}
      </div>`
    )
    .join("");
  const qual02 = quotes
    .map((quote) => {
      const peers = (quote.peer_reviews || [])
        .map((review) => `<article class="peer">${reviewSnippet(review)}</article>`)
        .join("");
      return `<div class="evidence">
        <h3>${escapeHtml(quote.theme)} quote</h3>
        <p class="quote-line">“${escapeHtml(quote.text)}”</p>
        <strong>Other reviews from the same theme</strong>
        ${peers || "<p class='muted'>No other reviews in this theme.</p>"}
      </div>`;
    })
    .join("");
  const qual03 = (desk.actions || [])
    .map(
      (action) => `<div class="evidence">
        <h3>${escapeHtml(action.theme)} action</h3>
        <p class="evidence-meta">${escapeHtml(action.owner || "Owner")} · ${escapeHtml(action.theme)} · ${action.evidence_count ?? "—"} low-rated reviews · ${escapeHtml(action.source || "template")}</p>
        <p>${escapeHtml(action.text)}</p>
      </div>`
    )
    .join("");
  return `
    <section class="card" style="margin-top:14px">
      <h2>Human quality desk</h2>
      <p>Evidence first, then the score. Each eval stays on this Gate page so the operator does not jump between Pulse, Reviews, and Themes.</p>
      <div class="eval-grid">
        ${evalDeskCard("EV-QUAL-01", items["EV-QUAL-01"], "Does this review belong to that theme?", qual01 || "<p>No quotes yet.</p>")}
        ${evalDeskCard("EV-QUAL-02", items["EV-QUAL-02"], "Is this quote typical, not a one-off?", qual02 || "<p>No quotes yet.</p>")}
        ${evalDeskCard("EV-QUAL-03", items["EV-QUAL-03"], "Is this a concrete next step?", qual03 || "<p>No actions yet.</p>")}
        ${evalDeskCard(
          "EV-QUAL-04",
          items["EV-QUAL-04"],
          "Can I restate 3 themes, 3 quotes, 3 actions after one read?",
          `<pre class="note-preview">${escapeHtml(desk.note_text || "No note yet.")}</pre>`
        )}
      </div>
      <p class="muted" style="margin-top:12px">The Doc and draft checks (EV-DEL-03, EV-DEL-04) are on the Final check tab once both exist.</p>
      <div class="row" style="margin-top:12px"><button class="btn" id="save-quality" type="button">Save quality scores</button></div>
      ${savedNotice()}
    </section>
  `;
}

function savedNotice() {
  if (!state.qualitySavedAt) return "";
  const next = ((state.overview || {}).workflow || {}).next || {};
  const title = next.title ? ` Next: ${next.title}.` : "";
  const detail = next.detail ? ` ${next.detail}` : "";
  return `<div class="notice ok" id="quality-saved">Saved ${escapeHtml(formatWhen(state.qualitySavedAt))}.${escapeHtml(title + detail)}</div>`;
}

function renderFinal(gate, workflow) {
  const desk = gate.review_desk || {};
  const items = Object.fromEntries(((gate.quality || {}).items || []).map((item) => [item.eval, item]));
  if (!workflow || !workflow.final_unlocked) {
    return `<section class="card">
      <h2>Final check</h2>
      <div class="notice">Locked until the Google Doc and the Gmail draft are both recorded on the Delivery tab. There is nothing to check yet, so scores saved now would not count.</div>
    </section>`;
  }
  // Scores saved before the current draft was recorded belong to an older Doc or draft.
  const current = (item) =>
    item && !workflow.final_scores_current ? { ...item, result: "pending" } : item;
  const draftTo = desk.draft_to || (desk.recipient ? [desk.recipient] : []);
  const draftToLabel = Array.isArray(draftTo) ? draftTo.join(", ") : String(draftTo || desk.recipient || "—");
  return `
    <section class="card">
      <h2>Final check</h2>
      <p>Open the Doc and the Gmail draft, compare them with the note, then score both.</p>
      <div class="eval-grid">
        ${evalDeskCard(
          "EV-DEL-03",
          current(items["EV-DEL-03"]),
          "Does the opened Doc match?",
          `<div class="grid two">
            <article class="evidence">
              <strong>pulse.txt</strong>
              <pre class="note-preview">${escapeHtml(desk.note_text || "No note yet.")}</pre>
            </article>
            <article class="evidence">
              <strong>Doc</strong>
              <p>${desk.doc_url ? `<a href="${escapeHtml(desk.doc_url)}" target="_blank" rel="noreferrer">${escapeHtml(desk.doc_url)}</a>` : "Doc not recorded yet."}</p>
              <p>Title: ${escapeHtml(desk.doc_title || "—")}</p>
            </article>
          </div>`
        )}
        ${evalDeskCard(
          "EV-DEL-04",
          current(items["EV-DEL-04"]),
          "Is it unsent and addressed correctly?",
          `<article class="evidence">
            <p>Draft id: ${escapeHtml(desk.draft_id || "not recorded")}</p>
            <p>To: ${escapeHtml(draftToLabel)}</p>
            <p>Subject: ${escapeHtml(desk.draft_subject || desk.email_subject || "—")}</p>
            <p>Confirm it is still in Drafts, not Sent. Mail is never sent from this console.</p>
          </article>`
        )}
      </div>
      <div class="row" style="margin-top:12px"><button class="btn" id="save-quality" type="button">Save final check</button></div>
      ${savedNotice()}
    </section>
  `;
}

function renderFlow(workflow) {
  if (!flow) return;
  if (!workflow) {
    flow.innerHTML = "";
    return;
  }
  const marks = { done: "✔", current: "●", failed: "!", todo: "○" };
  const steps = (workflow.steps || [])
    .map(
      (step, index) =>
        `<li class="flow-step ${step.status}"><span class="flow-mark">${marks[step.status] || "○"}</span>${index + 1} ${escapeHtml(step.label)}</li>`
    )
    .join("");
  const next = workflow.next || {};
  const onView = next.view && next.view === currentView();
  const go = next.view && next.label && !onView
    ? `<a class="btn" href="#${escapeHtml(next.view)}">${escapeHtml(next.label)}</a>`
    : "";
  const rerun = next.rerun
    ? `<button class="btn" id="rerun-classification" type="button">Rerun themes and classification</button>`
    : "";
  const failed = (workflow.steps || []).some((step) => step.status === "failed");
  flow.innerHTML = `
    <ol class="flow-steps">${steps}</ol>
    <div class="notice ${failed ? "bad" : "ok"} flow-next" id="next-step">
      <div>
        <strong>Next: ${escapeHtml(next.title || "")}</strong>
        <p>${escapeHtml(next.detail || "")}</p>
      </div>
      ${go || rerun ? `<div class="row">${rerun}${go}</div>` : ""}
    </div>`;
}

function renderGate(gate) {
  const live = gate.live_gate;
  const record = gate.run_record || {};
  const failed = (live && live.failed_rules) || record.failed_rules || [];
  const checklist = (gate.checklist || [])
    .map(
      (item) =>
        `<tr><td>${item.passed ? "Pass" : "Check"}</td><td>${escapeHtml(item.label)}</td></tr>`
    )
    .join("");
  const auto = ((gate.acceptance || {}).checks || [])
    .map(
      (check) =>
        `<tr><td>${check.passed ? "Pass" : "Fail"}</td><td>${escapeHtml(check.name)}</td><td>${escapeHtml(check.detail)}</td></tr>`
    )
    .join("");
  return `
    <section class="card">
      <h2>Gate</h2>
      <p>Live re-check: <strong>${live ? (live.passed ? "pass" : "fail") : "not available"}</strong> · words ${gate.word_count ?? "—"} / ${gate.max_words}</p>
      ${failed.length ? `<div class="notice bad">${failed.map(escapeHtml).join("<br>")}</div>` : `<div class="notice ok">No failed rules on the current artifacts.</div>`}
      <table><thead><tr><th>Result</th><th>Pulse rule</th></tr></thead><tbody>${checklist}</tbody></table>
    </section>
    <section class="card" style="margin-top:14px">
      <h2>Automated acceptance</h2>
      ${auto ? `<table><thead><tr><th>Result</th><th>Check</th><th>Detail</th></tr></thead><tbody>${auto}</tbody></table>` : `<p>No acceptance report for this week yet.</p>`}
    </section>
    ${renderReviewDesk(gate)}
  `;
}

function renderThemes(overview) {
  const clusters = (overview.clusters && overview.clusters.clusters) || [];
  const pulseNames = new Set(((overview.pulse && overview.pulse.themes) || []).map((item) => item.theme));
  const max = Math.max(1, ...clusters.map((item) => item.count));
  const cards = clusters
    .map((cluster) => {
      const width = Math.round((cluster.count / max) * 100);
      return `<article class="theme-card ${pulseNames.has(cluster.theme) ? "in-pulse" : ""}">
        <div class="row"><h3>${escapeHtml(cluster.theme)}</h3>${pulseNames.has(cluster.theme) ? '<span class="chip">In pulse</span>' : ""}</div>
        <p>${cluster.count} reviews · avg ${rating(cluster.average_rating)} · ${cluster.low_rating_count} rated 1-2</p>
        <div class="bar"><span style="width:${width}%"></span></div>
      </article>`;
    })
    .join("");
  return `
    <section class="card">
      <h2>All five themes</h2>
      <p>Unmatched / unthemed: ${overview.window?.unthemed_count ?? "—"} of ${overview.window?.input_count ?? overview.pulse?.review_count ?? "—"} in-window reviews.</p>
      <div class="theme-grid">${cards || "<p>No clusters yet.</p>"}</div>
    </section>
  `;
}

function renderReviews(payload) {
  const rows = (payload.reviews || [])
    .map(
      (review) => `<tr>
        <td>${escapeHtml(review.date)}</td>
        <td>${review.rating}★</td>
        <td>${escapeHtml(review.theme)}</td>
        <td class="review-text">${review.title ? `<strong>${escapeHtml(review.title)}</strong><br>` : ""}${escapeHtml(review.text)}</td>
      </tr>`
    )
    .join("");
  const themeOptions = ["", ...(payload.themes || [])]
    .map((theme) => `<option value="${escapeHtml(theme)}" ${state.reviews.theme === theme ? "selected" : ""}>${theme || "All themes"}</option>`)
    .join("");
  return `
    <section class="card">
      <h2>Redacted reviews</h2>
      <p>Identity columns are already dropped. This view never shows the raw inbox CSV.</p>
      <div class="row" style="margin-bottom:12px">
        <select id="review-theme">${themeOptions}</select>
        <select id="review-rating">
          <option value="">All ratings</option>
          ${[1, 2, 3, 4, 5].map((n) => `<option value="${n}" ${String(state.reviews.rating) === String(n) ? "selected" : ""}>${n} star</option>`).join("")}
        </select>
        <input id="review-q" placeholder="Search text" value="${escapeHtml(state.reviews.q)}">
        <button class="btn ghost" id="review-filter" type="button">Filter</button>
      </div>
      <table>
        <thead><tr><th>Date</th><th>Rating</th><th>Theme</th><th>Review</th></tr></thead>
        <tbody>${rows || `<tr><td colspan="4">No reviews match.</td></tr>`}</tbody>
      </table>
      <div class="row" style="margin-top:12px">
        <button class="btn ghost" id="review-prev" type="button">Previous</button>
        <span>Page ${payload.page} of ${payload.pages || 1} · ${payload.total} reviews</span>
        <button class="btn ghost" id="review-next" type="button">Next</button>
      </div>
    </section>
  `;
}

function actionButton(action, id, label) {
  const spec = action || { enabled: false };
  return `<button class="${spec.primary ? "btn" : "btn ghost"}" id="${id}" type="button" ${spec.enabled ? "" : "disabled"}>${escapeHtml(label)}</button>`;
}

function actionReason(...actions) {
  const reason = actions.map((action) => action && !action.enabled && action.reason).find(Boolean);
  return reason ? `<p class="muted">${escapeHtml(reason)}</p>` : "";
}

function docLink(record, current) {
  if (!record.doc_url) return "not recorded";
  const link = `<a href="${escapeHtml(record.doc_url)}" target="_blank" rel="noreferrer">${escapeHtml(record.doc_url)}</a>`;
  return current
    ? link
    : `${link}<br><span class="chip fail stale-doc">From an earlier run. Not updated with this week's note yet.</span>`;
}

function jobNotice(job) {
  if (!job) return "";
  const action = job.action === "create_draft" ? "draft" : "Doc";
  if (job.status === "pending" || job.status === "running") {
    return `<div class="notice running">The delivery worker is creating the ${escapeHtml(action)}. Keep this page open. Mail is never sent.</div>`;
  }
  if (job.status === "failed") {
    return `<div class="notice bad">The last ${escapeHtml(action)} attempt failed${job.error ? `: ${escapeHtml(job.error)}` : ""}. Click Prepare delivery, then try again.</div>`;
  }
  if (job.warning) {
    return `<div class="notice bad">${escapeHtml(job.warning)}</div>`;
  }
  return "";
}

function renderDelivery(delivery) {
  const record = delivery.run_record || {};
  const pack = delivery.packaging || {};
  const draft = delivery.draft || {};
  const actions = delivery.actions || {};
  const job = delivery.job || null;
  state.deliveryStep = record.last_step || null;
  state.deliveryJobStatus = job && job.status ? job.status : null;
  return `
    <section class="card">
      <h2>Delivery</h2>
      <div class="notice">Python never calls Google. After you score the note, click Create Doc, check the Doc, then click Create draft. A separate worker publishes the Doc and creates an unsent Gmail draft, then records the ids here. Mail is never sent.</div>
      ${jobNotice(job)}
      <p>Gate ready: <strong>${delivery.gate_ready ? "yes" : "no"}</strong>${delivery.refuse_reason ? ` · ${escapeHtml(delivery.refuse_reason)}` : ""}</p>
      <p>Last step: <strong>${escapeHtml(record.last_step || "—")}</strong></p>
      <p>Doc title: ${escapeHtml(pack.doc_title || "")}<br>Subject: ${escapeHtml(pack.email_subject || "")}<br>Recipient: ${escapeHtml(pack.recipient || "")}</p>
      <p>Doc: ${docLink(record, delivery.doc_is_current)}</p>
      <p>Draft id: ${
        record.draft_id
          ? escapeHtml(record.draft_id)
          : draft.draft_id
            ? `${escapeHtml(draft.draft_id)}<br><span class="chip fail stale-doc">From an earlier run. A new draft is needed for this week's note.</span>`
            : "not recorded"
      }</p>
      <div class="row">
        ${actionButton(actions.create_doc, "create-doc-btn", "Create Doc")}
        ${actionButton(actions.create_draft, "create-draft-btn", "Create draft")}
        ${actionButton(actions.prepare, "prepare-btn", "Prepare delivery")}
      </div>
      ${actionReason(
        actions.create_doc && !actions.create_doc.enabled ? actions.create_doc : null,
        actions.create_draft && !actions.create_draft.enabled && (record.last_step === "docs_done" || (job && job.action === "create_draft"))
          ? actions.create_draft
          : null,
        actions.prepare
      )}
    </section>
    <section class="grid two" style="margin-top:14px">
      <article class="card">
        <h2>Record Doc result</h2>
        <p class="muted">Use these only if the worker could not record the Doc.</p>
        <label class="field">Doc id<input id="doc-id" value="${escapeHtml(record.doc_id || "")}"></label>
        <label class="field">Doc URL<input id="doc-url" value="${escapeHtml(record.doc_url || "")}"></label>
        <div class="row" style="margin-top:10px">
          ${actionButton(actions.record_doc, "record-doc", "Record Doc")}
          ${actionButton(actions.record_doc_failed, "record-doc-failed", "Record Doc failed", true)}
        </div>
        ${actionReason(actions.record_doc)}
      </article>
      <article class="card">
        <h2>Record draft result</h2>
        <p class="muted">Use these only if the worker could not record the draft.</p>
        <label class="field">Draft id<input id="draft-id" value="${escapeHtml(record.draft_id || "")}"></label>
        <div class="row" style="margin-top:10px">
          ${actionButton(actions.record_draft, "record-draft", "Record draft")}
          ${actionButton(actions.record_draft_failed, "record-draft-failed", "Record draft failed", true)}
        </div>
        ${actionReason(actions.record_draft)}
      </article>
    </section>
  `;
}

function renderHistory(history) {
  const rows = (history.weeks || [])
    .map(
      (week) => `<tr>
        <td>${escapeHtml(week.week)}</td>
        <td>${escapeHtml(week.mode)}</td>
        <td>${escapeHtml(week.gate_result)}</td>
        <td>${week.review_count ?? "—"}</td>
        <td>${escapeHtml(week.last_step || "—")}</td>
        <td>${escapeHtml(formatWhen(week.started_at))}</td>
        <td>${escapeHtml(formatWhen(week.finished_at))}</td>
        <td>${escapeHtml(tokenLabel(week))}</td>
        <td>${week.doc_url ? `<a href="${escapeHtml(week.doc_url)}" target="_blank" rel="noreferrer">Doc</a>` : "—"}</td>
        <td>${escapeHtml(week.draft_id || "—")}</td>
      </tr>`
    )
    .join("");
  const comparison = history.comparison
    ? `<table><thead><tr><th>Theme</th><th>${escapeHtml(history.comparison.previous_week)}</th><th>${escapeHtml(history.comparison.current_week)}</th><th>Delta</th></tr></thead><tbody>
        ${history.comparison.themes
          .map(
            (row) =>
              `<tr><td>${escapeHtml(row.theme)}</td><td>${row.previous}</td><td>${row.current}</td><td>${row.delta}</td></tr>`
          )
          .join("")}
      </tbody></table>`
    : "<p>Need two weekly run records to compare.</p>";
  return `
    <section class="card">
      <h2>Week history</h2>
      <table><thead><tr><th>Week</th><th>Mode</th><th>Gate</th><th>Reviews</th><th>Last step</th><th>Started</th><th>Finished</th><th>LLM tokens</th><th>Doc</th><th>Draft</th></tr></thead><tbody>${rows}</tbody></table>
    </section>
    <section class="card" style="margin-top:14px"><h2>This week vs last week</h2>${comparison}</section>
  `;
}

function renderConfig(config) {
  const editable = config.editable;
  const readonly = config.readonly;
  const llm = readonly.llm || {};
  const saveNote = config.hosted
    ? "These four fields write back to pipeline.yaml in the app image, not the volume. Saves last until the next sleep or redeploy. Durable values stay in the committed yaml."
    : "These four fields write back to pipeline.yaml after the same checks the CLI uses.";
  return `
    <section class="card">
      <h2>Editable this week</h2>
      <p>${saveNote}</p>
      <div class="grid two">
        <label class="field">Window weeks (8–12)<input id="cfg-window" type="number" min="8" max="12" value="${editable.window_weeks}"></label>
        <label class="field">Recipient<input id="cfg-recipient" value="${escapeHtml(editable.recipient)}"></label>
        <label class="field">Default run mode
          <select id="cfg-mode">
            <option value="local" ${editable.default_run_mode === "local" ? "selected" : ""}>local</option>
            <option value="deliver" ${editable.default_run_mode === "deliver" ? "selected" : ""}>deliver</option>
          </select>
        </label>
        <label class="check"><input type="checkbox" id="cfg-llm" ${editable.llm_enabled ? "checked" : ""}> LLM wording enabled</label>
      </div>
      <div class="row" style="margin-top:12px"><button class="btn" id="save-config" type="button">Save editable config</button></div>
    </section>
    <section class="card" style="margin-top:14px">
      <h2>Locked contract</h2>
      <p class="lock">Shown for the run, not editable here.</p>
      <div class="readonly-grid">
        <div><span>Package</span>${escapeHtml(readonly.package_id)}</div>
        <div><span>Locale / country</span>${escapeHtml(readonly.locale)} / ${escapeHtml(readonly.country)}</div>
        <div><span>Theme / quote / action caps</span>${readonly.max_themes} / ${readonly.pulse_theme_count} themes, ${readonly.quote_count} quotes, ${readonly.action_count} actions</div>
        <div><span>Max words</span>${readonly.max_words}</div>
        <div><span>Fetch count</span>${readonly.fetch_count}</div>
        <div><span>Export path</span>${escapeHtml(readonly.export_path)}</div>
        <div><span>Doc title template</span>${escapeHtml(readonly.doc_title_template)}</div>
        <div><span>Email subject template</span>${escapeHtml(readonly.email_subject_template)}</div>
        <div><span>LLM model</span>${escapeHtml(llm.model)}</div>
        <div><span>LLM key</span>${llm.api_key_present ? "present in environment" : "not found"} · env ${escapeHtml(llm.api_key_env)}</div>
        <div><span>Short export / corpus</span>${readonly.allow_short_export} / ${readonly.allow_short_corpus}</div>
        <div><span>Identity columns dropped</span>${escapeHtml((readonly.identity_columns || []).join(", "))}</div>
      </div>
    </section>
  `;
}

async function loadView() {
  if (state.jobPollTimer) {
    clearTimeout(state.jobPollTimer);
    state.jobPollTimer = null;
  }
  setNav();
  const name = currentView();
  try {
    const overview = await api("/api/overview");
    state.overview = overview;
    state.hosted = Boolean(overview.hosted);
    setHeader(overview);
    setRunPill(overview.run);
    state.lastRefreshedAt = new Date();
    setRefreshStamp(state.lastRefreshedAt);
    renderFlow(overview.workflow);
    if (name === "week") view.innerHTML = renderWeek(overview);
    else if (name === "pulse") {
      const payload = await api("/api/pulse");
      view.innerHTML = renderPulse(payload.pulse);
    } else if (name === "gate") view.innerHTML = renderGate(await api("/api/gate"));
    else if (name === "themes") view.innerHTML = renderThemes(overview);
    else if (name === "reviews") {
      const params = new URLSearchParams({ page: String(state.reviews.page) });
      if (state.reviews.theme) params.set("theme", state.reviews.theme);
      if (state.reviews.rating) params.set("rating", state.reviews.rating);
      if (state.reviews.q) params.set("q", state.reviews.q);
      view.innerHTML = renderReviews(await api(`/api/reviews?${params}`));
    } else if (name === "delivery") {
      view.innerHTML = renderDelivery(await api("/api/delivery"));
      if (state.deliveryJobStatus === "pending" || state.deliveryJobStatus === "running") pollDeliveryJob();
    }
    else if (name === "final") view.innerHTML = renderFinal(await api("/api/gate"), overview.workflow);
    else if (name === "history") view.innerHTML = renderHistory(await api("/api/history"));
    else if (name === "config") view.innerHTML = renderConfig(await api("/api/config"));
    else view.innerHTML = empty("Unknown view.");
    bindView(name);
  } catch (error) {
    view.innerHTML = `<div class="notice bad">${escapeHtml(error.message)}</div>`;
  }
}

function bindView(name) {
  const runBtn = document.getElementById("run-btn");
  if (runBtn) {
    runBtn.addEventListener("click", startRun);
  }
  if (name === "reviews") {
    document.getElementById("review-filter")?.addEventListener("click", () => {
      state.reviews.theme = document.getElementById("review-theme").value;
      state.reviews.rating = document.getElementById("review-rating").value;
      state.reviews.q = document.getElementById("review-q").value;
      state.reviews.page = 1;
      loadView();
    });
    document.getElementById("review-prev")?.addEventListener("click", () => {
      state.reviews.page = Math.max(1, state.reviews.page - 1);
      loadView();
    });
    document.getElementById("review-next")?.addEventListener("click", () => {
      state.reviews.page += 1;
      loadView();
    });
  }
  document.getElementById("save-quality")?.addEventListener("click", saveQuality);
  document.getElementById("rerun-classification")?.addEventListener("click", rerunClassification);
  document.getElementById("save-config")?.addEventListener("click", saveConfig);
  document.getElementById("prepare-btn")?.addEventListener("click", prepareDelivery);
  document.getElementById("create-doc-btn")?.addEventListener("click", () => startDeliveryJob("create-doc"));
  document.getElementById("create-draft-btn")?.addEventListener("click", () => startDeliveryJob("create-draft"));
  document.getElementById("record-doc")?.addEventListener("click", () => recordDelivery("record-doc"));
  document.getElementById("record-doc-failed")?.addEventListener("click", () => recordDelivery("record-doc-failed"));
  document.getElementById("record-draft")?.addEventListener("click", () => recordDelivery("record-draft"));
  document.getElementById("record-draft-failed")?.addEventListener("click", () => recordDelivery("record-draft-failed"));
}

async function startRun() {
  const body = {
    skip_fetch: document.getElementById("skip-fetch").checked,
    no_llm: document.getElementById("no-llm").checked,
    run_date: document.getElementById("run-date").value || null,
    mode: document.getElementById("run-mode").value,
  };
  try {
    const run = await api("/api/run", { method: "POST", body: JSON.stringify(body) });
    setRunPill(run);
    const bannerHost = document.getElementById("run-banner");
    if (bannerHost) bannerHost.outerHTML = runBanner(run);
    else view.insertAdjacentHTML("afterbegin", runBanner(run));
    const runBtn = document.getElementById("run-btn");
    if (runBtn) runBtn.disabled = true;
    pollRun();
  } catch (error) {
    showError(error);
  }
}

async function pollRun() {
  const run = await api("/api/run");
  setRunPill(run);
  const banner = document.getElementById("run-banner");
  if (banner) banner.outerHTML = runBanner(run);
  if (run.status === "running") {
    state.pollTimer = setTimeout(pollRun, 1000);
    return;
  }
  await loadView();
}

async function saveQuality() {
  const items = {};
  for (const select of view.querySelectorAll("select[data-eval]")) {
    items[select.dataset.eval] = select.value;
  }
  const button = document.getElementById("save-quality");
  if (button) {
    button.disabled = true;
    button.textContent = "Saving…";
  }
  try {
    const saved = await api("/api/quality", { method: "POST", body: JSON.stringify({ items }) });
    state.qualitySavedAt = saved.updated_at || new Date().toISOString();
    await loadView();
    const nextStep = document.getElementById("next-step");
    if (nextStep) nextStep.scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (error) {
    showError(error);
    if (button) {
      button.disabled = false;
      button.textContent = "Save quality scores";
    }
  }
}

async function rerunClassification() {
  const button = document.getElementById("rerun-classification");
  if (button) button.disabled = true;
  try {
    const run = await api("/api/run", {
      method: "POST",
      body: JSON.stringify({
        skip_fetch: true,
        no_llm: false,
        run_date: null,
        mode: "local",
      }),
    });
    setRunPill(run);
    view.insertAdjacentHTML("afterbegin", runBanner(run));
    pollRun();
  } catch (error) {
    showError(error);
    if (button) button.disabled = false;
  }
}

async function refreshView() {
  if (refreshBtn) {
    refreshBtn.disabled = true;
    refreshBtn.textContent = "Refreshing…";
  }
  await loadView();
  if (refreshBtn) {
    refreshBtn.textContent = "Refreshed";
    setTimeout(() => {
      refreshBtn.textContent = "Refresh";
      refreshBtn.disabled = false;
    }, 1200);
  }
}

async function saveConfig() {
  const body = {
    window_weeks: Number(document.getElementById("cfg-window").value),
    recipient: document.getElementById("cfg-recipient").value,
    default_run_mode: document.getElementById("cfg-mode").value,
    llm_enabled: document.getElementById("cfg-llm").checked,
  };
  try {
    await api("/api/config", { method: "POST", body: JSON.stringify(body) });
    await loadView();
  } catch (error) {
    showError(error);
  }
}

async function startDeliveryJob(kind) {
  try {
    await api(`/api/delivery/${kind}`, { method: "POST", body: "{}" });
    await loadView();
  } catch (error) {
    showError(error);
  }
}

async function pollDeliveryJob() {
  if (currentView() !== "delivery") return;
  try {
    const delivery = await api("/api/delivery");
    if (currentView() !== "delivery") return;
    const status = delivery.job && delivery.job.status;
    if (status === "pending" || status === "running") {
      view.innerHTML = renderDelivery(delivery);
      bindView("delivery");
      const overview = await api("/api/overview");
      if (currentView() !== "delivery") return;
      state.overview = overview;
      renderFlow(overview.workflow);
      state.jobPollTimer = setTimeout(pollDeliveryJob, 1500);
      return;
    }
    await loadView();
  } catch (error) {
    showError(error);
  }
}

async function prepareDelivery() {
  if (
    state.deliveryStep === "complete" &&
    !window.confirm(
      "Delivery is already complete for this week.\n\nPrepare delivery starts it over: the Doc must be updated and recorded again, and a new draft created and recorded. Do this only if Final check found a problem. Continue?"
    )
  ) {
    return;
  }
  try {
    await api("/api/delivery/prepare", { method: "POST", body: "{}" });
    await loadView();
  } catch (error) {
    showError(error);
  }
}

const FAILED_CONFIRM = {
  "record-doc-failed":
    "Mark the Doc step as failed?\n\nUse this only if the Google Docs call really failed. No draft will be created, and you will need to click Prepare delivery before trying again.",
  "record-draft-failed":
    "Mark the draft step as failed?\n\nUse this only if the Gmail draft call really failed. The Doc stays recorded; click Prepare delivery to retry only the draft.",
};

async function recordDelivery(kind) {
  if (FAILED_CONFIRM[kind] && !window.confirm(FAILED_CONFIRM[kind])) return;
  const body = {};
  if (kind === "record-doc") {
    body.doc_id = document.getElementById("doc-id").value;
    body.doc_url = document.getElementById("doc-url").value;
  } else if (kind === "record-draft") {
    body.draft_id = document.getElementById("draft-id").value;
  } else {
    body.reason = "operator_marked_failed";
  }
  try {
    await api(`/api/delivery/${kind}`, { method: "POST", body: JSON.stringify(body) });
    await loadView();
  } catch (error) {
    showError(error);
  }
}

refreshBtn.addEventListener("click", refreshView);
window.addEventListener("hashchange", loadView);
loadView().then(() => {
  if (state.overview?.run?.status === "running") pollRun();
});

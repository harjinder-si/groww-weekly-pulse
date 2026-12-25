const sheet = document.getElementById("sheet");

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

function render(payload) {
  if (!payload.ready || !payload.pulse) {
    sheet.innerHTML = `<p class="empty">No gated pulse is on disk yet. The operator needs to run this week first.</p>`;
    return;
  }
  const pulse = payload.pulse;
  const matched = pulse.themed_count != null ? ` · ${pulse.themed_count} matched a theme` : "";
  const themes = (pulse.themes || [])
    .map((theme) => {
      const insight = (pulse.theme_insights || {})[theme.theme] || "";
      return `<section class="theme">
        <h3>${escapeHtml(theme.theme)}</h3>
        <p>${theme.count} reviews · avg rating ${rating(theme.average_rating)} · ${theme.low_rating_count} rated 1-2 stars</p>
        <p class="insight">${escapeHtml(insight)}</p>
      </section>`;
    })
    .join("");
  const quotes = (pulse.quotes || [])
    .map(
      (quote) =>
        `<blockquote><strong>${escapeHtml(quote.theme)}</strong>“${escapeHtml(quote.text)}”</blockquote>`
    )
    .join("");
  const actions = (pulse.actions || [])
    .map((action) => `<li>${escapeHtml(action.text)}</li>`)
    .join("");

  document.title = `Groww weekly pulse — ${pulse.week || ""}`.trim();
  sheet.innerHTML = `
    <p class="kicker">Groww · ${escapeHtml(pulse.week || "")}</p>
    <h1>Weekly review pulse</h1>
    <p class="meta">${escapeHtml(pulse.window_start)} to ${escapeHtml(pulse.window_end)} · ${pulse.review_count} Play Store reviews${matched}</p>
    <h2>Summary</h2>
    <p class="summary">${escapeHtml(pulse.summary || "")}</p>
    <h2>Top themes</h2>
    <div class="themes">${themes}</div>
    <h2>What users said</h2>
    ${quotes}
    <h2>Recommended actions</h2>
    <ol>${actions}</ol>
    <footer>Anonymous public Play Store reviews. No reviewer names or account ids.</footer>
  `;
}

fetch("/api/public/pulse")
  .then((response) => response.json())
  .then(render)
  .catch(() => {
    sheet.innerHTML = `<p class="empty">Could not load the pulse.</p>`;
  });

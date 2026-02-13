// spell_ui.js

const IGNORE_KEY = "spellcheck_ignore_words_v1";
const UIState = {
  issues: [],
  activeIssueIdx: -1,
  ignoredWords: new Set(),
};

function loadIgnoredWords() {
  try {
    const raw = localStorage.getItem(IGNORE_KEY);
    if (!raw) return new Set();
    const arr = JSON.parse(raw);
    return new Set(Array.isArray(arr) ? arr : []);
  } catch (_err) {
    return new Set();
  }
}

function saveIgnoredWords() {
  localStorage.setItem(IGNORE_KEY, JSON.stringify([...UIState.ignoredWords]));
}

UIState.ignoredWords = loadIgnoredWords();

function escapeHtml(text) {
  return String(text)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#039;");
}

function normalizeWord(text) {
  return String(text || "")
    .trim()
    .toLowerCase()
    .replace(/^[^a-z0-9']+|[^a-z0-9']+$/g, "");
}

async function checkText(text) {
  const res = await fetch("http://127.0.0.1:8000/check", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text }),
  });
  if (!res.ok) {
    throw new Error(`API error: ${res.status}`);
  }
  return res.json();
}

function removeSuggestionPopup() {
  const existing = document.getElementById("suggestionPopup");
  if (existing) existing.remove();
}

function getIssueToken(issue, fullText) {
  const start = Number(issue.offset);
  const len = Number(issue.length);
  if (!Number.isInteger(start) || !Number.isInteger(len) || start < 0 || len <= 0) return "";
  return normalizeWord(fullText.slice(start, start + len));
}

function filterIgnoredIssues(issues, fullText) {
  return issues.filter((issue) => {
    const tok = getIssueToken(issue, fullText);
    if (!tok) return true;
    return !UIState.ignoredWords.has(tok);
  });
}

function setActiveIssue(idx) {
  UIState.activeIssueIdx = idx;
  document.querySelectorAll(".highlight").forEach((el) => {
    const elIdx = Number(el.getAttribute("data-idx"));
    if (elIdx === idx) {
      el.style.outline = "2px solid #1f4b99";
      el.scrollIntoView({ behavior: "smooth", block: "center" });
    } else {
      el.style.outline = "none";
    }
  });

  document.querySelectorAll(".issue-item").forEach((el) => {
    const elIdx = Number(el.getAttribute("data-idx"));
    el.style.background = elIdx === idx ? "#e8f0ff" : "transparent";
  });
}

function renderIssuePanel(issuePanel, issues, textarea, resultsDiv) {
  if (!issuePanel) return;
  const summary = issuePanel.querySelector("#issueSummary");
  const list = issuePanel.querySelector("#issueList");
  if (!summary || !list) return;

  if (!issues.length) {
    summary.textContent = "No issues found.";
    list.innerHTML = "";
    return;
  }

  summary.textContent = `${issues.length} issue(s). Ignored terms: ${UIState.ignoredWords.size}`;
  list.innerHTML = issues
    .map((issue, idx) => {
      const src = issue.source || "check";
      const msg = escapeHtml(issue.message || "Issue");
      return `<div class="issue-item" data-idx="${idx}" style="padding:6px;border-bottom:1px solid #eee;cursor:pointer;">
        <div style="font-size:12px;color:#666;">${escapeHtml(src)}</div>
        <div>${msg}</div>
      </div>`;
    })
    .join("");

  list.querySelectorAll(".issue-item").forEach((el) => {
    el.addEventListener("click", () => {
      const idx = Number(el.getAttribute("data-idx"));
      setActiveIssue(idx);
      const span = document.querySelector(`.highlight[data-idx="${idx}"]`);
      const issue = UIState.issues[idx];
      if (span && issue) {
        createSuggestionPopup(issue, span, textarea, resultsDiv, issuePanel);
      }
    });
  });
}

function renderHighlights(issues, textarea, resultsDiv, issuePanel) {
  const text = textarea.value;
  if (!issues || issues.length === 0) {
    resultsDiv.innerHTML = "<p>No issues found!</p>";
    renderIssuePanel(issuePanel, [], textarea, resultsDiv);
    return;
  }

  let highlighted = "";
  let lastIndex = 0;
  const renderable = [];

  issues.forEach((issue) => {
    const start = Number(issue.offset);
    const len = Number(issue.length);
    const end = start + len;
    if (start < lastIndex || start < 0 || end > text.length) return;

    highlighted += escapeHtml(text.slice(lastIndex, start));
    const idx = renderable.length;
    highlighted += `<span class="highlight" data-idx="${idx}" data-offset="${start}" data-length="${len}">${escapeHtml(
      text.slice(start, end)
    )}</span>`;
    lastIndex = end;
    renderable.push(issue);
  });

  highlighted += escapeHtml(text.slice(lastIndex));
  resultsDiv.innerHTML = highlighted;
  UIState.issues = renderable;
  UIState.activeIssueIdx = -1;

  document.querySelectorAll(".highlight").forEach((span) => {
    span.addEventListener("click", () => {
      const idx = Number(span.getAttribute("data-idx"));
      const issue = UIState.issues[idx];
      if (!issue) return;
      setActiveIssue(idx);
      createSuggestionPopup(issue, span, textarea, resultsDiv, issuePanel);
    });
  });

  renderIssuePanel(issuePanel, UIState.issues, textarea, resultsDiv);
}

async function runCheckAndRender(textarea, resultsDiv, issuePanel) {
  const text = textarea.value;
  if (!text) {
    resultsDiv.innerHTML = "<p>Please enter some text.</p>";
    removeSuggestionPopup();
    if (issuePanel) {
      const summary = issuePanel.querySelector("#issueSummary");
      const list = issuePanel.querySelector("#issueList");
      if (summary) summary.textContent = "Please enter some text.";
      if (list) list.innerHTML = "";
    }
    return;
  }

  const data = await checkText(text);
  const issues = [...(data.issues || [])].sort((a, b) => a.offset - b.offset);
  const filtered = filterIgnoredIssues(issues, text);
  renderHighlights(filtered, textarea, resultsDiv, issuePanel);
}

function applyIssueFix(issue, span, textarea, editedSuggestion) {
  const issueOffset = Number(span.getAttribute("data-offset"));
  const issueLength = Number(span.getAttribute("data-length"));
  const custom = editedSuggestion == null ? "" : String(editedSuggestion);

  if (issueOffset < 0 || issueLength < 0) {
    return false;
  }

  textarea.value =
    textarea.value.slice(0, issueOffset) +
    custom +
    textarea.value.slice(issueOffset + issueLength);
  return true;
}

function createSuggestionPopup(issue, span, textarea, resultsDiv, issuePanel) {
  removeSuggestionPopup();

  const popup = document.createElement("div");
  popup.id = "suggestionPopup";
  popup.style.position = "absolute";
  popup.style.background = "#fff";
  popup.style.border = "1px solid #ccc";
  popup.style.padding = "10px";
  popup.style.zIndex = 1000;
  popup.style.maxWidth = "420px";
  popup.style.boxShadow = "0 2px 10px rgba(0,0,0,0.2)";
  document.body.appendChild(popup);

  const rect = span.getBoundingClientRect();
  popup.style.top = window.scrollY + rect.bottom + 5 + "px";
  popup.style.left = window.scrollX + rect.left + "px";

  const originalSnippet = span.textContent || "";
  const suggestions = Array.isArray(issue.replacements)
    ? issue.replacements.filter(Boolean)
    : [];
  const suggested = suggestions[0] || issue.replacement || originalSnippet;
  popup.innerHTML = `
    <p><b>Issue:</b> ${escapeHtml(issue.message || "")}</p>
    <p><b>Replace snippet:</b> <code>${escapeHtml(originalSnippet)}</code></p>
    <p><b>Editable replacement:</b></p>
    <textarea id="editableFix" rows="2" style="width: 100%; box-sizing: border-box;">${escapeHtml(
      suggested || ""
    )}</textarea>
    <div id="suggestionsRow" style="margin-top:8px;display:flex;gap:6px;flex-wrap:wrap;"></div>
    <div style="margin-top:8px;display:flex;gap:6px;flex-wrap:wrap;">
      <button id="resetBtn">Reset to top suggestion</button>
      <button id="acceptBtn">Accept</button>
      <button id="ignoreWordBtn">Ignore word</button>
      <button id="ignoreBtn">Close</button>
    </div>
  `;

  const editableFix = document.getElementById("editableFix");
  const suggestionsRow = document.getElementById("suggestionsRow");

  suggestions.forEach((candidate) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = candidate;
    btn.style.fontSize = "12px";
    btn.onclick = () => {
      editableFix.value = candidate;
      editableFix.focus();
    };
    suggestionsRow.appendChild(btn);
  });

  const acceptFix = async () => {
    const editedFix = editableFix.value;
    const applied = applyIssueFix(issue, span, textarea, editedFix);
    removeSuggestionPopup();
    if (!applied) return;
    await runCheckAndRender(textarea, resultsDiv, issuePanel);
  };

  document.getElementById("acceptBtn").onclick = acceptFix;
  document.getElementById("resetBtn").onclick = () => {
    editableFix.value = suggested || originalSnippet;
    editableFix.focus();
  };
  document.getElementById("ignoreWordBtn").onclick = async () => {
    const tok = normalizeWord(span.textContent);
    if (tok) {
      UIState.ignoredWords.add(tok);
      saveIgnoredWords();
    }
    removeSuggestionPopup();
    await runCheckAndRender(textarea, resultsDiv, issuePanel);
  };
  document.getElementById("ignoreBtn").onclick = () => removeSuggestionPopup();

  editableFix.addEventListener("keydown", async (evt) => {
    if (evt.key === "Enter" && !evt.shiftKey) {
      evt.preventDefault();
      await acceptFix();
    }
  });
}

window.runCheckAndRender = runCheckAndRender;

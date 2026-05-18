const state = {
  backendUrl: "",
  results: [],
  config: null
};

const els = {
  backendStatus: document.querySelector("#backendStatus"),
  llmStatus: document.querySelector("#llmStatus"),
  qdrantStatus: document.querySelector("#qdrantStatus"),
  queryInput: document.querySelector("#queryInput"),
  yearFrom: document.querySelector("#yearFrom"),
  yearTo: document.querySelector("#yearTo"),
  searchBtn: document.querySelector("#searchBtn"),
  analyzeBtn: document.querySelector("#analyzeBtn"),
  resetBtn: document.querySelector("#resetBtn"),
  importBtn: document.querySelector("#importBtn"),
  manualInput: document.querySelector("#manualInput"),
  dedupeBtn: document.querySelector("#dedupeBtn"),
  indexBtn: document.querySelector("#indexBtn"),
  exportBtn: document.querySelector("#exportBtn"),
  resultCount: document.querySelector("#resultCount"),
  results: document.querySelector("#results"),
  messages: document.querySelector("#messages"),
  summaryOutput: document.querySelector("#summaryOutput"),
  translationOutput: document.querySelector("#translationOutput"),
  template: document.querySelector("#resultTemplate")
};

function apiBase() {
  if (state.backendUrl) return state.backendUrl.replace(/\/$/, "");
  return window.location.protocol === "file:" ? "http://127.0.0.1:8787" : "";
}

function setStatus(el, kind, label) {
  el.className = `status-dot ${kind}`;
  el.textContent = label;
}

function showMessage(text, isError = false) {
  els.messages.hidden = !text;
  els.messages.textContent = text || "";
  els.messages.classList.toggle("error", isError);
}

function renderProse(el, text, fallback) {
  const value = (text || fallback || "").trim().replace(/\s+-\s+/g, "\n- ");
  el.innerHTML = "";
  if (!value) {
    el.textContent = fallback || "";
    return;
  }

  const lines = value.split(/\n+/).map((line) => line.trim()).filter(Boolean);
  let list = null;
  for (const line of lines) {
    const bullet = line.match(/^[-*]\s+(.+)/);
    if (bullet) {
      if (!list) {
        list = document.createElement("ul");
        el.appendChild(list);
      }
      const li = document.createElement("li");
      li.textContent = bullet[1];
      list.appendChild(li);
      continue;
    }

    list = null;
    const heading = line.match(/^([^:]{3,80}):\s*(.+)$/);
    const p = document.createElement("p");
    if (heading) {
      const strong = document.createElement("strong");
      strong.textContent = `${heading[1]}: `;
      p.appendChild(strong);
      p.append(document.createTextNode(heading[2]));
    } else {
      p.textContent = line;
    }
    el.appendChild(p);
  }
}

function extractAnalysisField(text, preferredKey) {
  let value = String(text || "").trim();
  value = value.replace(/^\s*```(?:json|text|markdown)?\s*/i, "").replace(/\s*```\s*$/i, "").trim();

  if (value.startsWith("{")) {
    try {
      const parsed = JSON.parse(value);
      const selected = parsed[preferredKey] || parsed.translation || parsed.conclusions || parsed.summary;
      if (Array.isArray(selected)) return selected.map((item) => `- ${String(item).trim()}`).join("\n");
      if (selected && typeof selected === "object") {
        return Object.entries(selected)
          .map(([key, item]) => `${key}: ${Array.isArray(item) ? item.map((x) => `- ${x}`).join("\n") : item}`)
          .join("\n");
      }
      if (selected) return String(selected);
    } catch (error) {
      const summaryMatch = value.match(/"summary"\s*:\s*\[([\s\S]*?)\]\s*,\s*"(?:conclusions|translation)"/);
      const conclusionsMatch = value.match(/"(?:conclusions|translation)"\s*:\s*([\s\S]*)\}\s*$/);
      if (preferredKey === "summary" && summaryMatch) {
        return summaryMatch[1]
          .split(/",\s*"/)
          .map((item) => `- ${item.replace(/^"|"$/g, "").trim()}`)
          .join("\n");
      }
      if (preferredKey !== "summary" && conclusionsMatch) {
        return conclusionsMatch[1].replace(/^"|"$/g, "").trim();
      }
    }
  }

  return value;
}

async function request(path, options = {}) {
  const res = await fetch(`${apiBase()}${path}`, {
    headers: { "Content-Type": "application/json" },
    ...options
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.error || `HTTP ${res.status}`);
  }
  return data;
}

async function loadConfig() {
  try {
    const config = await request("/api/config");
    state.config = config;
    state.backendUrl = config.frontend_backend_url || "";
    setStatus(els.backendStatus, "ok", "Сервер");
    const provider = config.llm_provider || "llm";
    setStatus(els.llmStatus, config.llm_ready ? "ok" : "warn", provider === "gemini" ? "Gemini" : "LLM");
    setStatus(els.qdrantStatus, config.qdrant_ready ? "ok" : "warn", "Qdrant");
  } catch (error) {
    setStatus(els.backendStatus, "error", "Сервер");
    setStatus(els.llmStatus, "warn", "Gemini");
    setStatus(els.qdrantStatus, "warn", "Qdrant");
    showMessage("Запустите python server.py, чтобы поиск и анализ работали из интерфейса.", true);
  }
}

function selectedSources() {
  return [...document.querySelectorAll(".sources input:checked")].map((input) => input.value);
}

function normalizeItem(item) {
  return {
    id: item.id || item.doi || item.url || crypto.randomUUID(),
    source: item.source || "manual",
    title: item.title || "Без названия",
    authors: item.authors || "",
    year: item.year || "",
    doi: item.doi || "",
    url: item.url || "",
    pdf_url: item.pdf_url || "",
    abstract: item.abstract || "",
    type: item.type || ""
  };
}

function addResults(items) {
  const incoming = items.map(normalizeItem);
  state.results = [...state.results, ...incoming];
  dedupeResults(false);
  renderResults();
}

function dedupeResults(show = true) {
  const seen = new Set();
  const deduped = [];
  for (const item of state.results) {
    const key = (item.doi || item.url || item.title).toLowerCase().trim();
    if (!key || seen.has(key)) continue;
    seen.add(key);
    deduped.push(item);
  }
  const removed = state.results.length - deduped.length;
  state.results = deduped;
  if (show) showMessage(removed ? `Удалено дублей: ${removed}` : "Дублей не найдено.");
}

function renderResults() {
  els.resultCount.textContent = String(state.results.length);
  els.results.innerHTML = "";
  els.results.classList.toggle("empty", state.results.length === 0);

  if (!state.results.length) {
    const p = document.createElement("p");
    p.textContent = "Запустите поиск или добавьте статьи вручную. Здесь появятся DOI, источники, ссылки и краткие аннотации.";
    els.results.appendChild(p);
    return;
  }

  state.results.forEach((item, index) => {
    const node = els.template.content.cloneNode(true);
    node.querySelector(".source").textContent = item.source;
    node.querySelector("h3").textContent = item.title;
    node.querySelector(".authors").textContent = item.authors || "Авторы не указаны";
    node.querySelector(".abstract").textContent = item.abstract || "Аннотация пока не найдена.";

    const meta = node.querySelector(".meta");
    [
      item.year && `Год: ${item.year}`,
      item.type && `Тип: ${item.type}`,
      item.doi && `DOI: ${item.doi}`
    ].filter(Boolean).forEach((text) => {
      const span = document.createElement("span");
      span.textContent = text;
      meta.appendChild(span);
    });

    if (item.pdf_url) {
      const pdf = document.createElement("a");
      pdf.href = item.pdf_url;
      pdf.target = "_blank";
      pdf.rel = "noreferrer";
      pdf.textContent = "PDF";
      meta.appendChild(pdf);
    }

    const link = node.querySelector(".open-link");
    link.href = item.url || (item.doi ? `https://doi.org/${item.doi}` : "#");
    link.toggleAttribute("hidden", !(item.url || item.doi));

    node.querySelector(".remove-btn").addEventListener("click", () => {
      state.results.splice(index, 1);
      renderResults();
    });

    els.results.appendChild(node);
  });
}

async function runSearch() {
  const query = els.queryInput.value.trim();
  if (!query) {
    showMessage("Введите поисковый запрос.", true);
    return;
  }

  showMessage("Ищу публикации в выбранных источниках...");
  els.searchBtn.disabled = true;

  try {
    const data = await request("/api/search", {
      method: "POST",
      body: JSON.stringify({
        query,
        year_from: els.yearFrom.value,
        year_to: els.yearTo.value,
        sources: selectedSources(),
        limit: 25
      })
    });
    addResults(data.results || []);
    showMessage(data.messages?.join(" ") || `Найдено записей: ${data.results?.length || 0}`);
  } catch (error) {
    showMessage(error.message, true);
  } finally {
    els.searchBtn.disabled = false;
  }
}

async function runAnalysis() {
  if (!state.results.length) {
    showMessage("Сначала найдите или добавьте статьи.", true);
    return;
  }

  const provider = state.config?.llm_provider || "Gemini";
  showMessage(`Готовлю обзор и выводы через ${provider}...`);
  els.analyzeBtn.disabled = true;

  try {
    const data = await request("/api/analyze", {
      method: "POST",
      body: JSON.stringify({
        query: els.queryInput.value.trim(),
        papers: state.results
      })
    });
    renderProse(els.summaryOutput, extractAnalysisField(data.summary, "summary"), "Саммариз не получен.");
    els.summaryOutput.classList.remove("muted");
    renderProse(els.translationOutput, extractAnalysisField(data.translation, "conclusions"), "Разбор не получен.");
    els.translationOutput.classList.remove("muted");
    showMessage("Анализ готов.");
    switchTab("analysis");
  } catch (error) {
    showMessage(error.message, true);
  } finally {
    els.analyzeBtn.disabled = false;
  }
}

async function indexCorpus() {
  if (!state.results.length) {
    showMessage("Сначала найдите или добавьте статьи.", true);
    return;
  }

  showMessage("Сохраняю статьи в Qdrant...");
  els.indexBtn.disabled = true;

  try {
    const data = await request("/api/index", {
      method: "POST",
      body: JSON.stringify({ papers: state.results })
    });
    showMessage(data.message || `Проиндексировано записей: ${data.indexed_count || 0}`);
  } catch (error) {
    showMessage(error.message, true);
  } finally {
    els.indexBtn.disabled = false;
  }
}

function importManual() {
  const lines = els.manualInput.value.split(/\n+/).map((line) => line.trim()).filter(Boolean);
  if (!lines.length) return;

  const items = lines.map((line) => {
    const doi = line.match(/10\.\d{4,9}\/[-._;()/:A-Z0-9]+/i)?.[0] || "";
    const url = line.match(/https?:\/\/\S+/i)?.[0] || "";
    return normalizeItem({
      source: "manual",
      title: line.replace(url, "").trim() || doi || url,
      doi,
      url: url || (doi ? `https://doi.org/${doi}` : ""),
      abstract: "Добавлено вручную. Запустите анализ после пополнения списка статей."
    });
  });

  addResults(items);
  els.manualInput.value = "";
  showMessage(`Добавлено вручную: ${items.length}`);
}

function exportJson() {
  const blob = new Blob([JSON.stringify(state.results, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = "ems-water-dissociation-papers.json";
  a.click();
  URL.revokeObjectURL(url);
}

function switchTab(name) {
  document.querySelectorAll(".tab").forEach((tab) => tab.classList.toggle("active", tab.dataset.tab === name));
  document.querySelectorAll(".tab-panel").forEach((panel) => panel.classList.remove("active"));
  document.querySelector(`#${name}Tab`).classList.add("active");
}

function resetForm() {
  els.queryInput.value = '("water dissociation" OR "water splitting" OR "water recombination") AND (transport OR mass transfer OR ion transport) AND ("electromembrane system" OR electrodialysis OR "ion-exchange membrane" OR "bipolar membrane")';
  els.yearFrom.value = "";
  els.yearTo.value = "";
  showMessage("");
}

document.querySelectorAll(".tab").forEach((tab) => {
  tab.addEventListener("click", () => switchTab(tab.dataset.tab));
});

els.searchBtn.addEventListener("click", runSearch);
els.analyzeBtn.addEventListener("click", runAnalysis);
els.importBtn.addEventListener("click", importManual);
els.dedupeBtn.addEventListener("click", () => dedupeResults(true));
els.indexBtn.addEventListener("click", indexCorpus);
els.exportBtn.addEventListener("click", exportJson);
els.resetBtn.addEventListener("click", resetForm);

renderResults();
loadConfig();

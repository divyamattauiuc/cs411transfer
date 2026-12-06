"use strict";

const COMPARE_KEY = "collegeMatchCompareIds";
const LEGACY_FAVORITES = "collegeMatchFavoritesIds";
const MIGRATED_KEY = "collegeMatchFavoritesImported";
const byId = (id) => document.getElementById(id);
const dollars = new Intl.NumberFormat("en-US", {
  style: "currency", currency: "USD", maximumFractionDigits: 0,
});
const money = (value) => value == null ? "—" : dollars.format(value);
const percent = (value) => value == null ? "—" : `${(Number(value) * 100).toFixed(1)}%`;
const rank = (school) => school.latest_rank == null ? "—" : `#${school.latest_rank} (${school.rank_year})`;

function node(tag, text) {
  const item = document.createElement(tag);
  if (text !== undefined) item.textContent = text;
  return item;
}

function status(text) {
  byId("page-status").textContent = text;
}

async function api(path, { params = {}, method = "GET", body } = {}) {
  const url = new URL(path, window.location.origin);
  for (const [key, value] of Object.entries(params)) {
    if (value !== "" && value != null) url.searchParams.set(key, value);
  }
  const options = { method };
  if (body !== undefined) {
    options.headers = { "Content-Type": "application/json" };
    options.body = JSON.stringify(body);
  }
  const response = await fetch(url, options);
  if (response.status === 204) return;
  const result = await response.json().catch(() => null);
  if (!response.ok || result === null) {
    const error = new Error(result?.error || `Request failed (${response.status}).`);
    error.status = response.status;
    throw error;
  }
  return result;
}

function storedIds(key) {
  try {
    const values = JSON.parse(localStorage.getItem(key) || "[]");
    return Array.isArray(values) ? [...new Set(values.filter(Number.isInteger))] : [];
  } catch {
    return [];
  }
}

async function migrateFavorites() {
  if (localStorage.getItem(MIGRATED_KEY)) return;
  for (const id of storedIds(LEGACY_FAVORITES)) {
    if (id < 1 || id > 2147483647) continue;
    try {
      await api("/api/favorites", { method: "POST", body: { unitid: id } });
    } catch (error) {
      if (![404, 409].includes(error.status)) throw error;
    }
  }
  localStorage.setItem(MIGRATED_KEY, "1");
}

function button(label, action) {
  const control = node("button", label);
  control.type = "button";
  control.className = "button button-outline";
  control.addEventListener("click", async () => {
    control.disabled = true;
    try {
      await action();
    } catch (error) {
      status(error.message);
    } finally {
      control.disabled = false;
    }
  });
  return control;
}

function toggleCompare(id) {
  const ids = storedIds(COMPARE_KEY);
  const next = ids.includes(id) ? ids.filter((value) => value !== id) : [...ids, id];
  if (next.length > 3) throw new Error("Select up to three universities to compare.");
  localStorage.setItem(COMPARE_KEY, JSON.stringify(next));
}

function compareButton(id) {
  const caption = () => storedIds(COMPARE_KEY).includes(id) ? "✓ Added to Compare" : "+ Compare";
  const control = button(caption(), () => {
    toggleCompare(id);
    control.textContent = caption();
    status("");
  });
  return control;
}

function universityCard(school, favoriteIds) {
  const card = node("article");
  card.className = "university-card";
  const meta = node("p", school.latest_rank == null ? "Ranking not available" : `Rank ${rank(school)}`);
  meta.className = "meta";
  card.append(node("h3", school.name), meta);
  if (school.state_code) card.append(node("p", school.state_code));
  let saved = favoriteIds.has(school.id);
  const caption = () => saved ? "♥ Saved" : "♡ Save to Favorites";
  const save = button(caption(), async () => {
    try {
      if (saved) {
        await api(`/api/favorites/${school.id}`, { method: "DELETE" });
      } else {
        await api("/api/favorites", { method: "POST", body: { unitid: school.id } });
      }
    } catch (error) {
      if (saved ? error.status !== 404 : error.status !== 409) throw error;
    }
    saved = !saved;
    save.textContent = caption();
    status(saved ? `Saved ${school.name}.` : `Removed ${school.name} from Favorites.`);
  });
  card.append(save, compareButton(school.id));
  return card;
}

async function setUpExplore() {
  const form = byId("filter-form");
  const results = byId("university-results");
  const { states, metrics_available: available } = await api("/api/university-filters");
  const stateSelect = byId("location-filter");
  stateSelect.replaceChildren(new Option("All States", ""));
  for (const state of states) stateSelect.add(new Option(state, state));

  if (!available) {
    for (const control of form.querySelectorAll("[data-metrics], [name=tuition_type]")) {
      control.disabled = true;
    }
    byId("sort-select").querySelector('[value="tuition-asc"]').disabled = true;
    byId("filter-status").textContent = "Import the institution Scorecard CSV to enable tuition, earnings, state, size, and admission filters.";
  }

  const ranges = [
    ["tuition-filter", "tuition-value", money, "max"],
    ["earnings-filter", "earnings-value", money, "min"],
    ["acceptance-filter", "acceptance-value", (value) => `${value}%`, "max"],
  ];
  function updateLabels() {
    for (const [inputId, outputId, format, defaultEnd] of ranges) {
      const input = byId(inputId);
      byId(outputId).textContent = input.value === input[defaultEnd] ? "Any" : format(input.value);
    }
  }

  let generation = 0;
  async function refresh() {
    const current = ++generation;
    status("Loading universities…");
    const params = Object.fromEntries(new FormData(form));
    params.name = byId("search-input").value.trim();
    params.sort = byId("sort-select").value;
    for (const [inputId, , , defaultEnd] of ranges) {
      const input = byId(inputId);
      if (input.value === input[defaultEnd]) delete params[input.name];
    }
    try {
      const [data, favorites] = await Promise.all([
        api("/api/explore", { params }), api("/api/favorites"),
      ]);
      if (current !== generation) return;
      const ids = new Set(favorites.map((favorite) => favorite.id));
      results.replaceChildren(...data.map((school) => universityCard(school, ids)));
      byId("results-count").textContent = `${data.length} University Results`;
      status(data.length === 200 ? "Showing the first 200 matches." : data.length ? "" : "No universities found.");
    } catch (error) {
      if (current === generation) status(error.message);
    }
  }

  for (const select of [form, byId("search-form")]) {
    select.addEventListener("submit", (event) => { event.preventDefault(); refresh(); });
  }
  form.addEventListener("input", updateLabels);
  form.addEventListener("reset", () => setTimeout(() => { updateLabels(); refresh(); }, 0));
  byId("sort-select").addEventListener("change", refresh);
  updateLabels();
  await refresh();
}

function field(caption, control) {
  const label = node("label", caption);
  label.append(control);
  return label;
}

function favoriteCard(school, reload) {
  const card = node("article");
  card.className = "university-card";
  card.append(node("h3", school.name));
  const note = node("textarea");
  note.maxLength = 500;
  note.value = school.note;
  const priority = node("select");
  for (let value = 1; value <= 5; value++) priority.add(new Option(String(value), value));
  priority.value = school.priority;
  const endpoint = `/api/favorites/${school.id}`;
  const history = node("details");
  const records = node("ul");
  history.append(node("summary", "Priority history"), records);
  async function loadHistory() {
    const entries = await api(`${endpoint}/history`);
    records.replaceChildren(...entries.map((item) =>
      node("li", `${item.old_priority} → ${item.new_priority} · ${item.changed_at}`)));
    if (!entries.length) records.append(node("li", "No priority changes yet."));
  }
  history.addEventListener("toggle", () => {
    if (history.open) loadHistory().catch((error) => status(error.message));
  });
  const editor = node("div");
  editor.className = "favorite-editor";
  editor.append(field("Note", note), field("Priority (5 is highest)", priority),
    button("Save changes", async () => {
      await api(endpoint, { method: "PATCH", body: { note: note.value, priority: Number(priority.value) } });
      if (history.open) await loadHistory();
      status(`Updated ${school.name}.`);
    }),
    button("Remove", async () => {
      await api(endpoint, { method: "DELETE" });
      await reload();
      status(`Removed ${school.name}.`);
    }),
    compareButton(school.id));
  card.append(editor, history);
  return card;
}

function showProgramList(target, programs) {
  target.replaceChildren(...programs.map((program) =>
    node("li", `${program.program_name} · ${program.school_count} schools`)));
  if (!programs.length) target.append(node("li", "No matching programs."));
}

async function setUpFavorites() {
  const list = byId("favorites-list");
  const reload = async () => {
    const schools = await api("/api/favorites");
    list.replaceChildren(...schools.map((school) => favoriteCard(school, reload)));
    if (!schools.length) list.append(node("p", "Save schools on Explore to add them here."));
    byId("favorites-count").textContent = `${schools.length} saved ${schools.length === 1 ? "university" : "universities"}`;
  };
  byId("compare-favorites").addEventListener("click", async (event) => {
    event.preventDefault();
    try {
      const favorites = await api("/api/favorites");
      if (!favorites.length) {
        status("Save a university before comparing.");
        return;
      }
      localStorage.setItem(COMPARE_KEY, JSON.stringify(favorites.slice(0, 3).map((school) => school.id)));
      window.location.assign("/compare");
    } catch (error) {
      status(error.message);
    }
  });
  const form = byId("insights-form");
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const submit = form.querySelector("button");
    submit.disabled = true;
    try {
      const keyword = new FormData(form).get("keyword");
      const data = await api("/api/favorites/major-insights", { params: { keyword } });
      const count = data.matching_school_count;
      byId("insights-summary").textContent = `${count} saved ${count === 1 ? "school matches" : "schools match"}.`;
      showProgramList(byId("insights-programs"), data.programs);
      status("");
    } catch (error) {
      status(error.message);
    } finally {
      submit.disabled = false;
    }
  });
  await reload();
}

function renderChart(target, schools, series) {
  const entries = schools.flatMap((school) => series.map(([label, key]) => ({
    name: `${school.name}${label ? ` · ${label}` : ""}`, value: school[key],
  })));
  const maximum = Math.max(1, ...entries.map((entry) => Number(entry.value) || 0));
  target.replaceChildren();
  if (!entries.length) target.append(node("p", "Select schools to compare."));
  for (const entry of entries) {
    const row = node("div");
    row.className = "metric-bar";
    row.append(node("span", entry.name), node("strong", entry.value == null ? "Unavailable" : money(entry.value)));
    if (entry.value != null) {
      const meter = node("meter");
      meter.value = Number(entry.value);
      meter.max = maximum;
      meter.setAttribute("aria-label", entry.name);
      row.append(meter);
    }
    target.append(row);
  }
}

async function renderCompare() {
  const ids = storedIds(COMPARE_KEY).slice(0, 3);
  const { schools, shared_programs: shared } = await api("/api/compare/schools", { params: { ids: ids.join(",") } });
  const selected = byId("selected-universities");
  selected.replaceChildren(...schools.map((school) =>
    button(`${school.name} ×`, async () => { toggleCompare(school.id); await renderCompare(); })));
  if (!schools.length) selected.textContent = "No schools selected. Add schools from Explore or Favorites.";

  const header = node("tr");
  for (const title of ["Metric", ...schools.map((school) => school.name)]) {
    const cell = node("th", title);
    cell.scope = "col";
    header.append(cell);
  }
  byId("comparison-head").replaceChildren(header);
  const metrics = [
    ["Latest ranking", rank],
    ["State", (school) => school.state_code ?? "—"],
    ["In-state tuition", (school) => money(school.in_state_tuition)],
    ["Out-of-state tuition", (school) => money(school.out_of_state_tuition)],
    ["Median earnings (10 yr)", (school) => money(school.earnings_10yr)],
    ["Undergraduates", (school) => school.undergraduates?.toLocaleString() ?? "—"],
    ["Acceptance rate", (school) => percent(school.admission_rate)],
    ["Programs", (school) => school.program_count],
    ["Degree levels", (school) => school.degree_level_count],
  ];
  const rows = schools.length ? metrics.map(([label, value]) => {
    const row = node("tr");
    const name = node("th", label);
    name.scope = "row";
    row.append(name, ...schools.map((school) => node("td", value(school))));
    return row;
  }) : [];
  byId("comparison-body").replaceChildren(...rows);
  showProgramList(byId("shared-programs"), shared);
  renderChart(byId("earnings-chart"), schools, [["", "earnings_10yr"]]);
  renderChart(byId("tuition-chart"), schools, [
    ["In-state", "in_state_tuition"], ["Out-of-state", "out_of_state_tuition"],
  ]);
}

async function init() {
  if (document.body.dataset.page !== "compare") await migrateFavorites();
  if (byId("university-results")) await setUpExplore();
  if (byId("favorites-list")) await setUpFavorites();
  if (byId("selected-universities")) await renderCompare();
}

byId("add-university")?.addEventListener("click", () => window.location.assign("/"));
init().catch((error) => status(error.message));

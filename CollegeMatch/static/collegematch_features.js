(() => {
  "use strict";

  const panel = document.getElementById("collegematch-database-tools");
  if (!panel) return;

  const results = panel.querySelector("[data-results]");
  const status = panel.querySelector("[data-status]");
  const favoritesUrl = panel.dataset.favoritesUrl;

  function element(tag, value) {
    const node = document.createElement(tag);
    if (value !== undefined) node.textContent = value;
    return node;
  }

  async function api(url, method = "GET", body) {
    const options = { method };
    if (body !== undefined) {
      options.headers = { "Content-Type": "application/json" };
      options.body = JSON.stringify(body);
    }
    const response = await fetch(url, options);
    if (response.status === 204) return;
    const data = await response.json().catch(() => null);
    if (!response.ok || data === null) {
      throw new Error(data?.error || `Request failed (${response.status}).`);
    }
    return data;
  }

  async function run(action, button) {
    if (button) button.disabled = true;
    status.textContent = "";
    try {
      await action();
    } catch (error) {
      status.textContent = error.message;
    } finally {
      if (button) button.disabled = false;
    }
  }

  function showTable(target, columns, rows, emptyMessage) {
    target.replaceChildren();
    if (!rows.length) {
      target.append(element("p", emptyMessage));
      return;
    }

    const table = element("table");
    const head = table.createTHead().insertRow();
    for (const label of columns) {
      const column = element("th", label);
      column.scope = "col";
      head.append(column);
    }
    const body = table.createTBody();
    for (const values of rows) {
      const row = body.insertRow();
      for (const value of values) row.append(element("td", value));
    }
    target.append(table);
  }

  function setUpSearch() {
    const form = panel.querySelector('[data-action="search"]');
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      const query = new URLSearchParams(new FormData(form));
      query.set("limit", "50");
      run(async () => {
        const [schools, favorites] = await Promise.all([
          api(`${panel.dataset.searchUrl}?${query}`),
          api(favoritesUrl),
        ]);
        const savedIds = new Set(favorites.map((favorite) => favorite.id));
        results.replaceChildren();
        if (!schools.length) results.append(element("li", "No schools matched."));

        for (const school of schools) {
          const row = element("li");
          const save = element("button", savedIds.has(school.id) ? "Saved" : "Save");
          save.type = "button";
          save.disabled = savedIds.has(school.id);
          save.addEventListener("click", async () => {
            let saved = false;
            await run(async () => {
              await api(favoritesUrl, "POST", { unitid: school.id });
              saved = true;
              save.textContent = "Saved";
              status.textContent = `Saved ${school.name}.`;
            }, save);
            if (saved) save.disabled = true;
          });
          row.append(element("strong", school.name), save);
          results.append(row);
        }
      }, event.submitter);
    });
  }

  async function loadFavorites() {
    const favorites = await api(favoritesUrl);
    results.replaceChildren();
    if (!favorites.length) results.append(element("li", "No schools saved yet."));

    for (const favorite of favorites) {
      const url = `${favoritesUrl}/${favorite.id}`;
      const row = element("li");
      const form = element("form");
      const noteLabel = element("label", "Note");
      const note = element("textarea");
      note.value = favorite.note;
      note.maxLength = 500;
      noteLabel.append(note);

      const priorityLabel = element("label", "Priority");
      const priority = element("select");
      for (let value = 1; value <= 5; value++) {
        const option = element("option", String(value));
        option.value = value;
        priority.append(option);
      }
      priority.value = favorite.priority;
      priorityLabel.append(priority);

      const save = element("button", "Save changes");
      save.type = "submit";
      const remove = element("button", "Remove");
      remove.type = "button";

      const history = element("details");
      history.append(element("summary", "Priority history"));
      const historyList = element("ul");
      history.append(historyList);

      async function loadHistory() {
        const changes = await api(`${url}/history`);
        historyList.replaceChildren();
        if (!changes.length) historyList.append(element("li", "No priority changes yet."));
        for (const change of changes) {
          historyList.append(element("li",
            `${change.old_priority} → ${change.new_priority} (${change.changed_at})`));
        }
      }

      history.addEventListener("toggle", () => {
        if (history.open) run(loadHistory);
      });
      form.addEventListener("submit", (event) => {
        event.preventDefault();
        run(async () => {
          await api(url, "PATCH", { note: note.value, priority: Number(priority.value) });
          status.textContent = `Updated ${favorite.name}.`;
          if (history.open) await loadHistory();
        }, save);
      });
      remove.addEventListener("click", () => {
        run(async () => {
          await api(url, "DELETE");
          row.remove();
          if (!results.children.length) {
            results.append(element("li", "No schools saved yet."));
          }
          status.textContent = `Removed ${favorite.name}.`;
        }, remove);
      });

      form.append(noteLabel, priorityLabel, save, remove);
      row.append(element("strong", favorite.name), form, history);
      results.append(row);
    }
  }

  function setUpInsights() {
    const form = panel.querySelector('[data-action="insights"]');
    const summary = panel.querySelector("[data-summary]");
    const table = panel.querySelector("[data-insights]");
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      const query = new URLSearchParams(new FormData(form));
      run(async () => {
        summary.textContent = "";
        table.replaceChildren();
        const data = await api(`${panel.dataset.insightsUrl}?${query}`);
        const count = data.matching_school_count;
        summary.textContent = `${count} saved ${count === 1 ? "school matches" : "schools match"}.`;
        showTable(table, ["Program", "Saved schools"],
          data.programs.map((program) => [program.program_name, program.school_count]),
          "No matching programs.");
      }, event.submitter);
    });
  }

  async function loadComparison() {
    const data = await api(panel.dataset.compareUrl);
    showTable(results, ["University", "Programs", "Degree levels"],
      data.schools.map((school) => [school.name, school.program_count, school.degree_level_count]),
      "Save a school to start comparing.");
    showTable(panel.querySelector("[data-shared]"), ["Program", "Saved schools"],
      data.shared_programs.map((program) => [program.program_name, program.school_count]),
      "No shared programs among the saved schools.");
  }

  if (panel.dataset.page === "search") {
    setUpSearch();
  } else if (panel.dataset.page === "favorites") {
    run(loadFavorites);
    setUpInsights();
  } else {
    run(loadComparison);
  }
})();

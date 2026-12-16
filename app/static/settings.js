/* Tela de configurações. Os campos vêm de GET /config; aqui só há um editor por tipo. */
"use strict";

window.createSettings = ({ api, esc, toast, setBusy, onSaved }) => {
  const $ = (sel) => document.querySelector(sel);
  const ORIGINS = { panel: "Definido aqui", env: "Vem do .env", yaml: "Vem do YAML", default: "Valor padrão" };

  let sections = [];
  let current = null;
  let draft = {};    // chave -> valor novo (null = voltar ao valor de origem)
  let errors = {};

  const fields = () => sections.flatMap((s) => s.fields);
  const fieldOf = (key) => fields().find((f) => f.key === key);
  const isDirty = (key) => Object.prototype.hasOwnProperty.call(draft, key);
  const valueOf = (f) => (isDirty(f.key) && draft[f.key] !== null ? draft[f.key] : f.value);
  const clone = (v) => JSON.parse(JSON.stringify(v));
  const id = (key, suffix = "") => `cfg-${key}${suffix}`;

  // o banco não preserva a ordem das chaves: níveis fixos na ordem natural, o resto por nome
  const sortedPoints = (f, v) => {
    const order = f.fixed ? Object.keys(f.labels) : [];
    return Object.entries(v).sort(([a], [b]) => order.indexOf(a) - order.indexOf(b) || a.localeCompare(b));
  };

  function change(key, value) {
    const f = fieldOf(key);
    // voltar ao valor salvo desfaz a alteração
    if (f.type !== "secret" && JSON.stringify(value) === JSON.stringify(f.value)) delete draft[key];
    else draft[key] = value;
    delete errors[key];
    const row = document.querySelector(`.setting[data-key="${key}"]`);
    if (row) {
      row.classList.toggle("dirty", isDirty(key));
      row.querySelector(".setting-error")?.remove();
    }
    renderChrome();
  }

  /* ---------- editores por tipo ---------- */

  const editors = {
    bool: (f, v) => `<label class="switch"><input type="checkbox" id="${id(f.key)}" ${v ? "checked" : ""}> ${esc(f.label)}</label>`,
    text: (f, v) => `<input type="text" id="${id(f.key)}" value="${esc(v ?? "")}" autocomplete="off" spellcheck="false">`,
    textarea: (f, v) => `<textarea id="${id(f.key)}" class="prose">${esc(v ?? "")}</textarea>`,
    time: (f, v) => `<input type="time" id="${id(f.key)}" value="${esc(v)}" required>`,
    int: (f, v) => `<span class="num"><input type="number" step="1" id="${id(f.key)}" value="${esc(v)}" ${f.min !== undefined ? `min="${f.min}"` : ""} ${f.max !== undefined ? `max="${f.max}"` : ""}> ${esc(f.unit || "")}</span>`,
    select: (f, v) => `<select id="${id(f.key)}">${f.options.map(([val, label]) => `<option value="${esc(val)}" ${val === v ? "selected" : ""}>${esc(label)}</option>`).join("")}</select>`,
    secret: (f) => {
      const typed = isDirty(f.key) && draft[f.key] !== null ? draft[f.key] : "";
      return `<input type="password" id="${id(f.key)}" value="${esc(typed)}" autocomplete="new-password" placeholder="${f.is_set ? "Já configurado. Digite para substituir" : "Não configurado"}">`;
    },
    multi: (f, v) => `<div class="options" role="group" aria-label="${esc(f.label)}">${f.options.map(([val, label]) => `
      <label class="option"><input type="checkbox" data-option="${esc(val)}" ${v.includes(val) ? "checked" : ""}> ${esc(label)}</label>`).join("")}</div>`,
    list: (f, v) => `
      <div class="tokens">${v.map((item, i) => `<span class="token">${esc(item)}<button class="icon-btn" type="button" data-remove="${i}" aria-label="Remover ${esc(item)}">×</button></span>`).join("") || '<span class="small muted">Nenhum item.</span>'}</div>
      <div class="add-row"><input type="text" id="${id(f.key)}" placeholder="Novo item (vírgula separa vários)"><button class="btn small" type="button" data-add>Adicionar</button></div>`,
    map: (f, v) => `
      <div class="points">${sortedPoints(f, v).map(([name, pts], i) => `
        <div class="points-row">
          <label for="${id(f.key, "-" + i)}">${esc(f.labels?.[name] || name)}</label>
          <input type="number" step="1" min="-100" max="100" id="${id(f.key, "-" + i)}" data-name="${esc(name)}" value="${esc(pts)}">
          ${f.fixed ? "" : `<button class="icon-btn" type="button" data-remove-name="${esc(name)}" aria-label="Remover ${esc(f.labels?.[name] || name)}">×</button>`}
        </div>`).join("")}</div>
      ${f.fixed ? "" : `<div class="add-row"><input type="text" id="${id(f.key)}" placeholder="Nome"><input type="number" step="1" min="-100" max="100" value="5" aria-label="Pontos" data-new-points><button class="btn small" type="button" data-add>Adicionar</button></div>`}`,
    queries: (f, v) => `
      <div class="query-rows">${v.map((q, i) => `
        <div class="query-row ${q.enabled ? "" : "off"}" data-index="${i}">
          <input type="checkbox" data-q="enabled" ${q.enabled ? "checked" : ""} aria-label="Busca ativa">
          <input type="text" data-q="query" value="${esc(q.query)}" aria-label="Termo de busca" placeholder="Ex.: Junior Data Engineer">
          <input type="text" class="q-family" data-q="family" value="${esc(q.family)}" aria-label="Área" placeholder="Área">
          <select class="q-kind" data-q="kind" aria-label="Tipo"><option value="simple" ${q.kind === "simple" ? "selected" : ""}>Simples</option><option value="boolean" ${q.kind === "boolean" ? "selected" : ""}>Booleana</option></select>
          <button class="icon-btn" type="button" data-remove="${i}" aria-label="Remover busca">×</button>
        </div>`).join("") || '<span class="small muted">Nenhuma busca. LinkedIn e fontes brasileiras não trarão vagas.</span>'}</div>
      <button class="btn small" type="button" data-add>Adicionar busca</button>
      <p class="setting-help">A coleta alterna entre as áreas até o limite de buscas de cada fonte.</p>`,
  };

  function originLine(f) {
    if (isDirty(f.key)) {
      const text = draft[f.key] === null ? "Voltará ao valor de origem ao salvar" : "Alteração não salva";
      return `${text} · <button class="link-btn" type="button" data-undo>desfazer</button>`;
    }
    const reset = f.origin === "panel"
      ? ` · <button class="link-btn" type="button" data-reset>${f.type === "secret" ? "remover" : "restaurar"}</button>` : "";
    return ORIGINS[f.origin] + reset;
  }

  function renderField(f) {
    const wide = f.type === "queries" || f.type === "map";
    const single = !["bool", "multi", "map", "queries"].includes(f.type);
    const label = single
      ? `<label class="setting-label" for="${id(f.key)}">${esc(f.label)}</label>`
      : `<div class="setting-label">${esc(f.label)}</div>`;
    const editor = f.type === "bool"
      ? editors.bool({ ...f, label: "Ativado" }, valueOf(f)).replace("<input", `<input aria-label="${esc(f.label)}"`)
      : editors[f.type](f, valueOf(f));
    return `<div class="setting ${wide ? "wide" : ""} ${isDirty(f.key) ? "dirty" : ""}" data-key="${esc(f.key)}">
      <div>${label}${f.help ? `<p class="setting-help">${esc(f.help)}</p>` : ""}<div class="setting-origin">${originLine(f)}</div></div>
      <div>${editor}${errors[f.key] ? `<div class="setting-error" role="alert">${esc(errors[f.key])}</div>` : ""}</div>
    </div>`;
  }

  const EXTRA = {
    sources: '<a class="btn" href="#sources">Adicionar uma fonte nova</a>',
    notifications: '<button class="btn" type="button" data-test-notification>Enviar mensagem de teste</button><span class="small muted">Usa a configuração salva.</span>',
    scoring: '<button class="btn" type="button" data-recompute>Reaplicar a todas as vagas</button><span class="small muted">Usa os pesos salvos e mantém as análises do LLM.</span>',
  };

  /* ---------- render ---------- */

  function renderChrome() {
    $("#settingsTabs").innerHTML = sections.map((s) => {
      const dirty = s.fields.some((f) => isDirty(f.key));
      return `<button type="button" role="tab" id="tab-${s.id}" aria-controls="settingsBody" aria-selected="${s.id === current}" data-section="${s.id}">${esc(s.title)}${dirty ? '<span class="mark" title="Alterações não salvas">•</span>' : ""}</button>`;
    }).join("");
    const n = Object.keys(draft).length;
    $("#settingsBar").hidden = n === 0;
    $("#settingsDirty").textContent = n === 1 ? "1 alteração não salva" : `${n} alterações não salvas`;
  }

  function renderBody() {
    const s = sections.find((x) => x.id === current);
    $("#settingsBody").innerHTML = `<div class="card" role="tabpanel" aria-labelledby="tab-${s.id}"><div class="card-body">
      <p class="settings-intro">${esc(s.help)}</p>
      ${errors._ ? `<div class="setting-error" role="alert">${esc(errors._)}</div>` : ""}
      ${s.fields.map(renderField).join("")}
      ${EXTRA[s.id] ? `<div class="row setting-extra">${EXTRA[s.id]}</div>` : ""}
    </div></div>`;
  }

  function renderRow(key) {
    document.querySelector(`.setting[data-key="${key}"]`).outerHTML = renderField(fieldOf(key));
  }

  function render() {
    if (!sections.some((s) => s.id === current)) current = sections[0].id;
    renderChrome();
    renderBody();
  }

  /* ---------- dados ---------- */

  async function load() {
    draft = {};
    errors = {};
    renderChrome();
    try {
      sections = (await api("/config")).sections;
      render();
    } catch (e) {
      $("#settingsBody").innerHTML = `<div class="empty">Não foi possível carregar as configurações: ${esc(e.message)}</div>`;
    }
  }

  async function save() {
    const bad = $("#settingsBody").querySelector("input:invalid");
    if (bad) { bad.reportValidity(); return; }
    const btn = $("#settingsSave");
    setBusy(btn, true, "salvando");
    try {
      sections = (await api("/config", { method: "PUT", body: { values: draft } })).sections;
      draft = {};
      errors = {};
      render();
      toast("Configurações salvas.");
      onSaved();
    } catch (e) {
      errors = e.fields || {};
      const first = Object.keys(errors).find((k) => fieldOf(k));
      if (first) current = sections.find((s) => s.fields.some((f) => f.key === first)).id;
      if (sections.length) render();
      toast(e.fields ? (errors._ || "Corrija os campos indicados.") : e.message, "err");
    } finally {
      setBusy(btn, false);
    }
  }

  /* ---------- eventos ---------- */

  const body = $("#settingsBody");
  const contextOf = (target) => {
    const row = target.closest(".setting");
    return row ? { row, f: fieldOf(row.dataset.key) } : null;
  };

  function onEdit(target) {
    const ctx = contextOf(target);
    if (!ctx) return;
    const { row, f } = ctx;
    const main = target.id === id(f.key);
    const number = (el) => (el.value === "" || !Number.isFinite(el.valueAsNumber) ? el.value : el.valueAsNumber);
    if (f.type === "bool") change(f.key, target.checked);
    else if (f.type === "int") change(f.key, number(target));
    else if (f.type === "secret") {
      if (target.value) change(f.key, target.value);
      else { delete draft[f.key]; renderChrome(); row.classList.remove("dirty"); }
    } else if (f.type === "multi") {
      change(f.key, f.options.map(([v]) => v).filter((v) => row.querySelector(`[data-option="${CSS.escape(v)}"]`).checked));
    } else if (f.type === "map" && target.dataset.name !== undefined) {
      change(f.key, { ...valueOf(f), [target.dataset.name]: number(target) });
    } else if (f.type === "queries" && target.dataset.q) {
      const list = clone(valueOf(f));
      const item = row.querySelector(`[data-index="${target.closest(".query-row").dataset.index}"]`);
      list[item.dataset.index][target.dataset.q] = target.type === "checkbox" ? target.checked : target.value;
      item.classList.toggle("off", !list[item.dataset.index].enabled);
      change(f.key, list);
    } else if (main && ["text", "textarea", "select", "time"].includes(f.type)) {
      change(f.key, target.value);
    }
    row.querySelector(".setting-origin").innerHTML = originLine(f);
  }

  function addItem(f, row) {
    const value = clone(valueOf(f));
    const input = document.getElementById(id(f.key));
    if (f.type === "queries") {
      value.push({ query: "", family: "geral", kind: "simple", enabled: true });
    } else {
      const names = input.value.split(",").map((x) => x.trim()).filter(Boolean);
      if (!names.length) { input.focus(); return; }
      if (f.type === "list") value.push(...names.filter((n) => !value.includes(n)));
      else names.forEach((n) => { value[n] = Number(row.querySelector("[data-new-points]").value || 0); });
    }
    change(f.key, value);
    renderRow(f.key);
    if (f.type === "queries") document.querySelector(`.setting[data-key="${f.key}"] .query-row:last-child [data-q="query"]`).focus();
    else document.getElementById(id(f.key)).focus();
  }

  body.addEventListener("input", (e) => onEdit(e.target));
  body.addEventListener("keydown", (e) => {
    const ctx = e.key === "Enter" && contextOf(e.target);
    if (ctx && ["list", "map"].includes(ctx.f.type) && e.target.closest(".add-row")) {
      e.preventDefault();
      addItem(ctx.f, ctx.row);
    }
  });
  body.addEventListener("click", async (e) => {
    const btn = e.target.closest("button");
    if (!btn) return;
    const d = btn.dataset;
    if (d.testNotification !== undefined || d.recompute !== undefined) {
      setBusy(btn, true, "aguarde");
      try {
        if (d.recompute !== undefined) {
          const r = await api("/scoring/recompute-all?scope=all", { method: "POST" });
          toast(`${r.recomputed} vagas repontuadas.`);
          onSaved();
        } else {
          const r = await api("/notifications/test", { method: "POST" });
          const failed = Object.entries(r.results || {}).filter(([, ok]) => !ok).map(([k]) => k);
          if (!r.enabled) toast("Nenhum canal configurado e ativo.", "err");
          else if (failed.length) toast(`Falhou em: ${failed.join(", ")}. Veja os logs da API.`, "err");
          else toast("Mensagem de teste enviada.");
        }
      } catch (err) { toast(err.message, "err"); } finally { setBusy(btn, false); }
      return;
    }
    const ctx = contextOf(btn);
    if (!ctx) return;
    const { row, f } = ctx;
    if (d.undo !== undefined) { delete draft[f.key]; delete errors[f.key]; }
    else if (d.reset !== undefined) draft[f.key] = null;
    else if (d.add !== undefined) { addItem(f, row); return; }
    else if (d.remove !== undefined) change(f.key, valueOf(f).filter((_, i) => i !== Number(d.remove)));
    else if (d.removeName !== undefined) {
      const value = { ...valueOf(f) };
      delete value[d.removeName];
      change(f.key, value);
    } else return;
    renderChrome();
    renderRow(f.key);
  });

  $("#settingsTabs").addEventListener("click", (e) => {
    const btn = e.target.closest("[data-section]");
    if (!btn) return;
    current = btn.dataset.section;
    render();
    window.scrollTo(0, 0);
    document.getElementById(`tab-${current}`).focus();
  });
  $("#settingsSave").addEventListener("click", save);
  $("#settingsDiscard").addEventListener("click", () => { draft = {}; errors = {}; render(); });
  window.addEventListener("beforeunload", (e) => { if (Object.keys(draft).length) e.preventDefault(); });

  return {
    load,
    hasDraft: () => Object.keys(draft).length > 0,
    confirmDiscard: () => !Object.keys(draft).length || window.confirm("Descartar as alterações não salvas?"),
  };
};

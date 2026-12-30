(() => {
  "use strict";

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  const state = {
    view: "dashboard",
    jobs: { mode: "recommended", offset: 0, limit: 20, total: 0, q: "", seniority: "", modality: "", match: "", status: "", threshold: "" },
    jobsItems: [],
    notif: { offset: 0, limit: 20, total: 0, items: [] },
    sources: [],
    queries: [],
    preview: [],
    dash: null,
  };

  const pageMeta = {
    dashboard: ["Dashboard", "Visão geral da operação, saúde do sistema e últimas execuções"],
    jobs: ["Vagas", "Consulte recomendações, liste vagas e faça busca textual"],
    applications: ["Candidaturas", "Vagas que você salvou, enviou ou descartou"],
    sources: ["Fontes", "De onde as vagas vêm: adicione, teste e colete"],
    notifications: ["Notificações", "Providers, digest e histórico de envios"],
    llm: ["Scoring / LLM", "Status do provedor, classificação e recomputação de scores"],
    worker: ["Worker", "Status do scheduler e execução manual do pipeline"],
    settings: ["Configurações", "Perfil, buscas, fontes, pontuação, LLM, avisos e agenda"],
    system: ["Sistema", "Health, observabilidade, métricas e atalhos da API"],
  };

  /* ---------- helpers ---------- */

  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));

  const safeUrl = (url) => {
    try {
      const u = new URL(String(url), window.location.origin);
      return (u.protocol === "http:" || u.protocol === "https:") ? u.href : "#";
    } catch { return "#"; }
  };

  const fmtDate = (v) => {
    if (v === null || v === undefined || v === "") return "—";
    let d;
    if (typeof v === "number" || (typeof v === "string" && /^\d+(\.\d+)?$/.test(v))) {
      const n = Number(v);
      d = new Date(n > 1e12 ? n : n * 1000);
    } else {
      d = new Date(v);
    }
    return Number.isNaN(d.getTime()) ? String(v) : d.toLocaleString("pt-BR");
  };

  const fmtNum = (v) => (v === null || v === undefined || v === "" || Number.isNaN(Number(v))) ? "—" : Number(v).toLocaleString("pt-BR");

  /* nível de match a partir da classificação da API */
  const MATCH = {
    excelente: ["high", "Alto"], muito_relevante: ["high", "Alto"],
    relevante: ["medium", "Médio"],
    talvez_relevante: ["low", "Baixo"], ignorar: ["low", "Baixo"],
  };
  const matchOf = (classification) => MATCH[classification] || ["none", "Sem nota"];

  const badgeClass = (v) => {
    const s = String(v ?? "").toLowerCase();
    if (MATCH[s]) return MATCH[s][0];
    if (["ok", "sent", "enabled", "true", "connected", "ativo"].includes(s)) return "ok";
    if (["failed", "error", "err", "offline"].includes(s)) return "err";
    return "warn";
  };

  const MODALITY = { remoto: "Remoto", remoto_brasil: "Remoto (BR/LatAm)", hibrido: "Híbrido", presencial: "Presencial" };
  const SENIORITY = { intern: "Estágio", trainee: "Trainee", entry_level: "Entry-level", junior: "Júnior", pleno: "Pleno", senior: "Sênior", staff: "Staff" };

  const STATUS = { new: "Nova", saved: "Salva", applied: "Candidatei", interview: "Entrevista", closed: "Encerrada", dismissed: "Descartada" };
  const STATUS_DONE = { new: "Vaga voltou para as novas.", saved: "Vaga salva.", applied: "Candidatura registrada.", interview: "Entrevista registrada.", closed: "Candidatura encerrada.", dismissed: "Vaga descartada." };

  /* descrições podem vir em HTML: mostra só o texto (DOMParser não executa nada) */
  const plain = (html) => {
    const parse = (v) => new DOMParser().parseFromString(v.replace(/<(br|\/p|\/li|\/h\d|\/div)[^>]*>/gi, "\n"), "text/html").body.textContent;
    let text = String(html ?? "");
    if (/[<&]/.test(text)) text = parse(text);
    if (/<\w+[^>]*>/.test(text)) text = parse(text);
    return text.replace(/[ \t\u00a0]+/g, " ").replace(/\s*\n\s*\n\s*/g, "\n\n").trim();
  };

  const scoreTile = (score, classification) => {
    const [level, label] = matchOf(classification);
    return `<div class="score m-${level}" title="Match: ${label}"><b>${esc(score ?? "—")}</b><span>${label}</span></div>`;
  };

  const metaLine = (job) => {
    const company = job.company_name || job.company;
    return `<div class="job-meta">${company ? `<span class="company">${esc(company)}</span>` : ""}
      ${[...new Set([job.location, MODALITY[job.modality] || job.modality, SENIORITY[job.seniority] || job.seniority].filter(Boolean))].map((v) => `<span>${esc(v)}</span>`).join("")}</div>`;
  };

  const toast = (message, type = "ok") => {
    const el = $("#toast");
    el.textContent = message;
    el.className = "toast show " + type;
    clearTimeout(toast._t);
    toast._t = setTimeout(() => { el.className = "toast " + type; }, 3200);
  };

  const setBusy = (btn, busy, label) => {
    if (!btn) return;
    if (busy) {
      btn.dataset.original = btn.textContent;
      btn.disabled = true;
      btn.innerHTML = '<span class="spinner"></span> ' + esc(label || "processando");
    } else {
      btn.disabled = false;
      btn.textContent = btn.dataset.original || btn.textContent;
    }
  };

  async function api(path, { method = "GET", body, text = false } = {}) {
    const opts = { method, headers: {} };
    if (body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const token = sessionStorage.getItem("apiToken");
    if (token) opts.headers["Authorization"] = "Bearer " + token;
    const res = await fetch(path, opts);
    const raw = await res.text();
    if (res.status === 401) askToken(Boolean(token));
    if (!res.ok) {
      let detail = raw;
      let parsed = null;
      try {
        parsed = JSON.parse(raw);
        detail = parsed.detail || parsed.error || JSON.stringify(parsed);
      } catch { /* raw */ }
      const error = new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
      error.fields = parsed?.detail?.errors || null;
      throw error;
    }
    if (text) return raw;
    if (!raw) return null;
    try { return JSON.parse(raw); } catch { return raw; }
  }

  const jsonBlock = (data) => `<pre class="code">${esc(JSON.stringify(data, null, 2))}</pre>`;

  const detailsBlock = (title, data) => `
    <details class="raw">
      <summary>${esc(title)}</summary>
      ${jsonBlock(data)}
    </details>`;

  const statusRow = (label, value, cls) => `
    <div class="status-item">
      <span class="k">${esc(label)}</span>
      <span class="badge ${badgeClass(cls ?? value)}">${esc(value)}</span>
    </div>`;

  /* ---------- modal ---------- */

  const openModal = (title, bodyHtml, footHtml = "") => {
    $("#modalTitle").textContent = title;
    $("#modalBody").innerHTML = bodyHtml;
    $("#modalFoot").innerHTML = footHtml;
    const backdrop = $("#modalBackdrop");
    if (!backdrop.classList.contains("open")) openModal.returnTo = document.activeElement;
    backdrop.classList.add("open");
    $("#modalClose").focus();
  };
  const closeModal = () => {
    const backdrop = $("#modalBackdrop");
    if (!backdrop.classList.contains("open")) return;
    backdrop.classList.remove("open");
    // devolve o foco a quem abriu, se ainda estiver na tela
    if (openModal.returnTo?.isConnected) openModal.returnTo.focus();
  };

  const showJsonModal = (title, data) => {
    openModal(title, jsonBlock(data));
  };

  function askToken(rejected) {
    if ($("#tokenForm")) return;
    openModal("Acesso protegido", `
      <form id="tokenForm" class="stack">
        <p class="muted">${rejected ? "O token não foi aceito. " : ""}Informe o valor de API_TOKEN definido no .env. Ele fica guardado só nesta aba.</p>
        <div class="field"><label for="tokenInput">Token</label><input id="tokenInput" type="password" autocomplete="current-password" required /></div>
        <div class="row"><button class="btn primary" type="submit">Entrar</button></div>
      </form>`);
    $("#tokenForm").addEventListener("submit", (e) => {
      e.preventDefault();
      sessionStorage.setItem("apiToken", $("#tokenInput").value.trim());
      location.reload();
    });
    $("#tokenInput").focus();
  }

  const settings = window.createSettings({
    api, esc, toast, setBusy,
    onSaved: () => {
      // outras telas mostram valores de configuração: recarrega na próxima visita
      $$(".view").forEach((v) => { if (v.id !== "view-settings") delete v.dataset.loaded; });
    },
  });

  /* ---------- routing ---------- */

  const loaders = {
    dashboard: loadDashboard,
    jobs: loadJobs,
    applications: loadApplications,
    sources: loadSources,
    notifications: loadNotifications,
    llm: loadLlm,
    worker: loadWorker,
    settings: () => settings.load(),
    system: loadSystem,
  };

  function navigate(view, { force = false } = {}) {
    if (!pageMeta[view]) view = "dashboard";
    state.view = view;
    $$(".view").forEach((el) => el.classList.remove("active"));
    const target = $("#view-" + view);
    if (target) target.classList.add("active");
    $$(".nav a").forEach((a) => a.classList.toggle("active", a.dataset.view === view));
    const [title, subtitle] = pageMeta[view];
    $("#pageTitle").textContent = title;
    $("#pageSubtitle").textContent = subtitle;
    if (force || !target.dataset.loaded) {
      target.dataset.loaded = "1";
      loaders[view]?.();
    }
  }

  /* ---------- health ---------- */

  async function refreshHealth() {
    try {
      const h = await api("/health");
      $("#sideHealth").textContent = h.status || "ok";
      $("#sideHealthDot").className = "dot " + (h.status === "ok" ? "ok" : "warn");
      $("#sideEnv").textContent = h.env || "—";
      $("#topHealth").textContent = `${h.status || "ok"} • v${h.version || "0.1.0"}`;
      $("#topHealth").className = "badge " + (h.status === "ok" ? "ok" : "warn");
    } catch (e) {
      $("#sideHealth").textContent = "offline";
      $("#sideHealthDot").className = "dot err";
      $("#topHealth").textContent = "API offline";
      $("#topHealth").className = "badge err";
    }
    $("#sideUpdated").textContent = new Date().toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit" });
  }

  /* ---------- dashboard ---------- */

  async function loadDashboard() {
    await refreshHealth();
    const results = await Promise.allSettled([
      api("/observability"),
      api("/health/detailed"),
      api("/worker/status"),
      api("/scoring/llm/status"),
      api("/jobs/recommended?limit=5"),
    ]);
    const [obs, detailed, worker, llm, top] = results.map((r) => r.status === "fulfilled" ? r.value : null);
    const obsError = results[0].status === "rejected" ? results[0].reason.message : null;
    state.dash = { obs, detailed, worker, llm };

    const stats = obs || {};
    $("#kpiJobs").textContent = fmtNum(stats.jobs_total ?? "—");
    $("#kpiScored").textContent = fmtNum(stats.jobs_scored ?? "—");
    $("#kpiSent").textContent = fmtNum(stats.notifications_sent ?? "—");
    $("#kpiPending").textContent = fmtNum(stats.notifications_pending ?? "—");

    if (obsError) {
      $("#dashClassification").innerHTML = `<div class="empty">Observabilidade indisponível: ${esc(obsError)}</div>`;
      $("#dashRuns").innerHTML = `<div class="empty">Sem dados de execução.</div>`;
      $("#dashScoredHint").textContent = "—";
    } else {
      const by = stats.by_classification || {};
      const rows = [
        ["high", "Match alto", (by.excelente || 0) + (by.muito_relevante || 0)],
        ["medium", "Match médio", by.relevante || 0],
        ["low", "Match baixo", (by.talvez_relevante || 0) + (by.ignorar || 0)],
      ];
      const total = rows.reduce((acc, r) => acc + r[2], 0) || 1;
      $("#dashScoredHint").textContent = `${fmtNum(rows.reduce((a, r) => a + r[2], 0))} vagas classificadas`;
      $("#dashClassification").innerHTML = `<div class="bars">${rows.map(([key, label, value]) => `
        <div class="bar-row">
          <span>${label}</span>
          <div class="bar-track"><div class="bar-fill m-${key}" style="width:${value ? Math.max(1, value / total * 100) : 0}%"></div></div>
          <span>${fmtNum(value)}</span>
        </div>`).join("")}</div>`;
      renderRuns(stats.recent_runs || []);
    }

    const d = detailed || {};
    const notif = d.notifications || {};
    $("#dashStatus").innerHTML = [
      statusRow("API", $("#topHealth").textContent || "—", $("#topHealth").textContent.includes("offline") ? "err" : "ok"),
      statusRow("Banco", d.db || "—", d.db === "ok" ? "ok" : "err"),
      statusRow("LLM", d.llm?.provider || "—", d.llm?.enabled ? "ok" : "warn"),
      statusRow("Scheduler", d.scheduler?.enabled ? `a cada ${d.scheduler.interval_minutes} min` : "desativado", d.scheduler?.enabled ? "ok" : "warn"),
      statusRow("Notificações", (notif.telegram || notif.email) ? "provider ativo" : "sem provider", (notif.telegram || notif.email) ? "ok" : "warn"),
      statusRow("Worker", worker?.scheduler_enabled ? "API/scheduler" : "manual", worker?.scheduler_enabled ? "ok" : "warn"),
    ].join("");

    if (top && top.items) {
      $("#dashTop").innerHTML = top.items.length
        ? top.items.map((j) => `
            <article class="job compact">
              ${scoreTile(j.final_score, j.classification)}
              <div><h3>${esc(j.title)}</h3>${metaLine(j)}</div>
              <button class="btn small ghost" data-action="job-detail" data-id="${esc(j.id)}" type="button">Detalhes</button>
            </article>`).join("")
        : '<div class="empty">Nenhuma vaga recomendada ainda. Rode o pipeline ou colete de uma fonte.</div>';
    } else {
      $("#dashTop").innerHTML = '<div class="empty">Não foi possível carregar recomendações.</div>';
    }
  }

  function discardCell(run) {
    const reasons = Object.entries(run.discard_reasons || {});
    if (!reasons.length) return fmtNum(run.discarded);
    return `<details class="reasons"><summary>${fmtNum(run.discarded)}</summary>
      <ul>${reasons.map(([reason, n]) => `<li>${fmtNum(n)} ${esc(reason)}</li>`).join("")}</ul></details>`;
  }

  function renderRuns(runs) {
    if (!runs.length) {
      $("#dashRuns").innerHTML = '<div class="empty">Nenhuma execução registrada neste processo. Rode o pipeline para gerar métricas.</div>';
      return;
    }
    $("#dashRuns").innerHTML = `<table>
      <thead><tr><th>Quando</th><th>Coletadas</th><th>Novas</th><th>Duplicadas</th><th>Descartadas</th><th>Avisos</th><th>Erros</th><th>Tempo</th><th>Erros por fonte</th></tr></thead>
      <tbody>${runs.slice().reverse().map((r) => `
        <tr>
          <td class="mono">${esc(fmtDate(r.timestamp))}</td>
          <td>${fmtNum(r.collected)}</td>
          <td>${fmtNum(r.new)}</td>
          <td>${fmtNum(r.duplicates)}</td>
          <td>${discardCell(r)}</td>
          <td>${fmtNum(r.notifications_sent)}${r.waiting ? `<div class="small muted">${fmtNum(r.waiting)} na fila do LLM</div>` : ""}</td>
          <td>${fmtNum(r.errors)}</td>
          <td>${esc(r.elapsed_s ?? "—")}s</td>
          <td class="mono small">${esc(Object.entries(r.errors_by_source || {}).filter(([, v]) => v).map(([k, v]) => `${k}:${v}`).join(", ") || "—")}</td>
        </tr>`).join("")}</tbody>
    </table>`;
  }

  /* ---------- jobs ---------- */

  /* ações conforme o andamento: novas pedem uma decisão; as outras, o próximo passo */
  const NEXT = {
    new: [["saved", "Salvar"], ["applied", "Candidatei"], ["dismissed", "Descartar"]],
    saved: [["applied", "Candidatei"], ["dismissed", "Descartar"]],
    applied: [["interview", "Entrevista"], ["closed", "Encerrar"]],
    interview: [["closed", "Encerrar"]],
    closed: [],
    dismissed: [["new", "Restaurar"]],
  };
  const statusButtons = (job) => (NEXT[job.status] || []).map(([status, label]) =>
    `<button class="btn small ghost" data-action="job-status" data-id="${esc(job.id)}" data-status="${status}" type="button">${label}</button>`).join("");

  async function updateJob(id, changes, btn) {
    setBusy(btn, true, "salvando");
    try {
      const job = await api(`/jobs/${encodeURIComponent(id)}`, { method: "PATCH", body: changes });
      toast(STATUS_DONE[changes.status] || "Anotações salvas.");
      delete $("#view-applications").dataset.loaded;
      delete $("#view-jobs").dataset.loaded;
      delete $("#view-dashboard").dataset.loaded;
      navigate(state.view, { force: true });
      return job;
    } catch (e) {
      toast(e.message, "err");
      return null;
    } finally {
      setBusy(btn, false);
    }
  }

  const DAY = 86400000;
  const daysSince = (v) => v ? Math.floor((Date.now() - new Date(v).getTime()) / DAY) : null;
  const plural = (n, one, many) => `${fmtNum(n)} ${n === 1 ? one : many}`;

  function applicationCard(job, followupDays) {
    const when = job.applied_at ? `Candidatura em ${fmtDate(job.applied_at)}` : `Marcada em ${fmtDate(job.status_changed_at)}`;
    const idle = daysSince(job.status_changed_at);
    const stale = followupDays && ["applied", "interview"].includes(job.status) && idle >= followupDays;
    return `<article class="job">
      ${scoreTile(job.final_score, job.classification)}
      <div>
        <h3>${esc(job.title)}</h3>
        ${metaLine(job)}
        ${job.notes ? `<p class="job-notes">${esc(job.notes)}</p>` : ""}
        <div class="job-note muted">${esc(when)}${stale ? ` <span class="badge idle">sem novidade há ${plural(idle, "dia", "dias")}</span>` : ""}</div>
      </div>
      <div class="job-actions">
        ${statusButtons(job)}
        <button class="btn small ghost" data-action="job-detail" data-id="${esc(job.id)}" type="button">Detalhes</button>
        <a class="btn small" href="${esc(safeUrl(job.url))}" target="_blank" rel="noopener">Ver vaga</a>
      </div>
    </article>`;
  }

  /* ---------- números das candidaturas ---------- */

  const dayMonth = (iso) => iso.slice(8, 10) + "/" + iso.slice(5, 7);

  function weekChart(weeks) {
    const max = Math.max(...weeks.map((w) => w.applied));
    if (!max) return '<div class="empty">Quando você marcar Candidatei em uma vaga, as semanas aparecem aqui.</div>';
    const last = weeks.length - 1;
    const cols = weeks.map((w, i) => {
      const tip = `Semana de ${dayMonth(w.week)}: ${plural(w.applied, "candidatura", "candidaturas")}`;
      // nas pontas, a dica abre para dentro, sem sair da tela
      const edge = i < 3 ? " left" : i > last - 3 ? " right" : "";
      return `<div class="wk${edge}" tabindex="0" role="img" aria-label="${esc(tip)}" data-tip="${esc(tip)}">
        ${i === last && w.applied ? `<span class="wk-value">${fmtNum(w.applied)}</span>` : ""}
        <i style="height:${w.applied / max * 100}%"></i></div>`;
    }).join("");
    const labels = weeks.map((w, i) => `<span>${i % 2 === last % 2 ? dayMonth(w.week) : ""}</span>`).join("");
    return `<div class="week-chart">
        <div class="wk-max"><span>${fmtNum(max)}</span></div>
        <div class="wk-bars">${cols}</div>
        <div class="wk-labels" aria-hidden="true">${labels}</div>
      </div>
      <details class="raw"><summary>Ver em tabela</summary>
        <table><thead><tr><th>Semana de</th><th>Candidaturas</th></tr></thead>
        <tbody>${weeks.map((w) => `<tr><td>${dayMonth(w.week)}</td><td>${fmtNum(w.applied)}</td></tr>`).join("")}</tbody></table>
      </details>`;
  }

  function regionTable(regions) {
    const rows = [["collected", "Vagas coletadas"], ["recommended", "No seu perfil"], ["applied", "Candidaturas"], ["interviews", "Entrevistas"]];
    return `<table class="compare">
      <thead><tr><th></th><th>Brasil</th><th>Exterior</th></tr></thead>
      <tbody>${rows.map(([k, label]) => `<tr><td>${label}</td><td>${fmtNum(regions.brasil[k])}</td><td>${fmtNum(regions.exterior[k])}</td></tr>`).join("")}</tbody>
    </table>
    <p class="small muted">Exterior: vagas com local fora do Brasil, ou de fontes internacionais quando o local não é informado.</p>`;
  }

  function sourceTable(sources) {
    if (!sources.length) return '<div class="empty">Nenhuma vaga coletada ainda.</div>';
    return `<table>
      <thead><tr><th>Fonte</th><th>Coletadas</th><th>No seu perfil</th><th>Candidaturas</th><th>Entrevistas</th></tr></thead>
      <tbody>${sources.map((r) => {
        const share = r.collected ? r.recommended / r.collected * 100 : 0;
        return `<tr>
          <td>${esc(r.label)}<div class="small muted">${esc(r.group)}</div></td>
          <td>${fmtNum(r.collected)}</td>
          <td><div class="share"><span>${fmtNum(r.recommended)}</span><span class="share-track" title="${Math.round(share)}% das coletadas"><i style="width:${share}%"></i></span><span class="small muted">${Math.round(share)}%</span></div></td>
          <td>${fmtNum(r.applied)}</td>
          <td>${fmtNum(r.interviews)}</td>
        </tr>`;
      }).join("")}</tbody>
    </table>`;
  }

  function trackingSummary(s) {
    const st = s.by_status;
    const rate = s.applied_total ? Math.round(s.interviews_total / s.applied_total * 100) : null;
    return `<div class="kpi-grid">
        <div class="kpi"><div class="label">Candidaturas enviadas</div><div class="value">${fmtNum(s.applied_total)}</div><div class="hint">${plural(st.applied + st.interview, "em andamento", "em andamento")}</div></div>
        <div class="kpi"><div class="label">Entrevistas</div><div class="value">${fmtNum(s.interviews_total)}</div><div class="hint">${rate === null ? "nenhuma candidatura ainda" : `${rate}% das candidaturas`}</div></div>
        <div class="kpi"><div class="label">Sem novidade</div><div class="value">${fmtNum(s.stale)}</div><div class="hint">há ${plural(s.followup_days, "dia", "dias")} ou mais</div></div>
        <div class="kpi"><div class="label">Salvas</div><div class="value">${fmtNum(st.saved)}</div><div class="hint">esperando candidatura</div></div>
      </div>
      <div class="grid two-col mb">
        <div class="card">
          <div class="card-head"><h3>Candidaturas por semana</h3><span class="pill-count">últimas ${s.weeks.length} semanas</span></div>
          <div class="card-body">${weekChart(s.weeks)}</div>
        </div>
        <div class="card">
          <div class="card-head"><h3>Brasil e exterior</h3></div>
          <div class="card-body">${regionTable(s.regions)}</div>
        </div>
      </div>`;
  }

  async function loadApplications() {
    const root = $("#applicationsList");
    try {
      const [{ items }, stats] = await Promise.all([api("/jobs/applications"), api("/jobs/stats")]);
      const summary = trackingSummary(stats);
      const sources = `<details class="card mt"><summary class="card-head"><h3>Por fonte</h3><span class="pill-count">de onde vêm as vagas que você aproveita</span></summary>
        <div class="card-body table-wrap">${sourceTable(stats.sources)}</div></details>`;
      if (!items.length) {
        root.innerHTML = summary + '<div class="card"><div class="card-body"><div class="empty">Nenhuma vaga marcada ainda. Em Vagas, use Salvar, Candidatei ou Descartar.</div></div></div>' + sources;
        return;
      }
      const groups = [["interview", "Entrevistas"], ["applied", "Candidaturas enviadas"], ["saved", "Salvas para ver depois"], ["closed", "Encerradas"], ["dismissed", "Descartadas"]];
      root.innerHTML = summary + groups.map(([status, title]) => {
        const jobs = items.filter((j) => j.status === status);
        if (!jobs.length) return "";
        const list = jobs.map((j) => applicationCard(j, stats.followup_days)).join("");
        const count = `<span class="pill-count">${fmtNum(jobs.length)}</span>`;
        // o que já terminou fica recolhido
        return status === "closed" || status === "dismissed"
          ? `<details class="card mb"><summary class="card-head"><h3>${title}</h3>${count}</summary><div class="card-body flush">${list}</div></details>`
          : `<div class="card mb"><div class="card-head"><h3>${title}</h3>${count}</div><div class="card-body flush">${list}</div></div>`;
      }).join("") + sources;
    } catch (e) {
      root.innerHTML = `<div class="empty">Erro ao carregar candidaturas: ${esc(e.message)}</div>`;
    }
  }

  function jobCard(job) {
    const techs = Array.isArray(job.technologies) ? job.technologies.slice(0, 7) : [];
    const description = plain(job.description);
    return `<article class="job">
      ${scoreTile(job.final_score, job.classification)}
      <div>
        <h3>${esc(job.title || "Sem título")}</h3>
        ${metaLine(job)}
        ${description ? `<p class="job-desc">${esc(description.slice(0, 320))}</p>` : ""}
        ${techs.length ? `<div class="chips">${techs.map((t) => `<span class="chip">${esc(t)}</span>`).join("")}</div>` : ""}
        <div class="job-note muted">${job.status && job.status !== "new" ? `<b>${esc(STATUS[job.status])}</b>, ` : ""}Encontrada em ${esc(fmtDate(job.first_seen_at))}</div>
      </div>
      <div class="job-actions">
        ${statusButtons(job)}
        <button class="btn small ghost" data-action="job-detail" data-id="${esc(job.id)}" type="button">Detalhes</button>
        <a class="btn small" href="${esc(safeUrl(job.url))}" target="_blank" rel="noopener">Ver vaga</a>
      </div>
    </article>`;
  }

  async function loadJobs() {
    const { mode, threshold, limit, seniority, modality, match, status, q } = state.jobs;
    $("#jobsPage").textContent = "—";
    $("#jobsList").innerHTML = '<div class="loader"><span class="spinner"></span> carregando vagas</div>';
    try {
      let data;
      if (mode === "search") {
        if (q.trim().length < 2) {
          toast("Informe ao menos 2 caracteres para a busca textual.", "err");
          $("#jobsList").innerHTML = '<div class="empty">Digite um termo com 2 ou mais caracteres.</div>';
          return;
        }
        data = await api(`/jobs/search/text?q=${encodeURIComponent(q.trim())}`);
      } else if (mode === "recommended") {
        data = await api(`/jobs/recommended?limit=${encodeURIComponent(limit)}${threshold === "" ? "" : `&threshold=${encodeURIComponent(threshold)}`}`);
      } else {
        const params = new URLSearchParams({ limit: String(limit), offset: String(state.jobs.offset) });
        if (seniority) params.set("seniority", seniority);
        if (modality) params.set("modality", modality);
        if (match) params.set("match", match);
        if (status) params.set("status", status);
        data = await api(`/jobs?${params.toString()}`);
      }
      const items = Array.isArray(data) ? data : (data.items || []);
      state.jobsItems = items;
      state.jobs.total = data.total ?? items.length;
      $("#jobsCount").textContent = `${fmtNum(items.length)} resultado(s) de ${fmtNum(state.jobs.total)}`;
      $("#jobsPage").textContent = mode === "recommended" || mode === "search"
        ? "sem paginação"
        : `página ${Math.floor(state.jobs.offset / limit) + 1} de ${Math.max(1, Math.ceil(state.jobs.total / limit))}`;
      $("#jobsList").innerHTML = items.length
        ? items.map(jobCard).join("")
        : '<div class="empty">Nenhuma vaga encontrada com esses filtros.</div>';
      $("#jobsPrev").disabled = state.jobs.offset <= 0 || mode !== "all";
      $("#jobsNext").disabled = mode !== "all" || state.jobs.offset + limit >= state.jobs.total;
    } catch (e) {
      $("#jobsList").innerHTML = `<div class="empty">Erro ao carregar vagas: ${esc(e.message)}</div>`;
      toast(e.message, "err");
    }
  }

  async function openJobDetail(id) {
    openModal("Detalhes da vaga", '<div class="loader"><span class="spinner"></span> carregando</div>');
    try {
      const job = await api(`/jobs/${encodeURIComponent(id)}`);
      const techs = Array.isArray(job.technologies) ? job.technologies : [];
      openModal(`Vaga #${esc(job.id)}`, `
        <article class="job">
          ${scoreTile(job.final_score, job.classification)}
          <div><h3>${esc(job.title)}</h3>${metaLine(job)}
          ${techs.length ? `<div class="chips">${techs.map((t) => `<span class="chip">${esc(t)}</span>`).join("")}</div>` : ""}</div>
        </article>
        <div class="status-list">
          ${statusRow("Fonte", job.source_name || "—")}
          ${statusRow("Primeira coleta", fmtDate(job.first_seen_at))}
          ${statusRow("Última coleta", fmtDate(job.last_seen_at))}
        </div>
        <form id="jobTrackForm" class="stack mt">
          <div class="field"><label for="trackStatus">Andamento</label>
            <select id="trackStatus">${Object.entries(STATUS).map(([v, l]) => `<option value="${v}" ${v === job.status ? "selected" : ""}>${l}</option>`).join("")}</select></div>
          <div class="field"><label for="trackNotes">Anotações</label>
            <textarea id="trackNotes" rows="3" maxlength="5000" placeholder="Contato, próxima etapa, pretensão...">${esc(job.notes || "")}</textarea></div>
          <div class="row between"><span class="small muted">${job.applied_at ? `Candidatura em ${esc(fmtDate(job.applied_at))}` : ""}</span><button class="btn small primary" type="submit">Salvar andamento</button></div>
        </form>
        <div class="divider"></div>
        <p class="job-full">${esc(plain(job.description) || "Sem descrição.")}</p>
        ${detailsBlock("Resposta completa (JSON)", job)}
      `, `
        <button class="btn small" data-action="recompute-job" data-id="${esc(job.id)}" type="button">Recomputar score</button>
        <a class="btn small primary" href="${esc(safeUrl(job.url))}" target="_blank" rel="noopener">Ver vaga</a>
      `);
      $("#jobTrackForm").addEventListener("submit", async (e) => {
        e.preventDefault();
        const changes = { notes: $("#trackNotes").value };
        if ($("#trackStatus").value !== job.status) changes.status = $("#trackStatus").value;
        if (await updateJob(job.id, changes, e.submitter)) closeModal();
      });
    } catch (e) {
      openModal("Erro", `<div class="empty">${esc(e.message)}</div>`);
    }
  }

  /* ---------- sources ---------- */

  async function loadSources() {
    $("#sourcesList").innerHTML = '<div class="loader"><span class="spinner"></span> carregando fontes</div>';
    try {
      const data = await api("/sources");
      state.sources = data.sources || [];
      $("#sourcesCount").textContent = `${state.sources.filter((s) => s.enabled).length} de ${state.sources.length} ativas`;
      const groups = [...new Set(state.sources.map((s) => s.group))];
      $("#sourcesList").innerHTML = groups.map((g) => `
        <div class="source-group">${esc(g)}</div>
        ${state.sources.filter((s) => s.group === g).map((s) => `
        <div class="source-card">
          <input type="checkbox" class="source-check" value="${esc(s.name)}" aria-label="Selecionar ${esc(s.label)}" />
          <div class="grow">
            <h4>${esc(s.label)}</h4>
            ${s.custom || s.description !== s.label ? `<p>${esc(s.description.replace(s.label + ", ", ""))}</p>` : ""}
          </div>
          <label class="switch small"><input type="checkbox" data-source-enabled="${esc(s.name)}" ${s.enabled ? "checked" : ""} /> Automática</label>
          <div class="row">
            <button class="btn small ghost" data-action="preview-source" data-source="${esc(s.name)}" type="button">Prévia</button>
            <button class="btn small ghost" data-action="ingest-source" data-source="${esc(s.name)}" type="button">Coletar</button>
            ${s.custom ? `<button class="btn small danger" data-action="remove-source" data-source="${esc(s.name)}" data-label="${esc(s.label)}" type="button">Remover</button>` : ""}
          </div>
        </div>`).join("")}`).join("");

      const select = $("#previewSource");
      select.innerHTML = state.sources.map((s) => `<option value="${esc(s.name)}">${esc(s.label)}</option>`).join("");
    } catch (e) {
      $("#sourcesList").innerHTML = `<div class="empty">Erro ao carregar fontes: ${esc(e.message)}</div>`;
      toast(e.message, "err");
    }
    loadQueries();
  }

  async function loadQueries() {
    $("#queriesList").innerHTML = '<div class="loader"><span class="spinner"></span> carregando buscas</div>';
    try {
      const data = await api("/sources/queries");
      state.queries = data.queries || [];
      $("#queriesCount").textContent = `${fmtNum(data.total ?? state.queries.length)} buscas`;
      renderQueries();
    } catch (e) {
      $("#queriesList").innerHTML = `<div class="empty">Erro ao carregar queries: ${esc(e.message)}</div>`;
    }
  }

  function renderQueries() {
    const filter = ($("#queryFilter").value || "").toLowerCase().trim();
    const list = state.queries.filter((q) => !filter || String(q.query || "").toLowerCase().includes(filter) || String(q.family || "").toLowerCase().includes(filter));
    $("#queriesList").innerHTML = list.length ? list.map((q) => `
      <div class="query-item">
        <div class="f">${esc(q.family || "geral")}${q.enabled === false ? " (desativada)" : ""}</div>
        <div class="q">${esc(q.query || "")}</div>
      </div>`).join("") : '<div class="empty">Nenhuma query corresponde ao filtro.</div>';
  }

  const newSource = () => {
    const fields = Object.fromEntries($$("[data-src-field]").map((el) => [el.dataset.srcField, el.value.trim()]));
    return {
      name: $("#srcName").value.trim(),
      url: $("#srcUrl").value.trim(),
      fields: Object.values(fields).some(Boolean) ? fields : null,
    };
  };

  function toggleAddSource(open) {
    $("#addSourceCard").hidden = !open;
    $("#view-sources > .grid").classList.toggle("mt", open);
    if (open) { window.scrollTo(0, 0); $("#srcName").focus(); } else $("#addSourceOpen").focus();
  }

  async function submitSource(save) {
    const form = $("#addSourceForm");
    if (!form.reportValidity()) return;
    const btn = save ? $("#addSourceSave") : $("#addSourceTest");
    const result = $("#addSourceResult");
    setBusy(btn, true, "lendo a fonte");
    result.innerHTML = "";
    try {
      if (save) {
        const r = await api("/sources/custom", { method: "POST", body: newSource() });
        toast(`Fonte adicionada: ${r.kind}, ${fmtNum(r.collected)} vagas disponíveis.`);
        form.reset();
        toggleAddSource(false);
        loadSources();
      } else {
        const r = await api("/sources/custom/test", { method: "POST", body: newSource() });
        state.preview = r.preview;
        result.innerHTML = `<div class="source-result"><b>${esc(r.kind)}</b>, ${fmtNum(r.collected)} vagas encontradas${r.collected ? ". As primeiras:" : "."}</div>${previewList(r.preview)}`;
      }
    } catch (e) {
      result.innerHTML = `<div class="source-result err">${esc(e.message)}</div>`;
    } finally {
      setBusy(btn, false);
    }
  }

  async function setSourceEnabled(input) {
    const name = input.dataset.sourceEnabled;
    input.disabled = true;
    try {
      await api(`/sources/${encodeURIComponent(name)}`, { method: "PATCH", body: { enabled: input.checked } });
      state.sources.find((s) => s.name === name).enabled = input.checked;
      $("#sourcesCount").textContent = `${state.sources.filter((s) => s.enabled).length} de ${state.sources.length} ativas`;
      if (!settings.hasDraft()) delete $("#view-settings").dataset.loaded;
    } catch (e) {
      input.checked = !input.checked;
      toast(e.message, "err");
    } finally {
      input.disabled = false;
    }
  }

  async function removeSource(name, label) {
    if (!window.confirm(`Remover a fonte “${label}”? As vagas já coletadas continuam salvas.`)) return;
    try {
      await api(`/sources/custom/${encodeURIComponent(name)}`, { method: "DELETE" });
      toast("Fonte removida.");
      loadSources();
    } catch (e) { toast(e.message, "err"); }
  }

  const previewList = (items) => items.map((it, idx) => `
    <article class="job">
      ${scoreTile(it.score, it.classification)}
      <div>
        <h3>${esc(it.title || "Sem título")}</h3>
        ${metaLine(it)}
        ${it.relevant === false ? `<div class="job-note"><b>Seria descartada:</b> ${esc(it.discard_reason)}</div>` : ""}
        <div class="job-note"><button class="link-btn" data-action="preview-json" data-index="${idx}" type="button">Ver pontuação</button> &nbsp; <a href="${esc(safeUrl(it.url))}" target="_blank" rel="noopener">Ver vaga</a></div>
      </div>
    </article>`).join("");

  async function previewSource(name, btn) {
    if (!name) return;
    setBusy(btn, true, "lendo");
    $("#previewResult").innerHTML = '<div class="loader"><span class="spinner"></span> lendo a fonte</div>';
    try {
      const data = await api(`/sources/preview/${encodeURIComponent(name)}`);
      state.preview = data.preview || [];
      const label = state.sources.find((s) => s.name === name)?.label || name;
      $("#previewResult").innerHTML = state.preview.length
        ? `<div><b>${esc(label)}</b>: ${fmtNum(data.collected)} vagas lidas, mostrando ${state.preview.length}</div>${previewList(state.preview)}`
        : '<div class="empty">A fonte não retornou vagas no momento.</div>';
    } catch (e) {
      $("#previewResult").innerHTML = `<div class="empty">Erro na prévia: ${esc(e.message)}</div>`;
      toast(e.message, "err");
    } finally {
      setBusy(btn, false);
    }
  }

  /* ---------- notifications ---------- */

  async function loadNotifications() {
    const results = await Promise.allSettled([
      api("/notifications/providers"),
      api("/notifications/digest"),
      api(`/notifications?limit=${state.notif.limit}&offset=${state.notif.offset}`),
    ]);
    const providers = results[0].status === "fulfilled" ? results[0].value : null;
    const digest = results[1].status === "fulfilled" ? results[1].value : null;
    const history = results[2].status === "fulfilled" ? results[2].value : null;

    $("#notifProviders").innerHTML = providers ? `
      ${statusRow("Telegram", providers.telegram?.enabled ? "habilitado" : "desabilitado", providers.telegram?.enabled ? "ok" : "warn")}
      ${statusRow("Email", providers.email?.enabled ? "habilitado" : "desabilitado", providers.email?.enabled ? "ok" : "warn")}
      ${statusRow("Modo sem provider", "cria registro pendente", "warn")}
    ` : '<div class="empty">Não foi possível consultar os providers.</div>';

    if (digest) {
      $("#notifDigest").innerHTML = `
        <div class="kpi-grid compact">
          <div class="kpi"><div class="label">Total</div><div class="value">${fmtNum(digest.total)}</div></div>
          <div class="kpi"><div class="label">Altamente relevantes</div><div class="value">${fmtNum(digest.highly_relevant)}</div></div>
          <div class="kpi"><div class="label">Relevantes</div><div class="value">${fmtNum(digest.relevant)}</div></div>
          <div class="kpi"><div class="label">Descartadas</div><div class="value">${fmtNum(digest.discarded)}</div></div>
        </div>
        ${digest.top?.length ? digest.top.map((j) => `
          <article class="job compact">${scoreTile(j.score, j.classification)}<div><h3>${esc(j.title)}</h3>${metaLine(j)}</div></article>`).join("") : '<div class="empty">Nenhuma vaga esperando o próximo resumo.</div>'}
        ${detailsBlock("Digest completo (JSON)", digest)}`;
    } else {
      $("#notifDigest").innerHTML = '<div class="empty">Não foi possível carregar o digest.</div>';
    }

    if (history) {
      state.notif.items = history.items || [];
      state.notif.total = history.total ?? state.notif.items.length;
      $("#notifPage").textContent = `${fmtNum(state.notif.total)} no total`;
      $("#notifPrev").disabled = state.notif.offset <= 0;
      $("#notifNext").disabled = state.notif.offset + state.notif.limit >= state.notif.total;
      $("#notifHistory").innerHTML = state.notif.items.length ? `<table>
        <thead><tr><th>ID</th><th>Vaga</th><th>Provider</th><th>Status</th><th>Criada</th><th>Enviada</th><th></th></tr></thead>
        <tbody>${state.notif.items.map((n, idx) => `
          <tr>
            <td class="mono">#${esc(n.id)}</td>
            <td class="mono">#${esc(n.job_id)}</td>
            <td>${esc(n.provider)}</td>
            <td><span class="badge ${badgeClass(n.status)}">${esc(n.status)}</span></td>
            <td class="mono small">${esc(fmtDate(n.created_at))}</td>
            <td class="mono small">${esc(fmtDate(n.sent_at))}</td>
            <td><button class="btn small ghost" data-action="notification-json" data-index="${idx}" type="button">Payload</button></td>
          </tr>`).join("")}</tbody>
      </table>` : '<div class="empty">Nenhuma notificação registrada.</div>';
    } else {
      $("#notifHistory").innerHTML = '<div class="empty">Não foi possível carregar o histórico.</div>';
    }
  }

  async function sendNotificationTest() {
    const btn = $("#notifTestBtn");
    const raw = $("#notifPayload").value.trim();
    let payload = null;
    if (raw) {
      try { payload = JSON.parse(raw); } catch { toast("Payload JSON inválido.", "err"); return; }
    }
    setBusy(btn, true, "enviando");
    try {
      const data = await api("/notifications/test", { method: "POST", body: payload });
      showJsonModal("Resultado do envio de teste", data);
      toast(data.enabled ? "Teste enviado." : "Nenhum provider habilitado; payload de exemplo retornado.", data.enabled ? "ok" : "err");
      loadNotifications();
    } catch (e) {
      toast(e.message, "err");
      showJsonModal("Erro no envio de teste", { error: e.message });
    } finally {
      setBusy(btn, false);
    }
  }

  /* ---------- LLM ---------- */

  async function loadLlm() {
    $("#llmStatus").innerHTML = '<div class="loader"><span class="spinner"></span> carregando status</div>';
    try {
      const s = await api("/scoring/llm/status");
      $("#llmStatus").innerHTML = [
        statusRow("Habilitado", s.llm_enabled ? "sim" : "não", s.llm_enabled ? "ok" : "warn"),
        statusRow("Provider configurado", s.llm_provider || "—", s.llm_provider === "disabled" ? "warn" : "ok"),
        statusRow("Classe do provider", s.provider_class || "—", s.is_enabled ? "ok" : "warn"),
        statusRow("Provider ativo", s.is_enabled ? "sim" : "não", s.is_enabled ? "ok" : "warn"),
        statusRow("Modelo Ollama", s.ollama_model || "—", "ok"),
        statusRow("Ollama base URL", s.ollama_base_url || "—", "ok"),
        statusRow("API key Ollama", s.has_ollama_api_key ? "configurada" : "não configurada", s.has_ollama_api_key ? "ok" : "warn"),
        statusRow("Modelo OpenAI", s.openai_model || "—", "ok"),
        statusRow("API key OpenAI", s.has_openai_key ? "configurada" : "não configurada", s.has_openai_key ? "ok" : "warn"),
      ].join("") + `<div class="divider"></div><p class="small muted">${esc(s.note || "")}</p>`;
    } catch (e) {
      $("#llmStatus").innerHTML = `<div class="empty">Erro: ${esc(e.message)}</div>`;
    }
  }

  async function classifyLlm() {
    const btn = $("#llmClassifyBtn");
    const payload = {
      title: $("#llmTitle").value.trim(),
      company: $("#llmCompany").value.trim(),
      url: $("#llmUrl").value.trim(),
      location: $("#llmLocation").value.trim(),
      modality: $("#llmModality").value.trim(),
      seniority: $("#llmSeniority").value.trim(),
      technologies: $("#llmTechs").value.split(",").map((s) => s.trim()).filter(Boolean),
      description: $("#llmDescription").value.trim(),
    };
    if (!payload.title) { toast("Informe ao menos o título da vaga.", "err"); return; }
    setBusy(btn, true, "classificando");
    $("#llmResult").innerHTML = "";
    try {
      const data = await api("/scoring/llm/classify", { method: "POST", body: payload });
      $("#llmResult").innerHTML = `<div class="row"><span class="badge ${badgeClass(data.recommendation)}">${esc(data.recommendation || "resultado")}</span><span class="badge">score ${esc(data.relevance_score ?? "—")}</span></div>${jsonBlock(data)}`;
      toast("Classificação concluída.");
    } catch (e) {
      $("#llmResult").innerHTML = `<div class="empty">Erro na classificação: ${esc(e.message)}</div>`;
      toast(e.message, "err");
    } finally {
      setBusy(btn, false);
    }
  }

  async function recomputeJob(id, btn) {
    if (!id) { toast("Informe o ID da vaga.", "err"); return; }
    setBusy(btn, true, "recomputando");
    try {
      const data = await api(`/scoring/recompute/${encodeURIComponent(id)}`, { method: "POST" });
      showJsonModal(`Score recomputado — vaga #${id}`, data);
      toast(`Vaga #${id}: score ${data.final_score ?? "—"}.`);
    } catch (e) {
      toast(e.message, "err");
      showJsonModal("Erro ao recomputar", { error: e.message });
    } finally {
      setBusy(btn, false);
    }
  }

  /* ---------- worker ---------- */

  async function loadWorker() {
    $("#workerStatus").innerHTML = '<div class="loader"><span class="spinner"></span> carregando status</div>';
    try {
      const s = await api("/worker/status");
      $("#workerStatus").innerHTML = [
        statusRow("Scheduler", s.scheduler_enabled ? "ativo" : "desativado", s.scheduler_enabled ? "ok" : "warn"),
        statusRow("Intervalo", `${s.interval_minutes} min`, "ok"),
        statusRow("Digest", s.digest_enabled ? `${s.digest_time}` : "desativado", s.digest_enabled ? "ok" : "warn"),
        statusRow("Coleta ao iniciar", s.collect_on_start ? "sim" : "não", s.collect_on_start ? "ok" : "warn"),
        statusRow("Próxima coleta", fmtDate(s.process?.next_pipeline), "ok"),
        statusRow("Próximo digest", fmtDate(s.process?.next_digest), "ok"),
        statusRow("Lembretes", s.followup_enabled ? `após ${s.followup_days} dias sem novidade` : "desativados", s.followup_enabled ? "ok" : "warn"),
        statusRow("Próximo lembrete", fmtDate(s.process?.next_followup), "ok"),
        statusRow("Próximo resumo semanal", s.weekly_summary_enabled ? fmtDate(s.process?.next_weekly) : "desativado", s.weekly_summary_enabled ? "ok" : "warn"),
      ].join("") + (s.process && !s.process.leader
        ? '<div class="divider"></div><p class="small muted">A agenda está a cargo de outro processo (worker).</p>' : "");
    } catch (e) {
      $("#workerStatus").innerHTML = `<div class="empty">Erro: ${esc(e.message)}</div>`;
    }
  }

  async function runAction(action, btn) {
    const labels = {
      "run-pipeline": ["POST /worker/run", "rodando pipeline"],
      "ingest-all": ["POST /sources/ingest", "coletando fontes"],
      "run-digest": ["POST /worker/digest", "executando digest"],
      "recompute-all": ["POST /scoring/recompute-all", "recomputando scores"],
      "run-followup": ["POST /worker/followup", "enviando lembrete"],
      "run-weekly": ["POST /worker/weekly", "enviando resumo semanal"],
    };
    const [endpoint, busyLabel] = labels[action] || ["ação", "processando"];
    setBusy(btn, true, busyLabel);
    $("#workerOutput").innerHTML = `<div class="loader"><span class="spinner"></span> ${esc(busyLabel)} — ${esc(endpoint)}</div>`;
    try {
      let data;
      if (action === "run-pipeline") data = await api("/worker/run", { method: "POST" });
      if (action === "ingest-all") data = await api("/sources/ingest", { method: "POST" });
      if (action === "run-digest") data = await api("/worker/digest", { method: "POST" });
      if (action === "recompute-all") data = await api("/scoring/recompute-all", { method: "POST" });
      if (action === "run-followup") data = await api("/worker/followup", { method: "POST" });
      if (action === "run-weekly") data = await api("/worker/weekly", { method: "POST" });
      $("#workerOutput").innerHTML = `${detailsBlock(endpoint + " — resposta", data)}`;
      const sentTo = Object.entries(data?.sent || {}).filter(([, ok]) => ok).map(([name]) => name);
      const done = {
        "run-pipeline": "Coleta concluída. A análise do LLM e os avisos continuam em segundo plano.",
        "ingest-all": "Coleta concluída. A análise do LLM e os avisos continuam em segundo plano.",
        "run-followup": data?.jobs === 0 ? "Nenhuma candidatura parada: nada foi enviado."
          : sentTo.length ? `Lembrete enviado por ${sentTo.join(" e ")}.` : "Lembrete não enviado: confira o Telegram ou o email.",
        "run-weekly": sentTo.length ? `Resumo semanal enviado por ${sentTo.join(" e ")}.` : "Resumo não enviado: confira o Telegram ou o email.",
      };
      const wanted = action === "run-weekly" || (action === "run-followup" && data?.jobs !== 0);
      toast(done[action] || `${endpoint} concluído.`, wanted && !sentTo.length ? "err" : "ok");
      if (state.view === "dashboard") loadDashboard();
      if (state.view === "worker") loadWorker();
    } catch (e) {
      $("#workerOutput").innerHTML = `<div class="empty">Erro em ${esc(endpoint)}: ${esc(e.message)}</div>`;
      toast(e.message, "err");
    } finally {
      setBusy(btn, false);
    }
  }

  async function ingestSource(name, btn) {
    setBusy(btn, true, "coletando");
    try {
      const data = await api(`/sources/ingest/${encodeURIComponent(name)}`, { method: "POST" });
      toast(`${fmtNum(data.collected)} vagas lidas: ${fmtNum(data.new)} novas, ${fmtNum(data.duplicates)} repetidas, ${fmtNum(data.discarded)} fora do perfil.`);
      loadDashboard();
    } catch (e) {
      toast(e.message, "err");
      showJsonModal("Erro na ingestão", { error: e.message });
    } finally {
      setBusy(btn, false);
    }
  }

  async function ingestSelected(btn) {
    const names = $$(".source-check:checked").map((el) => el.value);
    if (!names.length) { toast("Selecione ao menos uma fonte.", "err"); return; }
    setBusy(btn, true, "coletando");
    try {
      const data = await api("/sources/ingest", { method: "POST", body: names });
      showJsonModal("Resultado da coleta", data);
      toast("Ingestão concluída.");
      loadDashboard();
    } catch (e) {
      toast(e.message, "err");
      showJsonModal("Erro na ingestão", { error: e.message });
    } finally {
      setBusy(btn, false);
    }
  }

  /* ---------- system ---------- */

  async function loadSystem() {
    const results = await Promise.allSettled([
      api("/health"), api("/health/db"), api("/"), api("/health/detailed"), api("/observability"), api("/metrics", { text: true }),
    ]);
    const [health, db, root, detailed, obs, metrics] = results.map((r) => r.status === "fulfilled" ? r.value : null);

    $("#sysHealth").innerHTML = health
      ? `${statusRow("Status", health.status, health.status === "ok" ? "ok" : "err")}${statusRow("Versão", health.version, "ok")}${statusRow("Ambiente", health.env, "ok")}`
      : '<div class="empty">Health indisponível.</div>';

    $("#sysDb").innerHTML = db
      ? `${statusRow("Status", db.status, db.status === "ok" ? "ok" : "err")}${statusRow("Banco", db.db, db.status === "ok" ? "ok" : "err")}`
      : '<div class="empty">Banco indisponível.</div>';

    $("#sysRoot").innerHTML = root
      ? `<div class="status-list">${Object.entries(root).map(([k, v]) => statusRow(k, String(v), "ok")).join("")}</div>`
      : '<div class="empty">Root indisponível.</div>';

    $("#sysDetailed").innerHTML = detailed ? jsonBlock(detailed) : '<div class="empty">Health detalhado indisponível.</div>';
    $("#sysObservability").innerHTML = obs ? jsonBlock(obs) : '<div class="empty">Observabilidade indisponível.</div>';
    $("#sysMetrics").textContent = metrics || "Métricas indisponíveis.";
  }

  /* ---------- events ---------- */

  document.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-action]");
    if (!btn) return;
    const action = btn.dataset.action;
    if (["run-pipeline", "ingest-all", "run-digest", "recompute-all", "run-followup", "run-weekly"].includes(action)) {
      runAction(action, btn);
    } else if (action === "ingest-selected") {
      ingestSelected(btn);
    } else if (action === "ingest-source") {
      ingestSource(btn.dataset.source, btn);
    } else if (action === "preview-source") {
      const name = btn.dataset.source;
      const select = $("#previewSource");
      if (select) select.value = name;
      previewSource(name, btn);
    } else if (action === "remove-source") {
      removeSource(btn.dataset.source, btn.dataset.label);
    } else if (action === "job-detail") {
      openJobDetail(btn.dataset.id);
    } else if (action === "job-status") {
      updateJob(btn.dataset.id, { status: btn.dataset.status }, btn);
    } else if (action === "recompute-job") {
      recomputeJob(btn.dataset.id, btn);
    } else if (action === "go-jobs") {
      location.hash = "#jobs";
    } else if (action === "preview-json") {
      const idx = Number(btn.dataset.index);
      showJsonModal("Composição da nota", state.preview[idx] || {});
    } else if (action === "notification-json") {
      const idx = Number(btn.dataset.index);
      showJsonModal("Payload da notificação", state.notif.items[idx] || {});
    }
  });

  $("#refreshBtn").addEventListener("click", () => {
    if (state.view === "settings" && !settings.confirmDiscard()) return;
    const target = $("#view-" + state.view);
    if (target) delete target.dataset.loaded;
    navigate(state.view, { force: true });
    toast("Dados atualizados.");
  });

  $("#modalClose").addEventListener("click", closeModal);
  $("#modalBackdrop").addEventListener("click", (e) => { if (e.target === $("#modalBackdrop")) closeModal(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeModal(); });

  window.addEventListener("hashchange", () => navigate(location.hash.replace("#", "") || "dashboard"));

  // jobs filters
  $("#jobsApply").addEventListener("click", () => {
    state.jobs.mode = $("#jobsMode").value;
    state.jobs.q = $("#jobsQ").value;
    state.jobs.seniority = $("#jobsSeniority").value;
    state.jobs.modality = $("#jobsModality").value;
    state.jobs.match = $("#jobsMatch").value;
    state.jobs.status = $("#jobsStatus").value;
    // estes filtros só existem na listagem completa
    if (state.jobs.mode === "recommended" && (state.jobs.seniority || state.jobs.modality || state.jobs.match || state.jobs.status)) {
      state.jobs.mode = $("#jobsMode").value = "all";
    }
    state.jobs.threshold = $("#jobsThreshold").value;
    state.jobs.limit = Number($("#jobsLimit").value || 20);
    state.jobs.offset = 0;
    loadJobs();
  });
  $("#jobsClear").addEventListener("click", () => {
    $("#jobsMode").value = "recommended";
    $("#jobsQ").value = "";
    $("#jobsSeniority").value = "";
    $("#jobsModality").value = "";
    $("#jobsMatch").value = "";
    $("#jobsStatus").value = "";
    $("#jobsThreshold").value = "";
    $("#jobsLimit").value = 20;
    state.jobs = { mode: "recommended", offset: 0, limit: 20, total: 0, q: "", seniority: "", modality: "", match: "", status: "", threshold: "" };
    loadJobs();
  });
  $("#jobsQ").addEventListener("keydown", (e) => { if (e.key === "Enter") $("#jobsApply").click(); });
  $("#jobsPrev").addEventListener("click", () => { state.jobs.offset = Math.max(0, state.jobs.offset - state.jobs.limit); loadJobs(); });
  $("#jobsNext").addEventListener("click", () => { state.jobs.offset += state.jobs.limit; loadJobs(); });
  $("#jobsMode").addEventListener("change", () => { $("#jobsApply").click(); });

  // sources
  $("#addSourceOpen").addEventListener("click", () => toggleAddSource(true));
  $("#addSourceClose").addEventListener("click", () => toggleAddSource(false));
  $("#addSourceTest").addEventListener("click", () => submitSource(false));
  $("#addSourceForm").addEventListener("submit", (e) => { e.preventDefault(); submitSource(true); });
  $("#sourcesList").addEventListener("change", (e) => { if (e.target.dataset.sourceEnabled) setSourceEnabled(e.target); });
  $("#previewBtn").addEventListener("click", () => previewSource($("#previewSource").value, $("#previewBtn")));
  $("#queryFilter").addEventListener("input", renderQueries);

  // notifications
  $("#notifTestBtn").addEventListener("click", sendNotificationTest);
  $("#notifPrev").addEventListener("click", () => { state.notif.offset = Math.max(0, state.notif.offset - state.notif.limit); loadNotifications(); });
  $("#notifNext").addEventListener("click", () => { state.notif.offset += state.notif.limit; loadNotifications(); });

  // llm
  $("#llmClassifyBtn").addEventListener("click", classifyLlm);
  $("#recomputeBtn").addEventListener("click", () => recomputeJob($("#recomputeId").value, $("#recomputeBtn")));

  /* ---------- boot ---------- */

  refreshHealth();
  navigate(location.hash.replace("#", "") || "dashboard", { force: true });
  setInterval(() => {
    if (state.view === "dashboard") loadDashboard();
    else refreshHealth();
  }, 60000);
})();

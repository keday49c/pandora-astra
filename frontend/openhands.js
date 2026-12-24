"use strict";
/* OpenHands (Frente C) — painel separado de programação da Pandora Astra.
   Sessões + chat próprios por cima do motor Builder existente:
   descrever → arquivos → árvore/editor → preview isolado →
   checkpoint/edição por prompt → ZIP → executável (.exe/.apk).
   Reusa api/esc/toast/navigate/fmtBytes/fmtDate do app.js. */

const ohState = {
  overview: null, detail: null, sessionId: null,
  fileId: null, pollingJobId: null, projects: [],
};
const OH_KINDS = [
  ["code", "Programa / sistema"], ["site", "Site"],
  ["game", "Jogo 2D"], ["game3d", "Jogo 3D"], ["document", "Documento"],
];
const OH_PLATFORMS = [
  ["windows", "Windows (.exe)"], ["android", "Android (.apk)"],
  ["macos", "macOS (.app)"],
];

function ohGb(bytes) {
  return bytes ? (bytes / 1024 ** 3).toFixed(1) + " GB" : "—";
}
function ohMachineChips(machine) {
  if (!machine) return "";
  const gpu = machine.gpu
    ? `${esc(machine.gpu.name)} · ${Math.round(machine.gpu.vram_total_mb / 1024)} GB VRAM · ${machine.gpu.util_percent}%`
    : "GPU não detectada neste ambiente";
  return `
    <span class="oh-chip" title="Processadores lógicos da VM">CPU ${machine.cpu_logical} núcleos</span>
    <span class="oh-chip" title="Memória livre / total da VM">RAM ${ohGb(machine.ram_free_bytes)} livres de ${ohGb(machine.ram_total_bytes)}</span>
    <span class="oh-chip" title="GPU da VM (imagem/vídeo; builds rodam na CPU)">${gpu}</span>
    <span class="oh-chip" title="Fila adaptativa do governor, sem trava global">Fila ${esc(machine.pressure)} · até ${machine.concurrency_limits?.documents ?? "—"} gerações</span>`;
}
function ohQuotaChip(quota) {
  if (!quota) return "";
  return `<span class="oh-chip oh-chip-quota" title="${esc(quota.note || "")}">
    Cota hoje: ${quota.used_today}/${quota.daily_limit} gerações (${esc(quota.plan_id)})</span>`;
}
function ohTreeHtml(nodes, depth = 0) {
  if (!nodes?.length) return "";
  return `<ul class="oh-tree" style="--oh-depth:${depth}">` + nodes.map((n) =>
    n.type === "folder"
      ? `<li><span class="oh-folder">▸ ${esc(n.name)}/</span>${ohTreeHtml(n.children, depth + 1)}</li>`
      : `<li><button type="button" class="oh-file ${n.id === ohState.fileId ? "active" : ""}"
            data-oh-file="${n.id}" title="Abrir ${esc(n.path)} no editor">
            <span class="oh-file-name">${esc(n.name)}</span>
            <span class="muted small">${fmtBytes(n.size_bytes)}</span></button></li>`
  ).join("") + "</ul>";
}

window.renderOpenHands = async function renderOpenHands() {
  const [overview, projectsData] = await Promise.all([
    api(`${API}/openhands/overview`),
    api(`${API}/projects`).catch(() => ({ projects: [] })),
  ]);
  ohState.overview = overview;
  ohState.projects = projectsData.projects || [];
  if (!ohState.sessionId && overview.sessions.length) {
    ohState.sessionId = overview.sessions[0].id;
  }
  ohState.detail = ohState.sessionId
    ? await api(`${API}/openhands/sessions/${ohState.sessionId}`)
        .catch(() => null)
    : null;
  if (!ohState.detail) ohState.sessionId = null;
  ohPaint();
  const running = ohState.detail?.jobs?.find(
    (j) => ["queued", "running"].includes(j.status));
  if (running) ohPollJob(running);
};

function ohPaint() {
  const ov = ohState.overview;
  const detail = ohState.detail;
  const session = detail?.session;
  $("#content").innerHTML = `
  <section class="oh-shell" aria-label="OpenHands">
    <header class="oh-hero">
      <div class="oh-hero-text">
        <span class="oh-badge">⬢ OPENHANDS · PANDORA ASTRA</span>
        <h1>Programação com sessões próprias</h1>
        <p>Descreva no chat da sessão, gere os arquivos, edite na árvore,
           veja o preview isolado, baixe o ZIP e gere o executável
           (.exe/.apk). Cada edição por prompt cria um checkpoint antes.</p>
        <ol class="oh-steps">
          <li>Descrever</li><li>Arquivos</li><li>Editor</li>
          <li>Preview</li><li>ZIP</li><li>Executável</li>
        </ol>
      </div>
      <div class="oh-hero-meta">
        ${ohQuotaChip(detail?.quota || ov.quota)}
        ${ohMachineChips(detail?.machine || ov.machine)}
        <span class="oh-chip">${(detail?.ai_configured ?? ov.ai_configured)
          ? "IA Pandora Astra ativa" : "IA não configurada: modelo estruturado rotulado"}</span>
      </div>
    </header>

    <div class="oh-layout">
      <aside class="oh-panel oh-sessions" aria-label="Sessões OpenHands">
        <h2>Sessões</h2>
        <form id="oh-new-session" class="oh-new">
          <label class="field">Nova sessão
            <input id="oh-new-title" maxlength="120"
              placeholder="Ex.: Sistema da minha loja"></label>
          <label class="field">Tipo
            <select id="oh-new-kind">
              ${OH_KINDS.map(([id, label]) =>
                `<option value="${id}">${label}</option>`).join("")}
            </select></label>
          <label class="field">Ou continuar um projeto existente
            <select id="oh-new-project">
              <option value="">— gerar projeto novo —</option>
              ${ohState.projects.map((p) =>
                `<option value="${p.id}">${esc(p.name)}</option>`).join("")}
            </select></label>
          <button class="btn btn-primary btn-block" type="submit">
            + Nova sessão OpenHands</button>
        </form>
        <div class="oh-session-list">
          ${ov.sessions.length ? ov.sessions.map((s) => `
            <button type="button" class="oh-session ${s.id === ohState.sessionId ? "active" : ""}"
              data-oh-session="${s.id}">
              <strong>${esc(s.title)}</strong>
              <span class="muted small">${esc(s.kind_label)} ·
                ${s.project ? esc(s.project.name) + " · " : "sem projeto · "}
                ${s.file_count} arquivo(s) · ${esc(s.status)}</span>
              <span class="muted small">${fmtDate(s.updated_at)}</span>
            </button>`).join("")
            : `<p class="muted small">Nenhuma sessão ainda. Crie a primeira
                 ao lado e descreva o que quer construir.</p>`}
        </div>
      </aside>

      <section class="oh-panel oh-chat" aria-label="Chat da sessão OpenHands">
        ${session ? `
        <div class="oh-chat-head">
          <div>
            <h2>${esc(session.title)}</h2>
            <p class="muted small">${esc(session.kind_label)}
              ${session.project ? "· projeto " + esc(session.project.name) : "· projeto nasce na primeira geração"}
              · <span class="badge ${esc(session.status)}">${esc(session.status)}</span></p>
          </div>
          <span class="spacer" style="flex:1"></span>
          ${session.project_id ? `
            <a class="btn btn-sm" href="${esc(session.download_url)}">Baixar ZIP</a>
            <button class="btn btn-sm" id="oh-open-project" type="button">Editor completo</button>` : ""}
          <button class="btn btn-danger btn-sm" id="oh-delete-session" type="button"
            title="Apaga a sessão e o chat; o projeto e os arquivos ficam">Excluir sessão</button>
        </div>
        <div class="oh-messages" id="oh-messages">
          ${detail.messages.length ? detail.messages.map((m) => `
            <div class="msg ${esc(m.role)}">
              <div class="msg-role">${m.role === "user" ? "Você" : "OpenHands · Pandora Astra"}</div>
              <div class="msg-body">${esc(m.content).replace(/\n/g, "<br>")}</div>
            </div>`).join("")
            : `<div class="empty" style="border:none">Descreva o que você quer
                 construir. Ex.: “Um sistema de agendamento para barbearia
                 com horários, preços e botão de WhatsApp.”</div>`}
        </div>
        <div id="oh-progress" hidden>
          <p class="muted small" data-oh-stage></p>
          <div class="job-progress" role="progressbar" aria-valuemin="0"
               aria-valuemax="100" aria-valuenow="0">
            <div class="job-progress-bar" style="width:0%"></div></div>
        </div>
        <form id="oh-composer" class="oh-composer">
          <textarea id="oh-input" rows="3" maxlength="4000"
            placeholder="${session.project_id
              ? "Descreva a alteração (checkpoint automático antes)…"
              : "Descreva o que quer criar…"}"></textarea>
          <div class="composer-bar">
            ${session.project_id
              ? `<span class="muted small">Edição por prompt no projeto da sessão</span>`
              : `<label class="muted small">Tipo
                   <select id="oh-kind" class="mode-select">
                     ${OH_KINDS.map(([id, label]) =>
                       `<option value="${id}"${id === session.kind ? " selected" : ""}>${label}</option>`).join("")}
                   </select></label>`}
            <span class="spacer"></span>
            <button class="btn btn-primary" id="oh-send" type="submit">
              ${session.project_id ? "Aplicar alteração" : "Gerar projeto"}</button>
          </div>
        </form>`
        : `<div class="empty" style="border:none">
             <h2>Comece uma sessão OpenHands</h2>
             <p>Crie a sessão ao lado (ou continue um projeto existente) e
                descreva o que quer construir no chat próprio dela.</p>
           </div>`}
      </section>

      <aside class="oh-side" aria-label="Arquivos, preview, terminal e executável">
        ${session ? `
        <section class="oh-panel">
          <h3>Arquivos do projeto</h3>
          ${detail.files.files.length
            ? ohTreeHtml(detail.files.tree)
            : `<p class="muted small">Nenhum arquivo ainda: gere o projeto no chat.</p>`}
          <div id="oh-editor"></div>
        </section>
        <section class="oh-panel">
          <h3>Preview isolado</h3>
          ${session.project_id ? `
            <div class="row-actions">
              <button class="btn btn-sm" id="oh-preview-refresh" type="button">Atualizar preview</button>
              <a class="btn btn-sm" href="${esc(session.preview_url)}" target="_blank" rel="noopener">Abrir em nova aba</a>
            </div>
            <iframe id="oh-preview" class="oh-preview" title="Preview isolado do projeto"
              sandbox="allow-scripts" src="${esc(session.preview_url)}"></iframe>
            <p class="muted small">Roda isolado (origem opaca): o código gerado
               não acessa sua conta nem a API.</p>`
            : `<p class="muted small">O preview aparece depois da primeira geração.</p>`}
        </section>
        <section class="oh-panel" id="oh-executable">
          <h3>Executável (.exe / .apk)</h3>
          ${session.project_id ? ohExecutableHtml(detail) :
            `<p class="muted small">Gere o projeto primeiro; depois escolha
               Windows (.exe) ou Android (.apk) aqui.</p>`}
        </section>
        <section class="oh-panel">
          <h3>Checkpoints</h3>
          <div id="oh-checkpoints">${ohCheckpointsHtml(detail)}</div>
          ${session.project_id ? `
            <button class="btn btn-sm" id="oh-new-checkpoint" type="button">
              Criar checkpoint agora</button>` : ""}
        </section>
        <section class="oh-panel oh-terminal-panel">
          <h3>Terminal seguro + logs</h3>
          <pre class="oh-terminal" id="oh-logs">${esc(detail.events.map(
            (e) => `[${fmtDate(e.created_at)}] ${e.message}`).join("\n")
            || "Sem eventos ainda.")}</pre>
          <form id="oh-terminal-form" class="oh-terminal-form">
            <span aria-hidden="true">$</span>
            <input id="oh-terminal-input" maxlength="200" autocomplete="off"
              placeholder="help · ls · status · cota · checkpoints"
              aria-label="Comando do terminal seguro (somente leitura)">
            <button class="btn btn-sm" type="submit">Executar</button>
          </form>
          <p class="muted small">Somente leitura, sem shell no servidor:
             comandos fora da lista são recusados, nunca executados.</p>
        </section>` : ""}
      </aside>
    </div>
  </section>`;
  ohBind();
  const box = $("#oh-messages");
  if (box) box.scrollTop = box.scrollHeight;
  const logs = $("#oh-logs");
  if (logs) logs.scrollTop = logs.scrollHeight;
}

function ohCheckpointsHtml(detail) {
  if (!detail.checkpoints?.length) {
    return `<p class="muted small">Nenhum checkpoint ainda. Editar por
      prompt cria um automaticamente antes da alteração.</p>`;
  }
  return `<div class="list">${detail.checkpoints.map((c) => `
    <div class="row-item"><span class="grow">
      <strong>${esc(c.name)}</strong>
      <span class="muted small">${fmtDate(c.created_at)} · ${c.file_count} arquivo(s)</span>
    </span>
    <button class="btn btn-sm" data-oh-restore-checkpoint="${c.id}" type="button">Restaurar</button>
    </div>`).join("")}</div>`;
}

function ohExecutableHtml(detail) {
  const platforms = detail.executable_platforms || {};
  return `
    <p class="muted small">Build real na VM com progresso; baixe ao concluir.</p>
    <div class="row-actions" style="flex-wrap:wrap">
      ${OH_PLATFORMS.map(([id, label]) => {
        const p = platforms[id] || { available: false, reason: "Sem informação." };
        return `<button class="btn ${id === "windows" ? "btn-primary" : ""}"
          data-oh-build="${id}" type="button" ${p.available ? "" : "disabled"}
          title="${esc(p.reason || "")}">${label}${p.available ? "" : " — indisponível"}</button>`;
      }).join("")}
    </div>
    ${OH_PLATFORMS.filter(([id]) => !platforms[id]?.available)
      .map(([id, label]) =>
        `<p class="muted small">${label}: ${esc(platforms[id]?.reason || "")}</p>`).join("")}
    <div id="oh-exe-progress" hidden>
      <p class="muted small" data-oh-exe-stage></p>
      <div class="job-progress" role="progressbar" aria-valuemin="0"
           aria-valuemax="100" aria-valuenow="0">
        <div class="job-progress-bar" style="width:0%"></div></div>
    </div>
    <div id="oh-exe-result"></div>
    <div id="oh-exe-history"></div>`;
}

async function ohReload() {
  ohState.overview = await api(`${API}/openhands/overview`);
  ohState.detail = ohState.sessionId
    ? await api(`${API}/openhands/sessions/${ohState.sessionId}`)
    : null;
  ohPaint();
}

function ohShowProgress(job) {
  const box = $("#oh-progress");
  if (!box) return;
  box.hidden = false;
  box.querySelector("[data-oh-stage]").textContent =
    `${job.stage || job.status} · ${job.progress || 0}%`;
  box.querySelector(".job-progress-bar").style.width =
    (job.progress || 0) + "%";
  box.querySelector(".job-progress")
    .setAttribute("aria-valuenow", job.progress || 0);
}

async function ohPollJob(job) {
  if (ohState.pollingJobId === job.id) return;
  ohState.pollingJobId = job.id;
  ohShowProgress(job);
  try {
    for (;;) {
      if (!$("#oh-progress")) return; // saiu da tela
      const data = await api(job.poll_url);
      ohShowProgress(data);
      if (data.status === "completed") {
        toast("OpenHands: projeto pronto. Veja arquivos e preview.");
        await ohReload();
        return;
      }
      if (data.status === "failed") {
        toast(data.error || "A geração falhou; sua cota foi reembolsada.");
        await ohReload();
        return;
      }
      await new Promise((r) => setTimeout(r, 1500));
    }
  } catch (err) {
    toast(err.message);
  } finally {
    if (ohState.pollingJobId === job.id) ohState.pollingJobId = null;
  }
}

async function ohOpenFile(fileId) {
  const detail = ohState.detail;
  const projectId = detail.session.project_id;
  ohState.fileId = fileId;
  document.querySelectorAll("[data-oh-file]").forEach((b) =>
    b.classList.toggle("active", +b.dataset.ohFile === fileId));
  const box = $("#oh-editor");
  box.innerHTML = `<p class="muted small">Carregando arquivo…</p>`;
  const { file } = await api(
    `${API}/projects/${projectId}/files/${fileId}`);
  if (file.is_upload) {
    box.innerHTML = `<p class="muted small"><strong>${esc(file.path)}</strong>
      é um arquivo enviado (não editável aqui).
      <a href="${API}/projects/${projectId}/files/${file.id}/download">Baixar</a></p>`;
    return;
  }
  box.innerHTML = `
    <div class="oh-editor-head">
      <strong>${esc(file.path)}</strong>
      <span class="muted small" id="oh-editor-status">Salvo em ${fmtDate(file.updated_at)}</span>
      <span class="spacer" style="flex:1"></span>
      <a class="btn btn-sm" href="${API}/projects/${projectId}/files/${file.id}/download">⬇</a>
      <button class="btn btn-primary btn-sm" id="oh-save-file" type="button">Salvar</button>
    </div>
    <textarea id="oh-editor-text" class="oh-editor-text" spellcheck="false"
      aria-label="Editor de ${esc(file.path)}"></textarea>`;
  const textarea = $("#oh-editor-text");
  textarea.value = file.content || "";
  textarea.addEventListener("input", () => {
    $("#oh-editor-status").textContent = "Alterações não salvas";
  });
  textarea.addEventListener("keydown", (e) => {
    if (e.key === "Tab") {
      e.preventDefault();
      textarea.setRangeText("  ", textarea.selectionStart,
        textarea.selectionEnd, "end");
    }
    if ((e.ctrlKey || e.metaKey) && e.key === "s") {
      e.preventDefault();
      $("#oh-save-file").click();
    }
  });
  $("#oh-save-file").addEventListener("click", async () => {
    try {
      await api(`${API}/projects/${projectId}/files`, {
        method: "PUT",
        body: JSON.stringify({ path: file.path, content: textarea.value }),
      });
      $("#oh-editor-status").textContent = "Salvo agora";
      toast("Arquivo salvo. Atualize o preview para ver.");
    } catch (err) { toast(err.message); }
  });
}

async function ohLoadExeHistory() {
  const box = $("#oh-exe-history");
  const projectId = ohState.detail?.session?.project_id;
  if (!box || !projectId) return;
  try {
    const data = await api(
      `${API}/builder/projects/${projectId}/executables`);
    const builds = data.builds || [];
    box.innerHTML = builds.length ? `
      <h4>Builds anteriores</h4><div class="list">
      ${builds.slice(0, 8).map((b) => `
        <div class="row-item"><span class="grow">
          <strong>${esc(b.detail || "Build")}</strong>
          <span class="badge ${esc(b.status)}">${esc(b.status)}</span>
          <span class="muted small">${fmtDate(b.created_at)}</span></span>
          ${b.status === "completed" && b.result?.download_url
            ? `<a class="btn btn-sm btn-primary" href="${esc(b.result.download_url)}">Baixar</a>` : ""}
        </div>`).join("")}</div>` : "";
  } catch { /* histórico é complementar */ }
}

function ohBind() {
  $("#oh-new-session")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const projectId = $("#oh-new-project").value;
      const detail = await api(`${API}/openhands/sessions`, {
        method: "POST",
        body: JSON.stringify({
          title: $("#oh-new-title").value.trim(),
          kind: $("#oh-new-kind").value,
          project_id: projectId ? +projectId : null,
        }),
      });
      ohState.sessionId = detail.session.id;
      ohState.fileId = null;
      await ohReload();
      $("#oh-input")?.focus();
    } catch (err) { toast(err.message); }
  });
  document.querySelectorAll("[data-oh-session]").forEach((b) =>
    b.addEventListener("click", async () => {
      ohState.sessionId = +b.dataset.ohSession;
      ohState.fileId = null;
      try {
        await ohReload();
        const running = ohState.detail?.jobs?.find(
          (j) => ["queued", "running"].includes(j.status));
        if (running) ohPollJob(running);
      } catch (err) { toast(err.message); }
    }));
  $("#oh-delete-session")?.addEventListener("click", async () => {
    if (!confirm("Excluir esta sessão OpenHands e o chat dela? " +
                 "O projeto e os arquivos continuam em Projetos.")) return;
    try {
      await api(`${API}/openhands/sessions/${ohState.sessionId}`,
        { method: "DELETE" });
      ohState.sessionId = null;
      ohState.detail = null;
      await window.renderOpenHands();
    } catch (err) { toast(err.message); }
  });
  $("#oh-open-project")?.addEventListener("click", () =>
    navigate("project",
      { projectId: ohState.detail.session.project_id }));
  $("#oh-composer")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = $("#oh-input");
    const prompt = input.value.trim();
    if (!prompt) { toast("Descreva o que quer criar ou alterar."); return; }
    const btn = $("#oh-send");
    btn.disabled = true;
    try {
      const job = await api(
        `${API}/openhands/sessions/${ohState.sessionId}/messages`, {
          method: "POST",
          body: JSON.stringify({
            prompt, kind: $("#oh-kind")?.value || null }),
        });
      input.value = "";
      await ohReload();
      ohPollJob(job);
    } catch (err) {
      toast(err.message);
      btn.disabled = false;
    }
  });
  document.querySelectorAll("[data-oh-file]").forEach((b) =>
    b.addEventListener("click", () =>
      ohOpenFile(+b.dataset.ohFile).catch((err) => toast(err.message))));
  $("#oh-preview-refresh")?.addEventListener("click", () => {
    const frame = $("#oh-preview");
    if (frame) frame.src = ohState.detail.session.preview_url +
      "?t=" + Date.now();
  });
  $("#oh-new-checkpoint")?.addEventListener("click", async () => {
    const projectId = ohState.detail.session.project_id;
    try {
      await api(`${API}/projects/${projectId}/checkpoints`, {
        method: "POST",
        body: JSON.stringify({
          name: "OpenHands · " + new Date().toLocaleString("pt-BR"),
          message: "Checkpoint manual da sessão OpenHands.",
        }),
      });
      toast("Checkpoint criado.");
      await ohReload();
    } catch (err) { toast(err.message); }
  });
  document.querySelectorAll("[data-oh-restore-checkpoint]").forEach((b) =>
    b.addEventListener("click", async () => {
      if (!confirm("Restaurar este checkpoint? Os arquivos atuais " +
                   "serão substituídos (um checkpoint do estado atual " +
                   "é criado antes).")) return;
      const projectId = ohState.detail.session.project_id;
      try {
        await api(`${API}/projects/${projectId}/checkpoints/` +
          `${b.dataset.ohRestoreCheckpoint}/restore`, { method: "POST" });
        toast("Checkpoint restaurado.");
        await ohReload();
      } catch (err) { toast(err.message); }
    }));
  $("#oh-terminal-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = $("#oh-terminal-input");
    const command = input.value.trim();
    if (!command) return;
    try {
      const result = await api(
        `${API}/openhands/sessions/${ohState.sessionId}/terminal`, {
          method: "POST", body: JSON.stringify({ command }) });
      const logs = $("#oh-logs");
      logs.textContent += `\n$ ${result.command}\n${result.output}`;
      logs.scrollTop = logs.scrollHeight;
      input.value = "";
    } catch (err) { toast(err.message); }
  });
  document.querySelectorAll("[data-oh-build]").forEach((b) =>
    b.addEventListener("click", async () => {
      const projectId = ohState.detail.session.project_id;
      b.disabled = true;
      try {
        const job = await api(
          `${API}/builder/projects/${projectId}/build-executable`, {
            method: "POST",
            body: JSON.stringify({ platform: b.dataset.ohBuild }),
          });
        const box = $("#oh-exe-progress");
        box.hidden = false;
        const done = await pollJob(job.poll_url, (j) => {
          box.querySelector("[data-oh-exe-stage]").textContent =
            `${j.stage || j.status} · ${j.progress || 0}%`;
          box.querySelector(".job-progress-bar").style.width =
            (j.progress || 0) + "%";
          box.querySelector(".job-progress")
            .setAttribute("aria-valuenow", j.progress || 0);
        });
        const r = done.result || {};
        $("#oh-exe-result").innerHTML = `
          <p><strong>Build pronto:</strong> ${esc(r.filename || "executável")}
            ${r.size_bytes ? "· " + fmtBytes(r.size_bytes) : ""}
            ${r.sha256 ? `<br><span class="muted small">SHA-256: ${esc(r.sha256)}</span>` : ""}</p>
          <a class="btn btn-primary" href="${esc(r.download_url || job.poll_url + "/download")}">
            Baixar executável</a>`;
        toast("Executável pronto para baixar.");
        ohLoadExeHistory();
      } catch (err) { toast(err.message); }
      finally { b.disabled = false; }
    }));
  ohLoadExeHistory();
}

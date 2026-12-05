"use strict";

let currentBatch = null;
let currentUnits = [];
let currentUnit = null;
let outcomeFilter = "all";
let pendingJob = null;
let batchRequest = 0;
let detailRequest = 0;

function badge(status) {
  return `<span class="badge ${esc(status)}">${esc(labels[status] || status)}</span>`;
}

function jobName(job) {
  const name = job.payload.name || "工作区资料";
  const started = new Date(job.started_at * 1000);
  return `${name} · ${started.toLocaleString("zh-CN", {month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit"})}`;
}

async function drawOperator(state) {
  const select = $("reviewSource");
  const previous = select.value;
  const datasets = state.has_public_tasks ? [{id:"public",name:"公开教学材料"}] : [];
  datasets.push(...state.intakes);
  select.innerHTML = datasets.length ? datasets.map(source =>
    `<option value="${esc(source.id)}">${esc(source.name)}${source.count ? ` · ${source.count} 项` : ""}</option>`).join("")
    : '<option value="">请先导入审核资料包</option>';
  if (datasets.some(source => source.id === previous)) select.value = previous;

  const jobs = state.jobs.filter(job => job.kind === "infer");
  const finished = jobs.filter(job => job.status === "completed");
  const choices = finished.map(job => ({id:job.id,title:`${jobName(job)} · ${job.result.count} 项`}));
  if (state.has_example) choices.push({id:"example",title:"公开教学示例 · 已完成"});
  $("runChoice").innerHTML = choices.map(run => `<option value="${esc(run.id)}">${esc(run.title)}</option>`).join("");
  $("history").hidden = !choices.length;
  if (currentBatch && choices.some(run => run.id === currentBatch)) $("runChoice").value = currentBatch;

  const pending = jobs.find(job => job.id === pendingJob);
  const busy = pendingJob && (!pending || ["queued","running"].includes(pending.status));
  $("startReview").disabled = Boolean(state.paused || busy || !select.value);
  if (state.paused && (!pending || pending.status === "queued")) {
    $("jobStatus").textContent = "审核队列已暂停。请在管理设置恢复后继续。";
  } else if (busy) {
    $("jobStatus").textContent = pending?.status === "running" ? "正在审核。完成后会显示这一批的结果。" : "审核已提交，正在等待运行。";
  } else if (pending?.status === "failed") {
    $("jobStatus").innerHTML = `这批资料未能完成审核。请检查资料齐全后 <button id="retryReview">重试</button>。`;
  } else if (pending?.status === "completed") {
    pendingJob = null;
    $("jobStatus").textContent = `审核完成，共 ${pending.result.count} 项。`;
    await openRun(pending.id);
  } else if (state.paused === false && $("jobStatus").textContent.startsWith("审核队列已暂停")) {
    $("jobStatus").textContent = "";
  }
  if (!currentBatch && choices.length) await openRun(choices[0].id);
}

function watchJob(id) {
  pendingJob = id;
  $("jobStatus").textContent = "审核已提交，正在等待运行。";
  $("startReview").disabled = true;
  return refresh(true);
}

async function openRun(id) {
  if (!id) return;
  const token = ++batchRequest;
  currentBatch = id;
  currentUnit = null;
  ++detailRequest;
  $("runChoice").value = id;
  $("unitRows").replaceChildren();
  $("detail").innerHTML = '<p class="muted">正在载入这批审核结果。</p>';
  $("resultControls").hidden = true;
  const {units} = await request("/api/evidence/" + encodeURIComponent(id));
  if (token !== batchRequest) return;
  currentUnits = units;
  outcomeFilter = "all";
  $("exportReview").href = "/export/" + encodeURIComponent(id);
  $("resultControls").hidden = !units.length;
  renderUnits();
  const first = id === "example" ? units.find(unit =>
      unit.status === "pass" && unit.applicability === "applicable" && unit.product.name_provided && unit.product.model)
    : units[0];
  if (first || units[0]) await openEvidence((first || units[0]).id);
}

function renderUnits() {
  const counts = {all:currentUnits.length,pass:0,reject:0,ambiguous:0,error:0};
  for (const unit of currentUnits) counts[unit.status] += 1;
  $("statusFilters").innerHTML = Object.entries(counts).map(([key,count]) =>
    `<button data-filter="${key}" aria-pressed="${key === outcomeFilter}">${labels[key] || "全部"} ${count}</button>`).join("");
  const matches = currentUnits.map((unit,index) => ({unit,number:index + 1})).filter(entry =>
    outcomeFilter === "all" || entry.unit.status === outcomeFilter);
  $("unitRows").innerHTML = matches.map(({unit,number}) => `<button class="unit" data-unit="${esc(unit.id)}"
      aria-pressed="${unit.id === currentUnit}">
    <span class="unit-top"><strong>${esc(unit.product.name)}</strong>${badge(unit.status)}</span>
    ${unit.product.model ? `<small>型号 ${esc(unit.product.model)}</small>` : ""}
    <small>第 ${number} 项 · ${esc(unit.check)}</small>
  </button>`).join("") || '<p class="empty">没有符合当前筛选的审核结果。</p>';
  return matches[0]?.unit;
}

function evidenceFigures(evidence) {
  const pages = new Map();
  for (const item of evidence) {
    if (!pages.has(item.media)) pages.set(item.media, []);
    pages.get(item.media).push(item);
  }
  return Array.from(pages.values(), items => {
    const {name,page_index,media} = items[0];
    const description = `${name} · 第 ${page_index} 页`;
    const boxes = Array.from(new Set(items.filter(item => item.bbox).map(({bbox:b}) =>
      `<span class="box" style="left:${b[0]*100}%;top:${b[1]*100}%;width:${(b[2]-b[0])*100}%;height:${(b[3]-b[1])*100}%"></span>`))).join("");
    const facts = [...new Set(items.map(item => item.fact))];
    return `<figure>
      <div class="material-head"><strong>${esc(description)}</strong><a href="${esc(media)}" target="_blank" rel="noopener">打开原图</a></div>
      <div class="image"><img loading="lazy" src="${esc(media)}" alt="${esc(description)}">${boxes}</div>
      <figcaption><ul class="facts">${facts.map(fact => `<li>${esc(fact)}</li>`).join("")}</ul></figcaption>
    </figure>`;
  }).join("");
}

async function openEvidence(uid) {
  const token = ++detailRequest;
  currentUnit = uid;
  for (const row of $("unitRows").querySelectorAll("button[data-unit]")) {
    row.setAttribute("aria-pressed", row.dataset.unit === uid);
  }
  $("detail").innerHTML = '<p class="muted">正在读取这一项审核结果。</p>';
  const d = await request(`/api/evidence/${encodeURIComponent(currentBatch)}?uid=${encodeURIComponent(uid)}`);
  if (token !== detailRequest) return;
  const p = d.prediction;
  const view = d.view;
  const attributes = view.product.attributes.length ? `<dl class="attributes" aria-label="商品关键属性">
    ${view.product.attributes.map(attr => `<div><dt>${esc(attr.label)}</dt><dd>${esc(attr.value)}</dd></div>`).join("")}
  </dl>` : "";
  const figures = evidenceFigures(p.evidence);
  $("detail").innerHTML = `<div class="decision ${esc(view.status)}">
    <div class="decision-line">${badge(view.status)}<strong>${esc(view.headline)}</strong></div>
    <h2 class="product-name">${esc(view.product.name)}</h2>
    <p class="check-name">检查项目 · ${esc(view.check)}</p>${attributes}
  </div>
  <h3>${esc(view.reason_title)}</h3>
  <ol class="reasons">${view.reasons.map(reason => `<li>${esc(reason)}</li>`).join("")}</ol>
  ${figures ? `<h3>原图证据</h3><div class="figures">${figures}</div>` : ""}
  <details class="trace"><summary>规则原文和追溯记录</summary>
    <dl><dt>审核编号</dt><dd class="mono">${esc(p.audit_unit_id)}</dd>
    <dt>审核日期</dt><dd>${esc(view.review_date)}</dd>
    <dt>规则版本</dt><dd>${esc(p.rule_id)} · ${esc(p.rule_version)}</dd>
    <dt>运行产物</dt><dd class="mono">${esc(p.artifact_version)}</dd>
    ${d.entry ? `<dt>SHA-256</dt><dd class="mono">${esc(d.entry.sha256)}</dd>` : ""}
    <dt>轨迹</dt><dd class="mono">${esc(p.trace_id)}</dd></dl>
    <h3>系统判定记录</h3><pre>${esc(p.reason)}</pre>
    ${d.rule_text ? `<h3>规则原文</h3><pre>${esc(d.rule_text)}</pre>` : ""}
  </details>`;
}

async function startReview() {
  $("startReview").disabled = true;
  $("notice").hidden = true;
  try {
    const job = await request("/api/start-review", {source:$("reviewSource").value});
    await watchJob(job.id);
  } catch(err) {
    notice(err.message, true);
    if (snapshot) await drawOperator(snapshot);
  }
}

$("pickPackage").addEventListener("click", () => $("reviewPackage").click());
$("reviewPackage").addEventListener("change", async event => {
  const file = event.target.files[0];
  if (!file) return;
  event.target.value = "";
  $("pickPackage").disabled = true;
  notice("正在读取资料包。");
  try {
    const response = await fetch("/api/intake", {method:"POST", headers:{"Content-Type":"application/zip",
      "X-O2-Filename":encodeURIComponent(file.name)}, body:file});
    const intake = await response.json();
    if (!response.ok) throw new Error(intake.error);
    await refresh(true);
    $("reviewSource").value = intake.id;
    notice(`已导入 ${intake.count} 项。点击「开始审核」运行这批资料。`);
  } catch(err) {
    notice(err.message, true);
  } finally {
    $("pickPackage").disabled = false;
  }
});
$("startReview").addEventListener("click", startReview);
$("runChoice").addEventListener("change", event => openRun(event.target.value).catch(err => notice(err.message,true)));
$("unitRows").addEventListener("click", event => {
  const button = event.target.closest("button[data-unit]");
  if (button) openEvidence(button.dataset.unit).catch(err => notice(err.message,true));
});
$("jobStatus").addEventListener("click", async event => {
  if (event.target.id !== "retryReview" || !pendingJob) return;
  const job = await act("retry",{id:pendingJob});
  if (job) await watchJob(job.id);
});
$("statusFilters").addEventListener("click", event => {
  const button = event.target.closest("button[data-filter]");
  if (!button) return;
  outcomeFilter = button.dataset.filter;
  const next = renderUnits();
  const replacement = $("statusFilters").querySelector(`button[data-filter="${outcomeFilter}"]`);
  replacement?.focus();
  if (currentUnits.some(unit => unit.id === currentUnit && (outcomeFilter === "all" || unit.status === outcomeFilter))) return;
  if (next) openEvidence(next.id).catch(err => notice(err.message,true));
  else {
    ++detailRequest;
    currentUnit = null;
    $("detail").innerHTML = '<p class="muted">请选择其他结论筛选。</p>';
  }
});

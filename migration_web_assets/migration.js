"use strict";

const $ = (id) => document.getElementById(id);
const elements = ["question", "source", "dependency", "old", "new"];
const labels = {
  source: "正在准备源码", build_old: "正在构建原版本环境", build_new: "正在构建目标版本环境",
  baseline: "正在运行原有测试", reproduce: "正在复现新增失败", repair: "Agent 正在调查和修复",
  verify: "正在干净副本中复验补丁",
};
const finalLabels = {
  repaired: "补丁通过验收", no_regression: "未发现新增回归",
  blocked: "排查未能完成", repair_failed: "候选补丁未通过",
  interrupted: "服务中断，任务进度已保存", failed: "执行失败，可检查记录后恢复",
};
const stages = ["source", "build_old", "build_new", "baseline", "reproduce", "repair", "verify"];
let activeId;
let refreshTimer;

function error(message = "") {
  $("error").textContent = message;
  $("error").hidden = !message;
}

async function request(url, options) {
  const res = await fetch(url, options);
  const data = await res.json();
  if (!res.ok && res.status !== 409) {
    const fault = new Error(data.error || "服务暂时无法完成请求。");
    fault.code = res.status;
    throw fault;
  }
  return data;
}

function append(parent, tag, text) {
  const child = document.createElement(tag);
  if (text !== undefined) child.textContent = text;
  parent.append(child);
  return child;
}

function renderTests(summary, title) {
  if (!summary?.old || !summary?.new) return;
  append($("tests"), "h3", title);
  const table = append($("tests"), "table");
  const heading = append(append(table, "thead"), "tr");
  for (const label of ["环境", "通过", "失败", "收集错误"]) append(heading, "th", label);
  const body = append(table, "tbody");
  for (const version of ["old", "new"]) {
    const row = append(body, "tr");
    const values = summary[version];
    for (const value of [version === "old" ? "原版本" : "目标版本", values.passed, values.failed, values.collection_errors]) {
      append(row, "td", value);
    }
  }
}

function renderResult(job) {
  const result = job.result ?? {};
  const task = job.task;
  $("result").hidden = false;
  $("result-status").textContent = finalLabels[job.status];
  $("result-status").dataset.state = ["repaired", "no_regression"].includes(job.status) ? "done" : "error";
  $("task").textContent = task.dependency + " " + task.old + " → " + task.new + "\n" + task.source;
  $("result-text").textContent = [result.error, ...(result.blockers ?? [])].filter(Boolean).join("\n")
    || (job.status === "no_regression" ? "本次比较范围内，升级后未发现新增测试失败。" : "");
  $("result-text").hidden = !$("result-text").textContent;
  $("tests").replaceChildren();
  renderTests(result.baseline, "修复前的双版本测试");
  renderTests(result.verification, "应用补丁后的独立复验");
  $("agent-summary").replaceChildren();
  const retrieval = result.retrievals?.at(-1);
  if (retrieval) {
    const modeNames = {bm25: "关键词", vector: "语义向量", hybrid: "混合"};
    const metadata = retrieval.retrieval ?? {};
    append($("agent-summary"), "li", "实际检索：" + (modeNames[metadata.mode] || metadata.mode || "未知")
      + "；引用资料：" + (retrieval.document_ids?.join("、") || "本轮未召回"));
    if (metadata.degraded) append($("agent-summary"), "li", "向量检索暂不可用，本轮使用关键词检索。原因：" + metadata.reason);
  }
  if (result.team) {
    const statuses = {approved: "源码审查通过", changes_requested: "仍有待修改问题", inconclusive: "审查未完成", pending: "未执行审查", patch_changed_after_review: "补丁变更后审查预算已用尽"};
    append($("agent-summary"), "li", "修复与审查协作：" + (statuses[result.team.status] || result.team.status)
      + "；审查轮次：" + result.team.reviews.length + "；审查模型调用：" + result.team.review_model_calls);
    if (result.team.executable_probe_calls) {
      append($("agent-summary"), "li", "可执行反例核验：" + result.team.executable_probe_calls
        + " 组；已对照旧实现与候选补丁的实际输出，证据可单独下载。");
    }
  }
  $("agent-details").hidden = !$("agent-summary").childElementCount;
  $("regressions").replaceChildren();
  for (const regression of result.regressions ?? []) append($("regressions"), "li", regression);
  for (const gap of result.coverage_gaps ?? []) append($("regressions"), "li", "升级后缺少测试结果 · " + gap);
  $("findings").hidden = !$("regressions").childElementCount;
  $("patch").textContent = result.patch || "";
  $("patch-details").hidden = !result.patch;
  $("files").replaceChildren();
  for (const file of result.files ?? []) {
    const link = append($("files"), "a", "下载" + file.label);
    link.href = "/api/jobs/" + job.id + "/files/" + encodeURIComponent(file.name);
  }
}

function render(job) {
  const running = job.status === "running";
  $("resume").hidden = !["interrupted", "failed"].includes(job.status);
  $("submit").disabled = running;
  $("status").textContent = running ? labels[job.stage] : finalLabels[job.status];
  const current = stages.indexOf(job.stage);
  for (const item of $("steps").children) {
    const index = stages.indexOf(item.dataset.stage);
    const next = item.dataset.stage === "build_old" ? stages.indexOf("baseline")
      : item.dataset.stage === "baseline" ? stages.indexOf("repair") : index + 1;
    item.dataset.state = current >= next || job.status === "repaired" || (job.status === "no_regression" && index <= current)
      ? "done" : running && current >= index && current < next ? "current" : "";
  }
  if (running) $("result").hidden = true;
  else if (job.result) renderResult(job);
}

async function refresh() {
  if (!activeId) return;
  try {
    const job = await request("/api/jobs/" + activeId);
    error();
    render(job);
    if (job.status === "running") refreshTimer = setTimeout(refresh, 2000);
  } catch (fault) {
    if (fault.code === 404) {
      activeId = undefined;
      localStorage.removeItem("migration-current-job");
      $("submit").disabled = false;
      $("status").textContent = "等待提交任务";
    } else {
      error("暂时无法读取进度，正在重试。");
      refreshTimer = setTimeout(refresh, 4000);
    }
  }
}

$("migration").addEventListener("submit", async (event) => {
  event.preventDefault();
  clearTimeout(refreshTimer);
  error();
  $("submit").disabled = true;
  try {
    const payload = Object.fromEntries(elements.map((name) => [name, $(name).value]));
    payload.retrieval = $("retrieval").value;
    payload.team = $("team").checked;
    const job = await request("/api/jobs", {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload),
    });
    activeId = job.id;
    localStorage.setItem("migration-current-job", activeId);
    render(job);
    if (job.status === "running") refreshTimer = setTimeout(refresh, 1200);
  } catch (fault) {
    $("submit").disabled = false;
    if (fault.code === 422) $("options").open = true;
    error(fault.message || "任务提交失败。");
  }
});

$("example").addEventListener("click", async () => {
  try {
    const data = await request("/api/example");
    for (const name of elements) $(name).value = name === "question" ? data.question : "";
    $("options").open = false;
    $("question").focus();
    error();
  } catch {
    error("暂时无法加载本机示例。");
  }
});

activeId = localStorage.getItem("migration-current-job");
if (activeId) refresh();
$("resume").addEventListener("click", async () => {
  if (!activeId) return;
  $("resume").disabled = true;
  try {
    const job = await request("/api/jobs/" + activeId + "/resume", {method:"POST"});
    render(job);
    refreshTimer = setTimeout(refresh, 800);
  } catch (fault) { error(fault.message || "无法恢复任务。"); }
  finally { $("resume").disabled = false; }
});

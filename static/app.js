"use strict";
const $ = (s) => document.querySelector(s);
const icon = (name) => `<svg class="ic" aria-hidden="true"><use href="/static/icons.svg#${name}"/></svg>`;
const esc = (x) =>
  String(x ?? "").replace(
    /[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c],
  );
document.querySelectorAll("[data-icon]").forEach((el) => (el.outerHTML = icon(el.dataset.icon)));
const kinds = ["全部", "揽收超时", "运输停滞", "派送异常"],
  tones = ["blue", "red", "orange", "purple"];
const carriers = { 顺丰: "#252c3c", 中通: "#2974df", 韵达: "#eea516", 圆通: "#8742c4", 京东: "#e34850" };
const uniq = (rows, key) => [...new Set(rows.map((r) => r[key]))].sort();
const options = (items, sel) =>
  items.map((v) => `<option ${v === sel ? "selected" : ""} value="${esc(v)}">${esc(v)}</option>`).join("");
const btn = (act, txt, type = "btn", arg = "") =>
  `<button class="${type}" data-do="${act}" data-arg="${esc(arg)}">${txt}</button>`;
const link = (act, txt, arg) => btn(act, txt, "link", arg);
const pill = (txt, tone) => `<span class="pill ${tone}">${esc(txt)}</span>`;
const time = (m) =>
  (m >= 1440 ? Math.floor(m / 1440) + "天 " : "") +
  `${Math.floor((m % 1440) / 60)}时${String(m % 60).padStart(2, "0")}分`;
const carrier = (v) =>
  `<span class="carrier"><span class="mini" style="background:${carriers[v.slice(0, 2)] || "#64829b"}">${esc(v[0])}</span>${esc(v)}</span>`;
const base = () => ({ kind: "异常" });
const modal = $("#modal"),
  chat = $("#chat");
let state,
  filters = base(),
  ticketView = false,
  progress = "",
  page = 1,
  size = 8,
  descending = null,
  selected = new Set(),
  list = [],
  tableRows = [],
  toastTimer,
  chatEpoch = 0,
  busy = false,
  previewIds = [],
  copies = [],
  results = [],
  savedOrders = null,
  version = 0;
let currentBatch = localStorage.cloudOpsBatch || "";
const picked = () => (selected.size ? list.filter((r) => selected.has(r.id)) : list);
function toast(msg) {
  if (modal.open) {
    $("#error").textContent = msg;
    return;
  }
  clearTimeout(toastTimer);
  $("#toast").textContent = msg;
  toastTimer = setTimeout(() => ($("#toast").textContent = ""), 3600);
}
async function api(path, data, raw = false) {
  const res = await fetch(
    "/api/" + path,
    data === undefined
      ? {}
      : {
          method: "POST",
          headers: {
            "Content-Type": raw ? "application/octet-stream" : "application/json",
            "X-CloudOps": "1",
          },
          body: raw ? data : JSON.stringify(data),
        },
  );
  if (!res.ok) {
    if (res.status === 401 && !["login", "password", "setup"].includes(path)) location.reload();
    let detail = await res.json().catch(() => ({}));
    throw Error(typeof detail.detail === "string" ? detail.detail : "请求失败，请检查输入后重试。");
  }
  return path === "export" ? res.blob() : res.json();
}
function dialog(title, body, buttons = "") {
  $("#toast").textContent = "";
  modal.innerHTML = `<div class="dialoghead"><h2>${title}</h2><span class="space"></span>${btn("close", icon("x"), "icon")}</div><div class="dialogbody">${body}<div id="error" style="color:#c23842"></div></div>${buttons ? `<div class="actions">${buttons}</div>` : ""}`;
  if (!modal.open) modal.showModal();
  modal.scrollTop = 0;
}
function syncMode() {
  $("#privacy").textContent =
    $("#model").value === "ai"
      ? "DeepSeek 使用提问、筛选和相关上轮摘要，请勿输入隐私"
      : "本地规则模式 · 数据仅在本机处理";
}
async function load(batch = "", clear = true) {
  const prev = $("#model").value,
    old = state?.batch;
  state = await api("state?batch=" + encodeURIComponent(batch));
  currentBatch = state.batch;
  localStorage.cloudOpsBatch = batch.startsWith("local-") ? batch : "";
  sessionStorage.demoBatch = batch.startsWith("demo-") ? batch : "";
  sessionStorage.demoDate = new Date().toDateString();
  $("#source").textContent = batch.startsWith("local-") ? "本地数据" : "模拟数据";
  $("#warehouse").innerHTML = options(["全部仓库", ...uniq(state.rows, "warehouse")], filters.warehouse);
  $("#stamp").innerHTML =
    icon("clock-3") +
    " 数据快照 " +
    esc(state.now) +
    "　·　" +
    (batch.startsWith("local-") ? "本地导入" : "模拟数据") +
    "　" +
    link("help", "查看异常规则");
  $("#model").innerHTML =
    (state.model ? `<option value="ai">DeepSeek Flash</option>` : "") +
    '<option value="local">本地规则</option>';
  if (old === currentBatch && prev === "local") $("#model").value = "local";
  syncMode();
  if (clear) {
    filters = base();
    ticketView = false;
    progress = "";
    savedOrders = null;
    welcome();
  }
  await refresh();
}
function tab(active, name, count, act, arg) {
  return btn(act, `${name} <small>${count.toLocaleString()}</small>`, active ? "active" : "", arg);
}
async function refresh() {
  const token = ++version;
  let next;
  if (ticketView)
    next = state.tickets.filter(
      (r) =>
        (!progress || r.progress === progress) &&
        (!filters.warehouse || r.warehouse === filters.warehouse) &&
        (!filters.carrier || r.carrier === filters.carrier) &&
        (!filters.day || r.shipped.startsWith(filters.day)) &&
        (filters.kind === "异常" || r.kind === filters.kind),
    );
  else next = (await api("query", { batch: currentBatch, filters })).rows;
  if (token !== version) return;
  tableRows = next;
  resetList();
}
function resetList() {
  page = 1;
  selected.clear();
  $("#search").value = "";
  draw();
}
function warehouseRows() {
  return (ticketView ? state.tickets : state.rows).filter(
    (r) => !filters.warehouse || r.warehouse === filters.warehouse,
  );
}
function spark(rows, key, i) {
  const ref = Date.parse(state.now.slice(0, 10) + "T00:00Z"),
    series = Array(7).fill(0);
  rows.forEach((r) => {
    const day = 6 - (ref - Date.parse(r[key].slice(0, 10) + "T00:00Z")) / 86400000;
    if (day >= 0 && day <= 6) series[day]++;
  });
  const max = Math.max(1, ...series);
  const pts = series.map((n, i) => [i * 16, 32 - (n * 27) / max]);
  let d = `M0 ${pts[0][1]}`;
  for (let j = 1; j < pts.length; j++) {
    const [x, y] = pts[j],
      last = pts[j - 1][1];
    d += ` C${x - 9} ${last} ${x - 7} ${y} ${x} ${y}`;
  }
  return `<svg class="spark" viewBox="0 0 96 40" preserveAspectRatio="none"><title>近 7 天按${ticketView ? "建单" : "出库"}日分布：${series.join(" / ")}</title><defs><linearGradient id="g${i}" x1="0" y1="0" x2="0" y2="1"><stop stop-color="var(--tone)" stop-opacity=".22"/><stop offset="1" stop-color="var(--tone)" stop-opacity="0"/></linearGradient></defs><path d="${d}V40H0Z" fill="url(#g${i})"/><path d="${d}" stroke="var(--tone)" stroke-width="2.2" fill="none"/></svg>`;
}
function overview() {
  $("#home").classList.toggle("active", !ticketView && !body.classList.contains("focused"));
  $("#tickets").classList.toggle("active", ticketView && !body.classList.contains("focused"));
  $("#title").textContent = ticketView ? "催办工单" : "异常工作台";
  $("#warehouse").value = filters.warehouse || "全部仓库";
  $("#ticketCount").textContent = state.tickets.filter((t) => t.progress === "待跟进").length || "";
  const scoped = warehouseRows();
  $("#metrics").innerHTML = kinds
    .map((k, i) => {
      const rows = i ? scoped.filter((r) => r.kind === k) : scoped;
      return btn(
        "metric",
        `<div><i>${icon(["package", "clock-3", "truck", "triangle-alert"][i])}</i>${i ? k : ticketView ? "工单总数" : "订单总量"}</div><strong>${rows.length.toLocaleString()}</strong>${spark(rows, ticketView ? "created" : "shipped", i)}`,
        `metric ${tones[i]} ${filters.kind === k ? "on" : ""}`,
        k,
      );
    })
    .join("");
  $("#tabs").innerHTML = ticketView
    ? ["", "待跟进", "已完成"]
        .map((p) =>
          tab(
            progress === p,
            p || "全部工单",
            scoped.filter((r) => !p || r.progress === p).length,
            "progress",
            p,
          ),
        )
        .join("")
    : tab(
        !["全部", "正常"].includes(filters.kind),
        "异常订单",
        scoped.filter((r) => r.kind !== "正常").length,
        "tab",
        "异常",
      ) + tab(["全部", "正常"].includes(filters.kind), "全部订单", scoped.length, "tab", "全部");
  const names = {
    warehouses: filters.warehouses?.join("、"),
    carriers: filters.carriers?.join("、"),
    exclude_warehouses: filters.exclude_warehouses && "排除 " + filters.exclude_warehouses.join("、"),
    exclude_carriers: filters.exclude_carriers && "排除 " + filters.exclude_carriers.join("、"),
    order:
      filters.order &&
      (filters.each ? "各组" : "") +
        (filters.measure || "停留") +
        filters.order +
        (filters.limit ? " " + filters.limit + " 单" : ""),
    days: filters.days && "近 " + filters.days + " 天出库",
    start: filters.start && "从 " + filters.start,
    end: filters.end && "至 " + filters.end,
    max_hours: filters.max_hours != null && "不超过 " + filters.max_hours + " 小时",
    carrier: filters.carrier,
    status: filters.status,
    day: filters.day,
    kind: !["异常", "全部"].includes(filters.kind) && filters.kind,
    hours: filters.hours != null && `超过 ${filters.hours} 小时`,
    ids: filters.ids?.join("、"),
  };
  const chips = Object.entries(names)
    .filter(([, v]) => v)
    .map(([k, v]) => btn("drop", esc(v) + icon("x"), "chip", k))
    .join("");
  $("#filters").innerHTML = chips
    ? chips + '<span class="space"></span>匹配 ' + tableRows.length + " 单　" + link("clear", "清空筛选")
    : "";
}
function draw() {
  overview();
  const keyword = $("#search").value.trim().toUpperCase();
  list = tableRows.filter((r) => !keyword || [r.id, r.waybill, r.ticket].some((s) => s?.includes(keyword)));
  if (!ticketView) {
    if (descending !== null) list.sort((a, b) => (descending ? 1 : -1) * (b.minutes - a.minutes));
    else if (!filters.order) list.sort((a, b) => a.id.slice(-4).localeCompare(b.id.slice(-4)));
  }
  const pages = Math.max(1, Math.ceil(list.length / size));
  page = Math.min(page, pages);
  const shown = list.slice((page - 1) * size, page * size);
  $("#selection").innerHTML = selected.size
    ? `已选择 ${selected.size} 单 ${link("selectAll", "选择全部 " + list.length + " 单")}<span class="space"></span>${link("none", "取消选择")}${ticketView ? "" : btn("preview", "批量催办", "btn primary")}`
    : "";
  const headers = ticketView
    ? ["工单号", "订单号", "承运商", "异常类型", "状态", "操作"]
    : [
        "订单号",
        "发货仓",
        "承运商",
        "异常类型",
        btn(
          "sort",
          "停留时长" +
            icon(descending === null ? "chevrons-up-down" : descending ? "arrow-down" : "arrow-up"),
          "sort",
        ),
        "操作",
      ];
  $("#thead").innerHTML =
    `<tr><th><input type="checkbox" id="pageAll" aria-label="选择本页"></th>${headers.map((h) => `<th>${h}</th>`).join("")}</tr>`;
  const n = shown.filter((r) => selected.has(r.id)).length;
  $("#pageAll").checked = !!n && n === shown.length;
  $("#pageAll").indeterminate = n > 0 && n < shown.length;
  $("#tbody").innerHTML =
    shown
      .map((r) => {
        const type = pill(r.kind, tones[kinds.indexOf(r.kind)] || "green");
        const oid = btn("detail", esc(r.id), "oid", r.id);
        const op = r.ticket
          ? link("detail", "查看工单", r.id)
          : r.kind === "正常"
            ? link("detail", "详情", r.id)
            : link("one", "催办", r.id);
        const checked = selected.has(r.id);
        const fields = ticketView
          ? [
              link("detail", r.ticket, r.id),
              oid,
              carrier(r.carrier),
              type,
              pill(r.progress, r.progress === "已完成" ? "green" : "orange"),
              link("change", r.progress === "已完成" ? "重新打开" : "完成", r.id),
            ]
          : [
              oid,
              esc(r.warehouse),
              carrier(r.carrier),
              type,
              r.status === "已签收" ? "—" : time(r.minutes),
              op,
            ];
        return `<tr class="${checked ? "checked" : ""}"><td><input type="checkbox" data-id="${esc(r.id)}" aria-label="选择 ${esc(r.id)}" ${checked ? "checked" : ""}></td>${fields.map((f) => `<td>${f}</td>`).join("")}</tr>`;
      })
      .join("") ||
    `<tr><td colspan="7" class="empty">${icon("inbox")}${ticketView ? "暂无匹配工单" : "没有找到符合条件的订单"}<br>${link(ticketView ? "home" : "clear", ticketView ? "去工作台查看异常" : "清空筛选")}</td></tr>`;
  let nums = "";
  for (let i = 1; i <= pages; i++) {
    if (i === 1 || i === pages || Math.abs(i - page) < 2)
      nums += btn("page", i, i === page ? "active" : "", i);
    else if (i === 2 || i === pages - 1) nums += "<span>…</span>";
  }
  $("#pager").innerHTML =
    `共 ${list.length.toLocaleString()} 条<span class="space"></span><select id="size" aria-label="每页条数">${[8, 15, 30, 50].map((i) => `<option value="${i}" ${i === size ? "selected" : ""}>${i} 条 / 页</option>`).join("")}</select><button data-do="prev" aria-label="上一页" ${page === 1 ? "disabled" : ""}>${icon("chevron-left")}</button>${nums}<button data-do="next" aria-label="下一页" ${page === pages ? "disabled" : ""}>${icon("chevron-right")}</button>`;
}

function welcome() {
  currentThread = "";
  $("#threadTitle").textContent = "AI 云仓助手";
  renderThreads();
  chatEpoch++;
  busy = false;
  results = [];
  $("#q").value = "";
  $(".send").disabled = false;
  const prompts = [
    "北京仓昨天超过 24 小时未揽收的订单，按快递公司分类并生成催办单",
    "各仓库的异常率是多少？",
    "每家快递停留最久的两单",
  ];
  if (currentBatch.startsWith("local-"))
    prompts[0] = "查超过 24 小时未揽收的订单，按快递公司分类并生成催办单";
  chat.innerHTML = `<div id="welcome"><div class="welcome"><img src="/static/assistant.svg" alt=""><h2>你好，我是云仓助手</h2><p>查物流异常、汇总订单、生成催办单</p></div><div class="examples">${icon("zap")}试试这样问</div>${prompts.map((p, i) => btn("prompt", icon(["scan-search", "truck", "chart-no-axes-column"][i]) + p + icon("arrow-up-right"), "prompt", p)).join("")}</div>`;
}
function message(html, cls = "answer") {
  const el = document.createElement("div");
  el.className = cls;
  el.innerHTML = html;
  chat.append(el);
  chat.scrollTop = chat.scrollHeight;
  return el;
}
function answer(res) {
  if (res.reply) {
    message(`<small>${esc(res.source)} · ${res.stats ? "历史问答" : "助手答复"}</small>${esc(res.reply)}`);
    return;
  }
  const rows = res.rows,
    index = results.push(res) - 1,
    f = res.filters;
  const scope = [
    f.warehouse || f.warehouses?.join("、") || "全部仓库",
    f.exclude_warehouses && "排除 " + f.exclude_warehouses.join("、"),
    f.exclude_carriers && "排除 " + f.exclude_carriers.join("、"),
    f.days && "近 " + f.days + " 天出库",
    f.start && "从 " + f.start,
    f.end && "至 " + f.end,
    f.day && f.day + " 出库",
    f.carrier || f.carriers?.join("、"),
    f.status,
    f.max_hours != null && "不超过 " + f.max_hours + " 小时",
    f.kind === "异常" ? "异常订单" : f.kind === "全部" ? "订单" : f.kind,
    f.hours != null && `超过 ${f.hours} 小时`,
  ]
    .filter(Boolean)
    .map(esc)
    .join(" · ");
  const info = res.analysis || {};
  const counts = new Map(Object.entries(info.chart || res.stats?.carriers || {}));
  if (!res.stats && !info.chart)
    rows.forEach((r) => counts.set(r.carrier, (counts.get(r.carrier) || 0) + 1));
  const total = res.stats?.count ?? rows.length;
  const resultHint = total
    ? res.stats
      ? "按当时快照统计。"
      : "已更新订单明细。"
    : info.summary
      ? ""
      : "请核对筛选条件或单号。";
  const isMean = f.stat === "均值" && info.summary;
  let text = `<div class="summary"><small>${esc(res.source)} · ${res.stats ? "历史查询" : isMean ? "平均时长对比" : "订单查询"}</small>${link("trace", "查询依据", index)}</div>`;
  if (!isMean)
    text += `${scope}<br>共找到 <b style="color:var(--blue)">${total}</b> 单${resultHint ? "，" + resultHint : "。"}`;
  if (info.summary) text += `<div class="insight">${esc(info.summary)}</div>`;
  if (info.notice && f.carrier && (f.warehouse || f.day))
    text += btn(
      "prompt",
      "查所有仓库、不限日期的同一承运商",
      "chip",
      "全局查询所有仓库、所有日期，" + f.carrier + "超时时长最长的一单",
    );
  if (!rows.length && info.suggest) text += btn("alternative", "按默认时限查最长一单", "btn", index);
  if (rows.length && (!isMean || info.unit === "小时")) {
    const sorted = [...counts].sort((a, b) => b[1] - a[1]);
    text += `<div class="chart">${sorted
      .slice(0, 8)
      .map(([name, n]) => {
        const value = info.durations?.[name] || n + (info.unit || "");
        return `<div class="bar"><span title="${esc(name)}">${esc(name)}</span><div><i style="width:${(100 * n) / (sorted[0][1] || 1)}%"></i></div><b>${esc(value)}</b></div>`;
      })
      .join("")}${counts.size > 8 ? "仅显示前 8 组" : ""}</div>`;
  }
  if (isMean) text += `<small>${scope} · 共 ${total} 单</small>`;
  if (rows.length) {
    if (f.ids && !info.summary)
      text += rows
        .slice(0, 4)
        .map(
          (r) =>
            `${esc(r.id)} · ${esc(r.status)}<br>${r.kind === "正常" ? "暂未发现异常。" : esc(r.kind) + "，建议核实最新物流进度。"}`,
        )
        .join("<br>");
    const count = res.stats?.eligible ?? rows.filter((r) => r.kind !== "正常" && !r.ticket).length;
    if (res.action === "催办" && !res.stats)
      text += count ? `${count} 单可催办，请先核对草稿。` : "没有需要新增的催办工单。";
    const action = count
      ? btn("answerPreview", "预览催办单", res.action === "导出" ? "btn" : "btn primary", index)
      : "";
    const excel = btn(
      "answerExport",
      icon("download") + "导出 Excel",
      res.action === "导出" ? "btn primary" : "btn",
      index,
    );
    text += `<div class="links">${action}${excel}${link("restore", "查看明细", index)}${rows.length === 1 ? link("reply", "客服回复", index) : ""}</div>`;
  }
  message(text);
  if (
    !res.stats &&
    !f.carrier &&
    (!f.group || f.group === "carrier") &&
    counts.size > 1 &&
    rows.some((r) => r.carrier.includes("顺丰"))
  ) {
    message(
      btn(
        "prompt",
        "其中顺丰的呢？单独导出 " + icon("arrow-right"),
        "chip",
        "其中顺丰的订单有哪些？帮我单独导出来。",
      ),
      "links",
    );
  }
}
function trace(res) {
  const f = res.filters;
  const expr =
    f.kind === "揽收超时"
      ? `待揽收，快照时间 − 出库时间 > ${f.hours ?? 24} 小时`
      : f.kind === "运输停滞"
        ? `运输中或派送中，快照时间 − 最后更新时间 > ${f.hours ?? 48} 小时`
        : f.kind === "派送异常"
          ? "承运商状态明确标记为派送异常。"
          : "按照快照状态和默认时限判断。";
  const fields = {
    数据快照: state.now,
    仓库: f.warehouse || f.warehouses?.join("、") || "全部",
    出库日期:
      f.day || (f.days ? "近 " + f.days + " 天" : [f.start, f.end].filter(Boolean).join(" 至 ")) || "不限",
    承运商: f.carrier || f.carriers?.join("、") || "全部",
    排序: f.order ? (f.measure || "停留") + f.order + (f.limit ? " " + f.limit + " 单" : "") : "默认",
    订单类型: f.kind,
    物流状态: f.status || "不限",
    单号: f.ids?.join("、") || "不限",
  };
  const sample = res.rows[0];
  dialog(
    "查询依据",
    `<h3>1　解析查询条件</h3><p>${esc(res.source)} · ${res.source === state.model ? "模型返回工具调用参数，程序校验并合并本轮与上轮条件。" : "本地规则提取并合并查询条件。"}</p>
    ${toolDetails(res)}
    <dl class="details">${Object.entries(fields)
      .map(([k, v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`)
      .join("")}</dl>
    <h3>2　核对本机订单快照</h3><p>${expr}</p>
    ${f.stat === "均值" ? "<p>按出库日筛选，已签收订单不参与平均。各组均值和组间差值均按原始分钟数计算，最后分别取整到分钟。</p>" : ""}
    ${sample ? `<div class="box">样例　${esc(sample.id)}\n出库　${esc(sample.shipped)}\n更新　${esc(sample.updated)}\n状态　${esc(sample.status)} · ${sample.status === "已签收" ? "已结束" : "停留 " + time(sample.minutes)}</div>` : ""}
    <h3>3　汇总匹配结果</h3><p>在 ${state.rows.length.toLocaleString()} 条记录中匹配到 ${res.stats?.count ?? res.rows.length} 单，涉及 ${res.stats ? Object.keys(res.stats.carriers).length : uniq(res.rows, "carrier").length} 家承运商。工单仅在确认后登记。</p>`,
    btn("close", "关闭", "btn primary"),
  );
}
async function ask(text) {
  if (busy || !text.trim()) return;
  busy = true;
  $(".send").disabled = true;
  $("#welcome")?.remove();
  $("#q").value = "";
  message(esc(text), "me");
  const epoch = chatEpoch,
    requestVersion = version;
  const pending = message("正在解析条件并查询订单…");
  try {
    const res = await api("query", {
      batch: currentBatch,
      chat: currentThread,
      text,
      filters: ticketView ? savedOrders || base() : filters,
      ai: $("#model").value === "ai",
    });
    if (epoch !== chatEpoch) return;
    currentThread = res.chat;
    updateThreads().catch((e) => toast(e.message));
    if (version !== requestVersion || modal.open) {
      pending.textContent = "当前视图已切换，请确认筛选条件后重新提问。";
      return;
    }
    version++;
    if (!res.reply) {
      if (res.filters.order) descending = null;
      filters = { ...res.filters };
      tableRows = res.rows;
      ticketView = false;
      resetList();
    }
    answer(res);
    pending.remove();
  } catch (e) {
    if (epoch === chatEpoch) pending.textContent = e.message;
  } finally {
    if (epoch === chatEpoch) {
      busy = false;
      $(".send").disabled = false;
      $("#q").focus({ preventScroll: true });
    }
  }
}
function payload(rows) {
  return { batch: currentBatch, filters, ids: rows.map((r) => r.id), tickets: ticketView };
}
async function download(rows) {
  if (!rows.length) return toast("没有可导出的数据");
  const blob = await api("export", payload(rows)),
    a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `CloudOps_${ticketView ? "催办工单" : "订单明细"}_${rows.length}单_${state.now.slice(0, 10)}.xlsx`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 3000);
  toast(`已导出 ${rows.length} 条记录及分组统计`);
}
async function preview(rows) {
  if (!rows.length) return toast("没有可以催办的订单");
  const groups = await api("preview", payload(rows));
  previewIds = groups.flatMap((g) => g.ids);
  copies = groups.map((g) => g.text);
  if (!previewIds.length) return toast("没有可新增的工单，正常或已建单的订单会自动跳过。");
  dialog(
    "确认催办单",
    `<p>本次将新增 <b>${previewIds.length}</b> 张工单，按 ${groups.length} 家承运商汇总话术。${rows.length > previewIds.length ? "已跳过正常或已建单的订单。" : ""}仅在本机登记，不会自动发送。</p>` +
      groups
        .map(
          (g, i) =>
            `<div class="summary">${carrier(g.carrier)}<span>${g.ids.length} 单</span>${link("copy", icon("copy") + "复制话术", i)}</div><div class="box">${esc(g.text)}</div>`,
        )
        .join(""),
    btn("close", "取消") + btn("confirm", `确认创建 ${previewIds.length} 张工单`, "btn primary"),
  );
}
function detail(r) {
  const msg =
    r.kind === "正常"
      ? "当前快照未命中异常规则。"
      : r.kind === "揽收超时"
        ? "已出库，暂未查到揽收扫描。建议先核对交接记录。"
        : r.kind === "运输停滞"
          ? "物流轨迹长时间未更新，请联系承运商核实中转进度。"
          : "承运商反馈派送异常，请确认异常原因和再次派送安排。";
  const reply = `您好，订单 ${r.id} 的最新记录为“${r.status}”（${r.updated}）。${r.kind === "正常" ? "请留意后续物流信息。" : "具体情况还需要进一步核实，感谢您的耐心等待。"}`;
  copies = [reply, r.note];
  const info = {
    订单号: r.id,
    运单号: r.waybill,
    发货仓: r.warehouse,
    承运商: r.carrier,
    出库时间: r.shipped,
    物流状态: r.status,
    最后更新时间: r.updated,
    数据截止时间: state.now,
  };
  if (r.ticket) Object.assign(info, { 工单编号: r.ticket, 处理状态: r.progress, 登记时间: r.created });
  dialog(
    r.ticket ? "工单详情" : "订单详情",
    `<div class="brief">${pill(r.kind, tones[kinds.indexOf(r.kind)] || "green")}${r.status === "已签收" ? "" : "停留 " + time(r.minutes)}</div><dl class="details">${Object.entries(
      info,
    )
      .map(([k, v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`)
      .join(
        "",
      )}</dl><div class="box">${esc(msg)}</div><div class="summary"><h3>客服回复草稿</h3>${link("copy", "复制回复", 0)}</div><p>${esc(reply)}</p>${r.note ? `<div class="summary"><h3>催办话术</h3>${link("copy", "复制话术", 1)}</div><p>${esc(r.note)}</p>` : ""}${r.ticket ? followupForm(r) : ""}`,
    btn("close", "关闭") +
      (r.ticket
        ? btn("change", r.progress === "已完成" ? "重新打开" : "标记完成", "btn primary", r.id)
        : r.kind === "正常"
          ? ""
          : btn("one", "生成催办单", "btn primary", r.id)),
  );
}
function showFilter() {
  dialog(
    "筛选订单",
    `<label>承运商<select id="carrier">${options(["全部承运商", ...uniq(state.rows, "carrier")], filters.carrier)}</select></label>
  <label>订单类型<select id="kind">${options(ticketView ? ["异常", ...kinds.slice(1)] : ["异常", ...kinds, "正常"], filters.kind)}</select></label>
  <label>出库日期<input type="date" id="day" value="${esc(filters.day || "")}"></label>
  ${ticketView ? "" : `<label>自定义超时时长（小时）<input id="hours" type="number" min="0" max="8760" placeholder="仅适用于揽收超时或运输停滞" value="${filters.hours ?? ""}"></label><p>默认揽收超过 24 小时、运输超过 48 小时。选择具体类型后可以调整。</p>`}`,
    btn("clear", "重置") + btn("apply", "应用筛选", "btn primary"),
  );
}
function importer() {
  dialog(
    "导入订单数据",
    `<h3>选择 Excel 快照</h3><p>请按模板填写首张工作表。每行一票，单号以文本保存，时间精确到分钟，最多 5000 行、4 MB。</p>
  ${btn("choose", icon("cloud-upload") + "选择 .xlsx 文件", "drop")}
  <p>支持待揽收、运输中、派送中、派送异常、已签收。导入成功后切换至新批次，旧批次和工单可以在数据管理中找回。</p><div class="box">仅保存模板中的七列数据。导入批次自动使用本地规则，不会调用外部模型。请使用脱敏样本。</div>`,
    btn("template", icon("file-down") + "下载示例模板") + btn("close", "取消"),
  );
}
async function dataManager() {
  const batches = await api("history");
  dialog(
    "数据管理",
    `<div class="summary"><h3>${currentBatch.startsWith("demo") ? "模拟数据" : "本地导入"} · ${state.rows.length} 单</h3>${link("import", "导入 Excel")}</div><p>当前快照时间为 ${esc(state.now)}。每个批次独立保存订单和工单。模拟数据按本机日期生成，快照不会自动滚动。</p>
  <div class="box">数据保存在本机 %LOCALAPPDATA%\\CloudOps\\orders.db。工作台按快照时间计算超时。</div>
  <div class="summary"><h3>模拟演练</h3>${btn("rehearse", icon("rotate-ccw") + "重新演练", "btn primary")}</div><p>按当前时间新建一批模拟订单和空白工单列表，历史记录仍可找回。</p>
  <div class="summary"><h3>历史批次</h3>${link("batch", "切回今日模拟数据", "")}</div><div id="history">${batches.map((b) => `<div class="history summary"><span>${b.id.startsWith("demo") ? "模拟数据" : "本地导入 · " + esc(b.id.slice(-4))}　${esc(b.created)}</span>${b.id === currentBatch ? "当前使用" : link("batch", "切换", b.id)}</div>`).join("")}</div>`,
    btn("close", "完成", "btn primary"),
  );
}
function help() {
  dialog(
    "工作台使用说明",
    `<h3>查单与追问</h3><p>可以先查“北京仓昨天超过 24 小时没揽收的订单”，再问“其中顺丰的呢”。点击右上角新对话可重置上下文。输入订单号可查看物流状态和回复草稿。</p>
  <h3>异常判断</h3><p>待揽收从出库起严格超过 24 小时，运输中或派送中从最后更新起严格超过 48 小时，派送异常按承运商明确标记。已签收不计异常。时间均按快照计算，未揽收不等于丢件。</p>
  <h3>统计与导出</h3><p>卡片跟随仓库切换，采用默认时限，曲线展示最近 7 天按出库日或建单日分布。列表叠加其他筛选。勾选后仅导出选中行，否则导出筛选后的所有页。工单按订单去重，完成状态只表示人工跟进结束。</p>
  <h3>模型与数据</h3><p>模拟模式可用 DeepSeek 解析查询，模型无权写库。若服务不可用，自动尝试本地规则。订单详情、统计、回复模板和催办话术均由本地程序生成。</p>`,
    btn("close", "知道了", "btn primary"),
  );
}

async function act(name, arg) {
  if (Object.hasOwn(workspaceActions, name)) return workspaceActions[name](arg);
  if (["tickets", "home", "restore", "back", "reply", "batch", "rehearse"].includes(name)) focusChat(false);
  const row = () => tableRows.find((r) => r.id === arg);
  switch (name) {
    case "home":
      if (ticketView) {
        filters = savedOrders || base();
        ticketView = false;
      } else filters = base();
      return refresh();
    case "tickets":
      if (!ticketView) {
        savedOrders = filters;
        filters = base();
        ticketView = true;
      }
      progress = "";
      return refresh();
    case "progress":
      progress = arg;
      return refresh();
    case "data":
      return dataManager();
    case "rehearse": {
      const data = await api("rehearse", {});
      modal.close();
      await load(data.batch);
      toast("已创建全新的模拟批次");
      return;
    }
    case "batch":
      modal.close();
      return load(arg);
    case "help":
      return help();
    case "import":
      return importer();
    case "choose":
      $("#upload").click();
      return;
    case "template": {
      const a = document.createElement("a");
      a.href = "/api/template";
      a.download = "云仓订单导入模板.xlsx";
      a.click();
      return;
    }
    case "new":
      welcome();
      if (innerWidth <= 820) body.classList.add("libraryHidden");
      $("#findChat").value = "";
      renderThreads();
      $("#q").focus({ preventScroll: true });
      ticketView = false;
      filters = base();
      return refresh();
    case "close":
      modal.close();
      return;
    case "metric":
    case "tab":
      filters = { warehouse: filters.warehouse, kind: ticketView && arg === "全部" ? "异常" : arg };
      progress = "";
      return refresh();
    case "clear":
      modal.close();
      filters = base();
      progress = "";
      return refresh();
    case "drop":
      delete filters[arg];
      if (arg === "order") for (const k of ["limit", "measure", "each"]) delete filters[k];
      if (arg === "kind") {
        filters.kind = "异常";
        delete filters.hours;
      }
      return refresh();
    case "filter":
      return showFilter();
    case "apply": {
      const h = $("#hours")?.value,
        kind = $("#kind").value;
      if (
        h &&
        (!Number.isInteger(Number(h)) ||
          Number(h) < 0 ||
          Number(h) > 8760 ||
          !kinds.slice(1, 3).includes(kind))
      )
        return toast("请选择揽收超时或运输停滞，并输入 0 至 8760 的整数小时。");
      filters = { warehouse: filters.warehouse, kind };
      if ($("#carrier").selectedIndex) filters.carrier = $("#carrier").value;
      if ($("#day").value) filters.day = $("#day").value;
      if (h) filters.hours = Number(h);
      modal.close();
      return refresh();
    }
    case "sort":
      descending = descending === null ? true : descending ? false : null;
      page = 1;
      draw();
      return;
    case "page":
      page = Number(arg);
      draw();
      return;
    case "prev":
      page--;
      draw();
      return;
    case "next":
      page++;
      draw();
      return;
    case "selectAll":
      selected = new Set(list.map((r) => r.id));
      draw();
      return;
    case "none":
      selected.clear();
      draw();
      return;
    case "preview":
      return preview(picked());
    case "one":
      return preview([row()]);
    case "detail":
      return detail(row());
    case "confirm": {
      const req = payload(list.filter((r) => previewIds.includes(r.id)));
      const result = await api("tickets", req);
      modal.close();
      await load(currentBatch, false);
      toast(`已创建 ${result.count} 张工单，可在「催办工单」中跟进`);
      return;
    }
    case "change": {
      const r = row();
      await api("progress", { batch: currentBatch, ticket: r.ticket, done: r.progress !== "已完成" });
      modal.close();
      await load(currentBatch, false);
      toast("工单状态已更新");
      return;
    }
    case "copy":
      await navigator.clipboard.writeText(copies[arg]);
      toast("已复制");
      return;
    case "prompt":
      return ask(arg);
    case "alternative":
      filters = { ...results[arg].filters };
      ticketView = false;
      await refresh();
      return ask(results[arg].analysis.suggest);
    case "export":
      return download(picked());
    case "trace":
      return trace(results[arg]);
    case "reply":
    case "answerPreview":
    case "answerExport":
    case "restore": {
      ticketView = false;
      filters = { ...results[arg].filters };
      if (filters.order) descending = null;
      await refresh();
      if (name === "reply") return detail(list[0]);
      if (name === "answerPreview") return preview(list);
      if (name === "answerExport") return download(list);
      if (window.innerWidth <= 1060) $("#title").scrollIntoView();
      return;
    }
  }
}
document.addEventListener("click", async (e) => {
  const button = e.target.closest("[data-do]");
  if (!button || button.disabled) return;
  button.disabled = true;
  try {
    await act(button.dataset.do, button.dataset.arg || "");
  } catch (err) {
    toast(err.message);
  } finally {
    button.disabled = false;
  }
});
$("#upload").onchange = async (e) => {
  const file = e.target.files[0];
  e.target.value = "";
  if (!file) return;
  if (file.size > 4000000 || !file.name.toLowerCase().endsWith(".xlsx"))
    return toast("请选择不超过 4 MB 的 .xlsx 文件。");
  try {
    const created = await api("import", file, true);
    modal.close();
    await load(created.batch);
    toast(`已导入 ${state.rows.length} 条订单，当前使用本地规则`);
  } catch (err) {
    toast(err.message);
  }
};
$("#search").oninput = () => {
  page = 1;
  selected.clear();
  draw();
};
$("#warehouse").onchange = (e) => {
  if (e.target.selectedIndex) filters.warehouse = e.target.value;
  else delete filters.warehouse;
  refresh().catch((e) => toast(e.message));
};
$("#model").onchange = syncMode;
document.addEventListener("change", (e) => {
  const el = e.target;
  if (el.id === "size") {
    size = Number(el.value);
    page = 1;
    draw();
  }
  if (el.type === "checkbox") {
    const ids =
      el.id === "pageAll" ? list.slice((page - 1) * size, page * size).map((r) => r.id) : [el.dataset.id];
    ids.forEach((id) => (el.checked ? selected.add(id) : selected.delete(id)));
    draw();
  }
});
$("#ask").onsubmit = (e) => {
  e.preventDefault();
  ask($("#q").value);
};
$("#q").onkeydown = (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    $("#ask").requestSubmit();
  }
};

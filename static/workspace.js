"use strict";
let currentThread = "",
  threads = [],
  accountName = "",
  creating = false;
const body = document.body;
const prefKey = "cloudops-style-v2";
const colors = [
  ["海湾蓝", "#315ff4"],
  ["松石绿", "#00856c"],
  ["鸢尾紫", "#7651d9"],
  ["落日橙", "#c75124"],
  ["莓果红", "#c43e77"],
];
const prefs = JSON.parse(localStorage.getItem(prefKey) || '{"mode":"light","accent":0,"shade":36}');
const systemMode = matchMedia("(prefers-color-scheme: dark)");
function paint() {
  const dark = prefs.mode === "dark" || (prefs.mode === "system" && systemMode.matches);
  body.dataset.theme = dark ? "dark" : "light";
  body.style.setProperty("--accent", colors[prefs.accent][1]);
  body.style.setProperty("--shade", String(prefs.shade / 100));
  body.classList.toggle("photo", !!prefs.image);
  body.style.setProperty("--wall", prefs.image ? `url("${prefs.image}")` : "none");
}
function remember() {
  try {
    localStorage.setItem(prefKey, JSON.stringify(prefs));
    paint();
  } catch (e) {
    Object.assign(prefs, JSON.parse(localStorage.getItem(prefKey) || "{}"));
    delete prefs.image;
    paint();
    toast("浏览器存储空间不足，请换一张小图。");
  }
}
systemMode.onchange = paint;
paint();

function gate(setup) {
  creating = setup;
  $("#gate").hidden = false;
  $("#gateTitle").textContent = setup ? "创建本机账号" : "欢迎回来";
  $("#gateHint").textContent = setup
    ? "首次使用，请设置此工作区的登录凭据。"
    : "登录 CloudOps，继续处理云仓异常。";
  $("#repeatLabel").hidden = !setup;
  $("#repeatPwd").required = setup;
  $("#loginBtn").innerHTML = (setup ? "创建账号并进入" : "登录工作台") + icon("arrow-right");
  $("#loginPwd").autocomplete = setup ? "new-password" : "current-password";
}
async function enter(name) {
  accountName = name;
  $(".avatar").textContent = Array.from(name)[0].toUpperCase();
  if (
    !currentBatch &&
    sessionStorage.demoDate === new Date().toDateString() &&
    sessionStorage.demoBatch?.startsWith("demo-") &&
    !sessionStorage.demoBatch.startsWith("demo-v1-")
  )
    currentBatch = sessionStorage.demoBatch;
  try {
    await load(currentBatch);
  } catch (e) {
    if (!currentBatch) throw e;
    await load("");
  }
  $("#signin").reset();
  body.classList.remove("locked");
  $("#gate").hidden = true;
}
$("#signin").onsubmit = async (e) => {
  e.preventDefault();
  const password = $("#loginPwd").value;
  if (creating && password !== $("#repeatPwd").value) {
    $("#authError").textContent = "两次密码输入不一致。";
    return;
  }
  $("#loginBtn").disabled = true;
  $("#authError").textContent = "";
  try {
    const res = await api(creating ? "setup" : "login", {
      username: $("#loginName").value.trim(),
      password,
    });
    await enter(res.username);
  } catch (err) {
    $("#authError").textContent = err.message;
  } finally {
    $("#loginBtn").disabled = false;
  }
};
$("#showPwd").onclick = () => {
  const input = $("#loginPwd"),
    show = input.type === "password";
  input.type = show ? "text" : "password";
  $("#showPwd").title = show ? "隐藏密码" : "显示密码";
  $("#showPwd").innerHTML = icon(show ? "eye-off" : "eye");
};
function theme() {
  dialog(
    "外观设置",
    `<h3>显示模式</h3><div class="modes">${[
      ["light", "sun", "浅色"],
      ["dark", "moon", "深色"],
      ["system", "monitor", "跟随系统"],
    ]
      .map(([mode, i, title]) =>
        btn("mode", icon(i) + title, "btn " + (mode === prefs.mode ? "chosen" : ""), mode),
      )
      .join("")}</div>
    <h3>主题色</h3><div class="modes tones">${colors.map(([title, c], i) => btn("accent", `<span style="background:${c}">${prefs.accent === i ? icon("check") : ""}</span>${title}`, "tone", i)).join("")}</div>
    <h3>工作区背景</h3><p>图片保存在此浏览器内，支持 JPG、PNG 和 WebP，最大 10 MB。</p>
    <div id="backdrop">${btn("pickImage", icon("image") + (prefs.image ? "更换图片" : "上传图片"))}${prefs.image ? btn("removeImage", "移除图片") : ""}</div>
    ${prefs.image ? `<label>背景遮罩　<span id="shadeText">${prefs.shade}%</span><input type="range" id="opacity" min="0" max="90" value="${prefs.shade}"></label>` : ""}
    <p>更改自动保存到当前浏览器。</p>`,
    link("defaultTheme", "恢复默认") + "<span class='space'></span>" + btn("close", "完成", "btn primary"),
  );
  if ($("#opacity"))
    $("#opacity").oninput = (e) => {
      prefs.shade = Number(e.target.value);
      $("#shadeText").textContent = prefs.shade + "%";
      remember();
    };
}
$("#wallpaper").onchange = async (e) => {
  const file = e.target.files[0];
  e.target.value = "";
  if (!file) return;
  if (!["image/jpeg", "image/png", "image/webp"].includes(file.type) || file.size > 10 * 1024 ** 2)
    return toast("请选择 10 MB 内的 JPG、PNG 或 WebP 图片。");
  try {
    const img = await createImageBitmap(file);
    const canvas = document.createElement("canvas"),
      scale = Math.min(1, 1920 / Math.max(img.width, img.height));
    canvas.width = Math.max(1, Math.round(img.width * scale));
    canvas.height = Math.max(1, Math.round(img.height * scale));
    const ctx = canvas.getContext("2d");
    ctx.fillStyle = "#edf2fb";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
    img.close();
    prefs.image = canvas.toDataURL("image/jpeg", 0.83);
    remember();
    theme();
  } catch (err) {
    toast("图片无法读取，请更换后重试。");
  }
};
function focusChat(on) {
  body.classList.toggle("focused", on);
  body.classList.remove("libraryHidden");
  $("#conversation").classList.toggle("active", on);
  $("#home").classList.toggle("active", !on && !ticketView);
  $("#tickets").classList.toggle("active", !on && ticketView);
  if (!on) $("#threadTitle").textContent = "AI 云仓助手";
  requestAnimationFrame(() => (chat.scrollTop = chat.scrollHeight));
  if (on) {
    window.scrollTo(0, 0);
    chat.scrollTop = chat.scrollHeight;
  }
}
function toolDetails(res) {
  const info = res.trace;
  if (!info) return "";
  const metrics = [
    info.tool,
    info.elapsed_ms != null ? info.elapsed_ms + " ms" : "",
    info.tokens ? info.tokens + " tokens" : "",
  ]
    .filter(Boolean)
    .join(" · ");
  const blocks = [
    ["上一轮条件", info.previous],
    ["模型返回的工具参数", info.arguments],
    ["本地明确识别", info.explicit],
    ["校验后执行", res.filters],
  ];
  return `<details class="toolTrace"><summary>${esc(metrics || "本地参数")} · 查看参数</summary>${blocks
    .filter(([, v]) => v)
    .map(([k, v]) => `<b>${k}</b><pre>${esc(JSON.stringify(v, null, 2))}</pre>`)
    .join("")}</details>`;
}
function renderThreads() {
  const keyword = $("#findChat").value.toLowerCase();
  const filtered = threads.filter((t) => t.title.toLowerCase().includes(keyword));
  let last = "";
  $("#threads").innerHTML =
    filtered
      .map((t) => {
        const day = t.updated.slice(0, 10);
        const header = last === day ? "" : `<div class="threadDate">${day}</div>`;
        last = day;
        return (
          header +
          `<div class="thread ${t.id === currentThread ? "chosen" : ""}">
       ${btn("resume", `<span>${esc(t.title)}</span><small>${t.updated.slice(11, 16)}　${t.batch.startsWith("local-") ? "导入" : "模拟"} · ${t.n} 轮</small>`, "openChat", t.id)}
       <button class="icon" title="管理对话" data-do="manageChat" data-arg="${t.id}">${icon("ellipsis")}</button>
    </div>`
        );
      })
      .join("") || `<p class="muted">${keyword ? "没有匹配的对话" : "发送问题后，对话将保存在这里。"}</p>`;
  const active = threads.find((t) => t.id === currentThread);
  $("#threadTitle").textContent =
    active && body.classList.contains("focused") ? active.title : "AI 云仓助手";
}
$("#findChat").oninput = renderThreads;
async function updateThreads() {
  threads = await api("chats");
  renderThreads();
}
async function resume(id) {
  if (busy) return toast("请等正在查询的订单返回。");
  const data = await api("chats/" + id);
  if (data.batch !== currentBatch) await load(data.batch);
  else welcome();
  currentThread = id;
  chat.innerHTML = "";
  ticketView = false;
  for (const t of data.turns) {
    message(esc(t.question), "me");
    answer(t.answer);
  }
  filters = { ...data.turns.at(-1).answer.filters };
  await refresh();
  renderThreads();
  if (innerWidth <= 820) body.classList.add("libraryHidden");
  chat.scrollTop = chat.scrollHeight;
}
function followupForm(r) {
  return `<div class="note"><h3>跟进记录</h3><textarea id="remark" maxlength="500" rows="2" placeholder="例如，网点已核对交接单，预计下午补扫"></textarea>
    ${btn("remark", "添加记录", "btn", r.id)}
    ${(r.followups || []).map((log) => `<p><small>${esc(log.author)}　${esc(log.created)}</small><br>${esc(log.body)}</p>`).join("")}</div>`;
}
const workspaceActions = {
  theme,
  mode: (v) => {
    prefs.mode = v;
    remember();
    theme();
  },
  accent: (v) => {
    prefs.accent = Number(v);
    remember();
    theme();
  },
  defaultTheme: () => {
    delete prefs.image;
    Object.assign(prefs, { mode: "light", accent: 0, shade: 36 });
    remember();
    theme();
  },
  pickImage: () => $("#wallpaper").click(),
  removeImage: () => {
    delete prefs.image;
    remember();
    theme();
  },
  profile: () =>
    dialog(
      "账号设置",
      `<h3>${esc(accountName)}</h3><p>本机工作区管理员 · 登录有效期 12 小时</p>
  <label>原密码<input type="password" autocomplete="current-password" id="old"></label><label>新密码<input type="password" maxlength="128" autocomplete="new-password" id="nextPass" placeholder="至少 8 位"></label><label>确认新密码<input type="password" id="confirmPass" autocomplete="new-password"></label>`,
      link("logout", icon("log-out") + "退出登录") +
        "<span class='space'></span>" +
        btn("close", "取消") +
        btn("password", "修改密码", "btn primary"),
    ),
  password: async () => {
    const password = $("#old").value,
      new_password = $("#nextPass").value;
    if (new_password.length < 8 || password.length < 8) return toast("密码至少需要 8 位。");
    if (new_password !== $("#confirmPass").value) return toast("两次密码不一致。");
    await api("password", { password, new_password });
    modal.close();
    toast("已更新密码，其他登录已失效。");
  },
  logout: async () => {
    await api("logout", {});
    localStorage.setItem("cloudOpsLogout", String(Date.now()));
    location.reload();
  },
  history: async () => {
    if (body.classList.contains("focused")) body.classList.toggle("libraryHidden");
    else focusChat(true);
    await updateThreads();
  },
  back: () => {
    focusChat(false);
    renderThreads();
  },
  resume,
  manageChat: (id) => {
    const item = threads.find((t) => t.id === id);
    dialog(
      "管理对话",
      `<label>标题<input id="threadName" maxlength="64" value="${esc(item.title)}"></label><p>本对话共 ${item.n} 轮。删除对话不影响订单或工单。</p>`,
      link("askDelete", icon("trash-2") + "删除对话", id) +
        "<span class='space'></span>" +
        btn("close", "取消") +
        btn("renameChat", "保存", "btn primary", id),
    );
  },
  renameChat: async (id) => {
    await api("chats/" + id, { title: $("#threadName").value });
    modal.close();
    await updateThreads();
  },
  askDelete: (id) =>
    dialog(
      "删除这段对话？",
      "该对话的所有问答将从历史中移除，无法撤销。",
      btn("close", "取消") + btn("deleteChat", "确认删除", "btn primary", id),
    ),
  deleteChat: async (id) => {
    await api("chats/" + id, { delete: true });
    modal.close();
    if (currentThread === id) await act("new", "");
    await updateThreads();
  },
  remark: async (id) => {
    const comment = $("#remark").value.trim(),
      ticket = tableRows.find((r) => r.id === id).ticket;
    if (!comment) return toast("请先填写处理情况。");
    await api("progress", { batch: currentBatch, ticket, comment });
    await load(currentBatch, false);
    detail(tableRows.find((r) => r.id === id));
    modal.scrollTop = modal.scrollHeight;
  },
};
window.addEventListener("storage", e => {
  if(e.key==="cloudOpsLogout"&&accountName)location.reload();
});
async function startWorkspace() {
  const status = await api("account");
  if (status.username) await enter(status.username);
  else gate(status.setup);
}
startWorkspace().catch((e) => {
  gate(false);
  $("#authError").textContent = e.message;
});

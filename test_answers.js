// node test_answers.js — exercise the browser message renderer without a server.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const chat = {
  children: [],
  append(node) {
    this.children.push(node);
  },
};
const document = {
  querySelector: (selector) => (selector === "#chat" ? chat : {}),
  querySelectorAll: () => [],
  addEventListener() {},
  createElement: () => ({}),
};
const browser = { document, localStorage: {} };
vm.runInNewContext(fs.readFileSync(__dirname + "/static/app.js", "utf8"), browser);
const res = {
  filters: { days: 3, warehouses: ["北京仓", "上海仓"], kind: "异常", group: "warehouse", stat: "均值" },
  rows: [
    { carrier: "中通快递", kind: "揽收超时" },
    { carrier: "圆通速递", kind: "运输停滞" },
  ],
  source: "本地规则",
  analysis: {
    summary: "上海仓比北京仓平均多 2 小时 00 分。",
    chart: { 上海仓: 32, 北京仓: 30 },
    unit: "小时",
  },
};
function check(data, expected) {
  const before = chat.children.length;
  browser.answer(data);
  assert.ok(chat.children.length > before);
  assert.match(chat.children[before].innerHTML, expected);
}
check(res, /上海仓比北京仓平均多/);
check({ ...res, stats: { count: 29 } }, /历史查询/);
check({ ...res, rows: [], analysis: {} }, /请核对筛选条件/);
check({ reply: "等待揽收扫描" }, /等待揽收扫描/);
console.log("Answer cards OK");

// 대시보드(docs/index.html) 실행 점검. Node.js 표준 기능만 쓴다(추가 설치 불필요).
// 사용법: node tests/dashboard_dom_check.js <index.html> [broken]
//   - 파일 안의 인라인 스크립트를 작은 가짜 DOM·Canvas 위에서 실제로 실행한다.
//   - 모든 전장·금리환경을 돌며 순위표·차트(선형/로그)·정렬·값 상자·범례·예측 카드를 점검한다.
//   - broken: 내장 자료를 일부러 망가뜨려 '준비 중' 표시에 멈추지 않고 오류를 보이는지 점검한다.
// 결과는 JSON 한 줄(stdout). ok=false 이면 errors 에 이유가 있다.
"use strict";
const fs = require("fs");
const vm = require("vm");

const file = process.argv[2];
const broken = process.argv[3] === "broken";
const html = fs.readFileSync(file, "utf8");
const errors = [];
const fail = m => errors.push(m);

/* ---------------- 가짜 DOM ---------------- */
function makeCtx2d(rec) {
  const ctx = { _dash: [] };
  const numeric = ["moveTo", "lineTo", "fillText", "arc", "rect", "clearRect", "setTransform", "strokeText", "fillRect"];
  numeric.forEach(name => {
    ctx[name] = (...args) => {
      rec.calls[name] = (rec.calls[name] || 0) + 1;
      args.forEach(a => { if (typeof a === "number" && !Number.isFinite(a)) rec.bad.push(`${name}(${args.join(",")})`); });
      if (name === "fillText") rec.texts.push(String(args[0]));
    };
  });
  ["beginPath", "stroke", "fill", "save", "restore", "clip", "closePath"].forEach(n => {
    ctx[n] = () => { rec.calls[n] = (rec.calls[n] || 0) + 1; };
  });
  ctx.setLineDash = d => { ctx._dash = d; };
  ctx.measureText = t => ({ width: String(t).length * 6 });
  return ctx;
}
class El {
  constructor(tag, id) {
    this.tagName = (tag || "div").toUpperCase(); this.id = id || ""; this.children = []; this.parent = null;
    this.attrs = {}; this.listeners = {}; this.style = {}; this.className = ""; this.hidden = false;
    this._html = ""; this._text = ""; this.type = "";
    if (this.tagName === "CANVAS") {
      this.width = 300; this.height = 150; this.rec = { calls: {}, bad: [], texts: [] };
      this._ctx = makeCtx2d(this.rec);
    }
  }
  set innerHTML(v) { this._html = String(v); this.children.forEach(c => { c.parent = null; }); this.children = []; this._text = ""; }
  get innerHTML() { return this._html; }
  set textContent(v) { this._text = String(v); this._html = ""; this.children = []; }
  get textContent() { return this._text + this.children.map(c => c.textContent).join(""); }
  appendChild(c) { c.parent = this; this.children.push(c); return c; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  addEventListener(t, f) { (this.listeners[t] = this.listeners[t] || []).push(f); }
  removeEventListener() {}
  dispatch(t, ev) { (this.listeners[t] || []).forEach(f => f(Object.assign({ target: this, preventDefault() {} }, ev || {}))); }
  querySelectorAll(sel) {
    const tag = sel.toUpperCase(), out = [];
    const walk = n => n.children.forEach(c => { if (c.tagName === tag) out.push(c); walk(c); });
    walk(this); return out;
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  closest() { return null; }
  getContext(k) { return k === "2d" && this._ctx ? this._ctx : null; }
  getBoundingClientRect() { return { left: 0, top: 0, width: 480, height: 300 }; }
  get clientWidth() { return this.className === "plot" ? 480 : 0; }
  get clientHeight() { return this.className === "plot" ? 300 : 0; }
  get offsetWidth() { return 150; }
}
const byId = {};
const docEl = new El("html");
const body = new El("body");
const docListeners = {};
const document = {
  documentElement: docEl, body,
  getElementById(id) { return byId[id] || (byId[id] = new El("div", id)); },
  createElement(t) { return new El(t); },
  addEventListener(t, f) { (docListeners[t] = docListeners[t] || []).push(f); },
};

/* ---------------- 스크립트 추출 ---------------- */
if (/<script[^>]*\bsrc\s*=/i.test(html)) fail("외부 스크립트(src) 태그가 있다");
if (/<link[^>]*\bhref\s*=\s*["']?(https?:)?\/\//i.test(html)) fail("외부 link 태그가 있다");
const blocks = [...html.matchAll(/<script([^>]*)>([\s\S]*?)<\/script>/gi)];
const jsonBlock = blocks.find(b => /type\s*=\s*["']application\/json["']/i.test(b[1]) && /id\s*=\s*["']rr-data["']/.test(b[1]));
if (!jsonBlock) fail("내장 자료 블록(rr-data)이 없다");
const codeBlocks = blocks.filter(b => !/type\s*=/i.test(b[1])).map(b => b[2]);
if (codeBlocks.length < 2) fail("실행 스크립트 블록이 부족하다");
const dataEl = document.getElementById("rr-data");
dataEl._text = jsonBlock ? (broken ? jsonBlock[2].slice(0, Math.floor(jsonBlock[2].length / 2)) : jsonBlock[2]) : "";
const status = document.getElementById("status");
status._text = "대시보드를 준비하는 중…"; status.className = "status";
document.getElementById("themeBtn").tagName = "BUTTON";

/* ---------------- 실행 환경 ---------------- */
const winListeners = {};
const ctx = {
  document, console: { log() {}, error() {}, warn() {} }, Intl, JSON, Math, Number, String, Array, Object, Set, Map,
  Error, isFinite, setTimeout: (f) => 0, clearTimeout() {}, requestAnimationFrame: f => 0,
  getComputedStyle: () => ({ getPropertyValue: () => "#123456", fontFamily: "sans-serif" }),
  localStorage: { _s: {}, getItem(k) { return this._s[k] || null; }, setItem(k, v) { this._s[k] = String(v); } },
  matchMedia: () => ({ matches: false }), devicePixelRatio: 2,
  ResizeObserver: class { constructor(cb) { this.cb = cb; } observe() {} disconnect() {} },
  addEventListener(t, f) { (winListeners[t] = winListeners[t] || []).push(f); },
};
ctx.window = ctx;
vm.createContext(ctx);

for (const [i, src] of codeBlocks.entries()) {
  let script;
  try { script = new vm.Script(src, { filename: `inline-script-${i}.js` }); }
  catch (e) { fail(`구문 오류(스크립트 ${i}): ${e.message}`); continue; }
  try { script.runInContext(ctx); }
  catch (e) {   // 브라우저처럼 window 'error' 처리기에 넘긴 뒤 다음 스크립트를 계속 실행
    (winListeners.error || []).forEach(f => f({ message: String(e && e.message || e), lineno: 0 }));
    if (!broken) fail(`실행 오류(스크립트 ${i}): ${e && e.stack || e}`);
  }
}

const out = { ok: false, errors, runs: [], statusText: status.textContent, statusHidden: !!status.hidden,
              statusClass: status.className };

if (broken) {
  if (ctx.__rrReady) fail("망가진 자료인데 준비 완료로 표시했다");
  if (status.hidden) fail("망가진 자료인데 상태 표시를 숨겼다");
  if (!/표시하지 못했다/.test(status.textContent)) fail("오류 안내가 상태 표시에 나오지 않았다: " + status.textContent);
  if (/준비하는 중/.test(status.textContent)) fail("'준비하는 중' 표시에 멈췄다");
  out.ok = errors.length === 0;
  process.stdout.write(JSON.stringify(out) + "\n");
  process.exit(0);
}

/* ---------------- 정상 동작 점검 ---------------- */
const RR = ctx.RR;
if (!ctx.__rrReady) fail("__rrReady 가 참이 아니다");
if (!status.hidden) fail("상태 표시가 숨겨지지 않았다: " + status.textContent);
if (ctx.__rrSectionErrors) fail(`구역 오류 ${ctx.__rrSectionErrors}건`);

function checkChart(c, label, minSegments) {
  if (!c) { fail(`${label}: 차트가 없다`); return; }
  const canvas = c.canvas;
  if (!canvas.rec.calls.lineTo || canvas.rec.calls.lineTo < minSegments) fail(`${label}: 선이 그려지지 않았다(lineTo ${canvas.rec.calls.lineTo || 0})`);
  if (canvas.rec.bad.length) fail(`${label}: 유한하지 않은 좌표 ${canvas.rec.bad.slice(0, 3).join(" ")}`);
  if (canvas.width !== 960 || canvas.height !== 600) fail(`${label}: 고해상도 배율이 맞지 않다(${canvas.width}x${canvas.height})`);
  canvas.rec.calls = {}; canvas.rec.bad = []; canvas.rec.texts = [];
}

if (RR) {
  // 전장·금리환경 단추(위임 처리기)를 실제로 눌러 본다
  const fieldTabs = document.getElementById("fieldTabs"), rateTabs = document.getElementById("rateTabs");
  for (const run of RR.data.runs) {
    const fakeBtn = attr => ({ closest: () => ({ getAttribute: k => attr[k] }) });
    fieldTabs.dispatch("click", { target: fakeBtn({ "data-field": run.asset }) });
    rateTabs.dispatch("click", { target: fakeBtn({ "data-rate": String(run.borrow_rate) }) });
    const st = RR.state;
    const info = { folder: run.folder, asset: run.asset, rate: run.borrow_rate };
    if (st.field !== run.asset || st.rate !== run.borrow_rate) { fail(`${run.folder}: 단추로 선택되지 않았다`); continue; }
    const table = document.getElementById("rankTable").innerHTML;
    info.rows = (table.match(/<tr>/g) || []).length - 1;
    if (info.rows !== run.ranking.length) fail(`${run.folder}: 순위표 행 ${info.rows} ≠ ${run.ranking.length}`);
    if (!document.getElementById("meta").textContent.includes(run.run_id)) fail(`${run.folder}: 설명에 실행 ID 없음`);
    const preds = document.getElementById("preds").innerHTML;
    if (!preds.includes("실제 결과")) fail(`${run.folder}: 예측 vs 실제 카드 없음`);
    info.predictions = run.predictions.length;
    if (run.predictions.length && !run.predictions.every(p => preds.includes(p.text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;"))))
      fail(`${run.folder}: 예측 문장이 카드에 다 나오지 않았다`);
    if (run.monthly) {
      const n = run.monthly.dates.length;
      checkChart(RR.charts.nw, `${run.folder} 순자산(선형)`, n);
      checkChart(RR.charts.dd, `${run.folder} 낙폭`, n);
      // 로그 눈금
      document.getElementById("logBtn").dispatch("click");
      if (!RR.state.log) fail("로그 단추가 동작하지 않았다");
      checkChart(RR.charts.nw, `${run.folder} 순자산(로그)`, n);
      document.getElementById("linBtn").dispatch("click");
      if (RR.state.log) fail("선형 단추가 동작하지 않았다");
      // 값 상자(십자선): 마지막 달 + 터치 위치
      const c = RR.charts.nw;
      c.setHoverIndex(n - 1);
      if (c.tip.hidden) fail(`${run.folder}: 값 상자가 열리지 않았다`);
      const rows = c.tip.children.length - 1;
      if (rows !== run.ranking.length) fail(`${run.folder}: 값 상자 행 ${rows} ≠ ${run.ranking.length}`);
      c.canvas.dispatch("pointerdown", { clientX: 200, pointerType: "touch" });
      if (c.hover === null) fail(`${run.folder}: 터치로 십자선이 움직이지 않았다`);
      c.canvas.dispatch("pointerleave", { pointerType: "touch" });
      if (c.hover === null) fail(`${run.folder}: 터치 뗀 뒤 값 상자가 바로 사라졌다`);
      c.canvas.dispatch("keydown", { key: "ArrowLeft" });
      c.canvas.dispatch("pointerleave", { pointerType: "mouse" });
      if (c.hover !== null) fail(`${run.folder}: 마우스가 나간 뒤 값 상자가 남았다`);
      checkChart(c, `${run.folder} 값 상자 후`, 1);
      info.months = n;
      info.legend = c.legend.children.length;
      if (info.legend !== run.ranking.length) fail(`${run.folder}: 범례 ${info.legend} ≠ ${run.ranking.length}`);
    } else {
      if (!document.getElementById("nwBox").innerHTML.includes("월별 기록")) fail(`${run.folder}: 월별 기록 없음 안내가 없다`);
    }
    out.runs.push(info);
  }
  // 정렬: 모든 열을 오름·내림으로 눌러 순서가 맞는지 확인
  RR.select(RR.data.runs[RR.data.runs.length - 1].asset, RR.data.runs[RR.data.runs.length - 1].borrow_rate);
  const table = document.getElementById("rankTable");
  for (const key of ["rank", "short", "final_nw", "cagr", "irr", "mdd", "avg_rr"]) {
    for (let k = 0; k < 2; k++) {
      table.dispatch("click", { target: { closest: () => ({ getAttribute: () => key }) } });
      const dir = RR.state.sortDir, rows = RR.sortedRows();
      const vals = rows.map(r => key === "short" ? r.short :
        ((key === "final_nw" || key === "irr") && r.status !== "alive") ? null : r[key]);
      const present = vals.filter(v => v !== null && v !== undefined);
      if (vals.slice(present.length).some(v => v !== null && v !== undefined)) fail(`정렬 ${key}: 빈 값이 맨 아래가 아니다`);
      for (let i = 1; i < present.length; i++) {
        const c = typeof present[i] === "string" ? present[i - 1].localeCompare(present[i], "ko") : present[i - 1] - present[i];
        if (dir * c > 0) { fail(`정렬 ${key} ${dir > 0 ? "오름" : "내림"}차순이 어긋났다`); break; }
      }
      if (!table.innerHTML.includes(`data-key="${key}" tabindex="0" aria-sort="${dir > 0 ? "ascending" : "descending"}"`))
        fail(`정렬 ${key}: 표시 화살표가 없다`);
    }
  }
  // 범례로 용사 하나 숨기기 → 두 차트에 함께 반영, 다시 켜기
  const withMonthly = RR.data.runs.find(r => r.monthly);
  if (withMonthly) {
    RR.select(withMonthly.asset, withMonthly.borrow_rate);
    const btn = RR.charts.nw.legend.children[0];
    btn.dispatch("click");
    const name = Object.keys(RR.state.hidden)[0];
    if (!name) fail("범례 단추로 숨기지 못했다");
    if (RR.charts.dd.legend.children[0].getAttribute("aria-pressed") !== "false") fail("다른 차트 범례에 숨김이 반영되지 않았다");
    checkChart(RR.charts.nw, "범례 숨김 후", 1);
    btn.dispatch("click");
    if (Object.keys(RR.state.hidden).length) fail("범례 단추로 다시 켜지 못했다");
  }
  // 테마 전환
  document.getElementById("themeBtn").dispatch("click");
  if (docEl.getAttribute("data-theme") !== "dark") fail("다크 테마로 바뀌지 않았다");
  document.getElementById("themeBtn").dispatch("click");
  if (ctx.__rrSectionErrors) fail(`조작 중 구역 오류 ${ctx.__rrSectionErrors}건`);
} else fail("window.RR 이 없다");

const allText = html;
for (const w of ["라운드", "Round"]) if (allText.includes(w)) fail(`금지 표현 '${w}' 이 있다`);
out.ok = errors.length === 0;
process.stdout.write(JSON.stringify(out) + "\n");

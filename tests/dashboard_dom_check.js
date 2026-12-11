// 대시보드(docs/index.html) 실행 점검. Node.js 표준 기능만 쓴다(추가 설치 불필요).
// 사용법: node tests/dashboard_dom_check.js <index.html> [broken|nostorage]
//   - 파일 안의 인라인 스크립트를 작은 가짜 DOM·Canvas 위에서 실제로 실행한다.
//   - 모든 전장·금리환경을 돌며 순위표·차트(선형/로그)·정렬·값 상자·범례·예측 카드·전장 소감 카드를 점검한다.
//   - 금리 0%·v1.0 결과가 없는지, 구역 순서(예측 → 차트 → 순위표)가 맞는지 확인한다.
//   - 전장 소감: localStorage 자동 저장·탭 이동 후 유지·기본값(docs/reflections.json)·클립보드 복사(대체 경로 포함).
//   - v2.0: 거치식 자료(RR.data.decum)가 있으면 「적립식 / 거치식」 단추로 바꿔 거치식 전장·금리환경도 모두 점검한다.
//   - broken: 내장 자료를 일부러 망가뜨려 '준비 중' 표시에 멈추지 않고 오류를 보이는지 점검한다.
//   - nostorage: localStorage 접근이 처음부터 막힌 브라우저에서도 오류 없이 동작하는지 점검한다.
// 결과는 JSON 한 줄(stdout). ok=false 이면 errors 에 이유가 있다.
"use strict";
const fs = require("fs");
const vm = require("vm");

const file = process.argv[2];
const broken = process.argv[3] === "broken";
const noStorage = process.argv[3] === "nostorage";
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
  removeChild(c) { this.children = this.children.filter(x => x !== c); c.parent = null; return c; }
  get parentNode() { return this.parent; }
  select() { this._selected = true; }
  setSelectionRange() {}
  focus() {}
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
// 클립보드: mode ok = navigator.clipboard 성공, reject = 거부, none = API 없음(file://·옛 브라우저)
const clip = { mode: "ok", written: [], legacy: [], execOk: true };
const document = {
  documentElement: docEl, body,
  getElementById(id) { return byId[id] || (byId[id] = new El("div", id)); },
  createElement(t) { return new El(t); },
  addEventListener(t, f) { (docListeners[t] = docListeners[t] || []).push(f); },
  execCommand(cmd) {             // 선택된 임시 textarea 의 값을 복사한 것으로 친다
    const ta = body.children[body.children.length - 1];
    if (cmd !== "copy" || !ta || ta.tagName !== "TEXTAREA" || !ta._selected) return false;
    if (clip.execOk) clip.legacy.push(ta.value);
    return clip.execOk;
  },
};
// localStorage: blocked 이면 모든 접근에서 예외(사생활 보호 모드 등)
const store = {};
const storage = { blocked: noStorage };
const localStorage = {
  getItem(k) { if (storage.blocked) throw new Error("SecurityError"); return k in store ? store[k] : null; },
  setItem(k, v) { if (storage.blocked) throw new Error("SecurityError"); store[k] = String(v); },
  removeItem(k) { if (storage.blocked) throw new Error("SecurityError"); delete store[k]; },
};
const navigator = {
  get clipboard() {
    if (clip.mode === "none") return undefined;
    return { writeText: t => clip.mode === "ok" ? (clip.written.push(t), Promise.resolve()) : Promise.reject(new Error("NotAllowedError")) };
  },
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
  localStorage, navigator, Promise,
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

const out = { ok: false, errors, runs: [], decumRuns: [], statusText: status.textContent, statusHidden: !!status.hidden,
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

function escHtml(s) {
  return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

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
    if (run.predictions.length && !run.predictions.every(p => preds.includes(escHtml(p.text))))
      fail(`${run.folder}: 예측 문장이 카드에 다 나오지 않았다`);
    // 전장 소감 카드: '실제 결과' 바로 뒤(넓은 화면에서 옆 칸)에 입력란·복사 단추·키 안내
    info.reflect = preds.includes('class="pbox reflect"') && preds.includes('id="reflectText"');
    if (!info.reflect || !preds.includes("전장을 마치고 느낀 소감") || !preds.includes("data-copy-reflection") || !preds.includes("내용 복사"))
      fail(`${run.folder}: 전장 소감 카드가 없다`);
    else if (preds.indexOf("실제 결과 (최종 순자산 순)") > preds.indexOf('class="pbox reflect"'))
      fail(`${run.folder}: 소감 카드가 실제 결과 뒤에 있지 않다`);
    if (!run.reflection_key || !preds.includes(escHtml(run.reflection_key))) fail(`${run.folder}: 소감 키 안내가 없다`);
    const def = RR.data.reflections[run.reflection_key];
    if (def && !preds.includes(escHtml(def))) fail(`${run.folder}: docs/reflections.json 기본값이 표시되지 않았다`);
    const whoBoxes = (preds.match(/사전 예측<\/h3>/g) || []).length;
    if (whoBoxes % 2 === 1 && !preds.includes('class="pbox wide"')) fail(`${run.folder}: 홀수 예측 카드인데 넓힌 카드가 없다`);
    if (run.borrow_rate === 0 && run.cash_rate === 0) fail(`${run.folder}: 금리 0% 결과가 들어 있다`);
    if (run.rules === "v1.0" || run.scenario_id === "v1.0") fail(`${run.folder}: v1.0 기록이 들어 있다`);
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
  checkNotes();
  checkDecum();
} else fail("window.RR 이 없다");

/* ---------------- 거치식(v2.0): 방식 단추·전장·금리환경·순위표·차트·정렬·소감 ---------------- */
function checkDecum() {
  const modeTabs = document.getElementById("modeTabs"), modeRow = document.getElementById("modeRow");
  const D = RR.data.decum;
  if (!D) {
    if (!modeRow.hidden) fail("거치식 자료가 없는데 방식 단추가 보인다");
    return;
  }
  if (modeRow.hidden) fail("거치식 자료가 있는데 방식 단추가 숨겨져 있다");
  for (const w of ["적립식", "거치식"]) if (!modeTabs.innerHTML.includes(`>${w}</button>`)) fail(`방식 단추에 '${w}' 이 없다`);
  const accumFirst = RR.data.runs[0];
  const fakeMode = m => ({ closest: () => ({ getAttribute: () => m }) });
  modeTabs.dispatch("click", { target: fakeMode("decum") });
  if (RR.state.mode !== "decum" || RR.view() !== D) { fail("거치식 단추로 바뀌지 않았다"); return; }
  if (!noStorage && store["rr-mode"] !== "decum") fail("방식 선택이 저장되지 않았다");
  if (!/파산: 총순자산/.test(document.getElementById("footer").innerHTML)) fail("거치식 바닥글이 아니다");
  if (!/총순자산/.test(document.getElementById("nwDesc").textContent)) fail("거치식 차트 설명이 아니다");
  const fieldTabs = document.getElementById("fieldTabs"), rateTabs = document.getElementById("rateTabs");
  for (const run of D.runs) {
    const fakeBtn = attr => ({ closest: () => ({ getAttribute: k => attr[k] }) });
    fieldTabs.dispatch("click", { target: fakeBtn({ "data-field": run.asset }) });
    rateTabs.dispatch("click", { target: fakeBtn({ "data-rate": String(run.borrow_rate) }) });
    const info = { folder: run.folder, asset: run.asset, rate: run.borrow_rate };
    if (RR.state.field !== run.asset || RR.state.rate !== run.borrow_rate) { fail(`${run.folder}: 거치식 단추로 선택되지 않았다`); continue; }
    const table = document.getElementById("rankTable").innerHTML;
    info.rows = (table.match(/<tr>/g) || []).length - 1;
    if (info.rows !== run.ranking.length) fail(`${run.folder}: 거치식 순위표 행 ${info.rows} ≠ ${run.ranking.length}`);
    for (const h of ["최종 총순자산", "비상금 잔액", "받은 생활비"]) if (!table.includes(h)) fail(`${run.folder}: 순위표에 '${h}' 열이 없다`);
    const dead = run.ranking.filter(r => r.status !== "alive").length;
    if ((table.match(/badge dead">파산 /g) || []).length !== dead) fail(`${run.folder}: 파산 표시 수가 ${dead}건과 다르다`);
    if ((table.match(/badge drain">실질 고갈/g) || []).length !== run.ranking.filter(r => r.drained).length) fail(`${run.folder}: 실질 고갈 표시 수가 다르다`);
    const meta = document.getElementById("meta").textContent;
    if (!meta.includes(run.run_id) || !meta.startsWith("거치식")) fail(`${run.folder}: 거치식 설명이 아니다`);
    const preds = document.getElementById("preds").innerHTML;
    if (!preds.includes("실제 결과 (최종 총순자산 순)") || !preds.includes('id="reflectText"')) fail(`${run.folder}: 거치식 결과·소감 카드가 없다`);
    if (!run.reflection_key.startsWith("거치식:") || !preds.includes(escHtml(run.reflection_key))) fail(`${run.folder}: 거치식 소감 키가 없다`);
    if (run.monthly) {
      const n = run.monthly.dates.length;
      checkChart(RR.charts.nw, `${run.folder} 총순자산`, n);
      checkChart(RR.charts.dd, `${run.folder} 낙폭`, n);
      RR.charts.nw.setHoverIndex(n - 1);
      if (RR.charts.nw.tip.children.length - 1 !== run.ranking.length) fail(`${run.folder}: 거치식 값 상자 행 수가 다르다`);
      info.months = n;
      info.legend = RR.charts.nw.legend.children.length;
      if (info.legend !== run.ranking.length) fail(`${run.folder}: 거치식 범례 ${info.legend} ≠ ${run.ranking.length}`);
    }
    out.decumRuns.push(info);
  }
  const keys = RR.cols();
  if (keys.join(",") !== "rank,short,final_nw,final_bucket,total_paid,cagr,mdd,avg_rr") fail("거치식 순위표 열이 다르다: " + keys);
  const table = document.getElementById("rankTable");
  for (const key of keys) {
    for (let k = 0; k < 2; k++) {
      table.dispatch("click", { target: { closest: () => ({ getAttribute: () => key }) } });
      const dir = RR.state.sortDir, rows = RR.sortedRows();
      const vals = rows.map(r => key === "short" ? r.short : (key === "final_nw" && r.status !== "alive") ? null : r[key]);
      const present = vals.filter(v => v !== null && v !== undefined);
      if (vals.slice(present.length).some(v => v !== null && v !== undefined)) fail(`거치식 정렬 ${key}: 빈 값이 맨 아래가 아니다`);
      for (let i = 1; i < present.length; i++) {
        const c = typeof present[i] === "string" ? present[i - 1].localeCompare(present[i], "ko") : present[i - 1] - present[i];
        if (dir * c > 0) { fail(`거치식 정렬 ${key} 순서가 어긋났다`); break; }
      }
    }
  }
  // 소감: 적립식과 키가 섞이지 않는다
  const A = D.runs[0];
  RR.select(A.asset, A.borrow_rate);
  document.getElementById("preds").dispatch("input", { target: { id: "reflectText", value: "거치식 소감" } });
  if (!noStorage && store["rr-reflection:" + A.reflection_key] !== "거치식 소감") fail("거치식 소감이 저장되지 않았다");
  if (!RR.note.markdown().startsWith("### 거치식 · ")) fail("거치식 복사용 마크다운 제목이 아니다");
  document.getElementById("preds").dispatch("input", { target: { id: "reflectText", value: "" } });
  // 적립식으로 돌아가면 처음 화면(첫 전장)과 적립식 열로 돌아온다
  modeTabs.dispatch("click", { target: fakeMode("accum") });
  if (RR.state.mode !== "accum" || RR.view() !== RR.data) fail("적립식 단추로 돌아오지 않았다");
  if (RR.state.field !== accumFirst.asset || RR.state.rate !== accumFirst.borrow_rate) fail("적립식으로 돌아온 뒤 첫 전장이 아니다");
  if (RR.cols().join(",") !== "rank,short,final_nw,cagr,irr,mdd,avg_rr") fail("적립식 순위표 열이 바뀌었다");
  if (/파산: 총순자산/.test(document.getElementById("footer").innerHTML) || !/IRR:/.test(document.getElementById("footer").innerHTML)) fail("적립식 바닥글로 돌아오지 않았다");
  if (ctx.__rrSectionErrors) fail(`거치식 조작 중 구역 오류 ${ctx.__rrSectionErrors}건`);
}

/* ---------------- 전장 소감: 자동 저장·유지·기본값·저장소 차단 ---------------- */
function checkNotes() {
  const runs = RR.data.runs, A = runs[0], B = runs[runs.length - 1];
  const predsEl = document.getElementById("preds"), stateEl = document.getElementById("reflectState");
  const keyA = "rr-reflection:" + A.reflection_key;
  const type = v => predsEl.dispatch("input", { target: { id: "reflectText", value: v } });
  const visit = () => { RR.select(B.asset, B.borrow_rate); RR.select(A.asset, A.borrow_rate); };
  const typed = "소감 <시험> & '따옴표'\n두 번째 줄";
  RR.select(A.asset, A.borrow_rate);
  type(typed);
  if (noStorage) {
    if (!/사라진다/.test(stateEl.textContent)) fail("저장소가 막혔다는 안내가 없다: " + stateEl.textContent);
  } else {
    if (store[keyA] !== typed) fail("소감이 localStorage 에 저장되지 않았다");
    if (!/자동 저장됨/.test(stateEl.textContent)) fail("자동 저장 안내가 없다: " + stateEl.textContent);
  }
  if (A !== B) {
    RR.select(B.asset, B.borrow_rate);
    if (predsEl.innerHTML.includes(escHtml(typed))) fail("다른 전장·금리환경에 소감이 섞였다");
  }
  RR.select(A.asset, A.borrow_rate);
  if (!predsEl.innerHTML.includes(escHtml(typed))) fail("탭을 다녀온 뒤 소감이 사라졌다");
  const md = RR.note.markdown(), field = RR.data.battlefields.find(b => b.code === A.asset);
  for (const part of [field.title, A.rate_label, A.run_id, A.reflection_key, typed, "전장을 마치고 느낀 소감"])
    if (!md.includes(part)) fail(`복사용 마크다운에 '${part}' 이 없다`);
  if (!/^### /.test(md)) fail("복사용 마크다운이 제목(###)으로 시작하지 않는다");
  // 비우면 저장값을 지우고 기본값(있으면)으로 돌아간다
  type("");
  if (keyA in store) fail("비운 소감이 저장소에 남았다");
  visit();
  const def = RR.data.reflections[A.reflection_key];
  const now = RR.note.load();
  if (def ? (now.src !== "default" || !predsEl.innerHTML.includes(escHtml(def))) : now.src !== "empty")
    fail(`비운 뒤 기본값으로 돌아가지 않았다(${now.src})`);
  // 기존 저장값은 기본값보다 우선한다
  if (!noStorage) {
    store[keyA] = "저장된 소감";
    visit();
    if (RR.note.load().src !== "stored" || !predsEl.innerHTML.includes("저장된 소감")) fail("저장값이 기본값보다 우선하지 않았다");
  }
  // 도중에 저장소가 막혀도 오류 없이 이 창에서는 유지
  const was = storage.blocked;
  storage.blocked = true;
  type("막힌 저장소 소감");
  if (!/사라진다/.test(stateEl.textContent)) fail("저장 실패 안내가 없다");
  visit();
  if (!predsEl.innerHTML.includes("막힌 저장소 소감")) fail("저장소가 막혔을 때 탭 이동 뒤 소감이 사라졌다");
  storage.blocked = was;
  type(typed);
  if (ctx.__rrSectionErrors) fail(`조작 중 구역 오류 ${ctx.__rrSectionErrors}건`);
  return typed;
}

/* ---------------- 내용 복사(비동기): clipboard API → 거부/없음이면 execCommand 대체 ---------------- */
async function checkCopy() {
  if (!RR) return;
  const typed = RR.note.load().text, msg = () => document.getElementById("reflectMsg").textContent;
  clip.mode = "ok";
  if (!(await RR.note.copy()) || clip.written.length !== 1 || !clip.written[0].includes(typed)) fail("clipboard API 로 복사되지 않았다");
  if (msg() !== "복사됨") fail("복사 완료 표시가 없다: " + msg());
  clip.mode = "none";
  if (!(await RR.note.copy()) || clip.legacy.length !== 1 || !clip.legacy[0].includes(typed)) fail("clipboard API 가 없을 때 대체 복사가 되지 않았다");
  clip.mode = "reject";
  if (!(await RR.note.copy()) || clip.legacy.length !== 2) fail("clipboard API 가 거부될 때 대체 복사가 되지 않았다");
  if (body.children.some(c => c.tagName === "TEXTAREA")) fail("임시 textarea 가 남았다");
  clip.mode = "none"; clip.execOk = false;
  if (await RR.note.copy()) fail("복사가 모두 실패했는데 성공으로 처리했다");
  if (!/복사하지 못했다/.test(msg())) fail("복사 실패 안내가 없다: " + msg());
  clip.mode = "ok"; clip.execOk = true;
  document.getElementById("preds").dispatch("click", { target: { closest: () => ({}) } });   // 단추(위임 처리기)
  await new Promise(r => setImmediate(r));
  if (clip.written.length !== 2) fail("'내용 복사' 단추가 동작하지 않았다");
  const st = RR.note.load();
  document.getElementById("preds").dispatch("input", { target: { id: "reflectText", value: "  \n" } });
  if (await RR.note.copy()) fail("빈 소감을 복사했다");
  if (!/비어 있다/.test(msg())) fail("빈 소감 안내가 없다");
  document.getElementById("preds").dispatch("input", { target: { id: "reflectText", value: st.text } });
  if (ctx.__rrSectionErrors) fail(`복사 중 구역 오류 ${ctx.__rrSectionErrors}건`);
}

/* ---------------- 파일 전체 점검 ---------------- */
for (const w of ["라운드", "Round"]) if (html.includes(w)) fail(`금지 표현 '${w}' 이 있다`);
if (/https?:\/\//i.test(html)) fail("외부 주소(http:// 또는 https://)가 있다");
// '무이자'는 화면 틀·금리환경 이름에 없어야 한다(봉인된 사전 예측 원문 속 낱말은 원문 그대로 둔다)
if (/무이자/.test(html.replace(/<script type="application\/json" id="rr-data">[\s\S]*?<\/script>/, ""))) fail("화면 틀에 '무이자' 문구가 남아 있다");
if (RR && RR.data.runs.some(r => /무이자|^0%/.test(r.rate_label))) fail("금리환경 이름에 0%·무이자가 있다");
const order = ["predSection", "chartSection", "rankSection"].map(id => html.indexOf(`id="${id}"`));
if (order.some(i => i < 0) || !(order[0] < order[1] && order[1] < order[2])) fail("구역 순서가 예측 → 차트 → 순위표가 아니다: " + order.join(","));

checkCopy().catch(e => fail("복사 점검 오류: " + (e && e.stack || e))).then(() => {
  out.ok = errors.length === 0;
  out.store = Object.keys(store).length;
  process.stdout.write(JSON.stringify(out) + "\n");
});

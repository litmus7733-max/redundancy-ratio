// 화면과 같은 코드로 공개된 대진을 검산한다. 브라우저가 없어도 Node 표준 모듈만으로 실행한다.
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const html = fs.readFileSync("docs/game.html", "utf8");
const template = fs.readFileSync("scripts/game_template.html", "utf8");
const payload = html.split('id="rr-game">')[1].split("</script>")[0];

// 경주에서 사용하는 최소 DOM. appendChild는 기존 노드를 이동한다.
class Element {
  constructor() {
    this.children = [];
    this.writes = 0;
    this.firstChild = {};
    this.dataset = {};
    this.style = {};
    this.parts = new Map();
    const flags = new Set();
    this.classList = {
      add: x => flags.add(x), remove: x => flags.delete(x),
      toggle: (x, on) => on ? flags.add(x) : flags.delete(x),
      contains: x => flags.has(x)
    };
  }
  appendChild(child) {
    this.writes++;
    this.children = this.children.filter(x => x !== child);
    this.children.push(child);
  }
  querySelector(key) {
    if (!this.parts.has(key)) this.parts.set(key, new Element());
    return this.parts.get(key);
  }
  setAttribute(k, v) { this[k] = v; }
  querySelectorAll() { return []; }
  getContext() { return {}; }
  addEventListener(type, fn) { this[type] = fn; }
  removeEventListener() {}
  replaceChild() {}
  remove() {}
}
const root = new Element();
const byId = id => root.querySelector(id);
byId("rr-game").textContent = payload;
let frame;
const ctx = {
  document: Object.assign(root, {body: new Element(), getElementById: byId, createElement: () => new Element()}),
  window: Object.assign(new Element(), {scrollTo() {}}),
  performance: {now: () => 0}, requestAnimationFrame(fn) { frame = fn; },
  cancelAnimationFrame() {}, setTimeout() {}, clearTimeout() {}, clearInterval() {}
};
vm.runInNewContext(template.split("<script>")[1].split("</script>")[0], ctx);
assert.equal(ctx.CHART_MODE, "idx");
const ids = Array.from(ctx.HEROES, h => h.id);
const result = [];
for (const mode of [1, 2]) {
  ctx.SEASON = mode;
  const counts = {pairs: 0, up: 0, down: 0, max: 0, both: 0, one: 0};
  for (const f of ctx.FIELDS()) {
    ctx.S.me = ids[0]; ctx.S.cpu = ids[1];
    const race = ctx.makeRace(f);
    const n = f.dates.length;
    for (const c of Object.values(f.combos)) {
      race.setCombo(c);
      for (const me of ids) for (const cpu of ids) {
        if (me === cpu) continue;
        counts.pairs++;
        const a = race.stats[me], b = race.stats[cpu];
        const plan = ctx.talkPlan(a.ri, a.bj, b.ri, b.bj);
        const last = [-Infinity, -Infinity];
        let total = 0;
        plan.forEach(({who, kind}, i) => {
          const st = [a, b][who];
          assert(i - last[who] >= 24 && i - Math.max(...last) >= 6);
          assert(st.bj < 0 || i < st.bj);
          const r = st.ri[i] / st.ri[i - 1] - 1;
          assert(kind === "up" ? r >= .15 : kind === "down" && r <= -.15);
          last[who] = i;
          counts[kind]++;
          total++;
        });
        counts.max = Math.max(counts.max, total);
        const end = ctx.liveShare(c, me, cpu, n - 1, n);
        ctx.S.me = me; ctx.S.cpu = cpu;
        assert.equal(end, ctx.endShare(c));
        for (let i = 0; i < n; i++) {
          const x = a.bj >= 0 && i >= a.bj, y = b.bj >= 0 && i >= b.bj;
          const u = x ? 0 : Math.max(0, c.nw[me][i]), v = y ? 0 : Math.max(0, c.nw[cpu][i]);
          const share = ctx.liveShare(c, me, cpu, i, n);
          if (i !== n - 1) assert.equal(share, u + v ? u / (u + v) : .5);
          if (x && y) { counts.both++; assert.equal(share, .5); }
          else if (x || y) { counts.one++; assert.equal(share, x ? 0 : 1); }
        }
      }
    }
    race.stop();
  }
  result.push(counts);
}

// 실제 draw, quiet, run 시작과 마감. 테스트용 시계는 한 프레임씩 진행한다.
function checkRace(mode, field, dice, cpu) {
  ctx.SEASON = mode;
  Object.assign(ctx.S, {field, dice, me: "용기", cpu});
  root.parts.delete("rankStrip");
  const f = ctx.F(), race = ctx.makeRace(f), strip = byId("rankStrip"), tug = byId("tugLive");
  const c = race.combo, n = f.dates.length;
  let prev = "", changes = 0;
  for (let i = 0; i < n; i++) {
    race.jump(i);
    const alive = id => !ctx.rankOf(c,id).bankrupt || ctx.rankOf(c,id).bankrupt > f.dates[i];
    const live = ids.filter(alive).sort((x,y) => c.nw[y][i] - c.nw[x][i]);
    const dead = ids.filter(id => !alive(id)).sort((x,y) =>
      ctx.rankOf(c,y).bankrupt.localeCompare(ctx.rankOf(c,x).bankrupt));
    const position = id => alive(id)
      ? 1 + live.filter(x => c.nw[x][i] > c.nw[id][i]).length
      : 1 + live.length + dead.filter(x => ctx.rankOf(c,x).bankrupt > ctx.rankOf(c,id).bankrupt).length;
    const key = live.concat(dead).map(id => id + position(id) + alive(id)).join("|");
    if (prev !== key) changes++;
    prev = key;
    assert.equal(strip.writes, changes * 6);
    assert.deepEqual(strip.children.map(el => el["aria-label"]),
      live.concat(dead).map(id => position(id) + "위 " + id + (alive(id) ? "" : " 파산")));
    const share = ctx.liveShare(c, "용기", cpu, i, n), p = Math.round(share * 100);
    const both = !alive("용기") && !alive(cpu);
    assert.equal(tug.hidden, both);
    assert.equal(byId("bustLive").hidden, !both);
    assert.equal(race.log.length, 0);
    for (const [id, other, side] of [["용기",cpu,"me"],[cpu,"용기","cpu"]]) {
      const el = byId("dc-" + side);
      assert.equal(el.querySelector(".ahead").hidden, !alive(id) || position(id) >= position(other));
      const label = el.querySelector(".drank").textContent;
      assert(label.includes(position(id) + "위"));
      const tied = live.filter(x => position(x) === position(id)).length > 1;
      assert.equal(label.includes("공동"), alive(id) && tied);
      assert.equal(el.classList.contains("top"), alive(id) && !tied && position(id) === 1);
    }
    if (both) {
      assert.equal(share,.5);
      assert.match(byId("bustLive").innerHTML,/승리|무승부/);
      continue;
    }
    assert.equal(tug.querySelector(".tugMe").style.width, p + "%");
    assert.equal(tug.querySelector(".tugL").textContent, p + "%");
    assert.equal(tug.querySelector(".tugR").textContent, (100-p) + "%");
    assert.equal(tug.classList.contains("lead-me"), share > .5);
    assert.equal(tug.classList.contains("lead-cpu"), share < .5);
  }
  if (mode === 1) {
    assert.equal(strip.children.filter(x => x.classList.contains("dead")).length, 2);
    assert.equal(ctx.endShare(c), .5);
  }
  race.stop();
  return changes;
}
const strips = [checkRace(1,"AMZN",[1,1,1],"인내"), checkRace(2,"NIKKEI225",[6,1,5],"성실")];

// 니케이225에서 구간별 금리 대사와 파산한 용사의 침묵을 확인한다.
function messages() {
  ctx.SEASON = 2;
  Object.assign(ctx.S, {field:"NIKKEI225", dice:[6,1,5], me:"용기", cpu:"성실"});
  const f = ctx.F(), race = ctx.makeRace(f);
  const quotes = [];
  const quote = ctx.quote;
  ctx.quote = (id,kind) => { quotes.push([race.i,id,kind]); return quote(id,kind); };
  const {flash, shake} = ctx;
  ctx.flash = ctx.shake = () => assert.fail("거치식 화면 효과");
  race.speed = 1;
  let time = 1;
  for (let k = 0; k < 3; k++) {
    const [start,end] = ctx.segRange(f,k);
    const before = quotes.length;
    race.run(k ? start-1 : 0, end, () => {});
    const speakers = [ctx.S.me,ctx.S.cpu].filter(id => race.stats[id].bj < 0 || start < race.stats[id].bj);
    assert.deepEqual(quotes.slice(before).map(q => q.slice(1)), speakers.map(id=>[id,"HLH"[k]]));
    while (race.playing) {
      time += 90;
      frame(time);
    }
  }
  for (const [i,id,kind] of quotes) {
    assert(id === "용기" || id === "성실");
    const bj = race.stats[id].bj;
    if (kind === "dead") assert.equal(i, bj);
    else assert(bj < 0 || i < bj);
    if (["up","down","idle"].includes(kind)) {
      assert(!race.stats["용기"].events[i] && !race.stats["성실"].events[i]);
      assert.equal(quotes.filter(q => q[0] === i && ["top","dead"].includes(q[2])).length, 0);
    }
  }
  race.stop();
  Object.assign(ctx, {flash, shake, quote});
  return quotes.map(q => q[2]);
}
const quotes = messages();

// 같은 달에 경쟁하는 소식을 강제로 만들어 표시 우선순위를 독립적으로 확인한다.
function checkPriority() {
  const f = structuredClone(ctx.F()), c = f.combos.HLH;
  for (const id of ids) {
    c.nw[id].fill(id === "신중" ? 12000 : id === "성실" ? 11000 : 10000);
    c.wd[id] = "a".repeat(f.dates.length);
    c.act[id] = "h".repeat(f.dates.length);
    c.bk[id].fill(1000);
  }
  c.nw["용기"].fill(11500, 7); // 역전
  c.nw["용기"].fill(13000, 9); // 1위
  c.wd["성실"] = "a".repeat(11) + "b" + "a".repeat(f.dates.length - 12);
  const {talkPlan, quote} = ctx;
  const plan = [];
  for (const i of [7,9,11,12]) plan[i] = {who:1,kind:"up"};
  ctx.talkPlan = () => plan;
  const spoken = [];
  ctx.quote = (id,kind) => { spoken.push([race.i,id,kind]); return " “" + kind + "”"; };
  const race = ctx.makeRace(f);
  race.speed = 1;
  race.run(0, 50, () => {});
  let t = 1;
  while (race.playing) { frame(t); t += 90; }
  assert.equal(spoken.length, 5);
  assert.deepEqual(spoken, [[0,"용기","H"],[0,"성실","H"],[9,"용기","top"],
    [12,"성실","up"],[48,spoken[4][1],"idle"]]);
  assert(["용기","성실"].includes(spoken[4][1]));
  assert.match(race.log[2], /1위 등극!.*“top”/);
  race.stop();
  Object.assign(ctx, {talkPlan, quote});
}
checkPriority();

// 실제 반전 재대결과 구간 건너뛰기. 시간만 직접 진행하고 이전 경주의 콜백도 다시 호출한다.
function replay() {
  const pending = new Set(), ticking = new Set();
  ctx.REDUCED = true;
  ctx.setTimeout = fn => { pending.add(fn); return fn; };
  ctx.clearTimeout = fn => pending.delete(fn);
  ctx.setInterval = fn => { ticking.add(fn); return fn; };
  ctx.clearInterval = fn => ticking.delete(fn);
  function flush() {
    for (const fn of [...pending]) { pending.delete(fn); fn(); }
  }
  // v2.4.4 같은 전장 도전: 전장·대진만 같고, 구간마다 주사위 버튼을 눌러 새로 굴려야 경주가 시작된다.
  function pressRoll() {
    byId("rollBtn").disabled = false;
    byId("main").click({target:{closest: sel => sel === "#rollBtn" ? {} : null}});
    for (let i = 0; ticking.size && i < 100; i++) for (const fn of [...ticking]) fn();
    assert.equal(ticking.size, 0);
  }
  Object.assign(ctx.S, {stage:4, max:4, raced:3, lines:[0,0,0], counted:true});
  const match = JSON.stringify([ctx.S.field, ctx.S.me, ctx.S.cpu]);
  for (const mode of [1,2]) {
    ctx.flipDuel();
    assert.equal(ctx.SEASON, mode);
    assert.equal(JSON.stringify([ctx.S.field, ctx.S.me, ctx.S.cpu]), match);
    assert.equal(ctx.S.dice.length, 0);
    for (let k = 0; k < 3; k++) {
      flush(); flush();
      assert(!ctx.race.playing);
      assert.equal(ctx.S.raced, k);
      assert.equal(ctx.S.dice.length, k);
      assert.match(byId("roller").innerHTML, new RegExp((k + 1) + '구간.*id="rollBtn"'));
      pressRoll();
      assert.equal(ctx.S.dice.length, k + 1);
      assert(ctx.S.dice[k] >= 1 && ctx.S.dice[k] <= 6);
      flush();
      assert(ctx.race.playing);
      ctx.race.finish();
      assert.equal(ctx.S.raced, k+1);
    }
    const p = byId("tugLive").querySelector(".tugL").textContent;
    flush();
    assert.equal(ctx.S.stage, 3);
    assert.match(byId("roller").innerHTML, /data-next="4"/);
    byId("main").click({target:{closest: sel => sel === "[data-next]" ? {dataset:{next:"4"}} : null}});
    assert.equal(ctx.S.stage, 4);
    assert(byId("main").innerHTML.includes('class="tugL">' + p + '</b>'));
  }
  ctx.flipDuel();
  flush();
  assert(!ctx.race.playing);
  pressRoll(); flush();
  const old = ctx.race, oldFrame = frame;
  byId("seasonSw").click({target:{closest:()=>({dataset:{season:"2"}})}});
  assert.equal(ctx.SEASON,2);
  assert(!old.playing);
  const saved = JSON.stringify(ctx.S);
  oldFrame(1000);
  assert.equal(JSON.stringify(ctx.S),saved);
  ctx.flipDuel();
  const stale = [...pending];
  ctx.newDuel();
  stale.forEach(fn => fn());
  assert.equal(ctx.S.stage, 1);
  assert.equal(ctx.race,null);
  return true;
}
// v2.4.1 지수 한 선과 용사 두 선: 용사 선 범위와 실제 그리기(모의 캔버스).
function chartLines() {
  const out = [];
  for (const mode of [1, 2]) {
    ctx.SEASON = mode;
    const c0 = {paths: 0, stops: 0, pairs: 0, idx: 0, duel: 0};
    for (const f of ctx.FIELDS()) {
      ctx.S.me = ids[0]; ctx.S.cpu = ids[1];
      const race = ctx.makeRace(f), n = f.dates.length, IDX = ctx.indexSeries(f);
      const span = a => Math.log10(Math.max(...a) / Math.min(...a));
      c0.idx = Math.max(c0.idx, span(IDX));
      for (const c of Object.values(f.combos)) {
        race.setCombo(c);
        const L = {};
        for (const id of ids) {
          const st = race.stats[id], line = ctx.heroLine(st.ri, st.bj, n - 1);
          c0.paths++;
          assert(line.every(v => Number.isFinite(v) && v > 0));
          assert.equal(line[0], 100);
          if (st.bj >= 0) { c0.stops++; assert.equal(line.length, st.bj); }
          else assert.equal(line.length, n);
          assert.deepEqual(ctx.heroLine(st.ri, st.bj, 5), line.slice(0, Math.min(6, line.length)));
          L[id] = line;
        }
        for (const a of ids) for (const b of ids) if (a !== b) { c0.pairs++; c0.duel = Math.max(c0.duel, span(L[a].concat(L[b]))); }
      }
      race.stop();
    }
    out.push({paths: c0.paths, stops: c0.stops, pairs: c0.pairs, idx: +c0.idx.toFixed(2), duel: +c0.duel.toFixed(2)});
  }
  return out;
}
function recorder() {
  const log = [];
  const cx = new Proxy({}, {
    get: (t, k) => k in t ? t[k] : (t[k] = (...a) => { log.push([k, ...a.map(x => typeof x === "number" ? +x.toFixed(2) : x)]); return {addColorStop() {}}; }),
    set: (t, k, v) => { log.push(["=" + k, typeof v === "object" ? "obj" : v]); t[k] = v; return true; }
  });
  return {log, cx};
}
function chartDraws() {
  const chart = byId("chart"), rec = recorder();
  Object.assign(chart, {clientWidth: 600, clientHeight: 300, getContext: () => rec.cx});
  ctx.window.devicePixelRatio = 1;
  const stored = [], setStored = ctx.setStored;
  ctx.setStored = (k, v) => { stored.push(k); setStored(k, v); };
  const res = {};
  for (const [mode, field, dice, cpu] of [[1, "AMZN", [1,1,1], "인내"], [2, "HSI", [3,5,1], "신중"]]) {
    ctx.SEASON = mode;
    Object.assign(ctx.S, {field, dice, me: mode === 1 ? "용기" : "인내", cpu});
    const saved = JSON.stringify(ctx.S);
    const race = ctx.makeRace(ctx.F()), n = ctx.F().dates.length;
    const draw = m => { ctx.CHART_MODE = m; ctx.renderChartHead(); rec.log.length = 0; race.jump(n - 1); return rec.log.slice(); };
    const leg = () => byId("chartLeg").innerHTML;
    const idx = draw("idx"), legIdx = leg();
    assert.equal(byId("chartLbl").textContent, "전장 지수 · 시작 = 100 · 로그 눈금");
    const duel = draw("cmp"), legDuel = leg();
    const strokes = l => l.filter(x => x[0] === "=strokeStyle").map(x => x[1]);
    const dashes = l => l.filter(x => x[0] === "setLineDash" && x[1].length === 2 && x[1][0] === 3 && x[1][1] === 3).length;
    const fills = l => l.filter(x => x[0] === "createLinearGradient").length;
    assert(strokes(duel).includes("#4cc3ff") && strokes(duel).includes("#ff8a5b"));
    assert(!strokes(duel).includes("#f2e6c4") && fills(duel) === 0);
    assert(strokes(idx).includes("#f2e6c4") && fills(idx) === 1);
    assert(!strokes(idx).includes("#4cc3ff") && !strokes(idx).includes("#ff8a5b"));
    for (const l of [idx, duel]) assert(!strokes(l).includes("rgba(246,226,140,.8)"));
    assert.equal(dashes(idx), 0);
    assert.equal(idx.filter(x => x[0] === "arc").length, 2);
    assert(!/전장 지수/.test(legDuel) && legDuel.includes(ctx.S.me) && legDuel.includes(ctx.S.cpu));
    assert.equal(legIdx, '<span><i></i>전장 지수</span>');
    assert.equal(byId("chartLbl").textContent, "시작 = 100 · 로그 눈금 · 용사는 " + (mode === 1 ? "월급" : "생활비") + " 효과 뺌");
    race.redraw();
    assert.equal(JSON.stringify(ctx.S), saved);
    const st = race.stats, ticks = l => l.filter(x => x[0] === "fillText" && typeof x[1] === "string" && /^[0-9.]+k?$/.test(x[1]) && x[3] !== 294).map(x => x[1]);
    res[mode] = {dashes: [dashes(idx), dashes(duel)], arcs: [idx, duel].map(l => l.filter(x => x[0] === "arc").length),
      bj: [st[ctx.S.me].bj, st[ctx.S.cpu].bj], low: +Math.min(...ctx.heroLine(st[ctx.S.me].ri, st[ctx.S.me].bj, n - 1)).toFixed(2),
      ticks: ticks(duel).slice(0, 3), ticksTop: [ticks(idx).pop(), ticks(duel).pop()], mult: [idx, duel].map(l => l.filter(x => x[0] === "fillText" && /^×/.test(x[1])).length)};
    race.stop();
  }
  ctx.setStored = setStored;
  // 같은 버튼으로 표시 중인 선, 범례와 다음 동작이 함께 바뀐다.
  const button = byId("chartToggle");
  ctx.CHART_MODE = "idx"; ctx.renderChartHead();
  const view = () => [ctx.CHART_MODE, button.textContent, byId("chartLeg").innerHTML.split("<span").length - 1];
  res.toggle = [view()];
  for (let i = 0; i < 2; i++) { button.onclick(); res.toggle.push(view()); }
  res.stored = stored.length;
  return res;
}
// 거치식 성실 대사: 월급·적립·출근·야근 0, 적립식 대사는 그대로.
function talk2() {
  const kinds = Object.keys(ctx.TALK["성실"]), bad = /월급|적립|출근|야근/;
  const eff = kinds.flatMap(k => (ctx.TALK2["성실"][k] || ctx.TALK["성실"][k]));
  assert(!eff.some(x => bad.test(x)));
  ctx.SEASON = 2;
  for (let t = 0; t < 200; t++) for (const k of kinds) assert(!bad.test(ctx.quote("성실", k)));
  ctx.SEASON = 1;
  const s1 = kinds.flatMap(k => ctx.TALK["성실"][k]);
  for (let t = 0; t < 200; t++) for (const k of kinds) { const q = ctx.quote("성실", k); assert(s1.some(x => q.includes(x)), q + " " + k + " " + ctx.SEASON); }
  return {replaced: Object.keys(ctx.TALK2["성실"]).sort(), s1Bad: s1.filter(x => bad.test(x)).length};
}
// 파산 해골은 자기 자리(비교에서 나·컴퓨터는 자기 점선 끝)에 있고, 겹침은 이름표만 옮긴다. 이름표는 차트 안.
function skulls() {
  const chart = byId("chart"), rec = recorder();
  ctx.window.devicePixelRatio = 1;
  const faces = {L: 1, M: 3, H: 5}, out = {draws: 0, pairSkulls: 0, off: 0, out: 0, overlap: 0, onSkull: 0, duelSkulls: 0, duelOthers: 0};
  const look = (W, H, mode, field, dice, me, cpu, at, cm) => {
    Object.assign(chart, {clientWidth: W, clientHeight: H, getContext: () => rec.cx});
    ctx.SEASON = mode; Object.assign(ctx.S, {field, dice, me, cpu}); ctx.CHART_MODE = cm;
    const f = ctx.F(), race = ctx.makeRace(f), i = typeof at === "number" ? at : f.dates.indexOf(at);
    rec.log.length = 0; race.jump(i); race.stop();
    const ends = [], sk = [], lb = []; let dash = false;
    for (const x of rec.log) {
      if (x[0] === "setLineDash" && x[1].length === 2 && x[1][0] === 3 && x[1][1] === 3) dash = true;
      else if (x[0] === "moveTo" && dash) { ends.push(x[2]); dash = false; }
      if (x[0] === "fillText" && x[1] === "💀") sk.push({x: x[2], y: x[3]});
      else if (x[0] === "fillText" && ids.includes(x[1])) lb.push({id: x[1], x: x[2], y: x[3]});
    }
    assert.equal(sk.length, lb.length);
    out.draws++;
    if (cm === "cmp") {
      // 지수가 꺼져 있으면 나·컴퓨터 해골만, 그 둘은 파산했으면 빠짐없이
      const want = [me, cpu].filter(id => { const bj = race.stats[id].bj; return bj >= 0 && bj <= i; }).length;
      assert.equal(lb.length, want);
      out.duelSkulls += lb.length; out.duelOthers += lb.filter(l => l.id !== me && l.id !== cpu).length;
    }
    lb.forEach((l, k) => {
      const s = sk[k];
      if (cm === "cmp" && (l.id === me || l.id === cpu)) { out.pairSkulls++; if (!ends.some(y => Math.abs(Math.max(y - 4, 13) - s.y) < 0.02)) out.off++; }
      if (s.y - 12 < 0 || l.y - 10 < 0 || l.y > H) out.out++;
      lb.forEach((m, j) => { if (j > k && Math.abs(m.x - l.x) < 30 && Math.abs(m.y - l.y) < 10) out.overlap++; });
      sk.forEach(q => { if (Math.abs(q.x - l.x) < 10 && l.y > q.y - 12 && l.y - 10 < q.y + 1) out.onSkull++; });
    });
    return {ends, sk, lb, i};
  };
  // 닷 QA: 적립식 아마존 LLL 용기 대 인내, 첫 10년 건너뛰기 직후
  ctx.SEASON = 1;
  const seg0 = ctx.segRange(ctx.FIELDS().find(f => f.code === "AMZN"), 0)[1];
  const a = look(900, 300, 1, "AMZN", [1, 1, 1], "용기", "인내", seg0, "cmp");
  const inn = a.lb.findIndex(l => l.id === "인내");
  out.case1 = {i: a.i, skullOnEnd: a.ends.some(y => Math.abs(y - 4 - a.sk[inn].y) < 0.02), labelGap: +(a.sk[inn].y - a.lb[inn].y).toFixed(2)};
  // 닷 QA: 375px 거치식 니케이225 LLL 용기 대 유연, 2026-04
  const views = ["idx", "cmp"];
  out.case2 = views.map(cm => { const b = look(335, 230, 2, "NIKKEI225", [1, 1, 1], "용기", "유연", "2026-04", cm); return +Math.min(...b.lb.map(l => l.y - 10)).toFixed(2); });
  for (const mode of [1, 2]) {
    ctx.SEASON = mode;
    for (const f of ctx.FIELDS()) for (const code of ["LLL", "HHH", "LMH"]) for (const me of ids) for (const cpu of ids) if (me !== cpu)
      for (const at of [ctx.segRange(f, 0)[1], f.dates.length - 1]) for (const cm of views)
        look(335, 230, mode, f.code, Array.from(code, c => faces[c]), me, cpu, at, cm);
  }
  ctx.SEASON = 1; ctx.CHART_MODE = "idx";
  return out;
}
// 「지수만」은 v2.3(= v2.2) 그림 그대로: 그리기 호출 전체의 SHA-256을 v2.3 템플릿에서 잰 값과 맞춘다.
function idxPrint() {
  const chart = byId("chart"), rec = recorder(), h = require("node:crypto").createHash("sha256");
  Object.assign(chart, {clientWidth: 600, clientHeight: 300, getContext: () => rec.cx});
  ctx.window.devicePixelRatio = 1; ctx.CHART_MODE = "idx";
  let draws = 0;
  for (const mode of [1, 2]) {
    ctx.SEASON = mode;
    for (const f of ctx.FIELDS()) for (const dice of [[1, 1, 1], [3, 5, 1]]) for (const k of [0, 2, 4]) {
      Object.assign(ctx.S, {field: f.code, dice, me: ids[k], cpu: ids[k + 1]});
      const race = ctx.makeRace(ctx.F()), n = ctx.F().dates.length;
      for (const at of [ctx.segRange(ctx.F(), 0)[1], n - 1]) { rec.log.length = 0; race.jump(at); h.update(JSON.stringify(rec.log)); draws++; }
      race.stop();
    }
  }
  ctx.SEASON = 1; ctx.CHART_MODE = "idx";
  return {draws, sha256: h.digest("hex")};
}
const replayed = replay();
const chart = {lines: chartLines(), draws: chartDraws(), talk2: talk2(), skulls: skulls(), idxPrint: idxPrint()};
function prepChecks() {
  return [1, 2].map(mode => {
    ctx.SEASON = mode;
    Object.assign(ctx.S, {field: ctx.FIELDS()[0].code, me: null, cpu: null, stage: 1});
    const intro = ctx.stage1();
    assert.match(intro, /data-next="2">용사 고르기[^]*<details class="card rules"><summary>/);
    assert(intro.split("<details")[1].includes(mode === 1 ? ctx.RULE1 : ctx.RULE2()));
    ctx.S.stage = 2;
    assert.match(ctx.stage2(), /id="lockBtn" disabled/);
    ctx.bind2();
    const labels = ids.map(id => {
      ctx.CLICK[2]({target: {closest: q => q === "[data-h]" ? {dataset: {h: id}} : null}});
      const btn = byId("lockBtn");
      assert.equal(btn.disabled, false);
      assert(ctx.stage2().includes('id="lockBtn">' + btn.textContent + '</button>'));
      return btn.textContent;
    });
    ctx.S.cpu = ids[0];
    assert(!ctx.stage2().includes('id="lockBtn"'));
    assert(ctx.stage2().includes('data-next="3"'));
    return {start: intro.match(/class="fieldStart"><p><b>([^<]+)/)[1], labels};
  });
}

function uxChecks() {
  ctx.SEASON = 1;
  Object.assign(ctx.S, {field:"AMZN", dice:[], raced:0, max:4, me:"용기", cpu:"유연"});
  const markup = ctx.stage3();
  assert(markup.includes('id="raceChart" hidden'));
  assert(markup.indexOf('id="roller"') < markup.indexOf('id="dc-me"'));
  ctx.showRoller();
  assert.match(byId("roller").innerHTML, /1구간.*주사위 던지기/);
  assert(byId("playTools").hidden);
  ctx.S.dice = [1,6,3];
  const f = ctx.F(), race = ctx.makeRace(f);
  race.run(0, f.dates.indexOf("2000-06"), () => {ctx.S.raced++; ctx.showRoller();});
  assert(byId("roller").hidden && !byId("playTools").hidden && !byId("raceChart").hidden);
  for (let t = 1; race.playing && t < 60000; t += 90) frame(t);
  assert(!race.playing && byId("playTools").hidden);
  assert.match(byId("roller").innerHTML, /2구간.*주사위 던지기/);
  const news = race.log.filter(line => line.includes("2000년 6월"));
  race.stop();
  ctx.S.raced = 3;
  ctx.showRoller();
  assert.match(byId("roller").innerHTML, /승부 결과 보기/);
  const pass = (a,b) => ctx.passNews({"용기":a,"유연":b},"용기","유연",1,null);
  const reasons = [pass([3,6],[4,5]),pass([4,2],[3,3]),pass([3,4],[5,4]),pass([4,5],[4,3])];
  const a = {hero:"용기",rank:6,bankrupt:"2009-02"}, b = {hero:"인내",rank:5,bankrupt:"2020-03"};
  const verdicts = [ctx.bustSummary(a,b),ctx.bustSummary(a,{...b,rank:a.rank,bankrupt:a.bankrupt})];
  const portraits = ids.map(id => [0,1,2].map(hurt => ctx.hp(id,"lg",hurt).includes("por courage")));
  return {news,reasons,verdicts,portraits,ids};
}
console.log(JSON.stringify({result,strips,quotes,replay:replayed,chart,ux:uxChecks(),prep:prepChecks()}));

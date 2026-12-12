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
    const key = live.join() + "|" + dead.join();
    if (prev !== key) changes++;
    prev = key;
    assert.equal(strip.writes, changes * 6);
    assert.deepEqual(strip.children.map(el => el["aria-label"]),
      live.concat(dead).map((id,j) => (j+1) + "위 " + id + (alive(id) ? "" : " 파산")));
    const share = ctx.liveShare(c, "용기", cpu, i, n), p = Math.round(share * 100);
    assert.equal(tug.querySelector(".tugMe").style.width, p + "%");
    assert.equal(tug.querySelector(".tugL").textContent, p + "%");
    assert.equal(tug.querySelector(".tugR").textContent, (100-p) + "%");
    assert.equal(tug.classList.contains("lead-me"), share > .5);
    assert.equal(tug.classList.contains("lead-cpu"), share < .5);
    assert.equal(race.log.length, 0);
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
  const pending = new Set();
  ctx.REDUCED = true;
  ctx.setTimeout = fn => { pending.add(fn); return fn; };
  ctx.clearTimeout = fn => pending.delete(fn);
  function flush() {
    for (const fn of [...pending]) { pending.delete(fn); fn(); }
  }
  Object.assign(ctx.S, {stage:4, max:4, raced:3, lines:[0,0,0], counted:true});
  for (const mode of [1,2]) {
    ctx.flipDuel();
    assert.equal(ctx.SEASON, mode);
    for (let k = 0; k < 3; k++) {
      flush();
      assert(ctx.race.playing);
      ctx.race.finish();
      assert.equal(ctx.S.raced, k+1);
    }
    const p = byId("tugLive").querySelector(".tugL").textContent;
    flush();
    assert.equal(ctx.S.stage, 4);
    assert(byId("main").innerHTML.includes('class="tugL">' + p + '</b>'));
  }
  ctx.flipDuel();
  flush();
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
console.log(JSON.stringify({result,strips,quotes,replay:replay()}));

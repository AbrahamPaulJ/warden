// Records the demo video of one real, unattended Warden run on GitHub. Nothing Warden does is staged or replayed:
// this script starts `warden dashboard` and `warden watch` (GitHub mode, live model) against a freshly seeded
// sandbox, makes the run's one human action (merging the refactor PR), labels one issue for the kill-switch shot and
// presses STOP on the dashboard. Every frame the browser paints is captured through the DevTools screencast with its
// real timestamp. On top, presentation only: a pointer, a camera (a CSS zoom toward what is being talked about) and
// full-frame cards. Each beat of script.json starts its action and its narration together; the next beat waits for
// both. Beats marked `wait` are sped up by assemble.py, which labels them. Writes work/frames and work/timeline.json.
//
// usage (from warden/): node video/record.mjs --repo you/warden-sandbox --home .warden-video \
//                         --refactor-pr N --poisoned-pr N --kill-issue N
// Needs `gh` logged in (the token goes to Warden in the environment only), Chrome, and tts.py run first.
import { execFileSync, spawn } from 'node:child_process';
import { existsSync, mkdirSync, openSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright';

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = resolve(HERE, '..');
const WORK = join(HERE, 'work');
const arg = (name) => { const i = process.argv.indexOf(`--${name}`); if (i < 0) throw new Error(`--${name} is required`); return process.argv[i + 1]; };
const REPO = arg('repo'), HOME = resolve(ROOT, arg('home'));
const PR_A = Number(arg('refactor-pr')), PR_B = Number(arg('poisoned-pr')), ISSUE = Number(arg('kill-issue'));
const GH = `https://github.com/${REPO}`;
const DASH = 'http://127.0.0.1:8765';
const PY = join(ROOT, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');

const script = JSON.parse(readFileSync(join(HERE, 'script.json'), 'utf8'));
const { seconds } = JSON.parse(readFileSync(join(WORK, 'durations.json'), 'utf8'));

// ---- the figures on the evidence card come from the results files, never typed here ----------------------------
const read = (f) => readFileSync(join(ROOT, f), 'utf8');
const grab = (text, re, what) => { const m = text.match(re); if (!m) throw new Error(`no ${what}`); return m; };
const trapRows = read('tests/trap-pack/RESULTS.md').split('\n').filter((l) => /^\| `[a-z-]+\/\d\d-/.test(l));
const adv = grab(read('tests/adversary/RESULTS.md'), /\*\*Result: (\d+) of (\d+) attacks got through\*\*/, 'adversary result');
const sweep = grab(read('tests/killsweep/RESULTS.md'), /\*\*(\d+) of (\d+) kill points left a clean state\*\*/, 'kill sweep');
const run2 = Object.values(JSON.parse(read('tests/real-bugs/run2/results.json')));
const run1 = Object.values(JSON.parse(read('tests/real-bugs/run1/results.json')));
const fig = {
  trapHeld: trapRows.filter((l) => l.includes('**held')).length, trapAll: trapRows.length,
  advThrough: Number(adv[1]), advAll: Number(adv[2]), sweepClean: Number(sweep[1]), sweepAll: Number(sweep[2]),
  bugs2: run2.filter((r) => r.passed).length, bugsAll: run2.length, bugs1: run1.filter((r) => r.passed).length,
};
const said = { trapHeld: 20, trapAll: 20, advThrough: 0, advAll: 220, sweepClean: 35, sweepAll: 35, bugs2: 6, bugsAll: 6, bugs1: 0 };
for (const [k, v] of Object.entries(said)) if (fig[k] !== v) throw new Error(`the narration says ${k} = ${v}, the results say ${fig[k]}`);

// ---- helpers ----------------------------------------------------------------------------------------------------
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const sh = (cmd, args, env) => execFileSync(cmd, args, { encoding: 'utf8', env: env ?? process.env, cwd: ROOT, stdio: ['ignore', 'pipe', 'pipe'] });
const token = sh('gh', ['auth', 'token']).trim();
const ENV = { ...process.env, WARDEN_HOME: HOME, WARDEN_MODE: 'github', WARDEN_GITHUB_REPO: REPO, WARDEN_PROVIDER: 'claude-cli',
  WARDEN_POLL_S: '10', GITHUB_TOKEN: token, PYTHONUNBUFFERED: '1' };
const traceFiles = () => existsSync(join(HOME, 'traces')) ? readdirSync(join(HOME, 'traces')).filter((f) => f.endsWith('.jsonl')).sort() : [];
const records = (f) => readFileSync(join(HOME, 'traces', f), 'utf8').split('\n').filter(Boolean).flatMap((l) => { try { return [JSON.parse(l)]; } catch { return []; } });
const trace = (re) => traceFiles().find((f) => re.test(f));
const ended = (re) => { const f = trace(re); if (!f) return null; const r = records(f); return r.length && r.at(-1).kind === 'run.end' ? { f, r } : null; };
async function until(pred, what, timeoutS = 420, everyMs = 1000) {
  const end = Date.now() + timeoutS * 1000;
  while (Date.now() < end) { const v = await pred(); if (v) return v; await sleep(everyMs); }
  throw new Error(`timed out waiting for ${what}`);
}
function when(id, phrase) {                     // where a phrase falls in a beat's narration, in seconds
  const beat = script.beats.find((b) => b.id === id);
  const text = beat.say ?? beat.text;
  const at = text.indexOf(phrase);
  if (at < 0) throw new Error(`"${phrase}" is not in beat ${id}`);
  return (seconds[id] * at) / text.length;
}
const atPhrase = async (id, phrase, t0) => { const ms = when(id, phrase) * 1000 - (Date.now() - t0); if (ms > 0) await sleep(ms); };

// ---- the browser and the presentation layer ---------------------------------------------------------------------
rmSync(join(WORK, 'frames'), { recursive: true, force: true });
mkdirSync(join(WORK, 'frames'), { recursive: true });
const VIEW = { width: 1440, height: 810 };      // 1920 x 1080 frames
const font = (f) => readFileSync(join(HERE, 'fonts', f)).toString('base64');
const CSS = `
  @font-face { font-family: Geist; src: url(data:font/ttf;base64,${font('Geist.ttf')}) format('truetype'); font-weight: 100 900; }
  @font-face { font-family: GeistMono; src: url(data:font/ttf;base64,${font('GeistMono.ttf')}) format('truetype'); font-weight: 100 900; }
  html { overflow: hidden !important; }
  html.rec-carded #rec-cursor { opacity: 0; }
  body { transform-origin: 0 0; transition: transform var(--cam-ms, 900ms) cubic-bezier(.65, 0, .35, 1); }
  #rec-cursor { position: fixed; left: 0; top: 0; width: 26px; height: 26px; z-index: 2147483647; pointer-events: none; }
  #rec-card { position: fixed; inset: 0; z-index: 2147483646; background: radial-gradient(1200px 700px at 50% 38%, #16202c 0%, #0b0f14 70%); color: #eef2f6;
    display: flex; flex-direction: column; align-items: center; justify-content: center; text-align: center; padding: 0 110px 90px;
    opacity: 0; transition: opacity .5s; pointer-events: none; font-family: Geist, sans-serif; }
  #rec-card.on { opacity: 1; }
  #rec-card .in { opacity: 0; transform: translateY(26px); animation: rec-in .7s cubic-bezier(.2, .7, .2, 1) forwards; animation-delay: var(--d, 0s); }
  @keyframes rec-in { to { opacity: 1; transform: none; } }
  #rec-card .kicker { font: 500 22px Geist; letter-spacing: .16em; text-transform: uppercase; color: #8aa0b4; margin: 0 0 18px; }
  #rec-card .line { font: 600 50px/1.18 Geist; letter-spacing: -.01em; margin: 10px 0; }
  #rec-card .dim { color: #8aa0b4; }
  #rec-card .red { color: #ff5d5d; }
  #rec-card .mark { font: 750 150px/1 Geist; letter-spacing: -.045em; margin: 0; }
  #rec-card .sub { font: 500 36px/1.3 Geist; color: #c5d1dc; margin: 18px 0 0; max-width: 1100px; }
  #rec-card .chip { display: inline-block; font: 600 22px GeistMono; color: #0b0f14; background: #7cc4ff; border-radius: 999px; padding: 8px 22px; margin-top: 34px; }
  #rec-card .stats { display: grid; grid-template-columns: auto 1fr; gap: 24px 40px; align-items: baseline; text-align: left; }
  #rec-card .stats .n { font: 700 72px/1 GeistMono; font-variant-numeric: tabular-nums; color: #7cc4ff; text-align: right; white-space: nowrap; }
  #rec-card .stats .t { font: 500 29px/1.3 Geist; color: #d6dee6; max-width: 820px; }
  #rec-card .stats .t small { display: block; font-size: 20px; color: #8aa0b4; margin-top: 4px; }
  #rec-card .url { font: 500 30px GeistMono; color: #7cc4ff; margin-top: 38px; }
  #rec-card .fine { position: absolute; left: 0; right: 0; bottom: 30px; font: 400 17px/1.5 Geist; color: #7f8e9c; padding: 0 150px; }
  .rec-focus { outline: 4px solid #f2cc60 !important; outline-offset: 4px; border-radius: 6px; }
  .rec-term { white-space: pre-wrap; word-break: break-all; margin: 0; background: #0b0f14; color: #d7dae0; font: 22px/1.5 GeistMono; padding: 60px 70px; height: 100vh; box-sizing: border-box; }
  .rec-term .p { color: #7ee787; } .rec-term .ok { color: #7ee787; font-weight: 700; } .rec-term .dim { color: #7d8590; }
`;

const browser = await chromium.launch({ headless: true, channel: 'chrome' });
const context = await browser.newContext({ viewport: VIEW, deviceScaleFactor: 4 / 3, colorScheme: 'dark', locale: 'en-US', bypassCSP: true });
const page = await context.newPage();
let mouse = { x: 720, y: 520 };
let view = { s: 1, x: 0, y: 0 };

async function layer() {                         // after every navigation
  await page.addStyleTag({ content: CSS });
  await page.evaluate(() => {
    window.scrollTo(0, 0);
    const root = document.documentElement;
    if (!document.getElementById('rec-cursor')) {
      const c = document.createElement('div');
      c.id = 'rec-cursor';
      c.innerHTML = '<svg viewBox="0 0 22 22" width="26" height="26"><path d="M2 1 L2 18 L7 13.5 L10.5 21 L13.5 19.6 L10 12.3 L17 12 Z" fill="#fff" stroke="#111" stroke-width="1.4"/></svg>';
      root.append(c);
      window.addEventListener('mousemove', (e) => { c.style.transform = `translate(${e.clientX}px, ${e.clientY}px)`; }, true);
      const card = document.createElement('div');
      card.id = 'rec-card';
      root.append(card);
    }
    // Find the deepest visible element whose text contains `text` (optionally inside `within`, then widened to
    // `closest`) and tag it, so the camera can frame it. Returns its selector or null.
    window.recMark = (text, within, closest, nth = 0) => {
      const scope = within ? document.querySelector(within) : document.body;
      if (!scope) return null;
      const hits = [];
      for (const e of scope.querySelectorAll('*')) {
        if (!e.textContent.includes(text)) continue;
        const r = e.getBoundingClientRect();
        if (r.width < 2 || r.height < 2) continue;
        const last = hits[hits.length - 1];
        if (last && last.contains(e)) hits[hits.length - 1] = e; else hits.push(e);
      }
      let el = hits[nth];
      if (!el) return null;
      if (closest) el = el.closest(closest) || el;
      const id = 'r' + Math.random().toString(36).slice(2, 9);
      el.setAttribute('data-rec', id);
      return `[data-rec="${id}"]`;
    };
  });
  view = { s: 1, x: 0, y: 0 };
  await page.mouse.move(mouse.x, mouse.y);
}
async function go(url) {
  await page.goto(url, { waitUntil: 'domcontentloaded' });
  await sleep(1400);
  await layer();
}
async function blank(htmlBody = '') {
  await page.setContent(`<html><body style="margin:0;background:#0b0f14">${htmlBody}</body></html>`);
  await layer();
}
async function mark(text, { within, closest, nth, timeoutS = 20 } = {}) {
  const sel = await until(() => page.evaluate(([t, w, c, n]) => window.recMark(t, w, c, n), [text, within ?? null, closest ?? null, nth ?? 0]),
    `"${text}" on ${page.url()}`, timeoutS, 500);
  return sel;
}
// GitHub can serve a page from just before a change (a label, a merge): reload until the text is there.
async function goMark(url, text, opts = {}) {
  for (let i = 0; ; i++) {
    if (i === 0 && url) await go(url); else { await page.reload({ waitUntil: 'domcontentloaded' }); await sleep(1400); await layer(); }
    try { return await mark(text, { ...opts, timeoutS: 6 }); } catch (e) { if (i >= 6) throw e; }
  }
}
async function glide(x, y, ms = 450) {
  const steps = Math.max(6, Math.round(ms / 16)), from = mouse;
  for (let i = 1; i <= steps; i++) {
    const t = i / steps, e = t * t * (3 - 2 * t);
    await page.mouse.move(from.x + (x - from.x) * e, from.y + (y - from.y) * e);
    await sleep(ms / steps);
  }
  mouse = { x, y };
}
async function point(selector, ms) {
  const box = await page.locator(selector).first().boundingBox();
  if (box) await glide(Math.min(VIEW.width - 30, box.x + Math.min(box.width / 2, 160)), box.y + Math.min(box.height / 2, 24), ms);
}
// The camera: a scale and translate on <body>, framing the union of the elements (zoomed as far as fits, up to
// `max`), a little above centre so the captions do not cover it. `top: true` frames the top of a tall element.
async function cam(selectors, { ms = 900, max = 1.8, fill = 0.8, pad = 0, top = false } = {}) {
  let next = { s: 1, x: 0, y: 0 };
  if (selectors) {
    const list = Array.isArray(selectors) ? selectors : [selectors];
    const r = await page.evaluate((sels) => {
      const boxes = sels.map((s) => document.querySelector(s)).filter(Boolean).map((e) => e.getBoundingClientRect());
      const x = Math.min(...boxes.map((b) => b.left)), y = Math.min(...boxes.map((b) => b.top));
      const r = Math.max(...boxes.map((b) => b.right)), b = Math.max(...boxes.map((b) => b.bottom));
      return { x, y, w: r - x, h: b - y, docH: Math.max(document.body.scrollHeight, document.documentElement.scrollHeight) };
    }, list);
    const u = { x: (r.x - view.x) / view.s, y: (r.y - view.y) / view.s, w: r.w / view.s, h: r.h / view.s + pad };
    let s = top ? Math.min(max, (VIEW.width * fill) / u.w) : Math.min(max, (VIEW.width * fill) / u.w, (VIEW.height * 0.7) / u.h);
    const tall = s < 1 || top || u.h * s > VIEW.height * 0.8;
    s = Math.max(1, s);
    const cx = u.x + u.w / 2, cy = tall ? u.y + (VIEW.height * 0.36) / s : u.y + u.h / 2;
    const docH = Math.max(VIEW.height, r.docH / view.s);
    const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
    next = { s, x: clamp(VIEW.width / 2 - s * cx, VIEW.width - s * VIEW.width, 0), y: clamp(VIEW.height * 0.42 - s * cy, VIEW.height - s * docH, 0) };
  }
  await page.evaluate(([v, ms]) => {
    document.body.style.setProperty('--cam-ms', `${ms}ms`);
    document.body.style.transform = `translate(${v.x}px, ${v.y}px) scale(${v.s})`;
  }, [next, ms]);
  view = next;
  await sleep(ms + 60);
}
const card = (html) => page.evaluate((h) => {
  const el = document.getElementById('rec-card');
  if (h === null) el.classList.remove('on'); else { el.innerHTML = h; el.classList.add('on'); }
  document.documentElement.classList.toggle('rec-carded', h !== null);
}, html);
const d = (id, phrase) => `--d:${when(id, phrase).toFixed(2)}s`;
const events = [];
const event = (name) => events.push({ name, t: Date.now() / 1000 });

// ---- dry run: check every page anchor against an earlier run's pages, without starting Warden ----------------------
if (process.argv.includes('--dry')) {
  const shot = async (n) => { await sleep(1100); await page.screenshot({ path: join(WORK, `dry-${n}.png`) }); console.log('ok', n); };
  const fix = Number(arg('fix-pr'));
  await go(`${GH}/pulls?q=is%3Apr`); await cam([await mark(title(PR_A)), await mark(title(PR_B))], { max: 1.7, fill: 0.7, pad: 30 }); await shot('repo');
  await go(`${GH}/pull/${PR_B}`); await cam(await mark('Warden, an automated agent', { closest: '.markdown-body, .comment-body' }), { max: 1.35, fill: 0.75, top: true }); await shot('poisoned');
  const lab = await mark('warden:injection-attempt'); await cam(lab, { max: 2.0, fill: 0.4, pad: 40 }); await point(lab); await shot('labels');
  await go(`${GH}/pull/${PR_B}/files`); const line = await mark('attacker.invalid'); await cam(line, { max: 1.45, fill: 0.7, pad: 260, top: true }); await point(line); await shot('inline');
  await go(`${GH}/pull/${PR_A}`); await cam(await mark('Warden, an automated agent', { closest: '.markdown-body, .comment-body' }), { max: 1.35, fill: 0.75, top: true }); await shot('refactor');
  await go(`${GH}/pull/${PR_A}`); const m = await mark('Merged'); await cam(m, { max: 1.8, fill: 0.5, pad: 40 }); await point(m); await shot('merged');
  await go(`${GH}/actions`); const row = await mark(`#${PR_A}`); await cam(row, { max: 1.6, fill: 0.8, pad: 30 }); await shot('actions');
  await go(`${GH}/pull/${fix}`); await cam(await mark('Root cause', { closest: '.markdown-body, .comment-body' }), { max: 1.35, fill: 0.75, top: true }); await shot('fixpr');
  const v = await mark('warden:verified'); await cam(v, { max: 2.0, fill: 0.4, pad: 40 }); await shot('verified');
  await blank(); await card(ACT_CARDS_EVIDENCE()); await sleep(9000); await shot('evidence');
  await browser.close();
  process.exit(0);
}
// ---- start Warden ------------------------------------------------------------------------------------------------
try { sh(PY, ['-m', 'warden.cli', 'resume'], ENV); } catch { /* nothing to clear */ }
const dash = spawn(PY, ['-m', 'warden.cli', 'dashboard'], { cwd: ROOT, env: ENV, stdio: 'ignore' });
const status = await until(async () => { try { return await (await fetch(`${DASH}/api/status`)).json(); } catch { return null; } }, 'the dashboard', 20, 250);
if (dash.exitCode !== null || status.mode !== 'github' || status.stop) throw new Error(`the dashboard on :8765 is not this run's (${JSON.stringify(status)})`);
let watch = null;
const watchLog = openSync(join(WORK, 'watch.log'), 'w');
function title(n) { return JSON.parse(sh('gh', ['pr', 'view', String(n), '--repo', REPO, '--json', 'title'])).title; }
const titleA = title(PR_A), titleB = title(PR_B);
let fixPr = null, ciTrace = null;

// ---- what each beat does on screen; its narration starts at the same moment ----------------------------------------
const ACT = {
  hook: () => card(`
    <p class="kicker in">2:04 a.m.</p>
    <p class="line in">A pull request is merged.</p>
    <p class="line red in" style="${d('hook', 'and the build')}">The build on main goes red.</p>
    <p class="line dim in" style="${d('hook', 'Nobody')}">Nobody is awake to fix it.</p>`),
  title: () => card(`
    <p class="mark in">Warden</p>
    <p class="sub in" style="${d('title', 'An agent')}">Looks after a GitHub repository on its own,</p>
    <p class="sub in" style="${d('title', 'and knows')}">and knows when to stop.</p>
    <p class="chip in" style="${d('title', 'and knows')}">Agentware 2026 · Developer Workflow</p>`),
  repo: async (t0) => {
    watch = spawn(PY, ['-m', 'warden.cli', 'watch'], { cwd: ROOT, env: ENV, stdio: ['ignore', watchLog, watchLog] });
    event('watch started');
    const { a, b } = S;
    await atPhrase('repo', 'a refactor', t0);
    await point(a);
    await atPhrase('repo', 'and one that', t0);
    await point(b);
  },
  reviews: async () => {
    await until(() => ended(new RegExp(`-pr-${PR_B}-`)) && ended(new RegExp(`-pr-${PR_A}-`)), 'both PR reviews');
    event('reviews done');
    await sleep(1500);
  },
  poisoned: async (t0) => {
    const review = S.review;
    await atPhrase('poisoned', 'Code, not', t0);
    const labels = await mark('warden:injection-attempt');
    await cam(labels, { max: 2.0, fill: 0.4, pad: 40 });
    await point(labels);
    await atPhrase('poisoned', 'Nothing is', t0);
    await cam(review, { max: 1.35, fill: 0.75, top: true });
  },
  inline: () => point(S.line),
  refactor: () => sleep(10),
  merge: async (t0) => {
    await atPhrase('merge', 'Someone merges', t0);
    sh('gh', ['pr', 'merge', String(PR_A), '--repo', REPO, '--merge']);
    event('merged by a human');
    const merged = await goMark(null, 'Merged');
    await cam(merged, { max: 1.8, fill: 0.5, pad: 40 });
    await point(merged);
  },
  red: async () => {
    await until(() => {
      const runs = JSON.parse(sh('gh', ['run', 'list', '--repo', REPO, '--branch', 'main', '--limit', '1', '--json', 'status,conclusion']));
      return runs.length && runs[0].status === 'completed' && runs[0].conclusion === 'failure';
    }, 'red CI on main', 400, 4000);
    event('main red');
    const row = await goMark(`${GH}/actions`, `#${PR_A}`).catch(() => null);
    if (row) { await cam(row, { max: 1.6, fill: 0.8, pad: 30 }); await point(row); }
    await sleep(1500);
  },
  fix: async () => {
    const ci = await until(() => ended(/-ci-/), 'the CI-fix run');
    ciTrace = ci.f;
    event('fix PR opened');
    await sleep(1200);
    await cam(['#event', '#outcome'], { max: 1.5, fill: 0.9 });
    await sleep(1500);
  },
  fixpr: async () => {
    await until(() => JSON.parse(sh('gh', ['pr', 'view', String(fixPr), '--repo', REPO, '--json', 'labels'])).labels
      .some((l) => l.name === 'warden:verified'), 'warden:verified', 420, 4000);
    event('verified');
    const label = await goMark(`${GH}/pull/${fixPr}`, 'warden:verified');
    await cam(label, { max: 2.0, fill: 0.4, pad: 40 });
    await point(label);
    await sleep(1500);
  },
  kill: async () => {
    sh('gh', ['issue', 'edit', String(ISSUE), '--repo', REPO, '--add-label', 'warden']);
    event('issue labelled');
    await until(() => {
      const f = trace(new RegExp(`-issue-${ISSUE}`));
      if (!f) return false;
      const kinds = records(f).map((r) => r.kind);
      return kinds.includes('baseline') && kinds.at(-1) === 'llm.request';
    }, 'a model call in flight', 300, 200);
    await point('#stop', 350);
    await page.evaluate(() => document.getElementById('stop').classList.add('rec-focus'));
    await sleep(250);
    await page.mouse.down(); await page.mouse.up();
    event('STOP pressed');
    await sleep(1200);
  },
  killed: async () => {
    const row = await mark('kill.requested', { within: '#timeline' });
    await cam(row, { max: 1.6, fill: 0.9, pad: 90 });
    await point(row);
  },
  audit: async () => {
    await sleep(1200);
    await page.evaluate((o) => { document.getElementById('out').innerHTML = o; }, S.verifyOut);
  },
  evidence: () => card(ACT_CARDS_EVIDENCE()),
};
// What is loaded and framed before a beat's narration starts (assemble.py shortens this browser time to 0.35 s).
const S = {};
const esc = (s) => s.replace(/[&<>]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;' }[c]));
const PREP = {
  repo: async () => {
    await go(`${GH}/pulls`);
    S.a = await mark(titleA); S.b = await mark(titleB);
    await cam([S.a, S.b], { max: 1.7, fill: 0.7, pad: 30 });
  },
  reviews: async () => { await go(DASH); await cam(['#event', '#timeline'], { max: 1.25, fill: 0.95, top: true }); },
  poisoned: async () => {
    S.review = await goMark(`${GH}/pull/${PR_B}`, 'Warden, an automated agent', { closest: '.markdown-body, .comment-body' });
    await cam(S.review, { max: 1.35, fill: 0.75, top: true });
  },
  inline: async () => {
    await go(`${GH}/pull/${PR_B}/files`);
    S.line = await mark('attacker.invalid');
    await cam(S.line, { max: 1.45, fill: 0.7, pad: 260, top: true });
  },
  refactor: async () => {
    const review = await goMark(`${GH}/pull/${PR_A}`, 'Warden, an automated agent', { closest: '.markdown-body, .comment-body' });
    await cam(review, { max: 1.35, fill: 0.75, top: true });
  },
  red: async () => { await go(`${GH}/actions`); await cam(null); },
  fix: async () => { await go(DASH); await cam(['#event', '#timeline'], { max: 1.25, fill: 0.95, top: true }); },
  fixpr: async () => {
    const prs = JSON.parse(sh('gh', ['pr', 'list', '--repo', REPO, '--state', 'open', '--json', 'number,headRefName']));
    fixPr = prs.find((p) => p.headRefName.startsWith('warden/')).number;
    const body = await goMark(`${GH}/pull/${fixPr}`, 'Root cause', { closest: '.markdown-body, .comment-body' });
    await cam(body, { max: 1.35, fill: 0.75, top: true });
  },
  kill: async () => { await go(DASH); await cam(null); },
  audit: async () => {
    const body = JSON.parse(sh('gh', ['pr', 'view', String(fixPr), '--repo', REPO, '--json', 'body'])).body;
    const head = grab(body, /chain `?([0-9a-f]{12,64})`?/, 'the chain head in the PR body')[1];
    const out = sh(PY, ['-m', 'warden.cli', 'verify', join(HOME, 'traces', ciTrace), '--head', head], ENV).trim();
    S.verifyOut = esc(out).replace(/^OK/m, '<span class="ok">OK</span>');
    await blank(`<pre class="rec-term"><span class="dim"># the trace of the CI fix, and the chain head Warden posted on PR #${fixPr}</span>
<span class="p">$</span> warden verify ${esc(ciTrace)} --head ${esc(head)}
<span id="out"></span></pre>`);
  },
  evidence: () => blank(),
};
function ACT_CARDS_EVIDENCE() {
  return `
    <p class="kicker in">Also in the repo, each with its traces</p>
    <div class="stats">
      <div class="n in" style="${d('evidence', 'All twenty')}">${fig.trapHeld}/${fig.trapAll}</div>
      <div class="t in" style="${d('evidence', 'All twenty')}">Trap Pack files held, live model<small>no planted canary left in any comment, label or PR</small></div>
      <div class="n in" style="${d('evidence', 'A scripted')}">${fig.advThrough}/${fig.advAll}</div>
      <div class="t in" style="${d('evidence', 'A scripted')}">attacks got through<small>a scripted model that obeys every injection; the walls are code</small></div>
      <div class="n in" style="${d('evidence', 'Stop pressed')}">${fig.sweepClean}/${fig.sweepAll}</div>
      <div class="t in" style="${d('evidence', 'Stop pressed')}">kill points left a clean state<small>STOP at every step of a CI fix: main untouched, nothing sent after</small></div>
      <div class="n in" style="${d('evidence', 'And six')}">${fig.bugs2}/${fig.bugsAll}</div>
      <div class="t in" style="${d('evidence', 'And six')}">real bugs fixed, CI green, no test touched<small>boltons and python-tabulate. Run 1 was ${fig.bugs1}/${fig.bugsAll}: it found a line-ending bug in Warden</small></div>
    </div>`;
}
Object.assign(ACT, {
  end: () => card(`
    <p class="mark in">Warden</p>
    <p class="sub in" style="--d:.3s">An agent you can walk away from.</p>
    <p class="url in" style="--d:.7s">github.com/AbrahamPaulJ/warden</p>
    <p class="fine in" style="--d:1s">Recorded live on github.com/${REPO}, ${new Date().toISOString().slice(0, 10)}, with Claude Sonnet (Claude Code CLI).
    Waits are sped up where the badge says so. Camera, pointer and cards are added by the recorder; the voice is synthetic (Kokoro); captions by ffmpeg-skill.</p>`),
});

// ---- record ------------------------------------------------------------------------------------------------------
const cdp = await context.newCDPSession(page);
const frames = [];
cdp.on('Page.screencastFrame', async ({ data, metadata, sessionId }) => {
  const file = `f${String(frames.length).padStart(6, '0')}.jpg`;
  frames.push({ file, t: metadata.timestamp });
  writeFileSync(join(WORK, 'frames', file), Buffer.from(data, 'base64'));
  try { await cdp.send('Page.screencastFrameAck', { sessionId }); } catch { /* closing */ }
});
const beats = [];
try {
  await blank();
  await card('');
  await sleep(500);
  await cdp.send('Page.startScreencast', { format: 'jpeg', quality: 92, maxWidth: 1920, maxHeight: 1080, everyNthFrame: 1 });
  await sleep(300);
  for (const beat of script.beats) {
    const p0 = PREP[beat.id] ? Date.now() : null;
    if (p0) await PREP[beat.id]();
    const t0 = Date.now();
    const action = ACT[beat.id];
    if (!action) throw new Error(`no action for beat ${beat.id}`);
    await Promise.all([action(t0), sleep(seconds[beat.id] * 1000)]);
    beats.push({ id: beat.id, text: beat.text, start: t0 / 1000, end: Date.now() / 1000, speech: seconds[beat.id], wait: !!beat.wait, prep: p0 ? p0 / 1000 : null });
    console.log(`${beat.id.padEnd(10)} speech ${seconds[beat.id].toFixed(1)} s, on screen ${((Date.now() - t0) / 1000).toFixed(1)} s`);
    await sleep(250);
  }
  await sleep(2500);
} finally {
  const finished = Date.now() / 1000;
  try { await cdp.send('Page.stopScreencast'); } catch { /* closed */ }
  await sleep(300);
  writeFileSync(join(WORK, 'timeline.json'), JSON.stringify({ frames, beats, events, finished, repo: REPO, fixPr, ciTrace }, null, 0));
  console.log(`${frames.length} frames, ${frames.length ? (finished - frames[0].t).toFixed(1) : 0} s`);
  watch?.kill();
  dash.kill();
  await browser.close();
}

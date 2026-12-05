// swissroom viewer. Everything from the run goes in with textContent: nothing an agent prints becomes markup.
const $ = id => document.getElementById(id);
const el = (tag, cls, text) => {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
};
const plural = (n, w) => `${n} ${w}${n === 1 ? '' : 's'}`;
const cells = new Map(), squares = new Map();
// follow the newest cell only while the run is live and the reader has not scrolled up
let live = false, follow = true;
addEventListener('scroll', () => { follow = innerHeight + scrollY > document.body.scrollHeight - 120; });
const RUNNER = /^(python[\d.]*|Rscript|R|bash|sh|zsh|node|julia|perl)$/;  // shown as the language tag instead

async function openFile(path, fallback) {
  $('vname').textContent = path;
  $('vcode').textContent = 'Loading…';
  $('viewer').showModal();
  try {
    const r = await fetch(`/file?run=${encodeURIComponent(RUN)}&path=${encodeURIComponent(path)}`);
    $('vcode').textContent = r.ok ? pretty(path, await r.text()) : (fallback ?? 'This file is no longer in the run folder.');
  } catch { $('vcode').textContent = fallback ?? 'Could not read the file.'; }
}

// JSON files are shown indented; anything that does not parse is shown as it is
function pretty(path, text) {
  if (!/\.json$/i.test(path)) return text;
  try { return JSON.stringify(JSON.parse(text), null, 2); } catch { return text; }
}

function block(parent, cls, text, summary, open) {
  const pre = el('pre', cls, text);
  if (!summary) return parent.append(pre);
  const d = el('details');
  d.open = open;
  d.append(el('summary', null, summary), pre);
  parent.append(d);
}

function action(u, body) {
  const head = el('div', 'head');
  head.append(el('span', 'tool', u.tool));
  const word = { running: 'running…', ok: 'ok', failed: 'failed', suspect: 'suspect' }[u.status];
  head.append(el('span', 'status ' + u.status, u.error ? `${word}: ${u.error}` : word));
  for (const l of new Set(u.snippets.map(s => s.language).filter(Boolean))) head.append(el('span', 'tag lang', l));
  for (const p of new Set(u.programs.filter(p => !RUNNER.test(p)))) head.append(el('span', 'tag', p));
  for (const lib of new Set(u.snippets.flatMap(s => s.libraries))) head.append(el('span', 'tag', lib));
  body.append(head);

  if (u.command) {
    const lines = u.command.split('\n').length;
    block(body, 'cmd', u.command, lines > 14 ? `command, ${plural(lines, 'line')}` : null, false);
  } else if (u.path || u.input) body.append(el('pre', 'cmd', u.path || u.input));

  for (const s of u.snippets) {
    if (s.how === 'written' || s.how === 'edit') {
      const b = el('button', 'tag script', `${s.how === 'edit' ? 'edited' : 'wrote'} ${s.path}`);
      b.onclick = () => openFile(s.path, s.code);
      const row = el('div', 'label');
      row.append(b, document.createTextNode(` ${s.language || 'text'}, ${plural(s.lines, 'line')}`));
      body.append(row);
      block(body, 'code', s.code, 'show what was written', false);
    } else if (!u.command) block(body, 'code', s.code, null);  // inline code is already in the command
  }
  for (const p of u.ran || []) {
    const b = el('button', 'tag script', `ran ${p}`);
    b.onclick = () => openFile(p);
    const row = el('div', 'label');
    row.append(b);
    body.append(row);
  }
  if (u.signal && u.status !== 'ok') body.append(el('div', 'signal', u.signal));
  if (u.output) block(body, 'out', u.output, `output, ${plural(u.output_lines, 'line')}`, u.status !== 'ok' || u.output_lines <= 12);
}

function render(u) {
  const fresh = !cells.has(u.id);
  const cell = cells.get(u.id) || el('article');
  cell.className = `cell ${u.type} ${u.status || ''}${u.type === 'result' && u.is_error ? ' bad' : ''}`;
  cell.id = 'u' + u.n;
  cell.replaceChildren(el('div', 'n', u.n));
  const body = el('div', 'body');
  if (u.type === 'action') action(u, body);
  else if (u.type === 'prompt') {
    body.append(el('div', 'label', `Prompt, turn ${u.turn}`), el('div', null, u.text));
    body.lastChild.style.whiteSpace = 'pre-wrap';
  } else if (u.type === 'result') body.textContent = `Turn ${u.turn} done: ${plural(u.steps ?? 0, 'step')}, $${(u.cost || 0).toFixed(2)}, ${u.seconds}s`;
  else body.textContent = u.text;
  cell.append(body);
  if (fresh) { cells.set(u.id, cell); $('cells').append(cell); }

  if (u.type === 'action') {
    const sq = squares.get(u.id) || el('button');
    sq.className = u.status + (u.wrote.length ? ' wrote' : '');
    sq.title = `${u.n}: ${u.tool} ${u.status}${u.error ? ' (' + u.error + ')' : ''}${u.wrote.length ? ', wrote ' + u.wrote.join(', ') : ''}`;
    sq.setAttribute('aria-label', sq.title);
    if (!squares.has(u.id)) {
      squares.set(u.id, sq);
      sq.onclick = () => {
        cell.scrollIntoView({ block: 'start' });
        cell.classList.remove('flash'); void cell.offsetWidth; cell.classList.add('flash');
      };
      $('strip').append(sq);
    }
  }
  if (live && follow) scrollTo(0, document.body.scrollHeight);
}

function given(g) {
  const st = $('state');
  st.textContent = g.state;
  live = g.state === 'running';
  document.body.classList.toggle('live', live);  // shows the working dots under the last cell
  st.className = g.state === 'running' ? 'running' : g.state === 'finished' ? 'finished' : 'bad';
  const dl = el('dl');
  dl.append(el('dt', null, 'Files'));
  const files = el('dd');
  const names = Object.keys(g.files || {});
  if (!names.length) files.textContent = 'none';
  for (const n of names) {
    const row = el('div');
    row.append(el('span', 'mono', n), el('span', 'hash mono', 'sha256 ' + g.files[n].slice(0, 12)));
    files.append(row);
  }
  dl.append(files);
  (g.turns || []).forEach((t, i) => {
    dl.append(el('dt', null, g.turns.length > 1 ? `Prompt ${i + 1}` : 'Prompt'), el('dd', 'prompt', t));
  });
  const env = g.environment;
  if (env) {
    const norm = n => n.toLowerCase().replace(/[-_.]+/g, '-');
    const dd = el('dd');
    for (const [lang, key] of [['Python', 'python'], ['R', 'r']]) {
      if (!env[key]) continue;
      const got = Object.fromEntries(Object.entries(env[key]).map(([n, v]) => [norm(n), v]));
      const asked = env.spec[key].map(n => `${n} ${got[norm(n)] || ''}`.trim()).join(', ');
      const row = el('div');
      row.append(document.createTextNode(`${lang} ${env[key + '_version']} with `), el('span', 'mono', asked),
        el('span', 'hash', `${Object.keys(env[key]).length} packages in all, read-only`));
      dd.append(row);
    }
    dl.append(el('dt', null, 'Installed'), dd);
  }
  dl.append(el('dt', null, 'Harness'), el('dd', null, `${g.harness || '?'}, network ${g.net || 'none'}, started ${g.started || '?'}`));
  $('files').replaceChildren(dl);
}

function table(rows, cls) {
  const t = el('table');
  for (const r of rows) {
    const tr = el('tr');
    r.forEach((c, i) => tr.append(el('td', i ? cls : null, c)));
    t.append(tr);
  }
  return t;
}

function summary(s) {
  const box = $('summary'), a = s.actions;
  box.replaceChildren();
  const counts = el('div', 'counts');
  counts.append(el('span', null, plural(a.total, 'action')), el('span', 'ok', `${a.ok} ok`));
  if (a.failed) counts.append(el('span', 'failed', `${a.failed} failed`));
  if (a.suspect) counts.append(el('span', 'suspect', `${a.suspect} suspect`));
  box.append(counts);
  const h = s.harness || {};
  if (h.name) box.append(el('p', 'quiet', [h.name, h.version, h.model].filter(Boolean).join(' ') + (s.cost_usd ? `, $${s.cost_usd.toFixed(2)}` : '')));
  const section = (title, rows, cls = 'num') => {
    if (!rows.length) return;
    box.append(el('div', 'group', title), table(rows, cls));
  };
  section('Failures by kind (provisional)', Object.entries(a.errors));
  section('Languages', Object.entries(s.languages).map(([k, v]) => [k, v.version || '', `${plural(v.snippets, 'snippet')}, ${plural(v.lines, 'line')}`]), 'v');
  section('Libraries', s.libraries.map(l => [l.name, l.version || (l.where === 'standard library' ? 'stdlib' : l.where ? 'loaded' : live ? '' : 'not loaded'), l.language || '']), 'v');
  section('Tools', Object.entries(s.tools));
  section('Programs', Object.entries(s.programs).slice(0, 20));

  const list = el('div', 'list');
  for (const sc of s.scripts) {
    const b = el('button', null, sc.path);
    b.onclick = () => openFile(sc.path);
    list.append(b, el('span', 'quiet', `${sc.language}${sc.lines ? ', ' + plural(sc.lines, 'line') : ''}, written in ${sc.written_in}` +
      (sc.ran_in.length ? `, ran in ${sc.ran_in.join(', ')}` : ', never run')));
  }
  if (s.scripts.length) $('scripts').replaceChildren(list);
}

const hosts = new Map();
function net(x) {
  const key = `${x.allowed ? (x.error ? 'failed ' : '') : 'denied '}${x.host}:${x.port}${x.error ? ' (' + x.error + ')' : ''}`;
  let row = hosts.get(key);
  if (!row) {
    if (!hosts.size) $('net').replaceChildren();
    row = { n: 0, bytes: 0, e: el('div', x.allowed && !x.error ? null : 'denied') };
    hosts.set(key, row);
    $('net').append(row.e);
  }
  row.n += 1;
  row.bytes += x.down || 0;
  row.e.textContent = `${key}  ×${row.n}${row.bytes ? '  ' + Math.round(row.bytes / 1024) + ' kB' : ''}`;
}

function work(files) {
  const list = el('div', 'list');
  for (const f of files) {
    const b = el('button', null, f);
    b.onclick = () => openFile(f);
    list.append(b);
  }
  $('work').replaceChildren(files.length ? list : el('p', 'quiet', 'Empty.'));
}

const es = new EventSource('/events?run=' + encodeURIComponent(RUN));
const on = (name, fn) => es.addEventListener(name, m => fn(JSON.parse(m.data)));
on('unit', render); on('given', given); on('summary', summary); on('net', net); on('work', work);

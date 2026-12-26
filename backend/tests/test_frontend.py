"""Ejecuta el <script> de frontend/index.html en Node (módulo vm) con un DOM simulado mínimo.

No hay navegador ni jsdom: se prueba la lógica, no el diseño ni el comportamiento real del DOM.
"""
import io, json, re, shutil, subprocess, tempfile, unittest, zipfile
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent

HARNESS = r"""
const vm = require('vm'), fs = require('fs'), assert = require('assert');
const html = fs.readFileSync(process.argv[2], 'utf8');
const script = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)][1][1];
const tick = async () => { for (let i = 0; i < 25; i++) await new Promise(setImmediate); };
const ID = 'a'.repeat(32), SHA = 'b'.repeat(64);

function boot({ history, routes = {}, image = [100, 100] } = {}) {
  const env = { calls: [], timers: [], clicks: [], readers: [], draws: 0, store: {}, focused: [] };
  function element(tag, id) {
    const classes = new Set(), listeners = {}, attrs = {};
    let text = '';
    const el = {
      tag, id, children: [], dataset: {}, style: {}, value: '', files: null, checked: false, disabled: false,
      textWrites: 0,
      classList: {
        add: (...c) => c.forEach(x => classes.add(x)), remove: (...c) => c.forEach(x => classes.delete(x)),
        contains: c => classes.has(c),
        toggle: (c, on) => { on = on === undefined ? !classes.has(c) : !!on; classes[on ? 'add' : 'delete'](c); return on; }
      },
      get textContent() { return text + el.children.map(c => c.textContent || '').join(''); },
      set textContent(v) { text = String(v); el.children = []; el.textWrites++; },
      set innerHTML(v) {}, set className(v) { classes.clear(); String(v).split(' ').forEach(c => classes.add(c)); },
      addEventListener: (n, f) => { (listeners[n] = listeners[n] || []).push(f); },
      fire: (n, e) => (listeners[n] || []).forEach(f => f(e || { preventDefault() {} })),
      setAttribute: (n, v) => { attrs[n] = v; }, getAttribute: n => attrs[n] || null,
      removeAttribute: n => { delete attrs[n]; },
      appendChild: c => { el.children.push(c); return c; }, append: (...c) => el.children.push(...c.filter(x => typeof x === 'object')),
      insertBefore: c => { el.children.push(c); return c; }, remove() {},
      click() { env.clicks.push(el); el.fire('click'); }, focus() { env.focused.push(el.id); }, scrollIntoView() {},
      getContext: () => ({ drawImage: () => env.draws++ }), toDataURL: () => 'data:image/png;base64,AA=='
    };
    el.parentNode = tag === 'root' ? null : { appendChild() {}, insertBefore() {} };
    return el;
  }
  const byId = {};
  env.$ = id => byId[id] || (byId[id] = element('div', id));
  const data = (key, values) => values.map(v => { const e = element('button'); e.dataset[key] = v; return e; });
  const perm = element('input'); perm.value = 'INTERNET'; perm.checked = true; env.perm = perm;
  env.tabs = data('format', ['html', 'java', 'pdf']);
  const selectors = {
    '.format-tab': env.tabs, '[data-input-mode]': data('inputMode', ['paste', 'upload']),
    '[data-pdf-mode]': data('pdfMode', ['reader', 'sections']), '.swatch': [], '.perm-chip input': [perm],
    '.step': [0, 1, 2, 3, 4].map(() => element('li')), '[data-preview]': []
  };
  if (history !== undefined) env.store['apkit-history'] = typeof history === 'string' ? history : JSON.stringify(history);
  const response = r => ({
    ok: r.status >= 200 && r.status < 300, status: r.status,
    json: async () => r.body === undefined ? JSON.parse('<') : r.body
  });
  const ctx = {
    document: {
      documentElement: element('html'), body: element('body'), getElementById: env.$,
      querySelectorAll: s => selectors[s] || [], createElement: t => element(t)
    },
    localStorage: { getItem: k => k in env.store ? env.store[k] : null, setItem: (k, v) => { env.store[k] = v; } },
    fetch: async (url, opts = {}) => {
      const key = (opts.method || 'GET') + ' ' + url;
      env.calls.push({ key, opts });
      let r = key === 'GET /api/health' ? { status: 200, body: { engines: { html: true }, ...routes.health } } : routes[key];
      if (Array.isArray(r)) r = r.length > 1 ? r.shift() : r[0];
      if (typeof r === 'function') r = await r();
      if (!r) r = { status: 404, body: {} };
      if (r === 'network') throw new TypeError('red');
      return response(r);
    },
    setTimeout: (fn, ms) => env.timers.push({ fn, ms }),
    FileReader: function () {
      this.readAsDataURL = file => { env.readers.push(() => {
        this.result = file.url || 'data:x';
        this.onload({ target: { result: this.result } });
      }); };
    },
    Image: function () {
      Object.defineProperty(this, 'src', { set: () => {
        this.naturalWidth = image[0]; this.naturalHeight = image[1]; setImmediate(() => this.onload());
      } });
    },
    Blob: function () {}, URL: { createObjectURL: () => 'blob:x', revokeObjectURL() {} }, navigator: {}, console
  };
  ctx.window = ctx;
  vm.runInNewContext(script, ctx);
  env.history = () => JSON.parse(env.store['apkit-history'] || '[]');
  env.items = () => env.$('history-list').children;
  env.run = async () => { const t = env.timers.shift(); t.fn(); await tick(); return t.ms; };
  return env;
}

const entry = extra => ({ id: ID, name: 'App', packageName: 'com.a.b', version: '1.0', date: 'hoy', sha256: SHA,
                          expiresAt: null, ...extra });
const job = (status, extra) => ({ status: 200, body: { id: ID, status, stage: 1, logs: ['uno'], sha256: SHA,
                                                         filename: 'a.apk', ...extra } });
const download = env => env.items()[0].children.find(c => c.tag === 'button');

const tests = {
  async schema() {
    const bad = [null, [], 5, entry({ id: 'x' }), entry({ id: 7 }), entry({ name: {} }), entry({ date: 1 }),
                 entry({ sha256: 'zz' }), entry({ sha256: undefined }), entry({ expiresAt: 'mañana' }),
                 entry({ status: 'otro' })];
    let env = boot({ history: [...bad, entry(), entry({ sha256: '', status: 'error' })] });
    assert.strictEqual(env.items().length, 2);
    for (const raw of ['{', '{}', 'null', '"x"']) {
      env = boot({ history: raw });
      assert.strictEqual(env.items()[0].className, undefined);
      assert.ok(env.items()[0].textContent.startsWith('Aún no hay'));
    }
  },
  async head_download() {
    const url = `/api/builds/${ID}/download`;
    for (const [reply, label, links] of [[{ status: 200 }, 'Descargar APK', 1], [{ status: 500 }, 'No disponible, reintentar', 0],
                                         ['network', 'Sin conexión, reintentar', 0]]) {
      const env = boot({ history: [entry()], routes: { ['HEAD ' + url]: reply } });
      const button = download(env);
      button.fire('click'); await tick();
      assert.strictEqual(button.textContent, label);
      assert.strictEqual(env.clicks.length, links);
      if (links) assert.strictEqual(env.clicks[0].href, url);
      assert.strictEqual(env.history().length, 1);
      const head = env.calls.find(c => c.key === 'HEAD ' + url);
      assert.deepStrictEqual([head.opts.credentials, head.opts.cache], ['same-origin', 'no-store']);
    }
    for (const status of [404, 410]) {
      const env = boot({ history: [entry()], routes: { ['HEAD ' + url]: { status } } });
      download(env).fire('click'); await tick();
      assert.strictEqual(env.history()[0].status, 'expired');
      assert.strictEqual(env.clicks.length, 0);
    }
    const env = boot({ history: [entry()], routes: { ['HEAD ' + url]: { status: 401 } } });
    env.$('code-editor').value = '<p>mío</p>'; env.$('code-editor').fire('input');
    download(env).fire('click'); await tick();
    assert.strictEqual(env.clicks.length, 0);
    assert.ok(!env.$('auth-panel').classList.contains('hidden'));
    assert.ok(env.focused.includes('auth-token'));
    assert.strictEqual(env.$('code-editor').value, '<p>mío</p>');
    assert.strictEqual(env.history().length, 1);
  },
  async saved_on_202_and_backoff() {
    const env = boot({ routes: {
      'POST /api/builds': { status: 202, body: { id: ID, status: 'queued' } },
      ['GET /api/builds/' + ID]: ['network', { status: 502 }, { status: 503 }, { status: 504 }, 'network',
                                  job('running'), 'network', job('running'), job('done')]
    } });
    env.$('build-btn').fire('click'); await tick();
    assert.strictEqual(env.history()[0].status, 'queued');
    const delays = [];
    for (let i = 0; i < 5; i++) delays.push(await env.run());
    assert.deepStrictEqual(delays, [1000, 2000, 4000, 8000, 8000]);
    assert.ok(!env.$('log-box').textContent.includes('ERROR'));
    const writes = env.$('log-box').textWrites;
    assert.strictEqual(await env.run(), 800);
    assert.strictEqual(await env.run(), 1000);  // un éxito reinicia la espera
    await env.run();
    assert.strictEqual(env.$('log-box').textWrites, writes);  // mismos logs: no se reescribe
    assert.strictEqual(env.history()[0].status, 'done');
    assert.strictEqual(env.history()[0].sha256, SHA);
    assert.strictEqual(env.timers.length, 0);
  },
  async gives_up_without_losing_the_job() {
    const env = boot({ history: [entry({ status: 'running', sha256: '' })], routes: { ['GET /api/builds/' + ID]: 'network' } });
    await tick();
    for (let i = 0; i < 40 && env.timers.length; i++) await env.run();
    assert.strictEqual(env.calls.filter(c => c.key.startsWith('GET /api/builds/')).length, 31);
    assert.strictEqual(env.history()[0].status, 'running');
  },
  async resume_after_reload_and_login() {
    const env = boot({ history: [entry({ status: 'queued', sha256: '' })], routes: {
      health: { auth_required: true }, 'GET /api/status': { status: 401 },
      ['GET /api/builds/' + ID]: [{ status: 401 }, job('done')],
      'POST /api/auth': { status: 200, body: { ok: true } }, 'POST /api/logout': { status: 200, body: { ok: true } }
    } });
    await tick();
    assert.strictEqual(env.timers.length, 0);  // 401: sin reintentos
    assert.strictEqual(env.history()[0].status, 'queued');
    env.$('auth-token').value = 'secreto'; env.$('auth-login').fire('click'); await tick();
    assert.strictEqual(env.history()[0].status, 'done');
    assert.strictEqual(env.$('auth-token').value, '');
    assert.ok(!env.$('auth-logout').classList.contains('hidden'));
    assert.ok(!JSON.stringify(env.store).includes('secreto'));
    env.$('auth-logout').fire('click'); await tick();
    assert.ok(env.$('auth-logout').classList.contains('hidden'));
  },
  async gone_job_stops() {
    for (const status of [404, 410]) {
      const env = boot({ history: [entry({ status: 'queued', sha256: '' })],
                         routes: { ['GET /api/builds/' + ID]: { status, body: {} } } });
      await tick();
      assert.strictEqual(env.history()[0].status, 'expired');
      assert.strictEqual(env.timers.length, 0);
    }
  },
  async internet_note() {
    const env = boot({ history: [entry({ status: 'queued', sha256: '' })], routes: { ['GET /api/builds/' + ID]:
      job('done', { logs: ['[00:00:00] Aviso: Hay recursos externos (https:// o //servidor/): la app necesitará el permiso INTERNET.'] }) } });
    await tick();
    assert.ok(env.$('net-note').classList.contains('hidden'));
    env.perm.checked = false; env.perm.fire('change');
    assert.ok(!env.$('net-note').classList.contains('hidden'));
    const other = boot();
    other.perm.checked = false; other.perm.fire('change');
    for (const [code, warns] of [['<a href="https://x.test">x</a>', false], ['<img src="https://x.test/a.png">', true]]) {
      other.$('code-editor').value = code; other.$('code-editor').fire('input');
      assert.strictEqual(!other.$('net-note').classList.contains('hidden'), warns, code);
    }
  },
  async protocol_relative() {
    const env = boot();
    env.perm.checked = false; env.perm.fire('change');
    for (const [code, warns] of [['<img src="//cdn.example.com/a.png">', true],
                                 ['<style>b{x:url(//cdn.example.com/a.png)}</style>', true],
                                 ['<a href="//cdn.example.com/">x</a>', false],
                                 ['<script>// src="//cdn.example.com/a.png"\n</script>', false],
                                 ['<!-- <img src="//cdn.example.com/a.png"> --><p>x</p>', false],
                                 ['<style>/* url(//cdn.example.com/a.png) */</style>', false],
                                 ['<input accept="image/*"><img src="//cdn.example.com/a.png"><style>/* c */</style>', true]]) {
      env.$('code-editor').value = code; env.$('code-editor').fire('input');
      assert.strictEqual(!env.$('net-note').classList.contains('hidden'), warns, code);
    }
    // El aviso de contenido mixto cita "https://" y "//servidor/", pero no es el de recursos externos.
    for (const [line, warns] of [['Aviso: Contenido mixto: la app bloquea recursos http://, y en //servidor/ conviene escribir https://: x', false],
                                 ['Aviso: Hay recursos externos (https:// o //servidor/): la app necesitará el permiso INTERNET.', true]]) {
      const other = boot({ history: [entry({ status: 'queued', sha256: '' })],
                           routes: { ['GET /api/builds/' + ID]: job('done', { logs: [line] }) } });
      await tick();
      other.perm.checked = false; other.perm.fire('change');
      assert.strictEqual(!other.$('net-note').classList.contains('hidden'), warns, line);
    }
  },
  async main_button() {
    const url = `/api/builds/${ID}/download`;
    for (const [status, label, links, state] of [[200, 'Descargar APK', 1, 'done'], [401, 'Descargar APK', 0, 'done'],
                                                  [404, 'Expirado: compila de nuevo', 0, 'expired']]) {
      const env = boot({ history: [entry({ status: 'queued', sha256: '' })],
                         routes: { ['GET /api/builds/' + ID]: job('done'), ['HEAD ' + url]: { status } } });
      await tick();
      const button = env.$('dl-apk');
      let prevented = false;
      button.fire('click', { preventDefault: () => { prevented = true; } });
      button.fire('click', { preventDefault() {} });  // doble clic: una sola comprobación
      await tick();
      assert.ok(prevented);
      assert.strictEqual(env.calls.filter(c => c.key === 'HEAD ' + url).length, 1, status);
      assert.strictEqual(env.clicks.filter(c => c.href === url).length, links, status);
      assert.strictEqual(button.textContent, label);
      assert.strictEqual(env.history()[0].status, state);
      assert.strictEqual(env.focused.includes('auth-token'), status === 401, status);
    }
    const env = boot({ history: [entry({ status: 'queued', sha256: '' })],
                       routes: { ['GET /api/builds/' + ID]: job('done'), ['HEAD ' + url]: ['network', { status: 200 }] } });
    await tick();
    env.$('dl-apk').fire('click'); await tick();
    assert.strictEqual(env.$('dl-apk').textContent, 'Sin conexión, reintentar');
    env.$('dl-apk').fire('click'); await tick();
    assert.strictEqual(env.clicks.filter(c => c.href === url).length, 1);
  },
  async late_session_check() {
    let answer;
    const env = boot({ routes: {
      health: { auth_required: true }, 'GET /api/status': () => new Promise(done => { answer = done; }),
      'POST /api/auth': { status: 200, body: { ok: true } }
    } });
    await tick();
    env.$('auth-token').value = 't'; env.$('auth-login').fire('click'); await tick();
    answer({ status: 401 }); await tick();
    assert.ok(!env.$('auth-logout').classList.contains('hidden'));
    assert.ok(env.$('auth-token').classList.contains('hidden'));
  },
  async stale_head() {
    const url = `/api/builds/${ID}/download`;
    for (const outcome of ['ok', 'network', 'gone']) {
      let settle;
      const env = boot({ history: [entry({ status: 'queued', sha256: '' })], routes: {
        ['GET /api/builds/' + ID]: job('done'),
        ['HEAD ' + url]: () => new Promise((done, fail) => { settle = { done, fail }; })
      } });
      await tick();
      const button = env.$('dl-apk');
      button.fire('click', { preventDefault() {} }); await tick();
      Object.assign(button.dataset, { job: 'c'.repeat(32) });  // el botón pasa a la compilación B
      button.textContent = 'Estado de B'; button.disabled = false;
      if (outcome === 'network') settle.fail(new TypeError('red'));
      else settle.done({ status: outcome === 'ok' ? 200 : 404 });
      await tick();
      assert.strictEqual(env.clicks.filter(c => c.href === url).length, 0, outcome);
      assert.strictEqual(button.textContent, 'Estado de B', outcome);
      assert.strictEqual(button.disabled, false, outcome);
      assert.strictEqual(env.history()[0].status, 'done', outcome);
    }
  },
  async double_tap() {
    const url = `/api/builds/${ID}/download`;
    let settle;
    const env = boot({ history: [entry({ status: 'queued', sha256: '' })], routes: {
      ['GET /api/builds/' + ID]: job('done'), ['HEAD ' + url]: () => new Promise(done => { settle = done; })
    } });
    await tick();
    const heads = () => env.calls.filter(c => c.key === 'HEAD ' + url).length;
    const main = env.$('dl-apk'), tap = () => main.fire('click', { preventDefault() {} });
    tap(); tap(); download(env).fire('click'); await tick();  // en curso: ni el principal ni el del historial
    assert.strictEqual(heads(), 1);
    settle({ status: 200 }); await tick();
    tap(); download(env).fire('click'); await tick();  // segundo toque con la respuesta ya llegada
    assert.strictEqual(heads(), 1);
    assert.strictEqual(env.clicks.filter(c => c.href === url).length, 1);
  },
  async format_group() {
    const env = boot(), pressed = () => env.tabs.map(t => t.getAttribute('aria-pressed'));
    const shown = id => !env.$(id).classList.contains('hidden');
    for (const [index, pdf, java] of [[1, false, true], [2, true, false], [0, false, false]]) {
      env.tabs[index].fire('click');
      assert.deepStrictEqual(pressed(), [0, 1, 2].map(n => String(n === index)));
      assert.deepStrictEqual([shown('pdf-options'), shown('java-note'), shown('upload-area')], [pdf, java, pdf]);
      assert.ok(env.tabs.every(t => t.getAttribute('aria-selected') === null && t.getAttribute('tabindex') === null));
    }
  },
  async internet_does_not_block() {
    const pasted = boot({ routes: { 'POST /api/builds': { status: 202, body: { id: ID, status: 'queued' } } } });
    pasted.perm.checked = false; pasted.perm.fire('change');
    pasted.$('code-editor').value = '<img src="https://cdn.example/a.png">'; pasted.$('code-editor').fire('input');
    assert.ok(!pasted.$('net-note').classList.contains('hidden'));
    assert.strictEqual(pasted.$('build-btn').disabled, false);
    pasted.$('build-btn').fire('click'); await tick();
    assert.ok(pasted.calls.some(c => c.key === 'POST /api/builds'));

    const zipped = boot({ routes: { 'POST /api/validate': { status: 200, body: { ok: true, errors: [],
      warnings: ['Hay recursos externos (https:// o //servidor/): la app necesitará el permiso INTERNET.'] } } } });
    zipped.perm.checked = false; zipped.perm.fire('change');
    zipped.$('source-file').files = [{ name: 'a.zip', size: 10, url: 'data:application/zip;base64,AA==' }];
    zipped.$('source-file').fire('change'); await tick();
    zipped.readers.shift()(); await tick();
    assert.ok(!zipped.$('net-note').classList.contains('hidden'));
    assert.strictEqual(zipped.$('build-btn').disabled, false);
    zipped.perm.checked = true; zipped.perm.fire('change');
    assert.ok(zipped.$('net-note').classList.contains('hidden'));
  },
  async corpus() {
    const cases = JSON.parse(fs.readFileSync(process.argv[4], 'utf8'));
    const env = boot();
    env.perm.checked = false; env.perm.fire('change');
    const flags = cases.map(code => {
      env.$('code-editor').value = code; env.$('code-editor').fire('input');
      return !env.$('net-note').classList.contains('hidden');
    });
    process.stdout.write(JSON.stringify(flags));
  },
  async java_note() {
    const env = boot();
    assert.ok(env.$('java-note').classList.contains('hidden'));
    env.tabs[1].fire('click');
    assert.ok(!env.$('java-note').classList.contains('hidden'));
  },
  async stale_icon_is_ignored() {
    const env = boot(), input = env.$('icon-input');
    const pick = () => { input.files = [{ size: 10, url: 'data:x' }]; input.fire('change'); };
    pick(); env.$('icon-reset').fire('click'); env.readers.shift()(); await tick();
    assert.strictEqual(env.draws, 0);
    pick(); pick(); env.readers.shift()(); await tick();
    assert.strictEqual(env.draws, 0);  // la primera selección ya no vale
    env.readers.shift()(); await tick();
    assert.strictEqual(env.draws, 1);
    pick(); env.readers.shift()(); env.$('icon-reset').fire('click'); await tick();
    assert.strictEqual(env.$('icon-thumb').children.length, 0);  // resolución tardía descartada
  },
  async icon_limits() {
    let env = boot();
    env.$('icon-input').files = [{ size: 5 * 1024 * 1024 + 1 }]; env.$('icon-input').fire('change');
    assert.strictEqual(env.readers.length, 0);
    assert.ok(env.$('icon-error').textContent.includes('5 MB'));
    env = boot({ image: [4097, 10] });
    env.$('icon-input').files = [{ size: 10 }]; env.$('icon-input').fire('change'); env.readers.shift()(); await tick();
    assert.strictEqual(env.draws, 0);
    assert.ok(env.$('icon-error').textContent.includes('4096'));
  }
};

tests[process.argv[3]]().catch(e => { console.error(e); process.exit(1); });
"""


# (HTML, ¿carga algo de fuera?) — el mismo criterio en el navegador y en el servidor.
RESOURCE_CORPUS = [
    ('<img srcset="https://cdn.example.com/a.png 2x">', True),
    ('<img srcset="//cdn.example.com/a.png 1x">', True),
    ('<img srcset="local.png 1x, https://cdn.example.com/w_300,c_fill/img.png 2x">', True),
    ('<img srcset="//cdn.example.com/w_300,c_fill/img.png">', True),
    ('<img srcset="img/w_300,//no-es-una-url.png 2x">', False),
    ('<source srcset="a.webp, https://x.test/b.webp 2x">', True),
    ('<img srcset="data:image/png;base64,AA== 1x">', False),
    ('<style>@import "https://x.test/a.css";</style>', True),
    ("<style>@import '//cdn.example.com/a.css' screen;</style>", True),
    ('<style>@import"https://x.test/a.css";</style>', True),
    ('<style>@import url(https://x.test/a.css);</style>', True),
    ('<style>@import url("//x.test/a.css") screen and (min-width: 1px);</style>', True),
    ('<style>b{x:url( \'https://x.test/a.png\' )}</style>', True),
    ('<p style="background:url(//x.test/a.png)">', True),
    ('<style>a::after{content:"/*"} b{x:url(https://x.test/a.png)} /* fin */</style>', True),
    ('<video poster="https://x.test/p.png"></video>', True),
    ('<object data="https://x.test/o"></object>', True),
    ('<link rel="stylesheet" href="https://x.test/a.css">', True),
    ('<link href="//x.test/i.png" rel="apple-touch-icon">', True),
    ('<link rel="preload" href="https://x.test/f.woff2" as="font">', True),
    ('<img alt="a > b" src="https://x.test/a.png">', True),
    ("<IMG SRC=https://x.test/a.png>", True),
    ('<input accept="image/*"><img src="//x.test/a.png"><style>/* c */</style>', True),
    ('<script src="https://x.test/a.js"></script>', True),
    ('<a href="https://x.test">x</a>', False),
    ('<link rel="canonical" href="https://x.test/">', False),
    ('<!-- <img src="https://x.test/a.png"> <style>@import "https://x.test/a.css";</style> --><p>x</p>', False),
    ('<style>/* @import "https://x.test/a.css"; url(https://x.test/a.png) */</style>', False),
    ('<script>// <img src="//x.test/a.png">\nvar u = "https://x.test"; /* url(//x.test) */</script>', False),
    ('<p>Visita https://x.test o url(https://x.test)</p>', False),
    ('<img src="local.png" alt="src=https://x.test">', False),
    ('<img src="http://x.test/a.png">', False),
    ('<style>a{content:"url(https://cdn.example/a.png)"}</style>', False),
    ('<style>a{content:"url(//cdn.example/a.png)"}</style>', False),
    ('<style>a{content:\'@import "https://x.test/a.css"\'}</style>', False),
    ('<style>a{content:"\\" url(https://x.test/a.png)"}</style>', False),
    ('<style>a{content:"\\""} b{x:url(https://x.test/a.png)}</style>', True),
    ('<style>.a\\"b{x:url(https://x.test/a.png)}</style>', True),
    ('<style>b{background: url("https://cdn.example/a.png")}</style>', True),
    ('<style>.a{background:u\\72l(https://cdn.example/a.png)}</style>', True),
    ('<style>.a{background:u\\72l("https://cdn.example/a.png")}</style>', True),
    ('<style>.a{background:\\000075 rl(https://cdn.example/a.png)}</style>', True),
    ('<style>.a{background:url(https:\\2f\\2f cdn.example/a.png)}</style>', True),
    ('<style>@\\69mport "https://cdn.example/a.css";</style>', True),
    ('<style>.a{background:url(/* c */"https://cdn.example/a.png")}</style>', True),
    ('<style>.a{content:"u\\72l(https://x.test/a.png)"}</style>', False),
    ('<style>.a{background:u\\\\72l(https://x.test/a.png)}</style>', False),
    ('<style>/* u\\72l(https://x.test/a.png) */</style>', False),
]


class FormatGroupMarkupTests(unittest.TestCase):
    def test_format_selector_is_a_toggle_group(self):
        stack, buttons, roles = [], [], []

        class Markup(HTMLParser):
            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                roles.append(attrs.get("role"))
                if tag == "div":
                    stack.append(attrs)
                if tag == "button" and "data-format" in attrs:
                    buttons.append((attrs, stack[-1]))

            def handle_endtag(self, tag):
                if tag == "div":
                    stack.pop()

        Markup().feed((ROOT / "frontend" / "index.html").read_text(encoding="utf-8"))
        self.assertEqual([b[0]["aria-pressed"] for b in buttons], ["true", "false", "false"])
        for button, group in buttons:
            self.assertEqual((button["type"], group["role"]), ("button", "group"))
            self.assertTrue(group["aria-label"])
        self.assertFalse({"tab", "tablist", "tabpanel"} & set(roles))


class StyleTests(unittest.TestCase):
    PAGE = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")

    @staticmethod
    def luminance(color):
        parts = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, b = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in parts]
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    def test_control_border_contrast(self):
        for theme in ("dark", "light"):
            block = re.search(r'\[data-theme="%s"\] \{(.*?)\}' % theme, self.PAGE, re.S)[1]
            tokens = dict(re.findall(r"--([\w-]+): (#[0-9A-Fa-f]{6});", block))
            for back in ("bg", "surface", "surface-subtle"):
                low, high = sorted(map(self.luminance, (tokens["border-control"], tokens[back])))
                with self.subTest(theme=theme, back=back):
                    self.assertGreaterEqual((high + 0.05) / (low + 0.05), 3)

    def test_mobile_rules_and_offline_head(self):
        block = self.PAGE.split("@media (max-width: 880px), (pointer: coarse)")[1].split("@media")[0]
        self.assertIn("font-size: 16px", block)
        self.assertIn("min-height: 44px", block)
        self.assertNotIn("fonts.g", self.PAGE)
        self.assertIn('rel="icon" href="data:image/svg+xml,', self.PAGE)

    @unittest.skipUnless(shutil.which("node"), "requiere Node")
    def test_preview_text_uses_maximum_contrast(self):
        source = re.search(r"function getContrastText\(.*?\n      }\n", self.PAGE, re.S)[0]
        colors = ["#000000", "#4D4D8F", "#7D7DFF", "#808080", "#A0A0A0", "#FFFFFF", "#FFFF00"]
        out = subprocess.run(["node", "-e", source + f"console.log(JSON.stringify({colors}.map(getContrastText)))"],
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(json.loads(out.stdout), ["#FFFFFF"] * 2 + ["#101020"] * 5)


@unittest.skipUnless(shutil.which("node"), "Node no está instalado: la lógica del frontend no se prueba")
class FrontendTests(unittest.TestCase):
    def run_js(self, name, cases=None):
        with tempfile.TemporaryDirectory() as folder:
            harness = Path(folder, "harness.js")
            harness.write_text(HARNESS, encoding="utf-8")
            args = ["node", str(harness), str(ROOT / "frontend" / "index.html"), name]
            if cases is not None:
                Path(folder, "cases.json").write_text(json.dumps(cases), encoding="utf-8")
                args.append(str(Path(folder, "cases.json")))
            done = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def test_external_resources_parity_with_zip_diagnosis(self):
        import test_backend  # prepara APKIT_DATA antes de importar main
        main = test_backend.main
        front = json.loads(self.run_js("corpus", [code for code, _ in RESOURCE_CORPUS]))
        for (code, expected), browser in zip(RESOURCE_CORPUS, front):
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as archive:
                archive.writestr("index.html", code)
            report = main.validate_source("html", "a.zip", buf.getvalue(), "com.a.b")
            with self.subTest(code):
                self.assertEqual((browser, main.EXTERNAL_WARNING in report["warnings"]), (expected, expected))

    def test_stale_head_response_is_ignored(self):
        self.run_js("stale_head")

    def test_double_tap_downloads_once(self):
        self.run_js("double_tap")

    def test_format_group_state(self):
        self.run_js("format_group")

    def test_internet_warning_does_not_block_build(self):
        self.run_js("internet_does_not_block")

    def test_history_schema(self):
        self.run_js("schema")

    def test_head_before_download(self):
        self.run_js("head_download")

    def test_saved_on_202_and_backoff(self):
        self.run_js("saved_on_202_and_backoff")

    def test_gives_up_without_losing_job(self):
        self.run_js("gives_up_without_losing_the_job")

    def test_resume_after_reload_and_login(self):
        self.run_js("resume_after_reload_and_login")

    def test_gone_job_stops_polling(self):
        self.run_js("gone_job_stops")

    def test_internet_note(self):
        self.run_js("internet_note")

    def test_protocol_relative_warning(self):
        self.run_js("protocol_relative")

    def test_main_download_uses_head(self):
        self.run_js("main_button")

    def test_late_session_check_is_ignored(self):
        self.run_js("late_session_check")

    def test_java_note(self):
        self.run_js("java_note")

    def test_stale_icon_is_ignored(self):
        self.run_js("stale_icon_is_ignored")

    def test_icon_limits(self):
        self.run_js("icon_limits")


if __name__ == "__main__":
    unittest.main()

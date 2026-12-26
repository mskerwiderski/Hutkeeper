/* Hutkeeper in the browser: one page that never reloads.
 *
 * The server still renders every page; this turns them into an app:
 * - links and forms go through fetch, and only <main> (plus title, nav and
 *   tab bar) is swapped, with a view transition where the browser has one;
 * - ?msg= from an action becomes a toast (long ones stay as the flash card);
 * - data-confirm on a form asks in a dialog of our own instead of confirm();
 * - RC.live() keeps a #live box current by morphing it, so nothing flickers,
 *   focus and scroll stay, and what changed lights up for a moment;
 * - ⌘K / Ctrl-K jumps to a page or a project.
 * A page's own script runs inside RC.page(signal => ...): its listeners take
 * {signal} and its timers RC.every(), so they end when the next page comes.
 * Downloads, raw files and the sign-in from outside (/-/) stay plain requests;
 * so do signing in and out (data-native), they change more than <main>.
 * A button with data-passkey makes or checks a passkey (last part).
 */
(() => {
  'use strict';
  const RC = window.RC = {};
  const NATIVE = /^\/(static\/|-\/|files\/-\/(zip|upload))/;
  const SIGNIN = /^\/(signin|setup)$/;
  const reduced = matchMedia('(prefers-reduced-motion: reduce)');

  // --- a page's lifetime -------------------------------------------------------
  let life = new AbortController(), timers = [], hold = null;
  RC.page = fn => {
    try { fn(life.signal); } catch (e) { console.error(e); }
  };
  RC.every = (ms, fn) => { timers.push(setInterval(fn, ms)); };
  RC.hold = fn => { hold = fn; };  // fn() -> text to confirm before leaving, or ''
  function endPage() {
    life.abort();
    life = new AbortController();
    timers.forEach(clearInterval);
    timers = [];
    hold = null;
  }

  // --- little helpers ------------------------------------------------------------
  const esc = s => String(s).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'})[c]);
  let bar = null, barTimer = 0;
  function busy(on) {
    clearTimeout(barTimer);
    if (on) barTimer = setTimeout(() => {
      bar = bar || document.body.appendChild(Object.assign(document.createElement('div'), {className: 'pageprogress'}));
    }, 120);
    else if (bar) { bar.remove(); bar = null; }
  }

  RC.toast = (text, kind = '') => {
    let box = document.querySelector('.toasts');
    if (!box) box = document.body.appendChild(Object.assign(document.createElement('div'), {className: 'toasts'}));
    const t = box.appendChild(Object.assign(document.createElement('div'), {className: `toast ${kind}`}));
    t.setAttribute('role', 'status');
    t.innerHTML = `<span>${esc(text)}</span><button type="button" class="icon" aria-label="Close">×</button>`;
    const gone = () => { t.classList.remove('show'); setTimeout(() => t.remove(), 250); };
    t.querySelector('button').onclick = gone;
    requestAnimationFrame(() => t.classList.add('show'));
    setTimeout(gone, Math.min(9000, 3500 + text.length * 40));
  };

  // --- dialogs: confirm and prompt in the page's own look ---------------------------
  RC.dialog = ({title = '', text = '', value = null, ok = 'OK', danger = false}) => new Promise(done => {
    const m = document.body.appendChild(document.createElement('div'));
    m.className = 'modal rc-dialog';
    m.setAttribute('role', 'dialog');
    m.setAttribute('aria-modal', 'true');
    m.innerHTML = `<form class="modal-box" method="dialog">
      <div class="modal-body">${title ? `<h2 class="first">${esc(title)}</h2>` : ''}
      ${text ? `<p>${esc(text)}</p>` : ''}
      ${value !== null ? `<input name="v" value="${esc(value)}" autocomplete="off" spellcheck="false">` : ''}</div>
      <div class="modal-foot"><button type="button" class="btn-ghost" data-no>Cancel</button>
      <button class="${danger ? 'danger' : ''}" data-yes>${esc(ok)}</button></div></form>`;
    const before = document.activeElement, input = m.querySelector('input');
    const close = v => {
      m.classList.add('out');
      setTimeout(() => m.remove(), 160);
      document.removeEventListener('keydown', key, true);
      before && before.focus && before.focus({preventScroll: true});
      done(v);
    };
    const key = e => { if (e.key === 'Escape') { e.preventDefault(); close(value !== null ? null : false); } };
    document.addEventListener('keydown', key, true);
    m.addEventListener('click', e => { if (e.target === m || e.target.closest('[data-no]')) close(value !== null ? null : false); });
    m.querySelector('form').addEventListener('submit', e => {
      e.preventDefault();
      close(value !== null ? input.value : true);
    });
    requestAnimationFrame(() => {
      m.classList.add('in');
      if (input) { input.focus(); input.select(); } else m.querySelector('[data-yes]').focus();
    });
  });
  RC.confirm = (text, opts = {}) => RC.dialog({text, ok: opts.ok || 'Confirm', danger: !!opts.danger, title: opts.title || ''});
  RC.prompt = (title, value = '', ok = 'OK') => RC.dialog({title, value, ok});

  // --- morph: make a node look like another one, touching only what differs -------
  function morph(a, b) {
    if (a.nodeType !== b.nodeType || a.nodeName !== b.nodeName) {
      a.replaceWith(document.importNode(b, true));
      return;
    }
    if (a.nodeType === Node.TEXT_NODE || a.nodeType === Node.COMMENT_NODE) {
      if (a.nodeValue !== b.nodeValue) {
        a.nodeValue = b.nodeValue;
        if (a.nodeType === Node.TEXT_NODE && a.parentElement && b.nodeValue.trim()) changed(a.parentElement);
      }
      return;
    }
    if (a.nodeType !== Node.ELEMENT_NODE) return;
    for (const {name} of [...a.attributes]) if (!b.hasAttribute(name)) a.removeAttribute(name);
    for (const {name, value} of b.attributes) {
      if (a.getAttribute(name) !== value) {
        a.setAttribute(name, value);
        if (name === 'class' && a.classList.contains('badge')) changed(a);
      }
    }
    if (a === document.activeElement && /^(INPUT|SELECT|TEXTAREA)$/.test(a.nodeName)) return;
    const ac = [...a.childNodes], bc = [...b.childNodes];
    bc.forEach((c, i) => (ac[i] ? morph(ac[i], c) : a.appendChild(document.importNode(c, true))));
    for (let i = bc.length; i < ac.length; i++) ac[i].remove();
  }
  function changed(el) {
    if (reduced.matches) return;
    el.classList.remove('rc-changed');
    void el.offsetWidth;
    el.classList.add('rc-changed');
    setTimeout(() => el.classList.remove('rc-changed'), 1600);
  }

  // RC.live(): fetch this page again every `every` ms while it is visible and morph
  // each [data-live] box (by its id) to match
  RC.live = (every = 15000) => RC.page(signal => {
    const boxes = [...document.querySelectorAll('[data-live][id]')];
    if (!boxes.length) return;
    const last = new Map(boxes.map(b => [b.id, b.innerHTML]));
    let running = false;
    async function refresh() {
      if (document.hidden || running) return;
      running = true;
      try {
        const r = await fetch(location.pathname + location.search, {credentials: 'same-origin', signal});
        if (!r.ok) return;
        const doc = new DOMParser().parseFromString(await r.text(), 'text/html');
        let swapped = false;
        for (const box of boxes) {
          const fresh = doc.getElementById(box.id);
          if (!fresh || fresh.innerHTML === last.get(box.id) || signal.aborted) continue;
          last.set(box.id, fresh.innerHTML);
          morph(box, fresh);
          swapped = true;
        }
        if (swapped) document.dispatchEvent(new Event('live-swap'));
      } catch (e) { /* keep what is shown */ } finally { running = false; }
    }
    RC.every(every, refresh);
    document.addEventListener('visibilitychange', refresh, {signal});
    RC.refresh = refresh;
  });

  // --- soft navigation -------------------------------------------------------------
  const assets = d => [...d.querySelectorAll('head script[src], head link[rel=stylesheet]')]
    .map(e => e.getAttribute('src') || e.getAttribute('href')).join();
  let seq = 0;
  async function go(url, {method = 'GET', body = null, push = true, submitter = null} = {}) {
    const why = hold && hold();
    if (why && !(await RC.confirm(why, {ok: 'Leave'}))) return;
    const my = ++seq;
    busy(true);
    submitter && submitter.classList.add('is-busy');
    let r, html;
    try {
      r = await fetch(url, {method, body, credentials: 'same-origin'});
      if (r.status === 401 || SIGNIN.test(new URL(r.url).pathname)) {  // signed out meanwhile
        if (method === 'GET') location.href = url; else location.reload();
        return;
      }
      if (!(r.headers.get('content-type') || '').startsWith('text/html')) {
        if (method === 'GET') location.href = url;  // a file after all
        return;
      }
      html = await r.text();
    } catch (e) {
      if (my === seq) RC.toast('No answer - try again.', 'error');
      return;
    } finally {
      if (my === seq) busy(false);
      submitter && submitter.classList.remove('is-busy');
    }
    if (my !== seq) return;
    const doc = new DOMParser().parseFromString(html, 'text/html');
    // an action that answers with a page (refused, confirm it is you) has no address to come back to
    const to = new URL(method === 'GET' || r.redirected ? r.url : location.href);
    // Hutkeeper was updated since this page was loaded: old script and styles do not fit the new page
    if ((method === 'GET' || r.redirected) && assets(doc) !== assets(document)) { location.href = r.url; return; }
    const same = to.pathname === location.pathname;
    to.searchParams.delete('msg');
    const swap = () => {
      endPage();
      document.title = doc.title;
      document.body.className = doc.body.className;
      for (const sel of ['body > header', 'body > nav.tabbar-bottom', 'main']) {
        const old = document.querySelector(sel), neu = doc.querySelector(sel);
        if (old && neu) old.replaceWith(document.importNode(neu, true));
      }
      if (push && to.href !== location.href) history.pushState({}, '', to.href);
      else history.replaceState({}, '', to.href);
      if (!same || method === 'GET' && push) scrollTo({top: 0, behavior: 'instant'});
      runScripts(document.querySelector('main'));
      settle();
    };
    if (document.startViewTransition && !reduced.matches) {
      document.documentElement.dataset.nav = same ? 'same' : 'page';
      document.startViewTransition(swap).finished.finally(() => delete document.documentElement.dataset.nav);
    } else swap();
  }
  RC.go = go;

  function runScripts(root) {
    root.querySelectorAll('script').forEach(old => {
      const s = document.createElement('script');
      for (const {name, value} of old.attributes) s.setAttribute(name, value);
      s.textContent = old.textContent;
      old.replaceWith(s);
    });
  }

  // a short message from an action as a toast; a long one stays as the card on top
  function settle() {
    const u = new URL(location.href);
    if (u.searchParams.has('msg')) {
      u.searchParams.delete('msg');
      history.replaceState(history.state, '', u.href);
    }
    document.querySelectorAll('main .flash[data-msg]').forEach(f => {
      const text = f.textContent.trim();
      if (text.length <= 160 && !f.querySelector('br')) {
        RC.toast(text, /fail|refused|could not|no such|not signed in|not allowed/i.test(text) ? 'error' : '');
        f.remove();
      } else {
        f.insertAdjacentHTML('afterbegin', '<button type="button" class="icon flash-x" aria-label="Close">×</button>');
        f.querySelector('.flash-x').onclick = () => f.remove();
      }
    });
  }

  function soft(a) {
    if (a.target || a.hasAttribute('download') || 'native' in a.dataset) return null;
    const u = new URL(a.href, location.href);
    if (u.origin !== location.origin || NATIVE.test(u.pathname)) return null;
    if (u.searchParams.has('download') || u.searchParams.has('page')) return null;
    if (u.pathname === location.pathname && u.search === location.search && u.hash) return null;
    return u;
  }
  document.addEventListener('click', e => {
    if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    const a = e.target.closest('a[href]');
    const u = a && soft(a);
    if (!u) return;
    e.preventDefault();
    go(u.href);
  });
  window.addEventListener('popstate', () => go(location.href, {push: false}));

  document.addEventListener('submit', async e => {
    const form = e.target, sub = e.submitter;
    if (e.defaultPrevented || 'native' in form.dataset) return;
    // the attribute, not form.action: a field named "action" (Remote Control's buttons) shadows the property
    const action = new URL(sub && sub.hasAttribute('formaction') ? sub.formAction
                           : form.getAttribute('action') || location.href, location.href);
    const method = ((sub && sub.getAttribute('formmethod')) || form.getAttribute('method') || 'get').toLowerCase();
    if (action.origin !== location.origin || NATIVE.test(action.pathname) || method === 'dialog') return;
    e.preventDefault();
    const ask = (sub && sub.dataset.confirm) || form.dataset.confirm;
    if (ask && !(await RC.confirm(ask, {danger: 'danger' in form.dataset || (sub && sub.classList.contains('danger'))}))) return;
    let data;
    try { data = new FormData(form, sub); } catch (err) { data = new FormData(form); }
    if (method === 'get') {
      action.search = new URLSearchParams(data).toString();
      return go(action.href);
    }
    go(action.href, {method: 'POST', body: new URLSearchParams(data), submitter: sub || form.querySelector('button')});
  });

  // --- ⌘K: jump to a page or a project ----------------------------------------------
  function jumps() {
    try { return JSON.parse(document.getElementById('rc-jump').textContent); } catch (e) { return []; }
  }
  function palette() {
    if (document.querySelector('.palette')) return;
    const items = jumps();
    if (!items.length) return;
    const m = document.body.appendChild(document.createElement('div'));
    m.className = 'modal palette';
    m.innerHTML = `<div class="modal-box" role="dialog" aria-modal="true" aria-label="Jump to">
      <input type="search" placeholder="Jump to a page or project…" aria-label="Jump to" autocomplete="off" spellcheck="false">
      <ul role="listbox"></ul><div class="palette-foot small faint">↑↓ to pick · Enter to open · Esc to close</div></div>`;
    const input = m.querySelector('input'), list = m.querySelector('ul');
    let shown = [], at = 0;
    const score = (it, q) => {
      if (!q) return 1;
      const t = (it.label + ' ' + (it.hint || '')).toLowerCase();
      if (t.startsWith(q)) return 3;
      if (t.includes(' ' + q) || t.includes(q)) return 2;
      let i = 0;
      for (const c of t) if (c === q[i]) i++;
      return i === q.length ? 1 : 0;
    };
    const draw = () => {
      const q = input.value.trim().toLowerCase();
      shown = items.map(it => [score(it, q), it]).filter(x => x[0]).sort((x, y) => y[0] - x[0]).slice(0, 12).map(x => x[1]);
      at = Math.min(at, Math.max(shown.length - 1, 0));
      list.innerHTML = shown.map((it, i) => `<li role="option" data-i="${i}" class="${i === at ? 'on' : ''}">
        <span class="pal-kind">${esc(it.kind)}</span><span class="pal-label">${esc(it.label)}</span>
        ${it.hint ? `<span class="pal-hint">${esc(it.hint)}</span>` : ''}</li>`).join('')
        || '<li class="pal-none">Nothing matches.</li>';
    };
    const close = () => { m.classList.add('out'); setTimeout(() => m.remove(), 150); };
    const open = i => { const it = shown[i]; if (!it) return; close(); go(it.url); };
    input.addEventListener('input', () => { at = 0; draw(); });
    input.addEventListener('keydown', e => {
      if (e.key === 'ArrowDown') { at = Math.min(at + 1, shown.length - 1); draw(); e.preventDefault(); }
      else if (e.key === 'ArrowUp') { at = Math.max(at - 1, 0); draw(); e.preventDefault(); }
      else if (e.key === 'Enter') { open(at); e.preventDefault(); }
      else if (e.key === 'Escape') { close(); e.preventDefault(); }
    });
    list.addEventListener('click', e => { const li = e.target.closest('[data-i]'); if (li) open(+li.dataset.i); });
    m.addEventListener('click', e => { if (e.target === m) close(); });
    draw();
    requestAnimationFrame(() => { m.classList.add('in'); input.focus(); });
  }
  document.addEventListener('keydown', e => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); palette(); }
  });
  document.addEventListener('click', e => { if (e.target.closest('[data-palette]')) palette(); });

  // --- the project filter: search and chips, as CSS so a live morph keeps it -------
  RC.filter = () => RC.page(signal => {
    const bar = document.getElementById('pfilter');
    if (!bar) return;
    const style = document.getElementById('pfilter-css') ||
      document.head.appendChild(Object.assign(document.createElement('style'), {id: 'pfilter-css'}));
    const input = bar.querySelector('input'), KEY = 'hutkeeper.filter';
    let state = {q: '', tag: ''};
    try { state = {...state, ...JSON.parse(sessionStorage.getItem(KEY) || '{}')}; } catch (e) {}
    const apply = () => {
      const q = state.q.trim().toLowerCase();
      style.textContent = (q ? `.pcard:not([data-name*="${CSS.escape(q)}"]){display:none}` : '')
        + (state.tag ? `.pcard:not([data-tags~="${CSS.escape(state.tag)}"]){display:none}` : '');
      bar.querySelectorAll('[data-tag]').forEach(c => c.classList.toggle('on', c.dataset.tag === state.tag));
      input.value = state.q;
      try { sessionStorage.setItem(KEY, JSON.stringify(state)); } catch (e) {}
      const shown = [...document.querySelectorAll('.pcard')].filter(c => c.offsetParent !== null).length;
      const none = document.getElementById('pfilter-none');
      if (none) none.hidden = shown > 0 || !document.querySelector('.pcard');
    };
    input.addEventListener('input', () => { state.q = input.value; apply(); }, {signal});
    bar.addEventListener('click', e => {
      const c = e.target.closest('[data-tag]');
      if (!c) return;
      state.tag = state.tag === c.dataset.tag ? '' : c.dataset.tag;
      apply();
    }, {signal});
    document.addEventListener('keydown', e => {
      if (e.key === '/' && !/^(INPUT|SELECT|TEXTAREA)$/.test(document.activeElement.nodeName)) { e.preventDefault(); input.focus(); }
    }, {signal});
    document.addEventListener('live-swap', apply, {signal});
    signal.addEventListener('abort', () => { style.textContent = ''; });
    apply();
  });

  // --- folding: each [data-name] in the [data-fold] list by its .fold button or its head,
  // all at once by [data-fold-all]. Kept per browser: how the switch stands and who differs
  // from it, so something new follows the switch. Set again after every live morph.
  RC.fold = () => RC.page(signal => {
    const find = s => document.querySelector(s);
    if (!find('[data-fold]')) return;
    const KEY = 'hutkeeper.fold.' + find('[data-fold]').dataset.fold;
    let folded = false, differ = new Set();
    try {
      const s = JSON.parse(localStorage.getItem(KEY) || '{}');
      folded = !!s.folded;
      differ = new Set(s.differ || []);
    } catch (e) {}
    const save = () => {
      try { localStorage.setItem(KEY, JSON.stringify({folded, differ: [...differ]})); } catch (e) {}
      apply();
    };
    const apply = () => {
      let any = false;
      document.querySelectorAll('[data-fold] [data-name]').forEach(el => {
        const f = folded !== differ.has(el.dataset.name), b = el.querySelector('.fold');
        any = any || f;
        el.classList.toggle('folded', f);
        b.hidden = false;
        b.setAttribute('aria-expanded', String(!f));
      });
      const all = find('[data-fold-all]');
      if (all) { all.checked = !any; all.closest('label').hidden = false; }
    };
    document.addEventListener('click', e => {
      const head = e.target.closest('[data-fold] [data-fold-head]');
      if (!head || (!e.target.closest('.fold') && e.target.closest('a, button, input, label, select'))) return;
      if (String(getSelection())) return;  // marking text, not folding
      const name = head.closest('[data-name]').dataset.name;
      differ.delete(name) || differ.add(name);
      save();
    }, {signal});
    document.addEventListener('change', e => {
      if (!e.target.matches('[data-fold-all]')) return;
      folded = !e.target.checked;
      differ.clear();
      save();
    }, {signal});
    document.addEventListener('live-swap', apply, {signal});
    apply();
  });

  // copy to the clipboard: data-copy="text"
  document.addEventListener('click', e => {
    const b = e.target.closest('[data-copy]');
    if (!b || !navigator.clipboard) return;
    navigator.clipboard.writeText(b.dataset.copy).then(() => RC.toast('Copied.', 'ok'), () => {});
  });

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', settle);
  else settle();

  // --- passkeys: <button data-passkey="/url"> asks /url/begin what the browser should make
  // or check, sends the result to /url/complete and goes where that says - or, told nowhere,
  // sends the form around the button (base.confirmed)
  const bytes = t => Uint8Array.from(atob(t.replace(/-/g, '+').replace(/_/g, '/')), c => c.charCodeAt(0));
  const text = b => btoa(String.fromCharCode(...new Uint8Array(b))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  async function passkey(b) {
    const form = b.closest('form'), label = form && form.elements.label;
    const send = async (step, body) => {
      const r = await fetch(`${b.dataset.passkey}/${step}`, {method: 'POST', credentials: 'same-origin',
        headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
      const d = await r.json().catch(() => ({error: 'That did not work - load the page again.'}));
      if (d.error) throw new Error(d.error);
      return d;
    };
    if (!window.PublicKeyCredential) return RC.toast('This browser cannot use passkeys here.', 'error');
    b.disabled = true;
    try {
      const d = await send('begin', {}), publicKey = d.create || d.get;
      publicKey.challenge = bytes(publicKey.challenge);
      if (publicKey.user) publicKey.user.id = bytes(publicKey.user.id);
      for (const c of [...publicKey.excludeCredentials || [], ...publicKey.allowCredentials || []]) c.id = bytes(c.id);
      const made = await navigator.credentials[d.create ? 'create' : 'get']({publicKey});
      const response = {};
      for (const k of ['clientDataJSON', 'attestationObject', 'authenticatorData', 'signature', 'userHandle'])
        if (made.response[k]) response[k] = text(made.response[k]);
      const done = await send('complete', {id: d.id, next: b.dataset.next, label: label && label.value,
        credential: {id: made.id, rawId: text(made.rawId), type: made.type, response, clientExtensionResults: {}}});
      if (done.to) return location.assign(done.to);
      form.noValidate = true;
      form.requestSubmit();
    } catch (e) {
      RC.toast({NotAllowedError: 'Cancelled.', InvalidStateError: 'There is a passkey for this account on it already.'}[e.name]
               || e.message, 'error');
    } finally { b.disabled = false; }
  }
  document.addEventListener('click', e => {
    const b = e.target.closest('[data-passkey]');
    if (b) passkey(b);
  });
})();

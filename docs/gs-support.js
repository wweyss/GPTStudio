/* GPT Studio — live support chat widget (shared by landing.html and app.html). window.GSSupport.mount({fab, trigger, csrf}) */
(function () {
  'use strict';
  if (window.GSSupport) return;
  var API = '/api/web/support-chat/', FLAG = 'gs.sw.v';
  var st = { opts: {}, open: false, lastId: 0, unread: 0, authed: false, contact: '', built: false, timer: 0, busy: false, triggers: [], chips: [] };
  var ui = {};

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }
  function csrf() { try { return (st.opts.csrf && st.opts.csrf()) || ''; } catch (e) { return ''; } }
  function flag(set) {
    try { if (set) localStorage.setItem(FLAG, '1'); return localStorage.getItem(FLAG) === '1'; } catch (e) { return false; }
  }
  function call(path, body) {
    var o = { credentials: 'same-origin', headers: {} };
    if (body !== undefined) {
      o.method = 'POST';
      o.headers['Content-Type'] = 'application/json';
      if (csrf()) o.headers['X-CSRF-Token'] = csrf();
      o.body = JSON.stringify(body);
    }
    return fetch(API + path, o).then(function (r) { return r.json().catch(function () { return {}; }).then(function (j) { j.status = r.status; return j; }); });
  }
  function hhmm(iso) {
    try { return new Date(iso).toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' }); } catch (e) { return ''; }
  }

  function setBadge(n) {
    st.unread = n;
    st.triggers.forEach(function (t) {
      var b = t.querySelector('.sw-badge');
      if (!b) return;
      b.hidden = !n;
      b.textContent = n > 9 ? '9+' : String(n);
      t.setAttribute('aria-label', n ? 'Чат поддержки, непрочитанных: ' + n : 'Чат поддержки');
    });
  }
  function setStatus(a) {
    if (!a || !ui.status) return;
    ui.dot.className = 'sw-dot ' + (a.online ? 'on' : 'off');
    ui.statusText.textContent = a.label;
  }

  function bubble(m) {
    var who = m.author === 'user' ? 'user' : m.author === 'ai' ? 'ai' : 'support';
    var row = el('div', 'sw-m ' + who + (m.local ? ' local' : ''));
    if (m.local) row.dataset.after = st.lastId;   // keeps a quick reply in its place when the thread is re-read
    var head = el('span', 'sw-who', who === 'user' ? 'Вы' : who === 'ai' ? 'ИИ-ассистент' : (m.local ? 'Быстрый ответ' : 'Поддержка'));
    row.append(head, el('div', 'sw-t', m.text), el('span', 'sw-time', m.at ? hhmm(m.at) : ''));
    return row;
  }
  function addMessages(list) {
    var stick = ui.log.scrollTop + ui.log.clientHeight >= ui.log.scrollHeight - 40;
    list.forEach(function (m) {
      if (m.id && m.id <= st.lastId) return;
      if (m.id) st.lastId = m.id;
      var later = m.id && Array.prototype.find.call(ui.log.querySelectorAll('.sw-m.local'), function (n) { return +n.dataset.after >= m.id; });
      ui.log.insertBefore(bubble(m), later || null);
    });
    ui.empty.hidden = !!ui.log.querySelector('.sw-m');
    if (stick || !st.lastSeen) ui.log.scrollTop = ui.log.scrollHeight;
    st.lastSeen = true;
  }
  function applyThread(d, replace) {
    if (!d.ok) return;
    st.authed = !!d.authed;
    setStatus(d.availability);
    if (replace) { ui.log.querySelectorAll('.sw-m:not(.local)').forEach(function (n) { n.remove(); }); st.lastId = 0; st.lastSeen = false; }
    addMessages(d.messages || []);
    if (d.contact) { st.contact = d.contact; ui.contact.value = d.contact; }
    ui.contactRow.hidden = st.authed || !!st.contact;
  }

  function load(full) {
    return call('thread' + (full || !st.lastId ? '' : '?after=' + st.lastId)).then(function (d) {
      applyThread(d, full || !st.lastId);
      if (st.open && d.ok && (d.messages || []).some(function (m) { return m.author !== 'user'; })) markRead();
      return d;
    }).catch(function () {});
  }
  function markRead() { setBadge(0); call('read', {}).catch(function () {}); }

  function send(text) {
    if (st.busy) return;
    text = (text || '').trim();
    if (text.length < 2) { ui.note.textContent = 'Напишите хотя бы пару слов.'; return; }
    st.busy = true; ui.send.disabled = true; ui.note.textContent = '';
    var body = { text: text };
    if (!st.authed && !st.contact && ui.contact.value.trim()) body.contact = ui.contact.value.trim();
    call('message', body).then(function (d) {
      st.busy = false; ui.send.disabled = false;
      if (d.ok) { ui.input.value = ''; ui.chips.classList.add('min'); flag(true); setStatus(d.availability); if (body.contact) st.contact = body.contact; return load(false); }
      ui.note.textContent = d.error || 'Не удалось отправить. Попробуйте позже.';
    }).catch(function () { st.busy = false; ui.send.disabled = false; ui.note.textContent = 'Нет связи. Попробуйте позже.'; });
  }

  function chip(f) {
    var b = el('button', 'sw-chip', f.q);
    b.type = 'button';
    b.onclick = function () {
      addMessages([{ author: 'user', text: f.q, local: true }, { author: 'support', text: f.a, local: true }]);
      ui.empty.hidden = true;
      ui.chips.classList.add('min');
    };
    return b;
  }

  function build() {
    if (st.built) return;
    st.built = true;
    var p = el('section', 'sw-panel');
    p.hidden = true; p.setAttribute('role', 'dialog'); p.setAttribute('aria-label', 'Чат поддержки'); p.id = 'sw-panel';
    var head = el('header', 'sw-head');
    var ttl = el('div', 'sw-ttl');
    ttl.append(el('b', '', 'Поддержка GPT Studio'));
    var line = el('div', 'sw-line');
    ui.dot = el('span', 'sw-dot off'); ui.statusText = el('span', '', 'Проверяем доступность…');
    line.append(ui.dot, ui.statusText);
    ttl.append(line);
    var x = el('button', 'sw-x', '×'); x.type = 'button'; x.setAttribute('aria-label', 'Закрыть чат'); x.onclick = close;
    head.append(ttl, x);
    ui.status = line;
    ui.log = el('div', 'sw-log'); ui.log.setAttribute('role', 'log'); ui.log.setAttribute('aria-live', 'polite');
    ui.empty = el('p', 'sw-empty', 'Выберите частый вопрос или напишите оператору — ответ придёт сюда.');
    ui.log.append(ui.empty);
    var chips = el('div', 'sw-chips'); chips.setAttribute('role', 'group'); chips.setAttribute('aria-label', 'Частые вопросы');
    ui.chips = chips;
    ui.contactRow = el('div', 'sw-contact');
    ui.contact = el('input'); ui.contact.type = 'text'; ui.contact.maxLength = 80; ui.contact.autocomplete = 'off';
    ui.contact.placeholder = 'Почта или @telegram — по желанию'; ui.contact.setAttribute('aria-label', 'Как с вами связаться (по желанию)');
    ui.contactRow.append(ui.contact);
    var form = el('form', 'sw-form');
    ui.input = el('textarea'); ui.input.rows = 1; ui.input.maxLength = 1000; ui.input.placeholder = 'Напишите сообщение…'; ui.input.setAttribute('aria-label', 'Сообщение в поддержку');
    ui.send = el('button', 'btn main sw-send', 'Отправить'); ui.send.type = 'submit';
    form.append(ui.input, ui.send);
    ui.note = el('div', 'sw-note'); ui.note.setAttribute('role', 'status');
    form.onsubmit = function (e) { e.preventDefault(); send(ui.input.value); };
    ui.input.addEventListener('keydown', function (e) { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(ui.input.value); } });
    p.append(head, ui.log, chips, ui.contactRow, form, ui.note);
    document.body.append(p);
    ui.panel = p;
    document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && st.open) close(); });
    call('faq').then(function (d) {
      (d.faq || []).forEach(function (f) { ui.chips.append(chip(f)); });
      setStatus(d.availability);
    }).catch(function () {});
  }

  function open() {
    build();
    st.open = true;
    ui.panel.hidden = false;
    document.body.classList.add('sw-open');
    st.triggers.forEach(function (t) { t.setAttribute('aria-expanded', 'true'); });
    load(true).then(function () { markRead(); });
    setTimeout(function () { ui.input.focus(); }, 60);
    schedule();
  }
  function close() {
    if (!st.open) return;
    st.open = false;
    ui.panel.hidden = true;
    document.body.classList.remove('sw-open');
    st.triggers.forEach(function (t) { t.setAttribute('aria-expanded', 'false'); });
    if (st.returnFocus && st.returnFocus.focus) st.returnFocus.focus();
    schedule();
  }
  function toggle(from) { st.returnFocus = from || st.returnFocus; st.open ? close() : open(); }

  function tick() {
    st.timer = 0;
    if (document.hidden) return schedule();
    var go = st.open ? load(false) : ((csrf() || flag()) ? call('unread').then(function (d) { if (d.ok) setBadge(d.unread || 0); }) : Promise.resolve());
    Promise.resolve(go).catch(function () {}).then(schedule);
  }
  function schedule() {
    clearTimeout(st.timer);
    st.timer = setTimeout(tick, st.open ? 3000 : 30000);
  }

  function register(node) {
    if (!node || st.triggers.indexOf(node) >= 0) return;
    if (!node.querySelector('.sw-badge')) { var b = el('span', 'sw-badge', '0'); b.hidden = true; node.append(b); }
    node.setAttribute('aria-haspopup', 'dialog'); node.setAttribute('aria-expanded', 'false'); node.setAttribute('aria-controls', 'sw-panel');
    node.addEventListener('click', function (e) { e.preventDefault(); toggle(node); });
    st.triggers.push(node);
  }

  function mount(opts) {
    st.opts = opts || {};
    if (st.opts.position === 'top') document.documentElement.classList.add('sw-top');
    if (st.opts.fab) {
      var f = el('button', 'sw-fab');
      f.type = 'button'; f.setAttribute('aria-label', 'Чат поддержки');
      f.innerHTML = '<svg viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12a8 8 0 0 1-11.6 7.1L4 20.5l1.4-4.6A8 8 0 1 1 21 12z"/></svg>';
      document.body.append(f);
      register(f);
    }
    [].concat(st.opts.trigger || []).forEach(register);
    schedule();
    setTimeout(function () { if (csrf() || flag()) call('unread').then(function (d) { if (d.ok) setBadge(d.unread || 0); }).catch(function () {}); }, 1200);
  }

  window.GSSupport = { mount: mount, open: open, close: close, toggle: toggle, register: register };
})();

/* The sharing page: what a guest sees. It is separate from Pi-Manager's own page and knows nothing about it. Every name
   and message is put on the page as text (textContent), never as HTML. What a guest may do is decided on the Pi. */
(function () {
  'use strict';
  var $ = function (id) { return document.getElementById(id); };
  var S = { csrf: '', write: false, max: 0, dir: '', items: [], up: false, ask: false, days: 30, pwMin: 10, root: '' };

  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
  function say(node, text, bad) { node.textContent = text || ''; node.classList.toggle('bad', !!bad); node.hidden = !text; }
  function size(n) { var u = ['B', 'KB', 'MB', 'GB', 'TB'], i = 0; while (n >= 1024 && i < 4) { n /= 1024; i++; } return (i && n < 10 ? n.toFixed(1) : Math.round(n)) + ' ' + u[i]; }
  function when(t) { return new Date(t * 1000).toLocaleString([], { day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' }); }
  function join(a, b) { return a ? a + '/' + b : b; }
  function wait(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }

  async function api(ep, body, opt) {
    var o = Object.assign({ credentials: 'same-origin', cache: 'no-store', headers: {} }, opt || {}), r, d;
    if (body !== undefined) { o.method = 'POST'; o.headers['Content-Type'] = 'application/json'; o.body = JSON.stringify(body); }
    if (o.method) o.headers['X-PFM-CSRF'] = S.csrf;
    try { r = await fetch('api/' + ep, o); } catch (e) { return { status: 0, error: 'No connection. Check your network and try again.' }; }
    try { d = await r.json(); } catch (e) { d = {}; }
    if (!d || typeof d !== 'object') d = {};
    d.status = r.status;
    if (r.status !== 200 && !d.error) d.error = r.status === 413 ? 'That is too large.' : 'Something went wrong (' + r.status + '). Try again.';
    if (r.status === 401 && d.login) gate('You were signed out. Please sign in again.');
    return d;
  }

  /* signing in, and asking for access */
  function gate(text, good) {
    $('files').hidden = true; $('gate').hidden = false; S.csrf = '';
    if ($('dlg').open) $('dlg').close();
    form(false); say($('gateMsg'), text, !good);
  }
  function form(ask) {
    $('inForm').hidden = ask; $('askForm').hidden = !ask; $('swap').hidden = !S.ask && !ask;
    $('gateText').textContent = ask ? 'Choose a name and a password. You can sign in once the owner has said yes.' : 'Sign in to see the files shared with you.';
    $('swapBtn').textContent = ask ? 'I already have access: sign in' : 'No access yet? Ask for it';
    say($('gateMsg'), '');
  }
  $('swapBtn').addEventListener('click', function () { form($('askForm').hidden); ($('askForm').hidden ? $('inName') : $('askName')).focus(); });
  $('inForm').addEventListener('submit', async function (e) {
    e.preventDefault(); $('inBtn').disabled = true;
    var d = await api('login', { user: $('inName').value.trim(), password: $('inPw').value, remember: $('inKeep').checked });
    $('inBtn').disabled = false; $('inPw').value = '';
    if (d.status !== 200) { say($('gateMsg'), d.error, true); return; }
    say($('gateMsg'), ''); start();
  });
  $('askForm').addEventListener('submit', async function (e) {
    e.preventDefault();
    var n = $('askName').value.trim().toLowerCase(), p = $('askPw').value;
    if (p !== $('askPw2').value) { say($('gateMsg'), 'The two passwords are not the same.', true); return; }
    if (p.length < S.pwMin) { say($('gateMsg'), 'Use at least ' + S.pwMin + ' characters for the password.', true); return; }
    $('askBtn').disabled = true;
    var d = await api('signup', { user: n, password: p });
    $('askBtn').disabled = false;
    if (d.status !== 200) { say($('gateMsg'), d.error, true); return; }
    $('askForm').reset(); form(false); $('inName').value = n;
    say($('gateMsg'), 'Your request was sent. You can sign in here once the owner has said yes.');
  });

  async function start() {
    var d = await api('state');
    if (d.status !== 200) { gate(d.error); return; }
    S.ask = !!d.signup; S.days = d.days || 30; S.pwMin = d.pwMin || S.pwMin; S.max = d.maxUpload || 0;
    $('inKeepTxt').textContent = 'Keep me signed in on this device for ' + S.days + ' day' + (S.days === 1 ? '' : 's');
    if (!d.auth) { gate(d.https === false ? 'This connection is not encrypted. Open this page with https://' : ''); return; }
    S.csrf = d.csrf;
    if (!d.guest) { owner(); return; }
    S.write = !!d.guest.write; S.root = d.guest.name || 'Shared files';
    $('title').textContent = S.root; document.title = S.root + ' \u00b7 Shared files';
    $('whoami').textContent = 'Signed in as ' + d.user + (S.write ? '' : '. You can look at and download the files here.');
    $('upBtn').hidden = $('newBtn').hidden = !S.write;
    $('gate').hidden = true; $('files').hidden = false;
    go();
  }
  function owner() {                              // signed in to Pi-Manager itself in this browser
    gate(''); $('inForm').hidden = $('swap').hidden = true;
    $('gateText').textContent = 'You are signed in to Pi-Manager itself in this browser, so there is nothing to show here. To see this page as a guest, open it in a private window.';
    var m = $('gateMsg'); m.textContent = ''; m.classList.remove('bad'); m.hidden = false;
    var a = el('a', 'link', 'Back to Pi-Manager'); a.href = './'; m.appendChild(a);
  }

  /* the files. A name can hold bytes that aren't UTF-8; the Pi sends each as one odd character (\udc80 to \udcff), which an
     address can't hold as it is: they go in base64 */
  function odd(p) { return /[\ud800-\udfff]/.test(p.replace(/[\ud800-\udbff][\udc00-\udfff]/g, '')); }
  function q(p) {
    if (!odd(p)) return 'p=' + encodeURIComponent(p);
    var b = p.replace(/[\ud800-\udbff][\udc00-\udfff]|[\s\S]/g, function (c) {
      var n = c.charCodeAt(0);
      return c.length === 1 && n >= 0xd800 && n <= 0xdfff ? (n >= 0xdc80 && n <= 0xdcff ? String.fromCharCode(n - 0xdc00) : '?') : unescape(encodeURIComponent(c));
    });
    return 'p64=' + btoa(b).replace(/\+/g, '-').replace(/\//g, '_');
  }
  function here() {
    var h = location.hash.slice(1), m = /^p64=([\w=-]+)$/.exec(h);
    try {
      if (!m) return decodeURIComponent(h).replace(/^\/+|\/+$/g, '');
      return atob(m[1].replace(/-/g, '+').replace(/_/g, '/')).replace(/[\xc2-\xf4][\x80-\xbf]{1,3}|[\x80-\xff]/g, function (c) {
        try { return decodeURIComponent(escape(c)); } catch (e) { return c.replace(/[\s\S]/g, function (x) { return String.fromCharCode(0xdc00 + x.charCodeAt(0)); }); }
      });
    } catch (e) { return ''; }
  }
  function goTo(dir) { location.hash = odd(dir) ? q(dir) : dir.split('/').map(encodeURIComponent).join('/'); }
  function go() { S.dir = here(); say($('msg'), ''); load(); }
  window.addEventListener('hashchange', function () { if (!$('files').hidden) go(); });
  async function load() {
    var dir = S.dir, d = await api('list?' + q(dir));
    if (dir !== S.dir || $('files').hidden) return;
    crumbs();
    if (d.status !== 200) { S.items = []; draw(); say($('msg'), d.error, true); $('foot').textContent = ''; return; }
    S.items = Array.isArray(d.entries) ? d.entries : []; draw();
    $('foot').textContent = S.write ? size(d.free || 0) + ' free.' + (S.max ? ' Largest file: ' + size(S.max) + '.' : '') + ' Files here can be deleted, but not changed or replaced.' : '';
  }
  function crumbs() {
    var n = $('crumbs'), at = ''; n.textContent = '';
    if (!S.dir) return;
    var parts = S.dir.split('/');
    [S.root].concat(parts).forEach(function (p, i) {
      if (i) { at = join(at, p); n.appendChild(el('span', 'muted', '/')); }
      if (i === parts.length) { n.appendChild(el('b', '', p)); return; }
      var b = el('button', 'link', p), to = at; b.type = 'button'; b.addEventListener('click', function () { goTo(to); }); n.appendChild(b);
    });
  }
  var ORDER = {
    new: function (a, b) { return b.mtime - a.mtime; }, old: function (a, b) { return a.mtime - b.mtime; },
    name: function () { return 0; }, size: function (a, b) { return b.size - a.size; }
  };
  function draw() {
    var ul = $('list'), o = ORDER[$('sort').value] || ORDER.new; ul.textContent = '';
    S.items.slice().sort(function (a, b) { return (b.dir - a.dir) || o(a, b) || String(a.name).localeCompare(String(b.name), undefined, { numeric: true }); }).forEach(function (f) {
      var li = el('li'), nm = el('div', 'nm'), acts = el('div', 'acts'), p = join(S.dir, f.name);
      if (f.dir) {
        var b = el('button', 'link', f.name); b.type = 'button'; b.addEventListener('click', function () { goTo(p); });
        nm.appendChild(b); nm.appendChild(el('small', '', 'Folder \u00b7 ' + when(f.mtime)));
        acts.appendChild(button('Open', '', function () { goTo(p); }, f.name));
        acts.appendChild(button('Zip', '', function () { zip([f.name]); }, f.name));
      } else {
        nm.appendChild(el('b', '', f.name)); nm.appendChild(el('small', '', size(f.size) + ' \u00b7 ' + when(f.mtime)));
        var a = el('a', 'btn', 'Download'); a.href = 'api/download?' + q(p); a.setAttribute('download', ''); a.setAttribute('aria-label', 'Download ' + f.name);
        acts.appendChild(a);
        if (S.write) acts.appendChild(button('Delete', 'bad', function () { remove(f, p); }, f.name));
      }
      li.appendChild(nm); li.appendChild(acts); ul.appendChild(li);
    });
    if (!S.items.length) ul.appendChild(el('li', 'muted', 'Nothing here yet.'));
    $('zipBtn').disabled = !S.items.length;
  }
  function button(text, cls, fn, about) { var b = el('button', 'btn ' + cls, text); b.type = 'button'; b.setAttribute('aria-label', text + ' ' + about); b.addEventListener('click', fn); return b; }
  $('sort').addEventListener('change', draw);
  async function zip(names) {
    var d = await api('zipdl/prepare', { p: S.dir, items: names });
    if (d.status !== 200) { say($('msg'), d.error, true); return; }
    var a = el('a'); a.href = 'api/zipdl?t=' + encodeURIComponent(d.t); a.download = '';       // (a link: an upload that is running isn't disturbed)
    document.body.appendChild(a); a.click(); a.remove();
  }
  $('zipBtn').addEventListener('click', function () { zip(S.items.map(function (f) { return f.name; })); });

  /* small windows */
  var dlgGo = null;
  function dialog(title, text, body, yes, go) {
    $('dlgTitle').textContent = title; $('dlgText').textContent = text; $('dlgText').hidden = !text; $('dlgYes').textContent = yes; say($('dlgMsg'), '');
    var b = $('dlgBody'); b.textContent = ''; body.forEach(function (x) { b.appendChild(x); });
    dlgGo = go; $('dlgYes').disabled = false; $('dlg').showModal();
  }
  function field(label, type) {
    var l = el('label', '', label), i = el(type === 'area' ? 'textarea' : 'input'); if (type !== 'area') i.type = type;
    l.appendChild(i); return { box: l, input: i };
  }
  $('dlgNo').addEventListener('click', function () { $('dlg').close(); });
  $('dlg').addEventListener('close', function () { $('dlgBody').textContent = ''; dlgGo = null; });
  $('dlgForm').addEventListener('submit', async function (e) {
    e.preventDefault(); if (!dlgGo || $('dlgYes').disabled) return;
    $('dlgYes').disabled = true; var bad = await dlgGo(); $('dlgYes').disabled = false;
    if (bad) say($('dlgMsg'), bad, true); else if ($('dlg').open) $('dlg').close();
  });
  function remove(f, p) {
    dialog('Delete this file?', f.name + ' (' + size(f.size) + ') is deleted for everyone. It can\u2019t be brought back.', [], 'Delete', async function () {
      var d = await api('delete', { p: p }); if (d.status !== 200) return d.error;
      say($('msg'), 'Deleted ' + f.name + '.'); load();
    });
  }
  $('newBtn').addEventListener('click', function () {
    var n = field('Name', 'text'), t = field('Text', 'area'), dir = S.dir; n.input.value = 'note.txt'; n.input.maxLength = 200; n.input.required = true;
    dialog('New file', 'It can\u2019t be changed once it is saved, only deleted.', [n.box, t.box], 'Save', async function () {
      var d = await api('mkfile', { p: dir, name: n.input.value, text: t.input.value }); if (d.status !== 200) return d.error;
      say($('msg'), 'Saved ' + n.input.value.trim() + '.'); load();
    });
    n.input.select();
  });
  $('pwBtn').addEventListener('click', function () {
    var a = field('Password now', 'password'), b = field('New password', 'password'), c = field('New password again', 'password');
    a.input.autocomplete = 'current-password'; b.input.autocomplete = c.input.autocomplete = 'new-password'; [a, b, c].forEach(function (x) { x.input.required = true; });
    dialog('Change your password', '', [a.box, b.box, c.box], 'Change', async function () {
      if (b.input.value !== c.input.value) return 'The two new passwords are not the same.';
      if (b.input.value.length < S.pwMin) return 'Use at least ' + S.pwMin + ' characters.';
      var d = await api('settings/password', { current: a.input.value, new: b.input.value }); if (d.status !== 200) return d.error;
      say($('msg'), 'Your password was changed.');
    });
  });
  $('outBtn').addEventListener('click', async function () {
    var d = await api('logout', {}); if (d.status !== 200 && d.status !== 401) { say($('msg'), d.error, true); return; }
    history.replaceState(null, '', location.pathname); $('ups').textContent = ''; $('list').textContent = ''; S.items = []; gate('You are signed out.', true);
  });

  /* uploading, in pieces that are sent again after a dropped connection */
  function second(name, n) { var i = name.lastIndexOf('.'); return i > 0 ? name.slice(0, i) + ' (' + n + ')' + name.slice(i) : name + ' (' + n + ')'; }
  async function again(o, fn) {
    for (var t = 1; ; t++) {
      var d = await fn();
      if (o.stop || (d.status && d.status < 502) || t >= 6) return d;
      o.say('Connection problem, trying again\u2026'); await wait(1500 * t);
    }
  }
  function row(f, dir) {
    var li = el('li'), nm = el('div', 'nm'), b = el('b', '', f.name), st = el('small', '', 'Waiting'), bar = el('progress'), acts = el('div', 'acts');
    var o = { f: f, dir: dir, li: li, name: b, bar: bar, stop: false, say: function (t) { st.textContent = t; } };
    bar.max = Math.max(1, f.size); bar.value = 0;
    o.btn = button('Cancel', '', function () { if (o.done) li.remove(); else { o.stop = true; o.say('Stopping\u2026'); } }, f.name);
    nm.appendChild(b); nm.appendChild(st); acts.appendChild(o.btn); li.appendChild(nm); li.appendChild(acts); li.appendChild(bar); $('ups').appendChild(li);
    return o;
  }
  async function send(o) {
    var f = o.f, name = f.name, d, id, off, piece = 1048576;
    if (S.max && f.size > S.max) return 'Too large: the limit is ' + size(S.max) + '.';
    for (var n = 2; ; n++) {
      d = await again(o, function () { return api('upload/start', { p: o.dir, name: name, size: f.size }); });
      if (d.status !== 409 || n > 99) break;
      name = second(f.name, n);                   // nothing here is ever replaced
    }
    if (d.status !== 200) return d.error;
    o.name.textContent = name; id = d.id; off = d.received;
    while (off < f.size && !o.stop) {
      var t = Date.now(), from = off, body = f.slice(off, Math.min(f.size, off + Math.min(piece, d.chunk || 1048576)));
      var c = await again(o, function () { return api('upload/chunk?id=' + id + '&offset=' + off, undefined, { method: 'PUT', body: body, headers: { 'Content-Type': 'application/octet-stream' } }); });
      if (c.status !== 200 && !(c.status === 409 && typeof c.received === 'number')) return c.error;
      off = c.received; o.bar.value = off; o.say(size(off) + ' of ' + size(f.size));
      piece = Math.max(262144, Math.min(piece * 2, Math.round((off - from) * 400 / Math.max(1, Date.now() - t))));
    }
    if (o.stop) { await api('upload/cancel', { id: id }); return 'Cancelled.'; }
    d = await again(o, function () { return api('upload/finish', { id: id }); });
    return d.status === 200 ? '' : d.error;
  }
  var line = [];
  async function upload(files) {
    if (!S.write || !files.length) return;
    files.forEach(function (f) { line.push(row(f, S.dir)); });
    if (S.up) return;
    S.up = true; var lock = null;
    try { lock = navigator.wakeLock ? await navigator.wakeLock.request('screen') : null; } catch (e) { lock = null; }
    while (line.length) {
      var o = line.shift(), bad;
      try { bad = o.stop ? 'Cancelled.' : await send(o); } catch (e) { bad = 'This file couldn\u2019t be read.'; }
      o.done = true; o.btn.textContent = 'Hide'; o.btn.setAttribute('aria-label', 'Hide ' + o.f.name); o.bar.hidden = true; o.say(bad || 'Uploaded, ' + size(o.f.size));
      if (!bad && o.dir === S.dir) load();
    }
    S.up = false; if (lock) lock.release().catch(function () {});
  }
  window.addEventListener('beforeunload', function (e) { if (S.up) e.preventDefault(); });
  // an iPhone hands over photos as they are only to a page that names their formats
  if (/iPhone|iPad|iPod/.test(navigator.userAgent) || (/Macintosh/.test(navigator.userAgent) && navigator.maxTouchPoints > 1))
    $('pick').accept = 'image/png,image/jpeg,image/heic,image/heif,image/heic-sequence,image/webp,image/gif,image/tiff,image/avif,image/bmp,image/svg+xml,image/x-adobe-dng,video/quicktime,video/mp4,video/*,audio/*,text/*,application/*,*/*';
  $('upBtn').addEventListener('click', function () { $('pick').click(); });
  $('pick').addEventListener('change', function () { var l = Array.prototype.slice.call($('pick').files || []); $('pick').value = ''; upload(l); });
  var dz = $('drop'), depth = 0;
  function has(e) { return S.write && e.dataTransfer && Array.prototype.indexOf.call(e.dataTransfer.types, 'Files') >= 0; }
  dz.addEventListener('dragenter', function (e) { if (has(e)) { e.preventDefault(); depth++; dz.classList.add('over'); } });
  dz.addEventListener('dragover', function (e) { if (has(e)) e.preventDefault(); });
  dz.addEventListener('dragleave', function () { if (--depth <= 0) { depth = 0; dz.classList.remove('over'); } });
  dz.addEventListener('drop', function (e) { if (!has(e)) return; e.preventDefault(); depth = 0; dz.classList.remove('over'); upload(Array.prototype.slice.call(e.dataTransfer.files)); });

  start();
})();

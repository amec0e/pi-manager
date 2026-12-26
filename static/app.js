// Pi-Manager - browser side. Talks to the Python service at ./api/ (same origin).
// Everything shown from the Pi is inserted with textContent, never as HTML.
(function () {
  'use strict';
  var $ = function (id) { return document.getElementById(id); };
  var S = { csrf: '', maxUpload: 0, path: null, home: '', whole: false, uploading: false, editing: null,
    admin: 0, adminAt: 0, adminAvailable: false, view: '', hist: { cpu: [], temp: [] }, poll: null,
    selecting: false, sel: new Set(), entries: [], listed: null,
    pr: { timer: null, data: null, sort: 'name', desc: false, paused: false, view: 'procs', svc: null } };
  var ONCE = { on: false, last: 0, busy: 0 };   // admin unlocked for one change only (see unlockAdmin)
  var SVGNS = 'http://www.w3.org/2000/svg';

  // ---------------------------------------------------------------- helpers
  function fmt(b) { var u = ['B', 'KB', 'MB', 'GB', 'TB'], i = 0; while (b >= 1024 && i < 4) { b /= 1024; i++; } return (i ? b.toFixed(b < 10 ? 2 : 1) : Math.round(b)) + ' ' + u[i]; }
  function rate(b) { return fmt(b) + '/s'; }
  function sleep(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }
  function el(tag, props, kids) {
    var e = document.createElement(tag);
    Object.keys(props || {}).forEach(function (k) { if (k === 'text') e.textContent = props[k]; else if (k === 'cls') e.className = props[k]; else e[k] = props[k]; });
    (kids || []).forEach(function (c) { if (c !== null && c !== undefined && c !== false) e.appendChild(typeof c === 'string' ? document.createTextNode(c) : c); });
    return e;
  }
  // Text with warnings in it: the parts between {! and !} (the consequences and pitfalls: what's lost, what stops,
  // what can't be undone) are shown in red; the rest as normal text. W('...') marks a part.
  function W(t) { return '{!' + t + '!}'; }
  function rich(node, text) {
    node.textContent = '';
    String(text || '').split(/\{!([\s\S]*?)!\}/).forEach(function (part, i) {
      if (part) node.appendChild(i % 2 ? el('span', { cls: 'warn-txt', text: part }) : document.createTextNode(part));
    });
    return node;
  }
  function svg(tag, attrs) { var e = document.createElementNS(SVGNS, tag); Object.keys(attrs || {}).forEach(function (k) { e.setAttribute(k, attrs[k]); }); return e; }

  // ---------------------------------------------------------------- (i) info buttons
  // Descriptions sit behind a small circled i instead of notes under things. In the page, <span class="tip">text</span>
  // becomes an (i) button in its place (or inside the element named by data-at), and the text is shown in a small card
  // when the button is pressed: by the button on wide screens, in the middle of the screen on phones. The text is read
  // when it opens, so a description the page changes stays current; an empty one hides its button. A tip with the
  // class "warn" (a warning) is shown in the page as it is, not hidden behind the button.
  var tipOpen = null;
  function infoSvg() {
    var s = svg('svg', { viewBox: '0 0 24 24', 'aria-hidden': 'true' });
    s.appendChild(svg('circle', { cx: 12, cy: 12, r: 9 })); s.appendChild(svg('path', { d: 'M12 11v6' }));
    s.appendChild(svg('circle', { cx: 12, cy: 7.6, r: 0.6, 'class': 'dot' })); return s;
  }
  function infoBtn(text, title) {       // text: a string, or a function giving it when pressed
    var b = el('button', { type: 'button', cls: 'info-i' }); b.appendChild(infoSvg());
    b.setAttribute('aria-label', 'More about ' + (title || 'this')); b.setAttribute('aria-expanded', 'false');
    b.tipText = text; b.tipTitle = title || '';
    b.addEventListener('click', function (e) { e.preventDefault(); e.stopPropagation(); if (tipOpen === b) tipClose(); else tipShow(b); });
    return b;
  }
  function tipClose() {
    if (!tipOpen) return;
    tipOpen.setAttribute('aria-expanded', 'false'); tipOpen = null;
    var p = $('tipPop'); if (p) p.hidden = true;
  }
  function tipShow(b) {
    tipClose();
    var p = $('tipPop');
    if (!p) { p = el('div', { id: 'tipPop', cls: 'tip-pop', role: 'dialog' }); p.hidden = true; document.body.appendChild(p); }
    var t = typeof b.tipText === 'function' ? b.tipText() : b.tipText;
    p.textContent = '';
    if (b.tipTitle) p.appendChild(el('b', { text: b.tipTitle }));
    String(t || '').split('\n').forEach(function (line) { if (line) p.appendChild(rich(el('p'), line)); });
    p.setAttribute('aria-label', b.tipTitle || 'More information');
    p.hidden = false; tipOpen = b; b.setAttribute('aria-expanded', 'true');
    // always right under the (i) that was pressed (above it only when there's no room below), with a small arrow to it
    var r = b.getBoundingClientRect(), w = p.offsetWidth, h = p.offsetHeight, cx = r.left + r.width / 2;
    var left = Math.max(8, Math.min(cx - 28, innerWidth - w - 8));
    var up = r.bottom + 10 + h > innerHeight - 8 && r.top - 10 - h > 8;
    p.classList.toggle('up', up);
    p.style.left = Math.round(left) + 'px'; p.style.top = Math.round(up ? r.top - 10 - h : r.bottom + 10) + 'px';
    p.style.setProperty('--ax', Math.round(cx - left) + 'px');
  }
  document.addEventListener('pointerdown', function (e) { if (tipOpen && !e.target.closest('#tipPop, .info-i')) tipClose(); }, true);
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && tipOpen) { e.stopPropagation(); tipClose(); } }, true);
  window.addEventListener('scroll', function (e) { if (tipOpen && !(e.target.closest && e.target.closest('#tipPop'))) tipClose(); }, true);
  window.addEventListener('resize', tipClose);
  function tipTitleFor(src, at) {          // the label the (i) sits by: a heading, legend, field or tick box label
    if (src.getAttribute('data-title')) return src.getAttribute('data-title');
    var host = at || src.parentNode, h = host && (host.matches('h2,h3,h4,legend,b,.cmp-l') ? host : host.querySelector && host.querySelector('h2,h3,b,.cmp-l'));
    if (!h && host && host.closest && host.closest('label.check')) h = host;   // a plain tick box label: its own words
    var t = h ? Array.prototype.filter.call(h.childNodes, function (n) { return n.nodeType === 3 || (n.classList && !n.classList.contains('tip') && !n.classList.contains('stepn') && !n.classList.contains('info-i')); })
      .map(function (n) { return n.textContent; }).join('').trim() : '';
    return t.replace(/[:\s]+$/, '');
  }
  function tipsInit(root) {
    Array.prototype.forEach.call((root || document).querySelectorAll('.tip:not(.tip-src)'), function (src) {
      src.classList.add('tip-src');
      var at = src.getAttribute('data-at') ? $(src.getAttribute('data-at')) : null;
      var b = infoBtn(function () { return src.textContent.trim(); }, tipTitleFor(src, at));
      if (at) at.appendChild(b); else src.parentNode.insertBefore(b, src);
      function paint() {
        var empty = !src.textContent.trim() || src.hasAttribute('hidden'), warn = src.classList.contains('warn');
        b.hidden = empty || warn; src.classList.toggle('tip-show', warn && !empty);
        if (b.hidden && tipOpen === b) tipClose();
      }
      if (window.MutationObserver) new MutationObserver(paint).observe(src, { childList: true, characterData: true, subtree: true, attributes: true });
      paint();
    });
  }
  tipsInit();
  function join(a, b) { return a ? a + '/' + b : b; }
  function parent(p) { var i = p.lastIndexOf('/'); return i < 0 ? '' : p.slice(0, i); }
  function base(p) { return p.slice(p.lastIndexOf('/') + 1); }
  function show(p) { return S.whole ? '/' + p : (p || 'top folder'); }      // how a path is shown to you
  function hashOf(p) { return '#/' + encodeURIComponent(p).replace(/%2F/g, '/'); }
  function perm(mode, type) {
    var s = type === 'dir' ? 'd' : type === 'link' ? 'l' : '-', r = 'rwxrwxrwx';
    for (var i = 0; i < 9; i++) s += (mode & (256 >> i)) ? r[i] : '-';
    s = s.split('');
    if (mode & 2048) s[3] = (mode & 64) ? 's' : 'S';
    if (mode & 1024) s[6] = (mode & 8) ? 's' : 'S';
    if (mode & 512) s[9] = (mode & 1) ? 't' : 'T';
    return s.join('');
  }
  function oct(mode) { return ('000' + mode.toString(8)).slice(-4); }
  function when(t) { var d = new Date(t * 1000), z = function (n) { return (n < 10 ? '0' : '') + n; }; return d.getFullYear() + '-' + z(d.getMonth() + 1) + '-' + z(d.getDate()) + ' ' + z(d.getHours()) + ':' + z(d.getMinutes()); }
  function dur(s) { var d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60); return (d ? d + 'd ' : '') + (d || h ? h + 'h ' : '') + m + 'm'; }
  function ext(n) { var i = n.lastIndexOf('.'); return i > 0 && i > n.length - 6 ? n.slice(i + 1).toUpperCase() : ''; }

  // Short messages (what worked, what didn't) go to Notifications in the top bar: nothing pops up on the page.
  // The button's dot shows there is something new (red for a problem). Messages from before Notifications is set up wait.
  var NOTE_Q = [];
  function flash(type, msg, btn) {
    if (!ACT) { NOTE_Q.push([type, msg, btn]); return; }
    noteAdd(type, msg, btn);
  }
  function clearFlash() {                            // after unlocking admin: the "needs admin" messages and their buttons are done with
    if (ACT) ACT.rows.filter(function (o) { return o.kind === 'note' && o.extra; }).forEach(actRemove);
  }
  function errorFlash(d) {
    var btn = null;
    if (d.status === 403 && S.adminAvailable && !adminLeft() && !d.adminEnded && !d.noAdmin) {
      btn = el('button', { type: 'button', cls: 'btn small', text: 'Unlock admin' });
      btn.addEventListener('click', function () { unlockAdmin(false); });
    }
    flash('error', d.error || 'Failed.', btn);
    if (d.adminEnded) refreshState();
  }

  function parse(r) {
    return r.text().then(function (t) {
      var d; try { d = JSON.parse(t); } catch (e) { d = { error: 'Unexpected reply from the Pi (HTTP ' + r.status + ').' }; }
      d.status = r.status; return d;
    });
  }
  // Phones (iOS Safari above all) sometimes send a request down a connection the Pi has just closed for
  // being idle; the request is lost ("Load failed") and Safari doesn't resend it. A change that is safe to
  // repeat (setting the same permissions, owner or file contents again) is sent again by itself. Any other
  // lost change comes back as an error (status 0) the page shows, instead of a promise that never ends and a
  // greyed-out button. opts.timeout (ms) stops waiting for a reply that never comes.
  var SAFE_AGAIN = { chmod: 1, chown: 1, save: 1, 'upload/start': 1, 'upload/finish': 1, 'zip/cancel': 1, 'admin/lock': 1 };
  var TOUCH = (navigator.maxTouchPoints || 0) > 1;
  function api(ep, body, opts) {
    if (!ONCE.on || ep === 'admin/lock') return api1(ep, body, opts);
    var post = body !== undefined, done = function () { ONCE.busy--; if (post) ONCE.last = Date.now(); };
    ONCE.busy++;
    return api1(ep, body, opts).then(function (d) { done(); return d; }, function (e) { done(); throw e; });
  }
  function api1(ep, body, opts) {
    opts = opts || {};
    var post = body !== undefined, tries = 0, again = opts.retry !== undefined ? opts.retry : (post && SAFE_AGAIN[ep] ? 2 : 0);
    function once() {
      var init = { method: post ? 'POST' : 'GET', credentials: 'same-origin', headers: {} }, ctl = null, tm = null;
      if (post) { init.headers['Content-Type'] = 'application/json'; init.body = JSON.stringify(body); init.headers['X-PFM-CSRF'] = S.csrf; }
      if (post && TOUCH) init.headers['X-PFM-Touch'] = '1';   // for the activity log's device type: Safari on an iPad says it's a Mac
      if (opts.timeout && window.AbortController) { ctl = new AbortController(); init.signal = ctl.signal; tm = setTimeout(function () { ctl.abort(); }, opts.timeout); }
      return fetch('api/' + ep, init).then(parse).then(function (d) {
        clearTimeout(tm);
        if (d.status === 401 && d.login && !opts.quiet) showLogin('Your session ended. Please sign in again.');
        return d;
      }, function (e) {
        clearTimeout(tm);
        var late = e && e.name === 'AbortError';
        if (!late && tries++ < again) return sleep(300 * tries).then(once);
        if (!post) throw e;
        return { status: 0, net: true, error: late ? 'The Pi didn\u2019t answer within ' + Math.round(opts.timeout / 1000) + ' seconds, so the page stopped waiting. Reload the list to see whether it changed, then try again.'
          : 'The connection to the Pi dropped (' + ((e && e.message) || 'network error') + ')' + (again ? ', ' + (again + 1) + ' times in a row' : '') +
            '. It may not have been done. Check your Wi-Fi and try again.' };
      });
    }
    return once();
  }
  function q(p) { return '?p=' + encodeURIComponent(p); }

  // ---------------------------------------------------------------- light / dark
  // The page follows the device until the toggle is used; the choice is kept in a cookie so the Pi
  // can send the page already in that mode (no flash of the other one while it loads).
  var LIGHT_MQ = window.matchMedia ? window.matchMedia('(prefers-color-scheme: light)') : null;
  function themeNow() { return document.documentElement.getAttribute('data-theme') || (LIGHT_MQ && LIGHT_MQ.matches ? 'light' : 'dark'); }
  function themePaint() {
    var light = themeNow() === 'light', b = $('themeBtn'), ns = 'http://www.w3.org/2000/svg', svg = document.createElementNS(ns, 'svg'), path = document.createElementNS(ns, 'path');
    svg.setAttribute('viewBox', '0 0 24 24'); svg.setAttribute('aria-hidden', 'true');
    path.setAttribute('d', light ? 'M20 14.5A8 8 0 0 1 9.5 4 8 8 0 1 0 20 14.5z'      // moon: go dark
      : 'M12 8a4 4 0 1 1 0 8 4 4 0 0 1 0-8zM12 2.5v2M12 19.5v2M4.6 4.6l1.4 1.4M18 18l1.4 1.4M2.5 12h2M19.5 12h2M4.6 19.4 6 18M18 6l1.4-1.4');   // sun: go light
    svg.appendChild(path); b.textContent = ''; b.appendChild(svg);
    var t = light ? 'Switch to dark mode' : 'Switch to light mode';
    b.setAttribute('aria-label', t); b.title = t;
  }
  $('themeBtn').addEventListener('click', function () {
    var to = themeNow() === 'light' ? 'dark' : 'light', path = location.pathname.replace(/[^\/]*$/, '');
    document.documentElement.setAttribute('data-theme', to);
    document.cookie = 'pfm-theme=' + to + '; Path=' + path + '; Max-Age=31536000; SameSite=Strict' + (location.protocol === 'https:' ? '; Secure' : '');
    themePaint();
  });
  if (LIGHT_MQ && LIGHT_MQ.addEventListener) LIGHT_MQ.addEventListener('change', themePaint);
  themePaint();

  // ---------------------------------------------------------------- dialog (instead of prompt/confirm)
  var modalDone = null;
  function ask(o) {   // {title, text, label, value, type, ok, danger, input:false, alt: 'third button' (resolves 'alt'), cancel: 'label'}
    return new Promise(function (resolve) {
      if (modalDone) modalDone(null);
      $('modalTitle').textContent = o.title; rich($('modalText'), o.text); $('modalText').hidden = !o.text;
      $('modalErr').textContent = '';
      if (o.err) $('modalErr').appendChild(el('div', { cls: 'flash error', role: 'alert', text: o.err }));
      var inp = $('modalInput');
      $('modalField').hidden = o.input === false;
      $('modalLabel').textContent = o.label || '';
      $('modalPre').hidden = !o.pre; $('modalPre').textContent = o.pre || ''; $('modalPre').classList.toggle('log', !!o.preLog);
      if (o.preLog && o.pre) logPaint($('modalPre'), o.pre);
      $('modalForm').classList.toggle('wide', !!o.wide); $('modalCancel').hidden = !!o.info;
      $('modalField2').hidden = !o.label2; $('modalLabel2').textContent = o.label2 || ''; $('modalInput2').value = o.value2 || '';
      inp.type = o.type || 'text'; inp.value = o.value || '';
      // The admin password goes with its own name ("pi-manager admin"), so a browser that offers to save it keeps it apart
      // from the sign-in password instead of replacing that one. Other passwords (an archive's) aren't offered for saving.
      inp.autocomplete = o.admin ? 'current-password' : 'off'; $('modalUser').disabled = !o.admin;
      $('modalOk').textContent = o.ok || 'OK';
      $('modalAlt').hidden = !o.alt; $('modalAlt').textContent = o.alt || ''; $('modalCancel').textContent = o.cancel || 'Cancel';
      $('modalOk').className = 'btn ' + (o.danger ? 'danger' : 'primary');
      $('modal').hidden = false;
      modalDone = function (v) { modalDone = null; $('modal').hidden = true; inp.value = ''; $('modalInput2').value = ''; resolve(v); };
      setTimeout(function () { if (o.input === false) $('modalOk').focus(); else { inp.focus(); inp.select(); } }, 30);
    });
  }
  $('modalForm').addEventListener('submit', function (e) {
    e.preventDefault();
    if (!modalDone) return;
    if ($('modalField').hidden) modalDone(true);
    else if (!$('modalField2').hidden) modalDone([$('modalInput').value, $('modalInput2').value]);
    else modalDone($('modalInput').value);
  });
  $('modalCancel').addEventListener('click', function () { if (modalDone) modalDone(null); });
  $('modalAlt').addEventListener('click', function () { if (modalDone) modalDone('alt'); });
  $('modal').addEventListener('click', function (e) { if (e.target === $('modal') && modalDone) modalDone(null); });
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && modalDone) modalDone(null); });

  // ---------------------------------------------------------------- login
  function showLogin(msg, ok) {
    if (S.selfUpd) return;            // updating Pi-Manager: the new version signs everyone out, but "it's installed" comes first
    if (!$('login').hidden && /^Your session ended/.test(msg || '')) return;   // a late reply after signing out: keep the message
    S.csrf = ''; stopPoll(); $('app').hidden = true; $('login').hidden = false;
    $('loginMsg').textContent = '';
    if (msg) $('loginMsg').appendChild(el('div', { cls: 'flash ' + (ok ? 'ok' : 'error'), text: msg }));
    $('httpHint').hidden = location.protocol === 'https:';
    $('certHint').hidden = !S.ca;                            // setup offers a certificate to install (since 2.24.0)
    $('pw').value = '';
    $('pw').focus({ preventScroll: true });                  // (a phone opens its keyboard only when you tap)
    window.scrollTo(0, 0);
    if (S.pageVer) fetch('api/state', { credentials: 'same-origin' }).then(parse).then(function (d) {   // signed out by an update?
      if (d.version && d.version !== S.pageVer) newVersion(d.version);
    }, function () {});
  }
  if (window.visualViewport) window.visualViewport.addEventListener('resize', function () {
    if (!$('login').hidden && document.activeElement === $('pw'))       // keyboard opened: keep the box in view, centred
      $('pw').closest('.login-card').scrollIntoView({ block: 'center' });
  });
  function enter(d) {
    S.csrf = d.csrf; applyState(d);
    $('login').hidden = true; $('app').hidden = false; route();
    zipRestore();                                // compress / extract / move / copy still running, or finished and not dismissed
    if (S.adminAvailable) { actImgPoll(true); actOneRestore(); }   // the same for Ventoy, SD Imager, firewall and installs
    if (S.view !== 'dash') api('sysinfo').then(function (x) { if (x.status === 200) { $('hostName').textContent = x.hostname; $('hostModel').textContent = x.model; } });
  }
  $('loginForm').addEventListener('submit', function (e) {
    e.preventDefault();
    $('loginBtn').disabled = true;
    api('login', { password: $('pw').value, remember: $('remember').checked }, { quiet: true }).then(function (d) {
      $('loginBtn').disabled = false;
      if (d.status === 200) {
        // The box keeps the password until the sign-in page has gone, so a browser can tell the sign-in worked and offer to
        // save it right away (Safari otherwise waits for the next page you open); it's emptied a moment later.
        refreshState().then(function (s) { if (s && s.auth) enter(s); setTimeout(function () { if ($('login').hidden) $('pw').value = ''; }, 1500); });
      }
      else showLogin(d.error || 'Sign-in failed.');
    }, function () { $('loginBtn').disabled = false; showLogin('The Pi did not answer.'); });
  });
  $('logout').addEventListener('click', async function () {
    var n = TM.list.filter(function (t) { return t.alive; }).length;
    var ok = await ask({ title: 'Sign out?', input: false, ok: 'Sign out',
      text: 'You\u2019ll need the password to sign in again.' + (n ? ' ' + W('Your ' + (n === 1 ? 'open terminal' : n + ' open terminals') + ' will close.') : '') +
        (adminLeft() ? ' ' + W('Admin mode ends too.') : '') + ' Zips, extracts and image writes that are running carry on.' });
    if (!ok) return;
    if (!(await leaveOk())) return;
    termHide();                                                  // stop the terminal's reads first
    api('logout', {}).then(function () { showLogin('Signed out.', true); });
  });

  // ---------------------------------------------------------------- state + admin mode
  function adminLeft() { return Math.max(0, Math.round(S.admin - (Date.now() - S.adminAt) / 1000)); }
  function applyState(d) {
    S.maxUpload = d.maxUpload || 0;
    S.home = d.home || ''; S.whole = !!d.whole;
    S.admin = d.admin || 0; S.adminAt = Date.now(); S.adminAvailable = !!d.adminAvailable;
    S.adminSys = !!d.adminSys && S.admin > 0;
    if (d.adminOnce && S.admin) { ONCE.on = true; ONCE.last = 0; }   // a one-change unlock left over (page reloaded): it locks now
    $('upHint').textContent = (S.maxUpload ? 'Largest file ' + fmt(S.maxUpload) + '. ' : 'No size limit (256 MB of disk is always kept free). ') + 'Files go up in pieces and resume after a Wi-Fi drop. You can also drop files on the list.';
    $('homeBtn').hidden = !S.whole;
    paintAdmin();
  }
  function refreshState() {
    return fetch('api/state', { credentials: 'same-origin' }).then(parse).then(function (d) {
      S.ca = !!d.ca;
      if (d.version && !S.pageVer) S.pageVer = d.version;
      else if (d.version && d.version !== S.pageVer && !S.selfUpd) { newVersion(d.version); return null; }
      if (d.auth) { S.csrf = d.csrf; applyState(d); }
      return d;
    }, function () { return null; });
  }
  // A new Pi-Manager signs everyone out (since 2.22.2). A page still running the old version's code reloads itself
  // to the sign-in page of the new one, which says why.
  function newVersion(v) {
    try { sessionStorage.setItem('pfm.updated', v); } catch (e) { /* private mode: no note, still reloads */ }
    location.reload();                               // the page is never cached, and its files carry the version in their address
  }
  // Phones keep a page in memory when you switch apps or tabs, and show it again as it was (with the old code).
  // Coming back to one: if Pi-Manager was updated meanwhile, load the new one.
  window.addEventListener('pageshow', function (e) { if (e.persisted && S.pageVer) refreshState(); });
  document.addEventListener('visibilitychange', function () { if (!document.hidden && S.pageVer && !S.selfUpd) refreshState(); });
  function paintAdmin() {
    var left = adminLeft();
    var bar = left > 0 && !ONCE.on;                  // a one-change unlock shows no admin bar: it locks by itself
    $('adminBtn').hidden = !S.adminAvailable || left > 0;
    $('adminBar').hidden = !bar;
    document.body.classList.toggle('is-admin', bar);
    if (!left) S.adminSys = false;
    $('adminSysTxt').hidden = !S.adminSys;
    if (left > 0) $('adminLeft').textContent = 'Locks in ' + Math.floor(left / 60) + ':' + ('0' + left % 60).slice(-2);
    if (S.view === 'term' && (left > 0) !== !!TM.wasAdmin) { TM.wasAdmin = left > 0; termTabs(); }
  }
  setInterval(function () {
    if (!S.csrf) return;
    var was = !$('adminBar').hidden; paintAdmin();
    if (was && !adminLeft()) { flash('ok', 'Admin mode has locked again.'); if (S.view === 'files') list(S.path); }
  }, 1000);
  // Unlock admin mode. The "Unlock admin" button (once = false) opens it for 10 minutes. Anything else that
  // needs it asks for the password as a pop-up (once = true): admin mode is on only for that one change and
  // locks again by itself as soon as the change is done (no requests running, no dialog open).
  async function unlockAdmin(once, what) {
    once = once === true;
    var err = '';
    for (;;) {
      var pw = await ask(once
        ? { title: 'Admin password needed', type: 'password', admin: true, label: 'Admin password', ok: 'Continue', err: err,
            text: (what || 'This') + ' needs the admin password. It\u2019s used for this one change only: admin mode locks again as soon as it\u2019s done.' }
        : { title: 'Unlock admin mode', type: 'password', admin: true, label: 'Admin password', ok: 'Unlock for 10 minutes', err: err,
            text: 'For 10 minutes, everything you do here runs as root: you can change any file (including system files), end any process and restart services. Lock it again as soon as you are done.' });
      if (pw === null) return;
      if (!pw) { err = 'Type the admin password.'; continue; }
      var d = await api('admin/unlock', { password: pw, once: once });
      if (d.status === 200) {
        S.admin = d.admin; S.adminAt = Date.now(); ONCE.on = once; ONCE.last = Date.now(); paintAdmin();
        if (!once) {
          clearFlash(); flash('ok', 'Admin mode is on for 10 minutes.');
          if (S.view === 'files') list(S.path);
        }
        return;
      }
      if (d.status === 401) return;
      if (d.status === 429 || d.status === 503) { flash('error', d.error || 'Admin unlock failed.'); return; }
      err = d.status === 403 ? (d.error || 'Wrong admin password.') + ' Try again.' : (d.error || 'Admin unlock failed.');
    }
  }
  // the one-change unlock: lock again once nothing is running and no dialog is open for a moment
  function dialogOpen() { return ['modal', 'dop', 'pick', 'perm', 'who'].some(function (id) { return !$(id).hidden; }); }
  function onceLock() {
    ONCE.on = false; S.admin = 0; S.adminSys = false; paintAdmin();
    // once: only a one-change unlock ends (the Pi may already have ended it, and given back admin mode that was on before)
    api('admin/lock', { once: true }).then(function (d) {
      if (d && d.admin) { S.admin = d.admin; S.adminAt = Date.now(); paintAdmin(); }
      if (S.view === 'files') list(S.path);
    });
  }
  setInterval(function () {
    if (ONCE.on && !adminLeft()) { ONCE.on = false; paintAdmin(); }    // the Pi already ended it
    else if (ONCE.on && !ONCE.busy && Date.now() - ONCE.last > 2500 && !dialogOpen()) onceLock();
  }, 500);
  $('adminBtn').addEventListener('click', function () { unlockAdmin(false); });
  $('adminLockBtn').addEventListener('click', function () {
    api('admin/lock', {}).then(function () { S.admin = 0; S.adminSys = false; paintAdmin(); flash('ok', 'Admin mode locked.'); if (DV.view) driveRender(); if (S.view === 'files') list(S.path); });
  });

  // ---------------------------------------------------------------- routing: #dash  #/folder/path  #edit/file/path
  function setView(v) {
    S.view = v;
    $('dash').hidden = v !== 'dash'; $('browse').hidden = v !== 'files'; $('editor').hidden = v !== 'edit'; $('procs').hidden = v !== 'procs';
    $('term').hidden = v !== 'term'; $('tabTerm').classList.toggle('active', v === 'term');
    $('net').hidden = v !== 'net';
    $('tabNet').classList.toggle('active', v === 'net');
    ['storage', 'parts', 'ventoy', 'sdimg', 'isoimager'].forEach(function (x) { $(x).hidden = v !== x; });
    $('tabStorage').classList.toggle('active', v === 'storage'); $('tabParts').classList.toggle('active', v === 'parts'); $('tabVentoy').classList.toggle('active', v === 'ventoy');
    $('tabSd').classList.toggle('active', v === 'sdimg'); $('tabIso').classList.toggle('active', v === 'isoimager');
    navOpen(false);
    if (v === 'storage' || v === 'parts' || v === 'ventoy' || v === 'sdimg' || v === 'isoimager') driveShow(v); else driveHide();
    $('tabDash').classList.toggle('active', v === 'dash');
    $('tabProcs').classList.toggle('active', v === 'procs' && S.pr.view === 'procs');
    $('tabSvcs').classList.toggle('active', v === 'procs' && S.pr.view === 'svcs');
    $('tabFiles').classList.toggle('active', v === 'files' || v === 'edit');
    $('activity').hidden = v !== 'activity'; $('tabAct').classList.toggle('active', v === 'activity');
    if (v === 'dash') startPoll(); else stopPoll();
    if (v === 'activity') alogLoad();
    if (v === 'procs') procStart(); else procStop();
    if (v === 'term') termShow(); else termHide();
    if (v === 'net') netShow(); else netHide();
  }
  // ---------------------------------------------------------------- Activity (menu, under Dashboard)
  // The log the Pi keeps of every change made from this page (and sign-ins). Pages of 25, 50 or 100;
  // only admin mode can clear it.
  var AL = { page: 1, pages: 1, per: 25, busy: false, open: {} };
  try { AL.per = [25, 50, 100].indexOf(+localStorage.getItem('pfm.alogPer')) >= 0 ? +localStorage.getItem('pfm.alogPer') : 25; } catch (e) { /* private mode */ }
  $('alogPer').value = String(AL.per);
  function fullTime(t) {
    var d = new Date(t * 1000), z = function (n) { return (n < 10 ? '0' : '') + n; };
    return d.getDate() + ' ' + 'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split(' ')[d.getMonth()] + ' ' + d.getFullYear() + ', ' + z(d.getHours()) + ':' + z(d.getMinutes()) + ':' + z(d.getSeconds());
  }
  // Admin mode for one entry. Since 2.24.1 the log also says how it was on: a one-change unlock has ended by the time
  // the change is logged, so it used to show No. Older entries only have yes or no.
  function alogAdmin(e) {
    if (!e.admin) return 'No';
    return e.unlock === 'once' ? 'Yes: the admin password was accepted for this one change'
      : e.unlock === 'system' ? 'Yes: the admin password was accepted for this one change, with the system drives'
      : e.unlock === 'timed' ? 'Yes: unlocked for 10 minutes with the admin password' : 'Yes';
  }
  // An update whose changelog the page can open (Pi-Manager, SD Imager): which one, and the version it went to.
  // Older entries don't say, so their line is read ("Updated Pi-Manager to 2.24.0").
  function alogUpd(e) {
    var NAMES = { self: 'Pi-Manager', sdimager: 'SD Imager', isoimager: 'ISOImager' }, u = e.upd, m;
    if (!e.ok) return null;
    if (u && NAMES[u.what] && /^\d{1,3}\.\d{1,3}\.\d{1,3}$/.test(u.version || '')) return { what: u.what, name: NAMES[u.what], version: u.version };
    if ((m = /^Updated Pi-Manager to (\d{1,3}\.\d{1,3}\.\d{1,3})$/.exec(e.what || ''))) return { what: 'self', name: 'Pi-Manager', version: m[1] };
    if ((m = /^Installed SD Imager (\d{1,3}\.\d{1,3}\.\d{1,3})$/.exec(e.what || ''))) return { what: 'sdimager', name: 'SD Imager', version: m[1] };
    if ((m = /^Installed ISOImager (\d{1,3}\.\d{1,3}\.\d{1,3})$/.exec(e.what || ''))) return { what: 'isoimager', name: 'ISOImager', version: m[1] };
    return null;
  }
  // The device type (since 2.24.1). Older entries only have "Safari on iPhone": what that text shows, and an iPad's
  // Safari called itself a Mac, so their Mac is "Mac or iPad".
  function alogKind(e) {
    if (e.kind) return e.kind;
    var o = (/ on (.+)$/.exec(e.dev || '') || [])[1];
    return { iPhone: 'iPhone', iPad: 'iPad', Android: 'Android phone or tablet', Windows: 'Windows PC', Mac: 'Mac or iPad',
      ChromeOS: 'Chromebook', Linux: 'Linux PC' }[o] || 'Unknown';
  }
  function alogBrowser(dev) {               // just the browser (older entries say "Safari on iPhone")
    var b = String(dev || '').replace(/ on .+$/, '');
    return !b || b === 'a browser' ? 'Unknown' : b;
  }
  async function alogLoad(page) {
    if (page) AL.page = page;
    if (AL.busy) return; AL.busy = true; $('alogRefresh').disabled = true;
    var d = await api('activity?page=' + AL.page + '&limit=' + AL.per);
    AL.busy = false; $('alogRefresh').disabled = false;
    if (d.status !== 200) { if (d.status !== 401) errorFlash(d); return; }
    if (d.page > d.pages && d.total) { alogLoad(d.pages); return; }      // the log got shorter (cleared, or trimmed)
    var list = $('alogList'); list.textContent = '';
    var ACT_NAMES = { 'Signed in': 'Successful sign-in' };   // older entries, logged before the wording changed
    d.items.forEach(function (e) {
      // a short row (when, what, where from); tap it for the details, each on its own line
      var me = e.who && e.who === d.me, what = ACT_NAMES[e.what] || e.what, key = e.t + '|' + e.what;
      var t = el('time', { cls: 'alog-t', text: fullTime(e.t) }); t.setAttribute('datetime', new Date(e.t * 1000).toISOString());
      var out = e.net === 'outside', breach = out && e.ok;   // from outside, and it worked: the LAN-only rule was got round
      var sum = el('summary', {}, [t,
        el('span', { cls: 'alog-what' }, [el('span', { cls: 'alog-txt', text: what }), e.admin ? el('span', { cls: 'chip', text: 'admin' }) : null,
          e.ok ? null : el('span', { cls: 'chip bad', text: 'failed' }), out ? el('span', { cls: 'chip bad', text: 'from outside' }) : null]),
        el('small', { cls: 'alog-who', text: [me ? 'This device' : '', e.host || e.ip].filter(Boolean).join(' \u00b7 ') })]);
      var kv = el('dl', { cls: 'alog-kv' });
      [['Host name', e.host || (out ? 'Not looked up (an outside address)' : 'Not known on your network')], ['IP address', e.ip || '\u2014'],
        ['Where from', out ? 'Outside your local network' : 'Local network'], ['Device type', alogKind(e)],
        ['Browser', alogBrowser(e.dev)],
        ['Admin mode', alogAdmin(e)], ['Result', e.ok ? 'Done' : 'Failed']].forEach(function (r) {
        kv.appendChild(el('dt', { text: r[0] })); kv.appendChild(el('dd', { text: r[1] }));
      });
      var u = alogUpd(e);
      if (u) {                                         // an update: what that version changed, from its changelog
        var notes = el('button', { type: 'button', cls: 'btn small', text: 'Changelog for ' + u.version });
        notes.title = 'What changed in ' + u.name + ' ' + u.version;
        notes.addEventListener('click', function () { verChanges(u.what, u.name, notes, u.version); });
        kv.appendChild(el('dt', { text: 'Changes' })); kv.appendChild(el('dd', {}, [notes]));
      }
      if (breach) kv.insertBefore(el('div', { cls: 'alog-warn', text: 'This came from outside your local network, and it worked. Pi-Manager only lets your local networks in, so something let it through: check your router\u2019s port forwarding and UPnP, the firewall and lighttpd\u2019s settings, and change both passwords.' }), kv.firstChild);
      var row = el('details', { cls: 'alog-row' + (e.ok ? '' : ' bad') + (breach ? ' breach' : '') }, [sum, kv]);
      if (AL.open[key]) row.open = true;
      row.addEventListener('toggle', function () { if (row.open) AL.open[key] = 1; else delete AL.open[key]; });
      list.appendChild(row);
    });
    $('alogEmpty').hidden = d.total > 0;
    $('alogSum').textContent = d.total ? d.total.toLocaleString() + (d.total === 1 ? ' entry' : ' entries') + ' \u00b7 ' + fmt(d.size) + ' on the Pi' : '';
    $('alogPager').hidden = d.pages <= 1;
    $('alogPage').textContent = 'Page ' + d.page + ' of ' + d.pages;
    AL.page = d.page; AL.pages = d.pages;
    $('alogFirst').disabled = $('alogPrev').disabled = d.page <= 1;
    $('alogNext').disabled = $('alogLast').disabled = d.page >= d.pages;
    $('alogClear').disabled = !d.total;
  }
  $('alogPer').addEventListener('change', function () {
    var first = (AL.page - 1) * AL.per;                // stay near the same entries
    AL.per = +$('alogPer').value; try { localStorage.setItem('pfm.alogPer', AL.per); } catch (e) { /* private mode */ }
    alogLoad(Math.floor(first / AL.per) + 1);
  });
  $('alogRefresh').addEventListener('click', function () { alogLoad(); });
  $('alogFirst').addEventListener('click', function () { alogLoad(1); });
  $('alogPrev').addEventListener('click', function () { alogLoad(Math.max(1, AL.page - 1)); });
  $('alogNext').addEventListener('click', function () { alogLoad(AL.page + 1); });
  $('alogLast').addEventListener('click', function () { alogLoad(AL.pages || 1); });
  $('alogClear').addEventListener('click', async function () {
    var a = await ask({ title: 'Clear the activity log?', input: false, ok: 'Clear log', danger: true,
      text: W('Every entry is deleted from the Pi, for everyone. This can\u2019t be undone.') + ' The log then starts again with a line saying you cleared it.' });
    if (a !== true) return;
    if (!(await needAdmin('Clearing the activity log'))) return;
    var d = await api('activity/clear', {});
    if (d.status !== 200) { if (d.status !== 401) errorFlash(d); return; }
    flash('ok', 'The activity log is cleared.');
    alogLoad(1);
  });

  function route() {
    if (!S.csrf) return;
    var raw = location.hash.replace(/^#/, ''), h;
    try { h = decodeURIComponent(raw); } catch (e) { h = raw; }
    // (uploads used to keep you in Files, where their rows were; their progress is in Notifications now, on every tab)
    if (h === '' || h === 'dash') { setView('dash'); return; }
    if (h === 'activity' || h === 'dash/activity') { setView('activity'); return; }
    if (h === 'procs' || h === 'svcs') { setPv(h); setView('procs'); return; }
    if (h === 'term') { setView('term'); return; }
    if (h === 'net' || h === 'net/connections' || h === 'net/ports' || h === 'net/firewall' || h === 'net/rules') { netSub({ net: 'fw', 'net/connections': 'ov', 'net/ports': 'ports', 'net/firewall': 'fw', 'net/rules': 'rules' }[h]); setView('net'); return; }
    if (h === 'imgw') { location.replace('#ventoy'); return; }        // Image Writer's old address (before 2.22.9)
    if (h === 'storage' || h === 'parts' || h === 'ventoy') { setView(h); return; }
    if (/^sdimg(\/(backup|restore|shrink|verify))?$/.test(h)) { sdSub(h.split('/')[1] || 'backup'); setView('sdimg'); return; }
    if (/^isoimager(\/(write|verify|create|backup))?$/.test(h)) { isoSub(h.split('/')[1] || 'write'); setView('isoimager'); return; }
    if (h.indexOf('edit/') === 0) openEditor(h.slice(5));
    else list(h.replace(/^\/+/, '').replace(/\/+$/, ''));
  }
  // Settings you change and then Save (the firewall's): leaving with changes not saved asks first, whether you go to
  // another tab or sub tab, sign out, reload or close the page. Each place registers {name, count, save, discard, keeps(hash)}.
  var UNSAVED = [], lastHash = location.hash;
  function unsavedHere(toHash) {
    return UNSAVED.filter(function (u) { return u.count() > 0 && !(toHash !== undefined && u.keeps(toHash)); })[0];
  }
  async function leaveOk(toHash) {               // true: go ahead (saved or discarded); false: stay
    var u = unsavedHere(toHash); if (!u) return true;
    var n = u.count(); navOpen(false);             // the phone menu would sit on top of the question
    var a = await ask({ title: 'Save your changes?', input: false, ok: 'Save', alt: 'Don\u2019t save', cancel: 'Stay here',
      text: 'You changed ' + n + ' ' + u.name + (n === 1 ? ' setting' : ' settings') + ' and haven\u2019t saved ' + (n === 1 ? 'it' : 'them') + ' yet.' });
    if (a === 'alt') { u.discard(); return leaveOk(toHash); }
    if (a === true) return (await u.save()) ? leaveOk(toHash) : false;
    return false;
  }
  var leaving = false;
  window.addEventListener('hashchange', async function () {
    var to = location.hash;
    if (leaving) return;
    if (S.csrf && unsavedHere(to)) {
      history.replaceState(null, '', lastHash || '#');           // stay put while asking (no hashchange)
      leaving = true;
      var go = await leaveOk(to);
      leaving = false;
      if (!go) return;
      history.replaceState(null, '', to);
    }
    lastHash = to;
    if (S.pending) { flash('ok', S.pending); S.pending = null; }
    route();
  });
  window.addEventListener('beforeunload', function (e) { if (S.csrf && unsavedHere()) { e.preventDefault(); e.returnValue = ''; } });
  function go(path) { var h = hashOf(path); if (location.hash === h) { if (S.pending) { flash('ok', S.pending); S.pending = null; } route(); } else location.hash = h; }
  $('tabFiles').addEventListener('click', function (e) { e.preventDefault(); go(S.path === null ? S.home : S.path); });
  $('homeBtn').addEventListener('click', function () { go(S.home); });

  // ---------------------------------------------------------------- side menu
  function navOpen(on) {
    document.body.classList.toggle('nav-open', on); $('navShade').hidden = !on; $('navBtn').setAttribute('aria-expanded', String(on));
  }
  $('navBtn').addEventListener('click', function () { navOpen(!document.body.classList.contains('nav-open')); });
  $('navShade').addEventListener('click', function () { navOpen(false); });
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && document.body.classList.contains('nav-open')) navOpen(false); });
  function navFold(on) {
    document.body.classList.toggle('nav-folded', on);
    try { localStorage.setItem('pfm.navfold2', on ? '1' : '0'); } catch (e) { /* private mode */ }
    $('navFold').setAttribute('aria-label', on ? 'Unfold the menu' : 'Fold the menu'); $('navFold').title = on ? 'Unfold the menu' : 'Fold the menu';
    setTimeout(function () { if (typeof termFit === 'function') termFit(); }, 50);
  }
  $('navFold').addEventListener('click', function () { navFold(!document.body.classList.contains('nav-folded')); });
  var navPref = null; try { navPref = localStorage.getItem('pfm.navfold2'); } catch (e) { /* private mode */ }
  navFold(navPref !== '0');                                 // starts folded (icons only) until you unfold it, then remembered

  // ---------------------------------------------------------------- network: what can reach the Pi, and locking it down
  var NT = { data: null, prev: null, timer: null, upnp: null, upnpBusy: false, upnpAt: 0, upnpAuto: false, busy: false, open: {} };
  var REACH = { local: ['good', 'Only this Pi'], 'lan-fw': ['good', 'Your network (firewall)'], lan: ['idle', 'Your network'],
    'fw-rules': ['idle', 'Firewall rules decide'], 'fw-local': ['good', 'Only this Pi (firewall)'], 'fw-ips': ['good', 'Only certain addresses (firewall)'], any: ['warning', 'Every network the Pi is on'], internet: ['critical', 'The internet'] };
  var NKIND = { wifi: 'Wi-Fi', ethernet: 'Ethernet', vpn: 'VPN', container: 'Containers', other: 'Network' };
  var NTAG = { lan: 'Network', public6: 'Public IPv6', internet: 'Public', link: 'Link-local', cgnat: 'Shared (CGNAT)', local: 'This Pi' };
  function netSub(v) {           // Network's tabs: Firewall (first, #net), Connections (ov), Open Ports, Rules
    NT.sub = v;
    [['ov', 'netOvView'], ['ports', 'netPortsView'], ['fw', 'netFwView'], ['rules', 'netRuleView']].forEach(function (x) { $(x[1]).hidden = v !== x[0]; });
    [['ov', 'netTabConn'], ['ports', 'netTabPorts'], ['fw', 'netTabFw'], ['rules', 'netTabRules']].forEach(function (x) { $(x[1]).classList.toggle('active', v === x[0]); });
    netUpnpAuto();
  }
  // The router (UPnP) check runs by itself once each time you open Network with the Firewall tab showing (since
  // 2.22.8), when upnpc is installed. Not again while you stay on the page, nor if it ran in the last 2 minutes.
  function netUpnpAuto() {
    var d = NT.data;
    if (NT.upnpAuto || NT.sub !== 'fw' || S.view !== 'net' || !d || !d.upnpc || NT.upnpBusy) return;
    NT.upnpAuto = true;
    if (NT.upnp && Date.now() - NT.upnpAt < 120000) return;
    netUpnp();
  }
  function netShow() {
    netLoad();
    if (!NT.timer) NT.timer = setInterval(function () {
      if (document.hidden || !S.csrf || S.view !== 'net' || menuFrom || tipOpen || !$('modal').hidden) return;
      netLoad();
    }, 5000);
  }
  function netHide() { if (NT.timer) { clearInterval(NT.timer); NT.timer = null; } NT.upnpAuto = false; }
  async function netLoad(fresh) {
    var d = await api('net' + (fresh ? '?fresh=1' : ''));
    if (S.view !== 'net' && !fresh) return;
    if (d.status !== 200) { if (d.status !== 401) $('netSum').textContent = d.error || 'Couldn\u2019t read the network.'; return; }
    if (NT.data) {                                               // traffic per second since the last look
      var dt = d.time - NT.data.time;
      d.ifaces.forEach(function (i) {
        var o = NT.data.ifaces.filter(function (x) { return x.name === i.name; })[0];
        if (o && dt > 0 && i.rx >= o.rx && i.tx >= o.tx) { i.rxRate = (i.rx - o.rx) / dt; i.txRate = (i.tx - o.tx) / dt; }
      });
    }
    NT.data = d; netRender(); netUpnpAuto();
  }
  function netFixBox(f, small, plain) {      // plain: offered, not recommended (no blue button)
    var box = el('div', { cls: 'nfix' });
    var b = el('button', { type: 'button', cls: 'btn small ' + (f.danger || plain ? '' : 'primary'), text: f.title });
    b.addEventListener('click', function () { netFix(f); });
    var pre = el('pre', { text: f.cmds.join('\n') }); pre.hidden = !NT.open[f.id];
    var t = el('button', { type: 'button', cls: 'linkbtn', text: NT.open[f.id] ? 'Hide the command' : 'Show the command' });
    t.setAttribute('aria-expanded', String(!!NT.open[f.id]));
    t.addEventListener('click', function () {
      NT.open[f.id] = !NT.open[f.id]; pre.hidden = !NT.open[f.id];
      t.textContent = NT.open[f.id] ? 'Hide the command' : 'Show the command'; t.setAttribute('aria-expanded', String(!!NT.open[f.id]));
    });
    box.appendChild(b); box.appendChild(t);
    if (!small && f.text) box.insertBefore(infoBtn(f.text, f.title), t);
    box.appendChild(pre);
    return box;
  }
  function netAlert(level, title, text, fixes) {
    var fx = (fixes || []).map(function (id) { return NT.data.fixes[id]; }).filter(Boolean);
    return el('div', { cls: 'nalert ' + level }, [el('h4', {}, [el('i'), title]), text ? el('p', { text: text }) : null,
      fx.length ? el('div', { cls: 'nfixes' }, fx.map(function (f) { return netFixBox(f, true); })) : null]);
  }
  function netRender() {
    var d = NT.data; if (!d) return;
    var bad = d.alerts.filter(function (a) { return a.level === 'bad' || a.level === 'warn'; }).length;
    $('netSum').textContent = (bad ? bad + (bad === 1 ? ' thing' : ' things') + ' to look at' :
      d.fw && d.fw.lanOnly ? 'Only your network can reach the Pi' : 'Nothing open beyond your network') +
      ' \u00b7 ' + d.listen.length + ' open ports \u00b7 ' + d.conns.filter(function (c) { return c.where !== 'local'; }).length + ' connections';
    // what to look at
    var al = $('netAlerts'); al.textContent = '';
    d.alerts.forEach(function (a) { al.appendChild(netAlert(a.level, a.title, a.text, a.fixes)); });
    if (!bad && d.fw && d.fw.lanOnly) al.insertBefore(netAlert('good', 'Locked down', 'The firewall is on and only lets private networks in. ' +
      'Nothing on the Pi can be reached from the internet unless you add a rule for it.'), al.firstChild);
    else if (!bad) al.insertBefore(netAlert('good', 'Nothing public', 'What\u2019s open on the Pi is open to your network, which is what it\u2019s for. ' +
      'No public address, no connections from the internet' + (NT.upnpBusy ? ' (checking your router for UPnP ports below\u2026)' : NT.upnp && !NT.upnp.error ? '' : ' (to be sure, check your router for UPnP ports under Router (UPnP) below)') + '.'), al.firstChild);
    netFwRender(); netListenRender(); netConnRender(); netIfRender(); netUpnpRender();
  }
  function netFwRender() {
    var d = NT.data, fw = d.fw, box = $('netFw'); box.textContent = '';
    function line(cls, txt) { box.appendChild(el('div', { cls: 'net-fwline' }, [el('span', { cls: 'chip ' + cls[0] }, [el('i'), cls[1]]), txt ? el('span', { cls: 'muted', text: txt }) : null])); }
    if (!fw) {
      line(['idle', 'Unknown'], d.helper ? 'The admin helper couldn\u2019t read it just now.' :
        'Checking the firewall needs the admin helper, which is turned off. Re-run setup to turn it on.');
      return;
    }
    if (!fw.ufw) line(['idle', 'Not installed'], '');
    else if (fw.active && fw.lanOnly) line(['good', 'On'], 'Only your network can reach the Pi' + (fw.anywhere.length ? ', apart from the rules below that let anyone in.' : '.'));
    else if (fw.active) line(['warning', 'On, not limited to your network'], 'Incoming: ' + (fw.incoming || '?') + '. Your own rules decide what gets in.');
    else line(['idle', 'Off'], 'ufw is installed but switched off.');
    if (fw.error) box.appendChild(el('p', { cls: 'muted', text: 'ufw said: ' + fw.error }));
    box.appendChild(el('p', { cls: 'muted', text: 'Your network: ' + (d.lans.join(', ') || 'none found') + (d.vpns.length ? ' \u00b7 VPN: ' + d.vpns.join(', ') : '') }));
    var ids = ['ufw-install', 'fw-lan'].concat(Object.keys(d.fixes).filter(function (k) { return k.indexOf('rule-del:') === 0; }), ['fw-off']);
    var fx = ids.map(function (k) { return d.fixes[k]; }).filter(Boolean);
    if (fx.length) box.appendChild(el('div', { cls: 'nfixes' }, fx.map(function (f) { return netFixBox(f); })));
    netRulesRender();
  }
  var NWHO = { default: 'Main setting', local: 'Only this Pi', private: 'Private networks', anyone: 'Anyone', ips: 'Only certain addresses\u2026' };
  // Changes to who can reach a port and to the defaults wait here until you press Save (then one window shows
  // every command). The 5-second refresh redraws from the Pi's state with these on top, so nothing is lost.
  NT.pend = {};
  function netPendCount() { return Object.keys(NT.pend).length; }
  function netPendPaint() {
    var n = netPendCount();
    $('netSaveTxt').textContent = n ? n + (n === 1 ? ' change' : ' changes') + ' not saved yet' : 'No changes';
    $('netSave').disabled = !n; $('netDiscard').disabled = !n;
    $('netSaveBar').classList.toggle('dirty', !!n);
  }
  // Who can reach one port: a button on the row opens a card (like Compress) with every choice explained and
  // the whole address list in a box you can read and edit, however long it is.
  var NWHO_HINT = { default: 'Follows Defaults at the top of this page.', local: 'Only programs on the Pi itself. Every other device is blocked.',
    anyone: 'Any device that can reach the Pi, including the internet if your router forwards this port.', ips: 'Only the addresses and networks you list. Every other device is blocked.' };
  function netPrivList() { return ((NT.data || {}).netPriv || ['10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '100.64.0.0/10', 'fc00::/7', 'fe80::/10']); }
  function netWhoText(who, ips, main) {
    return who === 'default' ? 'Main setting (' + main + ')' : who === 'ips' ? 'Only ' + (ips.length === 1 ? ips[0] : ips.length + ' addresses or networks') : NWHO[who];
  }
  function netPortRow(r, main) {
    var key = 'port:' + r.port + '/' + r.proto, pend = NT.pend[key], cur = pend ? pend.who : r.fwMode;
    var ipsNow = pend && pend.who === 'ips' ? pend.ips : r.fwIps || [];
    var btn = el('button', { type: 'button', cls: 'pick field-pick' }, [el('span', { cls: 'pick-l', text: netWhoText(cur, ipsNow, main) }), el('span', { cls: 'caret' })]);
    btn.setAttribute('aria-label', 'Who can reach port ' + r.port + '/' + r.proto + ': ' + netWhoText(cur, ipsNow, main));
    btn.setAttribute('aria-haspopup', 'dialog');
    var td = el('td', { cls: pend ? 'nchanged' : '' }, [btn]);
    if (cur === 'ips' && ipsNow.length > 1) td.appendChild(el('div', { cls: 'nips', text: ipsNow.join(', ') }));   // the whole list, wrapped
    btn.addEventListener('click', async function () {
      var res = await whoOpen(r, main, cur, ipsNow);
      if (!res) return;
      var who = res.who, ips = who === 'ips' ? res.ips : null;
      var same = who === r.fwMode && (who !== 'ips' || ips.join(',') === (r.fwIps || []).join(','));
      if (same) delete NT.pend[key];
      else NT.pend[key] = { kind: 'port', port: r.port, proto: r.proto, who: who, ips: ips, name: (r.owner || {}).name || '' };
      netRulesRender(true);
    });
    return { td: td };
  }
  var whoDone = null;
  function whoOpen(r, main, cur, ips) {
    return new Promise(function (resolve) {
      if (whoDone) whoDone(null);
      var who = cur, priv = netPrivList();
      $('whoTitle').textContent = 'Who can reach ' + r.port + '/' + r.proto + '?';
      var o = r.owner || {};
      $('whoWhat').textContent = (o.name ? o.name + (o.unit ? ' (' + o.unit + ')' : '') + ' listens on this port. ' : '') + 'Changes wait for Save at the bottom of the page.';
      $('whoErr').textContent = '';
      $('whoIps').value = ips.join('\n');
      var box = $('whoOpts'); box.textContent = '';
      var radios = {};
      Object.keys(NWHO).forEach(function (k) {
        var inp = el('input', { type: 'radio', name: 'who', value: k }); inp.checked = k === who; radios[k] = inp;
        var t = k === 'default' ? 'Main setting (' + main + ')' : k === 'ips' ? 'Only certain addresses' : NWHO[k];
        var hint = k === 'private' ? 'Devices on your own networks and VPNs: ' + priv.join(', ') + '.' : NWHO_HINT[k];
        var lab = el('label', { cls: 'who-opt' }, [inp, el('b', { text: t }), infoBtn(hint, t)]);   // (i) at the row's right end
        inp.addEventListener('change', function () { who = k; paint(); if (k === 'ips') $('whoIps').focus(); });
        box.appendChild(lab);
      });
      function list() { return $('whoIps').value.split(/[\s,]+/).filter(Boolean); }
      function paint() {
        Array.prototype.forEach.call(box.children, function (l) { l.classList.toggle('on', l.firstChild.checked); });
        $('whoIpsSet').hidden = who !== 'ips';
        var l = list(), inPriv = l.length && l.every(function (x) { return priv.indexOf(x) >= 0; });
        if (l.length || who !== 'ips') $('whoErr').textContent = '';
        $('whoIpsHint').textContent = !l.length ? 'One per line (or separated by spaces or commas), for example 192.168.1.40 or 192.168.0.0/24.'
          : l.length + (l.length === 1 ? ' address or network' : ' addresses or networks') + '.' +
            (inPriv ? (l.length === priv.length ? ' This is the same as Private networks.' : ' All of them are part of Private networks, which also covers ' + priv.filter(function (x) { return l.indexOf(x) < 0; }).join(', ') + '.') : '');
      }
      $('whoIps').oninput = paint;
      paint();
      $('who').hidden = false;
      setTimeout(function () { var c = box.querySelector('input:checked') || box.querySelector('input'); if (c) c.focus(); }, 30);
      whoDone = function (v) { whoDone = null; $('who').hidden = true; resolve(v); };
      $('whoForm').onsubmit = function (e) {
        e.preventDefault();
        if (who === 'ips') {
          var l = list();
          if (!l.length) { $('whoErr').textContent = ''; $('whoErr').appendChild(el('div', { cls: 'flash error', role: 'alert', text: 'Type at least one address or network, or choose another option.' })); $('whoIps').focus(); return; }
          whoDone({ who: who, ips: l });
        } else whoDone({ who: who });
      };
    });
  }
  $('whoCancel').addEventListener('click', function () { if (whoDone) whoDone(null); });
  $('who').addEventListener('click', function (e) { if (e.target === $('who') && whoDone) whoDone(null); });
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && whoDone && $('modal').hidden) whoDone(null); });
  function netRulesRender(force) {
    var d = NT.data, fw = d.fw, on = !!(fw && fw.ufw);
    $('netRulesWrap').hidden = !on; $('netRuleWrap').hidden = !on; $('netRuleNoUfw').hidden = on || !fw;
    if (!on) { NT.pend = {}; netPendPaint(); return; }
    if (NT.drag) return;                                                            // never redraw under a rule being dragged
    if (!force && (menuFrom || !$('modal').hidden || !$('who').hidden)) return;     // don't redraw under a menu or a question
    var main = fw.active ? (fw.lanOnly ? 'private networks' : 'your rules') : 'firewall off, anyone on your network';
    $('netRulesOff').hidden = !!fw.active; $('netRuleOff').hidden = !!fw.active;
    // who can reach what's running
    var tb = $('netPorts'); tb.textContent = '';
    var rows = d.listen.filter(function (r) { return r.open !== 'local' || r.fwMode !== 'default'; });
    var seen = {};
    if (!rows.length) tb.appendChild(el('tr', {}, [el('td', { colSpan: 3, cls: 'empty', text: 'Nothing is open beyond this Pi.' })]));
    rows.forEach(function (r) {
      seen['port:' + r.port + '/' + r.proto] = 1;
      var x = netPortRow(r, main);
      tb.appendChild(el('tr', {}, [el('td', { cls: 'nport' }, [r.port + '/' + r.proto, el('span', { cls: 'nsub', text: r.v4 && r.v6 ? 'IPv4 + IPv6' : r.v6 ? 'IPv6' : 'IPv4' })]),
        el('td', {}, netWho(r.owner)), x.td]));
    });
    Object.keys(NT.pend).forEach(function (k) { if (k.indexOf('port:') === 0 && !seen[k]) delete NT.pend[k]; });   // that port closed meanwhile
    // defaults
    [['incoming', 'netDefIn'], ['outgoing', 'netDefOut']].forEach(function (x) {
      var p = NT.pend['policy:' + x[0]];
      $(x[1]).value = p ? p.policy : fw[x[0]] || '';
      $(x[1]).closest('.field').classList.toggle('nchanged', !!p);
    });
    // the rule list
    var ul = $('netRuleList'); ul.textContent = '';
    netRlFix();
    var movedL = netRlMoved();
    if (!fw.added.length && !NT.rl) ul.appendChild(el('li', { cls: 'muted', text: 'No rules yet.' }));
    (NT.rl || fw.added.map(function (l) { return { rule: l }; })).forEach(function (it, i) {
      var gone = !!it.gone, isNew = !it.rule;
      var rm = el('button', { type: 'button', cls: 'linkbtn' + (gone ? '' : ' danger'), text: gone ? 'Undo' : 'Remove' });
      rm.addEventListener('click', function () { netRlRemove(it); });
      var grip = el('span', { cls: 'rgrip', title: 'Press and hold, then drag to move' }); grip.setAttribute('aria-hidden', 'true');
      var moved = it.rule && !gone && movedL.indexOf(it.rule) >= 0;
      var tag = gone ? el('span', { cls: 'rtag', text: 'remove' }) : isNew ? el('span', { cls: 'rtag', text: 'new' }) : moved ? el('span', { cls: 'rtag', text: 'moved' }) : null;
      var li = el('li', { cls: 'rrow' + (gone ? ' gone' : isNew ? ' new' : moved ? ' moved' : '') }, [grip, el('code', { text: isNew ? it.show : it.rule.replace(/^ufw /, '') }), tag, rm]);
      li.item = it; li.rule = it.rule || it.show; ul.appendChild(li);
    });
    ul.classList.toggle('can-drag', (NT.rl ? NT.rl.length : fw.added.length) > 1);
    netOrderPaint();
    netSvcFill();
    if (!$('narPre').textContent) netAddPreview();
    netPendPaint();
  }
  // Rules: press and hold one (mouse or finger), then drag it up or down. That only rearranges the list here: Save shows
  // the ufw commands that make it so (take each moved rule out, put it back in its place), Discard puts it back.
  // Every change on the Rules tab (move, remove, add) only changes the list here until Save. NT.rl is that list:
  // {rule} for a rule the Pi has, {rule, gone} for one to remove, {add, show} for a new one. null when nothing changed.
  NT.rl = null;
  function netRlBase() { return NT.data.fw.added.slice(); }
  function netRlKeep() { return (NT.rl || []).filter(function (x) { return x.rule && !x.gone; }).map(function (x) { return x.rule; }); }
  function netRlStart() { if (!NT.rl) NT.rl = netRlBase().map(function (l) { return { rule: l }; }); return NT.rl; }
  function netRlMoved() {                 // the rules Save takes out and puts back (worked out the same way as on the Pi)
    if (!NT.rl) return [];
    var cur = netRlBase().filter(function (l) { return NT.rl.some(function (x) { return x.rule === l && !x.gone; }); }), out = [];
    netRlKeep().forEach(function (l, i) {
      if (cur[i] === l) return;
      out.push(l); cur.splice(cur.indexOf(l), 1); cur.splice(i, 0, l);
    });
    return out;
  }
  function netRlCount() {
    if (!NT.rl) return 0;
    return NT.rl.filter(function (x) { return x.gone || !x.rule; }).length + netRlMoved().length;
  }
  function netRlFix() {                    // after a refresh: drop rules that went away, show new ones where the Pi has them
    if (!NT.rl) return;
    var base = netRlBase();
    NT.rl = NT.rl.filter(function (x) { return !x.rule || base.indexOf(x.rule) >= 0; });
    base.forEach(function (l, i) { if (!NT.rl.some(function (x) { return x.rule === l; })) NT.rl.splice(Math.min(i, NT.rl.length), 0, { rule: l }); });
    if (!netRlCount()) NT.rl = null;
  }
  function netRlRemove(it) {
    var rl = netRlStart();
    if (!it.rule) rl.splice(rl.indexOf(it), 1); else it.gone = !it.gone;
    if (!netRlCount()) NT.rl = null;
    netRulesRender(true);
  }
  function netOrderPaint() {
    var n = netRlCount();
    $('netOrderBar').hidden = !n; $('netOrderBar').classList.toggle('dirty', !!n);
    $('netOrderTxt').textContent = n + (n === 1 ? ' change' : ' changes') + ' not saved yet';
    return n;
  }
  async function netOrderSave() {
    if (!NT.rl) return true;
    var ok = await netRule({ kind: 'rules', gone: NT.rl.filter(function (x) { return x.gone; }).map(function (x) { return x.rule; }),
      final: NT.rl.filter(function (x) { return !x.gone; }).map(function (x) { return x.rule ? { rule: x.rule } : { add: x.add }; }) });
    if (ok) { NT.rl = null; netRulesRender(true); }
    return ok;
  }
  async function netRlQueue(sp) {          // a rule made somewhere else (Connections): it joins the Rules list, and Save there applies it
    var p = await api('net/rule/preview', { spec: sp });
    if (p.status !== 200) { if (p.status !== 401) errorFlash(p); return; }
    var rl = netRlStart(), it = { add: sp, show: p.title };
    if (sp.action === 'deny' || sp.action === 'reject') rl.unshift(it); else rl.push(it);
    location.hash = '#net/rules'; netRulesRender(true);
  }
  function netOrderDiscard() { NT.rl = null; if (NT.data) netRulesRender(true); }
  $('netOrderSave').addEventListener('click', netOrderSave);
  $('netOrderDiscard').addEventListener('click', netOrderDiscard);
  UNSAVED.push({ name: 'rule', count: function () { return NT.data ? netRlCount() : 0; }, save: netOrderSave, discard: netOrderDiscard,
    keeps: function (h) { return h.indexOf('#net') === 0; } });
  (function () {
    var ul = $('netRuleList'), hold = null, start = null, D = null;
    function rows() { return Array.prototype.filter.call(ul.children, function (x) { return x.rule; }); }
    function cancelHold() { clearTimeout(hold); hold = null; start = null; if (!D) NT.drag = false; }
    ul.addEventListener('pointerdown', function (e) {
      var li = e.target.closest && e.target.closest('li.rrow');
      if (!li || li.classList.contains('gone') || e.target.closest('button') || (e.pointerType === 'mouse' && e.button !== 0) || rows().length < 2 || NT.drag) return;
      start = { x: e.clientX, y: e.clientY, li: li, id: e.pointerId };
      NT.drag = true;                                          // no 5-second redraw under a finger that's holding a row
      if (e.pointerType === 'mouse') e.preventDefault();       // no text selection while holding
      hold = setTimeout(function () { hold = null; if (start) begin(li, start); }, e.pointerType === 'mouse' ? 250 : 350);
    });
    function begin(li, p) {
      var r = li.getBoundingClientRect();
      netRlStart();
      D = { li: li, dy: p.y - r.top, y0: r.top, order: rows().map(function (x) { return x.rule; }) };
      NT.drag = true;
      li.classList.add('dragging'); ul.classList.add('dragging');
      if (navigator.vibrate) try { navigator.vibrate(15); } catch (err) { /* not allowed: fine */ }
      move(p.y);
    }
    function move(y) {
      var li = D.li, list = rows(), i = list.indexOf(li);
      // swap with the neighbour once the dragged row passes its middle
      var prev = list[i - 1], next = list[i + 1];
      if (prev && y < prev.getBoundingClientRect().top + prev.offsetHeight / 2) ul.insertBefore(li, prev);
      else if (next && y > next.getBoundingClientRect().top + next.offsetHeight / 2) ul.insertBefore(li, next.nextSibling);
      var top = li.getBoundingClientRect().top - (parseFloat(li.style.transform.replace(/[^-\d.]/g, '')) || 0);
      li.style.transform = 'translateY(' + Math.round(y - D.dy - top) + 'px)';
      if (y < 70) window.scrollBy(0, -12); else if (y > innerHeight - 90) window.scrollBy(0, 12);   // near an edge: scroll
    }
    document.addEventListener('pointermove', function (e) {
      if (start && hold && !D && (Math.abs(e.clientX - start.x) > 8 || Math.abs(e.clientY - start.y) > 8)) cancelHold();   // that was a scroll
      if (D) { e.preventDefault(); move(e.clientY); }
    }, { passive: false });
    ul.addEventListener('touchmove', function (e) { if (D) e.preventDefault(); }, { passive: false });   // the page doesn't scroll under a drag
    ul.addEventListener('contextmenu', function (e) { if (hold || D) e.preventDefault(); });
    async function end(cancel) {
      if (hold) cancelHold();
      if (!D) return;
      var li = D.li, was = D.order; D = null; start = null;
      li.classList.remove('dragging'); ul.classList.remove('dragging'); li.style.transform = '';
      var now = rows().map(function (x) { return x.rule; });
      NT.drag = false;
      if (cancel) { netRulesRender(true); return; }
      if (now.join('\n') === was.join('\n')) return;
      var map = rows().map(function (x) { return x.item; });
      NT.rl = map; if (!netRlCount()) NT.rl = null; netRulesRender(true);       // only rearranged here; Save applies it
    }
    document.addEventListener('pointerup', function () { end(false); });
    document.addEventListener('pointercancel', function () { end(true); });
    document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && D) end(true); });
  })();
  ['netDefIn', 'netDefOut'].forEach(function (id) {
    pickSelect($(id), { cls: 'pick field-pick' });
    $(id).addEventListener('change', function () {
      var dir = id === 'netDefIn' ? 'incoming' : 'outgoing', v = $(id).value;
      if (NT.data && NT.data.fw && NT.data.fw[dir] === v) delete NT.pend['policy:' + dir];
      else NT.pend['policy:' + dir] = { kind: 'policy', dir: dir, policy: v };
      netRulesRender(true);
    });
  });
  async function netSave() {
    var specs = Object.keys(NT.pend).sort().map(function (k) { return NT.pend[k]; });   // policies first, then ports
    if (!specs.length) return true;
    var ok = await netRule(specs.length === 1 ? specs[0] : { kind: 'batch', specs: specs });
    if (ok) { NT.pend = {}; netRulesRender(true); }
    return ok;
  }
  function netDiscard() { NT.pend = {}; if (NT.data) netRulesRender(true); }
  $('netSave').addEventListener('click', netSave);
  $('netDiscard').addEventListener('click', netDiscard);
  UNSAVED.push({ name: 'firewall', count: netPendCount, save: netSave, discard: netDiscard,
    keeps: function (h) { return h === '#net' || h === '#net/firewall'; } });
  // Service: what's running on the Pi (from Open Ports) and a few common ones; picking one fills port, protocol and note
  var NSVC_COMMON = [['SSH', 22, 'tcp'], ['DNS', 53, 'any'], ['HTTP (web)', 80, 'tcp'], ['NTP (time)', 123, 'udp'], ['HTTPS (web)', 443, 'tcp'],
    ['Samba (Windows shares)', 445, 'tcp'], ['MQTT', 1883, 'tcp'], ['VNC', 5900, 'tcp'], ['WireGuard', 51820, 'udp']];
  var narSvcSig = '';
  function netSvcFill() {
    var sel = $('narSvc'), d = NT.data, mine = {}, run = [];
    (d.listen || []).forEach(function (r) {
      var k = r.port + '/' + r.proto; if (mine[k]) return; mine[k] = 1;
      var o = r.owner || {}, nm = (o.unit ? o.unit.replace(/\.service$/, '') : o.name) || 'unknown program';
      run.push([nm + ' — ' + k, r.port, r.proto, nm]);
    });
    run.sort(function (a, b) { return a[1] - b[1] || a[2].localeCompare(b[2]); });
    var sig = JSON.stringify(run); if (sig === narSvcSig) return; narSvcSig = sig;
    var keep = sel.value; sel.textContent = '';
    sel.appendChild(el('option', { value: '', text: 'Custom (type the port below)' }));
    function group(label, list) {
      if (!list.length) return;
      var g = el('optgroup', { label: label });
      list.forEach(function (x) { g.appendChild(el('option', { value: x[1] + '/' + x[2] + '/' + x[3], text: x[0] })); });
      sel.appendChild(g);
    }
    group('Running on this Pi', run);
    group('Common services', NSVC_COMMON.map(function (x) { return [x[0] + ' — ' + x[1] + (x[2] === 'any' ? ' (TCP + UDP)' : '/' + x[2]), x[1], x[2], x[0].replace(/ \(.*\)$/, '')]; }));
    sel.value = keep; if (sel.value !== keep) sel.value = '';
  }
  pickSelect($('narSvc'), { cls: 'pick field-pick' });
  $('narSvc').addEventListener('change', function () {
    var v = $('narSvc').value; if (!v) { netAddPreview(); return; }
    var p = v.split('/');
    $('narPort').value = p[0]; $('narProto').value = p[1];
    if (!$('narNote').value.trim() || $('narNote').dataset.auto === '1') { $('narNote').value = p.slice(2).join('/').replace(/[^A-Za-z0-9 ._:()+-]/g, '').slice(0, 60); $('narNote').dataset.auto = '1'; }
    netAddPreview();
  });
  $('narNote').addEventListener('input', function () { $('narNote').dataset.auto = ''; });
  $('narPort').addEventListener('input', function () { if ($('narSvc').value && $('narSvc').value.split('/')[0] !== $('narPort').value.trim()) $('narSvc').value = ''; });
  ['narDir', 'narAct', 'narProto', 'narPeer'].forEach(function (id) { pickSelect($(id), { cls: 'pick field-pick' }); });
  function netAddSpec() {
    var peer = $('narPeer').value;
    return { kind: 'add', dir: $('narDir').value, action: $('narAct').value, proto: $('narProto').value, port: $('narPort').value.trim(),
      peer: peer === 'addr' ? $('narAddr').value.trim() : peer, comment: $('narNote').value.trim() };
  }
  var narT = 0;
  function netAddPreview() {
    $('narAddr').parentNode.hidden = $('narPeer').value !== 'addr';
    $('narPeerLbl').textContent = $('narDir').value === 'in' ? 'From' : $('narDir').value === 'out' ? 'To' : 'Other side';
    clearTimeout(narT);
    narT = setTimeout(async function () {
      var sp = netAddSpec();
      if (sp.peer === '') { $('narPre').textContent = 'Enter an address or network.'; $('narPre').classList.remove('bad'); $('narGo').disabled = true; return; }
      var p = await api('net/rule/preview', { spec: sp }, { quiet: true });
      NT.addTitle = p.status === 200 ? p.title : '';
      $('narPre').textContent = p.status === 200 ? p.cmds.join('\n') : (p.error || 'That rule can\u2019t be made.');
      $('narPre').classList.toggle('bad', p.status !== 200); $('narGo').disabled = p.status !== 200;
    }, 350);
  }
  ['narDir', 'narAct', 'narProto', 'narPeer'].forEach(function (id) { $(id).addEventListener('change', netAddPreview); });
  ['narPort', 'narAddr', 'narNote'].forEach(function (id) { $(id).addEventListener('input', netAddPreview); });
  $('narForm').addEventListener('submit', async function (e) {
    e.preventDefault();
    // goes into the list (blocks at the top, the rest at the bottom); nothing runs until Save
    var sp = netAddSpec(), p = await api('net/rule/preview', { spec: sp }, { quiet: true });
    if (p.status !== 200) { $('narPre').textContent = p.error || 'That rule can\u2019t be made.'; $('narPre').classList.add('bad'); return; }
    var rl = netRlStart(), it = { add: sp, show: p.title };
    if (sp.action === 'deny' || sp.action === 'reject') rl.unshift(it); else rl.push(it);
    $('narPort').value = ''; $('narAddr').value = ''; $('narNote').value = ''; $('narSvc').value = ''; netAddPreview();
    netRulesRender(true);
  });
  function netWho(o) {
    if (!o) return [el('span', { text: NT.data.full ? 'Unknown' : 'Hidden' }), el('span', { cls: 'nsub', text: NT.data.full ? 'not a program on the Pi' : 'another user\u2019s program (the admin helper can see it)' })];
    return [el('span', { text: o.name }), o.unit ? el('span', { cls: 'nsub', text: 'Service ' + o.unit.replace(/\.service$/, '') }) : null,
      el('span', { cls: 'nsub', text: 'User ' + o.user + ', PID ' + o.pid })];
  }
  function netListenRender() {
    var d = NT.data, tb = $('netListen'); tb.textContent = '';
    var tcp = d.listen.filter(function (r) { return r.proto === 'tcp'; }).length;
    $('netListenSum').textContent = tcp + ' TCP \u00b7 ' + (d.listen.length - tcp) + ' UDP';
    if (!d.listen.length) tb.appendChild(el('tr', {}, [el('td', { colSpan: 4, cls: 'empty', text: 'Nothing is listening.' })]));
    var q = $('netListenQ').value.trim().toLowerCase(), shown = 0;
    d.listen.forEach(function (r) {
      var rc = REACH[r.reach] || ['idle', r.reach];
      if (q) {                                     // filter: port, protocol, program, service (unit), user, or a well-known name like ssh
        var o = r.owner || {}, known = NSVC_COMMON.filter(function (c) { return c[1] === r.port; }).map(function (c) { return c[0]; });
        var hay = [r.port + '/' + r.proto, String(r.port), r.proto, o.name, o.unit, o.user, rc[1]].concat(known).join(' ').toLowerCase();
        if (q.split(/\s+/).some(function (w) { return hay.indexOf(w) < 0; })) return;
      }
      shown++;
      var fam = r.v4 && r.v6 ? 'IPv4 + IPv6' : r.v6 ? 'IPv6' : 'IPv4';
      var note = r.rules.length ? 'Opened to anyone by: ' + r.rules.map(function (x) { return x.slice(4); }).join('; ') :
        r.reach === 'fw-ips' ? 'Only ' + (r.fwIps || []).join(', ') : r.quiet ? r.quiet : r.open === 'lan' ? 'on ' + r.addrs.join(', ') : '';
      var acts = el('td', { cls: 'actions' });
      var fx = r.fixes.map(function (id) { return d.fixes[id]; }).filter(Boolean);
      if (fx.length) {
        var mb = el('button', { type: 'button', cls: 'menubtn' }, [el('span', { cls: 'kebab' })]);
        var nm = r.port + '/' + r.proto;
        mb.setAttribute('aria-haspopup', 'menu'); mb.setAttribute('aria-expanded', 'false'); mb.setAttribute('aria-label', 'Actions for port ' + nm);
        mb.addEventListener('click', function (ev) {
          ev.stopPropagation();
          openMenu(mb, 'Port ' + nm, fx.map(function (f) { return { label: f.title + '\u2026', danger: f.danger, fn: function () { netFix(f); } }; }));
        });
        acts.appendChild(mb);
      }
      tb.appendChild(el('tr', {}, [
        el('td', { cls: 'nport' }, [r.port + '/' + r.proto, el('span', { cls: 'nsub', text: fam })]),
        el('td', {}, netWho(r.owner)),
        el('td', {}, [el('span', { cls: 'chip ' + rc[0] }, [el('i'), rc[1]]), note ? el('span', { cls: 'nsub', text: note }) : null]),
        acts]));
    });
    if (q && d.listen.length && !shown) tb.appendChild(el('tr', {}, [el('td', { colSpan: 4, cls: 'empty', text: 'No open port matches \u201c' + $('netListenQ').value.trim() + '\u201d.' })]));
    $('netListenSum').textContent += q ? ' \u00b7 showing ' + shown : '';
  }
  $('netListenQ').addEventListener('input', function () { if (NT.data) netListenRender(); });
  $('netListenQ').addEventListener('keydown', function (e) { if (e.key === 'Escape' && this.value) { e.stopPropagation(); this.value = ''; if (NT.data) netListenRender(); } });
  function netConnActs(c) {
    var td = el('td', { cls: 'actions' });
    if (c.where === 'local' || c.you || !(NT.data.fw && NT.data.fw.ufw)) return td;
    var mb = el('button', { type: 'button', cls: 'menubtn' }, [el('span', { cls: 'kebab' })]);
    mb.setAttribute('aria-haspopup', 'menu'); mb.setAttribute('aria-expanded', 'false'); mb.setAttribute('aria-label', 'Actions for ' + c.r);
    mb.addEventListener('click', function (ev) {
      ev.stopPropagation();
      openMenu(mb, c.r, [
        { label: 'Block ' + c.r + ' from reaching the Pi', danger: true, fn: function () { netRlQueue({ kind: 'add', dir: 'in', action: 'deny', proto: 'any', port: '', peer: c.r, comment: 'Pi-Manager: blocked from Connections' }); } },
        { label: 'Stop the Pi reaching ' + c.r, danger: true, fn: function () { netRlQueue({ kind: 'add', dir: 'out', action: 'deny', proto: 'any', port: '', peer: c.r, comment: 'Pi-Manager: blocked from Connections' }); } }]);
    });
    td.appendChild(mb);
    return td;
  }
  function netConnRender() {
    var d = NT.data, tb = $('netConns'); tb.textContent = '';
    var list = d.conns.filter(function (c) { return $('netLocal').checked || c.where !== 'local'; });
    var inn = list.filter(function (c) { return c.dir === 'in'; }).length;
    $('netConnSum').textContent = inn + ' incoming \u00b7 ' + (list.length - inn) + ' outgoing';
    if (!list.length) tb.appendChild(el('tr', {}, [el('td', { colSpan: 5, cls: 'empty', text: 'No connections right now.' })]));
    list.slice(0, 300).forEach(function (c) {
      var w = c.where === 'internet' ? (c.dir === 'in' ? ['critical', 'Internet'] : ['idle', 'Internet']) : c.where === 'lan' ? ['good', 'Your network'] : ['idle', 'This Pi'];
      var r = el('tr', { cls: c.you ? 'you' : '' }, [
        el('td', {}, netWho(c.owner)),
        el('td', {}, [el('span', { text: c.dir === 'in' ? 'Incoming' : 'Outgoing' }), el('span', { cls: 'nsub', text: c.dir === 'in' ? 'to port ' + c.lp : 'from port ' + c.lp })]),
        el('td', {}, [el('span', { cls: 'naddr', text: (c.r.indexOf(':') >= 0 ? '[' + c.r + ']' : c.r) + ':' + c.rp })]),
        el('td', {}, [el('span', { cls: 'chip ' + w[0] }, [el('i'), w[1]])]), netConnActs(c)]);
      tb.appendChild(r);
    });
    if (list.length > 300) tb.appendChild(el('tr', {}, [el('td', { colSpan: 5, cls: 'empty', text: 'And ' + (list.length - 300) + ' more.' })]));
  }
  function netIfRender() {
    var d = NT.data, box = $('netIf'); box.textContent = '';
    d.ifaces.filter(function (i) { return i.addrs.length || i.rx || i.tx; }).forEach(function (i) {
      var meta = kvList([['Type', NKIND[i.kind] || 'Network'], ['State', i.up ? 'up' : 'down'], ['Wi-Fi network', i.ssid ? '\u201c' + i.ssid + '\u201d' : null],
        ['Signal', i.signal !== null && i.signal !== undefined ? i.signal + ' dBm' : null], ['Router', i.gw || null, 'mono'],
        ['Received', i.rx !== null && i.rx !== undefined ? fmt(i.rx) : null], ['Sent', i.rx !== null && i.rx !== undefined ? fmt(i.tx) : null]], 'tight meta');
      box.appendChild(el('div', { cls: 'netif' }, [
        el('div', { cls: 'top' }, [el('b', { text: i.name }), el('div', { cls: 'rates' }, [
          el('span', { text: '\u2193 ' + (i.rxRate !== undefined ? rate(i.rxRate) : '\u2026') }), el('span', { text: '\u2191 ' + (i.txRate !== undefined ? rate(i.txRate) : '\u2026') })])]),
        meta,
        i.addrs.length ? el('div', { cls: 'ntags' }, i.addrs.filter(function (a) { return !a.temp; }).map(function (a) {
          return el('span', { cls: 'ntag' + (a.tag === 'public6' || a.tag === 'internet' ? ' warn' : '') }, [el('b', { text: NTAG[a.tag] || a.tag }), a.a + '/' + a.p]);
        })) : null]));
    });
    if (!box.firstChild) box.appendChild(el('span', { cls: 'empty-note', text: 'No network interfaces with an address.' }));
  }
  function netUpnpRender() {
    var d = NT.data, box = $('netUpnp'), u = NT.upnp; box.textContent = '';
    $('netUpnpBtn').hidden = !d.upnpc; $('netUpnpBtn').disabled = NT.upnpBusy;
    $('netUpnpBtn').textContent = NT.upnpBusy ? 'Asking the router\u2026' : u ? 'Check again' : 'Check my router';
    if (!d.upnpc) {
      box.appendChild(el('p', { cls: 'muted', text: 'Checking needs upnpc (from miniupnpc), which isn\u2019t installed.' }));
      if (d.fixes['upnp-install']) box.appendChild(el('div', { cls: 'nfixes' }, [netFixBox(d.fixes['upnp-install'])]));
      else if (!d.fw) box.appendChild(el('p', { cls: 'muted', text: 'Install it with: sudo apt install miniupnpc' }));
      return;
    }
    if (!u) return;
    if (u.error) { box.appendChild(el('p', { cls: 'muted', text: u.error })); return; }
    if (!u.found) { box.appendChild(netAlert('good', 'No router answered', 'UPnP looks switched off on your router, which is the safer setting: programs can\u2019t open ports on it.')); return; }
    var mine = u.mappings.filter(function (m) { return u.mine.indexOf(m.ip) >= 0; });
    box.appendChild(el('p', { cls: 'muted', text: 'Your router' + (u.external ? ' (internet address ' + u.external + ')' : '') + ' has ' + u.mappings.length +
      ' port' + (u.mappings.length === 1 ? '' : 's') + ' opened with UPnP, ' + (mine.length ? mine.length + ' to this Pi.' : 'none to this Pi.') }));
    if (!u.mappings.length) return;
    var ul = el('ul', { cls: 'nmap' });
    u.mappings.forEach(function (m) {
      var f = u.fixes.filter(function (x) { return x.id === 'upnp-del:' + m.proto.toLowerCase() + ':' + m.ext; })[0];
      var me = u.mine.indexOf(m.ip) >= 0;
      // where the router sends it (the device on your network), then the router's own side
      var kv = el('dl', { cls: 'nmap-kv' });
      function row(k, v, cls) { kv.appendChild(el('dt', { text: k })); kv.appendChild(el('dd', { cls: cls || '', text: v })); }
      row('Destination:', me ? 'This Pi' + (m.name ? ' (' + m.name + ')' : '') : (m.name || 'Device with no name'), 'nmap-dev');
      row('IP:', m.ip);
      row('Port:', String(m.port));
      row('MAC:', m.mac || 'not known (the Pi can\u2019t see this device on its network)', m.mac ? 'mono' : 'muted');
      row('Router IP:', u.external || 'not known');
      row('Router port:', m.ext + ' ' + m.proto.toUpperCase());
      row('Allowed from:', m.remote ? 'only ' + m.remote : 'anywhere on the internet');
      if (m.app) row('Program:', m.app);
      row('Closes:', m.lease ? 'in ' + (m.lease >= 3600 ? Math.round(m.lease / 3600) + ' h' : Math.max(1, Math.round(m.lease / 60)) + ' min') : 'not by itself (stays open until removed)');
      var li = el('li', { cls: me ? 'mine' : '' }, [
        el('div', { cls: 'nmap-head' }, [el('b', { cls: 'nmap-port', text: m.ext + '/' + m.proto.toLowerCase() }),
          el('span', { cls: 'chip ' + (me ? 'critical' : 'idle') }, [el('i'), me ? 'Open to the internet' : 'Another device'])]),
        kv]);
      li.title = m.desc ? 'Router description: ' + m.desc : '';
      if (f) li.appendChild(netFixBox(f, true));
      ul.appendChild(li);
    });
    box.appendChild(ul);
  }
  async function netUpnp() {
    NT.upnpBusy = true; netRender();
    var d = await api('net/upnp');
    NT.upnpBusy = false;
    NT.upnp = d.status === 200 ? d : { error: d.error || 'The router check failed.' };
    NT.upnpAt = Date.now();
    if (NT.data) netRender();
  }
  async function netFix(f) {
    if (!(await needAdmin(f.kind === 'svc' ? 'Stopping services' : f.kind === 'upnp' ? 'Changing the router' : 'Changing the firewall'))) return;
    var ok = await ask({ title: f.title + '?', text: f.text + ' It runs:', input: false, ok: 'Run it', danger: f.danger, wide: true, pre: f.cmds.join('\n') });
    if (!ok) return;
    await netRunJob('net/fix', { id: f.id, sig: f.sig });
    if (f.kind === 'upnp' && NT.data.upnpc) netUpnp();
  }
  // a firewall change from the controls: the Pi turns it into ufw commands, you see them, then it runs exactly those
  async function netRule(spec, fresh) {
    var p = await api('net/rule/preview', { spec: spec, fresh: !!fresh });
    if (p.status !== 200) { if (p.status !== 401) errorFlash(p); return false; }
    if (!(await needAdmin('Changing the firewall'))) return false;
    var ok = await ask({ title: p.title + '?', text: p.text + ' It runs:', input: false, ok: 'Run it', danger: p.danger, wide: true, pre: p.cmds.join('\n') });
    if (!ok) return false;
    return netRunJob('net/rule', { spec: spec, sig: p.sig });
  }
  async function netRunJob(ep, body) {               // its progress, result and output show in Notifications
    var d = await api(ep, body);
    if (d.status !== 200) { if (d.status !== 401) errorFlash(d); netLoad(true); return false; }
    var job = d.job; actOne('net', job); NT.busy = true;
    try {
      while (job && job.state === 'running') {
        await sleep(1000);
        var j = await api('net/job');
        if (j.status === 200 && j.job && j.job.id === job.id) { job = j.job; actOne('net', job); }
        else if (j.status !== 200 && j.status !== 503) break;
      }
    } finally { NT.busy = false; }
    var good = job && job.state === 'done';
    if (good) flash('ok', 'Done: ' + job.title + '.');
    else if (job && job.state === 'error') flash('error', job.error);
    await netLoad(true);
    return good;
  }
  $('netRefresh').addEventListener('click', function () { netLoad(true); });
  $('netLocal').addEventListener('change', function () { if (NT.data) netConnRender(); });
  $('netUpnpBtn').addEventListener('click', netUpnp);

  // ---------------------------------------------------------------- drives: storage, partition manager, image writer
  var DV = { data: null, timer: null, view: '', sel: null, layout: null, job: null, jobTimer: null, img: null };
  var FS_COLOR = { ext4: '#5b9bff', ext3: '#5b9bff', ext2: '#5b9bff', vfat: '#3fb950', exfat: '#e0af68', ntfs: '#bb9af7', swap: '#f18a59',
    btrfs: '#7dcfff', xfs: '#7dcfff', iso9660: '#f7768e' };
  var KIND = { sd: 'SD card', usb: 'USB drive', nvme: 'NVMe drive', sata: 'SATA drive', image: 'Image file', virtual: 'Virtual disk', disk: 'Drive' };
  var DICON = {
    sd: '<path d="M7 3h7l4 4v13a1 1 0 0 1-1 1H7a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1z"/><path d="M10 3v4M13 3v4"/>',
    usb: '<rect x="7" y="9" width="10" height="12" rx="1.5"/><path d="M9 9V3h6v6"/><path d="M11 5.5h.01M13 5.5h.01"/>',
    nvme: '<rect x="2.5" y="8" width="19" height="8" rx="1.5"/><path d="M6 8v8M18 11h1"/>',
    image: '<path d="M6 3h8l4 4v14H6z"/><path d="M14 3v4h4"/><circle cx="12" cy="14" r="2.5"/>',
    def: '<rect x="3" y="13" width="18" height="7" rx="2"/><path d="M5.2 13l2-7.5h9.6l2 7.5"/><path d="M16.5 16.5h.01"/>'
  };
  function fsName(p) { return p.fstype ? ({ vfat: 'FAT32', exfat: 'exFAT', ntfs: 'NTFS', iso9660: 'ISO 9660', swap: 'swap' }[p.fstype] || p.fstype) : 'no file system'; }
  function partName(p) { return p.label || p.partlabel || p.name; }
  function diskIcon(kind) { var x = document.createElement('span'); x.className = 'disk-icon'; x.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true">' + (DICON[kind] || DICON.def) + '</svg>'; return x; }
  function seg(el2, color) { el2.style.setProperty('--seg', color); return el2; }
  // Details as labelled lines ("Device /dev/sda", then "Type USB drive" under it), not one long dotted line.
  // rows: [label, value (text, node or a list of them), value class]; rows with no value are left out.
  function kvList(rows, cls) {
    var dl = el('dl', { cls: 'kvl' + (cls ? ' ' + cls : '') });
    rows.forEach(function (r) {
      if (!r || r[1] === null || r[1] === undefined || r[1] === '' || r[1] === false) return;
      dl.appendChild(el('dt', { text: r[0] }));
      dl.appendChild(el('dd', { cls: r[2] || '' }, [].concat(r[1])));
    });
    return dl;
  }
  function ptName(t) { return t === 'gpt' ? 'GPT' : t ? 'MBR' : ''; }
  // a drive's details, for the drive pickers (SD Imager, ISOImager, Ventoy): one line each; notes go under them
  function diskLines(k, notes) {
    var box = el('div', { cls: 'dlines' });
    box.appendChild(kvList([['Device', k.path, 'mono'], ['Type', KIND[k.kind] || 'Drive'],
      ['Partitions', k.parts && k.parts.length ? k.parts.map(partName).join(', ') : null]], 'tight'));
    (notes || []).forEach(function (n) { if (n) box.appendChild(el('div', { cls: 'dnote' + (n.charAt(0) === '\u26a0' ? ' copy-warn' : ''), text: n })); });   // a warning in gold
    return box;
  }
  // a partition's cells, as on the Storage page: name and device, file system and size, room used, where it's mounted
  function partCells(p, disk) {
    var n = el('td', { cls: 'pnm' }); n.appendChild(seg(el('span', { cls: 'swatch' }), FS_COLOR[p.fstype] || '#6b7385'));
    n.appendChild(el('strong', { text: partName(p) })); n.appendChild(el('div', { cls: 'muted mono', text: p.path }));
    var ids = !p.pend && idLine(p, disk); if (ids) n.appendChild(ids);
    var fs = el('td', { cls: 'pfs' }, [el('div', { text: fsName(p) }), el('div', { cls: 'muted', text: fmt(p.size) })]);
    var u = el('td', { cls: 'use' });
    if (p.total) {
      u.appendChild(el('div', {}, [el('b', { cls: 'pfree', text: fmt(p.avail || 0) + ' free' })]));
      u.appendChild(el('div', { cls: 'muted', text: fmt(p.used) + ' used of ' + fmt(p.total) }));
      var b = el('div', { cls: 'bar' }), bi = el('span'); bi.style.width = Math.round(100 * p.used / Math.max(1, p.total)) + '%'; b.appendChild(bi); u.appendChild(b);
    } else u.appendChild(el('span', { cls: 'muted', text: p.pend ? '' : p.mounts.length ? '' : 'not mounted' }));
    return [n, fs, u, el('td', { cls: 'mp', text: p.mounts.join(', ') })];
  }
  async function driveLoad() {
    var d = await api('storage');
    if (d.status !== 200) { if (d.status !== 401) $('stSum').textContent = d.error || 'Couldn\u2019t list the drives.'; return null; }
    DV.data = d;
    idIndex();
    bootNotes();
    return d;
  }
  async function driveShow(v) {
    DV.view = v;
    await driveLoad();
    driveRender();
    if (v === 'ventoy') { vtPollJobs(); vtLoad(); }
    if (v === 'sdimg') { sdLoad(); sdPollJobs(); }
    if (v === 'isoimager') { isoLoad(); isoPollJobs(); }
    if (!DV.timer) DV.timer = setInterval(function () {               // notice drives being plugged in or removed
      if (document.hidden || !S.csrf || !DV.view || menuFrom || tipOpen || !$('dop').hidden) return;
      driveLoad().then(function (d) { if (d) driveRender(true); });
    }, 8000);
  }
  function driveHide() { DV.view = ''; if (DV.timer) { clearInterval(DV.timer); DV.timer = null; } }
  function driveRender(quiet) {
    if (!DV.data) return;
    if (DV.view === 'storage') stRender();
    else if (DV.view === 'parts') ptRender(quiet);
    else if (DV.view === 'ventoy') vtRender();
    else if (DV.view === 'sdimg') sdRender();
    else if (DV.view === 'isoimager') isoRender();
  }
  function diskByName(n) { return DV.data && DV.data.disks.filter(function (x) { return x.name === n; })[0]; }
  async function needAdmin(what) {
    if (adminLeft()) return true;
    if (!S.adminAvailable) { flash('error', (what || 'Changing drives') + ' needs admin unlock, which is turned off. Re-run setup to turn it on.'); return false; }
    await unlockAdmin(true, what || 'Changing drives');
    return adminLeft() > 0;
  }
  async function driveDo(ep, body, okMsg) {
    var d = await api(ep, body);
    if (d.status !== 200) {
      if (d.status !== 401) errorFlash(d);
      if (d.refresh) { await driveLoad(); driveRender(); }
      return null;
    }
    if (okMsg) flash('ok', typeof okMsg === 'function' ? okMsg(d) : okMsg);
    await driveLoad(); driveRender();
    return d;
  }

  // storage
  function stRender() {
    var box = $('stDisks'), disks = DV.data.disks;
    box.textContent = '';
    var free = 0, total = 0;
    var seen = false;
    disks.forEach(function (k) { total += k.size; k.parts.forEach(function (p) { if (p.total) { seen = true; free += p.avail || 0; } }); });
    $('stSum').textContent = disks.length + (disks.length === 1 ? ' drive' : ' drives') + ' \u00b7 ' + fmt(total) + ' in total' + (seen ? ' \u00b7 ' + fmt(free) + ' free on mounted partitions' : '');
    disks.forEach(function (k) {
      var card = el('div', { cls: 'card disk' }), head = el('div', { cls: 'disk-head' });
      head.appendChild(diskIcon(k.kind));
      var t = el('div', { cls: 'disk-title' });
      t.appendChild(el('strong', { text: k.model + ' \u00b7 ' + fmt(k.size) }));
      t.appendChild(kvList([['Device', k.path, 'mono'], ['Type', KIND[k.kind] || 'Drive'], ['Partition table', ptName(k.pttype) || 'none'],
        ['Image file', k.backing || null, 'mono'], ['Drive ID', k.ptuuid ? idChip('ID', k.ptuuid, k.name, true) : null]], 'tight'));
      head.appendChild(t);
      if (k.protect) head.appendChild(el('span', { cls: 'badge ' + (/starts from/.test(k.protect) ? 'boot' : 'lock'), text: /starts from/.test(k.protect) ? '\ud83d\udd12 Boot drive' : '\ud83d\udd12 Protected' }));
      var acts = el('div', { cls: 'disk-actions' });
      if (!k.protect) {
        if (k.parts.some(function (p) { return p.mounts.length; }) || k.removable || k.kind === 'usb')
          acts.appendChild(el('button', { type: 'button', cls: 'btn small ghost', text: 'Safely remove' })).addEventListener('click', function () { stEject(k); });
        var mb = el('button', { type: 'button', cls: 'menubtn', title: 'More' }); mb.innerHTML = '<span class="kebab"></span>'; mb.setAttribute('aria-label', 'More for ' + k.name);
        mb.addEventListener('click', function () {
          openMenu(mb, k.model + ' (' + k.name + ')', [
            { label: 'Open in Partition Manager', fn: function () { DV.sel = { disk: k.name }; location.hash = '#parts'; } },
            { label: 'Restore a Pi image to it (SD Imager)', fn: function () { location.hash = '#sdimg/restore'; } },
            { label: k.ventoy ? 'Update Ventoy on it' : 'Set up Ventoy on it', fn: function () { DV.vtDisk = k.name; location.hash = '#ventoy'; } }
          ]);
        });
        acts.appendChild(mb);
      }
      head.appendChild(acts);
      card.appendChild(head);
      if (k.protect && !k.bootMount) card.appendChild(el('p', { cls: 'disk-why', text: 'Can\u2019t be changed here: ' + k.protect + '.' }));
      if (k.copyOf || k.bootMount) card.appendChild(el('p', { cls: 'disk-why ' + (k.bootMount ? 'warn' : 'copy-warn'), text: copyNote(k, k.bootMount && bootFixable()) }));
      if (k.bootMount && bootFixable()) {
        var fb = el('button', { type: 'button', cls: 'btn small primary disk-fix', text: 'Mount the boot files from ' + bootName(k) });
        fb.addEventListener('click', function () { bootFix(fb); });
        card.appendChild(fb);
      }
      card.appendChild(diskFree(k));
      card.appendChild(diskBar(k, false));
      var tb = el('table', { cls: 'ptable2' }), body = el('tbody');
      if (!k.parts.length) body.appendChild(el('tr', {}, [el('td', { cls: 'muted', text: k.pttype ? 'No partitions yet.' : 'Not partitioned. Use the Partition Manager to set it up.' })]));
      k.parts.forEach(function (p) {
        var tr = el('tr', {}, partCells(p, k.name));
        var a = el('td', { cls: 'acts' });
        if (p.mounts.length && S.whole) a.appendChild(el('button', { type: 'button', cls: 'btn small', text: 'Browse' })).addEventListener('click', function () { go(p.mounts[0].replace(/^\/+/, '')); });
        if (!k.protect && !p.systemMount) {
          if (p.mounts.length) a.appendChild(el('button', { type: 'button', cls: 'btn small ghost', text: 'Unmount' })).addEventListener('click', function () { stMount(k, p, false); });
          else if (p.fstype && ['swap', 'LVM2_member', 'linux_raid_member', 'crypto_LUKS'].indexOf(p.fstype) < 0)
            a.appendChild(el('button', { type: 'button', cls: 'btn small', text: 'Mount' })).addEventListener('click', function () { stMount(k, p, true); });
        }
        tr.appendChild(a);
        body.appendChild(tr);
      });
      tb.appendChild(body); card.appendChild(tb);
      box.appendChild(card);
    });
    if (!disks.length) box.appendChild(el('div', { cls: 'card disk muted', text: 'No drives found.' }));
  }
  // the drive's own free space, added up over its mounted partitions (what you can still save on it)
  function diskFree(k) {
    var m = k.parts.filter(function (p) { return p.total; }), box = el('div', { cls: 'disk-free' });
    var unpart = k.free.reduce(function (a, f) { return a + (f.size >= 16 * 1048576 ? f.size : 0); }, 0);
    if (!m.length) {
      box.appendChild(el('div', { cls: 'df-n muted', text: 'Free space: not known' }));
      box.appendChild(el('div', { cls: 'df-sub', text: (k.parts.length ? 'Mount a partition to see how much room is left on it.' : 'Nothing is stored on it yet.') + (unpart ? ' ' + fmt(unpart) + ' isn\u2019t partitioned.' : '') }));
      return box;
    }
    var free = 0, total = 0, used = 0;
    m.forEach(function (p) { free += p.avail || 0; total += p.total; used += p.used; });
    var pct = Math.round(100 * used / Math.max(1, total));
    box.appendChild(el('div', { cls: 'df-n' }, [el('b', { text: fmt(free) }), ' free']));
    box.appendChild(el('div', { cls: 'df-sub', text: fmt(used) + ' used of ' + fmt(total) + ' (' + pct + '%)' + (m.length > 1 ? ' across ' + m.length + ' mounted partitions' : '') }));
    if (m.length < k.parts.length) box.appendChild(el('div', { cls: 'df-sub', text: (k.parts.length - m.length) + (k.parts.length - m.length === 1 ? ' partition isn\u2019t' : ' partitions aren\u2019t') + ' mounted' }));
    if (unpart) box.appendChild(el('div', { cls: 'df-sub', text: fmt(unpart) + ' isn\u2019t partitioned' }));
    var b = el('div', { cls: 'bar df-bar' + (pct >= 90 ? ' hot' : '') }), bi = el('span'); bi.style.width = pct + '%'; b.appendChild(bi); box.appendChild(b);
    return box;
  }
  function diskBar(k, big) {
    var bar = el('div', { cls: 'pbar' + (big ? ' big' : '') }), items = [];
    k.parts.forEach(function (p) { items.push({ start: p.start, size: p.size, p: p }); });
    k.free.forEach(function (f) { if (f.size >= 1048576 * (big ? 1 : 16)) items.push({ start: f.start, size: f.size, free: f }); });
    items.sort(function (a, b) { return a.start - b.start; });
    if (!items.length) { var e = el('div', { cls: 'pseg free', text: k.pttype ? 'Empty' : 'No partition table' }); e.style.flex = '1'; bar.appendChild(e); return bar; }
    items.forEach(function (it) {
      var b = el(big ? 'button' : 'div', { cls: 'pseg' + (it.free ? ' free' : '') });
      if (big) b.type = 'button';
      b.style.flex = String(Math.max(it.size / k.size, big ? 0.05 : 0.025));   // small pieces stay visible and clickable
      if (it.size / k.size < 0.12) b.classList.add('tiny');                  // too narrow for its words on a phone (the list under it has them)
      if (it.p) {
        seg(b, FS_COLOR[it.p.fstype] || '#6b7385');
        b.appendChild(el('span', { text: partName(it.p) })); b.appendChild(el('small', { text: fsName(it.p) + ' \u00b7 ' + fmt(it.p.size) }));
        if (it.p.total) { var f = el('span', { cls: 'fill' }); f.style.width = Math.round(100 * it.p.used / it.p.total) + '%'; b.appendChild(f); }
        b.title = partName(it.p) + ' (' + it.p.path + '): ' + fsName(it.p) + ', ' + fmt(it.p.size);
      } else { b.appendChild(el('span', { text: 'Free' })); b.appendChild(el('small', { text: fmt(it.size) })); b.title = 'Free space: ' + fmt(it.size); }
      if (big) {
        var key = it.p ? 'p' + it.p.partn : 'f' + it.start;
        if (DV.sel && DV.sel.key === key) b.classList.add('sel');
        b.addEventListener('click', function () { DV.sel = { disk: k.name, key: key }; ptRender(); });
      }
      bar.appendChild(b);
    });
    return bar;
  }
  async function stMount(k, p, on) {
    if (!(await needAdmin())) return;
    await driveDo(on ? 'storage/mount' : 'storage/unmount', { dev: k.name, fp: k.fp, partn: p.partn },
      function (d) { return on ? partName(p) + ' is mounted at ' + d.mountpoint + '.' : partName(p) + ' is unmounted.'; });
  }
  async function stEject(k) {
    if (!(await ask({ title: 'Safely remove ' + k.model + '?', input: false, ok: 'Remove',
      text: 'Every partition on ' + k.name + ' is unmounted and the drive is switched off, so you can unplug it.' }))) return;
    if (!(await needAdmin())) return;
    await driveDo('storage/eject', { dev: k.name, fp: k.fp }, function (d) { return k.model + (d.poweredOff ? ' is switched off. You can unplug it now.' : ' is unmounted. You can unplug it now.'); });
  }
  $('stRefresh').addEventListener('click', function () { driveLoad().then(function () { driveRender(); }); });

  // disk operation dialog
  var dopDone = null;
  function dop(o) {    // {title, fields:[node], confirm: diskName|null, warn, ok, danger, check(): error|''} -> Promise<bool>
    return new Promise(function (resolve) {
      if (dopDone) dopDone(false);
      $('dopTitle').textContent = o.title;
      var body = $('dopBody'); body.textContent = '';
      (o.fields || []).forEach(function (f) { body.appendChild(f); });
      $('dopConfirmWrap').hidden = !o.confirm;
      rich($('dopWarn'), o.warn); $('dopWarn').hidden = !o.warn;
      $('dopConfirmLabel').textContent = o.confirm ? 'Type ' + o.confirm + ' to confirm' : '';
      $('dopConfirm').value = ''; $('dopErr').textContent = '';
      $('dopOk').textContent = o.ok || 'OK'; $('dopOk').classList.toggle('danger', !!o.danger);
      var upd = function () { $('dopOk').disabled = !!o.confirm && $('dopConfirm').value !== o.confirm; };
      $('dopConfirm').oninput = upd; upd();
      $('dop').hidden = false;
      setTimeout(function () { var f = body.querySelector('input,select'); (f || (o.confirm ? $('dopConfirm') : $('dopOk'))).focus(); }, 30);
      dopDone = function (v) { $('dop').hidden = true; dopDone = null; resolve(v); };
      $('dopForm').onsubmit = function (ev) {
        ev.preventDefault();
        var err = o.check ? o.check() : '';
        if (err) { $('dopErr').textContent = err; return; }
        if (o.confirm && $('dopConfirm').value !== o.confirm) return;
        dopDone(true);
      };
    });
  }
  $('dopCancel').addEventListener('click', function () { if (dopDone) dopDone(false); });
  $('dop').addEventListener('keydown', function (ev) { if (ev.key === 'Escape' && dopDone) { ev.stopPropagation(); dopDone(false); } });
  function fSelect(label, opts, val) {
    var w = el('label', { cls: 'field' }), s2 = el('select');
    w.appendChild(el('span', { text: label }));
    opts.forEach(function (o) { var x = el('option', { value: o[0], text: o[1] }); if (o[2]) x.disabled = true; if (o[0] === val) x.selected = true; s2.appendChild(x); });
    w.appendChild(s2); w.input = s2; pickSelect(s2, { cls: 'pick field-pick' }); return w;
  }
  function fText(label, val, max) {
    var w = el('label', { cls: 'field' }), i = el('input', { value: val || '' });
    if (max) i.maxLength = max; i.autocomplete = 'off';
    w.appendChild(el('span', { text: label })); w.appendChild(i); w.input = i; return w;
  }
  function fSize(label, min, max, val) {     // MiB slider + number
    var w = el('div', { cls: 'field' }), r = el('div', { cls: 'dop-range' });
    var range = el('input', { type: 'range', min: min, max: max, step: 1, value: val }), num = el('input', { type: 'number', min: min, max: max, step: 1, value: val });
    var lab = el('span', { text: label });
    w.appendChild(lab); r.appendChild(range); r.appendChild(num); r.appendChild(el('span', { cls: 'muted', text: 'MiB' })); w.appendChild(r);
    range.addEventListener('input', function () { num.value = range.value; w.dispatchEvent(new Event('change')); });
    num.addEventListener('input', function () { range.value = num.value; w.dispatchEvent(new Event('change')); });
    w.value = function () { return Math.round(+num.value); };
    return w;
  }
  function fsOptions(withNone) {
    var t = (DV.data && DV.data.tools) || {}, names = (DV.data && DV.data.fsNames) || {}, o = [];
    ['ext4', 'fat32', 'exfat', 'ntfs'].forEach(function (f) { o.push([f, (names[f] || f) + (t[f] ? '' : ' (tool not installed)'), !t[f]]); });
    if (withNone) o.push(['', 'Leave unformatted']);
    return o;
  }

  // partition manager. Like GParted, every change waits in a list (DV.qs[drive]) and the bar shows the drive as it
  // will be; Apply runs them all in order on the Pi after one warning. On a system drive (the Pi runs from it) Apply
  // asks for the admin password for just those changes; the partitions the running system uses stay locked even then.
  DV.qs = {};
  var MIB = 1048576;
  function pmOps(k) { return (k && DV.qs[k.name]) || []; }
  function pmCount() { return Object.keys(DV.qs).reduce(function (n, x) { return n + DV.qs[x].length; }, 0); }
  function pmPartPath(k, n) { return k.path + (/\d$/.test(k.name) ? 'p' : '') + n; }
  function pmSim(k) {                       // the drive as it will be once the list has run
    var v = { name: k.name, path: k.path, model: k.model, size: k.size, logsec: k.logsec, pttype: k.pttype, fp: k.fp, protect: k.protect, sysEdit: k.sysEdit,
      kind: k.kind, parts: k.parts.map(function (p) { return Object.assign({}, p); }) };
    pmOps(k).forEach(function (o) {
      var p = v.parts.filter(function (x) { return x.partn === o.partn; })[0];
      if (o.op === 'table') { v.pttype = o.table; v.parts = []; }
      else if (o.op === 'create') {
        var s = Math.ceil(Math.max(o.start, MIB) / MIB) * MIB, e = Math.floor((o.end + 1) / MIB) * MIB - 1;
        v.parts.push({ partn: o.want, name: pmPartPath(k, o.want).replace('/dev/', ''), path: pmPartPath(k, o.want), start: s, size: e - s + 1,
          fstype: o.fs === 'fat32' ? 'vfat' : o.fs, label: o.label, mounts: [], pend: 'new' });
      } else if (p && o.op === 'delete') v.parts.splice(v.parts.indexOf(p), 1);
      else if (p && o.op === 'format') { p.fstype = o.fs === 'fat32' ? 'vfat' : o.fs; p.label = o.label; p.total = 0; p.used = 0; p.pend = p.pend || 'format'; }
      else if (p && o.op === 'resize') { p.size = o.size; p.total = 0; p.pend = p.pend || 'resize'; }
      else if (p && o.op === 'flag') { p.pend = p.pend || 'flag'; }
    });
    v.parts.sort(function (a, b) { return a.start - b.start; });
    var hi = v.pttype === 'gpt' ? v.size - 34 * (v.logsec || 512) : v.size; hi -= hi % MIB;
    var cur = MIB; v.free = [];
    v.parts.forEach(function (p) { if (p.start - cur >= MIB) v.free.push({ start: cur, end: p.start - 1, size: p.start - cur }); cur = Math.max(cur, Math.ceil((p.start + p.size) / MIB) * MIB); });
    if (v.pttype && hi - cur >= MIB) v.free.push({ start: cur, end: hi - 1, size: hi - cur });
    return v;
  }
  function pmNextN(v) { var n = 1; while (v.parts.some(function (p) { return p.partn === n; })) n++; return n; }
  function bootName(k) {                             // the drive the Pi runs from, in words
    var b = k.copyOf ? diskByName(k.copyOf) : DV.data && DV.data.disks.filter(function (x) { return /starts from/.test(x.protect || ''); })[0];
    return b ? (b.kind === 'sd' ? 'the SD card' : b.model) + ' (' + b.path + ')' : 'the drive it started from';
  }
  // Drive and partition IDs (the partition table's ID, each partition's PARTUUID and its file system's UUID). A copy of
  // a card has the same ones; IDs another plugged-in drive also has are marked, since the Pi can mix such drives up.
  var ID_OWN = {};
  function idIndex() {
    ID_OWN = {};
    var add = function (v, disk) { v = String(v || '').toLowerCase(); if (!v) return; (ID_OWN[v] = ID_OWN[v] || {})[disk] = 1; };
    (DV.data.disks || []).forEach(function (k) { add(k.ptuuid, k.name); k.parts.forEach(function (p) { add(p.partuuid, k.name); add(p.uuid, k.name); }); });
  }
  function idOthers(v, disk) {                      // the other drives with this ID
    return Object.keys(ID_OWN[String(v || '').toLowerCase()] || {}).filter(function (n) { return n !== disk; });
  }
  function idChip(label, v, disk, bare) {           // "ID 1a2b3c4d" (bare: the value alone), marked when another drive has it too
    var o = idOthers(v, disk), c = el('span', { cls: 'idv' + (o.length ? ' shared' : ''), text: bare ? v : label + ' ' + v });
    c.title = o.length ? 'Another drive has the same ID: ' + o.map(function (n) { return '/dev/' + n; }).join(', ') + ' (one is a copy of the other)' : label === 'ID' ? 'The partition table\u2019s ID (disk identifier)' : label === 'PARTUUID' ? 'The partition\u2019s ID' : 'The file system\u2019s ID';
    return c;
  }
  function idLine(p, disk) {                        // a partition's IDs, for its row
    var box = el('div', { cls: 'idline' });
    if (p.partuuid) box.appendChild(idChip('PARTUUID', p.partuuid, disk));
    if (p.uuid) box.appendChild(idChip('UUID', p.uuid, disk));
    return box.firstChild ? box : null;
  }
  function bootFixable() { return !!(DV.data && DV.data.bootCopy && DV.data.bootCopy.length); }
  async function bootFix(btn) {                      // the boot files from the drive the Pi runs from again (as at every start)
    if (!(await needAdmin('Moving the boot files'))) return;
    if (btn) { btn.disabled = true; btn.textContent = 'Moving the boot files\u2026'; }
    var d = await api('storage/bootfix', {}, { timeout: 180000 });
    if (d.status === 200) flash('ok', d.msg || 'Done.'); else if (d.status !== 401) errorFlash(d);
    await driveLoad(); driveRender();
  }
  var bootSeen = {};
  function bootNotes() {                             // once a session: the boot files came from a copy (moved at start, or still)
    var g = DV.data && DV.data.bootGuard, c = DV.data && DV.data.bootCopy;
    if (g && !bootSeen['g' + g.t]) { bootSeen['g' + g.t] = 1; flash(g.ok ? 'ok' : 'error', g.msg); }
    if (c && !c.length && bootSeen.msg) {           // fixed (here, on another device, or a restart): the warning goes
      ACT.rows.filter(function (x) { return x.kind === 'note' && x.msg === bootSeen.msg; }).forEach(actRemove);
      Object.keys(bootSeen).forEach(function (x) { if (x === 'msg' || x.charAt(0) === 'c') delete bootSeen[x]; });
    }
    if (c && c.length && !(g && !g.ok) && !bootSeen['c' + c[0].now]) {
      bootSeen['c' + c[0].now] = 1;
      var b = el('button', { type: 'button', cls: 'btn small', text: 'Fix it' });
      b.addEventListener('click', function () { bootFix(null); });
      bootSeen.msg = 'The Pi\u2019s boot files (' + c[0].mp + ') are mounted from /dev/' + c[0].now + ', a copy of the drive it runs from, so kernel ' +
        'updates would go to the copy. Fix it, or unplug the copy and restart the Pi.';
      flash('error', bootSeen.msg, b);
    }
  }
  function copyNote(k, btn) {                        // a copy of the drive the Pi runs from (the same partition IDs); btn: a fix button follows
    if (k.bootMount) return 'The Pi runs from ' + bootName(k) + ', but it has mounted its boot files (' + k.bootMount + ') from this drive, a copy of it. ' +
      'Kernel updates would go here. ' + (btn ? 'Move them back with the button below, or unplug' : bootFixable() ? 'Fix it on the Storage page, or unplug' : 'Unplug') +
      ' this drive and restart the Pi.';
    return 'A copy of ' + bootName(k) + ', with the same partition IDs. Unplug it before restarting the Pi.';
  }
  function pmLocked(k) { return !!(k && k.protect); }      // protected drives are shown read-only
  function pmAdd(k, o) {
    (DV.qs[k.name] = DV.qs[k.name] || []).push(o);
    ptRender();
  }
  function ptRender(quiet) {
    var sel = $('ptDisk'), disks = DV.data.disks;
    var want = (DV.sel && DV.sel.disk) || sel.value;
    sel.textContent = '';
    var first = null;
    disks.forEach(function (k) {
      var o = el('option', { value: k.name, text: k.model + ' \u00b7 ' + fmt(k.size) + ' \u00b7 ' + k.path + (k.protect ? (k.bootMount ? '  (boot files mounted from it, locked)' : /starts from/.test(k.protect) ? '  (the Pi runs from it, locked)' : '  (locked)') : '') });
      if (!first || (diskByName(first).protect && !k.protect)) first = k.name;      // a drive that can be changed comes up first
      sel.appendChild(o);
    });
    Object.keys(DV.qs).forEach(function (n) {               // a drive that went away or changed: its list is dropped
      var k2 = diskByName(n);
      if (!k2 || (DV.qs[n].fp && DV.qs[n].fp !== k2.fp)) { delete DV.qs[n]; flash('error', 'The pending changes for ' + n + ' were dropped: the drive changed or went away.'); }
    });
    var k = diskByName(want);
    if (!k) k = diskByName(first);
    if (!k) { $('ptInfo').textContent = 'No drive can be changed here. Plug in a USB drive or SD card reader.'; $('ptBar').textContent = ''; $('ptSel').textContent = ''; $('ptTable').hidden = true; $('ptList').textContent = ''; $('ptQueue').hidden = true; $('ptSys').hidden = true; return; }
    sel.value = k.name;
    if (!DV.sel || DV.sel.disk !== k.name) DV.sel = { disk: k.name };
    var v = pmSim(k), locked = pmLocked(k);
    $('ptSys').hidden = !k.protect;
    $('ptCopy').hidden = !k.copyOf || !!k.bootMount; $('ptCopy').textContent = $('ptCopy').hidden ? '' : copyNote(k);
    if (k.protect) {
      $('ptSysTxt').textContent = k.bootMount ? copyNote(k) + ' Until then, nothing on this drive can be changed.'
        : /starts from/.test(k.protect) ? 'The Pi runs from this drive, so it\u2019s shown here read-only. Changing the partitions of a running ' +
          'system can stop it from starting, and the Pi can\u2019t use a new layout while they\u2019re in use. To change it, shut the Pi down and ' +
          'put the card in another computer (or a USB reader on another Pi).'
        : 'Shown read-only: ' + k.protect + '.';
    }
    $('ptTable').hidden = locked || k.parts.some(function (p) { return p.inUse; });
    var pend = pmOps(k).length > 0;
    $('ptInfo').textContent = '';
    $('ptInfo').appendChild(kvList([['Device', k.path, 'mono'], ['Type', KIND[k.kind] || 'Drive'], ['Size', fmt(k.size)],
      ['Partition table', (ptName(v.pttype) || 'none yet') + (pend && v.pttype !== k.pttype ? ' (after the pending changes)' : '')],
      ['Partitions', (v.parts.length ? String(v.parts.length) : 'none') + (pend ? ' (after the pending changes)' : '')],
      ['Drive ID', k.ptuuid && !pend ? idChip('ID', k.ptuuid, k.name, true) : null]]));
    var bar = diskBar(v, true); $('ptBar').replaceWith(bar); bar.id = 'ptBar';
    ptListPaint(k, v);
    if (!quiet || !DV.sel.key) ptSelPaint(k, v);
    ptQueuePaint(k);
  }
  // the partitions and free space under the bar, one row each and readable on a phone; a row picks it like the bar does
  function ptListPaint(k, v) {
    var tb = $('ptList'); tb.textContent = '';
    var items = v.parts.map(function (p) { return { start: p.start, p: p }; });
    v.free.forEach(function (f) { if (f.size >= 16 * 1048576) items.push({ start: f.start, f: f }); });   // (the small gaps that keep partitions aligned are only in the bar)
    items.sort(function (a, b) { return a.start - b.start; });
    var body = el('tbody');
    items.forEach(function (it) {
      var key = it.p ? 'p' + it.p.partn : 'f' + it.start, tr;
      if (it.p) {
        tr = el('tr', {}, partCells(it.p, k.name));
        var tag = it.p.pend === 'new' ? 'New' : it.p.pend ? 'Changed' : it.p.inUse ? 'In use' : '';
        if (tag) tr.firstChild.querySelector('strong').after(el('span', { cls: 'pm-tag' + (it.p.pend ? ' pend' : ''), text: tag }));
      } else {
        var n = el('td', { cls: 'pnm' }, [el('span', { cls: 'swatch free' }), el('strong', { text: 'Free space' })]);
        tr = el('tr', { cls: 'free' }, [n, el('td', { cls: 'pfs' }, [el('div', { text: fmt(it.f.size) }), el('div', { cls: 'muted', text: 'not partitioned' })]), el('td'), el('td')]);
      }
      tr.tabIndex = 0; tr.setAttribute('role', 'button');
      tr.setAttribute('aria-label', (it.p ? partName(it.p) + ' (' + it.p.path + ')' : 'Free space, ' + fmt(it.f.size)) + ': show what can be done with it');
      if (DV.sel && DV.sel.key === key) { tr.classList.add('sel'); tr.setAttribute('aria-current', 'true'); }
      var pick = function () { DV.sel = { disk: k.name, key: key }; ptRender(); };
      tr.addEventListener('click', function (ev) { if (!ev.target.closest('button,a')) pick(); });
      tr.addEventListener('keydown', function (ev) { if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); pick(); } });
      body.appendChild(tr);
    });
    tb.appendChild(body);
  }
  pickSelect($('ptDisk'), { cls: 'pick field-pick' });
  $('ptDisk').addEventListener('change', function () { DV.sel = { disk: $('ptDisk').value }; ptRender(); });
  $('ptRefresh').addEventListener('click', function () { driveLoad().then(function () { driveRender(); }); });
  function ptSelPaint(k, v) {
    var box = $('ptSel'); box.textContent = '';
    var key = DV.sel.key, p = null, f = null, locked = pmLocked(k), q = pmOps(k).length > 0;
    if (key && key[0] === 'p') p = v.parts.filter(function (x) { return 'p' + x.partn === key; })[0];
    if (key && key[0] === 'f') f = v.free.filter(function (x) { return 'f' + x.start === key; })[0];
    var btns = el('div', { cls: 'pm-btns' });
    var b = function (label, fn, cls) { btns.appendChild(el('button', { type: 'button', cls: 'btn small ' + (cls || ''), text: label })).addEventListener('click', fn); };
    if (p) {
      box.appendChild(el('h4', { text: partName(p) + (p.pend === 'new' ? ' (new)' : p.pend ? ' (changed)' : '') }));
      box.appendChild(kvList([['Device', p.path, 'mono'], ['File system', fsName(p)], ['Size', fmt(p.size)], ['Starts at', fmt(p.start)],
        ['Used', p.total ? fmt(p.used) + ' of ' + fmt(p.total) : p.pend ? '\u2013' : (p.mounts.length ? '?' : 'mount it to see')],
        ['Mounted at', p.mounts.join(', ') || 'not mounted', p.mounts.length ? 'mono' : ''], ['Label', p.label || '\u2013'],
        ['PARTUUID', !p.pend && p.partuuid ? idChip('PARTUUID', p.partuuid, k.name, true) : null],
        ['UUID', !p.pend && p.uuid ? idChip('UUID', p.uuid, k.name, true) : null]], 'pm-kv'));
      if (p.inUse) box.appendChild(el('p', { cls: 'pm-inuse', text: 'In use: the running system needs this partition (' + (p.mounts.join(', ') || 'swap') + '), so it can\u2019t be changed while the Pi runs from it.' }));
      else if (!locked) {
        if (!p.pend && !q) { if (p.mounts.length) b('Unmount', function () { stMount(k, p, false); }, 'ghost'); else if (p.fstype) b('Mount', function () { stMount(k, p, true); }, 'ghost'); }
        b('Format\u2026', function () { ptFormat(k, v, p); });
        b('Resize\u2026', function () { ptResize(k, v, p); });
        if (p.pend !== 'new') b('Flags\u2026', function () { ptFlags(k, v, p); });
        b('Delete\u2026', function () { ptDelete(k, v, p); }, 'ghost danger-text');
      }
    } else if (f) {
      box.appendChild(el('h4', { text: 'Free space' }));
      box.appendChild(kvList([['Size', fmt(f.size)], ['From', fmt(f.start)], ['To', fmt(f.end + 1)], ['Drive', k.path, 'mono']], 'pm-kv'));
      if (!locked) b('New partition\u2026', function () { ptCreate(k, v, f); }, 'primary');
    } else {
      box.appendChild(el('div', { cls: 'muted', text: v.pttype ? 'Pick a partition or free space, in the bar or the list above.' : 'This drive has no partition table. Create one to start: GPT for most uses, MBR for older devices and some bootable sticks.' }));
      if (!v.pttype && !locked) b('New partition table\u2026', function () { ptTable(k, v); }, 'primary');
    }
    box.appendChild(btns);
  }
  function ptQueuePaint(k) {
    var ops = pmOps(k), box = $('ptQueue');
    box.hidden = !ops.length; if (!ops.length) return;
    $('ptQueueTxt').textContent = ops.length + (ops.length === 1 ? ' change' : ' changes') + ' waiting. Nothing is done to the drive until you press Apply.';
    var ol = $('ptQueueList'); ol.textContent = '';
    ops.forEach(function (o) { ol.appendChild(rich(el('li'), o.desc)); });
  }
  $('ptUndo').addEventListener('click', function () { var k = diskByName($('ptDisk').value); if (!k || !DV.qs[k.name]) return; DV.qs[k.name].pop(); if (!DV.qs[k.name].length) delete DV.qs[k.name]; DV.sel = { disk: k.name }; ptRender(); });
  $('ptClear').addEventListener('click', function () { var k = diskByName($('ptDisk').value); if (!k) return; delete DV.qs[k.name]; DV.sel = { disk: k.name }; ptRender(); });
  $('ptApply').addEventListener('click', function () { var k = diskByName($('ptDisk').value); if (k) pmApply(k); });
  async function pmApply(k) {
    var ops = pmOps(k); if (!ops.length) return true;
    if (!k.protect && !(await needAdmin('Applying the changes'))) return false;
    k = diskByName(k.name) || k;
    var erase = ops.some(function (o) { return /^(table|delete|format)$/.test(o.op); });
    var ol = el('ol', { cls: 'pm-qlist' }); ops.forEach(function (o) { ol.appendChild(rich(el('li'), o.desc)); });
    var m = mounted(k).filter(function (x) { return !k.parts.some(function (p) { return p.inUse && p.mounts.indexOf(x) >= 0; }); });
    if (!(await dop({ title: 'Apply ' + ops.length + (ops.length === 1 ? ' change' : ' changes') + ' to ' + k.model + ' (' + k.name + ')?', fields: [ol], confirm: k.name, danger: true, ok: 'Apply changes',
      warn: (erase ? 'Are you sure? ' + W('Deleting or formatting a partition, or a new partition table, erases its files for good: there is no undo once it runs.') + ' ' : 'Are you sure? ') +
        'The changes run in this order. Resizing rewrites the file system, so back up anything important first. Don\u2019t unplug the drive or switch off the Pi until it\u2019s finished.' +
        (m.length ? ' Mounted partitions are unmounted first (' + m.join(', ') + ').' : '') }))) return false;
    if (k.protect) { flash('error', k.name + ' is locked: ' + k.protect + '.'); return false; }      // (never offered: protected drives are read-only)
    flash('ok', 'Applying ' + ops.length + (ops.length === 1 ? ' change' : ' changes') + ' to ' + k.name + '\u2026 this can take a while.');
    var d = await api('disk/apply', { dev: k.name, fp: k.fp, confirm: k.name, ops: ops.map(function (o) { var x = Object.assign({}, o); delete x.desc; delete x.fp; return x; }) });
    if (d.status === 200 || d.done) delete DV.qs[k.name];
    DV.sel = { disk: k.name };
    await driveLoad(); driveRender();
    if (d.status === 200) { flash('ok', 'Done: ' + d.done + (d.done === 1 ? ' change' : ' changes') + ' applied to ' + k.name + '.'); return true; }
    if (d.status !== 401) errorFlash({ error: d.error + (d.done ? ' The ' + d.done + ' before it were done; the rest were not run, and the list was cleared.' : ' Nothing was changed; the list is kept.') });
    return false;
  }
  UNSAVED.push({ name: 'partition', count: pmCount, save: function () { var k = diskByName(Object.keys(DV.qs)[0]); return k ? pmApply(k) : true; },
    discard: function () { DV.qs = {}; if (DV.data && DV.view === 'parts') ptRender(); }, keeps: function (h) { return h === '#parts'; } });
  function mounted(k) { return k.parts.filter(function (p) { return p.mounts.length; }).map(function (p) { return p.mounts[0]; }); }
  function warnText(k, what) {
    var m = mounted(k);
    return what + (m.length ? ' Mounted partitions are unmounted first (' + m.join(', ') + ').' : '');
  }
  function pmQueue(k, o) { if (!DV.qs[k.name]) DV.qs[k.name] = []; DV.qs[k.name].fp = k.fp; pmAdd(k, o); }
  async function ptTable(k, v) {
    v = v || pmSim(k);
    var t = fSelect('Partition table', [['gpt', 'GPT (recommended: any size, up to 128 partitions)'], ['msdos', 'MBR / msdos (older devices, up to 4 partitions, 2 TB)']], 'gpt');
    if (!(await dop({ title: 'New partition table on ' + k.model + ' (' + k.name + ')', fields: [t], ok: 'Add to the list',
      warn: W('When applied, this erases EVERYTHING on ' + k.name + ' (' + fmt(k.size) + '): all partitions and their files.') }))) return;
    DV.sel = { disk: k.name };
    pmQueue(k, { op: 'table', table: t.input.value, desc: 'New ' + (t.input.value === 'gpt' ? 'GPT' : 'MBR') + ' partition table ' + W('(erases everything on ' + k.name + ')') });
  }
  $('ptTable').addEventListener('click', function () { var k = diskByName($('ptDisk').value); if (k && !pmLocked(k)) ptTable(k); });
  async function ptCreate(k, v, f) {
    if (v.pttype === 'msdos' && v.parts.length >= 4) { flash('error', 'MBR drives can hold only 4 partitions. Use a GPT table for more.'); return; }
    var max = Math.floor(f.size / MIB), fs = fSelect('File system', fsOptions(true), (DV.data.tools || {}).ext4 ? 'ext4' : ''), lab = fText('Name (label)', '', 32), size = fSize('Size', 1, max, max);
    var note = el('p', { cls: 'dop-note' });
    var upd = function () { var m = (DV.data.labelMax || {})[fs.input.value] || 16; lab.input.maxLength = m; note.textContent = 'Labels can be up to ' + m + ' characters' + (fs.input.value === 'fat32' ? ', and FAT labels are stored in capitals.' : '.'); };
    fs.input.addEventListener('change', upd); upd();
    if (!(await dop({ title: 'New partition on ' + k.name, fields: [size, fs, lab, note], ok: 'Add to the list',
      warn: 'A new partition goes in the free space' + (fs.input.value ? ' and is formatted' : '') + ' when you apply the list. Other partitions are not changed.',
      check: function () { var x = size.value(); return x < 1 || x > max ? 'Choose a size between 1 and ' + max + ' MiB.' : ''; } }))) return;
    var end = size.value() === max ? f.end : f.start + size.value() * MIB - 1, n = pmNextN(v);
    DV.sel = { disk: k.name, key: 'p' + n };
    pmQueue(k, { op: 'create', want: n, start: f.start, end: end, fs: fs.input.value, label: lab.input.value,
      desc: 'New partition ' + pmPartPath(k, n) + ': ' + fmt(end - f.start + 1) + ', ' + (fs.input.value ? ((DV.data.fsNames || {})[fs.input.value] || fs.input.value) : 'unformatted') + (lab.input.value ? ', \u201c' + lab.input.value + '\u201d' : '') });
  }
  async function ptFormat(k, v, p) {
    var fs = fSelect('File system', fsOptions(false), p.fstype === 'vfat' ? 'fat32' : (['ext4', 'exfat', 'ntfs'].indexOf(p.fstype) >= 0 ? p.fstype : 'ext4')), lab = fText('Name (label)', p.label || '', 32);
    if (!(await dop({ title: 'Format ' + partName(p) + ' (' + p.path + ')', fields: [fs, lab], ok: 'Add to the list',
      warn: W('When applied, this erases every file on ' + p.path + ' (' + fmt(p.size) + ', ' + fsName(p) + ').') }))) return;
    pmQueue(k, { op: 'format', partn: p.partn, fs: fs.input.value, label: lab.input.value,
      desc: 'Format ' + p.path + ' as ' + ((DV.data.fsNames || {})[fs.input.value] || fs.input.value) + (lab.input.value ? ', \u201c' + lab.input.value + '\u201d' : '') + ' ' + W('(erases its files)') });
  }
  async function ptDelete(k, v, p) {
    if (!(await dop({ title: 'Delete ' + partName(p) + ' (' + p.path + ')', ok: 'Add to the list',
      warn: W('When applied, the partition and every file on it (' + fmt(p.size) + ', ' + fsName(p) + ') are deleted.') }))) return;
    if (p.pend === 'new') {                // a partition that only exists in the list: take it (and its changes) out instead
      DV.qs[k.name] = DV.qs[k.name].filter(function (o) { return !(o.op === 'create' && o.want === p.partn) && o.partn !== p.partn; });
      if (!DV.qs[k.name].length) delete DV.qs[k.name];
      DV.sel = { disk: k.name }; ptRender(); return;
    }
    DV.sel = { disk: k.name };
    pmQueue(k, { op: 'delete', partn: p.partn, desc: 'Delete ' + p.path + ' (' + fmt(p.size) + ', ' + fsName(p) + ')' });
  }
  async function ptResize(k, v, p) {
    if (['ext4', 'ext3', 'ext2', 'ntfs'].indexOf(p.fstype) < 0) { flash('error', 'Resizing works for ext4 and NTFS partitions' + (p.fstype ? ' (this one is ' + fsName(p) + ').' : '.')); return; }
    var after = v.free.filter(function (f) { return f.start >= p.start + p.size && f.start - (p.start + p.size) < 2 * MIB; })[0];
    var cur = Math.floor(p.size / MIB), max = cur + (after ? Math.floor((after.end + 1 - (p.start + p.size)) / MIB) : 0);
    var min = p.used ? Math.ceil(p.used * 1.1 / MIB) + 16 : 8;
    var size = fSize('New size', Math.min(min, cur), max, cur), note = el('p', { cls: 'dop-note' });
    var upd = function () { var x = size.value(); note.textContent = x > cur ? 'Grows by ' + (x - cur) + ' MiB into the free space after it.' : x < cur ? 'Shrinks by ' + (cur - x) + ' MiB. The files are kept; it checks there is room first.' : 'Same size.'; };
    size.addEventListener('change', upd); upd();
    if (max === cur) note.textContent = 'There is no free space right after this partition, so it can only shrink.';
    if (!(await dop({ title: 'Resize ' + partName(p) + ' (' + p.path + ')', fields: [size, note], ok: 'Add to the list',
      warn: 'When applied, resizing rewrites the partition table and the file system. Files are kept, but ' + W('back up anything important first.'),
      check: function () { var x = size.value(); return x === cur ? 'Choose a different size.' : x > max ? 'At most ' + max + ' MiB.' : x < 8 ? 'That\u2019s too small.' : ''; } }))) return;
    pmQueue(k, { op: 'resize', partn: p.partn, size: size.value() * MIB, desc: 'Resize ' + p.path + ' from ' + fmt(p.size) + ' to ' + fmt(size.value() * MIB) });
  }
  async function ptFlags(k, v, p) {
    if (!k.protect && !(await needAdmin('Reading the flags'))) return;      // (a system drive's flags can be read without it)
    var lay = await api('disk/layout?dev=' + encodeURIComponent(k.name) + '&fp=' + encodeURIComponent(k.fp));
    if (lay.status !== 200) { if (lay.status !== 401) errorFlash(lay); return; }
    var mine = (lay.parts.filter(function (x) { return x.partn === p.partn; })[0] || {}).flags || [];
    pmOps(k).forEach(function (o) { if (o.op === 'flag' && o.partn === p.partn) { mine = mine.filter(function (x) { return x !== o.flag; }); if (o.on) mine.push(o.flag); } });
    var names = (lay.flagNames || {})[v.pttype === 'gpt' ? 'gpt' : 'msdos'] || [];
    var HELP = { boot: 'boot (start from this partition)', esp: 'esp (EFI system partition)', lba: 'lba (FAT on bigger drives)', hidden: 'hidden (Windows hides it)',
      msftdata: 'msftdata (Windows data)', bios_grub: 'bios_grub (GRUB on GPT)', legacy_boot: 'legacy_boot (BIOS boot)', lvm: 'lvm', raid: 'raid', swap: 'swap', diag: 'diag (recovery)', msftres: 'msftres (Windows reserved)' };
    var grid = el('div', { cls: 'dop-flags' }), boxes = {};
    names.forEach(function (n) { var l = el('label', { cls: 'check' }), c = el('input', { type: 'checkbox' }); c.checked = mine.indexOf(n) >= 0; boxes[n] = c; l.appendChild(c); l.appendChild(document.createTextNode(' ' + (HELP[n] || n))); grid.appendChild(l); });
    var note = el('p', { cls: 'dop-note', text: 'Flags tell computers how to use a partition, for example "boot" to start from it. Files are not touched.' });
    if (!(await dop({ title: 'Flags for ' + partName(p) + ' (' + p.path + ')', fields: [note, grid], ok: 'Add to the list' }))) return;
    var changed = names.filter(function (n) { return boxes[n].checked !== (mine.indexOf(n) >= 0); });
    changed.forEach(function (n) { (DV.qs[k.name] = DV.qs[k.name] || []).push({ op: 'flag', partn: p.partn, flag: n, on: boxes[n].checked, desc: (boxes[n].checked ? 'Turn on' : 'Turn off') + ' the ' + n + ' flag on ' + p.path }); });
    if (DV.qs[k.name]) DV.qs[k.name].fp = k.fp;
    ptRender();
  }
  // the file picker (SD Imager sets PICK for its own files and folders)
  var PICK = null;
  async function pickOpen(path) {
    var P = PICK; if (!P) return;
    $('pickTitle').textContent = P.title;
    var d = await api('list' + q(path));
    if (d.status !== 200) { if (d.status !== 401) errorFlash(d); return; }
    $('pickPath').textContent = show(path);
    var list = $('pickList'); list.textContent = '';
    if (path) list.appendChild(el('button', { type: 'button', cls: 'pick-item dir', text: '\u2190 Up one level' })).addEventListener('click', function () { pickOpen(parent(path)); });
    var ok = P.re, n = 0;
    if (P.folder) {
      var here = el('button', { type: 'button', cls: 'pick-item pick-here', text: 'Use this folder: ' + show(path) });
      here.addEventListener('click', function () { $('pick').hidden = true; P.cb(path); });
      list.appendChild(here);
    }
    d.entries.forEach(function (e) {
      if (e.type === 'dir') list.appendChild(el('button', { type: 'button', cls: 'pick-item dir', text: e.name + '/' })).addEventListener('click', function () { pickOpen(join(path, e.name)); });
    });
    d.entries.forEach(function (e) {
      if (P.folder || e.type !== 'file' || !ok.test(e.name)) return;
      n++;
      var b = el('button', { type: 'button', cls: 'pick-item' }); b.appendChild(el('span', { text: e.name })); b.appendChild(el('small', { text: fmt(e.size || 0) }));
      b.addEventListener('click', function () { $('pick').hidden = true; P.cb(join(path, e.name)); });
      list.appendChild(b);
    });
    if (!n && !P.folder) list.appendChild(el('div', { cls: 'pick-item muted', text: 'No image files in this folder.' }));
    $('pick').hidden = false;
  }
  $('pickCancel').addEventListener('click', function () { $('pick').hidden = true; });
  $('pick').addEventListener('keydown', function (ev) { if (ev.key === 'Escape') $('pick').hidden = true; });
  // ---------------------------------------------------------------- SD Imager (sdimager): its four pages under Drives
  var SD = { op: 'backup', info: null, job: null, timer: null, picks: {} };
  var SD_PAGES = {                                 // one page, four tabs
    backup: ['Back up a card', 'Copies a Pi card or USB drive (in a USB reader or port) to an image file. Only the space in use is copied, then the image file is shrunk, checked and compared with the card. The backup only reads the drive and never changes it.'],
    restore: ['Restore a card', 'Writes an image (made here or anywhere else) to a card or USB drive, reads it back to check it, and expands the Pi\u2019s main partition to fill the drive.'],
    shrink: ['Shrink an image', 'Makes a full-size .img (from dd, Win32DiskImager\u2026) small, like PiShrink: the image\u2019s main partition is shrunk to its used space plus the free space you choose, in place.'],
    verify: ['Verify an image', 'Checks an image\u2019s checksum, filesystems and boot settings, and can compare it byte for byte with a card or USB drive. Nothing is written.'] };
  function sdSub(op) {
    SD.op = op;
    ['backup', 'restore', 'shrink', 'verify'].forEach(function (x) { $('sd' + x[0].toUpperCase() + x.slice(1)).hidden = x !== op; });
    $('sdLead').textContent = SD_PAGES[op][1];
    ['backup', 'restore', 'shrink', 'verify'].forEach(function (x) { $('sdTab' + x[0].toUpperCase() + x.slice(1)).classList.toggle('active', x === op); });
    sdCheck();
  }
  // The card at the top of the SD Imager and ISOImager pages, like Ventoy's "Ventoy on this Pi": the version that's
  // ready, or that it isn't installed yet, and Install / Update when GitHub has one to install.
  function toolCard(p, name, i) {
    var card = $(p + 'Inst'), t = $(p + 'InstTitle'), btn = $(p + 'InstBtn'), busy = btn.dataset.busy === '1';
    card.hidden = false;
    card.classList.toggle('ready', !!i.installed && !i.remote);
    t.textContent = '';
    if (i.installed) {
      t.appendChild(el('b', { cls: 'ok', text: name + ' ' + i.installed + ' is ready.' }));
      t.appendChild(document.createTextNode(i.remote ? ' Version ' + i.latest + ' is available.' : i.latest ? ' It\u2019s the newest.' : ''));
    } else t.appendChild(el('b', { text: name + ' isn\u2019t installed yet.' }));
    var note = $(p + 'InstNote');
    note.textContent = !i.latest && i.latestErr ? i.latestErr : '';
    note.hidden = !note.textContent;
    $(p + 'InstTxt').textContent = i.installed ? name + ' ' + i.installed + ' is in ' + i.path + ', from GitHub (' + i.repo + ').' +
      (i.remote ? ' Updating downloads ' + i.latest + ' and checks it against GitHub\u2019s checksums first.' : '')
      : i.latest ? 'Installing downloads ' + i.latest + ' from GitHub (' + i.repo + '), checks it against GitHub\u2019s checksums and puts it in ' + i.path + '.'
      : 'Installing needs the Pi to be online: it comes from GitHub (' + i.repo + ').';
    btn.hidden = !!i.installed && !i.remote && !busy;
    if (!busy) { btn.textContent = i.installed ? 'Update to ' + i.latest : 'Install ' + name; btn.disabled = !i.latest; }
  }
  async function toolInstall(p, name, url, i, reload) {
    var btn = $(p + 'InstBtn');
    if (!(await needAdmin((i && i.installed ? 'Updating ' : 'Installing ') + name))) return;
    var d = await api(url, { source: 'github', version: i && i.latest });
    if (d.status !== 200) { if (d.status !== 401) errorFlash(d); return; }
    btn.dataset.busy = '1'; btn.disabled = true; btn.textContent = 'Installing\u2026'; actOne('ver', d);
    for (var n = 0; n < 300; n++) {
      await sleep(1000);
      var j = await api('versions/job').catch(function () { return null; });
      if (j && j.status === 200 && j.job) { actOne('ver', j.job); if (j.job.state === 'running') btn.textContent = verStepShort(j.job); }
      if (j && j.status === 200 && j.job && j.job.state !== 'running') {
        if (j.job.state === 'done') flash('ok', name + ' is installed.'); else flash('error', j.job.error || 'Installing ' + name + ' failed.');
        break;
      }
    }
    btn.dataset.busy = ''; await reload(); VER.sig = ''; verQuiet();
  }
  async function sdLoad() {
    var d = await api('sdimg/info');
    if (d.status !== 200) return;
    SD.info = d; sdInstPaint();
  }
  function sdInstPaint() { if (SD.info) { toolCard('sd', 'SD Imager', SD.info); sdCheck(); } }
  $('sdInstBtn').addEventListener('click', function () { toolInstall('sd', 'SD Imager', 'versions/sdimager', SD.info, sdLoad); });
  function sdDiskList(box, name, opt) {     // opt: {none, write: it will be erased}. Protected drives are never offered.
    var disks = DV.data ? DV.data.disks.filter(function (k) { return !k.protect; }) : [];
    var cur = (box.querySelector('input:checked') || {}).value;
    box.textContent = '';
    if (opt.none) {
      var l0 = el('label', { cls: 'iw-disk' }), r0 = el('input', { type: 'radio', name: name, value: '' });
      if (!cur) r0.checked = true; r0.addEventListener('change', sdCheck);
      l0.appendChild(r0); l0.appendChild(el('span', {}, [el('strong', { text: opt.none })])); box.appendChild(l0);
    }
    disks.forEach(function (k) {
      var ro = opt.write && k.ro;
      var l = el('label', { cls: 'iw-disk' + (ro ? ' dis' : '') }), r = el('input', { type: 'radio', name: name, value: k.name });
      r.disabled = ro; if (k.name === cur && !ro) r.checked = true;
      r.addEventListener('change', sdCheck);
      l.appendChild(r); l.appendChild(diskIcon(k.kind));
      var t = el('span'); t.appendChild(el('strong', { text: k.model + ' \u00b7 ' + fmt(k.size) }));
      t.appendChild(diskLines(k, [ro ? 'Read-only (is the card\u2019s lock switch on?)' : '',
        k.copyOf ? '\u26a0\ufe0e A copy of the drive the Pi runs from (the same partition IDs)' : '']));
      l.appendChild(t); box.appendChild(l);
    });
    if (!disks.length && !opt.none) box.appendChild(el('div', { cls: 'muted', text: 'No card found. Put the card in a USB reader and plug it in (the card the Pi starts from is never offered).' }));
    var hid = DV.data ? DV.data.disks.filter(function (k) { return k.protect && disks.indexOf(k) < 0; }) : [], prot = hid.length;
    if (prot) box.appendChild(el('div', { cls: 'muted small-note', text: prot + ' protected drive' + (prot > 1 ? 's are' : ' is') + ' not offered (the drive the Pi starts from and drives the system uses).' +
      (opt.backup ? ' To back up the Pi\u2019s own card, shut the Pi down and put the card in a USB reader on another Pi or computer.' : '') }));
  }
  function sdRender() {
    sdDiskList($('sdBkDisks'), 'sdbkdisk', { backup: true });
    sdDiskList($('sdRsDisks'), 'sdrsdisk', { write: true });
    sdDiskList($('sdVfDisks'), 'sdvfdisk', { none: 'Don\u2019t compare with a card' });
    if (!$('sdBkDir').value) $('sdBkDir').value = show(S.home || '');
    if (!$('sdBkName').value) $('sdBkName').value = 'pi-backup-' + new Date().toISOString().slice(0, 10) + '.img';
    sdCheck();
  }
  function sdDisk(name) { return diskByName((document.querySelector('input[name="' + name + '"]:checked') || {}).value); }
  function sdRel(v) { v = v.trim(); return S.whole ? v.replace(/^\/+/, '') : v; }
  function sdVal(name) { return (document.querySelector('input[name="' + name + '"]:checked') || {}).value; }
  function sdCheck() {
    var inst = !!(SD.info && SD.info.installed), run = !!(SD.job && SD.job.state === 'running');
    var img = /\.img(\.(gz|xz|zst))?$/i;
    $('sdBkGo').disabled = !inst || run || !sdDisk('sdbkdisk') || !/\.img$/i.test($('sdBkName').value.trim());
    $('sdRsGo').disabled = !inst || run || !sdDisk('sdrsdisk') || !img.test($('sdRsImg').value.trim());
    $('sdShGo').disabled = !inst || run || !/\.img$/i.test($('sdShImg').value.trim());
    $('sdVfGo').disabled = !inst || run || !img.test($('sdVfImg').value.trim());
  }
  ['sdBkName', 'sdBkDir', 'sdRsImg', 'sdShImg', 'sdVfImg'].forEach(function (id) { $(id).addEventListener('input', sdCheck); });
  function sdPick(input, title, re, folder) {
    PICK = { title: title, re: re, folder: folder, cb: function (rel) { $(input).value = show(rel); sdCheck(); } };
    var v = sdRel($(input).value);
    pickOpen(folder ? v : parent(v) || (S.home || ''));
  }
  $('sdBkRefresh').addEventListener('click', function () { driveLoad().then(function () { driveRender(); }); });
  $('sdBkBrowse').addEventListener('click', function () { sdPick('sdBkDir', 'Choose a folder for the backup', null, true); });
  $('sdRsBrowse').addEventListener('click', function () { sdPick('sdRsImg', 'Choose the image to restore', /\.img(\.(gz|xz|zst))?$/i); });
  $('sdShBrowse').addEventListener('click', function () { sdPick('sdShImg', 'Choose the image to shrink', /\.img$/i); });
  $('sdVfBrowse').addEventListener('click', function () { sdPick('sdVfImg', 'Choose the image to check', /\.img(\.(gz|xz|zst))?$/i); });
  async function sdStart(body) {
    var d = await api('sdimg/start', body);
    if (d.status !== 200) { if (d.status !== 401) errorFlash(d); if (d.refresh) { await driveLoad(); driveRender(); } return; }
    SD.job = d; sdJobPaint(); sdPoll();
  }
  $('sdBkGo').addEventListener('click', async function () {
    var k = sdDisk('sdbkdisk'); if (!k) return;
    if (!(await needAdmin('SD Imager'))) return;
    k = diskByName(k.name); if (!k || k.protect) { flash('error', 'That drive can\u2019t be backed up here.'); sdRender(); return; }
    var name = $('sdBkName').value.trim(), dir = sdRel($('sdBkDir').value);
    if (!(await ask({ title: 'Back up ' + k.model + ' (' + k.name + ')?', input: false, ok: 'Back up',
      text: 'Saves ' + k.name + ' (' + fmt(k.size) + ') as ' + show(join(dir, name)) + '. The card is set read-only while it\u2019s read, and its partitions are unmounted first. This can take a while on a slow card reader.' }))) return;
    sdStart({ op: 'backup', dev: k.name, fp: k.fp, p: dir, name: name, extra: +sdVal('sdbkextra'), compress: sdVal('sdbkcomp') || '',
      compare: $('sdBkCompare').checked, autoexpand: $('sdBkAuto').checked, overwrite: $('sdBkOver').checked });
  });
  $('sdRsGo').addEventListener('click', async function () {
    var k = sdDisk('sdrsdisk'); if (!k) return;
    if (!(await needAdmin('SD Imager'))) return;
    k = diskByName(k.name); if (!k || k.protect) { flash('error', 'That drive can\u2019t be written.'); sdRender(); return; }
    var img = sdRel($('sdRsImg').value);
    if (!(await dop({ title: 'Restore ' + img.split('/').pop() + ' to ' + k.model + '?', confirm: k.name, danger: true, ok: 'Erase and restore',
      warn: warnText(k, W('EVERYTHING on ' + k.name + ' (' + fmt(k.size) + (k.parts.length ? ': ' + k.parts.map(partName).join(', ') : '') + ') is replaced by the image.')) }))) return;
    sdStart({ op: 'restore', img: img, dev: k.name, fp: k.fp, confirm: k.name, expand: $('sdRsExpand').checked, verify: $('sdRsVerify').checked });
  });
  $('sdShGo').addEventListener('click', async function () {
    if (!(await needAdmin('SD Imager'))) return;
    var img = sdRel($('sdShImg').value);
    if (!(await ask({ title: 'Shrink ' + img.split('/').pop() + '?', input: false, ok: 'Shrink',
      text: W('The image is changed in place (its system is made smaller and the file is cut). Keep a copy first if it\u2019s the only one.') }))) return;
    sdStart({ op: 'shrink', img: img, extra: +sdVal('sdshextra'), autoexpand: $('sdShAuto').checked });
  });
  $('sdVfGo').addEventListener('click', async function () {
    if (!(await needAdmin('SD Imager'))) return;
    var k = sdDisk('sdvfdisk'), b = { op: 'verify', img: sdRel($('sdVfImg').value) };
    if (k) { b.dev = k.name; b.fp = k.fp; }
    sdStart(b);
  });
  var SD_OP = { backup: 'Back up', restore: 'Restore', shrink: 'Shrink', verify: 'Verify' };
  function sdJobPaint() {
    var j = SD.job; $('sdJob').hidden = !j; if (!j) return;
    var run = j.state === 'running', what = SD_OP[j.op] + ' ' + (j.op === 'backup' ? j.dev : (j.src || '').split('/').pop());
    $('sdPhase').textContent = run ? what + ': ' + (j.phase || 'Working\u2026') : j.state === 'done' ? 'Done: ' + sdDoneText(j) : j.state === 'cancelled' ? 'Stopped' : 'Failed';
    var secs = Math.round(((j.ended || Date.now() / 1000) - j.started));
    $('sdTime').textContent = ' ' + (secs >= 60 ? Math.floor(secs / 60) + ' min ' : '') + (secs % 60) + ' s';
    var st = [];
    if (j.error) st.push(j.error.replace(/\s*\(see above\)/, ' (see SD Imager\u2019s output below)'));
    (j.warnings || []).forEach(function (w) { st.push('Warning: ' + w); });
    $('sdStats').textContent = st.join('\n');
    $('sdLog').textContent = j.log || '';
    $('sdCancel').hidden = !run;
    sdCheck();
    actImage(j);
  }
  function sdDoneText(j) {
    return j.op === 'backup' ? j.dev + ' is saved as ' + show((j.dest || '').replace(/^\//, '')) + '.' : j.op === 'restore' ? (j.src || '').split('/').pop() + ' is on ' + j.dest + '.'
      : j.op === 'shrink' ? (j.src || '').split('/').pop() + ' is shrunk.' : (j.src || '').split('/').pop() + ' checks out' + (j.dev2 ? ' and matches ' + j.dev2 : '') + '.';
  }
  function sdPoll() {
    clearTimeout(SD.timer);
    if (!SD.job || SD.job.state !== 'running') return;
    SD.timer = setTimeout(async function () {
      var d = await api('image/status?id=' + SD.job.id);
      if (d.status === 200) { SD.job = d; sdJobPaint(); if (d.state !== 'running') { await driveLoad(); driveRender(); } }
      sdPoll();
    }, document.hidden || DV.view !== 'sdimg' ? 4000 : 1000);
  }
  async function sdPollJobs() {
    var d = await api('image/status');
    if (d.status !== 200 || !d.jobs) return;
    var js = d.jobs.filter(function (j) { return j.kind === 'sdimg'; });
    var j = js.filter(function (x) { return x.state === 'running'; })[0] || js.sort(function (a, b) { return b.started - a.started; })[0];
    if (j && !j.dismissed && (!SD.job || SD.job.id === j.id || j.state === 'running')) { SD.job = j; sdJobPaint(); sdPoll(); }
  }
  $('sdCancel').addEventListener('click', function () { if (SD.job) sdCancelJob(SD.job.id); });
  async function sdCancelJob(id) {
    var j = SD.job && SD.job.id === id ? SD.job : null;
    if (!(await ask({ title: 'Stop SD Imager?', input: false, danger: true, ok: 'Stop',
      text: j && j.op === 'restore' ? W('The card will be left half-written and won\u2019t start until you restore it again or format it.') : 'SD Imager cleans up after itself: an unfinished image is deleted and the card is made writable again.' }))) return;
    await api('image/cancel', { id: id });
  }


  // ---------------------------------------------------------------- ISOImager (isoimager, since 2.26.0): its four tabs under Drives
  // The same recipe as SD Imager: ISOImager comes from its own GitHub repo, every job runs in the root service and needs
  // admin unlock (the password once per job), the drive the Pi runs from is never offered, and writing a drive asks you
  // to type its name.
  var ISO = { op: 'write', info: null, job: null, timer: null };
  var ISO_OPS = ['write', 'verify', 'create', 'backup'];
  var ISO_PAGES = {
    write: 'Writes an ISO to a USB stick or drive and reads it back to check it. Linux ISOs are copied as they are; Windows ISOs get a stick of their own (the big install file is split to fit FAT32) so they start on UEFI PCs.',
    verify: 'Checks an ISO against the SHA-256 its makers publish, or against their signature. Nothing is written.',
    create: 'Makes an ISO from files and folders. It can start a PC if a single folder has the files to boot from (an unpacked installer, say).',
    backup: 'Copies a CD or DVD to an ISO file, with a USB disc drive plugged into the Pi. Scratched discs can be read in rescue mode.' };
  var ISO_OP = { write: 'Write', verify: 'Verify', create: 'Create', backup: 'Back up' };
  function cap(x) { return x[0].toUpperCase() + x.slice(1); }
  function isoSub(op) {
    ISO.op = op;
    ISO_OPS.forEach(function (x) { $('iso' + cap(x)).hidden = x !== op; $('isoTab' + cap(x)).classList.toggle('active', x === op); });
    $('isoLead').textContent = ISO_PAGES[op];
    isoCheck();
  }
  async function isoLoad() {
    var d = await api('isoimager/info');
    if (d.status !== 200) return;
    ISO.info = d; isoInstPaint();
  }
  function isoInstPaint() { if (ISO.info) { toolCard('iso', 'ISOImager', ISO.info); isoCheck(); } }
  $('isoInstBtn').addEventListener('click', function () { toolInstall('iso', 'ISOImager', 'versions/isoimager', ISO.info, isoLoad); });
  function isoPick(input, title, re, folder) {
    PICK = { title: title, re: re, folder: folder, cb: function (rel) { $(input).value = show(rel); isoCheck(); } };
    var v = sdRel($(input).value);
    pickOpen(folder ? v : parent(v) || (S.home || ''));
  }
  async function isoStart(body) {
    var d = await api('isoimager/start', body);
    if (d.status !== 200) { if (d.status !== 401) errorFlash(d); if (d.refresh) { await driveLoad(); driveRender(); } return; }
    ISO.job = d; isoJobPaint(); isoPoll();
  }
  function isoName(j) { return (j.op === 'backup' ? j.dev : (j.src || '').split('/').pop()) || ''; }
  function isoTime(j) { var secs = Math.round(((j.ended || Date.now() / 1000) - j.started)); return (secs >= 60 ? Math.floor(secs / 60) + ' min ' : '') + (secs % 60) + ' s'; }
  function isoPct(j) { return j.state === 'done' ? 100 : typeof j.pct === 'number' ? j.pct : null; }
  function isoJobPaint() {
    var j = ISO.job; $('isoJob').hidden = !j; if (!j) return;
    var run = j.state === 'running', pct = isoPct(j);
    $('isoPhase').textContent = run ? ISO_OP[j.op] + ' ' + isoName(j) + ': ' + (j.phase || 'Working\u2026') + (pct !== null ? ' ' + pct + '%' : '')
      : j.state === 'done' ? 'Done: ' + isoDoneText(j) : j.state === 'cancelled' ? 'Stopped' : 'Failed';
    $('isoTime').textContent = ' ' + isoTime(j);
    $('isoBar').hidden = !run || pct === null; if (pct !== null) $('isoBar').value = pct;
    var st = [];
    if (run && j.written) st.push(fmt(j.written) + ' done' + (j.speedText ? ', at ' + j.speedText : ''));
    if (j.error) st.push(j.error.replace(/\s*\(see above\)/, ' (see ISOImager\u2019s output below)'));
    (j.warnings || []).forEach(function (w) { st.push('Warning: ' + w); });
    $('isoStats').textContent = st.join('\n');
    $('isoLog').textContent = j.log || '';
    $('isoCancel').hidden = !run;
    isoCheck();
    actImage(j);
  }
  function isoPoll() {
    clearTimeout(ISO.timer);
    if (!ISO.job || ISO.job.state !== 'running') return;
    ISO.timer = setTimeout(async function () {
      var d = await api('image/status?id=' + ISO.job.id);
      if (d.status === 200) { ISO.job = d; isoJobPaint(); if (d.state !== 'running') { await driveLoad(); driveRender(); } }
      isoPoll();
    }, document.hidden || DV.view !== 'isoimager' ? 4000 : 1000);
  }
  async function isoPollJobs() {
    var d = await api('image/status');
    if (d.status !== 200 || !d.jobs) return;
    var js = d.jobs.filter(function (j) { return j.kind === 'isoimager'; });
    var j = js.filter(function (x) { return x.state === 'running'; })[0] || js.sort(function (a, b) { return b.started - a.started; })[0];
    if (j && !j.dismissed && (!ISO.job || ISO.job.id === j.id || j.state === 'running')) { ISO.job = j; isoJobPaint(); isoPoll(); }
  }
  $('isoCancel').addEventListener('click', function () { if (ISO.job) isoCancelJob(ISO.job.id); });
  async function isoCancelJob(id) {
    var j = ISO.job && ISO.job.id === id ? ISO.job : null;
    if (!(await ask({ title: 'Stop ISOImager?', input: false, danger: true, ok: 'Stop',
      text: j && j.op === 'write' ? W('The drive will be left half-written and won\u2019t start until you write it again or format it.') : 'ISOImager cleans up after itself: an unfinished ISO is deleted.' }))) return;
    await api('image/cancel', { id: id });
  }
  function isoDiskList(box, name, opt) {     // opt: {none, write: it will be erased}
    var disks = DV.data ? DV.data.disks.filter(function (k) { return !k.protect; }) : [];
    var cur = (box.querySelector('input:checked') || {}).value;
    box.textContent = '';
    if (opt.none) {
      var l0 = el('label', { cls: 'iw-disk' }), r0 = el('input', { type: 'radio', name: name, value: '' });
      if (!cur) r0.checked = true; r0.addEventListener('change', isoCheck);
      l0.appendChild(r0); l0.appendChild(el('span', {}, [el('strong', { text: opt.none })])); box.appendChild(l0);
    }
    disks.forEach(function (k) {
      var ro = opt.write && k.ro;
      var l = el('label', { cls: 'iw-disk' + (ro ? ' dis' : '') }), r = el('input', { type: 'radio', name: name, value: k.name });
      r.disabled = ro; if (k.name === cur && !ro) r.checked = true;
      r.addEventListener('change', isoCheck);
      l.appendChild(r); l.appendChild(diskIcon(k.kind));
      var t = el('span'); t.appendChild(el('strong', { text: k.model + ' \u00b7 ' + fmt(k.size) }));
      t.appendChild(diskLines(k, [ro ? 'Read-only (is the card\u2019s lock switch on?)' : '']));
      l.appendChild(t); box.appendChild(l);
    });
    if (!disks.length && !opt.none) box.appendChild(el('div', { cls: 'muted', text: 'No USB stick found. Plug one in, then press Refresh.' }));
    var prot = DV.data ? DV.data.disks.filter(function (k) { return k.protect; }).length : 0;
    if (prot) box.appendChild(el('div', { cls: 'muted small-note', text: prot + ' protected drive' + (prot > 1 ? 's are' : ' is') + ' not offered (the drive the Pi starts from and drives the system uses).' }));
  }
  function isoDriveList() {
    var box = $('isoBkDrives'), ds = (ISO.info && ISO.info.drives) || [], cur = (box.querySelector('input:checked') || {}).value;
    box.textContent = '';
    ds.forEach(function (x) {
      var l = el('label', { cls: 'iw-disk' + (x.size ? '' : ' dis') }), r = el('input', { type: 'radio', name: 'isobkdrive', value: x.name });
      r.disabled = !x.size; if ((x.name === cur || ds.length === 1) && x.size) r.checked = true;
      r.addEventListener('change', isoCheck);
      l.appendChild(r); l.appendChild(diskIcon('disk'));
      var t = el('span'); t.appendChild(el('strong', { text: x.model + (x.size ? ' \u00b7 ' + fmt(x.size) : '') }));
      t.appendChild(kvList([['Device', x.path, 'mono'], ['Disc', x.size ? (x.label ? '\u201c' + x.label + '\u201d' : 'in the drive') : 'none in it'],
        ['File system', x.size && x.fstype ? x.fstype : null]], 'tight'));
      l.appendChild(t); box.appendChild(l);
    });
    if (!ds.length) box.appendChild(el('div', { cls: 'muted', text: 'No CD/DVD drive found. Plug a USB disc drive into the Pi, then press Refresh.' }));
  }
  // ---------------------------------------------------------------- ISOImager Create: the picker (since 2.27.0)
  // Browse like the Files page and tick files and folders. IP.sel holds the ticked paths, each meaning the whole
  // item; a folder shows filled when it (or a folder it's in) is ticked, partly filled when only some of what's in
  // it is, and empty otherwise. Unticking something inside a ticked folder unticks the folder and ticks everything
  // else on the way down to it. The Pi checks every path, and adds up the size, itself (isoimager/pick).
  var IP = { path: null, sel: {}, lists: {}, sum: null, err: '', seq: 0, t: null };
  function ipUnder(p, a) { return p === a || p.indexOf(a + '/') === 0; }
  function ipState(rel, dir) {
    var k;
    for (k in IP.sel) if (ipUnder(rel, k)) return 'full';
    if (dir) for (k in IP.sel) if (k.indexOf(rel + '/') === 0) return 'part';
    return 'none';
  }
  function ipOk(e) { return e.type === 'dir' || e.type === 'file'; }
  async function ipList(path) {                      // every entry, hidden ones too: a ticked folder takes them all
    if (IP.lists[path]) return IP.lists[path];
    var d = await api('list' + q(path) + '&hidden=1');
    if (d.status !== 200) { if (d.status !== 401) errorFlash(d); return null; }
    IP.lists[path] = d.entries; return d.entries;
  }
  function ipToward(cur, rel) { var seg = (cur ? rel.slice(cur.length + 1) : rel).split('/')[0]; return join(cur, seg); }
  async function ipToggle(rel, dir) {
    var st = ipState(rel, dir), k;
    if (st === 'full' && IP.sel[rel]) delete IP.sel[rel];
    else if (st === 'full') {                        // inside a ticked folder: that folder becomes partly filled
      var anc = Object.keys(IP.sel).filter(function (x) { return ipUnder(rel, x); })[0], add = {}, cur = anc;
      while (cur !== rel) {
        var lst = await ipList(cur); if (!lst) return;
        var next = ipToward(cur, rel);
        lst.forEach(function (e) { var pth = join(cur, e.name); if (pth !== next && ipOk(e)) add[pth] = true; });
        cur = next;
      }
      delete IP.sel[anc];
      for (k in add) IP.sel[k] = true;
    } else {                                         // empty or partly filled: the whole item
      for (k in IP.sel) if (k.indexOf(rel + '/') === 0) delete IP.sel[k];
      IP.sel[rel] = true;
    }
    if (Object.keys(IP.sel).length && !$('isoCrName').value.trim()) $('isoCrName').value = (base(rel) || 'files').replace(/\.[^.\/]*$/, '') + '.iso';
    ipPaint(); ipSumLater();
  }
  async function ipOpen(path) {
    var keep = IP.lists[path]; delete IP.lists[path];     // what's in it now, not when it was last opened
    var lst = await ipList(path);
    if (!lst) { if (keep) IP.lists[path] = keep; if (IP.path !== null) ipPaint(); return; }
    IP.path = path; ipPaint();
    $('isoPickList').scrollTop = 0;
  }
  function ipPaint() {
    var path = IP.path, lst = IP.lists[path] || [], box = $('isoPickList'), hid = !$('showHidden').checked, nh = 0;
    var crumbs = $('isoPickPath'); crumbs.textContent = '';
    var a0 = el('a', { href: '#', text: S.whole ? '/' : 'Top' }); a0.addEventListener('click', function (ev) { ev.preventDefault(); ipOpen(''); }); crumbs.appendChild(a0);
    var acc = '';
    (path ? path.split('/') : []).forEach(function (seg, i) {
      acc = join(acc, seg); var to = acc;
      if (i || !S.whole) crumbs.appendChild(el('span', { text: '/' }));
      var a = el('a', { href: '#', text: seg }); a.addEventListener('click', function (ev) { ev.preventDefault(); ipOpen(to); }); crumbs.appendChild(a);
    });
    $('isoPickUp').disabled = !path;
    box.textContent = '';
    lst.forEach(function (e) {
      if (hid && e.name[0] === '.') { nh++; return; }
      var rel = join(path, e.name), dir = e.type === 'dir', ok = ipOk(e), st = ok ? ipState(rel, dir) : 'none';
      var cb = el('input', { type: 'checkbox', cls: 'ipick-cb' });
      cb.checked = st === 'full'; cb.indeterminate = st === 'part'; cb.disabled = !ok;
      cb.setAttribute('aria-label', (st === 'full' ? 'Untick ' : 'Tick ') + e.name + (st === 'part' ? ' (some of it is ticked)' : ''));
      cb.addEventListener('click', function (ev) { ev.preventDefault(); ipToggle(rel, dir); });
      var nm = dir ? el('button', { type: 'button', cls: 'nm', text: e.name + '/' }) : el('span', { cls: 'nm', text: e.name });
      if (dir) nm.addEventListener('click', function () { ipOpen(rel); });
      box.appendChild(el('div', { cls: 'ipick-row' + (ok ? '' : ' off'), role: 'listitem' }, [cb, icon(e), nm,
        el('small', { text: e.type === 'link' ? 'link, not followed' : e.type === 'other' ? 'not a file' : dir ? (st === 'part' ? 'some of it' : '') : fmt(e.size || 0) })]));
    });
    if (!box.firstChild) box.appendChild(el('div', { cls: 'ipick-empty', text: nh ? 'Only hidden items here (turn on hidden files on the Files page to see them).' : 'This folder is empty.' }));
    else if (nh) box.appendChild(el('div', { cls: 'ipick-empty', text: nh + ' hidden item' + (nh === 1 ? '' : 's') + ' (a ticked folder takes them too).' }));
    ipSumPaint();
  }
  function ipSumLater() { clearTimeout(IP.t); IP.t = setTimeout(ipSum, 350); }
  async function ipSum() {
    var items = Object.keys(IP.sel), n = ++IP.seq;
    if (!items.length) { IP.sum = null; IP.err = ''; ipSumPaint(); return; }
    IP.sum = null; IP.err = ''; ipSumPaint(true);
    var d = await api('isoimager/pick', { items: items, p: sdRel($('isoCrDir').value), name: $('isoCrName').value.trim() }, { timeout: 30000 });
    if (n !== IP.seq) return;                        // ticked something else meanwhile
    if (d.status === 200) IP.sum = d; else { IP.err = d.error || 'The Pi didn\u2019t answer.'; if (d.refresh) { IP.lists = {}; ipOpen(IP.path || ''); } }
    ipSumPaint();
  }
  function ipReady() {
    var s = IP.sum;
    return !!(s && !IP.err && Object.keys(IP.sel).length && (s.folder || (ISO.info && ISO.info.multi && !s.clash)));
  }
  function ipSumPaint(busy) {
    var box = $('isoPickSum'), n = Object.keys(IP.sel).length, s = IP.sum;
    box.textContent = ''; box.className = '';
    $('isoPickClear').hidden = !n;
    if (!n) box.textContent = 'Nothing ticked yet.';
    else if (IP.err) { box.className = 'err'; box.textContent = IP.err; }
    else if (busy || !s) box.textContent = n + ' ticked. Adding up\u2026';
    else {
      var t = (s.items.length === 1 ? '1 item' : s.items.length + ' items') + ': ' + s.files + ' file' + (s.files === 1 ? '' : 's') +
        (s.dirs ? ' in ' + s.dirs + ' folder' + (s.dirs === 1 ? '' : 's') : '') + ', ' + (s.capped ? 'over ' : 'about ') + fmt(s.bytes) + (s.capped ? ' (stopped counting)' : '') + '.';
      if (s.unreadable) t += ' ' + s.unreadable + ' couldn\u2019t be read.';
      var multi = !!(ISO.info && ISO.info.multi), whole = s.folder && multi && $('isoCrWhole').checked;
      t += s.folder ? (whole ? ' The folder goes at the top of the ISO.' : ' What\u2019s inside it goes at the top of the ISO.') : ' Each goes at the top of the ISO under its own name.';
      box.textContent = t;
      if (!s.folder && !multi) box.appendChild(el('span', { cls: 'err', text: ' Your ISOImager takes one folder at a time: tick a single folder, or update ISOImager (Dashboard \u2192 Versions) to put several files and folders in one ISO.' }));
      else if (!s.folder && s.clash) box.appendChild(el('span', { cls: 'err', text: ' Two ticked items are both called ' + s.clash + ', and only one can be at the top of the ISO: untick one of them.' }));
    }
    $('isoCrWholeL').hidden = !(n && s && !IP.err && s.folder && ISO.info && ISO.info.multi);
    isoCheck();
  }
  $('isoPickUp').addEventListener('click', function () { if (IP.path) ipOpen(parent(IP.path)); });
  $('isoPickClear').addEventListener('click', function () { IP.sel = {}; ipPaint(); ipSumLater(); });
  $('isoCrWhole').addEventListener('change', function () { ipSumPaint(); });
  $('showHidden').addEventListener('change', function () { if (IP.path !== null) ipPaint(); });
  function isoRender() {
    isoDiskList($('isoWrDisks'), 'isowrdisk', { write: true });
    isoDiskList($('isoVfDisks'), 'isovfdisk', { none: 'Don\u2019t compare with a stick' });
    isoDriveList();
    ['isoCrDir', 'isoBkDir'].forEach(function (id) { if (!$(id).value) $(id).value = show(S.home || ''); });
    if (IP.path === null) { IP.path = ''; ipOpen(S.home || ''); }
    if (!$('isoBkName').value) $('isoBkName').value = 'disc-' + new Date().toISOString().slice(0, 10) + '.iso';
    isoCheck();
  }
  function isoDisk(name) { return diskByName((document.querySelector('input[name="' + name + '"]:checked') || {}).value); }
  function isoDrive() {
    var n = (document.querySelector('input[name="isobkdrive"]:checked') || {}).value;
    return ((ISO.info && ISO.info.drives) || []).filter(function (x) { return x.name === n; })[0];
  }
  var ISO_RE = /\.iso$/i;
  function isoCheck() {
    if (!$('isoWrGo')) return;
    var inst = !!(ISO.info && ISO.info.installed), run = !!(ISO.job && ISO.job.state === 'running');
    var off = !inst || run;
    $('isoWrGo').disabled = off || !isoDisk('isowrdisk') || !ISO_RE.test($('isoWrIso').value.trim());
    $('isoVfGo').disabled = off || !ISO_RE.test($('isoVfIso').value.trim());
    $('isoCrGo').disabled = off || !ipReady() || !ISO_RE.test($('isoCrName').value.trim());
    $('isoBkGo').disabled = off || !isoDrive() || !ISO_RE.test($('isoBkName').value.trim());
  }
  ['isoWrIso', 'isoVfIso', 'isoCrName', 'isoBkName', 'isoCrDir', 'isoBkDir'].forEach(function (id) { $(id).addEventListener('input', isoCheck); });
  ['isoCrDir', 'isoCrName'].forEach(function (id) { $(id).addEventListener('change', ipSumLater); });
  var ISO_FILE_RE = /\.iso$/i, ANY_RE = /./;
  $('isoWrBrowse').addEventListener('click', function () { isoPick('isoWrIso', 'Choose the ISO to write', ISO_FILE_RE); });
  $('isoWrChkBrowse').addEventListener('click', function () { isoPick('isoWrChk', 'Choose the checksum file', ANY_RE); });
  $('isoWrTmpBrowse').addEventListener('click', function () { isoPick('isoWrTmp', 'Choose a folder for temporary files', null, true); });
  $('isoVfBrowse').addEventListener('click', function () { isoPick('isoVfIso', 'Choose the ISO to check', ISO_FILE_RE); });
  $('isoVfChkBrowse').addEventListener('click', function () { isoPick('isoVfChk', 'Choose the checksum file', ANY_RE); });
  $('isoVfSigBrowse').addEventListener('click', function () { isoPick('isoVfSig', 'Choose the signature', ANY_RE); });
  $('isoVfKeyBrowse').addEventListener('click', function () { isoPick('isoVfKey', 'Choose the public key', ANY_RE); });
  $('isoCrDirBrowse').addEventListener('click', function () { isoPick('isoCrDir', 'Choose where to save the ISO', null, true); });
  $('isoBkBrowse').addEventListener('click', function () { isoPick('isoBkDir', 'Choose where to save the ISO', null, true); });
  $('isoWrRefresh').addEventListener('click', function () { driveLoad().then(function () { driveRender(); }); });
  $('isoBkRefresh').addEventListener('click', function () { isoLoad().then(isoRender); });
  // a folder picked for Create suggests the ISO's name
  // a checksum is hex; anything else is a file on the Pi
  function isoChk(id) { var v = $(id).value.trim(); return /^[0-9a-fA-F]{32,128}$/.test(v) ? v : v ? sdRel(v) : ''; }
  $('isoWrGo').addEventListener('click', async function () {
    var k = isoDisk('isowrdisk'); if (!k) return;
    if (!(await needAdmin('ISOImager'))) return;
    k = diskByName(k.name); if (!k || k.protect) { flash('error', 'That drive can\u2019t be written.'); isoRender(); return; }
    var iso = sdRel($('isoWrIso').value);
    if (!(await dop({ title: 'Write ' + base(iso) + ' to ' + k.model + '?', confirm: k.name, danger: true, ok: 'Erase and write',
      warn: warnText(k, W('EVERYTHING on ' + k.name + ' (' + fmt(k.size) + (k.parts.length ? ': ' + k.parts.map(partName).join(', ') : '') + ') is erased and replaced by the ISO.')) }))) return;
    isoStart({ op: 'write', iso: iso, dev: k.name, fp: k.fp, confirm: k.name, check: isoChk('isoWrChk'), verify: $('isoWrVerify').checked,
      tempdir: $('isoWrTmp').value.trim() ? sdRel($('isoWrTmp').value) : '' });
  });
  $('isoVfGo').addEventListener('click', async function () {
    if (!(await needAdmin('ISOImager'))) return;
    var k = isoDisk('isovfdisk'), b = { op: 'verify', iso: sdRel($('isoVfIso').value), check: isoChk('isoVfChk'), fpr: $('isoVfFpr').value.trim(), files: $('isoVfFiles').checked };
    if ($('isoVfSig').value.trim()) b.sig = sdRel($('isoVfSig').value);
    if ($('isoVfKey').value.trim()) b.key = sdRel($('isoVfKey').value);
    if (k) { b.dev = k.name; b.fp = k.fp; }
    isoStart(b);
  });
  $('isoCrGo').addEventListener('click', async function () {
    if (!(await needAdmin('ISOImager'))) return;
    isoStart({ op: 'create', items: Object.keys(IP.sel), p: sdRel($('isoCrDir').value), name: $('isoCrName').value.trim(), label: $('isoCrLabel').value.trim(),
      boot: $('isoCrBoot').checked, overwrite: $('isoCrOver').checked, whole: !$('isoCrWholeL').hidden && $('isoCrWhole').checked });
  });
  $('isoBkGo').addEventListener('click', async function () {
    var x = isoDrive(); if (!x) return;
    if (!(await needAdmin('ISOImager'))) return;
    isoStart({ op: 'backup', dev: x.name, p: sdRel($('isoBkDir').value), name: $('isoBkName').value.trim(), rescue: $('isoBkRescue').checked,
      verify: $('isoBkVerify').checked, overwrite: $('isoBkOver').checked });
  });
  function isoDoneText(j) {
    var n = (j.src || '').split('/').pop(), out = show((j.dest || '').replace(/^\//, ''));
    if (j.op === 'write') return n + ' is on ' + j.dest + '. You can unplug it.';
    if (j.op === 'verify') return j.sha256 && !j.dev2 && j.steps <= 2 ? 'Nothing to compare ' + n + ' with. Its SHA-256 is ' + j.sha256 + ': compare it with the one on the download page.'
      : n + ' passed every check' + (j.dev2 ? ', and ' + j.dev2 + ' holds it' : '') + '.';
    if (j.op === 'create') return out + ' is made.' + (!j.boots ? '' : /^no\b/i.test(j.boots) ? ' It doesn\u2019t boot: the folder has no boot files.' : ' It boots: ' + j.boots + '.');
    return j.dev + ' is saved as ' + out + '.';
  }

  // ---------------------------------------------------------------- Ventoy: set up a USB stick that starts many ISO files (its own page since 2.22.9)
  var VT = { info: null, dlTimer: null, disk: null, check: {}, was: {}, job: null, timer: null };
  var VT_STYLE = { mbr: 'Works with nearly every PC, old and new. Sticks up to 2 TB.', gpt: 'For drives over 2 TB, or PCs that only start from GPT drives.' };
  async function vtPollJobs() {                    // a Ventoy job that is running, or the newest one, after a reload
    var d = await api('image/status');
    if (d.status !== 200 || !d.jobs) return;
    var js = d.jobs.filter(function (j) { return j.kind === 'ventoy'; });
    var vrun = js.filter(function (j) { return j.state === 'running'; })[0] || js.sort(function (a, b) { return b.started - a.started; })[0];
    if (vrun && (!VT.job || VT.job.id === vrun.id || vrun.state === 'running')) { VT.job = vrun; vtJobPaint(); vtPoll(); }
  }
  async function vtLoad() {
    var d = await api('ventoy/info');
    if (d.status !== 200) { if (d.status !== 401) $('vtState').textContent = d.error || 'Couldn\u2019t check for Ventoy.'; return; }
    VT.info = d; vtPaintInfo();
  }
  function vtPaintInfo() {
    var i = VT.info, st = $('vtState'), dl = i && i.download; if (!i) return;
    st.textContent = '';
    var running = dl && dl.state === 'running';
    if (!i.supported) { st.appendChild(el('b', { text: 'Not available on this Pi. ' })); st.appendChild(document.createTextNode(i.why)); }
    else if (i.installed) {
      st.appendChild(el('b', { cls: 'ok', text: 'Ventoy ' + i.installed + ' is ready.' }));
      if (i.installed !== i.pin) st.appendChild(document.createTextNode(' Version ' + i.pin + ' is available.'));
    } else st.appendChild(document.createTextNode('Ventoy isn\u2019t on the Pi yet. It\u2019s downloaded once (' + fmt(i.downloadSize) + ') from Ventoy\u2019s official releases and checked against its published SHA-256 checksum before it\u2019s used.'));
    $('vtGet').hidden = !i.supported || running || i.installed === i.pin;
    $('vtGet').textContent = i.installed ? 'Update to Ventoy ' + i.pin : 'Download Ventoy ' + i.pin;
    $('vtDl').hidden = !dl || (dl.state === 'done' && !running);
    if (dl) {
      var pct = dl.total ? Math.min(100, Math.round(100 * dl.done / dl.total)) : 0;
      $('vtDlBar').style.width = (dl.state === 'done' ? 100 : pct) + '%';
      $('vtDlTxt').textContent = dl.state === 'running' ? ({ downloading: 'Downloading\u2026 ' + pct + '% (' + fmt(dl.done) + ' of ' + fmt(dl.total) + ')', checking: 'Checking the SHA-256 checksum\u2026', unpacking: 'Unpacking\u2026' }[dl.phase] || 'Starting\u2026')
        : dl.state === 'error' ? dl.error || 'The download failed.' : '';
    }
    clearTimeout(VT.dlTimer);
    if (running) VT.dlTimer = setTimeout(vtLoad, 1000);
    vtCheck();
  }
  $('vtGet').addEventListener('click', async function () {
    if (!(await needAdmin())) return;
    var d = await api('ventoy/download', {});
    if (d.status !== 200) { if (d.status !== 401) errorFlash(d); return; }
    VT.info = d; vtPaintInfo();
  });
  function vtRender() {
    if (!DV.data || DV.view !== 'ventoy') return;
    var box = $('vtDisks'), disks = DV.data.disks.filter(function (k) { return !k.protect; });
    var cur = (box.querySelector('input:checked') || {}).value || DV.vtDisk;
    box.textContent = '';
    disks.forEach(function (k) {
      var small = k.size < 256 * 1048576;
      var l = el('label', { cls: 'iw-disk' + (small ? ' dis' : '') }), r = el('input', { type: 'radio', name: 'vtdisk', value: k.name });
      r.disabled = small; if (k.name === cur && !small) r.checked = true;
      r.addEventListener('change', function () { vtPick(true); });
      l.appendChild(r); l.appendChild(diskIcon(k.kind));
      var t = el('span'), s = el('strong', { text: k.model + ' \u00b7 ' + fmt(k.size) });
      if (k.ventoy) s.appendChild(el('span', { cls: 'vt-badge', text: 'Ventoy' }));
      t.appendChild(s);
      t.appendChild(diskLines(k, [small ? 'Too small (Ventoy needs 256 MB)' : '']));
      l.appendChild(t); box.appendChild(l);
    });
    if (!disks.length) box.appendChild(el('div', { cls: 'muted', text: 'No drive can be used. Plug in a USB stick (the drive the Pi starts from is never offered).' }));
    vtPick(false);
  }
  function vtDisk() { return diskByName(($('vtDisks').querySelector('input:checked') || {}).value); }
  async function vtPick(changed) {
    var k = vtDisk(), info = $('vtDiskInfo');
    VT.disk = k ? k.name : null;
    if (k && (changed || VT.was[k.name] !== k.ventoy)) { document.querySelector('input[name="vtact"][value="' + (k.ventoy ? 'update' : 'install') + '"]').checked = true; }
    if (k) VT.was[k.name] = k.ventoy;                         // (a stick that just got Ventoy switches to Update)
    if (!k) { info.hidden = true; vtCheck(); return; }
    var c = VT.check[k.name];
    if (k.ventoy && adminLeft() && VT.info && VT.info.installed && (!c || c.fp !== k.fp)) {
      VT.check[k.name] = c = { fp: k.fp, loading: true };
      api('ventoy/disk?dev=' + encodeURIComponent(k.name)).then(function (d) {
        VT.check[k.name] = d.status === 200 ? { fp: k.fp, v: d.known ? d.ventoy : undefined } : { fp: k.fp, err: d.error };
        if (VT.disk === k.name) vtPick(false);
      });
    }
    info.hidden = !k.ventoy; info.textContent = '';
    if (k.ventoy) {
      var v = c && c.v;
      info.textContent = c && c.loading ? 'Reading the Ventoy version on ' + k.name + '\u2026'
        : v ? '' : c && c.err ? c.err : 'This looks like a Ventoy stick. ' + (adminLeft() ? '' : 'Unlock admin to see its version.');
      if (v && !(c && c.loading)) info.appendChild(kvList([['Ventoy on it', v.version], ['Partition table', v.gpt ? 'GPT' : 'MBR'], ['Secure Boot', v.secure ? 'on' : 'off'],
        ['Update', VT.info && VT.info.installed ? (v.version !== VT.info.installed ? 'brings it to ' + VT.info.installed : 'not needed, it\u2019s up to date') : null]]));
    }
    vtCheck();
  }
  function vtAct() { return (document.querySelector('input[name="vtact"]:checked') || {}).value; }
  function vtCheck() {
    var k = vtDisk(), act = vtAct(), i = VT.info, busy = !!(VT.job && VT.job.state === 'running');
    var upd = document.querySelector('input[name="vtact"][value="update"]');
    upd.disabled = !(k && k.ventoy); upd.parentNode.classList.toggle('off', upd.disabled);
    if (upd.disabled && act === 'update') { document.querySelector('input[name="vtact"][value="install"]').checked = true; act = 'install'; }
    rich($('vtActHint'), act === 'update' ? 'Replaces only Ventoy\u2019s own boot files. Your ISO files and everything else on the stick stay. The partition style and Secure Boot setting stay as they are.'
      : W('Erases the whole stick') + ' and makes two partitions: a big exFAT one for your ISO files, and a small VTOYEFI one Ventoy starts from.');
    $('vtInstOpts').hidden = act !== 'install';
    var style = (document.querySelector('input[name="vtstyle"]:checked') || {}).value;
    $('vtStyleHint').textContent = VT_STYLE[style] || '';
    $('vtStart').textContent = act === 'update' ? 'Update Ventoy' : 'Install Ventoy';
    $('vtStart').classList.toggle('danger-btn', act === 'install');
    $('vtStart').disabled = !(k && i && i.supported && i.installed) || busy;
  }
  ['vtact', 'vtstyle'].forEach(function (n) { Array.prototype.forEach.call(document.querySelectorAll('input[name="' + n + '"]'), function (r) { r.addEventListener('change', vtCheck); }); });
  $('vtStart').addEventListener('click', async function () {
    var k = vtDisk(), act = vtAct();
    if (!k || !VT.info || !VT.info.installed) return;
    var label = $('vtLabel').value.trim() || 'Ventoy', reserve = Math.max(0, parseInt($('vtReserve').value, 10) || 0);
    if (act === 'install' && !/^[A-Za-z0-9_-]{1,15}$/.test(label)) { flash('error', 'The partition name can have up to 15 letters, digits, - or _ (no spaces).'); $('vtLabel').focus(); return; }
    if (!(await needAdmin())) return;
    k = diskByName(k.name);
    if (!k || k.protect) { flash('error', 'That drive can\u2019t be changed.'); vtRender(); return; }
    var gpt = (document.querySelector('input[name="vtstyle"]:checked') || {}).value === 'gpt', secure = $('vtSecure').checked;
    var ok = act === 'install'
      ? await dop({ title: 'Install Ventoy ' + VT.info.installed + ' on ' + k.model + '?', confirm: k.name, danger: true, ok: 'Erase and install',
          warn: warnText(k, W('EVERYTHING on ' + k.name + ' (' + fmt(k.size) + (k.parts.length ? ': ' + k.parts.map(partName).join(', ') : '') + ') is erased.') + ' ' +
            'It gets ' + (gpt ? 'GPT' : 'MBR') + ', Secure Boot ' + (secure ? 'on' : 'off') + ', an exFAT partition called \u201c' + label + '\u201d' + (reserve ? ' and ' + reserve + ' MiB left free at the end' : '') + '.') })
      : await dop({ title: 'Update Ventoy on ' + k.model + '?', confirm: k.name, danger: false, ok: 'Update',
          warn: warnText(k, W('Ventoy\u2019s boot files on ' + k.name + ' are replaced with version ' + VT.info.installed + '.') + ' Your ISO files stay.') });
    if (!ok) return;
    var d = await api('ventoy/start', { dev: k.name, fp: k.fp, confirm: k.name, mode: act, gpt: gpt, secure: secure, label: label, reserve: reserve });
    if (d.status !== 200) { if (d.status !== 401) errorFlash(d); if (d.refresh) { await driveLoad(); driveRender(); } return; }
    delete VT.check[k.name];
    VT.job = d; vtJobPaint(); vtPoll();
  });
  function vtPoll() {
    clearTimeout(VT.timer);
    if (!VT.job || VT.job.state !== 'running') return;
    VT.timer = setTimeout(async function () {
      var d = await api('image/status?id=' + VT.job.id);
      if (d.status === 200) { VT.job = d; vtJobPaint(); if (d.state !== 'running') { delete VT.check[d.dev]; await driveLoad(); driveRender(); } }
      vtPoll();
    }, document.hidden || DV.view !== 'ventoy' ? 4000 : 1000);
  }
  var VT_PH = ['starting', 'checking', 'partitioning', 'formatting', 'writing', 'syncing', 'finishing', 'verifying'];
  var VT_PHN = { starting: 'Starting', checking: 'Reading', partitioning: 'Partitioning', formatting: 'Formatting', writing: 'Writing Ventoy to', syncing: 'Saving to', finishing: 'Finishing', verifying: 'Checking' };
  function vtJobPaint() {
    var j = VT.job; $('vtJob').hidden = !j; if (!j) return;
    var i = Math.max(0, VT_PH.indexOf(j.phase)), pct = j.state === 'done' ? 100 : Math.round(100 * (i + 0.5) / VT_PH.length);
    var what = j.mode === 'update' ? 'Update' : 'Install';
    $('vtPhase').textContent = j.state === 'running' ? (VT_PHN[j.phase] || j.phase) + ' ' + j.dev + '\u2026'
      : j.state === 'done' ? (j.mode === 'update' ? 'Updated: ' + j.dev + ' has Ventoy ' + j.version + '.' : 'Done: ' + j.dev + ' is a Ventoy ' + j.version + ' stick.') : what + ' failed';
    $('vtPct').textContent = j.state === 'running' ? pct + '%' : '';
    $('vtBar').style.width = (j.state === 'error' ? 0 : pct) + '%';
    var st = [];
    if (j.state === 'done') { st.push('Partition table: ' + (j.gpt ? 'GPT' : 'MBR')); st.push('Secure Boot: ' + (j.secure ? 'on' : 'off')); if (j.before && j.mode === 'update') st.push('Was: Ventoy ' + j.before); }
    if (j.error) st.push(j.error);
    $('vtStats').textContent = st.join('\n');
    var nx = $('vtNext'); nx.hidden = j.state !== 'done'; nx.textContent = '';
    if (j.state === 'done') {
      nx.appendChild(document.createTextNode('Next: copy .iso files onto the stick\u2019s big exFAT partition. Mount it in Storage, then open it in Files and upload or move the ISOs there. Start a PC from the stick and Ventoy shows a menu of them.'));
      var b = el('button', { type: 'button', cls: 'btn small', text: 'Open Storage' }); b.addEventListener('click', function () { location.hash = '#storage'; });
      nx.appendChild(el('br')); nx.appendChild(b);
    }
    $('vtLog').textContent = j.log || '(nothing yet)';
    vtCheck();
    actImage(j);
  }

  // ---------------------------------------------------------------- terminal (reads only while the tab is open)
  var TM = { list: [], cur: null, lib: null, active: false, ctrl: false, info: null, font: +localStorage.getItem('pfm.tfont') || 14, openHere: null };
  function loadAsset(tag, url) {
    return new Promise(function (ok, bad) {
      var e = document.createElement(tag);
      if (tag === 'link') { e.rel = 'stylesheet'; e.href = url; } else { e.src = url; }
      e.onload = ok; e.onerror = function () { bad(new Error('Couldn\u2019t load ' + url)); };
      document.head.appendChild(e);
    });
  }
  function termLib() {
    if (!TM.lib) {
      // xterm.js adds <style> elements for its colours and sizes; the page only allows them with this page's nonce
      var nonce = (document.querySelector('meta[name="pfm-nonce"]') || {}).content || '', ce = document.createElement;
      document.createElement = function (t, o) { var e = ce.call(document, t, o); if (String(t).toLowerCase() === 'style') e.nonce = nonce; return e; };
      TM.lib = Promise.all([loadAsset('link', 'vendor/xterm.css?v=6.0.0'), loadAsset('script', 'vendor/xterm.js?v=6.0.0')])
        .then(function () { return loadAsset('script', 'vendor/addon-fit.js?v=0.11.0'); })
        .then(function () { return termGpu() ? loadAsset('script', 'vendor/addon-webgl.js?v=0.19.0').catch(function () {}) : null; })
        .catch(function (e) { TM.lib = null; throw e; });
    }
    return TM.lib;
  }
  // On a computer the terminal draws with the graphics card (WebGL): much smoother than the normal
  // drawing, which is slow in Firefox especially. Phones and tablets keep the normal drawing, which
  // their finger scrolling is built around. If WebGL isn't there or stops, it falls back by itself.
  function termGpu() {
    try {
      if (localStorage.getItem('pfm.termGpu') === 'off') return false;      // a way out if a graphics driver misdraws it
      // a touch screen anywhere (an iPad with a trackpad or keyboard reports a fine pointer) keeps the normal drawing
      if (!matchMedia('(pointer: fine)').matches || matchMedia('(any-pointer: coarse)').matches || navigator.maxTouchPoints > 0) return false;
      return !!document.createElement('canvas').getContext('webgl2');
    } catch (e) { return false; }
  }
  function termWebgl(t) {
    if (!window.WebglAddon || !termGpu()) return;
    try {
      var g = new window.WebglAddon.WebglAddon();
      g.onContextLoss(function () { try { g.dispose(); } catch (e) {} t.gpu = null; });
      t.x.loadAddon(g); t.gpu = g;
    } catch (e) { t.gpu = null; }
  }
  function termApi(ep) {     // GETs of terminal data also carry the security token
    return fetch('api/' + ep, { credentials: 'same-origin', headers: { 'X-PFM-CSRF': S.csrf } }).then(parse);
  }
  async function termShow() {
    TM.active = true;
    try { await termLib(); } catch (e) { $('termEmpty').textContent = e.message; return; }
    if (!TM.active) return;
    var d = await termApi('term');
    if (d.status !== 200) {
      $('termEmpty').hidden = false;
      $('termEmpty').textContent = d.off ? 'The terminal is turned off on this Pi (set "terminal": true in config.json and restart the service).' : (d.error || 'The terminal isn\u2019t available.');
      if (d.status === 401 && d.login) showLogin('Your session ended. Please sign in again.');
      return;
    }
    TM.info = d;
    d.terms.forEach(function (x) { if (!termById(x.id)) termAdd(x); });
    TM.list.slice().forEach(function (t) { if (!d.terms.some(function (x) { return x.id === t.id; })) termDrop(t); });
    if (TM.openHere !== null) { var here = TM.openHere; TM.openHere = null; termOpenFail(await termOpen(false, here)); return; }
    if (!TM.list.length) { termOpenFail(await termOpen(false)); return; }          // starts in your home folder, like SSH
    termSelect(TM.cur && TM.list.indexOf(TM.cur) >= 0 ? TM.cur : TM.list[TM.list.length - 1]);
  }
  function termOpenFail(d) {      // nothing open and a new one was refused (e.g. too many terminals): say so instead of "Loading"
    if (d && d.status !== 200 && !TM.list.length) { $('termEmpty').hidden = false; $('termEmpty').textContent = d.error || 'The terminal couldn\u2019t start.'; }
  }
  function termHide() {
    TM.active = false;
    TM.list.forEach(function (t) { if (t.ctl) t.ctl.abort(); });
  }
  function termById(id) { return TM.list.filter(function (t) { return t.id === id; })[0]; }
  function termAdd(x) {
    var pane = el('div', { cls: 'term-pane' }); pane.hidden = true; $('termWrap').appendChild(pane);
    var xt = new window.Terminal({ fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Consolas, "DejaVu Sans Mono", "Liberation Mono", monospace',
      fontSize: TM.font, cursorBlink: true, scrollback: 5000, macOptionIsMeta: true, allowTransparency: false,
      theme: { background: '#0b0d12', foreground: '#d8dee9', cursor: '#7aa2f7', cursorAccent: '#0b0d12', selectionBackground: 'rgba(122,162,247,.35)',
        black: '#1d2129', red: '#f7768e', green: '#9ece6a', yellow: '#e0af68', blue: '#7aa2f7', magenta: '#bb9af7', cyan: '#7dcfff', white: '#c0caf5',
        brightBlack: '#565f89', brightRed: '#ff8ea0', brightGreen: '#b4e58a', brightYellow: '#f0c584', brightBlue: '#94b6ff', brightMagenta: '#cdb2ff', brightCyan: '#a4ddff', brightWhite: '#e6ebff' } });
    var fit = new window.FitAddon.FitAddon(); xt.loadAddon(fit);
    var t = { id: x.id, n: x.n, root: x.root, alive: x.alive, off: 0, x: xt, fit: fit, pane: pane, q: '', sending: false, ctl: null, looping: false, cols: x.cols, rows: x.rows };
    xt.open(pane);
    termWebgl(t);
    xt.onData(function (s) { termSend(t, termCtrl(s)); });
    xt.onBinary(function (s) { termSend(t, s); });
    termTouch(t);
    TM.list.push(t);
    termTabs();
    return t;
  }
  // Finger scrolling. xterm.js 6 barely scrolls on touch (iPhone/iPad Safari especially), so the terminal
  // handles it itself: drag to scroll the history (with momentum, like a normal page); in full-screen
  // programs (less, nano, htop, man) a drag sends arrow keys instead, as a mouse wheel would. A tap still
  // opens the keyboard. A "jump to the bottom" button shows while you're scrolled up.
  function termTouch(t) {
    var pane = t.pane, xt = t.x, y0 = 0, last = 0, acc = 0, moved = false, samples = [], raf = 0;
    var down = el('button', { type: 'button', cls: 'term-bottom', text: '\u2193' }); down.hidden = true;
    down.setAttribute('aria-label', 'Jump to the newest output'); down.title = 'Jump to the newest output';
    down.addEventListener('click', function () { xt.scrollToBottom(); down.hidden = true; });
    pane.appendChild(down);
    function atBottom() { var b = xt.buffer.active; return b.viewportY >= b.baseY; }
    xt.onScroll(function () { down.hidden = atBottom(); });
    xt.onWriteParsed(function () { if (down.hidden === false && atBottom()) down.hidden = true; });
    function lineH() { return Math.max(8, (pane.querySelector('.xterm-screen') || pane).clientHeight / Math.max(1, xt.rows)); }
    function step(lines) {
      if (!lines) return;
      if (xt.buffer.active.type === 'alternate') {              // full-screen program: arrows, like a wheel
        var app = xt.modes && xt.modes.applicationCursorKeysMode, k = lines < 0 ? (app ? '\x1bOA' : '\x1b[A') : (app ? '\x1bOB' : '\x1b[B');
        termSend(t, new Array(Math.min(Math.abs(lines), 50) + 1).join(k));
      } else xt.scrollLines(lines);
    }
    function stop() { if (raf) cancelAnimationFrame(raf); raf = 0; }
    pane.addEventListener('touchstart', function (ev) {
      stop();
      if (ev.touches.length !== 1) return;
      y0 = last = ev.touches[0].clientY; acc = 0; moved = false; samples = [[Date.now(), last]];
    }, { passive: true, capture: true });
    pane.addEventListener('touchmove', function (ev) {
      if (ev.touches.length !== 1) return;
      var y = ev.touches[0].clientY;
      if (!moved && Math.abs(y - y0) < 8) return;                 // still a tap
      moved = true;
      ev.preventDefault(); ev.stopPropagation();                  // ours, not the page's or xterm's
      acc += last - y; last = y;
      samples.push([Date.now(), y]); if (samples.length > 6) samples.shift();
      var h = lineH(), n = acc > 0 ? Math.floor(acc / h) : Math.ceil(acc / h);
      if (n) { acc -= n * h; step(n); }
    }, { passive: false, capture: true });
    pane.addEventListener('touchend', function (ev) {
      if (!moved) return;
      ev.stopPropagation();
      var a = samples[0], b = samples[samples.length - 1], dt = b[0] - a[0];
      if (dt <= 0 || Date.now() - b[0] > 80 || xt.buffer.active.type === 'alternate') return;
      var v = (a[1] - b[1]) / dt, h = lineH(), rest = 0, prev = performance.now();   // px per ms; flick = keep going, slowing down
      (function glide(now) {
        var ms = Math.min(50, now - prev); prev = now;
        rest += v * ms; v *= Math.pow(0.995, ms);
        var n = rest > 0 ? Math.floor(rest / h) : Math.ceil(rest / h);
        if (n) { rest -= n * h; xt.scrollLines(n); }
        if (Math.abs(v) > 0.02 && !(v > 0 && atBottom()) && !(v < 0 && xt.buffer.active.viewportY === 0)) raf = requestAnimationFrame(glide); else raf = 0;
      })(prev);
    }, { capture: true });
  }
  function termDrop(t) {
    if (t.ctl) t.ctl.abort();
    t.x.dispose(); t.pane.remove();
    TM.list.splice(TM.list.indexOf(t), 1);
    if (TM.cur === t) TM.cur = null;
    termTabs();
  }
  function termTabs() {
    var box = $('termTabs'); box.textContent = '';
    TM.list.forEach(function (t) {
      var b = el('button', { type: 'button', cls: 'term-tab' + (t === TM.cur ? ' on' : '') + (t.root ? ' root' : '') + (t.alive ? '' : ' ended') });
      b.setAttribute('role', 'tab'); b.setAttribute('aria-selected', t === TM.cur);
      b.appendChild(el('span', { cls: 'dot' }));
      b.appendChild(el('span', { text: (t.root ? 'root' : ((TM.info && TM.info.user) || 'shell')) + ' ' + t.n + (t.alive ? '' : ' (ended)') }));
      var x = el('span', { cls: 'x', text: '\u00d7' }); x.setAttribute('role', 'button'); x.setAttribute('aria-label', 'Close terminal ' + t.n); x.title = 'Close';
      x.addEventListener('click', function (ev) { ev.stopPropagation(); termClose(t); });
      b.appendChild(x);
      b.addEventListener('click', function () { termSelect(t); });
      box.appendChild(b);
    });
    $('termEmpty').hidden = TM.list.length > 0;
    if (!TM.list.length) $('termEmpty').textContent = 'No terminal open. Press New terminal.';
    $('termRoot').hidden = !(TM.info && TM.info.rootAvailable);
    $('termRoot').textContent = adminLeft() ? 'Root terminal' : 'Root terminal (admin)';
    termPaint();
  }
  function termPaint() {
    var t = TM.cur, ban = $('termBanner'), btns = $('termBannerBtns');
    $('termWrap').classList.toggle('root', !!(t && t.root));
    btns.textContent = '';
    var msg = '';
    if (t && !t.alive) {
      msg = 'This terminal has ended.';
      btns.appendChild(el('button', { type: 'button', cls: 'btn small ghost', text: 'Close it' })).addEventListener('click', function () { termClose(t); });
      btns.appendChild(el('button', { type: 'button', cls: 'btn small', text: 'New terminal' })).addEventListener('click', function () { termOpen(t.root); });
    } else if (t && t.root && !adminLeft()) {
      msg = 'Admin mode has ended, so this root terminal is view-only. Anything running in it carries on.';
      btns.appendChild(el('button', { type: 'button', cls: 'btn small', text: 'Unlock admin to type' })).addEventListener('click', async function () { await unlockAdmin(); termPaint(); if (TM.cur) TM.cur.x.focus(); });
    }
    ban.hidden = !msg; $('termBannerText').textContent = msg;
    var who = t ? (t.root ? 'root' : (TM.info && TM.info.user) || 'your user') : '';
    $('termHint').textContent = !t ? '' : (t.root
      ? 'Runs as root: every command has full control of the Pi. You can type only while admin mode is unlocked. '
      : 'Runs as ' + who + ' on ' + ((TM.info && TM.info.host) || 'the Pi') + '. ') +
      'Closes after 30 minutes with nothing typed or printed, or 10 minutes after you leave this page. Signing out closes it.';
  }
  function termSelect(t) {
    TM.cur = t;
    TM.list.forEach(function (x) { x.pane.hidden = x !== t; });
    termTabs();
    termFit();
    t.x.focus();
    termLoop(t);
  }
  var fitTimer = null;
  function termFit() {
    var t = TM.cur; if (!t || $('term').hidden) return;
    try { t.fit.fit(); } catch (e) { return; }
    if (t.alive && (t.x.cols !== t.cols || t.x.rows !== t.rows)) {
      t.cols = t.x.cols; t.rows = t.x.rows;
      clearTimeout(fitTimer);
      fitTimer = setTimeout(function () { api('term/resize', { id: t.id, cols: t.cols, rows: t.rows }); }, 150);
    }
  }
  if (window.ResizeObserver) new ResizeObserver(function () { termFit(); }).observe($('termWrap'));
  else window.addEventListener('resize', termFit);
  async function termLoop(t) {
    if (t.looping) return;
    t.looping = true;
    var fails = 0;
    while (TM.active && TM.cur === t && t.alive && S.csrf) {
      t.ctl = new AbortController();
      try {
        var r = await fetch('api/term/read?id=' + t.id + '&from=' + t.off, { credentials: 'same-origin', headers: { 'X-PFM-CSRF': S.csrf }, signal: t.ctl.signal });
        if (r.status === 401) { showLogin('Your session ended. Please sign in again.'); break; }
        if (r.status === 404) { t.alive = false; t.x.write('\r\n\x1b[2m[This terminal has closed]\x1b[0m\r\n'); termTabs(); break; }
        if (!r.ok) throw new Error('HTTP ' + r.status);
        var b = new Uint8Array(await r.arrayBuffer());
        if (+r.headers.get('X-PFM-Skipped')) t.x.write('\r\n\x1b[2m[... older output was dropped ...]\x1b[0m\r\n');
        if (b.length) t.x.write(b);
        t.off = +r.headers.get('X-PFM-Next') || t.off;
        var alive = r.headers.get('X-PFM-Alive') === '1';
        if (alive !== t.alive) { t.alive = alive; termTabs(); }
        fails = 0;
      } catch (e) {
        if (e.name === 'AbortError') break;
        await new Promise(function (ok) { setTimeout(ok, Math.min(10000, 1000 * Math.pow(2, fails++))); });
      }
    }
    t.looping = false;
  }
  function termCtrl(s) {                         // the on-screen Ctrl key turns the next letter into Ctrl+letter
    if (!TM.ctrl || s.length !== 1) return s;
    TM.ctrl = false; $('termCtrl').setAttribute('aria-pressed', 'false');
    var c = s.toUpperCase().charCodeAt(0);
    if (c >= 64 && c <= 95) return String.fromCharCode(c - 64);
    if (s === ' ') return '\x00';
    return s;
  }
  async function termSend(t, s) {
    if (!t.alive) return;
    if (t.root && !adminLeft()) { termPaint(); return; }
    t.q += s;
    if (t.sending) return;
    t.sending = true;
    while (t.q) {
      var data = t.q; t.q = '';
      var d = await api('term/write', { id: t.id, data: data });
      if (d.status === 403 && d.viewOnly) { S.admin = 0; paintAdmin(); termPaint(); t.q = ''; break; }
      if (d.status === 404 || d.status === 409) { t.alive = false; termTabs(); t.q = ''; break; }
      if (d.status !== 200) { if (d.status !== 401) flash('error', d.error || 'Typing failed.'); t.q = ''; break; }
    }
    t.sending = false;
  }
  async function termOpen(root, here) {
    if (root && !adminLeft()) {
      await unlockAdmin();
      if (!adminLeft()) return;
    }
    await termLib();
    var size = TM.cur ? { cols: TM.cur.x.cols, rows: TM.cur.x.rows } : { cols: 100, rows: 30 };
    // only "Open a terminal here" (Files) passes a folder; otherwise the shell starts in its user's home folder
    var d = await api('term/open', { root: !!root, p: typeof here === 'string' ? here : null, cols: size.cols, rows: size.rows });
    if (d.status !== 200) { if (d.status !== 401) errorFlash(d); return d; }
    if (!TM.info) { var i = await termApi('term'); if (i.status === 200) TM.info = i; }
    termSelect(termAdd(d));
    return d;
  }
  async function termClose(t) {
    if (t.alive && !(await ask({ title: 'Close ' + (t.root ? 'root' : '') + ' terminal ' + t.n + '?', danger: true, input: false, ok: 'Close',
      text: W('Anything still running in it will be stopped.') }))) return;
    var d = await api('term/close', { id: t.id });
    if (d.status !== 200 && d.status !== 404) { if (d.status !== 401) errorFlash(d); return; }
    var i = TM.list.indexOf(t);
    termDrop(t);
    if (TM.list.length) termSelect(TM.list[Math.max(0, i - 1)]);
  }
  $('termNew').addEventListener('click', function () { termOpen(false); });
  $('termRoot').addEventListener('click', function () { termOpen(true); });
  $('termMore').addEventListener('click', function () {
    var t = TM.cur;
    openMenu($('termMore'), 'Terminal', [
      { label: 'Bigger text', hint: (TM.font + 1) + 'px', fn: function () { termFont(1); } },
      { label: 'Smaller text', hint: (TM.font - 1) + 'px', fn: function () { termFont(-1); } },
      { label: 'Clear the scrollback', fn: function () { if (t) { t.x.clear(); t.x.focus(); } } },
      { label: 'Paste', fn: async function () {
        if (!t) return;
        try { var txt = await navigator.clipboard.readText(); if (txt) termSend(t, txt); } catch (e) { flash('error', 'The browser didn\u2019t allow reading the clipboard. Long-press in the terminal (or Ctrl+Shift+V) to paste.'); }
      } },
      '-',
      { label: 'Close this terminal', danger: true, fn: function () { if (t) termClose(t); } }
    ]);
  });
  function termFont(n) {
    TM.font = Math.max(9, Math.min(24, TM.font + n)); localStorage.setItem('pfm.tfont', TM.font);
    TM.list.forEach(function (t) { t.x.options.fontSize = TM.font; });
    termFit();
  }
  var KEYS = { esc: '\x1b', tab: '\t', '^c': '\x03', left: '\x1b[D', up: '\x1b[A', down: '\x1b[B', right: '\x1b[C' };
  Array.prototype.forEach.call(document.querySelectorAll('#termKeys button'), function (b) {
    b.addEventListener('pointerdown', function (ev) { ev.preventDefault(); });     // keep the keyboard open
    b.addEventListener('click', function () {
      var k = b.getAttribute('data-k'), t = TM.cur;
      if (k === 'ctrl') { TM.ctrl = !TM.ctrl; b.setAttribute('aria-pressed', String(TM.ctrl)); if (t) t.x.focus(); return; }
      if (!t) return;
      termSend(t, termCtrl(KEYS[k] || k)); t.x.focus();
    });
  });

  // ---------------------------------------------------------------- processes (polls only while open)
  function procStart() {
    if (S.pr.timer) return;
    if (S.pr.view === 'svcs') { if (S.pr.svc) paintSvcs(); else $('procSum').textContent = 'Loading\u2026'; svcTick(true); }
    else { if (S.pr.data) paintProcs(); procTick(); }
    S.pr.timer = setInterval(procTick, 3000);
  }
  function procStop() { if (S.pr.timer) { clearInterval(S.pr.timer); S.pr.timer = null; } }
  function procTick() {
    if (document.hidden || !S.csrf || S.pr.paused || S.view !== 'procs' || menuFrom) return;
    if (S.pr.view === 'svcs') { svcTick(); return; }
    api('procs').then(function (d) { if (d.status === 200) { S.pr.data = d; paintProcs(); } else if (d.status !== 401) errorFlash(d); });
  }
  var svcN = 0;
  function svcTick(force) {                                   // services change rarely: every other tick (6 s)
    if (!force && svcN++ % 2) return;
    api('services').then(function (d) {
      if (d.status === 200) { S.pr.svc = d; paintSvcs(); }
      else if (d.status !== 401) { $('procSum').textContent = d.error || 'Services are not available.'; $('svcRows').textContent = ''; }
    });
  }
  var pvQ = { procs: '', svcs: '' };                           // Processes and Services are two tabs on one page; each keeps its own filter text
  function setPv(v) {
    if (S.pr.view !== v) { pvQ[S.pr.view] = $('procFilter').value; $('procFilter').value = pvQ[v] || ''; }
    S.pr.view = v;
    $('procHead').textContent = v === 'procs' ? 'Processes' : 'Services';
    $('procFilter').setAttribute('aria-label', v === 'procs' ? 'Filter processes' : 'Filter services');
    Array.prototype.forEach.call(document.querySelectorAll('.pv-procs'), function (e) { e.hidden = v !== 'procs'; });
    Array.prototype.forEach.call(document.querySelectorAll('.pv-svcs'), function (e) { e.hidden = v !== 'svcs'; });
    $('procFilter').placeholder = v === 'procs' ? 'Filter by name, command or user' : 'Filter services';
    $('procHint').textContent = v === 'procs' ? 'Updates every 3 seconds while this tab is open. CPU: 100% = one whole core.'
      : 'Updates every 6 seconds. Restarting, stopping and starting need admin unlock.';
    if (S.view !== 'procs') return;                            // route() opens the page next, which polls
    if (v === 'procs') { if (S.pr.data) paintProcs(); else $('procSum').textContent = ''; procTick(); }
    else { if (S.pr.svc) paintSvcs(); else $('procSum').textContent = 'Loading…'; svcTick(true); }
  }
  // services list: a Filter menu with tick boxes, any mix of Running / Stopped / Failed / Ran and finished (All = every one); remembered
  var SVC_KINDS = ['run', 'stopped', 'failed', 'done'], SVC_NAMES = { run: 'Running', stopped: 'Stopped', failed: 'Failed', done: 'Ran and finished' }, svcOn = { run: true };
  try { var sv = JSON.parse(localStorage.getItem('pfm-svc-filter') || 'null'); if (sv && typeof sv === 'object') svcOn = sv; } catch (e) { /* keep the default */ }
  function svcAllOn() { return SVC_KINDS.every(function (k) { return svcOn[k]; }); }
  function svcSet() {
    try { localStorage.setItem('pfm-svc-filter', JSON.stringify(svcOn)); } catch (e) { /* private mode */ }
    svcBtnPaint(); paintSvcs();
  }
  function svcBtnPaint() {
    var on = SVC_KINDS.filter(function (k) { return svcOn[k]; });
    var two = on.length === 2 ? SVC_NAMES[on[0]] + ' + ' + SVC_NAMES[on[1]] : '';
    var txt = svcAllOn() ? 'All' : on.length === 1 ? SVC_NAMES[on[0]] : two && two.length <= 20 ? two : on.length ? on.length + ' groups' : 'None';
    $('svcFiltWhat').textContent = svcAllOn() ? 'Showing: All' : on.length ? 'Showing only: ' + txt : 'Showing: None';
    $('svcFilt').setAttribute('aria-label', 'Filter services: showing ' + (svcAllOn() ? 'all' : on.map(function (k) { return SVC_NAMES[k].toLowerCase(); }).join(', ') || 'none'));
  }
  $('svcFilt').addEventListener('click', function () {
    var n = (S.pr.svc && S.pr.svc.services) || [], c = { run: 0, stopped: 0, failed: 0, done: 0 };
    n.forEach(function (u) { c[svcKind(u)]++; });
    var items = SVC_KINDS.map(function (k) {
      return { label: SVC_NAMES[k], count: c[k], check: function () { return !!svcOn[k]; }, fn: function () { svcOn[k] = !svcOn[k]; svcSet(); } };
    });
    items.push('-', { label: 'All services', count: n.length, check: svcAllOn,
      fn: function () { var all = svcAllOn(); SVC_KINDS.forEach(function (x) { svcOn[x] = !all; }); if (all) svcOn.run = true; svcSet(); } });
    openMenu($('svcFilt'), 'Show services that are', items);
  });
  svcBtnPaint();
  function svcKind(u) {
    if (u.active === 'failed') return 'failed';
    if (u.active === 'active' && u.sub === 'exited') return 'done';           // a one-off job that ran and finished
    if (u.active === 'active' || /ing$/.test(u.active)) return 'run';         // running, starting, stopping, reloading
    return 'stopped';                                                          // stopped, or installed but not started
  }
  function svcState(u) {
    if (u.active === 'failed') return ['critical', 'Failed'];
    if (u.active === 'active' && u.sub === 'running') return ['good', 'Running'];
    if (u.active === 'active') return ['idle', u.sub === 'exited' ? 'Ran and finished' : 'Active (' + u.sub + ')'];
    if (/ing$/.test(u.active)) return ['warning', u.active.charAt(0).toUpperCase() + u.active.slice(1) + '…'];
    return ['idle', 'Stopped'];
  }
  var BOOT = { enabled: 'Yes', 'enabled-runtime': 'Yes (until reboot)', disabled: 'No', static: 'When needed', indirect: 'When needed',
    generated: 'Yes (generated)', masked: 'Blocked (masked)', instance: 'Yes', alias: 'Yes' };
  function paintSvcs() {
    var d = S.pr.svc; if (!d || S.pr.view !== 'svcs') return;
    var f = $('procFilter').value.trim().toLowerCase();
    var list = d.services, n = { run: 0, stopped: 0, failed: 0, done: 0 };
    list.forEach(function (u) { n[svcKind(u)]++; });
    $('procSum').textContent = list.length + ' services' + (n.failed ? ' · ' + n.failed + ' failed' : '');
    var rows = list.filter(function (u) {
      if (!svcOn[svcKind(u)]) return false;
      return !f || (u.unit + ' ' + u.desc).toLowerCase().indexOf(f) >= 0;
    });
    rows.sort(function (a, b) { return (b.active === 'failed') - (a.active === 'failed') || (a.unit < b.unit ? -1 : 1); });
    var tb = $('svcRows'); tb.textContent = '';
    if (!rows.length) tb.appendChild(el('tr', {}, [el('td', { colSpan: 4, cls: 'empty', text: 'No services match.' })]));
    rows.forEach(function (u) {
      var name = u.unit.replace(/\.service$/, ''), st = svcState(u);
      var mb = el('button', { type: 'button', cls: 'menubtn' }, [el('span', { cls: 'kebab' })]);
      mb.setAttribute('aria-haspopup', 'menu'); mb.setAttribute('aria-expanded', 'false'); mb.setAttribute('aria-label', 'Actions for ' + name);
      mb.addEventListener('click', function (ev) { ev.stopPropagation(); openMenu(mb, name, svcMenu(u, name)); });
      tb.appendChild(el('tr', {}, [
        el('td', {}, [el('div', { cls: 'sname', text: name }), u.desc ? el('div', { cls: 'sdesc', text: u.desc }) : null]),
        el('td', { cls: 'sstate' }, [el('span', { cls: 'chip ' + st[0] }, [el('i'), st[1]])]),
        el('td', { cls: 'sboot', text: BOOT[u.file] || u.file || '—' }),
        el('td', { cls: 'actions' }, [mb])]));
    });
    var none = !SVC_KINDS.some(function (k) { return svcOn[k]; });
    if (none) { tb.textContent = ''; tb.appendChild(el('tr', {}, [el('td', { colSpan: 4, cls: 'empty', text: 'Nothing picked. Use Filter to choose what to show.' })])); }
    var shown = SVC_KINDS.filter(function (k) { return svcOn[k]; }).map(function (k) { return SVC_NAMES[k].toLowerCase(); });
    $('procFoot').textContent = 'Showing ' + rows.length + ' of ' + list.length + ' services' + (svcAllOn() || none ? '.' : ': ' + shown.join(', ') + '.');
  }
  function svcMenu(u, name) {
    var on = u.active === 'active' || /ing$/.test(u.active);
    var items = [{ label: 'Status and recent log', fn: function () { svcStatus(u.unit, name); } }, '-',
      { label: 'Restart', fn: function () { svcDo(u.unit, name, 'restart'); } }];
    if (on) items.push({ label: 'Stop', danger: true, fn: function () { svcDo(u.unit, name, 'stop'); } });
    else items.push({ label: 'Start', fn: function () { svcDo(u.unit, name, 'start'); } });
    return items;
  }
  async function svcStatus(unit, name) {
    var d = await api('services/status?u=' + encodeURIComponent(unit));
    if (d.status !== 200) { if (d.status !== 401) errorFlash(d); return; }
    ask({ title: name, input: false, ok: 'Close', wide: true, info: true, pre: d.text, preLog: true,
      text: adminLeft() ? '' : 'Unlock admin to see every log line (without it, some lines may be hidden).' });
  }
  // Status and recent log, coloured like a terminal: the state green (running), red (failed) or amber (starting,
  // stopping), times and host names dimmed, and each log line red or amber when it reads like an error or a warning.
  // The text comes from other programs, so it's only ever added as text (never as HTML), with any colour codes and
  // control characters in it dropped first.
  function logClean(t) {
    return String(t || '').replace(/\x1b[\]P^_X][\s\S]*?(?:\x07|\x1b\\|$)/g, '').replace(/\x1b\[[0-?]*[ -\/]*[@-~]/g, '')
      .replace(/\r\n?/g, '\n').replace(/[\x00-\x08\x0b-\x1f\x7f-\x9f]/g, '');
  }
  var LOG_TIME = /^((?:[A-Z][a-z]{2} [ \d]\d \d\d:\d\d:\d\d(?:\.\d+)?)|(?:\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:[.,]\d+)?(?:Z|[+-]\d\d:?\d\d)?))( +)(\S+)( +)([^\s:\[]+(?:\[\d+\])?)(:)(.*)$/;
  var LOG_ERR = /\b(?:errors?|fail(?:ed|ure|s)?|fatal|crit(?:ical)?|panic|emerg(?:ency)?|denied|refused|segfault|exception|traceback|abort(?:ed)?|cannot|can't|couldn't|unable|core-dump|status=[1-9]\d*\/\w+|code=(?:killed|dumped))\b/i;
  var LOG_WARN = /\b(?:warn(?:ing)?s?|deprecated|timed out|timeout|retry(?:ing)?|ignoring|degraded|not found|unsupported)\b/i;
  var LOG_OK = /^\s*(?:Started|Finished|Reloaded|Listening on|Reached target)\b|\b(?:succeeded|status=0\/SUCCESS)\b/;
  function logLevel(t) { return LOG_ERR.test(t) ? 'lg-err' : LOG_WARN.test(t) ? 'lg-warn' : LOG_OK.test(t) ? 'lg-ok' : ''; }
  function logStateCls(st) {
    return st === 'active' ? 'lg-ok' : st === 'failed' ? 'lg-err' : /ing$/.test(st) ? 'lg-warn' : st === 'inactive' ? 'lg-dim' : '';
  }
  function logPaint(pre, text) {
    pre.textContent = '';
    var t = logClean(text), am = /^\s*Active:\s*([a-z-]+)/m.exec(t), state = logStateCls(am ? am[1] : ''), head = true;
    function add(cls, s) { if (s) pre.appendChild(cls ? el('span', { cls: cls, text: s }) : document.createTextNode(s)); }
    t.split('\n').forEach(function (ln, i) {
      if (i) add('', '\n');
      var m;
      if (!ln.trim()) { head = false; return add('', ln); }
      if (i === 0 && (m = /^([^\w\s(])( +)(\S+)(.*)$/.exec(ln))) {          // "● name.service - description"
        add(state || 'lg-dim', m[1]); add('', m[2]); add('lg-name', m[3]); add('', m[4]); return;
      }
      if ((m = LOG_TIME.exec(ln))) {                                         // "Dec 26 04:48:11 host prog[123]: message"
        head = false;
        add('lg-dim', m[1]); add('', m[2]); add('lg-dim', m[3]); add('', m[4]); add('lg-src', m[5]); add('lg-dim', m[6]);
        add(logLevel(m[7]), m[7]); return;
      }
      if (/^-- .* --$/.test(ln.trim()) || /^Hint:/.test(ln)) return add('lg-dim', ln);   // "-- Boot … --", "-- No entries --"
      if (/^Warning:/.test(ln)) return add('lg-warn', ln);
      if (head && (m = /^( *)([A-Z][A-Za-z ]{1,18}:)( +)(.*)$/.exec(ln))) {  // "     Active: active (running) since …"
        add('', m[1]); add('lg-dim', m[2]); add('', m[3]);
        var key = m[2], v = m[4], p;
        if (key === 'Active:' && (p = /^([a-z-]+)( \([^)]*\))?(.*)$/.exec(v))) { add(state, p[1] + (p[2] || '')); add('lg-dim', p[3]); return; }
        if (key === 'Loaded:' && (p = /^([a-z-]+)(.*)$/.exec(v))) { add(p[1] === 'loaded' ? '' : 'lg-err', p[1]); add('', p[2]); return; }
        if ((p = /^(.*?)(\(code=[^)]*\))(.*)$/.exec(v))) { add('', p[1]); add(/status=0\/SUCCESS|code=exited, status=0\b/.test(p[2]) ? 'lg-ok' : 'lg-err', p[2]); add('', p[3]); return; }
        return add('', v);
      }
      add(head ? '' : logLevel(ln), ln);                                     // the tree of processes, or a message's next line
    });
  }
  function words0(action, name) { return (action === 'restart' ? 'Restarting ' : action === 'stop' ? 'Stopping ' : 'Starting ') + name; }
  async function svcDo(unit, name, action) {
    if (!adminLeft()) {
      if (!S.adminAvailable) { flash('error', 'Restarting services needs admin unlock, which is turned off. Re-run setup to turn it on.'); return; }
      await unlockAdmin(true, words0(action, name));
      if (!adminLeft()) return;
    }
    var words = { restart: ['Restart ' + name + '?', 'Restart', 'Stops it and starts it again.'],
      stop: ['Stop ' + name + '?', 'Stop', W('It stays stopped until you start it again') + ' (or until the Pi reboots, if it starts at boot).'],
      start: ['Start ' + name + '?', 'Start', 'Starts it now.'] }[action];
    var ok = await ask({ title: words[0], text: words[2], input: false, ok: words[1], danger: action === 'stop' });
    if (!ok) return;
    var d = await api('services/action', { unit: unit, action: action });
    if (d.status === 200) { flash('ok', d.message); [1500, 4000, 8000].forEach(function (t) { setTimeout(function () { if (S.pr.view === 'svcs') svcTick(true); }, t); }); }
    else if (d.status !== 401) errorFlash(d);
  }
  document.addEventListener('visibilitychange', function () { if (!document.hidden && S.view === 'procs') procTick(); });
  $('procPause').addEventListener('click', function () {
    S.pr.paused = !S.pr.paused;
    $('procPause').setAttribute('aria-pressed', S.pr.paused ? 'true' : 'false');
    $('procPause').textContent = S.pr.paused ? 'Paused' : 'Pause';
    if (!S.pr.paused) procTick();
  });
  $('procFilter').addEventListener('input', function () { if (S.pr.view === 'svcs') paintSvcs(); else paintProcs(); });
  ['procMine', 'procKernel'].forEach(function (id) { $(id).addEventListener('change', paintProcs); });
  var HIGH_FIRST = ['cpu', 'rss', 'mix', 'started'];
  function setSort(k, desc) {
    S.pr.sort = k; S.pr.desc = desc;
    $('procSort').value = k;
    if ($('procSort').value !== k) $('procSort').selectedIndex = -1;      // a column that isn't in the list (state, started)
    try { localStorage.setItem('pfm.psort', JSON.stringify([k, desc])); } catch (x) {}
    $('procSort').selectedIndex = $('procSort').selectedIndex;            // repaint the Sort button (direction)
    paintProcs();
  }
  try { var ps = JSON.parse(localStorage.getItem('pfm.psort') || 'null'); if (ps) { S.pr.sort = ps[0]; S.pr.desc = !!ps[1]; } } catch (x) {}
  var SORT_COL = { state: 'State', started: 'Started' };
  pickSelect($('procSort'), { cls: 'btn small more', title: 'Sort by',
    text: function (x) { return 'Sort: ' + (x ? x.text : SORT_COL[S.pr.sort] || S.pr.sort) + (S.pr.desc !== (HIGH_FIRST.indexOf(S.pr.sort) >= 0) ? ', reversed' : ''); },
    extra: function () { return ['-', { label: 'Reverse order', check: function () { return S.pr.desc !== (HIGH_FIRST.indexOf(S.pr.sort) >= 0); },
      fn: function () { setSort(S.pr.sort, !S.pr.desc); } }]; } });
  $('procSort').value = S.pr.sort;
  $('procSort').addEventListener('change', function () { var k = $('procSort').value; setSort(k, HIGH_FIRST.indexOf(k) >= 0); });
  Array.prototype.forEach.call(document.querySelectorAll('.ptable .sort'), function (b) {
    b.addEventListener('click', function () {
      var k = b.getAttribute('data-k');
      setSort(k, S.pr.sort === k ? !S.pr.desc : HIGH_FIRST.indexOf(k) >= 0);
    });
  });
  function plabel(p) { return p.script ? p.name + ' ' + p.script : p.name; }
  function ago(t) {
    var s = Math.max(0, Date.now() / 1000 - t), n;
    if (s < 60) return 'just now';
    if (s < 3600) return Math.floor(s / 60) + ' min ago';
    if (s < 86400) { n = Math.floor(s / 3600); return n + (n === 1 ? ' hour ago' : ' hours ago'); }
    n = Math.floor(s / 86400); return n + (n === 1 ? ' day ago' : ' days ago');
  }
  function paintProcs() {
    var d = S.pr.data; if (!d || S.pr.view !== 'procs') return;
    var f = $('procFilter').value.trim().toLowerCase(), mine = $('procMine').checked, kern = $('procKernel').checked;
    var all = d.procs, running = all.filter(function (p) { return p.state === 'R'; }).length;
    var threads = all.reduce(function (a, p) { return a + p.threads; }, 0);
    $('procSum').textContent = all.length + ' processes · ' + threads + ' threads · ' + running + ' running · load ' + d.load.map(function (x) { return x.toFixed(2); }).join(' ');
    var rows = all.filter(function (p) {
      if (!kern && p.kernel) return false;
      if (mine && p.uid !== d.me) return false;
      return !f || (plabel(p) + ' ' + p.cmd + ' ' + p.user + ' ' + p.pid).toLowerCase().indexOf(f) >= 0;
    });
    var k = S.pr.sort, dir = S.pr.desc ? -1 : 1;
    function key(p) {
      if (k === 'name') return plabel(p);
      if (k === 'mix') return (p.cpu || 0) / (d.cores || 1) + (d.memTotal ? p.rss / d.memTotal * 100 : 0);   // share of all CPU + share of RAM
      return p[k];
    }
    rows.sort(function (a, b) {
      var x = key(a), y = key(b);
      if (x === null || x === undefined) x = -1; if (y === null || y === undefined) y = -1;
      if (typeof x === 'string') { x = x.toLowerCase(); y = String(y).toLowerCase(); }
      return x < y ? -dir : x > y ? dir : a.pid - b.pid;
    });
    Array.prototype.forEach.call(document.querySelectorAll('.ptable .sort'), function (b) {
      if (b.getAttribute('data-k') === k) b.setAttribute('aria-sort', S.pr.desc ? 'descending' : 'ascending'); else b.removeAttribute('aria-sort');
    });
    var tb = $('procRows'), shown = rows.slice(0, 300); tb.textContent = '';
    if (!shown.length) tb.appendChild(el('tr', {}, [el('td', { colSpan: 8, cls: 'empty', text: 'No processes match.' })]));
    shown.forEach(function (p) {
      var memPct = d.memTotal ? p.rss / d.memTotal * 100 : 0;
      var bar = el('span', { cls: 'bar' }, [el('i')]); bar.firstChild.style.width = Math.min(100, memPct).toFixed(1) + '%';
      var mb = el('button', { type: 'button', cls: 'menubtn' }, [el('span', { cls: 'kebab' })]);
      mb.setAttribute('aria-haspopup', 'menu'); mb.setAttribute('aria-expanded', 'false'); mb.setAttribute('aria-label', 'Actions for ' + p.name + ' (' + p.pid + ')');
      mb.addEventListener('click', function (ev) { ev.stopPropagation(); openMenu(mb, plabel(p) + ' · PID ' + p.pid, procMenu(p)); });
      tb.appendChild(el('tr', {}, [
        el('td', { cls: 'pn' }, [el('div', { cls: 'pname', text: plabel(p), title: p.cmd || p.name }), p.cmd ? el('div', { cls: 'pcmd', text: p.cmd }) : null,
          el('div', { cls: 'puser2', text: 'User ' + p.user + ', PID ' + p.pid })]),
        el('td', { cls: 'num ppid', text: String(p.pid) }),
        el('td', { cls: 'puser', text: p.user }),
        el('td', { cls: 'num pcpu' + (p.cpu >= 50 ? ' hot' : ''), text: p.cpu === null ? '…' : p.cpu.toFixed(1) + '%' }),
        el('td', { cls: 'num pmem' }, [fmt(p.rss), bar]),
        el('td', { cls: 'pstate', text: d.states[p.state] || p.state }),
        el('td', { cls: 'pstart', text: p.started ? ago(p.started) : '' }),
        el('td', { cls: 'actions' }, [mb])]));
    });
    $('procFoot').textContent = 'Showing ' + shown.length + ' of ' + rows.length + (rows.length !== all.length ? ' matching' : '') +
      ' · ' + d.cores + ' cores · ' + fmt(d.memTotal) + ' RAM' + (rows.length > 300 ? ' · filter to see the rest' : '');
  }
  function procMenu(p) {
    var items = [{ label: 'Show details', fn: function () {
      ask({ title: plabel(p) + ' (PID ' + p.pid + ')', input: false, ok: 'Close', info: true,
        text: 'User: ' + p.user + '\nParent PID: ' + p.ppid + '\nThreads: ' + p.threads + '\nNice: ' + p.nice +
          '\nMemory: ' + fmt(p.rss) + '\nState: ' + (S.pr.data.states[p.state] || p.state) + (p.started ? '\nStarted: ' + when(p.started) : '') + '\nCommand line:',
        pre: p.cmd || '(kernel thread)' });
    } }];
    if (!p.kernel) {
      items.push('-');
      items.push({ label: 'End process', hint: 'SIGTERM', fn: function () { endProc(p, 'term'); } });
      items.push({ label: 'Force kill', hint: 'SIGKILL', danger: true, fn: function () { endProc(p, 'kill'); } });
    }
    return items;
  }
  async function endProc(p, sig) {
    var ok = await ask({ title: sig === 'kill' ? 'Force kill ' + plabel(p) + '?' : 'End ' + plabel(p) + '?', input: false, danger: true,
      ok: sig === 'kill' ? 'Force kill' : 'End process',
      text: 'PID ' + p.pid + ', user ' + p.user + (p.cmd ? '\n' + p.cmd.slice(0, 200) : '') + '\n' +
        (sig === 'kill' ? W('Stops it immediately, without letting it save anything.') : 'Asks it to close normally.') +
        (p.uid !== S.pr.data.me ? ' It belongs to ' + p.user + ', so this needs admin mode.' : '') });
    if (!ok) return;
    var d = await api('procs/signal', { pid: p.pid, sig: sig });
    if (d.status === 200) { flash('ok', (sig === 'kill' ? 'Killed ' : 'Asked ') + p.name + ' (' + p.pid + ')' + (sig === 'kill' ? '.' : ' to close.')); setTimeout(procTick, 600); }
    else if (d.status !== 401) errorFlash(d);
  }

  // ---------------------------------------------------------------- dashboard
  function startPoll() { if (!S.poll) { tick(); S.poll = setInterval(tick, 2000); } }
  function stopPoll() { if (S.poll) { clearInterval(S.poll); S.poll = null; } }
  function tick() {
    if (document.hidden || !S.csrf) return;
    api('sysinfo').then(function (d) { if (d.status === 200) paintDash(d); }, function () {});   // (the Pi may be restarting)
  }
  document.addEventListener('visibilitychange', function () { if (!document.hidden && S.view === 'dash') tick(); });

  function push(a, v) { a.push(v); if (a.length > 90) a.shift(); }
  function spark(box, data, unit, digits) {
    box.textContent = '';
    var pts = data.filter(function (p) { return p.v !== null && p.v !== undefined; });
    if (pts.length < 2) { box.appendChild(el('span', { cls: 'sub', text: pts.length ? 'collecting…' : '' })); return; }
    var W = 300, H = 44, lo = Math.min.apply(null, pts.map(function (p) { return p.v; })), hi = Math.max.apply(null, pts.map(function (p) { return p.v; }));
    if (unit === '%') { lo = 0; hi = Math.max(hi, 10); } else { var pad = Math.max(1, (hi - lo) * 0.2); lo -= pad; hi += pad; }
    var n = pts.length, x = function (i) { return i * (W / (n - 1)); }, y = function (v) { return H - 3 - (v - lo) / (hi - lo || 1) * (H - 6); };
    var line = pts.map(function (p, i) { return x(i).toFixed(1) + ',' + y(p.v).toFixed(1); }).join(' ');
    var s = svg('svg', { viewBox: '0 0 ' + W + ' ' + H, preserveAspectRatio: 'none', role: 'img',
      'aria-label': 'Last ' + Math.round(pts.length * 2 / 60 * 10) / 10 + ' minutes, ' + lo.toFixed(0) + ' to ' + hi.toFixed(0) + unit });
    s.appendChild(svg('polygon', { 'class': 'area', points: x(0).toFixed(1) + ',' + H + ' ' + line + ' ' + W + ',' + H }));
    s.appendChild(svg('polyline', { 'class': 'line', points: line, 'vector-effect': 'non-scaling-stroke' }));
    var cross = svg('line', { 'class': 'cross', y1: 0, y2: H, 'vector-effect': 'non-scaling-stroke', visibility: 'hidden' });
    s.appendChild(cross);
    box.appendChild(s);
    var tip = el('div', { cls: 'tip', hidden: true }); box.appendChild(tip);
    function at(ev) {
      var r = s.getBoundingClientRect(), px = ((ev.touches ? ev.touches[0].clientX : ev.clientX) - r.left) / r.width * W;
      var i = Math.max(0, Math.min(n - 1, Math.round(px / (W / (n - 1)))));
      var p = pts[i], ago = Math.round((Date.now() - p.t) / 1000);
      cross.setAttribute('x1', x(i)); cross.setAttribute('x2', x(i)); cross.setAttribute('visibility', 'visible');
      tip.hidden = false; tip.textContent = p.v.toFixed(digits) + unit + ' · ' + (ago < 3 ? 'now' : ago + ' s ago');
      tip.style.left = (x(i) / W * 100) + '%';
    }
    function off() { cross.setAttribute('visibility', 'hidden'); tip.hidden = true; }
    s.addEventListener('mousemove', at); s.addEventListener('touchstart', at, { passive: true }); s.addEventListener('touchmove', at, { passive: true });
    s.addEventListener('mouseleave', off); s.addEventListener('touchend', off);
  }
  function meter(m, pct) {
    m.firstChild.style.width = Math.max(0, Math.min(100, pct)) + '%';
    m.classList.toggle('warning', pct >= 85 && pct < 95); m.classList.toggle('critical', pct >= 95);
  }
  function big(id, v, unit) { var e = $(id); e.textContent = v; if (unit) e.appendChild(el('small', { text: unit })); }
  function kv(dl, rows) {
    dl.textContent = '';
    rows.forEach(function (r) { if (r[1] !== null && r[1] !== undefined && r[1] !== '') { dl.appendChild(el('dt', { text: r[0] })); dl.appendChild(el('dd', { text: String(r[1]) })); } });
  }
  function tempStatus(t) {
    if (t >= 80) return ['critical', 'Throttling'];
    if (t >= 75) return ['serious', 'Hot'];
    if (t >= 60) return ['warning', 'Warm'];
    return ['good', 'Normal'];
  }
  function paintDash(d) {
    var now = Date.now();
    $('hostName').textContent = d.hostname; $('hostModel').textContent = d.model;
    document.title = d.hostname + ' · Pi-Manager';
    push(S.hist.cpu, { t: now, v: d.cpu }); push(S.hist.temp, { t: now, v: d.tempC });

    big('cpuVal', d.cpu === null ? '–' : d.cpu.toFixed(0), d.cpu === null ? '' : '%');
    $('cpuFreq').textContent = d.freqMHz ? (d.freqMHz >= 1000 ? (d.freqMHz / 1000).toFixed(2) + ' GHz' : d.freqMHz + ' MHz') : d.cores + ' cores';
    spark($('cpuSpark'), S.hist.cpu, '%', 0);

    var chip = $('tempChip');
    if (d.tempC === null) { big('tempVal', '–'); chip.hidden = true; $('tempSpark').textContent = ''; $('tempSpark').appendChild(el('span', { cls: 'sub', text: 'No temperature sensor found.' })); }
    else {
      big('tempVal', d.tempC.toFixed(1), '°C');
      var st = tempStatus(d.tempC); chip.hidden = false; chip.className = 'chip ' + st[0]; chip.textContent = '';
      chip.appendChild(el('i')); chip.appendChild(document.createTextNode(st[1]));
      spark($('tempSpark'), S.hist.temp, '°C', 1);
    }

    var m = d.mem, used = m.total - m.available, mp = m.total ? used / m.total * 100 : 0;
    big('memVal', mp.toFixed(0), '%'); $('memSub').textContent = fmt(used) + ' of ' + fmt(m.total);
    meter($('memMeter'), mp);
    $('memSwap').textContent = m.swapTotal ? 'Swap ' + fmt(m.swapTotal - m.swapFree) + ' of ' + fmt(m.swapTotal) : 'No swap';

    var rootDisk = d.disks.filter(function (x) { return x.mount === '/'; })[0] || d.disks[0];
    if (rootDisk) {
      var dp = rootDisk.used / (rootDisk.used + rootDisk.free) * 100;
      big('diskVal', dp.toFixed(0), '%'); $('diskSub').textContent = rootDisk.mount === '/' ? 'SD card / system' : rootDisk.mount;
      meter($('diskMeter'), dp); $('diskFree').textContent = fmt(rootDisk.free) + ' free of ' + fmt(rootDisk.total);
    }

    var cores = $('cores'); cores.textContent = '';
    d.cpuCores.forEach(function (c, i) {
      var mm = el('div', { cls: 'meter thin' }, [el('i')]);
      cores.appendChild(el('div', { cls: 'core' }, [el('div', { cls: 'row' }, [el('span', { text: 'Core ' + i }), el('b', { text: c.toFixed(0) + '%' })]), mm]));
      meter(mm, c);
    });
    if (!d.cpuCores.length) cores.appendChild(el('span', { cls: 'empty-note', text: 'Measuring…' }));
    kv($('cpuKv'), [['Load (1 / 5 / 15 min)', d.load.map(function (x) { return x.toFixed(2); }).join(' / ')],
      ['Clock', d.freqMHz ? d.freqMHz + ' MHz' + (d.freqMaxMHz ? ' (max ' + d.freqMaxMHz + ')' : '') : null], ['Cores', d.cores]]);

    var v = d.volts || {};
    kv($('powerKv'), [['Core voltage', v.core !== undefined ? v.core.toFixed(4) + ' V' : null],
      ['5 V input', v.input !== undefined ? v.input.toFixed(2) + ' V' : null]]);
    var ul = $('throttle'); ul.textContent = '';
    if (!d.throttle) {
      if (v.core === undefined) ul.appendChild(el('li', { cls: 'empty-note', text: 'Voltage and throttling need vcgencmd (Raspberry Pi OS), and the user in the "video" group.' }));
    } else {
      var t = d.throttle;
      [['under_voltage', 'Power supply', 'Under-voltage now', 'Under-voltage since boot', 'Voltage OK'],
       ['throttled', 'Throttling', 'Throttled now', 'Was throttled since boot', 'Not throttled'],
       ['freq_capped', 'Clock', 'Clock capped now', 'Clock was capped since boot', 'Full speed allowed'],
       ['temp_limit', 'Temperature limit', 'At the soft temperature limit', 'Hit the soft limit since boot', 'Below the limit']].forEach(function (r) {
        var now2 = t[r[0]], seen = t[r[0] + '_seen'], cls = now2 ? 'critical' : seen ? 'warning' : 'good';
        ul.appendChild(el('li', { cls: cls }, [el('i'), el('span', { text: now2 ? r[2] : seen ? r[3] : r[4] })]));
      });
    }

    var nl = $('netList'); nl.textContent = '';
    d.net.filter(function (n) { return n.ips.length || n.rx || n.tx; }).forEach(function (n) {
      nl.appendChild(el('div', { cls: 'netif' }, [
        el('div', { cls: 'top' }, [el('b', { text: n.name }), el('div', { cls: 'rates' }, [
          el('span', { text: '↓ ' + (n.rxRate !== undefined ? rate(n.rxRate) : '…') }), el('span', { text: '↑ ' + (n.txRate !== undefined ? rate(n.txRate) : '…') })])]),
        el('div', {}, (n.ips.length ? n.ips : ['no IPv4 address']).map(function (ip) { return el('div', { cls: 'meta mono-ip', text: ip }); })),
        el('div', { cls: 'meta', text: 'Received ' + fmt(n.rx) + ', sent ' + fmt(n.tx) })]));
    });
    if (!nl.firstChild) nl.appendChild(el('span', { cls: 'empty-note', text: 'No active network interfaces.' }));

    var dl2 = $('diskList'); dl2.textContent = '';
    d.disks.forEach(function (x) {
      var pct = x.used / (x.used + x.free) * 100, mm = el('div', { cls: 'meter thin' }, [el('i')]);
      dl2.appendChild(el('div', { cls: 'disk' }, [el('div', { cls: 'top' }, [el('b', { text: x.mount }), el('span', { text: pct.toFixed(0) + '% used' })]), mm,
        el('div', { cls: 'meta', text: fmt(x.free) + ' free of ' + fmt(x.total) }), el('div', { cls: 'meta', text: x.device + ' (' + x.fs + ')' })]));
      meter(mm, pct);
    });

    kv($('sysKv'), [['Model', d.model], ['OS', d.os], ['Architecture', archText(d.arch)], ['Kernel', d.kernel], ['Uptime', dur(d.uptime)], ['Host name', d.hostname],
      ['Failed services', d.failedUnits === null ? null : d.failedUnits.length ? d.failedUnits.join(', ') : 'none']]);
    VER.v = d.versions || {};
    verKvPaint();
    if (!VER.asked) { VER.asked = true; verQuiet(); }
  }

  // ---------------------------------------------------------------- versions and updates
  // The short view (verKv) is the normal one. "Check for updates" opens the full list (verList), which goes back to
  // the short view 15 s later, unless an update is running or a dialog is open. Both views use the same check
  // (apt's local package lists, and the last Ventoy release check, which the server repeats at most hourly).
  var VER = { data: null, polling: false, v: null, view: 'kv', sig: '', back: null, asked: false };
  $('verCheck').addEventListener('click', verCheck);
  $('verInfo').addEventListener('click', async function () {
    // what each item is for, from the last check: nothing is looked up again
    if (VER.view === 'info') { verShort(); return; }
    if (!VER.data) { var b = $('verInfo'); b.disabled = true; var d = await verFetch(); b.disabled = false; if (d.status !== 200) { if (d.status !== 401) errorFlash(d); return; } }
    clearTimeout(VER.back); VER.view = 'info'; verPaint(); verBtns();
  });
  function verBtns() {
    $('verInfo').textContent = VER.view === 'info' ? 'Hide info' : 'Info';
    $('verCheck').textContent = VER.view === 'list' ? 'Check again' : 'Check for updates';
  }
  var verSeq = 0;
  async function verFetch(fresh) {               // fresh: Check for updates / Check again ask GitHub now, not the hour-old answer
    var n = ++verSeq;
    var d = await api('versions/check' + (fresh ? '?fresh=1' : ''), undefined, { timeout: 60000 }).catch(function () { return { status: 0, error: 'The Pi didn\u2019t answer.' }; });
    d.stale = n !== verSeq;                       // a newer check was asked for while this one ran: its answer wins
    if (d.status === 200 && !d.stale) VER.data = d;
    if (d.status === 200 && !(d.sizes && d.sizes.pending)) verSizeTries = 0;   // sizes known: a later change may ask again
    return d;
  }
  async function verQuiet() {   // on load, and after an update: labels for the short view (or the list, if it's open), no flash on failure
    var d = await verFetch(); if (d.stale) return;
    if (VER.view === 'kv' || !VER.data) { VER.sig = ''; verKvPaint(); } else verPaint();
  }
  async function verCheck() {
    var b = $('verCheck'); b.disabled = true; b.textContent = 'Checking\u2026';
    var d = await verFetch(true);
    b.disabled = false;
    if (d.status === 401) { verBtns(); return; }
    if (d.status !== 200) { verBtns(); errorFlash(d); return; }
    VER.view = 'list'; verPaint(); verKvPaint(); verBtns(); verBackLater();   // (the short view, hidden for now, gets the new answer too)
  }
  function verBackLater() {
    clearTimeout(VER.back);
    VER.back = setTimeout(function () {
      if (VER.view !== 'list') return;
      if (VER.polling || !$('modal').hidden) { verBackLater(); return; }
      verShort();
    }, 15000);
  }
  function verShort() {
    clearTimeout(VER.back); VER.view = 'kv';
    $('verList').hidden = true; $('verFoot').hidden = true; $('verKv').hidden = false;
    verBtns();
    VER.sig = ''; verKvPaint();
  }
  function verPkg(names) {
    var ps = VER.data && VER.data.packages;
    if (!ps) return null;
    for (var i = 0; i < names.length; i++) for (var k = 0; k < ps.length; k++) if (ps[k].pkg === names[i] && ps[k].installed) return ps[k];
    return null;
  }
  // An update or install running (from this card, the SD Imager or ISOImager page, or another device): no new ones
  function verBusy() { return VER.polling || !!(VER.job && VER.job.state === 'running'); }
  // Since 2.27.0 a job says which row it's on (item), its step and, when really known, a percentage. A row it covers
  // shows that live instead of its buttons: the step it's on, waiting its turn (Install all), or done.
  function verStepText(j) {
    var t = j.phase || 'Working\u2026';
    if (j.step === 'download' && j.done) t += ' ' + (j.total ? j.pct + '% (' + fmt(j.done) + ' of ' + fmt(j.total) + ')' : fmt(j.done) + ' so far');
    else if (typeof j.pct === 'number') t += ' ' + j.pct + '%';
    return t;
  }
  function verStepShort(j) {
    return ({ check: 'Checking\u2026', download: 'Downloading\u2026', verify: 'Checking checksums\u2026', install: 'Installing\u2026' }[j.step] || 'Installing\u2026') +
      (typeof j.pct === 'number' ? ' ' + j.pct + '%' : '');
  }
  function verJobFor(key) {           // key: self, ventoy, sdimager, isoimager or apt:<package>
    var j = VER.job; if (!j || j.state !== 'running') return null;
    var it = key.indexOf('apt:') === 0 ? 'apt' : key, items = j.items || [];
    if (items.indexOf(it) < 0 || (it === 'apt' && (j.pkgs || []).indexOf(key.slice(4)) < 0)) return null;
    if (j.item === it || (!j.item && items[0] === it)) return { run: true, text: verStepText(j), pct: j.pct };
    if ((j.itemsDone || []).indexOf(it) >= 0) return { run: false, text: '\u2713 Done. Finishing the rest\u2026' };
    return { run: false, text: 'Waiting its turn\u2026' };
  }
  function verJobEl(b, cls) {
    return el(cls === 'ver-st' ? 'div' : 'span', { cls: cls + ' run' }, [el('span', { text: b.text }),
      b.run && typeof b.pct === 'number' ? el('progress', { cls: 'ver-prog', max: 100, value: b.pct }) : null]);
  }
  // Sizes (since 2.27.0): what installing each missing add-on would take, from apt (dependencies included) or the
  // script's size on GitHub; worked out on the Pi in the background, so the first answer can still be pending.
  function verSize(key) {
    var s = VER.data && VER.data.sizes; if (!s) return null;
    if (key === 'ventoy') return s.ventoy;
    if (key.indexOf('apt:') === 0) {
      if (!s.apt) return s.pending ? { pending: true } : null;
      if (s.apt.err) return { err: s.apt.err };
      return s.apt.pkgs[key.slice(4)] || (s.pending ? { pending: true } : null);
    }
    var t = s.tools && s.tools[key];
    return t ? (t.size ? { size: t.size } : { err: t.err }) : s.pending ? { pending: true } : null;
  }
  function dotLines(t) { return String(t).replace(/ \u00b7 (\S)/g, function (m, c) { return '\n' + c.toUpperCase(); }); }   // "a · b" as two lines
  function verSizeTxt(key, long) {
    var z = verSize(key); if (!z) return '';
    if (z.pending) return ' \u00b7 working out its size\u2026';
    if (!z.size) return ' \u00b7 size not known';
    return ' \u00b7 about\u00a0' + fmt(z.size).replace(' ', '\u00a0') + (long ? (z.n > 1 ? ' with the ' + (z.n - 1) + ' package' + (z.n > 2 ? 's' : '') + ' it needs' : '') + (key === 'ventoy' ? ' once set up' : ' to install') : '');
  }
  var verSizeTries = 0;
  function verSizesLater() {          // the Pi is still working the sizes out: ask again in a few seconds
    if (VER.sizeT || verSizeTries > 20) return;
    VER.sizeT = setTimeout(async function () {
      VER.sizeT = null; verSizeTries++;
      var d = await verFetch(); if (d.status !== 200 || d.stale) return;
      if (VER.view === 'kv') { VER.sig = ''; verKvPaint(); } else verPaint();
    }, 4000);
  }
  function verUpBtn(label, fn) { var x = el('button', { type: 'button', cls: 'btn small primary', text: label }); x.addEventListener('click', fn); return x; }
  function verKvPaint() {
    var v = VER.v; if (!v) return;
    var d = VER.data, sig = JSON.stringify([v, d && d.packages, d && d.ventoy, d && d.sdimager, d && d.isoimager, d && d.self, d && d.sizes, VER.polling, VER.view, VER.job]);
    if (sig === VER.sig) return;      // the dashboard repaints every 2 s: rebuild only when something changed
    VER.sig = sig;
    var dl = $('verKv');
    dl.textContent = '';
    if (d && d.sizes && d.sizes.pending) verSizesLater();
    var busy = verBusy();
    function row(name, text, st, key) {
      if (text === null || text === undefined || text === '') return;
      var jb = key && verJobFor(key);
      if (jb) st = verJobEl(jb, 'ver-tag');
      dl.appendChild(el('dt', { text: name }));
      dl.appendChild(el('dd', {}, [el('span', { cls: 'pl', text: dotLines(String(text)) }), st || null]));
    }
    function stOf(p, upd) {            // p: {installed, candidate, short}
      if (p.candidate && p.candidate !== p.installed)
        return el('span', { cls: 'ver-tag up' }, [el('span', { text: '(' + p.short + ' available)' }), busy ? null : verUpBtn('Update', upd)]);
      return el('span', { cls: 'ver-tag ok', text: '(Up to date)' });
    }
    function aptSt(p) {   // a packaging-only update (same upstream version) shows apt's full version, so it doesn't read "8.5.0 available" next to 8.5.0
      var sh = verShortVer(p.candidate);
      return stOf({ installed: p.installed, candidate: p.candidate, short: sh === verShortVer(p.installed) ? p.candidate : sh }, function () { verApt([p.pkg]); });
    }
    var vt = d && d.ventoy, vtSt = null;
    if (vt && vt.installed && vt.latest) vtSt = stOf({ installed: vt.installed, candidate: vt.newer ? vt.latest : vt.installed, short: vt.latest }, function () { verVentoy(vt.latest); });
    var me = d && d.self;
    row('Pi-Manager', v.fileManager, !me || !me.latest ? null : me.newer
      ? el('span', { cls: 'ver-tag up' }, [el('span', { text: '(' + me.latest + ' available)' }), el('span', { cls: 'ver-btns' }, [
        busy ? null : verUpBtn('Update', function () { verSelf(me); }), verChangesBtn('self', 'Pi-Manager')])])
      : el('span', { cls: 'ver-tag ok', text: '(Up to date)' }), 'self');
    if (me && me.last && me.last.state === 'error') row('Last update', 'to ' + me.last.version + ' failed', el('span', { cls: 'ver-tag bad', text: '(setup stopped with code ' + me.last.rc + ')' }));
    var vtv = (vt && vt.installed) || v.ventoy;
    row('Ventoy', vtv || (vt && !vt.supported ? 'Not available' : 'Not installed' + verSizeTxt('ventoy')), vtv ? vtSt : vt && vt.supported && !busy ? verVtBtn() : null, 'ventoy');
    var sdi = d && d.sdimager, sdv = (sdi && sdi.installed) || v.sdimager;
    var sdt = sdTarget(sdi);
    row('SD Imager', sdv || 'Not installed' + verSizeTxt('sdimager'), !sdi ? null : !sdv ? (sdt && !busy ? verSdBtn('Install') : null)
      : sdt ? el('span', { cls: 'ver-tag up' }, [el('span', { text: '(' + sdt.ver + ' available)' }), el('span', { cls: 'ver-btns' }, [
        busy ? null : verUpBtn('Update', verSdInstall), verChangesBtn('sdimager', 'SD Imager')])])
      : el('span', { cls: 'ver-tag ok', text: '(Up to date)' }), 'sdimager');
    var isi = d && d.isoimager, isv = (isi && isi.installed) || v.isoimager;
    var ist = sdTarget(isi);
    row('ISOImager', isv || 'Not installed' + verSizeTxt('isoimager'), !isi ? null : !isv ? (ist && !busy ? verIsoBtn('Install') : null)
      : ist ? el('span', { cls: 'ver-tag up' }, [el('span', { text: '(' + ist.ver + ' available)' }), el('span', { cls: 'ver-btns' }, [
        busy ? null : verUpBtn('Update', verIsoInstall), verChangesBtn('isoimager', 'ISOImager')])])
      : el('span', { cls: 'ver-tag ok', text: '(Up to date)' }), 'isoimager');
    verMissPaint();
    if (!(d && d.packages)) {          // not checked yet, or no apt: what the file manager can see by itself
      row('lighttpd', v.lighttpd || 'not found');
      row('7-Zip', v.sevenZip ? v.sevenZip + (v.sevenZipKind === 'p7zip' ? ' (p7zip)' : '') : 'Not installed');
      row('Python', v.python);
      return;
    }
    // lighttpd, 7-Zip and Python show the version they report themselves; the rest, apt's version without its packaging suffix
    var own = { lighttpd: v.lighttpd, python3: v.python, '7zip': v.sevenZip, 'p7zip-full': v.sevenZip };
    d.packages.forEach(function (p) {
      if (!p.installed) { row(p.label, 'Not installed' + (p.optional ? ' (optional)' : '') + (p.candidate ? verSizeTxt('apt:' + p.pkg) : ''), p.candidate && !busy ? verInstBtn([p.pkg]) : null, 'apt:' + p.pkg); return; }
      row(p.label, own[p.pkg] && own[p.pkg] !== 'installed' ? own[p.pkg] : verShortVer(p.installed), aptSt(p), 'apt:' + p.pkg);
    });
  }
  function verMissing() {           // add-ons apt can install that aren't there yet
    var d = VER.data;
    return d && d.packages ? d.packages.filter(function (p) { return !p.installed && p.candidate; }).map(function (p) { return p.pkg; }) : [];
  }
  function verInstBtn(pkgs) { var x = el('button', { type: 'button', cls: 'btn small', text: 'Install' }); x.addEventListener('click', function () { verInstall(pkgs); }); return x; }
  function verVtBtn() {               // Ventoy isn't from apt: it's set up (downloaded and checked) on its own page
    var x = el('button', { type: 'button', cls: 'btn small', text: 'Set up\u2026' }); x.title = 'Drives \u2192 Ventoy';
    x.addEventListener('click', function () { location.hash = '#ventoy'; }); return x;
  }
  // Changelog: the CHANGELOG.md on the repo's main branch, read as a plain file through the Pi (no GitHub API, so no
  // "60 an hour" limit), shown here: the versions newer than yours, or the newest few.
  function verChangesBtn(what, name) {
    var b = el('button', { type: 'button', cls: 'btn small', text: 'Changelog' });
    b.addEventListener('click', function () { verChanges(what, name, b); });
    return b;
  }
  // The changelog is wrapped at 120 characters, with a bullet's next lines indented: join those back into one line,
  // so the box wraps them to its own width (on a phone too) instead of breaking each line twice.
  function verUnwrap(t) { return String(t || '').replace(/\n[ \t]{2,}(?=\S)/g, ' '); }
  // ver: only that version (the Changelog button on an update in Activity or in Notifications)
  async function verChanges(what, name, b, ver) {
    if (b) b.disabled = true;
    var d = await api('versions/changes?what=' + what + (ver ? '&version=' + encodeURIComponent(ver) : ''), undefined, { timeout: 30000 }).catch(function () { return { status: 0, error: 'The Pi didn\u2019t answer.' }; });
    if (b) b.disabled = false;
    if (d.status !== 200) { if (d.status !== 401) errorFlash(d); return; }
    if (ver) {
      var it = d.items[0];
      ask({ title: 'What changed in ' + name + ' ' + ver, input: false, info: true, ok: 'Close', wide: true,
        pre: it ? it.version + (it.title ? ' (' + it.title + ')' : '') + '\n' + verUnwrap(it.text) : '',
        text: d.error ? d.error + ' The changes are also listed at github.com/' + d.repo + '/commits/main.'
          : it ? 'From ' + name + '\u2019s changelog on GitHub:'
          : name + '\u2019s changelog doesn\u2019t list ' + ver + '. It\u2019s at github.com/' + d.repo + '/blob/main/CHANGELOG.md.' });
      return;
    }
    var txt = d.items.map(function (x) { return x.version + (x.title ? ' (' + x.title + ')' : '') + '\n' + verUnwrap(x.text); }).join('\n\n');
    var vd = VER.data || {}, upd = what === 'self' ? !!(vd.self && vd.self.newer) : !!(vd[what] && vd[what].remote);   // a newer one is out
    ask({ title: 'What\u2019s new in ' + name, input: false, info: true, ok: 'Close', wide: true, pre: txt,
      text: d.error ? d.error + ' The changes are also listed at github.com/' + d.repo + '/commits/main.'
        : d.newer ? (d.newer === 1 ? 'One version is' : d.newer + ' versions are') + ' newer than yours' + (d.installed ? ' (' + d.installed + ')' : '') + ':'
        : upd ? 'A newer version is out, but its changelog doesn\u2019t list it yet. The latest changes it has:'
        : 'You have the newest. The latest changes:' });
  }
  function verSdMissing() { var i = VER.data && VER.data.sdimager; return !!(i && !i.installed && i.latest); }
  function verIsoMissing() { var i = VER.data && VER.data.isoimager; return !!(i && !i.installed && i.latest); }
  // Which SD Imager Install / Update brings: the newest on its own GitHub repo, when it isn't installed or that's
  // newer (since 2.23.0 it doesn't come with Pi-Manager). null: nothing to do.
  function sdTarget(i) {
    if (!i) return null;
    if (i.remote && i.latest) return { ver: i.latest, gh: true };
    return null;
  }
  function verSdBtn(label) { var x = el('button', { type: 'button', cls: 'btn small', text: label }); x.addEventListener('click', verSdInstall); return x; }
  function verSdInstall() {
    var i = VER.data && VER.data.sdimager || {}, t = sdTarget(i); if (!t) return;
    var where = i.path || '/usr/local/sbin/sdimager';
    ask({ title: (i.installed ? 'Update SD Imager to ' : 'Install SD Imager ') + t.ver + '?', input: false, ok: i.installed ? 'Update' : 'Install',
      text: 'Downloads sdimager ' + t.ver + ' from GitHub (' + (i.repoPath || 'linux/sdimager') + ' on the main branch of ' + i.repo + ') and only installs it if the script and its VERSION file match the checksums GitHub lists for them, and both say ' + t.ver + '. It goes in ' + where + '. Drives \u2192 SD Imager uses it to back up, restore, shrink and verify Pi cards.' }).then(function (ok) {
      if (ok) verStart('versions/sdimager', { source: 'github', version: t.ver }, (i.installed ? 'Updating' : 'Installing') + ' SD Imager');
    });
  }
  // ISOImager (since 2.26.0): installed and updated the same way, from its own GitHub repo
  function verIsoBtn(label) { var x = el('button', { type: 'button', cls: 'btn small', text: label }); x.addEventListener('click', verIsoInstall); return x; }
  function verIsoInstall() {
    var i = VER.data && VER.data.isoimager || {}, t = sdTarget(i); if (!t) return;
    var where = i.path || '/usr/local/sbin/isoimager';
    ask({ title: (i.installed ? 'Update ISOImager to ' : 'Install ISOImager ') + t.ver + '?', input: false, ok: i.installed ? 'Update' : 'Install',
      text: 'Downloads isoimager ' + t.ver + ' from GitHub (' + (i.repoPath || 'linux/isoimager') + ' on the main branch of ' + i.repo + ') and only installs it if the script and its VERSION file match the checksums GitHub lists for them, and both say ' + t.ver + '. It goes in ' + where + '. Drives \u2192 ISOImager uses it to write, verify, create and back up ISO files.' }).then(function (ok) {
      if (ok) verStart('versions/isoimager', { source: 'github', version: t.ver }, (i.installed ? 'Updating' : 'Installing') + ' ISOImager');
    });
  }
  // What isn't installed, how much space installing it takes (about: apt's own figures, and the scripts' sizes on
  // GitHub), and the free space, with a warning when it wouldn't fit. Install all only when there are several.
  // Update all (since 2.27.7): every update the card shows, in one go, when there are several. Pi-Manager is
  // always the last one, because its setup restarts the site.
  function verUpdates() {
    var d = VER.data, u = { pkgs: [], names: [], n: 0 };
    if (!d) return u;
    (d.packages || []).forEach(function (p) { if (p.installed && p.candidate && p.candidate !== p.installed) u.pkgs.push(p.pkg); });
    u.names = u.pkgs.slice();
    var vt = d.ventoy, sdi = d.sdimager, isi = d.isoimager, me = d.self, t;
    if (vt && vt.installed && vt.newer && vt.latest) { u.ventoy = vt.latest; u.names.push('Ventoy ' + vt.latest); }
    if (sdi && sdi.installed && (t = sdTarget(sdi))) { u.sdimager = t.ver; u.names.push('SD Imager ' + t.ver); }
    if (isi && isi.installed && (t = sdTarget(isi))) { u.isoimager = t.ver; u.names.push('ISOImager ' + t.ver); }
    if (me && me.newer && me.latest) { u.self = me.latest; u.names.push('Pi-Manager ' + me.latest); }
    u.n = u.names.length;
    return u;
  }
  function verUpPaint() {
    var u = verUpdates(), on = u.n > 1 && !verBusy();
    $('verUpAll').hidden = !on;
    if (!on) return;
    $('verUpTxt').textContent = u.n + ' updates are available: ' + u.names.join(', ') + '.' + (u.self ? ' Pi-Manager goes last, once the rest are done.' : '');
    $('verUpAllBtn').textContent = 'Update all ' + u.n;
  }
  $('verUpAllBtn').addEventListener('click', function () { verUpdateAll(); });
  function verUpdateAll() {
    var u = verUpdates(); if (u.n < 2) return;
    var pk = u.pkgs;
    ask({ title: 'Install ' + u.n + ' updates?', input: false, ok: 'Update all', wide: !!u.self,
      text: 'Updates them one after another, in this order: ' + u.names.join(', ') + '.' + (u.self ? ' Pi-Manager is always last, so everything else is finished first.' : '') +
        ' If one of them fails, the rest are left as they are.' +
        (pk.length ? '\nPackages come from your OS\u2019s package servers with apt (your settings in /etc are kept). Ventoy, SD Imager and ISOImager are only used if they match the checksums published for them, as with their own Update buttons.' : '') +
        (pk.indexOf('lighttpd') >= 0 || pk.indexOf('lighttpd-mod-openssl') >= 0 ? '\n' + W('lighttpd restarts as part of its update, so this page and your other sites blink for a moment.') : '') +
        (pk.indexOf('python3') >= 0 && !u.self ? '\n' + W('Pi-Manager keeps using the Python it started with until it restarts') + ' (sudo systemctl restart pi-manager pi-manager-admin).' : '') +
        (u.self ? '\n' + W('\u26a0 When Pi-Manager updates, the site restarts, so this page stops answering for a minute or so. Open terminal tabs close') + ' (anything in tmux keeps running). ' +
          W('When it\u2019s done, press OK to sign out, then sign in again on the new version. Other devices are signed out too.') : '') }).then(function (ok) {
      if (ok) verStart('versions/update', { pkgs: pk, ventoy: u.ventoy || null, sdimager: u.sdimager || null, isoimager: u.isoimager || null, self: u.self || null }, 'Updating');
    });
  }
  function verMissPaint() {
    verUpPaint();
    var m = verMissing(), sd = verSdMissing(), iso = verIsoMissing(), n = m.length + (sd ? 1 : 0) + (iso ? 1 : 0);
    var s = VER.data && VER.data.sizes, vt = s && s.ventoy, on = (n > 0 || !!vt) && !verBusy();
    $('verMissing').hidden = !on;
    $('verInstAll').hidden = n < 2;
    if (!on) return;
    var box = $('verMissTxt'), names = (sd ? ['SD Imager'] : []).concat(iso ? ['ISOImager'] : [], m);
    box.textContent = '';
    var t = n ? (n === 1 ? names[0] + ' isn\u2019t installed.' : n + ' add-ons aren\u2019t installed: ' + names.join(', ') + '.') : '';
    if (s && n) {
      var a = s.apt, inst = 0, dl = 0, unknown = [], pend = false;
      m.forEach(function (p) { var z = verSize('apt:' + p); if (z && z.pending) pend = true; else if (!z || !z.size) unknown.push(p); });
      if (a && a.all && m.length) { inst += a.all.size; dl += a.all.dl; }
      [['sdimager', sd, 'SD Imager'], ['isoimager', iso, 'ISOImager']].forEach(function (x) {
        if (!x[1]) return; var z = verSize(x[0]);
        if (z && z.pending) pend = true; else if (z && z.size) inst += z.size; else unknown.push(x[2]);
      });
      if (pend) t += ' Working out how much space ' + (n === 1 ? 'it takes' : 'they take') + '\u2026';
      else if (inst) {
        t += ' ' + (n === 1 ? 'It takes' : 'Installing them all takes') + ' about ' + fmt(inst + dl) + (dl ? ' (' + fmt(inst) + ' installed, plus ' + fmt(dl) + ' of downloaded packages apt keeps in its cache)' : '') + '.';
        if (unknown.length) t += ' That doesn\u2019t count ' + unknown.join(', ') + ', whose size isn\u2019t known.';
      } else if (unknown.length) t += ' How much space ' + (n === 1 ? 'it takes' : 'they take') + ' isn\u2019t known' + (a && a.err ? ' (' + a.err + ')' : '') + '.';
      if (typeof s.free === 'number') t += ' ' + fmt(s.free) + ' is free.';
      box.appendChild(document.createTextNode(t));
      if (!pend && typeof s.free === 'number' && inst + dl + (vt ? vt.size + vt.dl : 0) > s.free) box.appendChild(el('strong', { cls: 'ver-nospace', text: ' That\u2019s more than the free space, so it won\u2019t all fit.' }));
      t = '';
    }
    if (vt) t += (n ? ' ' : '') + 'Ventoy isn\u2019t set up: it takes about ' + fmt(vt.size) + ' once set up (Drives \u2192 Ventoy).' + (!n && typeof s.free === 'number' ? ' ' + fmt(s.free) + ' is free.' : '');
    if (t) box.appendChild(document.createTextNode(t));
    if (!n && vt && typeof s.free === 'number' && vt.size + vt.dl > s.free) box.appendChild(el('strong', { cls: 'ver-nospace', text: ' That\u2019s more than the free space.' }));
  }
  $('verInstAll').addEventListener('click', function () { var m = verMissing(), sd = verSdMissing(), iso = verIsoMissing(); if (m.length || sd || iso) verInstall(m, sd, iso); });
  function verInstall(pkgs, sd, iso) {
    var names = (sd ? ['SD Imager'] : []).concat(iso ? ['ISOImager'] : [], pkgs);
    ask({ title: 'Install ' + (names.length === 1 ? names[0] : names.length + ' add-ons') + '?', input: false, ok: 'Install',
      text: (pkgs.length ? 'Runs apt to install ' + pkgs.join(', ') + ' from your OS\u2019s package servers (signed, made for this OS).' : '') +
        (sd ? (pkgs.length ? ' ' : '') + 'Downloads SD Imager (sdimager) from GitHub, checks it against GitHub\u2019s checksums and puts it in /usr/local/sbin.' : '') +
        (iso ? (pkgs.length || sd ? ' ' : '') + 'Downloads ISOImager (isoimager) from GitHub, checks it against GitHub\u2019s checksums and puts it in /usr/local/sbin.' : '') + ' Nothing else is changed.' +
        (pkgs.indexOf('ufw') >= 0 ? '\nInstalling ufw doesn\u2019t turn the firewall on: you choose that on the Firewall page.' : '') + verInstSize(pkgs, sd, iso) }).then(function (ok) {
      if (ok) verStart('versions/install', { pkgs: pkgs, sdimager: !!sd, isoimager: !!iso }, 'Installing add-ons');
    });
  }
  function verInstSize(pkgs, sd, iso) {   // "It takes about ..." for the Install pop-up, when every part of it is known
    var s = VER.data && VER.data.sizes, sum = 0, dl = 0, i, z;
    if (!s) return '';
    for (i = 0; i < pkgs.length; i++) { z = verSize('apt:' + pkgs[i]); if (!z || !z.size) return ''; }
    if (pkgs.length === 1) { z = verSize('apt:' + pkgs[0]); sum += z.size; dl += z.dl || 0; }
    else if (pkgs.length > 1) {                    // several: apt's total for all that's missing (shared packages once)
      if (!(s.apt && s.apt.all) || verMissing().length !== pkgs.length) return '';
      sum += s.apt.all.size; dl += s.apt.all.dl;
    }
    var tools = (sd ? ['sdimager'] : []).concat(iso ? ['isoimager'] : []);
    for (i = 0; i < tools.length; i++) { z = verSize(tools[i]); if (!z || !z.size) return ''; sum += z.size; }
    if (!sum) return '';
    return '\nIt takes about ' + fmt(sum + dl) + (dl ? ' (' + fmt(sum) + ' installed, plus ' + fmt(dl) + ' of downloaded packages apt keeps)' : '') + '.' +
      (typeof s.free === 'number' ? ' ' + fmt(s.free) + ' is free.' : '') + (typeof s.free === 'number' && sum + dl > s.free ? ' ' + W('That\u2019s more than the free space.') : '');
  }
  function verShortVer(x) {   // 1:2022.10.3-1.2ubuntu3.2 -> 2022.10.3 (epoch and Debian revision dropped)
    return String(x || '').replace(/^\d+:/, '').replace(/-[^-]*$/, '').replace(/[+~].*$/, '') || x;
  }
  function verPaint() {
    var d = VER.data, list = $('verList'), foot = $('verFoot');
    $('verKv').hidden = true; list.hidden = false; list.textContent = ''; foot.hidden = false; foot.textContent = '';
    ['What', 'Installed', 'Latest'].forEach(function (h) { list.appendChild(el('div', { cls: 'vh', text: h })); });
    function row(name, role, inst, st, key) {
      var jb = key && verJobFor(key);
      if (jb) st = verJobEl(jb, 'ver-st');
      list.appendChild(el('div', {}, [el('b', { text: name }), role ? el('small', { text: role }) : null]));
      list.appendChild(el('div', { cls: 'vi mono', text: inst || '\u2014' }));
      list.appendChild(st);
    }
    function status(cls, text, btn) { return el('div', { cls: 'ver-st ' + cls }, [el('span', { cls: 'pl', text: dotLines(text) }), btn || null]); }
    var upBtn = verUpBtn;
    var busy = verBusy();
    if (d.sizes && d.sizes.pending) verSizesLater();
    var me = d.self || {};
    var notes = verChangesBtn('self', 'Pi-Manager');
    var selfSt = me.newer ? status('up', me.latest + ' is out', busy ? notes : el('span', { cls: 'ver-btns' }, [upBtn('Update', function () { verSelf(me); }), notes]))
      : me.latest ? status('ok', '\u2713 Up to date') : status('', me.error || 'Not checked yet.');
    if (me.last && me.last.state === 'error') selfSt.appendChild(el('small', { cls: 'ver-fail', text: 'The last update, to ' + me.last.version + ', failed (setup stopped with code ' + me.last.rc + '). Pi-Manager ' + d.fileManager + ' is still running. Details: sudo cat /var/cache/pi-manager-update/update.log' }));
    row('Pi-Manager', 'this dashboard and file manager', d.fileManager, selfSt, 'self');
    var v = d.ventoy;
    if (!v.supported && !v.installed) row('Ventoy', 'USB boot sticks (Drives \u2192 Ventoy)', null, status('', 'Not available on this system.'));
    else if (!v.installed) row('Ventoy', 'USB boot sticks (Drives \u2192 Ventoy)', null, status('', (v.latest ? 'Not installed (' + v.latest + ' is the newest). Add it on the Ventoy page.' : 'Not installed. Add it on the Ventoy page.') + verSizeTxt('ventoy', true).replace(' \u00b7 a', ' A') , busy ? null : verVtBtn()));
    else if (v.newer) row('Ventoy', 'USB boot sticks (Drives \u2192 Ventoy)', v.installed, status('up', v.latest + ' is out', busy ? null : upBtn('Update', function () { verVentoy(v.latest); })), 'ventoy');
    else if (v.latest) row('Ventoy', 'USB boot sticks (Drives \u2192 Ventoy)', v.installed, status('ok', '\u2713 Up to date'));
    else row('Ventoy', 'USB boot sticks (Drives \u2192 Ventoy)', v.installed, status('', v.error || 'Couldn\u2019t check.'));
    var sdi = d.sdimager || {}, sdt = sdTarget(sdi), sdRole = 'back up, restore, shrink and verify Pi cards (sdimager)';
    var sdNotes = sdi.latest ? verChangesBtn('sdimager', 'SD Imager') : null;
    var sdSt;
    if (!sdi.installed) sdSt = status('', (sdt ? 'Not installed (' + sdt.ver + ' is on GitHub)' : 'Not installed') + verSizeTxt('sdimager', true) + '.', sdt && !busy ? verSdBtn('Install') : null);
    else if (sdt) sdSt = status('up', sdt.ver + ' is out', busy ? sdNotes : el('span', { cls: 'ver-btns' }, [upBtn('Update', verSdInstall), sdNotes]));
    else sdSt = status('ok', '\u2713 Up to date');
    if (sdi.latestErr) sdSt.appendChild(el('small', { cls: 'ver-note muted', text: sdi.latestErr }));   // its repo has no VERSION yet, or GitHub didn't answer
    row('SD Imager', sdRole, sdi.installed, sdSt, 'sdimager');
    var isi = d.isoimager || {}, ist = sdTarget(isi), isNotes = isi.latest ? verChangesBtn('isoimager', 'ISOImager') : null, isSt;
    if (!isi.installed) isSt = status('', (ist ? 'Not installed (' + ist.ver + ' is on GitHub)' : 'Not installed') + verSizeTxt('isoimager', true) + '.', ist && !busy ? verIsoBtn('Install') : null);
    else if (ist) isSt = status('up', ist.ver + ' is out', busy ? isNotes : el('span', { cls: 'ver-btns' }, [upBtn('Update', verIsoInstall), isNotes]));
    else isSt = status('ok', '\u2713 Up to date');
    if (isi.latestErr) isSt.appendChild(el('small', { cls: 'ver-note muted', text: isi.latestErr }));   // its repo isn't public yet, or GitHub didn't answer
    row('ISOImager', 'write, verify, create and back up ISO files (isoimager)', isi.installed, isSt, 'isoimager');
    if (!d.packages) row('Packages', '', null, status('', 'apt isn\u2019t available here, so packages can\u2019t be checked.'));
    (d.packages || []).forEach(function (p) {
      var st;
      if (!p.installed) st = status('', 'Not installed' + (p.optional ? ' (optional)' : '') + (p.candidate ? ' \u00b7 ' + p.candidate + ' in apt' + verSizeTxt('apt:' + p.pkg, true) : ''), p.candidate && !busy ? verInstBtn([p.pkg]) : null);
      else if (p.candidate && p.candidate !== p.installed) { st = status('up', p.candidate, busy ? null : upBtn('Update', function () { verApt([p.pkg]); })); }
      else st = status('ok', '\u2713 Up to date');
      row(p.label, p.role + (p.label !== p.pkg ? '\npackage ' + p.pkg : ''), p.installed, st, 'apt:' + p.pkg);
    });
    foot.appendChild(el('span', { text: 'Packages come from apt (signed, made for this OS). ' + (d.listsTime ? 'Package lists last refreshed ' + ago(d.listsTime) + '.' : 'The package lists haven\u2019t been refreshed yet.') +
      ' Zip and tar need no package: Pi-Manager does those itself.' }));
    foot.appendChild(el('span', { cls: 'sp' }));
    if (VER.job && VER.job.state === 'running' && VER.job.kind === 'refresh') foot.appendChild(el('span', { cls: 'ver-run', text: verStepText(VER.job) }));
    if (!busy) {
      var rf = el('button', { type: 'button', cls: 'btn small', text: 'Refresh package lists' }); rf.addEventListener('click', verRefresh); foot.appendChild(rf);
    }
    verMissPaint();
  }
  async function verStart(ep, body, what) {
    if (!(await needAdmin(what))) return;
    var d = await api(ep, body);
    if (d.status !== 200) { if (d.status !== 401) errorFlash(d); return; }
    verPoll(d);
  }
  function verApt(pkgs) {
    ask({ title: 'Update ' + (pkgs.length === 1 ? pkgs[0] : pkgs.length + ' packages') + '?', input: false, ok: 'Update',
      text: 'Runs apt to install the newer version' + (pkgs.length === 1 ? '' : 's') + ' of ' + pkgs.join(', ') + ' from your OS\u2019s package servers. Your settings in /etc are kept.' +
        (pkgs.indexOf('lighttpd') >= 0 || pkgs.indexOf('lighttpd-mod-openssl') >= 0 ? '\n' + W('lighttpd restarts as part of its update, so this page and your other sites blink for a moment.') : '') +
        (pkgs.indexOf('python3') >= 0 ? '\n' + W('Pi-Manager keeps using the Python it started with until it restarts') + ' (sudo systemctl restart pi-manager pi-manager-admin).' : '') }).then(function (ok) {
      if (ok) verStart('versions/update', { pkgs: pkgs }, 'Updating packages');
    });
  }
  function verVentoy(ver) {
    ask({ title: 'Update Ventoy to ' + ver + '?', input: false, ok: 'Update',
      text: 'Downloads Ventoy ' + ver + ' from its official releases on GitHub (SourceForge if GitHub fails). It\u2019s only used if its SHA-256 matches the checksum list Ventoy publishes on GitHub AND the copy on SourceForge. The old version is removed once the new one checks out.\nSticks you already made keep working; use Ventoy \u2192 Update (under Drives) to bring a stick up to date.' }).then(function (ok) {
      if (ok) verStart('versions/ventoy', { version: ver }, 'Updating Ventoy');
    });
  }
  function verSelf(me) {
    var ver = me.latest;
    ask({ title: 'Update Pi-Manager to ' + ver + '?', input: false, ok: 'Update', wide: true,
      text: 'Downloads Pi-Manager ' + ver + ' from GitHub (' + me.repo + ', the main branch) and only uses it if every file matches the checksum GitHub lists for it. Then it runs the new setup with all your settings kept as they are: passwords, port, folders, firewall and the rest. Nothing else is asked.' +
        '\n' + W('\u26a0 The site restarts during the update, so this page stops answering for a minute or so. Open terminal tabs close') + ' (anything in tmux keeps running).' +
        '\nWhen it\u2019s done, a message says so. ' + W('Press OK to sign out, then sign in again on the new version. Other devices are signed out too.') }).then(function (ok) {
      if (ok) verStart('versions/self', { version: ver }, 'Updating Pi-Manager');
    });
  }
  // Pi-Manager's own update: its setup restarts the service. The steps shown here are what the page sees: the old
  // version stops answering (restarting), answers again still on the old version (setup still at work: its step, when
  // the old helper can still say), then the new version answers (done). A setup that stops ends it with its error.
  async function verSelfWait(j, why) {
    var ver = j.version, was = j;
    S.selfUpd = true;
    VER.polling = true; VER.sig = '';
    function step(ph, more) { j = Object.assign({}, was, { state: 'running', step: 'restart', item: 'self', pct: null, done: null, total: null, phase: ph }, more || {}); actOne('ver', j); }
    step(why === 'gone' ? 'Pi-Manager is restarting. This page reconnects by itself\u2026' : 'Setup finished. Pi-Manager restarts now\u2026');
    flash('ok', 'Installing Pi-Manager ' + ver + '. The site is restarting\u2026');
    var t0 = Date.now(), seen = false, err = null;
    while (Date.now() - t0 < 600000) {
      await sleep(3000);
      var d = await api('state', undefined, { quiet: true, timeout: 5000 }).catch(function () { return null; });
      if (d && d.status === 200 && d.version === ver) { seen = true; break; }
      if (!d || d.status !== 200) { step('Pi-Manager is restarting. This page reconnects by itself\u2026'); continue; }
      var jb = await api('versions/job', undefined, { quiet: true, timeout: 5000 }).catch(function () { return null; });
      var cur = jb && jb.status === 200 && jb.job && jb.job.id === was.id ? jb.job : null;
      if (cur && cur.state === 'error') { err = cur.error; break; }
      if (cur && cur.state === 'running') { was = cur; actOne('ver', cur); continue; }   // the old helper still follows setup
      step('Pi-Manager answers again (still ' + (d.version || S.pageVer) + '). Waiting for ' + ver + '\u2026');
      if (Date.now() - t0 > 20000) {               // back up but still the old one: did setup fail?
        var c = await api('versions/check', undefined, { quiet: true }).catch(function () { return null; });
        var last = c && c.status === 200 && c.self && c.self.last;
        if (last && last.version === ver && last.state === 'error') { err = 'Pi-Manager ' + ver + '\u2019s setup stopped with code ' + last.rc + '.'; break; }
      }
    }
    VER.polling = false; VER.sig = '';
    actOne('ver', Object.assign({}, j, { state: seen ? 'done' : 'error', ended: Date.now() / 1000, pct: null,
      error: seen ? null : (err || 'Pi-Manager ' + ver + ' didn\u2019t come up.') + ' Details: sudo cat /var/cache/pi-manager-update/update.log' }));
    if (seen) {                                      // first say so here; OK goes to the new version's sign-in page (it signed everyone out)
      stopPoll();
      ask({ title: 'Pi-Manager ' + ver + ' is installed', input: false, info: true, ok: 'OK',
        text: 'The update finished and your settings were kept.\n' + W('Press OK to sign out. Then sign in again on the new version.') }).then(function () {
        api('logout', {}, { quiet: true, timeout: 3000 }).catch(function () {}).then(function () { newVersion(ver); });
      });
      return;
    }
    S.selfUpd = false;
    flash('error', (err || 'Pi-Manager ' + ver + ' didn\u2019t come up.') + ' If setup stopped, the version you had keeps running with its settings. Details are in the Versions card, or on the Pi: sudo cat /var/cache/pi-manager-update/update.log');
    await verQuiet();
  }
  function verRefresh() { verStart('versions/refresh', {}, 'Refreshing the package lists'); }
  async function verPoll(j) {                        // its progress, result and apt's output show in Notifications
    VER.polling = true; clearTimeout(VER.back);
    var selfish = j.kind === 'self' || (j.items || []).indexOf('self') >= 0;   // Pi-Manager itself (alone, or last in Update all)
    if (j.kind === 'self') S.selfUpd = true;       // from now on the new version's sign-out mustn't show the sign-in page first (Update all: once it gets to Pi-Manager)
    var misses = 0;
    actOne('ver', j);
    for (;;) {
      await sleep(1500);
      var d = await api('versions/job').catch(function () { return null; });
      if ((j.kind === 'self' || (selfish && j.item === 'self')) && (!d || d.status >= 500 || d.status === 0 || (d.status === 200 && (!d.job || d.job.id !== j.id)))) {
        VER.polling = false; verSelfWait(j, 'gone'); return;   // setup took over and restarted it
      }
      if (!d || d.status >= 500 || d.status === 0) { if (++misses > 80) { flash('error', 'Lost contact with the Pi. The update may still finish; check again later.'); break; } continue; }
      misses = 0;
      if (d.status === 401) break;
      if (!d.job || d.job.id !== j.id) { flash('error', 'The Pi lost track of this update (did it restart?). Check again to see where things stand.'); break; }
      j = d.job; actOne('ver', j);
      if (selfish && j.item === 'self') S.selfUpd = true;
      if (j.state === 'running') continue;
      if (j.state === 'done' && selfish) { VER.polling = false; verSelfWait(j, 'done'); return; }
      if (j.state === 'done') {
        flash('ok', j.kind === 'refresh' ? 'Package lists refreshed.' : j.kind === 'install' || j.kind === 'sdimager' || j.kind === 'isoimager' ? 'Installed.' : 'Updated.');
        if (j.kind === 'install' || j.kind === 'sdimager' || (j.kind === 'all' && (j.items || []).indexOf('sdimager') >= 0)) sdLoad();
        if (j.kind === 'install' || j.kind === 'isoimager' || (j.kind === 'all' && (j.items || []).indexOf('isoimager') >= 0)) isoLoad();
      } else flash('error', j.error || 'The update failed.');
      break;
    }
    VER.polling = false;
    if (selfish) S.selfUpd = false;
    if (VER.view === 'list') await verCheck();   // shows the new state, then goes back to the short view 15 s later
    else if (VER.view === 'info') { await verFetch(); verPaint(); VER.sig = ''; }
    else {
      await verFetch(); VER.sig = ''; verKvPaint();
    }
  }

  function archText(a) {                                      // "64-bit (arm64)", or the mix a 32-bit OS on a 64-bit kernel gives
    if (!a) return null;
    var t = a.bits + '-bit' + (a.system ? ' (' + a.system + ')' : '');
    if (a.kernelBits && a.kernelBits !== a.bits) t += ', on a ' + a.kernelBits + '-bit kernel (' + a.kernel + ')';
    else if (!a.system && a.kernel) t += ' (' + a.kernel + ')';
    return t;
  }

  // ---------------------------------------------------------------- listing
  function crumbs(path) {
    var c = $('crumbs'); c.textContent = '';
    c.appendChild(el('a', { href: '#/', text: S.whole ? '/' : 'Top' }));
    var acc = '';
    (path ? path.split('/') : []).forEach(function (seg, i) {
      acc = join(acc, seg);
      if (i || !S.whole) c.appendChild(el('span', { cls: 'sep', text: '/' }));
      c.appendChild(el('a', { href: hashOf(acc), text: seg }));
    });
  }
  function icon(e) {
    if (e.type === 'dir') return el('span', { cls: 'ico dir', 'aria-hidden': 'true' });
    if (e.type === 'link') return el('span', { cls: 'ico link', text: 'LNK' });
    var t = e.type === 'file' ? (ext(e.name) || 'FILE').slice(0, 4) : 'DEV';
    return el('span', { cls: 'ico' + (t.length > 3 ? ' l4' : ''), text: t });        // 4 letters: smaller, so it fits on one line
  }
  try { $('showHidden').checked = localStorage.getItem('pfm.hidden') === '1'; } catch (x) {}
  $('showHidden').addEventListener('change', function () {
    try { localStorage.setItem('pfm.hidden', $('showHidden').checked ? '1' : '0'); } catch (x) {}
    if (S.path !== null) list(S.path);
  });
  function hq() { return $('showHidden').checked ? '&hidden=1' : ''; }

  // ---------------------------------------------------------------- sorting the file list (kept per device)
  var FSORT = { k: 'name', dirs: true }, FSORT_SHORT = { name: 'A\u2013Z', 'name-': 'Z\u2013A', 'new': 'Newest', old: 'Oldest', big: 'Largest', small: 'Smallest', type: 'Type' };
  try { var fs_ = JSON.parse(localStorage.getItem('pfm.fsort') || 'null'); if (fs_ && FSORT_SHORT[fs_.k]) { FSORT.k = fs_.k; FSORT.dirs = fs_.dirs !== false; } } catch (x) {}
  function fsortSave() { try { localStorage.setItem('pfm.fsort', JSON.stringify(FSORT)); } catch (x) {} }
  $('fileSort').value = FSORT.k;
  pickSelect($('fileSort'), { cls: 'btn small more', title: 'Sort by',
    text: function (x) { return 'Sort: ' + FSORT_SHORT[x ? x.value : FSORT.k]; },
    extra: function () { return ['-', { label: 'Folders first', check: function () { return FSORT.dirs; },
      fn: function () { FSORT.dirs = !FSORT.dirs; fsortSave(); if (S.path !== null) list(S.path); } }]; } });
  $('fileSort').addEventListener('change', function () { FSORT.k = $('fileSort').value; fsortSave(); if (S.path !== null) list(S.path); });
  var nameCmp = window.Intl && Intl.Collator ? new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' }).compare
    : function (a, b) { a = a.toLowerCase(); b = b.toLowerCase(); return a < b ? -1 : a > b ? 1 : 0; };
  function sortEntries(es) {
    var k = FSORT.k;
    function byName(a, b) { return nameCmp(a.name, b.name) || (a.name < b.name ? -1 : a.name > b.name ? 1 : 0); }
    function size(e) { return e.type === 'dir' ? -1 : (e.size || 0); }
    function ex(e) { return e.type === 'dir' ? '' : (ext(e.name) || '\uffff'); }     // no extension: after the rest
    return es.slice().sort(function (a, b) {
      if (FSORT.dirs && (a.type === 'dir') !== (b.type === 'dir')) return a.type === 'dir' ? -1 : 1;
      var r = 0;
      if (k === 'name-') return -byName(a, b);
      if (k === 'new') r = (b.mtime || 0) - (a.mtime || 0);
      else if (k === 'old') r = (a.mtime || 0) - (b.mtime || 0);
      else if (k === 'big') r = size(b) - size(a);
      else if (k === 'small') r = size(a) - size(b);
      else if (k === 'type') r = nameCmp(ex(a), ex(b));
      return r || byName(a, b);
    });
  }
  function list(path) {
    return api('list' + q(path) + hq()).then(function (d) {
      if (d.status === 401) return;
      if (d.status !== 200) { errorFlash(d); if (S.path === null || S.path === path) { if (path !== S.home && path) go(S.home); } else go(S.path); return; }
      if (S.listed !== d.path) S.sel.clear();
      S.path = d.path; S.listed = d.path; S.editing = null; setView('files'); crumbs(d.path);
      d.entries = sortEntries(d.entries);
      S.entries = d.entries.map(function (e) { return { name: e.name, type: e.type }; });
      var still = new Set(S.entries.map(function (e) { return e.name; }));
      S.sel.forEach(function (n) { if (!still.has(n)) S.sel.delete(n); });
      var rows = $('rows'); rows.textContent = '';
      if (d.path) rows.appendChild(el('tr', { cls: 'up' }, [el('td', { colSpan: 6 }, [el('a', { href: hashOf(parent(d.path)), text: '↰ Up one level' })])]));
      if (!d.entries.length) rows.appendChild(el('tr', {}, [el('td', { colSpan: 6, cls: 'empty', text: 'This folder is empty.' })]));
      var nd = 0, nf = 0;
      d.entries.forEach(function (e) {
        var p = join(d.path, e.name), nameCell, sizeCell, acts = el('td', { cls: 'actions' }), mi = [];
        if (e.type === 'dir') {
          nd++;
          nameCell = el('td', {}, [el('div', { cls: 'fname' }, [icon(e), el('a', { href: hashOf(p), text: e.name })])]);
          sizeCell = el('td', { cls: 'num', text: '—' });
        } else if (e.type === 'link') {
          nf++;
          nameCell = el('td', {}, [el('div', { cls: 'fname' }, [icon(e), el('span', { cls: 'n', text: e.name }), el('span', { cls: 'target', text: '→ ' + e.target })])]);
          sizeCell = el('td', { cls: 'num', text: '—' });
        } else {
          nf++;
          var dl = 'api/download' + q(p);
          nameCell = el('td', {}, [el('div', { cls: 'fname' }, [icon(e), e.type === 'file' ? el('a', { href: dl, text: e.name }) : el('span', { cls: 'n', text: e.name })])]);
          sizeCell = el('td', { cls: 'num', text: fmt(e.size) });
          if (e.type === 'file') {
            mi.push({ label: 'Download', icon: 'download', href: dl, hint: fmt(e.size) });
            if (!isZip(e.name)) mi.push({ label: 'Edit', icon: 'edit', href: '#edit/' + encodeURIComponent(p).replace(/%2F/g, '/') });
          }
        }
        // grouped: open / archive / manage / delete
        if (e.type === 'dir') mi.push({ label: 'Open', icon: 'open', href: hashOf(p) });
        if (e.type === 'dir') mi.push({ label: 'Download as a zip', icon: 'download', hint: 'the folder in one file', fn: function () { zipDownload(d.path, [e.name]); } });
        mi.push({ label: 'Info', icon: 'info', hint: e.type === 'file' ? 'dates, downloads' : e.type === 'dir' ? 'dates, items' : '', fn: function () { openInfo(p); } });
        if (e.type === 'dir' || e.type === 'file') {
          mi.push('-');
          if (isZip(e.name) && e.type === 'file') mi.push({ label: 'Extract\u2026', icon: 'extract', hint: 'to a new folder', fn: function () { unzipItem(d.path, e.name); } });
          if (!(isZip(e.name) && e.type === 'file')) mi.push({ label: 'Compress\u2026', icon: 'compress', hint: '.zip, .tar.gz or .7z', fn: function () { zipItems(d.path, [e.name], e.name); } });
          if (e.type === 'dir') mi.push({ label: 'Back up\u2026', icon: 'backup', hint: 'dated archive', fn: function () { backupFolder(p); } });
        }
        mi.push('-');
        mi.push({ label: 'Move\u2026', icon: 'move', hint: 'to another folder or drive', fn: function () { moveItems(d.path, [e.name]); } });
        if (e.type !== 'other') mi.push({ label: 'Copy\u2026', icon: 'copy', hint: 'or a duplicate here', fn: function () { moveItems(d.path, [e.name], true); } });
        mi.push({ label: 'Rename\u2026', icon: 'rename', fn: function () { renameItem(p, e.name); } });
        if (e.type !== 'link') mi.push({ label: 'Permissions and owner\u2026', icon: 'lock', hint: e.owner, fn: function () { openPerm(p, e); } });
        mi.push('-');
        mi.push({ label: 'Delete\u2026', icon: 'trash', danger: true, fn: function () { deleteItem(p, e.type === 'dir'); } });
        var mb = el('button', { type: 'button', cls: 'menubtn' }, [el('span', { cls: 'kebab' })]);
        mb.setAttribute('aria-haspopup', 'menu'); mb.setAttribute('aria-expanded', 'false'); mb.setAttribute('aria-label', 'Actions for ' + e.name);
        mb.addEventListener('click', function (ev) { ev.stopPropagation(); var m = selMenu(e, mi); openMenu(mb, m.title, m.items); });
        acts.appendChild(mb);
        var tr = el('tr', { cls: S.sel.has(e.name) ? 'picked' : '' });
        if (S.selecting) {
          var pick = el('input', { type: 'checkbox', cls: 'pick', checked: S.sel.has(e.name) });
          pick.setAttribute('aria-label', 'Select ' + e.name);
          pick.addEventListener('change', function () {
            if (pick.checked) S.sel.add(e.name); else S.sel.delete(e.name);
            tr.className = pick.checked ? 'picked' : ''; paintSel();
          });
          nameCell.firstChild.insertBefore(pick, nameCell.firstChild.firstChild);
          tr.addEventListener('click', function (ev) {
            if (ev.target.closest('a,button,input')) return;
            pick.checked = !pick.checked; pick.dispatchEvent(new Event('change'));
          });
        }
        [nameCell, sizeCell, el('td', { text: when(e.mtime) }),
          el('td', { cls: 'mono' }, [perm(e.mode, e.type) + ' ', el('span', { cls: 'muted', text: oct(e.mode) })]),
          el('td', { text: e.owner + ':' + e.group }), acts].forEach(function (td) { tr.appendChild(td); });
        rows.appendChild(tr);
      });
      paintSel();
      $('foot').textContent = nd + ' folder' + (nd === 1 ? '' : 's') + ' · ' + nf + ' file' + (nf === 1 ? '' : 's') +
        (d.hidden ? ' · ' + d.hidden + ' hidden' : '') + ' · ' + fmt(d.free) + ' free on this disk';
    }, function () { flash('error', 'The Pi did not answer.'); });
  }
  function after(d, okMsg) { if (d.status === 200) flash('ok', okMsg); else if (d.status !== 401) errorFlash(d); return list(S.path); }

  async function renameItem(p, name) {
    var v = await ask({ title: 'Rename or move', label: 'New name, a path from this folder (e.g. old/' + name + '), or a full path starting with /',
      value: name, ok: 'Rename' });
    if (!v || v === name) return;
    var to;
    if (v.charAt(0) === '/') to = v.slice(1);                    // a full path
    else if (v.indexOf('/') >= 0) to = join(parent(p), v);       // a path from this folder
    else to = v;                                                 // just a new name
    api('rename', { p: p, to: to }).then(function (d) { after(d, 'Renamed to "' + v + '".'); });
  }
  // ---------------------------------------------------------------- move
  var MV = { src: '', items: [], path: '', copy: false };
  function moveItems(src, items, copy) {
    MV.src = src; MV.items = items.slice(); MV.copy = !!copy;
    var verb = copy ? 'Copy' : 'Move';
    $('mvTitle').textContent = items.length === 1 ? verb + ' \u201c' + items[0] + '\u201d' : verb + ' ' + items.length + ' items';
    $('mvWhat').textContent = 'From ' + show(src) + '. Choose where to ' + verb.toLowerCase() + ' ' + (items.length === 1 ? 'it' : 'them') + ', then tap ' + verb + ' here.' +
      (copy ? ' Choosing this same folder makes a duplicate, named like \u201cname (copy)\u201d.' : '');
    $('mvRepl').checked = $('overwrite').checked; $('mvErr').textContent = '';
    mvNote(); mvPlaces(); mvGo(src);
    $('mv').hidden = false;
  }
  function mvNote() {
    $('mvNote').textContent = (MV.copy ? 'Copies keep their permissions and dates (and owners in admin mode). Links are copied as links.' :
      'Moving to another drive (like a USB stick) copies each item first and deletes the original only once it\u2019s all there.') +
      ($('mvRepl').checked ? ' A file that replaces another ' + (keepPerm() ? 'keeps that file\u2019s owner, group and permissions' : 'keeps its own permissions (Keep permissions when replacing is off in Options)') + '. Folders are never replaced.' : '');
  }
  $('mvRepl').addEventListener('change', function () { $('mvErr').textContent = ''; mvNote(); });
  async function mvPlaces() {
    var box = $('mvPlaces'); box.textContent = '';
    function chip(label, path) {
      var b = el('button', { type: 'button', cls: 'btn small' }, [el('span', { cls: 'pick-l', text: label })]);
      b.setAttribute('data-p', path);
      b.addEventListener('click', function () { mvGo(path); }); box.appendChild(b);
    }
    chip('Home', S.home || ''); if (S.whole) chip('/', '');
    if (!S.whole) return;
    var d = await api('sysinfo');
    if (d.status !== 200) return;
    (d.disks || []).forEach(function (k) {
      if (!/^\/(media|mnt|srv|run\/media)\//.test(k.mount)) return;
      chip(k.mount.split('/').pop() + ' (' + fmt(k.free) + ' free)', k.mount.slice(1));
    });
    mvPaintPlaces();
  }
  function mvPaintPlaces() {
    Array.prototype.forEach.call($('mvPlaces').children, function (b) { b.classList.toggle('on', b.getAttribute('data-p') === MV.path); });
  }
  async function mvGo(path) {
    var d = await api('list' + q(path) + hq());
    if (d.status === 401) return;
    if (d.status !== 200) { $('mvErr').textContent = d.error || 'Can\u2019t open that folder.'; return; }
    MV.path = d.path; $('mvErr').textContent = '';
    $('mvPath').textContent = show(d.path);
    var list = $('mvList'); list.textContent = '';
    if (d.path) list.appendChild(el('button', { type: 'button', cls: 'pick-item dir', text: '\u2190 Up one level' })).addEventListener('click', function () { mvGo(parent(d.path)); });
    var n = 0;
    d.entries.forEach(function (e) {
      if (e.type !== 'dir') return;
      n++;
      var self = d.path === MV.src && MV.items.indexOf(e.name) >= 0;
      var b = el('button', { type: 'button', cls: 'pick-item dir', disabled: self }, [el('span', { text: e.name + '/' }), self ? el('small', { text: MV.copy ? 'being copied' : 'being moved' }) : null]);
      if (!self) b.addEventListener('click', function () { mvGo(join(d.path, e.name)); });
      list.appendChild(b);
    });
    if (!n) list.appendChild(el('div', { cls: 'pick-item muted', text: 'No folders in here.' }));
    var here = d.path === MV.src;
    $('mvOk').disabled = here && !MV.copy;
    $('mvOk').textContent = mvOkText();
    mvPaintPlaces();
  }
  $('mvNew').addEventListener('click', async function () {
    var n = await ask({ title: 'New folder in ' + show(MV.path), label: 'Folder name', ok: 'Create' });
    if (!n) return;
    var d = await api('mkdir', { p: MV.path, name: n });
    if (d.status === 200) mvGo(join(MV.path, n.trim())); else if (d.status !== 401) $('mvErr').textContent = d.error || 'Couldn\u2019t make the folder.';
  });
  function mvOkText() { return MV.path === MV.src ? (MV.copy ? 'Make a copy here' : 'Already here') : MV.copy ? 'Copy here' : 'Move here'; }
  function mvClose() { $('mv').hidden = true; }
  $('mvCancel').addEventListener('click', mvClose);
  $('mv').addEventListener('click', function (e) { if (e.target === $('mv')) mvClose(); });
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && !$('mv').hidden && $('modal').hidden) mvClose(); });
  $('mvOk').addEventListener('click', async function () {
    var dest = MV.path, b = $('mvOk');
    b.disabled = true; b.textContent = MV.copy ? 'Copying\u2026' : 'Moving\u2026';
    var d = await api('move', { p: MV.src, items: MV.items, dest: dest, replace: $('mvRepl').checked, keep: keepPerm(), copy: MV.copy }, { timeout: 60000 });
    b.disabled = false; b.textContent = mvOkText();
    if (d.status === 401) return;
    if (d.status !== 200) {
      if (d.status === 403) { mvClose(); errorFlash(d); } else $('mvErr').textContent = d.error || (MV.copy ? 'Copying failed.' : 'Moving failed.');
      return;
    }
    mvClose();
    if (S.selecting) setSelecting(false);
    var n = d.moved.length;
    if (d.failed.length) flash('error', (n ? 'Moved ' + n + '. ' : '') + (MV.copy ? 'Not copied: ' : 'Not moved: ') + d.failed.slice(0, 3).map(function (f) { return f.name + ' (' + f.error + ')'; }).join('; ') + (d.failed.length > 3 ? ' \u2026' : ''));
    else if (n) flash('ok', 'Moved ' + (n === 1 ? '\u201c' + d.moved[0] + '\u201d' : n + ' items') + ' to ' + show(dest) + (d.replaced.length ? ', replacing ' + d.replaced.length + ' file' + (d.replaced.length === 1 ? '' : 's') : '') + '.');
    if (d.job) trackZip(d.job);
    list(S.path);
  });

  // ---------------------------------------------------------------- file info
  function day(t) { return new Date(t * 1000).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' }); }
  function infoWhen(t) { return t ? [when(t), el('small', { text: ago(t) })] : null; }
  async function openInfo(p) {
    var kv = $('infoKv'); kv.textContent = ''; $('infoNote').textContent = '';
    $('infoTitle').textContent = p.split('/').pop(); $('infoPath').textContent = '/' + p;
    kv.appendChild(el('dt', { text: 'Loading…' })); $('info').hidden = false;
    setTimeout(function () { $('infoClose').focus(); }, 30);
    var d = await api('info' + q(p));
    if ($('info').hidden || $('infoPath').textContent !== '/' + p) return;
    kv.textContent = '';
    if (d.status !== 200) { kv.appendChild(el('dt', { text: d.error || 'Couldn’t read this.' })); return; }
    function row(k, v) { if (v === null || v === undefined || v === false) return; kv.appendChild(el('dt', { text: k })); kv.appendChild(el('dd', {}, [].concat(v))); }
    function sep() { kv.appendChild(el('div', { cls: 'sep' })); }
    var ext = d.type === 'file' && /(\.tar)?\.([A-Za-z0-9]{1,8})$/.exec(d.name);
    row('Kind', d.type === 'dir' ? 'Folder' : d.type === 'link' ? 'Symbolic link' : d.type !== 'file' ? 'Special file (' + d.what + ')' :
      !ext ? 'File' : isZip(d.name) ? 'Archive (' + ext[0] + ')' : ext[2].toUpperCase() + ' file');
    if (d.type === 'link') row('Points to', d.target);
    if (d.type === 'file') row('Size', [fmt(d.size), d.size >= 1024 ? el('small', { text: d.size.toLocaleString() + ' bytes' }) : null]);
    if (d.type === 'dir') row('Inside', d.items === null ? 'No permission to look inside' : d.items > 100000 ? 'Over 100,000 items' :
      d.items + (d.items === 1 ? ' item' : ' items') + (d.items ? ' (' + d.folders + (d.folders === 1 ? ' folder, ' : ' folders, ') + (d.items - d.folders) + ' other)' : ''));
    sep();
    row('Modified', infoWhen(d.mtime));
    row('Created', d.created ? infoWhen(d.created) : ['Not recorded', el('small', { text: 'this drive’s file system doesn’t keep it' })]);
    var h = d.history;
    if (h) {
      row('Uploaded', h.uploaded ? infoWhen(h.uploaded) : ['Not through Pi-Manager', el('small', { text: 'since ' + day(h.since) })]);
      row('Downloads', (h.downloads || 0) === 0 ? 'None' : h.downloads === 1 ? 'Once' : h.downloads + ' times');
      row('Last downloaded', h.lastDownload ? infoWhen(h.lastDownload) : 'Never');
    }
    sep();
    row('Owner', d.owner + ':' + d.group);
    if (d.type !== 'link') row('Permissions', [perm(d.mode, d.type) + ' ', el('span', { cls: 'muted', text: oct(d.mode) })]);
    if (h) $('infoNote').textContent = 'Pi-Manager has counted uploads and downloads since ' + day(h.since) + ', and only for files that go through Pi-Manager. Copies made other ways (scp, Samba, a USB stick) aren’t counted, and a download counts once it has finished.';
  }
  function closeInfo() { $('info').hidden = true; $('infoPath').textContent = ''; }
  $('infoClose').addEventListener('click', closeInfo);
  $('info').addEventListener('click', function (e) { if (e.target === $('info')) closeInfo(); });
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && !$('info').hidden) closeInfo(); });

  // ---------------------------------------------------------------- permissions and owner
  var PM = null, accounts = null;
  var PRESETS = {
    file: [['Only me', 0o600], ['Others can read', 0o644], ['My group can change', 0o664], ['Program or script', 0o755]],
    dir: [['Only me', 0o700], ['Others can look inside', 0o755], ['My group can change', 0o775], ['Everyone can change', 0o777]]
  };
  var permTyping = false;
  function permBoxes() { return Array.prototype.slice.call(document.querySelectorAll('.permgrid input[data-b]')); }
  function permRead() {
    var m = 0; permBoxes().forEach(function (b) { if (b.checked) m |= +b.getAttribute('data-b'); });
    if (PM.dir && $('permSgid').checked) m |= 0o2000;
    return m | (PM.e.mode & 0o1000);                       // keep a sticky bit (like /tmp) as it was
  }
  function permWrite(m) {
    permBoxes().forEach(function (b) { b.checked = !!(m & +b.getAttribute('data-b')); });
    $('permSgid').checked = !!(m & 0o2000);
    permPaint();
  }
  function can(m, sh) { return { r: !!(m & (4 << sh)), w: !!(m & (2 << sh)), x: !!(m & (1 << sh)) }; }
  function says(c, dir) {
    if (dir) {
      if (!c.r && !c.w && !c.x) return 'no access';
      if (!c.x) return c.r ? 'can see the names inside but not open anything (tick Open too)' : 'no access (Change needs Open too)';
      return (c.r ? 'can look inside' : 'can open files inside only if they know the name') + (c.w ? ', and add, rename or delete things in it' : '');
    }
    if (!c.r && !c.w && !c.x) return 'no access';
    var a = [];
    if (c.r) a.push('read it'); if (c.w) a.push('change it'); if (c.x) a.push('run it as a program');
    return 'can ' + a.join(', ').replace(/, ([^,]*)$/, ' and $1');
  }
  function permPaint() {
    var m = permRead(), sum = $('permSummary'), og = $('permOwner').value, gg = $('permGroup').value;
    $('permNum').textContent = oct(m);
    if (!permTyping) $('permOct').value = oct(m).replace(/^0(?=\d{3})/, '');   // (Safari keeps focus in the number box when a tick box is tapped)
    $('pwOwner').textContent = og; $('pwGroup').textContent = gg;
    sum.textContent = '';
    [[og + ' (the owner)', 6], ['Members of the ' + gg + ' group', 3], ['Everyone else', 0]].forEach(function (r) {
      sum.appendChild(el('li', { text: r[0] + ' ' + says(can(m, r[1]), PM.dir) + '.' }));
    });
    if (m & 0o002) sum.appendChild(el('li', { cls: 'warn', text: 'Anyone on the Pi can change ' + (PM.dir ? 'what is in this folder.' : 'this file.') }));
    if (!(m & 0o400)) sum.appendChild(el('li', { cls: 'warn', text: 'The owner can\u2019t read it either.' }));
    var ownerChange = og !== PM.e.owner || (PM.dir && $('permRec').checked);
    var groupNotMine = accounts && gg !== PM.e.group && !accounts.groups.some(function (g) { return g.name === gg && accounts.myGroups.indexOf(g.gid) >= 0; });
    var notMine = accounts && PM.e.owner !== (accounts.users.filter(function (u) { return u.uid === accounts.me; })[0] || {}).name;
    PM.needAdmin = !adminLeft() && (ownerChange || groupNotMine || notMine);
    $('permNote').textContent = PM.needAdmin ? (notMine ? 'This belongs to ' + PM.e.owner + ', so saving needs admin unlock (it will ask).'
      : 'Giving it to another owner or group needs admin unlock (it will ask when you save).') : '';
  }
  function fillSelect(sel, items, cur, label) {
    sel.textContent = '';
    var known = false, gHuman = el('optgroup', { label: label[0] }), gSys = el('optgroup', { label: label[1] });
    items.forEach(function (it) {
      var o = el('option', { value: it.name, text: it.name + (it.admin && it.name !== cur && !adminLeft() ? ' (needs admin)' : '') });
      if (it.name === cur) { o.selected = true; known = true; }
      (it.human ? gHuman : gSys).appendChild(o);
    });
    if (!known) { var o = el('option', { value: cur, text: cur }); o.selected = true; gHuman.insertBefore(o, gHuman.firstChild); }
    if (gHuman.children.length) sel.appendChild(gHuman); sel.appendChild(gSys);
  }
  async function openPerm(p, e) {
    if (!accounts) {
      var a = await api('accounts');
      if (a.status !== 200) { if (a.status !== 401) errorFlash(a); return; }
      accounts = a;
    }
    var dir = e.type === 'dir';
    PM = { p: p, e: e, dir: dir };
    $('permTitle').textContent = (dir ? 'Folder: ' : 'File: ') + e.name;
    $('permPath').textContent = show(p);
    $('phR').textContent = dir ? 'See inside' : 'Read'; $('phW').textContent = dir ? 'Change inside' : 'Change'; $('phX').textContent = dir ? 'Open' : 'Run';
    var meName = (accounts.users.filter(function (u) { return u.uid === accounts.me; })[0] || {}).name;
    var humanUsers = accounts.users.map(function (u) { return { name: u.name, human: u.human, admin: u.uid !== accounts.me }; });
    var first = [meName, 'root', 'www-data'];                 // the usual choices at the top, then A-Z
    humanUsers.sort(function (x, y) {
      var i = first.indexOf(x.name), j = first.indexOf(y.name);
      if (i < 0) i = 99; if (j < 0) j = 99;
      return i - j || x.name.localeCompare(y.name);
    });
    var myNames = accounts.groups.filter(function (g) { return accounts.myGroups.indexOf(g.gid) >= 0; }).map(function (g) { return g.name; });
    fillSelect($('permOwner'), humanUsers, e.owner, ['Users, root and the web server', 'Other system accounts']);
    fillSelect($('permGroup'), accounts.groups.map(function (g) { var mine = myNames.indexOf(g.name) >= 0; return { name: g.name, human: mine, admin: !mine }; }), e.group, ['Your groups', 'Other groups']);
    if (e.owner !== meName && !adminLeft()) Array.prototype.forEach.call($('permGroup').options, function (o) { if (o.value !== e.group && o.text.indexOf('(needs') < 0) o.text += ' (needs admin)'; });
    $('permRecWrap').hidden = !dir; $('permRec').checked = false; $('permSgidWrap').hidden = !dir;
    var pr = $('permPresets'); pr.textContent = '';
    PRESETS[dir ? 'dir' : 'file'].forEach(function (x) {
      var b = el('button', { type: 'button', text: x[0] }); b.title = oct(x[1]);
      b.addEventListener('click', function () { permWrite(x[1] | (PM.dir && $('permSgid').checked ? 0o2000 : 0)); });
      pr.appendChild(b);
    });
    $('permErr').textContent = ''; $('permSave').disabled = false; $('permSave').textContent = 'Save';
    document.querySelector('#perm .perm-adv').open = false;
    permWrite(e.mode);
    $('perm').hidden = false;
    setTimeout(function () { permBoxes()[0].focus(); }, 30);
  }
  function closePerm() { $('perm').hidden = true; PM = null; }
  function permChanged() {
    if (!PM) return false;
    return $('permOwner').value !== PM.e.owner || $('permGroup').value !== PM.e.group || (PM.dir && $('permRec').checked) || (permRead() & 0o3777) !== (PM.e.mode & 0o3777);
  }
  async function permClose() {                 // Cancel, Esc or a tap outside: changes made? ask first
    if (!permChanged()) return closePerm();
    var a = await ask({ title: 'Save your changes?', input: false, ok: 'Save', alt: 'Don\u2019t save', cancel: 'Keep editing',
      text: 'You changed the permissions or owner of \u201c' + PM.e.name + '\u201d and haven\u2019t saved them yet.' });
    if (a === 'alt') closePerm();
    else if (a === true) $('permForm').requestSubmit ? $('permForm').requestSubmit() : $('permSave').click();
  }
  UNSAVED.push({ name: 'permission', count: function () { return !$('perm').hidden && permChanged() ? 1 : 0; },
    save: async function () { $('permSave').click(); await sleep(50); for (var i = 0; i < 600 && !$('perm').hidden && $('permSave').disabled; i++) await sleep(100); return $('perm').hidden; },
    discard: closePerm, keeps: function () { return false; } });
  permBoxes().forEach(function (b) {
    b.addEventListener('change', function () { $('permErr').textContent = ''; permPaint(); });
    b.parentNode.addEventListener('click', function (ev) {          // the whole cell is the tap target, not just the small box
      if (ev.target !== b) { b.checked = !b.checked; b.dispatchEvent(new Event('change')); }
    });
  });
  pickSelect($('permOwner'), { cls: 'pick field-pick' }); pickSelect($('permGroup'), { cls: 'pick field-pick' });
  ['permOwner', 'permGroup', 'permRec', 'permSgid'].forEach(function (id) { $(id).addEventListener('change', permPaint); });
  $('permOct').addEventListener('input', function () {
    var v = $('permOct').value.trim();
    if (/^[0-2]?[0-7]{3}$/.test(v)) { $('permErr').textContent = ''; permTyping = true; try { permWrite(parseInt(v, 8)); } finally { permTyping = false; } }
    else $('permErr').textContent = v ? 'Use 3 digits from 0 to 7, like 644 or 755.' : '';
  });
  $('permCancel').addEventListener('click', permClose);
  $('perm').addEventListener('click', function (ev) { if (ev.target === $('perm')) permClose(); });
  $('perm').addEventListener('keydown', function (ev) { if (ev.key === 'Escape' && $('modal').hidden) { ev.stopPropagation(); permClose(); } });
  $('permForm').addEventListener('submit', async function (ev) {
    ev.preventDefault();
    if (!PM) return;
    var m = permRead(), og = $('permOwner').value, gg = $('permGroup').value, rec = PM.dir && $('permRec').checked, st = PM;
    var chown = og !== st.e.owner || gg !== st.e.group || rec, chmod = (m & 0o3777) !== (st.e.mode & 0o3777);
    if (!chown && !chmod) { closePerm(); return; }
    if (rec && !(await ask({ title: 'Change everything inside?', danger: true, input: false, ok: 'Change all',
      text: 'Every file and folder inside ' + show(st.p) + ' will belong to ' + og + ' (group ' + gg + '). ' + W('This can\u2019t be undone in one step.') }))) return;
    if (st.needAdmin) {
      $('perm').hidden = true;
      await unlockAdmin(true, 'Saving the owner and permissions of \u201c' + st.e.name + '\u201d');
      if (!adminLeft()) { $('perm').hidden = false; return; }
      $('perm').hidden = false;
    }
    $('permSave').disabled = true; $('permSave').textContent = 'Saving\u2026'; $('permErr').textContent = '';
    var d, bad = function (d) { $('permSave').disabled = false; $('permSave').textContent = 'Save'; if (d.status !== 401) $('permErr').textContent = d.error || 'Failed.'; };
    if (chown) {
      d = await api('chown', { p: st.p, owner: og, group: gg, recursive: rec }, { timeout: rec ? 0 : 30000 });
      if (d.status !== 200) return bad(d);
    }
    if (chmod) {
      d = await api('chmod', { p: st.p, mode: oct(m).replace(/^0(?=\d{3})/, '') }, { timeout: 30000 });
      if (d.status !== 200) return bad(d);
    }
    $('permSave').textContent = 'Save';
    closePerm();
    flash('ok', 'Saved "' + st.e.name + '": ' + og + ':' + gg + ', ' + perm(m, st.e.type) + ' (' + oct(m) + ')' + (rec ? ', and everything inside.' : '.'));
    list(S.path);
  });
  async function deleteItem(p, isDir) {
    var rec = false;
    if (isDir) {
      var c = await ask({ title: 'Delete folder', danger: true, ok: 'Delete', label: 'Type DELETE to also remove everything inside it',
        text: show(p) + '\nLeave the box empty to delete it only if it is empty. ' + W('This cannot be undone.') });
      if (c === null) return; rec = c.trim() === 'DELETE';
    } else {
      var ok = await ask({ title: 'Delete file', text: show(p) + '\n' + W('This cannot be undone.'), input: false, danger: true, ok: 'Delete' });
      if (!ok) return;
    }
    api('delete', { p: p, recursive: rec }).then(function (d) { after(d, 'Deleted "' + base(p) + '".'); });
  }
  // ---------------------------------------------------------------- drop-down lists as a button + our menu
  // The <select> stays (hidden) and keeps the value, so code reading .value or listening for 'change' is
  // unchanged; the button shows the chosen option and opens the same menu as More / Options / Filter.
  function pickSelect(sel, o) {
    o = o || {};
    var btn = el('button', { type: 'button', cls: o.cls || 'pick' }), lab = el('span', { cls: 'pick-l' });
    btn.appendChild(lab); btn.appendChild(el('span', { cls: 'caret' })).setAttribute('aria-hidden', 'true');
    btn.setAttribute('aria-haspopup', 'menu'); btn.setAttribute('aria-expanded', 'false');
    if (sel.id) btn.id = sel.id + 'Btn';
    var name = o.title || sel.getAttribute('aria-label') || '';
    if (!name && sel.parentNode.tagName === 'LABEL') { var sp = sel.parentNode.querySelector('span'); if (sp) name = sp.textContent; }
    sel.hidden = true; sel.tabIndex = -1; sel.setAttribute('aria-hidden', 'true');
    sel.parentNode.insertBefore(btn, sel);
    function paint() {
      var x = sel.selectedIndex >= 0 ? sel.options[sel.selectedIndex] : null;
      lab.textContent = o.text ? o.text(x) : (o.prefix || '') + (x ? x.text : 'Choose\u2026');
      btn.disabled = sel.disabled; btn.setAttribute('aria-label', (name ? name + ': ' : '') + (x ? x.text : 'none chosen'));
    }
    var P = HTMLSelectElement.prototype;
    ['value', 'selectedIndex', 'disabled'].forEach(function (k) {
      var d = Object.getOwnPropertyDescriptor(P, k);
      Object.defineProperty(sel, k, { configurable: true, get: function () { return d.get.call(sel); }, set: function (v) { d.set.call(sel, v); paint(); } });
    });
    if (window.MutationObserver) new MutationObserver(paint).observe(sel, { childList: true, subtree: true, attributes: true, characterData: true });
    sel.addEventListener('change', paint);
    btn.addEventListener('click', function () {
      var items = [];
      function add(x) {
        items.push({ label: x.text, disabled: x.disabled, radio: function () { return sel.selectedIndex >= 0 && sel.options[sel.selectedIndex] === x; },
          fn: function () { if (sel.options[sel.selectedIndex] !== x) { sel.selectedIndex = x.index; sel.dispatchEvent(new Event('change', { bubbles: true })); } } });
      }
      Array.prototype.forEach.call(sel.children, function (c) {
        if (c.tagName === 'OPTGROUP') { if (c.children.length) { items.push({ head: c.label }); Array.prototype.forEach.call(c.children, add); } }
        else add(c);
      });
      if (o.extra) items = items.concat(o.extra());
      openMenu(btn, name, items);
    });
    paint();
    sel.pick = btn;
    return btn;
  }

  // ---------------------------------------------------------------- pop-up menu (rows and toolbar)
  var menuFrom = null, menuAt = { top: 0, left: 0 };
  function closeMenu(refocus) {
    if (!menuFrom) return;
    $('menu').hidden = true; $('menuShade').hidden = true;
    menuFrom.setAttribute('aria-expanded', 'false');
    if (refocus) menuFrom.focus();
    menuFrom = null;
  }
  function isZip(n) { return /\.(zip|7z|tar|tgz|tbz2?|txz)$|\.tar\.(gz|bz2|xz)$/i.test(n); }
  var MENU_ICONS = {
    open: 'M3 7.5A2.5 2.5 0 0 1 5.5 5H9l2 2h7.5A2.5 2.5 0 0 1 21 9.5v7a2.5 2.5 0 0 1-2.5 2.5h-13A2.5 2.5 0 0 1 3 16.5z',
    download: 'M12 4v11M7.5 10.5 12 15l4.5-4.5M5 19.5h14',
    edit: 'M4 20h4L19 9a2.1 2.1 0 0 0-4-4L4 16zM13.5 6.5l4 4',
    extract: 'M3.5 5h17v4h-17zM5 9v9.5A1.5 1.5 0 0 0 6.5 20h11a1.5 1.5 0 0 0 1.5-1.5V9M12 17.5v-6M9.5 14 12 11.5l2.5 2.5',
    compress: 'M3.5 5h17v4h-17zM5 9v9.5A1.5 1.5 0 0 0 6.5 20h11a1.5 1.5 0 0 0 1.5-1.5V9M12 11.5v6M9.5 15 12 17.5l2.5-2.5',
    backup: 'M3.5 12a8.5 8.5 0 1 0 2.6-6.1L3.5 8.5M3.5 4v4.5H8M12 7.5V12l3 2',
    rename: 'M4 7V5h16v2M12 5v14M9 19h6',
    lock: 'M6 11h12v9H6zM8.5 11V8a3.5 3.5 0 0 1 7 0v3',
    trash: 'M4 7h16M9.5 7V4.5h5V7M6 7l1 13h10l1-13M10 11v5.5M14 11v5.5',
    folderPlus: 'M3 7.5A2.5 2.5 0 0 1 5.5 5H9l2 2h7.5A2.5 2.5 0 0 1 21 9.5v7a2.5 2.5 0 0 1-2.5 2.5h-13A2.5 2.5 0 0 1 3 16.5zM12 10.5v5M9.5 13h5',
    filePlus: 'M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8zM14 3v5h5M12 11.5v5M9.5 14h5',
    terminal: 'M3.5 5h17v14h-17zM7 9.5l3 2.5-3 2.5M12.5 15h4.5',
    info: 'M12 3.5a8.5 8.5 0 1 1 0 17 8.5 8.5 0 0 1 0-17zM12 11v5.5M12 7.5v.5',
    copy: 'M8.5 8.5h10v11h-10zM15.5 8.5V4.5h-10v11h3',
    move: 'M3 7.5A2.5 2.5 0 0 1 5.5 5H9l2 2h7.5A2.5 2.5 0 0 1 21 9.5v7a2.5 2.5 0 0 1-2.5 2.5h-13A2.5 2.5 0 0 1 3 16.5zM8.5 13h6.5M12.5 10.5 15 13l-2.5 2.5'
  };
  function menuIcon(name) {
    var ns = 'http://www.w3.org/2000/svg', svg = document.createElementNS(ns, 'svg'), path = document.createElementNS(ns, 'path');
    svg.setAttribute('viewBox', '0 0 24 24'); svg.setAttribute('aria-hidden', 'true'); svg.setAttribute('class', 'mi-i');
    path.setAttribute('d', MENU_ICONS[name] || ''); svg.appendChild(path); return svg;
  }
  function openMenu(btn, title, items) {
    var again = menuFrom === btn; closeMenu(false); if (again) return;
    var box = $('menuItems'); box.textContent = ''; $('menuTitle').textContent = title || '';
    var checks = [];
    items.forEach(function (it) {
      if (it === '-') { if (box.lastChild && box.lastChild.tagName !== 'HR') box.appendChild(el('hr')); return; }
      if (it.head) { box.appendChild(el('div', { cls: 'mi-h', text: it.head })); return; }
      var kids = [it.icon ? menuIcon(it.icon) : null, el('span', { cls: 'mi-l', text: it.label }), it.hint ? el('small', { text: it.hint }) : null];
      var m = it.href ? el('a', { cls: 'mi', href: it.href }, kids) : el('button', { type: 'button', cls: 'mi' }, kids);
      if (it.danger) m.classList.add('danger');
      m.setAttribute('role', 'menuitem'); m.tabIndex = -1;
      if (it.disabled) { m.disabled = true; m.classList.add('off'); }
      if (it.radio !== undefined) {                     // one choice of several (a drop-down list): picking closes the menu
        var on = !!it.radio();
        m.setAttribute('role', 'menuitemradio'); m.setAttribute('aria-checked', on ? 'true' : 'false'); m.classList.add('mradio'); m.classList.toggle('checked', on);
        m.textContent = '';
        m.appendChild(el('span', { cls: 'mdot' })).setAttribute('aria-hidden', 'true');
        m.appendChild(el('span', { cls: 'mi-l' }, [it.label, it.hint ? el('small', { text: it.hint }) : null]));
        m.addEventListener('click', function () { closeMenu(true); it.fn(); });
        box.appendChild(m); return;
      }
      if (it.check !== undefined) {                     // a tick box: the menu stays open so you can see it change
        var paintCheck = function () { var on = !!it.check(); m.setAttribute('aria-checked', on ? 'true' : 'false'); m.classList.toggle('checked', on); };
        m.setAttribute('role', 'menuitemcheckbox'); m.classList.add('mcheck'); paintCheck(); checks.push(paintCheck);
        m.textContent = '';
        m.appendChild(el('span', { cls: 'mbox' })).setAttribute('aria-hidden', 'true');
        m.appendChild(el('span', { cls: 'mi-l' }, [it.label, it.hint ? el('small', { text: it.hint }) : null]));
        if (it.count !== undefined) m.appendChild(el('span', { cls: 'mi-c', text: String(it.count) }));
        m.addEventListener('click', function () { it.fn(); checks.forEach(function (p) { p(); }); });
        box.appendChild(m); return;
      }
      m.addEventListener('click', function () { closeMenu(false); if (it.fn) it.fn(); });
      box.appendChild(m);
    });
    if (box.lastChild && box.lastChild.tagName === 'HR') box.removeChild(box.lastChild);
    var menu = $('menu'); menu.hidden = false; $('menuShade').hidden = false;
    menuFrom = btn; btn.setAttribute('aria-expanded', 'true');
    menu.style.left = '0px'; menu.style.top = '0px';
    var r = btn.getBoundingClientRect(); menuAt = { top: r.top, left: r.left };
    var mw = menu.offsetWidth, mh = menu.offsetHeight, vw = window.innerWidth, vh = window.innerHeight;
    var left = Math.min(Math.max(8, r.right - mw), vw - mw - 8), top = r.bottom + 6;
    if (top + mh > vh - 8) top = Math.max(8, r.top - mh - 6);                 // no room below: open upwards
    menu.style.left = left + 'px'; menu.style.top = top + 'px';
    var first = box.querySelector('.mi.checked:not(.mcheck)') || box.querySelector('.mi:not([disabled])'); if (first) {
      try { first.focus({ preventScroll: true }); } catch (e) { first.focus(); }
      if (first.offsetTop + first.offsetHeight > menu.clientHeight) menu.scrollTop = first.offsetTop - menu.clientHeight / 2;   // the chosen one in view (only the menu scrolls)
    }
  }
  $('menuShade').addEventListener('click', function () { closeMenu(false); });
  window.addEventListener('resize', function () { closeMenu(false); });
  window.addEventListener('scroll', function (e) {               // close only if what scrolled moves the button the menu hangs from
    if (!menuFrom || window.innerWidth <= 700) return;
    var r = menuFrom.getBoundingClientRect();                   // (a scroll event that didn't move it, e.g. Chrome restoring
    if (Math.abs(r.top - menuAt.top) > 2 || Math.abs(r.left - menuAt.left) > 2) closeMenu(false);   //  the position after a reload, is ignored)
  }, true);
  window.addEventListener('hashchange', function () { closeMenu(false); });
  $('menu').addEventListener('keydown', function (e) {
    var all = Array.prototype.slice.call($('menuItems').querySelectorAll('.mi')), i = all.indexOf(document.activeElement);
    if (e.key === 'ArrowDown') { e.preventDefault(); all[(i + 1) % all.length].focus(); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); all[(i - 1 + all.length) % all.length].focus(); }
    else if (e.key === 'Home') { e.preventDefault(); all[0].focus(); }
    else if (e.key === 'End') { e.preventDefault(); all[all.length - 1].focus(); }
    else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); closeMenu(true); }
    else if (e.key === 'Tab') closeMenu(false);
  });
  // Keep permissions when replacing (on unless turned off; remembered on this device): a file that replaces
  // another, by upload or move, keeps the replaced file's owner, group and permissions
  function keepPerm() { try { return localStorage.getItem('pfm.keepPerm') !== '0'; } catch (x) { return true; } }
  // Options: show hidden files (remembered on this device) and replace existing files (off again after a reload, to be safe)
  function optFlip(id) { var c = $(id); c.checked = !c.checked; c.dispatchEvent(new Event('change')); optPaint(); return c.checked; }
  function optPaint() {
    var on = [];
    if ($('showHidden').checked) on.push('showing hidden files');
    if ($('overwrite').checked) on.push('uploads replace files with the same name');
    if (!keepPerm()) on.push('replaced files get new permissions');
    $('optN').hidden = !on.length; $('optN').textContent = on.length;
    $('optBtn').setAttribute('aria-label', 'Options' + (on.length ? ', ' + on.length + ' on' : ''));
    $('optOn').hidden = !on.length;
    $('optOn').textContent = on.length ? 'On: ' + on.join(' · ') + '.' : '';
  }
  $('optBtn').addEventListener('click', function () {
    openMenu($('optBtn'), 'Options', [
      { label: 'Show hidden files', hint: 'names starting with a dot', check: function () { return $('showHidden').checked; }, fn: function () { optFlip('showHidden'); } },
      { label: 'Replace existing files', hint: 'when an upload has the same name', check: function () { return $('overwrite').checked; }, fn: function () { optFlip('overwrite'); } },
      { label: 'Keep permissions when replacing', hint: 'owner, group and permissions stay', check: keepPerm,
        fn: function () { try { localStorage.setItem('pfm.keepPerm', keepPerm() ? '0' : '1'); } catch (x) {} optPaint(); } }
    ]);
  });
  optPaint();
  $('moreBtn').addEventListener('click', function () {
    openMenu($('moreBtn'), show(S.path || ''), [
      { label: 'New folder\u2026', icon: 'folderPlus', fn: function () { $('mkdirBtn').click(); } },
      { label: 'New file\u2026', icon: 'filePlus', fn: function () { $('mkfileBtn').click(); } },
      '-',
      { label: S.path || !S.whole ? 'Back up this folder\u2026' : 'Back up this folder (open a folder first)', icon: 'backup', hint: 'dated archive', fn: function () { $('backupBtn').click(); } },
      '-',
      { label: 'Open a terminal here', icon: 'terminal', fn: function () { TM.openHere = S.path || ''; location.hash = '#term'; } }
    ]);
  });

  // ---------------------------------------------------------------- select mode, zip and backup
  function paintSel() {
    var n = S.sel.size, all = S.entries.length;
    document.body.classList.toggle('selecting', S.selecting);
    $('selbar').hidden = !S.selecting; $('selBtn').setAttribute('aria-pressed', S.selecting ? 'true' : 'false');
    $('selBtn').textContent = S.selecting ? 'Selecting' : 'Select';
    $('selCount').textContent = n ? n + ' selected' : 'Select all';
    $('selAll').checked = n > 0 && n === all; $('selAll').indeterminate = n > 0 && n < all;
    $('selZip').disabled = $('selDel').disabled = $('selMove').disabled = $('selCopy').disabled = !n;
    $('selDl').disabled = !picked().some(function (e) { return e.type === 'file' || e.type === 'dir'; });
  }
  function setSelecting(on) { S.selecting = on; S.sel.clear(); list(S.path); }
  $('selBtn').addEventListener('click', function () { setSelecting(!S.selecting); });
  $('selDone').addEventListener('click', function () { setSelecting(false); });
  $('selAll').addEventListener('change', function () {
    S.sel.clear();
    if ($('selAll').checked) S.entries.forEach(function (e) { S.sel.add(e.name); });
    list(S.path);
  });
  // ⋯ on a row that is one of several ticked items: Compress and Delete act on all of them
  function selMenu(e, mi) {
    var n = S.sel.size;
    if (!S.selecting || n < 2 || !S.sel.has(e.name)) return { title: e.name, items: mi };
    var own = mi.filter(function (it) { return it === '-' || !/^(Compress|Delete|Move|Copy|Download)/.test(it.label); });
    return { title: n + ' selected', items: [
      { label: 'Download ' + n + ' selected as a zip', icon: 'download', hint: 'one file', fn: function () { $('selDl').click(); } },
      { label: 'Move ' + n + ' selected\u2026', icon: 'move', hint: 'to another folder or drive', fn: function () { $('selMove').click(); } },
      { label: 'Copy ' + n + ' selected\u2026', icon: 'copy', fn: function () { $('selCopy').click(); } },
      { label: 'Compress ' + n + ' selected\u2026', icon: 'compress', hint: '.zip, .tar.gz or .7z', fn: function () { $('selZip').click(); } },
      { label: 'Delete ' + n + ' selected\u2026', icon: 'trash', danger: true, fn: function () { $('selDel').click(); } },
      '-'].concat(own) };
  }
  function picked() { return S.entries.filter(function (e) { return S.sel.has(e.name); }); }
  $('selCopy').addEventListener('click', function () {
    var items = picked().map(function (e) { return e.name; });
    if (items.length) moveItems(S.path, items, true);
  });
  $('selMove').addEventListener('click', function () {
    var items = picked().map(function (e) { return e.name; });
    if (items.length) moveItems(S.path, items);
  });
  $('selDl').addEventListener('click', function () {
    var p = picked(), ok = p.filter(function (e) { return e.type === 'file' || e.type === 'dir'; });
    if (!ok.length) return;
    zipDownload(S.path, ok.map(function (e) { return e.name; }), p.length - ok.length);
  });
  // Download as zip: the Pi makes the zip as it sends it (nothing is saved on the Pi), so it starts at once and the
  // browser shows it growing (with no total, which isn't known until the end).
  async function zipDownload(dir, names, left) {
    var d = await api('zipdl/prepare', { p: dir, items: names });
    if (d.status !== 200) { if (d.status !== 401) errorFlash(d); return; }
    var a = el('a', { href: 'api/zipdl?t=' + encodeURIComponent(d.t) });
    a.download = d.name; a.hidden = true;
    document.body.appendChild(a); a.click(); a.remove();
    flash('ok', 'Downloading ' + d.name + '. The Pi zips it as it sends it, so your browser shows no total size.' +
      (left ? ' ' + left + (left === 1 ? ' link or special file was' : ' links or special files were') + ' left out.' : ''));
  }
  $('selZip').addEventListener('click', function () {
    var items = picked().map(function (e) { return e.name; });
    if (!items.length) return;
    zipItems(S.path, items, items.length === 1 ? items[0] : (base(S.path) || 'files') + '-selection');
  });
  $('selDel').addEventListener('click', async function () {
    var items = picked(); if (!items.length) return;
    var dirs = items.some(function (e) { return e.type === 'dir'; });
    var names = items.slice(0, 6).map(function (e) { return e.name; }).join(', ') + (items.length > 6 ? ' and ' + (items.length - 6) + ' more' : '');
    var c = await ask({ title: 'Delete ' + items.length + ' item' + (items.length === 1 ? '' : 's'), danger: true, ok: 'Delete',
      text: names + '\n' + W('This cannot be undone.') + (dirs ? ' Leave the box empty to delete folders only if they are empty.' : ''),
      label: dirs ? 'Type DELETE to also remove everything inside the folders' : '', input: dirs ? undefined : false });
    if (c === null || c === undefined) return;
    var rec = typeof c === 'string' && c.trim() === 'DELETE', ok = 0, bad = [];
    for (var i = 0; i < items.length; i++) {
      var r = await api('delete', { p: join(S.path, items[i].name), recursive: rec });
      if (r.status === 401) return;
      if (r.status === 200) ok++; else bad.push(items[i].name + ': ' + (r.error || 'HTTP ' + r.status));
    }
    S.sel.clear();
    if (bad.length) flash('error', 'Deleted ' + ok + ' of ' + items.length + '. Not deleted: ' + bad.slice(0, 3).join('; ') + (bad.length > 3 ? ' …' : ''));
    else flash('ok', 'Deleted ' + ok + ' item' + (ok === 1 ? '' : 's') + '.');
    list(S.path);
  });
  function pathIn(p) { return S.whole ? '/' + p : p; }                      // a folder path as typed in a box
  function pathOut(v) { return String(v || '').trim().replace(/^\/+/, '').replace(/\/+$/, ''); }
  function stamp() { var d = new Date(), z = function (n) { return (n < 10 ? '0' : '') + n; }; return d.getFullYear() + '-' + z(d.getMonth() + 1) + '-' + z(d.getDate()) + '-' + z(d.getHours()) + z(d.getMinutes()); }
  // ---------------------------------------------------------------- Compress window: format, level, name, folder
  var CMP_FMT = { zip: 'Opens anywhere: Windows, Mac, phones. Each file is packed on its own.',
    'tar.gz': 'The Linux standard. Keeps owners and permissions exactly; best for backups of Pi folders.',
    '7z': 'Usually the smallest. Opens with 7-Zip on Windows and Keka or The Unarchiver on a Mac.' };
  var CMP_LV = { store: 'No compression: quickest. Good for photos, videos and files that are already compressed.',
    fast: 'Quick, a little bigger.', normal: 'A good balance of size and speed.', best: 'Smallest, but slowest and uses the most memory.' };
  var CMP_EXT = { zip: '.zip', 'tar.gz': '.tar.gz', '7z': '.7z' }, cmpCaps = null, cmpDone = null;
  function arcStem(n) { return n.replace(/(\.tar\.gz|\.tgz|\.tar\.bz2|\.tbz2?|\.tar\.xz|\.txz|\.tar|\.zip|\.7z)$/i, ''); }
  function radio(name) { var r = document.querySelector('input[name="' + name + '"]:checked'); return r ? r.value : ''; }
  function setRadio(name, v) { var r = document.querySelector('input[name="' + name + '"][value="' + v + '"]'); if (r && !r.disabled) r.checked = true; }
  function cmpPaint() {
    var f = radio('cmpFmt'), sevenOk = !!(cmpCaps && cmpCaps['7z']);
    var r7 = document.querySelector('input[name="cmpFmt"][value="7z"]'); r7.disabled = !sevenOk; r7.parentNode.classList.toggle('off', !sevenOk);
    var rs = document.querySelector('input[name="cmpLv"][value="store"]'); rs.disabled = f === 'tar.gz'; rs.parentNode.classList.toggle('off', f === 'tar.gz');
    if (f === 'tar.gz' && radio('cmpLv') === 'store') setRadio('cmpLv', 'normal');
    $('cmpFmtHint').textContent = CMP_FMT[f] + (!sevenOk ? ' (.7z needs 7-Zip on the Pi: sudo apt install 7zip, or run setup again.)' : '');
    $('cmpLvHint').textContent = CMP_LV[radio('cmpLv')] + (f === 'tar.gz' ? ' (.tar.gz always compresses.)' : '');
    var n = $('cmpName').value.trim(); if (n) $('cmpName').value = arcStem(n) + CMP_EXT[f];
    cmpPwPaint();
  }
  // A password: .7z (AES-256, names hidden too) or .zip (AES-256, or ZipCrypto for built-in openers). Made with 7-Zip.
  // It's sent once, over HTTPS, and the Pi doesn't keep it. It's never remembered here either.
  function cmpPwPaint() {
    var f = radio('cmpFmt'), sevenOk = !!(cmpCaps && cmpCaps['7z']), can = f !== 'tar.gz' && sevenOk, pw = $('cmpPw').value;
    $('cmpPw').disabled = !can; $('cmpPwShow').disabled = !can;
    if (!can && pw) { $('cmpPw').value = ''; $('cmpPw2').value = ''; pw = ''; }
    $('cmpPw2').hidden = !pw || $('cmpPw').type === 'text';
    $('cmpEnc').hidden = !pw || f !== 'zip';
    if (!radio('cmpEnc')) setRadio('cmpEnc', 'aes');
    var h = $('cmpPwHint'), t = '', warn = false;
    if (f === 'tar.gz') t = '.tar.gz files can\u2019t have a password. Choose .7z or .zip for that.';
    else if (!sevenOk) t = 'Passwords need 7-Zip on the Pi (sudo apt install 7zip, or run setup again).';
    else if (!pw) t = f === '7z' ? 'With a password, the files and their names are encrypted (AES-256).' : 'With a password, the files are encrypted. Their names stay visible in a .zip.';
    else if (f === '7z') t = 'AES-256, and the file names are hidden too. Opens with 7-Zip, Keka or The Unarchiver.';
    else if (radio('cmpEnc') === 'zipcrypto') { t = 'ZipCrypto opens in Windows and macOS without extra apps, but it is weak: free tools can break it. Fine for keeping casual eyes out, not for real secrets.'; warn = true; }
    else t = 'AES-256 is strong. Windows\u2019 and macOS\u2019s built-in zip openers can\u2019t open it: use 7-Zip, WinRAR, Keka or The Unarchiver.';
    if (pw) t += ' The Pi doesn\u2019t keep the password: if it\u2019s forgotten, the files can\u2019t be recovered.';
    h.textContent = t; h.classList.toggle('warn', warn);
  }
  $('cmpPw').addEventListener('input', function () { $('cmpErr').textContent = ''; cmpPwPaint(); });
  $('cmpPw2').addEventListener('input', function () { $('cmpErr').textContent = ''; });
  $('cmpPwShow').addEventListener('click', function () {
    var on = $('cmpPw').type === 'password';
    $('cmpPw').type = on ? 'text' : 'password'; $('cmpPwShow').textContent = on ? 'Hide' : 'Show'; $('cmpPwShow').setAttribute('aria-pressed', on ? 'true' : 'false');
    cmpPwPaint();
  });
  Array.prototype.forEach.call(document.querySelectorAll('#cmp input[type=radio]'), function (r) {
    r.addEventListener('change', function () {
      cmpPaint();
      try { localStorage.setItem('pfm-cmp', JSON.stringify({ f: radio('cmpFmt'), l: radio('cmpLv') })); } catch (e) { /* private mode */ }
    });
  });
  function cmpClose(v) {
    if (!cmpDone) return;
    var d = cmpDone; cmpDone = null; $('cmp').hidden = true;
    $('cmpPw').value = ''; $('cmpPw2').value = ''; $('cmpPw').type = 'password'; $('cmpPwShow').textContent = 'Show'; $('cmpPwShow').setAttribute('aria-pressed', 'false');
    d(v);
  }
  $('cmpCancel').addEventListener('click', function () { cmpClose(null); });
  $('cmp').addEventListener('click', function (e) { if (e.target === $('cmp')) cmpClose(null); });
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && cmpDone) cmpClose(null); });
  $('cmpForm').addEventListener('submit', function (e) {
    e.preventDefault();
    var n = $('cmpName').value.trim();
    if (!n) { $('cmpErr').textContent = 'Give the file a name.'; $('cmpName').focus(); return; }
    var pw = $('cmpPw').disabled ? '' : $('cmpPw').value, f = radio('cmpFmt');
    if (pw) {
      if (/[\r\n]/.test(pw)) { $('cmpErr').textContent = 'The password can\u2019t have line breaks.'; return; }
      if ($('cmpPw').type === 'password' && $('cmpPw2').value !== pw) { $('cmpErr').textContent = 'The two passwords don\u2019t match.'; $('cmpPw2').focus(); return; }
      if (f === 'zip' && /[^\x20-\x7e]/.test(pw)) { $('cmpErr').textContent = 'A .zip password can only use plain letters, digits, spaces and keyboard symbols (no accents or emoji). Choose .7z to use any characters.'; $('cmpPw').focus(); return; }
    }
    cmpClose({ name: n, dest: $('cmpDest').value, format: f, level: radio('cmpLv'), password: pw, enc: radio('cmpEnc') });
  });
  async function compressDialog(o) {
    if (!cmpCaps) { var c = await api('zip/formats'); if (c.status === 401) return null; cmpCaps = c.status === 200 ? c : { '7z': false }; }
    if (cmpDone) cmpClose(null);
    var last = { f: 'zip', l: 'normal' }; try { last = JSON.parse(localStorage.getItem('pfm-cmp') || 'null') || last; } catch (e) { /* defaults */ }
    if (!CMP_EXT[last.f] || (last.f === '7z' && !cmpCaps['7z'])) last.f = 'zip';
    $('cmpTitle').textContent = o.title; $('cmpWhat').textContent = o.text; $('cmpErr').textContent = '';
    $('cmpOk').textContent = o.ok || 'Compress';
    $('cmpDestL').textContent = 'Save in folder' + (S.whole ? ' (full path)' : ' (empty = top folder)');
    $('cmpDest').value = o.dest;
    setRadio('cmpFmt', last.f); setRadio('cmpLv', CMP_LV[last.l] ? last.l : 'normal');
    $('cmpName').value = arcStem(o.name) + CMP_EXT[last.f];
    cmpPaint();
    $('cmp').hidden = false;
    setTimeout(function () { var i = $('cmpName'); i.focus({ preventScroll: true }); i.setSelectionRange(0, arcStem(i.value).length); }, 30);
    return new Promise(function (resolve) { cmpDone = resolve; });
  }
  async function zipItems(p, items, defName, title, text) {
    var v = await compressDialog({ title: title || (items.length === 1 ? 'Compress "' + items[0] + '"' : 'Compress ' + items.length + ' items'),
      text: text || 'Free space is checked first. If it is stopped or the disk fills up, nothing is left behind.',
      name: defName, dest: pathIn(p), ok: title ? 'Back up' : 'Compress' });
    if (!v) return;
    var body = { p: p, items: items, name: v.name, dest: pathOut(v.dest), format: v.format, level: v.level };
    if (v.password) { body.password = v.password; body.enc = v.enc; }
    var d = await api('zip/start', body);
    if (d.status === 200) { if (S.selecting) setSelecting(false); trackZip(d); }
    else if (d.status !== 401) errorFlash(d);
  }
  async function unzipItem(p, name) {
    var info = await api('unzip/info' + q(join(p, name)));
    if (info.status !== 200) { if (info.status !== 401) errorFlash(info); return; }
    var kind = info.type === 'zip' ? 'zip' : info.type === '7z' ? '7z file' : 'archive', pw = '';
    if (info.needPassword) {          // ask for it, check it on the Pi (sent in the request body, never in the address)
      if (!info.sevenZip) { flash('error', '"' + name + '" is password-protected. Opening it needs 7-Zip on the Pi: sudo apt install 7zip (or run setup again).'); return; }
      var why = info.namesHidden ? 'Its file names are hidden too, so you\u2019ll see what\u2019s inside once it\u2019s unlocked.' : 'Its files are encrypted.';
      for (var tries = 0; ; tries++) {
        pw = await ask({ title: '"' + name + '" needs a password', text: (tries ? 'That password didn\u2019t work. Try again.\n' : '') + why, label: 'Password', type: 'password', ok: 'Unlock' });
        if (pw === null || pw === undefined) return;
        if (!pw) continue;
        info = await api('unzip/info', { p: join(p, name), password: pw }, { timeout: 60000 });
        if (info.status === 200) break;
        if (info.status === 401) return;
        if (!info.wrongPassword) { errorFlash(info); return; }
      }
    }
    if (info.complete && !info.files && !info.dirs && !info.links) { flash('error', '"' + name + '" has nothing in it that can be extracted.'); return; }
    if (info.complete && info.total > info.free) { flash('error', '"' + name + '" unpacks to ' + fmt(info.total) + ', but only ' + fmt(info.free) + ' is free on that disk.'); return; }
    var n = function (k, one, many) { return k + ' ' + (k === 1 ? one : many); };
    var what = [n(info.files, 'file', 'files')];
    if (info.dirs) what.push(n(info.dirs, 'folder', 'folders'));
    if (info.links) what.push(n(info.links, 'link', 'links'));
    var text = info.complete ? what.join(', ') + ', ' + fmt(info.total) + ' when extracted.'
      : 'A big archive: ' + what.join(', ') + ' found so far. It is read in full while extracting, and stops safely if the disk fills up.';
    text += '\nIt all goes into a new folder here, so nothing that\u2019s already here is replaced.';
    if (info.top) text += ' (Everything in the ' + kind + ' is inside one folder, "' + info.top + '", so it isn\u2019t nested twice.)';
    if (!info.writable && !adminLeft()) text += '\nYou can\u2019t make folders here as yourself; unlock admin first, or extract somewhere else.';
    var v = await ask({ title: 'Extract "' + name + '"', text: text, label: 'New folder name', value: info.folder, ok: 'Extract',
      pre: info.unsafeN ? n(info.unsafeN, 'item is', 'items are') + ' skipped because they would land outside the folder or aren\u2019t normal files:\n' + info.unsafe.join('\n') + (info.unsafeN > info.unsafe.length ? '\n\u2026' : '') : '' });
    if (!v || !v.trim()) return;
    var ub = { p: join(p, name), folder: v.trim() };
    if (pw) ub.password = pw;
    var d = await api('unzip/start', ub);
    if (d.status === 200) trackZip(d);
    else if (d.status !== 401) errorFlash(d);
  }
  $('backupBtn').addEventListener('click', function () { backupFolder(S.path || ''); });
  function backupFolder(p) {
    if (!p && S.whole) { flash('error', 'Open the folder you want to back up first (backing up the whole system from here isn\u2019t supported).'); return; }
    var label = base(p) || 'files', name = label + '-backup-' + stamp();
    var text = 'Makes a dated archive of ' + show(p) + ', with its permissions, dates and links kept. Free space is checked first.';
    if (p) zipItems(parent(p), [base(p)], name, 'Back up "' + label + '"', text);
    else api('list' + q('') + '&hidden=1').then(function (d) {
      if (d.status !== 200) { if (d.status !== 401) errorFlash(d); return; }
      zipItems('', d.entries.map(function (e) { return e.name; }), name, 'Back up the top folder', text + ' Hidden files are included.');
    });
  }
  // ---------------------------------------------------------------- Notifications (top bar; it was called Activity)
  // Every upload and long job shows its progress here: compress, extract, copy, move, Ventoy, SD Imager,
  // firewall / router / service changes and package installs.
  // A finished item stays until you dismiss it (or press Clear all), so you can come back to it. Jobs that run on
  // the Pi come back after a reload, from any device, and a dismissed one is gone on every device (the Pi remembers).
  // Uploads run in this browser, so they're only listed here.
  var ACT = { rows: [], open: false, unseen: '' }, ACT_KEEP = 86400;
  var ACT_ICONS = { upload: 'M12 15.5V4M7.5 8.5 12 4l4.5 4.5M5 19.5h14', image: 'M12 3v10M8 9.5l4 4 4-4M4 16h16v5H4z',
    ventoy: 'M7 3.5h10v5H7zM5 8.5h14v12H5zM9 13h6M9 16.5h4', sdimg: 'M7 3.5h7.5L18 7v13.5H7zM10 3.5v3M12.5 3.5v3M10 13h5M10 16.5h5',
    isoimager: 'M12 3.5a8.5 8.5 0 1 0 0 17a8.5 8.5 0 1 0 0-17zM12 9.5a2.5 2.5 0 1 0 0 5a2.5 2.5 0 1 0 0-5zM12 6.5a5.5 5.5 0 0 1 5.5 5.5',
    net: 'M12 3l7.5 3v5.5c0 4.6-3.2 8.2-7.5 9.5-4.3-1.3-7.5-4.9-7.5-9.5V6z', ver: 'M12 3l8 4.2v9.6L12 21l-8-4.2V7.2zM4 7.2l8 4.3 8-4.3M12 11.5V21' };
  function actIcon(kind) {
    var d = ACT_ICONS[kind] || MENU_ICONS[kind] || MENU_ICONS.compress, s = svg('svg', { viewBox: '0 0 24 24', 'aria-hidden': 'true' });
    s.appendChild(svg('path', { d: d })); return el('span', { cls: 'act-ic' }, [s]);
  }
  function hm(t) {                                   // 14:05 today, 23 Dec 14:05 before that
    var d = new Date((t || Date.now() / 1000) * 1000), z = function (n) { return (n < 10 ? '0' : '') + n; }, now = new Date();
    var day = d.toDateString() === now.toDateString() ? '' : d.getDate() + ' ' + 'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split(' ')[d.getMonth()] + ' ';
    return day + z(d.getHours()) + ':' + z(d.getMinutes());
  }
  // A row: o.el, o.bar (progress), o.stat (status line), o.btn (Cancel, then Dismiss). Set o.dismiss to what Dismiss does.
  function actRow(kind, label, name, sub, started) {
    var o = { kind: kind, finished: false, dismiss: null };
    o.bar = el('progress', { max: 1, value: 0 });
    o.stat = el('span', { cls: 'upstat', text: '' });
    o.btn = el('button', { type: 'button', cls: 'linkbtn danger', text: 'Cancel' });
    o.name = el('span', { cls: 'upname', text: name, title: name });
    o.sub = el('small', { cls: 'act-sub', text: label + ', started ' + hm(started) + (sub ? '\n' + sub.charAt(0).toUpperCase() + sub.slice(1) : '') });
    o.el = el('div', { cls: 'uprow act-item' }, [actIcon(kind), el('div', { cls: 'act-names' }, [o.name, o.sub]), o.btn, o.bar, o.stat]);
    return o;
  }
  function actAdd(o, after) {                        // newest first; after: keep a batch (several uploads) in order
    var list = $('actList');
    list.insertBefore(o.el, after && after.el.parentNode === list ? after.el.nextSibling : list.firstChild);
    ACT.rows.push(o); actPaint();
  }
  function actRemove(o) {
    if (o.el.parentNode) o.el.parentNode.removeChild(o.el);
    var i = ACT.rows.indexOf(o); if (i >= 0) ACT.rows.splice(i, 1);
    actPaint();
  }
  function actEnd(o, cls, quiet) {                   // finished: Cancel becomes Dismiss
    if (o.finished) return;
    o.finished = true; o.el.classList.remove('done', 'err'); o.el.classList.add(cls);
    o.btn.hidden = false; o.btn.disabled = false; o.btn.textContent = 'Dismiss'; o.btn.className = 'linkbtn';
    if (!quiet && !ACT.open) ACT.unseen = ACT.unseen === 'err' || cls === 'err' ? 'err' : 'ok';
    actPaint();
  }
  function actPaint() {
    var run = ACT.rows.filter(function (o) { return !o.finished; }).length;
    var notes = ACT.rows.filter(function (o) { return o.kind === 'note'; }).length, fin = ACT.rows.length - run - notes;
    $('actN').hidden = !run; $('actN').textContent = run;
    $('actBtn').classList.toggle('busy', !!run);
    $('actDot').hidden = !ACT.unseen || ACT.open; $('actDot').classList.toggle('err', ACT.unseen === 'err');
    var parts = [run ? run + ' running' : '', fin ? fin + ' finished' : '', notes ? notes + (notes === 1 ? ' message' : ' messages') : ''].filter(Boolean);
    var t = 'Notifications: ' + (parts.length ? parts.join(', ') : 'nothing new');
    $('actBtn').title = t; $('actBtn').setAttribute('aria-label', t);
    $('actSum').textContent = parts.join(' \u00b7 ');
    $('actClear').disabled = !(fin + notes);
  }
  // A message: an icon, the text, when, and Dismiss (plus a button of its own, such as Unlock admin).
  var NOTE_MAX = 100, noteBlink = null;
  function noteAdd(type, msg, btn) {
    var err = type === 'error', o = { kind: 'note', finished: true, dismiss: null, extra: btn || null, type: type, msg: msg, times: 1 };
    ACT.rows.filter(function (x) { return x.kind === 'note' && x.type === type && x.msg === msg; }).forEach(function (x) {
      o.times += x.times || 1; actRemove(x);           // the same message again: one row, moved to the top, with a count
    });
    o.btn = el('button', { type: 'button', cls: 'linkbtn', text: 'Dismiss' });
    o.btn.addEventListener('click', function () { actRemove(o); });
    var ic = el('span', { cls: 'act-ic note-ic' }), s = svg('svg', { viewBox: '0 0 24 24', 'aria-hidden': 'true' });
    s.appendChild(svg('path', { d: err ? 'M12 7.5v5.5M12 16.5v.5M12 3.5a8.5 8.5 0 1 0 0 17 8.5 8.5 0 0 0 0-17z' : 'M7.5 12.5l3 3 6-6.5M12 3.5a8.5 8.5 0 1 0 0 17 8.5 8.5 0 0 0 0-17z' }));
    ic.appendChild(s);
    o.el = el('div', { cls: 'uprow act-item act-note ' + (err ? 'err' : 'done') }, [ic,
      el('div', { cls: 'act-names' }, [el('span', { cls: 'act-msg', text: msg }), el('small', { cls: 'act-sub', text: (err ? 'Problem' : 'Done') + ', ' + hm() + (o.times > 1 ? '\nSeen ' + o.times + ' times' : '') })]),
      o.btn, btn ? el('div', { cls: 'act-extra' }, [btn]) : null]);
    if (btn) btn.addEventListener('click', function () { actRemove(o); });
    actAdd(o);
    var old = ACT.rows.filter(function (x) { return x.kind === 'note'; });
    old.slice(0, Math.max(0, old.length - NOTE_MAX)).forEach(actRemove);
    if (!ACT.open) ACT.unseen = ACT.unseen === 'err' || err ? 'err' : 'ok';
    $('noteLive').textContent = msg;                   // read out by screen readers
    var b = $('actBtn'); b.classList.remove('ping'); void b.offsetWidth; b.classList.add('ping');   // a short pulse on the button
    clearTimeout(noteBlink); noteBlink = setTimeout(function () { b.classList.remove('ping'); }, 1400);
    actPaint();
  }
  function actPlace() {                              // drops down from the top, just under the Notifications button (full width on phones)
    var r = $('actBtn').getBoundingClientRect(), p = $('actPanel');
    p.style.top = Math.round(r.bottom + 8) + 'px';
    p.style.maxHeight = 'calc(100vh - ' + Math.round(r.bottom + 20) + 'px)';
    p.style.maxHeight = 'calc(100dvh - ' + Math.round(r.bottom + 20) + 'px)';   // ignored by older browsers, which keep the line above
  }
  function actOpen(on) {
    if (on === ACT.open) return;
    ACT.open = on; $('actPanel').hidden = !on; $('actShade').hidden = !on;
    $('actBtn').setAttribute('aria-expanded', on ? 'true' : 'false');
    if (on) { ACT.unseen = ''; actPlace(); closeMenu(false); }
    actPaint();
  }
  $('actBtn').addEventListener('click', function () { actOpen(!ACT.open); if (ACT.open) $('actClose').focus(); });
  $('actClose').addEventListener('click', function () { actOpen(false); $('actBtn').focus(); });
  $('actShade').addEventListener('click', function () { actOpen(false); });     // phones: the sheet has a shade
  document.addEventListener('pointerdown', function (e) {                       // wide screens: no shade, so a click
    if (!ACT.open || !e.target.closest || e.target.closest('#actPanel, #actBtn, .modal, .menu')) return;   // elsewhere
    if (getComputedStyle($('actShade')).display === 'none') actOpen(false);    // still does what it was for, and closes this
  });
  $('actClear').addEventListener('click', function () {
    ACT.rows.filter(function (o) { return o.finished; }).forEach(function (o) { if (o.dismiss) o.dismiss(); else actRemove(o); });
  });
  NOTE_Q.splice(0).forEach(function (q) { noteAdd(q[0], q[1], q[2]); });
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && ACT.open && $('modal').hidden) { actOpen(false); $('actBtn').focus(); }
  });
  window.addEventListener('resize', function () { if (ACT.open) actPlace(); });

  // Ventoy and SD Imager jobs run in the root service. Their rows follow image/status, also when their
  // page isn't open, and come back after a reload (running, or finished in the last day and not dismissed).
  var ACT_IMG = {}, actImgTimer = null;
  function actImage(j) {
    if (!j || !j.id) return;
    var o = ACT_IMG[j.id], vt = j.kind === 'ventoy', sd = j.kind === 'sdimg', iso = j.kind === 'isoimager', run = j.state === 'running';
    if (o === null || !(vt || sd || iso)) return;    // dismissed on this page (or not a Ventoy, SD Imager or ISOImager job)
    if (!o) {
      if (j.dismissed || (!run && j.ended && Date.now() / 1000 - j.ended > ACT_KEEP)) return;
      o = iso ? actRow('isoimager', 'ISOImager', ISO_OP[j.op] + ' ' + isoName(j), j.dest ? 'to ' + String(j.dest).split('/').pop() : j.dev2 ? 'with ' + j.dev2 : '', j.started)
        : sd ? actRow('sdimg', 'SD Imager', SD_OP[j.op] + ' ' + (j.op === 'backup' ? j.dev : (j.src || '').split('/').pop()), j.op === 'backup' ? 'to ' + (j.dest || '').split('/').pop() : j.op === 'restore' ? 'to ' + j.dest : j.dev2 ? 'with ' + j.dev2 : '', j.started)
        : actRow('ventoy', 'Ventoy', (j.mode === 'update' ? 'Update Ventoy on ' : 'Ventoy on ') + j.dev, j.version ? 'version ' + j.version : '', j.started);
      o.bar.max = 100;
      o.dismiss = function () { api('image/dismiss', { id: j.id }).catch(function () {}); ACT_IMG[j.id] = null; actRemove(o); };
      o.btn.addEventListener('click', function () { if (o.finished) o.dismiss(); else if (iso) isoCancelJob(j.id); else if (sd) sdCancelJob(j.id); else vtCancelJob(j.id); });
      ACT_IMG[j.id] = o; actAdd(o);
      if (!run) o.quiet = true;                      // finished while the page was away: no dot
    }
    var pct;
    if (iso) {                                       // ISOImager's percentage when it gives one, else a moving bar
      pct = isoPct(j);
      if (pct === null) pct = run ? Math.min(95, 8 + (j.steps || 0) * 9) : 0;
      rich(o.stat, run ? (j.phase || 'Working\u2026') + (typeof j.pct === 'number' ? ' ' + j.pct + '%' : '') + ' \u00b7 ' + isoTime(j) : j.state === 'done' ? 'Done in ' + isoTime(j) + ': ' + isoDoneText(j)
        : j.state === 'cancelled' ? 'Stopped.' + (j.op === 'write' ? ' ' + W('The drive is half-written; write it again or format it.') : '') : 'Failed' + (j.error ? ': ' + j.error : '.'));
    } else if (sd) {                                        // no percentage from sdimager: its steps, the time, and a moving bar
      pct = j.state === 'done' ? 100 : run ? Math.min(95, 8 + (j.steps || 0) * 9) : 0;
      var secs = Math.round(((j.ended || Date.now() / 1000) - j.started)), tm = (secs >= 60 ? Math.floor(secs / 60) + ' min ' : '') + (secs % 60) + ' s';
      rich(o.stat, run ? (j.phase || 'Working\u2026') + ' \u00b7 ' + tm : j.state === 'done' ? 'Done in ' + tm + ': ' + sdDoneText(j)
        : j.state === 'cancelled' ? 'Stopped.' + (j.op === 'restore' ? ' ' + W('The card is half-written; restore it again or format it.') : '') : 'Failed' + (j.error ? ': ' + j.error : '.'));
    } else if (vt) {
      pct = j.state === 'done' ? 100 : j.state === 'error' ? 0 : Math.round(100 * (Math.max(0, VT_PH.indexOf(j.phase)) + 0.5) / VT_PH.length);
      o.stat.textContent = run ? (VT_PHN[j.phase] || j.phase) + ' ' + j.dev + '\u2026 ' + pct + '%' + ' \u00b7 can\u2019t be stopped part-way'
        : j.state === 'done' ? (j.mode === 'update' ? 'Updated: ' + j.dev + ' has Ventoy ' + j.version + '.' : 'Done: ' + j.dev + ' is a Ventoy ' + j.version + ' stick. Copy .iso files onto it.')
        : (j.mode === 'update' ? 'Update' : 'Install') + ' failed' + (j.error ? ': ' + j.error : '.');
      o.btn.hidden = run;                            // Ventoy can't be stopped part-way
    } else {
      var PH = { starting: 'Starting', writing: 'Writing', syncing: 'Finishing the write', verifying: 'Checking the drive', finishing: 'Finishing' };
      pct = j.state === 'done' ? 100 : j.total ? Math.min(100, Math.round(100 * j.done / j.total)) : 0;
      var st = [];
      if (run) st.push((PH[j.phase] || j.phase) + ' ' + pct + '%');
      if (j.written) st.push(fmt(j.written) + ' written');
      if (run && j.speed && j.phase === 'writing') st.push(fmt(j.speed) + '/s');
      if (j.state === 'done') st.push('Done' + (j.verify ? ', checked: the drive matches the image' : ', not checked'));
      if (j.state === 'cancelled') st.push('Cancelled. The drive is half-written; write it again or format it.');
      else if (j.error) st.push((j.state === 'running' ? '' : 'Failed: ') + j.error);
      o.stat.textContent = st.join('\n');
    }
    o.bar.value = pct;
    if (!run) actEnd(o, j.state === 'done' ? 'done' : 'err', o.quiet);
    if (run) actImgPoll();
  }
  function actImgPoll(now) {                         // one poll for every running write, wherever you are in the app
    if (actImgTimer && !now) return;
    clearTimeout(actImgTimer);
    actImgTimer = setTimeout(async function () {
      actImgTimer = null;
      var d = await api('image/status').catch(function () { return null; });
      if (!d || d.status !== 200 || !d.jobs) {         // try again only while a write we know of is still running
        if ((!d || d.status !== 401) && ACT.rows.some(function (o) { return (o.kind === 'image' || o.kind === 'ventoy' || o.kind === 'sdimg' || o.kind === 'isoimager') && !o.finished; })) actImgPoll();
        return;
      }
      d.jobs.forEach(actImage);                      // keeps polling while one is running
    }, now ? 0 : document.hidden ? 5000 : 2000);
  }
  // Firewall, router and service changes (net/job) and package installs and updates (versions/job) run one at a
  // time in the root service. Their progress and result, with the commands' output, go here too: the same title,
  // status chip and output as they had on their pages. A finished one stays until dismissed, on every device.
  var ACT_ONE = { net: {}, ver: {} };
  function verDone(j) {
    return j.kind === 'refresh' ? 'Package lists refreshed.' : j.kind === 'ventoy' ? 'Ventoy ' + j.version + ' is installed and checked.'
      : j.kind === 'self' ? 'Pi-Manager ' + j.version + ' is installed. Close this page and open it again.'
      : (j.kind === 'install' || j.kind === 'sdimager' || j.kind === 'isoimager' ? 'Installed ' : 'Updated ') + verPkgs(j) + '.';
  }
  function verName(j) {
    return j.kind === 'refresh' ? 'Refresh the package lists' : j.kind === 'ventoy' ? 'Update Ventoy to ' + j.version : j.kind === 'self' ? 'Update Pi-Manager to ' + j.version
      : (j.kind === 'install' || j.kind === 'sdimager' || j.kind === 'isoimager' ? 'Install ' : 'Update ') + verPkgs(j);
  }
  // The GitHub tools go by their own names here; apt packages keep their package names.
  function verPkgs(j) { return (j.pkgs || []).map(function (p) { return { isoimager: 'ISOImager', sdimager: 'SD Imager', ventoy: 'Ventoy', 'pi-manager': 'Pi-Manager' }[p] || p; }).join(', '); }
  function actOne(src, j) {
    if (!j || !j.id) return null;
    var m = ACT_ONE[src], o = m[j.id], run = j.state === 'running';
    if (o === null) return null;                     // dismissed on this page
    if (!o) {
      if (j.dismissed || (!run && j.ended && Date.now() / 1000 - j.ended > ACT_KEEP)) return null;
      o = actRow(src, src === 'net' ? (j.fix === 'rule' ? 'Firewall' : /^upnp/.test(j.fix || '') ? 'Router (UPnP)' : 'Network') : 'Versions',
        src === 'net' ? j.title : verName(j), '', j.started);
      o.name.classList.add('wrap');                 // the whole title, as it was on the page
      o.btn.hidden = true;                           // can't be stopped part-way; becomes Dismiss when it ends
      o.dismiss = function () { api(src === 'net' ? 'net/job' : 'versions/job', { dismiss: j.id }).catch(function () {}); m[j.id] = null; actRemove(o); };
      o.btn.addEventListener('click', function () { if (o.finished) o.dismiss(); });
      o.bar.removeAttribute('value');                // no percentage: a moving bar while it runs
      o.out = src === 'net' ? el('pre', { cls: 'act-out' }) : el('details', { cls: 'act-out' }, [el('summary', { text: /^(sdimager|isoimager|ventoy|self)$/.test(j.kind) ? 'Show the output' : 'Show apt\u2019s output' }), el('pre')]);
      o.el.appendChild(o.out);
      m[j.id] = o; actAdd(o);
      if (!run) o.quiet = true;                      // finished while the page was away: no dot
    }
    if (src === 'ver') verJobSeen(j);
    var c = run ? ['warning', src === 'ver' ? verStepText(j) : j.phase || 'Running\u2026'] : j.state === 'done' ? ['good', src === 'net' ? 'Done' : verDone(j)]
      : ['critical', j.error || (src === 'net' ? 'Failed' : 'The update failed.')];
    o.stat.textContent = '';
    o.stat.appendChild(el('span', { cls: 'chip ' + c[0] }, [el('i'), c[1]]));
    var cl = src === 'ver' && (j.kind === 'self' || j.kind === 'sdimager' || j.kind === 'isoimager') && /^\d{1,3}\.\d{1,3}\.\d{1,3}$/.test(j.version || '');
    if (cl) {                                        // Pi-Manager, SD Imager or ISOImager: what that version changes
      var nm = { self: 'Pi-Manager', sdimager: 'SD Imager', isoimager: 'ISOImager' }[j.kind], clb = el('button', { type: 'button', cls: 'linkbtn act-notes', text: 'Changelog' });
      clb.title = 'What changed in ' + nm + ' ' + j.version;
      clb.addEventListener('click', function () { actOpen(false); verChanges(j.kind, nm, clb, j.version); });   // the panel sits above pop-ups
      o.stat.appendChild(clb);
    }
    o.bar.hidden = !run;
    if (run && src === 'ver' && typeof j.pct === 'number') { o.bar.max = 100; o.bar.value = j.pct; }   // a real percentage: a filling bar
    else o.bar.removeAttribute('value');                                                            // otherwise a moving one
    (src === 'net' ? o.out : o.out.lastChild).textContent = j.log || '';
    o.out.hidden = !j.log;
    if (!run) actEnd(o, j.state === 'done' ? 'done' : 'err', o.quiet);
    return o;
  }
  // The Versions card follows every update job it hears of (from this card, the SD Imager or ISOImager page, or
  // after a reload), so the row being updated shows its step whichever part of the page started it.
  function verJobSeen(j) {
    var was = VER.job; VER.job = j;
    if (!VER.v) return;
    if (was && was.state === 'running' && j.state !== 'running' && was.id === j.id) return;   // the end: verPoll / the page repaints with fresh versions
    if (VER.view === 'kv') verKvPaint(); else if (VER.data) verPaint();
  }
  async function actOneRestore() {                   // after a reload: running ones, and finished ones not dismissed
    ['net', 'ver'].forEach(async function (src) {
      var ep = src === 'net' ? 'net/job' : 'versions/job';
      var d = await api(ep).catch(function () { return null; });
      if (!d || d.status !== 200 || !d.job) return;
      if (src === 'ver' && d.job.state === 'running' && !VER.polling) { verPoll(d.job); return; }
      if (!actOne(src, d.job)) return;
      for (var j = d.job, n = 0; j.state === 'running' && n < 2400; n++) {   // follow it if nothing else on the page does
        await sleep(document.hidden ? 5000 : 2000);
        if ((src === 'net' && NT.busy) || (src === 'ver' && VER.polling)) continue;
        d = await api(ep).catch(function () { return null; });
        if (!d || d.status === 401) return;
        if (d.status !== 200 || !d.job || d.job.id !== j.id) continue;
        j = d.job; actOne(src, j);
      }
    });
  }
  async function vtCancelJob(id) {
    if (!(await ask({ title: 'Stop writing?', input: false, danger: true, ok: 'Stop', text: W('The drive will be left half-written and won\u2019t work until you write it again or format it.') }))) return;
    await api('image/cancel', { id: id });
  }

  // Jobs run on the Pi whatever the page does. After a reload, zipRestore() shows running and recently finished ones
  // again; a dismissed one stays dismissed, on every device (the Pi remembers it).
  var ZT = {};
  async function zipRestore() {
    var d = await api('zip/jobs').catch(function () { return null; });
    if (!d || d.status !== 200 || !d.jobs) return;
    d.jobs.forEach(function (j) { if (!ZT[j.id]) trackZip(j, true); });
  }
  function trackZip(j, restored) {
    if (ZT[j.id]) return;
    ZT[j.id] = 1;
    var quiet = restored && j.finished;          // finished while the page was away: show the result, no pop-up
    var where = j.dir ? show(j.dir) : show(''), un = j.kind === 'unzip', mv = j.kind === 'move' || j.kind === 'copy', cpy = j.kind === 'copy';
    var lk = j.locked ? (un ? ' (unlocked with its password)' : ' (password-protected)') : '';
    var o = actRow(un ? 'extract' : cpy ? 'copy' : mv ? 'move' : 'compress', (un ? 'Extract' : cpy ? 'Copy' : mv ? 'Move' : 'Compress') + lk,
      un ? j.zip : j.name, un ? 'into ' + j.name + '/' : 'to ' + where, j.started);
    o.stat.textContent = un ? 'Reading ' + j.zip + '\u2026' : mv ? (cpy ? 'Getting ready to copy\u2026' : 'Getting ready to copy to the other drive\u2026') : 'Counting files\u2026';
    actAdd(o);
    var finished = false, t0 = Date.now(), d0 = null, wake = null;
    function dismiss() { api('zip/dismiss?id=' + j.id, {}).catch(function () {}); actRemove(o); }
    o.dismiss = dismiss;
    function note(k, m) { if (!quiet) flash(k, m); }
    o.btn.addEventListener('click', function () {
      if (finished) return dismiss();
      o.btn.disabled = true; o.stat.textContent = 'Cancelling…';
      api('zip/cancel?id=' + j.id, {});
    });
    try { if (!quiet && navigator.wakeLock) navigator.wakeLock.request('screen').then(function (w) { wake = w; }, function () {}); } catch (x) {}
    function end(cls, msg) {
      finished = true; o.stat.textContent = msg; actEnd(o, cls, quiet);
      try { if (wake) wake.release(); } catch (x) {}
    }
    function skippedList(z) {
      if (!z.skippedN) return;
      var ul = el('ul');
      z.skipped.forEach(function (s) { ul.appendChild(el('li', { text: s })); });
      if (z.skippedSome) ul.appendChild(el('li', { text: '… and ' + (z.skippedN - z.skipped.length) + ' more' }));
      o.el.appendChild(el('details', {}, [el('summary', { text: z.skippedN + ' item' + (z.skippedN === 1 ? ' was' : 's were') + ' left out (show)' }), ul]));
    }
    (async function poll() {
      var misses = 0;
      for (;;) {
        await sleep(restored && j.finished ? 0 : 900);
        var z = await api('zip/status?id=' + j.id).catch(function () { return null; });
        if (!z || z.status >= 500) { if (++misses > 20) return end('err', 'Lost contact with the Pi. It may still finish; check the folder later.'); continue; }
        misses = 0;
        if (z.status === 401) return end('err', 'Signed out.');
        if (z.status !== 200) return end('err', z.error || 'The Pi lost track of this job (did it restart?). Nothing was saved.');
        if (z.state === 'scanning') { o.stat.textContent = 'Counting files… ' + z.files + ' so far'; continue; }
        if (z.state === 'zipping' || z.state === 'unzipping' || z.state === 'moving') {
          o.bar.max = z.total || 1; o.bar.value = z.done;
          if (d0 === null) { d0 = restored ? z.done : 0; t0 = Date.now(); }        // a restored job: measure speed from now
          var secs = (Date.now() - t0) / 1000, rt = secs > 1 ? (z.done - d0) / secs : 0;
          var left = rt > 0 && z.total > z.done ? ' · about ' + Math.max(1, Math.round((z.total - z.done) / rt)) + ' s left' : '';
          o.stat.textContent = (z.byArchive ? Math.floor(100 * z.done / (z.total || 1)) + '%' : fmt(z.done) + ' of ' + fmt(z.total)) + ' · ' + z.files + (z.files === 1 ? ' file' : ' files') + left;
          continue;
        }
        if (z.state === 'done' && mv) {
          o.bar.max = 1; o.bar.value = 1;
          var nm = z.moved.length, nk = z.kept.length;
          if (cpy) {
            end(nk ? 'err' : 'done', (nm ? 'Copied ' + nm + ' item' + (nm === 1 ? '' : 's') + ' (' + fmt(z.size) + ')' + (nm === 1 && z.moved[0] !== z.items[0] ? ' as \u201c' + z.moved[0] + '\u201d' : '') + '.' : '') +
              (nk ? ' Copied what could be of ' + z.kept.join(', ') + '; some things inside couldn\u2019t be copied.' : nm ? '' : 'Nothing was copied.'));
            skippedList(z);
            if (nm) note('ok', 'Copied to ' + where + '.');
            if (S.view === 'files') list(S.path);
            return;
          }
          end(nk ? 'err' : 'done', (nm ? 'Moved ' + nm + ' item' + (nm === 1 ? '' : 's') + ' (' + fmt(z.size) + ' copied to the other drive, originals deleted).' : 'Nothing was moved.') +
            (nk ? ' Copied what could be of ' + z.kept.join(', ') + ', and kept ' + (nk === 1 ? 'its original' : 'their originals') + ', because something inside couldn\u2019t be copied.' : ''));
          skippedList(z);
          if (nm) note('ok', 'Moved to ' + where + '.');
          if (S.view === 'files') list(S.path);
          return;
        }
        if (z.state === 'done' && un) {
          o.bar.max = 1; o.bar.value = 1;
          end('done', 'Extracted ' + fmt(z.size) + ' (' + z.files + ' file' + (z.files === 1 ? '' : 's') + ', ' + z.dirs + ' folder' + (z.dirs === 1 ? '' : 's') + (z.links ? ', ' + z.links + ' link' + (z.links === 1 ? '' : 's') : '') + ').');
          skippedList(z);
          note('ok', 'Extracted into "' + z.name + '".');
          if (S.view === 'files' && S.path === z.dir) list(S.path);
          return;
        }
        if (z.state === 'done') {
          o.bar.max = 1; o.bar.value = 1;
          end('done', 'Saved ' + fmt(z.size) + ' (' + z.files + ' file' + (z.files === 1 ? '' : 's') + ', ' + z.dirs + ' folder' + (z.dirs === 1 ? '' : 's') + (z.links ? ', ' + z.links + ' link' + (z.links === 1 ? '' : 's') : '') + ').');
          skippedList(z);
          note('ok', 'Saved "' + z.name + '".');
          if (S.view === 'files' && S.path === z.dir) list(S.path);
          return;
        }
        end('err', z.error || 'Stopped.');
        if (z.state === 'error') skippedList(z);
        return;
      }
    })();
  }

  $('mkdirBtn').addEventListener('click', async function () {
    var n = await ask({ title: 'New folder', label: 'Folder name', ok: 'Create' });
    if (!n) return;
    api('mkdir', { p: S.path, name: n }).then(function (d) { after(d, 'Created folder "' + n + '".'); });
  });
  $('mkfileBtn').addEventListener('click', async function () {
    var n = await ask({ title: 'New file', label: 'File name', ok: 'Create and edit' });
    if (!n) return;
    api('mkfile', { p: S.path, name: n }).then(function (d) {
      if (d.status === 200) location.hash = '#edit/' + encodeURIComponent(d.path).replace(/%2F/g, '/');
      else after(d, '');
    });
  });

  // ---------------------------------------------------------------- editor
  function openEditor(p) {
    api('read' + q(p)).then(function (d) {
      if (d.status === 401) return;
      if (d.status !== 200) { errorFlash({ status: d.status, error: '"' + base(p) + '": ' + d.error }); go(parent(p)); return; }
      S.editing = d; S.path = parent(p); setView('edit');
      $('edTitle').textContent = show(p); $('edState').textContent = '';
      $('edWarn').textContent = '';
      if (!d.writable) $('edWarn').appendChild(el('div', { cls: 'flash error', text: 'You can read this file but not save it' + (S.adminAvailable && !adminLeft() ? ' (unlock admin mode to edit it as root).' : '.') }));
      $('edText').value = d.content;
      $('edCancel').href = hashOf(parent(p));
      $('edText').focus();
    });
  }
  function save(close) {
    var d = S.editing; if (!d) return;
    $('edState').textContent = 'Saving…';
    api('save', { p: d.path, content: $('edText').value, hash: d.hash, eol: d.eol }).then(function (r) {
      if (r.status === 200) {
        d.hash = r.hash; $('edState').textContent = 'Saved.';
        if (close) { S.pending = 'Saved "' + base(d.path) + '".'; go(parent(d.path)); }
      } else if (r.status !== 401) { $('edState').textContent = ''; errorFlash(r); }
    }, function () { $('edState').textContent = 'The Pi did not answer; not saved.'; });
  }
  $('edSave').addEventListener('click', function () { save(false); });
  $('edSaveClose').addEventListener('click', function () { save(true); });
  $('edText').addEventListener('keydown', function (e) {
    if (e.key === 'Tab' && !e.shiftKey && !e.ctrlKey && !e.altKey && !e.metaKey) {
      e.preventDefault(); var t = e.target; t.setRangeText('\t', t.selectionStart, t.selectionEnd, 'end');
    }
  });
  document.addEventListener('keydown', function (e) {
    if ((e.ctrlKey || e.metaKey) && e.key === 's' && S.view === 'edit') { e.preventDefault(); save(false); }
  });

  // ---------------------------------------------------------------- uploads in pieces (resume + retry)
  function fail(d) { var e = new Error(d.error || ('HTTP ' + d.status)); e.fatal = [401, 403, 404, 413, 507].indexOf(d.status) >= 0; e.login = !!d.login; return e; }
  function upRow(f, dir, after) {
    var o = actRow('upload', 'Upload', f.name, 'to ' + show(dir));
    o.cancel = false; o.id = null; o.bar.max = f.size || 1; o.stat.textContent = 'Waiting\u2026';
    o.dismiss = function () { actRemove(o); };              // finished rows stay put (nothing moves under your finger) until dismissed
    o.btn.addEventListener('click', function () {
      if (o.finished) return o.dismiss();
      o.cancel = true; o.btn.disabled = true; o.stat.textContent = 'Cancelling\u2026';
    });
    actAdd(o, after);
    return o;
  }
  function say(o, t, cls) { o.stat.textContent = t; if (cls) o.el.classList.add(cls); }
  function upEnd(o) { actEnd(o, o.el.classList.contains('done') ? 'done' : 'err'); }
  // Starting and finishing a file are retried like the pieces are: a phone on Wi-Fi (Safari especially) now and
  // then drops a request on a reused connection ("Load failed"). Both are safe to repeat: a repeated start resumes
  // the same upload, and a repeated finish of one that already finished just says OK.
  async function upCall(o, ep, body) {
    for (var tries = 1; ; tries++) {
      var d = null, err = null;
      try { d = await api(ep, body); } catch (e) { err = e; }
      var again = err || d.status === 0 || d.status === 502 || d.status === 503 || d.status === 504 || d.status === 429;
      if (!again) return d;
      if (o.cancel) throw new Error('cancelled');
      if (tries >= 6) { if (err) throw err; return d; }
      say(o, 'Connection problem (' + (err ? err.message : d.status ? 'HTTP ' + d.status : 'connection dropped') + '). Retrying in ' + tries + ' s…');
      await sleep(1000 * tries);
    }
  }
  async function send(f, o, dir, overwrite) {
    if (S.maxUpload && f.size > S.maxUpload) throw Object.assign(new Error('Too large: the limit is ' + fmt(S.maxUpload) + '.'), { fatal: true });
    var d = await upCall(o, 'upload/start', { p: dir, name: f.name, size: f.size, overwrite: overwrite, keep: keepPerm() });
    if (d.status !== 200) throw fail(d);
    var id = d.id, off = d.received, CH = d.chunk || 8388608, t0 = Date.now(), start = off; o.id = id;
    if (d.resumed && off > 0) say(o, 'Resuming at ' + fmt(off) + '…');
    while (off < f.size) {
      if (o.cancel) throw new Error('cancelled');
      for (var tries = 1; ; tries++) {
        try {
          var r = await fetch('api/upload/chunk?id=' + id + '&offset=' + off, {
            method: 'PUT', credentials: 'same-origin',
            headers: { 'X-PFM-CSRF': S.csrf, 'Content-Type': 'application/octet-stream' },
            body: f.slice(off, Math.min(f.size, off + CH))
          });
          var c = await parse(r);
          if (c.status === 200 || (c.status === 409 && typeof c.received === 'number')) { off = c.received; break; }
          if (c.status === 401 && c.login) showLogin('Your session ended. Please sign in again.');
          throw fail(c);
        } catch (e) {
          if (e.fatal || o.cancel || tries >= 6) throw e;
          say(o, 'Connection problem (' + e.message + '). Retrying in ' + (2 * tries) + ' s…');
          await sleep(2000 * tries);
        }
      }
      o.bar.value = off;
      var secs = (Date.now() - t0) / 1000, rt = secs > 0 ? (off - start) / secs : 0;
      say(o, fmt(off) + ' of ' + fmt(f.size) + (rt > 0 ? ' · ' + rate(rt) + ' · about ' + Math.max(1, Math.round((f.size - off) / rt)) + ' s left' : ''));
    }
    say(o, 'Finishing…');
    d = await upCall(o, 'upload/finish', { id: id });
    if (d.status !== 200) throw fail(d);
    o.bar.value = o.bar.max; say(o, 'Uploaded ' + fmt(f.size) + '.', 'done'); upEnd(o);
  }
  async function uploadFiles(files) {
    if (S.uploading || !files.length) return;
    S.uploading = true; $('upBtn').disabled = true;
    var dir = S.path, overwrite = $('overwrite').checked, ok = 0, failed = 0, wake = null, rows = [];
    files.forEach(function (f, i) { rows.push(upRow(f, dir, rows[i - 1])); });     // in the order chosen, above older items
    try { if (navigator.wakeLock) wake = await navigator.wakeLock.request('screen'); } catch (x) { wake = null; }
    for (var i = 0; i < files.length; i++) {
      var o = rows[i];
      try { await send(files[i], o, dir, overwrite); ok++; }
      catch (err) {
        if (err.message === 'cancelled') {
          say(o, 'Cancelled.', 'err'); upEnd(o);
          if (o.id) api('upload/cancel', { id: o.id }).catch(function () {});
        } else {
          failed++;
          say(o, 'Failed: ' + err.message + (err.fatal ? '' : ' Choose the same file again to continue where it stopped.'), 'err'); upEnd(o);
          if (err.login) { rows.slice(i + 1).forEach(function (r) { say(r, 'Not sent: signed out.', 'err'); upEnd(r); }); break; }
        }
      }
    }
    try { if (wake) wake.release(); } catch (x) {}
    S.uploading = false; $('upBtn').disabled = false; $('upfiles').value = '';
    if (ok && S.path === dir && S.view === 'files') list(dir);
  }
  $('upBtn').addEventListener('click', function () { $('upfiles').click(); });
  $('upfiles').addEventListener('change', function () { uploadFiles(Array.prototype.slice.call($('upfiles').files || [])); });
  var dz = $('dropzone'), depth = 0;
  dz.addEventListener('dragenter', function (e) { if (e.dataTransfer && Array.prototype.indexOf.call(e.dataTransfer.types, 'Files') >= 0) { e.preventDefault(); depth++; dz.classList.add('drag'); } });
  dz.addEventListener('dragover', function (e) { if (dz.classList.contains('drag')) e.preventDefault(); });
  dz.addEventListener('dragleave', function () { if (--depth <= 0) { depth = 0; dz.classList.remove('drag'); } });
  dz.addEventListener('drop', function (e) {
    e.preventDefault(); depth = 0; dz.classList.remove('drag');
    var fs = Array.prototype.slice.call(e.dataTransfer.files || []).filter(function (f) { return f.size > 0 || f.type; });
    uploadFiles(fs);
  });
  window.addEventListener('beforeunload', function (e) { if (S.uploading) { e.preventDefault(); e.returnValue = ''; } });

  // ---------------------------------------------------------------- start
  refreshState().then(function (d) {
    if (!d) { showLogin('The Pi did not answer.'); return; }
    var upd = null; try { upd = sessionStorage.getItem('pfm.updated'); sessionStorage.removeItem('pfm.updated'); } catch (e) { /* private mode */ }
    if (d.auth) enter(d);
    else if (upd && upd === d.version) showLogin('Pi-Manager ' + upd + ' is installed and your settings were kept. Sign in again to carry on.', true);
    else showLogin(d.passwordSet === false ? 'No password is set on the Pi yet. Run: sudo pi-manager-passwd' : '');
  });
})();

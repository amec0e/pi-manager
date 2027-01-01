// Pi-Manager - browser side. Talks to the Python service at ./api/ (same origin).
// Everything shown from the Pi is inserted with textContent, never as HTML.
(function () {
  'use strict';
  var $ = function (id) { return document.getElementById(id); };
  var S = { csrf: '', maxUpload: 0, path: null, home: '', whole: false, uploading: false, editing: null,
    admin: 0, adminAt: 0, adminAvailable: false, view: '', hist: { cpu: [], temp: [] }, poll: null,
    selecting: false, sel: new Set(), entries: [], listed: null,
    pr: { timer: null, data: null, sort: 'name', desc: false, paused: false, view: 'procs', svc: null } };
  var ONCE_ENDS = /^((ventoy|sdimg|isoimager)\/start|ventoy\/download|disk\/apply|versions\/(isoimager|install|update|ventoy|self))$/;      // (the same as on the Pi)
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
    p.style.maxHeight = ''; p.classList.remove('tall');
    var r = b.getBoundingClientRect(), w = p.offsetWidth, h = p.offsetHeight, cx = r.left + r.width / 2;
    var left = Math.max(8, Math.min(cx - 28, innerWidth - w - 8));
    var up = r.bottom + 10 + h > innerHeight - 8 && r.top - 10 - h > 8;
    var room = up ? r.top - 18 : innerHeight - r.bottom - 18;       // a long one on a small screen fits nowhere: the side with more room, and it scrolls
    if (h > room) {
      up = r.top > innerHeight - r.bottom; room = Math.max(120, up ? r.top - 18 : innerHeight - r.bottom - 18);
      p.style.maxHeight = room + 'px'; p.classList.add('tall'); h = Math.min(h, p.offsetHeight);
    }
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
  // Paths in addresses. A file name can hold bytes that aren't UTF-8 (from an old system or a damaged drive): the Pi sends
  // each as one odd character (\udc80 to \udcff), which encodeURIComponent() and decodeURIComponent() refuse.
  function odd(p) { return /[\ud800-\udfff]/.test(String(p).replace(/[\ud800-\udbff][\udc00-\udfff]/g, '')); }
  function enc(p) {
    if (!odd(p)) return encodeURIComponent(p);
    return String(p).replace(/[\ud800-\udbff][\udc00-\udfff]|[\s\S]/g, function (c) {
      var n = c.charCodeAt(0);
      return c.length === 1 && n >= 0xd800 && n <= 0xdfff ? '%' + (n >= 0xdc80 && n <= 0xdcff ? n - 0xdc00 : 63).toString(16).toUpperCase() : encodeURIComponent(c);
    });
  }
  function dec(t) {
    try { return decodeURIComponent(t); } catch (e) { /* bytes that aren't UTF-8 */ }
    return t.replace(/(?:%[0-9a-f]{2})+/gi, function (run) {
      for (var out = '', i = 0, n; i < run.length;) {
        for (n = 12; n; n -= 3) try { if (i + n <= run.length) { out += decodeURIComponent(run.substr(i, n)); i += n; break; } } catch (e) { /* shorter */ }
        if (!n) { out += String.fromCharCode(0xdc00 + parseInt(run.substr(i + 1, 2), 16)); i += 3; }
      }
      return out;
    });
  }
  function pathHash(p) { return enc(p).replace(/%2F/g, '/'); }
  function hashOf(p) { return '#/' + pathHash(p); }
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
    var post = body !== undefined, done = function () {
      ONCE.busy--; if (post) ONCE.last = Date.now();
      if (post && ONCE.on && ONCE_ENDS.test(ep)) onceLock();                 // the Pi has ended it already: the next change asks again
    };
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
  // For looking something up: never rejects. No answer (the connection dropped, the phone slept, the Pi is restarting) comes back
  // as status 0 with the reason, after one more try, so what waits for it can say so or try again.
  function get(ep, opts) {
    return api(ep, undefined, Object.assign({ retry: 1 }, opts)).catch(function () {
      return { status: 0, net: true, error: 'The Pi didn\u2019t answer. Check your connection and try again.' };
    });
  }
  function noReply(d) { return d.status === 0 || d.status >= 502; }       // nothing about the thing asked for: ask again later
  function q(p) {                                  // (lighttpd refuses an address with such bytes in it, so they go in base64 there)
    if (!odd(p)) return '?p=' + encodeURIComponent(p);
    return '?p64=' + btoa(enc(p).replace(/%([0-9A-F]{2})/g, function (m, h) { return String.fromCharCode(parseInt(h, 16)); })).replace(/\+/g, '-').replace(/\//g, '_');
  }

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
      if (o.preLog && o.pre) logPaint($('modalPre'), o.pre); else if (o.preMd && o.pre) mdDoc($('modalPre'), o.pre);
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
  // Once people were added (Settings, Users) the sign-in page asks for a name too. Until then the box is there for
  // password managers only, with the main account's name in it.
  function loginNames() {
    $('shareHint').hidden = !S.portal;
    var on = !!S.names, u = $('user');
    $('userField').classList.toggle('one', !on); u.classList.toggle('sr', !on); u.tabIndex = on ? 0 : -1; u.required = on;
    if (on) u.removeAttribute('aria-hidden'); else { u.setAttribute('aria-hidden', 'true'); u.value = 'pi-manager'; }
    if (on && !u.dataset.set) { u.dataset.set = '1'; try { u.value = localStorage.getItem('pfm.user') || 'pi-manager'; } catch (e) { /* private mode */ } }
    $('rememberTxt').textContent = 'Keep me signed in on this device for ' + (S.days === 1 ? '1 day' : (S.days || 30) + ' days');
  }
  function showLogin(msg, ok) {
    if (S.updTo && /^Your session ended/.test(msg || '')) { updSeen(msg); return; }
    if (S.selfUpd) return;            // updating Pi-Manager: the new version signs everyone out, but "it's installed" comes first
    if (!$('login').hidden && /^Your session ended/.test(msg || '')) return;   // a late reply after signing out: keep the message
    S.csrf = ''; stopPoll(); wakeSync(); $('app').hidden = true; $('login').hidden = false; barPaint();
    $('loginMsg').textContent = '';
    if (msg) $('loginMsg').appendChild(el('div', { cls: 'flash ' + (ok ? 'ok' : 'error'), text: msg }));
    $('httpHint').hidden = location.protocol === 'https:';
    loginNames();
    $('certHint').hidden = !S.ca;                            // setup offers a certificate to install (since 2.24.0)
    $('pw').value = '';
    $('pw').focus({ preventScroll: true });                  // (a phone opens its keyboard only when you tap)
    window.scrollTo(0, 0);
    if (S.pageVer) fetch('api/state', { credentials: 'same-origin' }).then(parse).then(function (d) {   // signed out by an update?
      if (d.version && d.version !== S.pageVer) { newVersion(d.version); return; }
      S.names = !!d.names; S.portal = !!d.portal; S.days = d.days; loginNames();              // someone may have added users meanwhile
    }, function () {});
  }
  if (window.visualViewport) window.visualViewport.addEventListener('resize', function () {
    if (!$('login').hidden && document.activeElement === $('pw'))       // keyboard opened: keep the box in view, centred
      $('pw').closest('.login-card').scrollIntoView({ block: 'center' });
  });
  function enter(d) {
    if (d.guest) { location.replace('share'); return; }              // a guest has a page of their own
    if (S.wasUser !== undefined && S.wasUser !== d.user) { location.reload(); return; }      // someone else signed in on this page: start afresh
    S.wasUser = d.user;
    S.csrf = d.csrf; applyState(d);
    $('login').hidden = true; $('app').hidden = false; route(); wakeSync(); reqPoll();
    zipRestore();                                // compress / extract / move / copy still running, or finished and not dismissed
    if (S.adminAvailable) { actImgPoll(true); actOneRestore(); }   // the same for Ventoy, SD Imager, firewall and installs
    if (S.view !== 'dash') get('sysinfo').then(function (x) { if (x.status === 200) { $('hostName').textContent = x.hostname; $('hostModel').textContent = x.model; } });
  }
  $('loginForm').addEventListener('submit', function (e) {
    e.preventDefault();
    $('loginBtn').disabled = true;
    var who = S.names ? $('user').value.trim().toLowerCase() : '';
    api('login', { user: who, password: $('pw').value, remember: $('remember').checked }, { quiet: true }).then(function (d) {
      $('loginBtn').disabled = false;
      if (d.status === 200) {
        if (S.names) try { localStorage.setItem('pfm.user', who || 'pi-manager'); } catch (x) { /* private mode */ }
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
    var d = await api('logout', {});
    if (d.status === 200 || d.status === 401) { showLogin('Signed out.', true); return; }
    flash('error', 'You may still be signed in: ' + (d.error || 'the Pi didn\u2019t answer.')); if (S.view === 'term') route();
  });

  // ---------------------------------------------------------------- keep the screen on
  // While you're signed in on a phone or tablet the screen stays on (Settings, Session and display turns that off), and
  // on any device during an upload, a zip or a copy. The browser drops the lock when the page goes to the background,
  // and iPhones may only give one after a tap: it's asked for again then.
  var WAKE = { l: null, asking: false, busy: 0, on: true };
  try { WAKE.on = localStorage.getItem('pfm.awake') !== '0'; } catch (e) { /* private mode */ }
  function wakeCan() { return !!navigator.wakeLock; }
  function wakeMobile() { return matchMedia('(pointer: coarse)').matches; }
  function wakeWant() { return !document.hidden && !!S.csrf && (WAKE.busy > 0 || (WAKE.on && wakeMobile())); }
  function wakeSync() {
    if (!wakeCan() || WAKE.asking) return;
    if (!wakeWant()) { var l = WAKE.l; WAKE.l = null; if (l) l.release().catch(function () {}); return; }
    if (WAKE.l && !WAKE.l.released) return;
    WAKE.asking = true;
    navigator.wakeLock.request('screen').then(function (l) {
      WAKE.asking = false; WAKE.l = l;
      l.addEventListener('release', function () { if (WAKE.l === l) WAKE.l = null; });
      if (!wakeWant()) wakeSync();
    }, function () { WAKE.asking = false; });             // refused for now: the next tap, or half a minute, asks again
  }
  function wakeHold(on) { WAKE.busy = Math.max(0, WAKE.busy + (on ? 1 : -1)); wakeSync(); }
  ['pointerup', 'touchend', 'keydown'].forEach(function (n) { document.addEventListener(n, function () { if (!WAKE.l) wakeSync(); }, { passive: true, capture: true }); });
  document.addEventListener('visibilitychange', wakeSync);
  setInterval(wakeSync, 30000);

  // ---------------------------------------------------------------- state + admin mode
  function adminLeft() { return Math.max(0, Math.round(S.admin - (Date.now() - S.adminAt) / 1000)); }
  function applyState(d) {
    S.maxUpload = d.maxUpload || 0;
    S.home = d.home || ''; S.whole = !!d.whole;
    S.admin = d.admin || 0; S.adminAt = Date.now(); S.adminAvailable = !!d.adminAvailable;
    S.adminSys = !!d.adminSys && S.admin > 0;
    S.user = d.user || ''; S.mayAdmin = d.mayAdmin !== false; S.mayTerm = d.mayTerm !== false;
    $('tabTerm').hidden = !S.mayTerm; $('tabSsh').hidden = !S.mayAdmin; $('setTabUsers').hidden = !S.mayAdmin;
    $('logout').title = 'Signed in as ' + (S.user || 'the main account');
    if (d.adminOnce && S.admin) { ONCE.on = true; ONCE.last = 0; }   // a one-change unlock left over (page reloaded): it locks now
    $('upHint').textContent = (S.maxUpload ? 'Largest file ' + fmt(S.maxUpload) + '. ' : 'No size limit (256 MB of disk is always kept free). ') + 'Files go up in pieces and resume after a Wi-Fi drop. You can also drop files on the list.';
    $('homeBtn').hidden = !S.whole;
    paintAdmin();
  }
  function refreshState() {
    return fetch('api/state', { credentials: 'same-origin' }).then(parse).then(function (d) {
      S.ca = !!d.ca; S.names = !!d.names; S.portal = !!d.portal; S.days = d.days;
      if (d.version && !S.pageVer) S.pageVer = d.version;
      else if (d.version && d.version !== S.pageVer) {
        if (d.version === S.updTo) { updDone(); return null; }                     // this page's own update: it says so first
        if (!S.selfUpd) { newVersion(d.version); return null; }
      }
      if (d.auth) { S.csrf = d.csrf; applyState(d); }
      return d;
    }, function () { return null; });
  }
  // A new Pi-Manager signs everyone out (since 2.22.2). A page still running the old version's code reloads itself
  // to the sign-in page of the new one, which says why.
  async function newVersion(v) {
    if (S.reloads) return;
    S.reloads = true;
    try { sessionStorage.setItem('pfm.updated', v); } catch (e) { /* private mode: no note, still reloads */ }
    for (var i = 0; i < 40; i++) {                   // not while its setup restarts the web server
      var d = await get('state', { quiet: true, timeout: 5000 });
      if (d.status === 200 && !d.finishing) break;
      await sleep(1500);
    }
    location.reload();                               // the page is never cached, and its files carry the version in their address
  }
  // Updating Pi-Manager from this page: S.updTo is the version it installs, S.updJob its job (null: no such update runs). The
  // new version signs everyone out, so what the page first hears from it is "not signed in" or a new version number, and not
  // always in the answer the update itself waits for: a restart can fit between two of its questions, and a phone that slept
  // through it asks for something else first. Whoever sees it calls this, and "it's installed" shows once.
  // It waits for the last steps of the new version's setup, which restart the web server for a moment: an OK pressed then
  // would end on the browser's "can't connect" page, and only after them has the update really worked.
  async function updDone() {
    if (updOver()) return;
    var ver = S.updTo, waited = 0, last = Date.now(), old = 0; S.updEnd = S.selfUpd = true;
    VER.polling = false; VER.sig = ''; stopPoll();
    actOne('ver', Object.assign({}, S.updJob, { state: 'running', step: 'restart', item: 'self', pct: null, done: null, total: null, phase: 'Pi-Manager ' + ver + ' is running. Its setup is at the last steps\u2026' }));
    while (waited < 120000) {
      var d = await get('state', { quiet: true, timeout: 5000 });
      if (d.status === 200 && d.version === ver && !d.finishing) break;
      if (d.status === 200 && d.version !== ver && ++old > 1) { updFail(ver, S.updJob, 'Pi-Manager ' + ver + '\u2019s setup stopped at its last steps and put the version you had back.'); refreshState(); return; }
      await sleep(1000); waited += Math.min(Date.now() - last, 10000); last = Date.now();
    }
    S.updTo = null; S.updEnd = false;                                               // (selfUpd stays: nothing shows the sign-in page before OK)
    actOne('ver', Object.assign({}, S.updJob, { state: 'done', item: 'self', ended: Date.now() / 1000, pct: null, error: null }));
    ask({ title: 'Pi-Manager ' + ver + ' is installed', input: false, info: true, ok: 'OK',
      text: 'The update finished and your settings were kept.\n' + W('Press OK to sign out. Then sign in again on the new version.') }).then(function () {
      api('logout', {}, { quiet: true, timeout: 3000 }).catch(function () {}).then(function () { newVersion(ver); });
    });
  }
  function updOver() { return !S.updTo || !!S.updEnd; }
  function updFail(ver, j, err) {
    err = err || 'Pi-Manager ' + ver + ' didn\u2019t come up.';
    VER.polling = false; VER.sig = '';
    actOne('ver', Object.assign({}, j, { state: 'error', ended: Date.now() / 1000, pct: null, error: err + ' Details: sudo cat /var/cache/pi-manager-update/update.log' }));
    S.selfUpd = S.updEnd = false; S.updTo = null; updMark('');
    flash('error', err + ' If setup stopped, the version you had keeps running with its settings. Details are in the Versions card, or on the Pi: sudo cat /var/cache/pi-manager-update/update.log');
  }
  // "Not signed in" while such an update runs: was it the new version, or did the session simply end? -> true: the window
  // shows, false: the old version answers, null: nothing does
  async function updSeen(msg) {
    var d = await get('state', { quiet: true, timeout: 5000 });
    if (updOver()) return true;
    if (d.status !== 200) return null;                                              // restarting: verPoll keeps asking
    if (d.version === S.updTo) { updDone(); return true; }
    if (!d.auth && msg) { S.updTo = null; S.selfUpd = false; updMark(''); showLogin(msg); }
    return false;
  }
  // Remembered in this browser for a day: a phone may throw the page away meanwhile, and it opens on the new version's sign-in page
  function updMark(v) {
    try { if (v) localStorage.setItem('pfm.updating', JSON.stringify({ v: v, t: Date.now() })); else localStorage.removeItem('pfm.updating'); } catch (e) { /* private mode */ }
  }
  function updMarked() {
    try { var m = JSON.parse(localStorage.getItem('pfm.updating') || 'null'); return m && Date.now() - m.t < 86400000 ? m : null; } catch (e) { return null; }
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
    if (was && !adminLeft()) { flash('ok', 'Admin mode has locked again.'); relist(); }
  }, 1000);
  // Unlock admin mode. The "Unlock admin" button (once = false) opens it for 10 minutes. Anything else that
  // needs it asks for the password as a pop-up (once = true): admin mode is on only for that one change and
  // locks again by itself as soon as the change is done (no requests running, no dialog open).
  // each = true: for something that takes the password every time, also while admin mode is on (which then carries on after it)
  async function unlockAdmin(once, what, each) {
    once = once === true;
    var err = '';
    for (;;) {
      var pw = await ask(once
        ? { title: 'Admin password needed', type: 'password', admin: true, label: 'Admin password', ok: 'Continue', err: err,
            text: (what || 'This') + (each ? ' needs the admin password each time, also while admin mode is on, because it decides who can get in over SSH.'
              : ' needs the admin password. It\u2019s used for this one change only: admin mode locks again as soon as it\u2019s done.') }
        : { title: 'Unlock admin mode', type: 'password', admin: true, label: 'Admin password', ok: 'Unlock for 10 minutes', err: err,
            text: 'For 10 minutes, everything you do here runs as root: you can change almost any file (including system files), end almost any process and restart services. A mistake can stop the Pi from working. Lock it again as soon as you are done.' });
      if (pw === null) return;
      if (!pw) { err = 'Type the admin password.'; continue; }
      var d = await api('admin/unlock', each ? { password: pw, once: true, ask: true } : { password: pw, once: once });
      if (d.status === 200) {
        S.admin = d.admin; S.adminAt = Date.now(); ONCE.on = once; ONCE.last = Date.now(); paintAdmin();
        if (!once) {
          clearFlash(); flash('ok', 'Admin mode is on for 10 minutes.');
          relist();
        }
        return true;
      }
      if (d.status === 401) return;
      if (d.status === 429 || d.status === 503) { flash('error', d.error || 'Admin unlock failed.'); return; }
      err = d.status === 403 ? (d.error || 'Wrong admin password.') + ' Try again.' : (d.error || 'Admin unlock failed.');
    }
  }
  // the one-change unlock: lock again once nothing is running and no dialog is open for a moment
  function dialogOpen() { return ['modal', 'dop', 'pick', 'perm', 'who', 'mv', 'cmp'].some(function (id) { return !$(id).hidden; }); }
  function onceLock() {           // (resolves once it's locked)
    ONCE.on = false; S.admin = 0; S.adminSys = false; paintAdmin();
    // once: only a one-change unlock ends (the Pi may already have ended it, and given back admin mode that was on before)
    return api('admin/lock', { once: true }).then(function (d) {
      if (d && d.admin) { S.admin = d.admin; S.adminAt = Date.now(); paintAdmin(); }
      relist();
      return d;
    });
  }
  setInterval(function () {
    if (ONCE.on && !adminLeft()) { ONCE.on = false; paintAdmin(); }    // the Pi already ended it
    else if (ONCE.on && !ONCE.busy && Date.now() - ONCE.last > 2500 && !dialogOpen()) onceLock();
  }, 500);
  $('adminBtn').addEventListener('click', function () { unlockAdmin(false); });
  $('adminLockBtn').addEventListener('click', function () {
    api('admin/lock', {}).then(function (d) {
      if (d.status === 401) return;
      if (d.status !== 200) { flash('error', 'Admin mode may still be on: ' + (d.error || 'the Pi didn\u2019t answer.')); return; }
      S.admin = 0; S.adminSys = false; paintAdmin(); flash('ok', 'Admin mode locked.'); if (DV.view) driveRender(); relist(); });
  });

  // ---------------------------------------------------------------- routing: #dash  #/folder/path  #edit/file/path
  function setView(v) {
    if (v !== 'files') { LS.n++; fSpin(false); }     // a folder still loading must not pull you back to Files when it arrives
    if (v !== 'files') { LS.n++; fSpin(false); }          // a folder still on its way doesn't pull you back to Files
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
    $('ssh').hidden = v !== 'ssh'; $('tabSsh').classList.toggle('active', v === 'ssh');
    $('settings').hidden = v !== 'settings'; $('tabSet').classList.toggle('active', v === 'settings');
    if (v === 'ssh') sshLoad();
    if (v === 'settings') setLoad();
    barPaint();
  }
  // ---------------------------------------------------------------- Activity (menu, under Dashboard)
  // The log the Pi keeps of everything done on this page and in its terminals. Pages of 25, 50 or 100;
  // only admin mode can clear it.
  var AL = { page: 1, pages: 1, per: 25, busy: false, open: {}, cat: '', q: '', sig: '' };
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
  // An update whose changelog the page can open (Pi-Manager, ISOImager): which one, and the version it went to.
  // Older entries don't say, so their line is read ("Updated Pi-Manager to 2.24.0").
  function alogUpd(e) {
    var NAMES = { self: 'Pi-Manager', isoimager: 'ISOImager' }, u = e.upd, m;
    if (!e.ok) return null;
    if (u && NAMES[u.what] && /^\d{1,3}\.\d{1,3}\.\d{1,3}$/.test(u.version || '')) return { what: u.what, name: NAMES[u.what], version: u.version };
    if ((m = /^Updated Pi-Manager to (\d{1,3}\.\d{1,3}\.\d{1,3})$/.exec(e.what || ''))) return { what: 'self', name: 'Pi-Manager', version: m[1] };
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
  function alogSecs(x) { return x < 1 ? 'under a second' : x < 60 ? (x < 10 ? +x.toFixed(1) : Math.round(x)) + ' s' : x < 3600 ? Math.floor(x / 60) + ' min ' + Math.round(x % 60) + ' s' : Math.floor(x / 3600) + ' h ' + Math.floor(x % 3600 / 60) + ' min'; }
  function alogFact(e, k) { return (e.facts || []).filter(function (f) { return f[0] === k; }).map(function (f) { return f[1]; })[0]; }
  function alogDevice(e) {                  // "iPhone, Safari": what it was done from
    var k = alogKind(e), b = alogBrowser(e.dev);
    return (k === 'Unknown' ? '' : k) + (b === 'Unknown' ? '' : (k === 'Unknown' ? '' : ', ') + b) || e.host || e.ip || 'an unknown device';
  }
  // The small line under an entry says what matters for that kind: what happened and where for a file, the folder and the
  // result for a command, the device for a sign-in. (It used to be the device's host name for all of them.)
  function alogUnder(e, me) {
    var t = [e.title || ''], by = e.sys ? 'by ' + e.sys : '';
    if (e.cat === 'terminal') {
      if (e.title === 'Command') t = [e.cwd ? 'in ' + e.cwd : '', by, e.run ? 'still running' : typeof e.exit === 'number' ? (e.exit ? 'exit code ' + e.exit : '') : '', !e.run && e.dur >= 1 ? alogSecs(e.dur) : ''];
      else t.push(by);
    } else if (e.cat === 'signin' || e.old) {
      t = e.old ? t : []; if (e.n > 1) t.push(e.n + ' times');
      t.push(me ? 'This device' : e.old ? '' : alogDevice(e), e.host || e.ip);
    } else {
      if (e.cat === 'files' || e.cat === 'transfers') t.push(alogFact(e, 'Where') || alogFact(e, 'From') || alogFact(e, 'Saved in') || '');
      t.push(by);
    }
    if (e.user) t.push('signed in as ' + e.user);
    return t.filter(Boolean).join(' \u00b7 ');
  }
  function alogRow(e, meTag) {
    var ACT_NAMES = { 'Signed in': 'Successful sign-in' };   // older entries, logged before the wording changed
    // a short row (when, what, and a line that fits its kind); tap it for the details, each on its own line
    var me = !!e.who && e.who === meTag, what = ACT_NAMES[e.what] || e.what, key = e.id || (e.t0 || e.t) + '|' + e.what, cmd = e.title === 'Command';
    var t = el('time', { cls: 'alog-t', text: fullTime(e.t) }); t.setAttribute('datetime', new Date(e.t * 1000).toISOString());
    var out = e.net === 'outside', breach = out && e.ok;   // from outside, and it worked: the LAN-only rule was got round
    var bad = cmd && !e.run && e.exit > 0;
    var sum = el('summary', {}, [t,
      el('span', { cls: 'alog-what' }, [el('span', { cls: 'alog-txt' + (cmd && !e.hidden ? ' mono' : ''), text: what }), e.n > 1 ? el('span', { cls: 'chip bad', text: '\u00d7 ' + e.n }) : null,
        e.admin ? el('span', { cls: 'chip', text: e.cat === 'terminal' ? 'root' : 'admin' }) : null, e.ok ? null : el('span', { cls: 'chip bad', text: 'failed' }),
        out ? el('span', { cls: 'chip bad', text: 'from outside' }) : null]),
      el('small', { cls: 'alog-who' + (bad ? ' warn' : ''), text: alogUnder(e, me) })]);
    var kv = el('dl', { cls: 'alog-kv' });
    function line(k, v, cls) {
      if (v === null || v === undefined || v === '' || v === false) return;
      kv.appendChild(el('dt', { text: k })); kv.appendChild(el('dd', { cls: cls || '' }, [].concat(v)));
    }
    var device = [['Host name', e.host || (out ? 'Not looked up (an outside address)' : 'Not known on your network')], ['IP address', e.ip || '\u2014'],
      ['Where from', out ? 'Outside: not a private address' : 'A private address, or the Pi itself'], ['Device type', alogKind(e)], ['Browser', alogBrowser(e.dev)]];
    if (e.title) line('What', e.title);
    if (cmd) {
      line('Command', e.hidden ? 'Not recorded: it was typed with a space in front, or the shell\u2019s history is off' : el('pre', { cls: 'alog-cmd', text: e.cmd || e.what }));
      line('Folder', e.cwd, 'mono');
      line('System user', e.sys);
      line('Started', fullTime(e.t));
      line('Ran for', e.run ? 'Still running' : typeof e.dur === 'number' ? alogSecs(e.dur) : null);
      line('Result', e.run ? null : e.lost ? 'Not known: Pi-Manager restarted while it ran' : typeof e.exit === 'number' ? (e.exit === 0 ? 'Worked (exit code 0)' : 'Exit code ' + e.exit + (e.exit === 130 ? ' (stopped with Ctrl+C)' : e.exit === 127 ? ' (command not found)' : '')) : 'The shell ended with it');
      line('Terminal', e.term ? String(e.term) + (e.admin ? ' (root)' : '') : null);
    } else {
      if (e.n > 1) { line('Attempts', String(e.n), 'alog-n'); line('First', fullTime(e.t0)); line('Last', fullTime(e.t)); }
      (e.facts || []).forEach(function (f) { line(f[0], f[1], /path|where|from|^to$|folder|name$|key|mounted/i.test(f[0]) && /[\/:]/.test(f[1]) ? 'mono' : ''); });
      if (e.sys) line(/Added|Made|Uploaded/.test(e.title || '') ? 'Made by (system user)' : 'Done by (system user)', e.sys);
      if (!(e.n > 1)) line(e.job ? 'Started' : 'Time', fullTime(e.t));
      if (e.job) line('Result', 'Notifications shows how it ended');
      else if (!e.ok || e.old || e.cat === 'signin') line('Result', e.ok ? 'Done' : 'Failed');
    }
    if (e.user) line('Signed in as', e.user);
    if (e.cat === 'signin' || e.old || out) device.forEach(function (r) { line(r[0], r[1]); });
    else line('Done from', (me ? 'This device: ' : '') + alogDevice(e) + (e.host || e.ip ? ' (' + (e.host || e.ip) + ')' : ''));
    if (e.cat !== 'signin' && !cmd && (e.admin || e.old)) line('Admin mode', alogAdmin(e));
    var u = alogUpd(e);
    if (u) {                                         // an update: what that version changed, from its changelog
      var notes = el('button', { type: 'button', cls: 'btn small', text: 'Changelog for ' + u.version });
      notes.title = 'What changed in ' + u.name + ' ' + u.version;
      notes.addEventListener('click', function () { verChanges(u.what, u.name, notes, u.version); });
      line('Changes', notes);
    }
    if (breach) kv.insertBefore(el('div', { cls: 'alog-warn', text: 'This came from an address that isn\u2019t private, and it worked. If that was you, on a network you allowed in setup, it\u2019s fine. If not, something let it through: check your router\u2019s port forwarding and UPnP, the firewall and lighttpd\u2019s settings, and change both passwords.' }), kv.firstChild);
    var row = el('details', { cls: 'alog-row' + (e.ok ? '' : ' bad') + (breach ? ' breach' : '') }, [sum, kv]);
    if (AL.open[key]) row.open = true;
    row.addEventListener('toggle', function () { if (row.open) AL.open[key] = 1; else delete AL.open[key]; });
    return row;
  }
  function alogCatsPaint(cats) {
    var box = $('alogCats'), sig = JSON.stringify(cats) + AL.cat; if (box.dataset.sig === sig) return;
    box.dataset.sig = sig; box.textContent = '';
    [['', 'Everything']].concat(cats).forEach(function (x) {
      var b = el('button', { type: 'button', cls: 'alog-cat' + (AL.cat === x[0] ? ' on' : ''), text: x[1] });
      b.setAttribute('aria-pressed', String(AL.cat === x[0]));
      b.addEventListener('click', function () { AL.cat = x[0]; alogCatsPaint(cats); alogLoad(1); });
      box.appendChild(b);
    });
  }
  var alogQT = null;
  $('alogQ').addEventListener('input', function () {
    clearTimeout(alogQT);
    alogQT = setTimeout(function () { AL.q = $('alogQ').value.trim().slice(0, 100); alogLoad(1); }, 300);
  });
  async function alogLoad(page) {
    if (page) AL.page = page;
    if (AL.busy) return; AL.busy = true; $('alogRefresh').disabled = true;
    var ask4 = AL.cat + '|' + AL.q;
    var d = await get('activity?page=' + AL.page + '&limit=' + AL.per + (AL.cat ? '&cat=' + AL.cat : '') + (AL.q ? '&q=' + encodeURIComponent(AL.q) : ''));
    AL.busy = false; $('alogRefresh').disabled = false;
    if (d.status !== 200) { if (d.status !== 401) errorFlash(d); return; }
    if (ask4 !== AL.cat + '|' + AL.q) { alogLoad(1); return; }            // the kind or the search changed meanwhile
    if (d.page > d.pages && d.total) { alogLoad(d.pages); return; }      // the log got shorter (cleared, or trimmed)
    alogCatsPaint(d.cats || []);
    var list = $('alogList'); list.textContent = '';
    d.items.forEach(function (e) { list.appendChild(alogRow(e, d.me)); });
    $('alogEmpty').textContent = AL.cat || AL.q ? 'Nothing found.' : 'Nothing logged yet. What is done on this site shows here.';
    $('alogEmpty').hidden = d.total > 0;
    $('alogSum').textContent = d.total ? d.total.toLocaleString() + (d.total === 1 ? ' entry' : ' entries') + (AL.cat || AL.q ? ' found' : '') + (d.own ? ' of your own' : '') + ' \u00b7 ' + fmt(d.size) + ' on the Pi' : '';
    $('alogPager').hidden = d.pages <= 1;
    $('alogPage').textContent = 'Page ' + d.page + ' of ' + d.pages;
    AL.page = d.page; AL.pages = d.pages;
    $('alogFirst').disabled = $('alogPrev').disabled = d.page <= 1;
    $('alogNext').disabled = $('alogLast').disabled = d.page >= d.pages;
    $('alogClear').disabled = !d.total && !AL.cat && !AL.q; $('alogClear').hidden = !!d.own;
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
    h = dec(raw);
    // (uploads used to keep you in Files, where their rows were; their progress is in Notifications now, on every tab)
    if (h === '' || h === 'dash') { setView('dash'); return; }
    if (h === 'activity' || h === 'dash/activity') { setView('activity'); return; }
    if (h === 'procs' || h === 'svcs') { setPv(h); setView('procs'); return; }
    if (h === 'term') { setView('term'); return; }
    if (h === 'net' || h === 'net/connections' || h === 'net/ports' || h === 'net/firewall' || h === 'net/rules') { netSub({ net: 'fw', 'net/connections': 'ov', 'net/ports': 'ports', 'net/firewall': 'fw', 'net/rules': 'rules' }[h]); setView('net'); return; }
    if (/^ssh(\/(hardening|keys|backups))?$/.test(h)) { subTabs(SH, h.split('/')[1] || 'status'); setView('ssh'); return; }
    if (/^settings(\/(users|updates|session))?$/.test(h)) { subTabs(ST, h.split('/')[1] || 'account'); setView('settings'); return; }
    if (h === 'imgw') { location.replace('#ventoy'); return; }        // Image Writer's old address (before 2.22.9)
    if (h === 'storage' || h === 'parts' || h === 'ventoy') { setView(h); return; }
    if (/^sdimg\/(shrink|expand)$/.test(h)) { history.replaceState(null, '', '#sdimg/edit'); lastHash = location.hash; h = 'sdimg/edit'; }       // (their own tabs up to 2.29.5)
    if (/^sdimg(\/(backup|restore|edit|verify))?$/.test(h)) { sdSub(h.split('/')[1] || 'backup'); setView('sdimg'); barPaint(); return; }
    if (/^isoimager(\/(write|verify|create|backup))?$/.test(h)) { isoSub(h.split('/')[1] || 'write'); setView('isoimager'); return; }
    if (h.indexOf('edit/') === 0) openEditor(h.slice(5));
    else list(h.replace(/^\/+/, '').replace(/\/+$/, ''));
  }
  // Pages that collect changes (firewall, rules, SSH, partitions, Settings) all use one floating bar, #applyBar: it's there
  // only while something is changed, and has Discard changes and Apply changes. Leaving with changes not applied asks
  // first, whether you go to another tab or sub tab, sign out, reload or close the page. Each place registers
  // {name, count, items, save, discard, keeps(hash)}: items() says what will change: [what, 'old -> new'] each. The bar shows on the
  // pages keeps() is true for. here: {count, discard} when the bar is about less than everything (one drive); extra: one more
  // button. A window with its own Save (permissions, the text editor) has no items, so it never gets the bar; it only asks
  // before you leave, in its own words if it has say().
  var UNSAVED = [], lastHash = location.hash;
  function unsavedHere(toHash) {
    return UNSAVED.filter(function (u) { return u.count() > 0 && !(toHash !== undefined && u.keeps(toHash)); })[0];
  }
  async function leaveOk(toHash) {               // true: go ahead (saved or discarded); false: stay
    var u = unsavedHere(toHash); if (!u) return true;
    var n = u.count(); navOpen(false);             // the phone menu would sit on top of the question
    var a = await ask({ title: u.items ? 'Apply your changes?' : 'Save your changes?', input: false, ok: u.items ? 'Apply changes' : 'Save',
      alt: u.items ? 'Discard changes' : 'Don\u2019t save', cancel: 'Stay here',
      text: u.say ? u.say() : n + ' ' + u.name + (n === 1 ? ' change isn\u2019t ' : ' changes aren\u2019t ') + (u.items ? 'applied' : 'saved') + ' yet.' });
    if (a === 'alt') { u.discard(); return leaveOk(toHash); }
    if (a === true) return (await u.save()) ? leaveOk(toHash) : false;
    return false;
  }
  var BAR = { u: null, open: true, busy: false };
  try { BAR.open = localStorage.getItem('pfm.applyList') !== '0'; } catch (e) { /* private mode */ }
  function barPaint() {
    var box = $('applyBar'), u = !S.csrf ? null : UNSAVED.filter(function (x) { return x.items && x.keeps(location.hash) && barCount(x) > 0; })[0] || null;
    BAR.u = u;
    box.hidden = !u || PE.on; document.body.classList.toggle('has-applybar', !!u);          // (not while a size is dragged: it could come up under the finger)
    if (!u) return;
    var n = barCount(u), x = $('applyExtra'), ol = $('applyList'), t = n + ' ' + u.name + (n === 1 ? ' change' : ' changes') + (u.where ? u.where() : '') + ' not applied yet';
    if ($('applyTxt').textContent !== t) $('applyTxt').textContent = t;                // (read out only when it says something new)
    x.hidden = !u.extra; x.textContent = u.extra ? u.extra.text : '';
    [x, $('applyDiscard'), $('applyGo')].forEach(function (b) { b.disabled = BAR.busy; });
    $('applyShow').textContent = BAR.open ? 'Hide list' : 'Show list'; $('applyShow').setAttribute('aria-expanded', String(BAR.open));
    ol.hidden = !BAR.open; ol.textContent = '';
    if (BAR.open) u.items().forEach(function (i) { ol.appendChild(changeLi(i)); });
    barRoom();
  }
  // the page can scroll far enough to show what's behind the bar
  function barRoom() { if (!$('applyBar').hidden) document.documentElement.style.setProperty('--applyh', $('applyBar').offsetHeight + 28 + 'px'); }
  window.addEventListener('resize', barRoom);
  function changeLi(x) { return el('li', {}, [el('b', { text: x[0] }), ': ', rich(el('span'), x[1])]); }
  function barCount(u) { return u.here ? u.here.count() : u.count(); }
  $('applyShow').addEventListener('click', function () {
    BAR.open = !BAR.open; try { localStorage.setItem('pfm.applyList', BAR.open ? '1' : '0'); } catch (e) { /* private mode */ }
    barPaint();
  });
  $('applyExtra').addEventListener('click', function () { if (BAR.u && BAR.u.extra && !BAR.busy) { BAR.u.extra.fn(); barPaint(); } });
  $('applyDiscard').addEventListener('click', function () { var u = BAR.u; if (!u || BAR.busy) return; (u.here || u).discard(); barPaint(); });
  $('applyGo').addEventListener('click', async function () {
    var u = BAR.u; if (!u || BAR.busy) return;
    BAR.busy = true; barPaint();
    try { await (u.here && u.here.save || u.save)(); } finally { BAR.busy = false; barPaint(); }
  });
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
  var NT = { data: null, dashAt: 0, err: '', prev: null, timer: null, upnp: null, upnpBusy: false, upnpAt: 0, upnpAuto: false, busy: false, open: {} };
  var REACH = { local: ['good', 'Only this Pi'], 'lan-fw': ['good', 'Private networks (firewall)'], lan: ['idle', 'Your network'],
    'fw-rules': ['idle', 'Firewall rules decide'], 'fw-local': ['good', 'Only this Pi (firewall)'], 'fw-ips': ['good', 'Only certain addresses (firewall)'], 'fw-out': ['idle', 'Private networks and certain addresses (firewall)'], any: ['warning', 'Every network the Pi is on'], internet: ['critical', 'The internet'] };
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
    var d = await api('net' + (fresh ? '?fresh=1' : '')).catch(function () { return { status: 0 }; });
    if (S.view !== 'net' && S.view !== 'dash' && !fresh) return;
    if (d.status !== 200) { NT.err = d.error || 'Couldn\u2019t read the network.'; if (d.status !== 401) $('netSum').textContent = d.error || 'Couldn\u2019t read the network.'; return; }
    if (NT.data) {                                               // traffic per second since the last look
      var dt = d.time - NT.data.time;
      d.ifaces.forEach(function (i) {
        var o = NT.data.ifaces.filter(function (x) { return x.name === i.name; })[0];
        if (o && dt > 0 && i.rx >= o.rx && i.tx >= o.tx) { i.rxRate = (i.rx - o.rx) / dt; i.txRate = (i.tx - o.tx) / dt; }
      });
    }
    NT.data = d; if (S.view === 'dash') return;         // (the dashboard draws it itself, with its live rates)
    netRender(); netUpnpAuto();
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
  function netForwards() {        // what the last router check found open to this Pi
    var u = NT.upnp; return u && !u.error && u.found ? u.mappings.filter(function (m) { return u.mine.indexOf(m.ip) >= 0; }) : [];
  }
  function netRender() {
    var d = NT.data; if (!d) return;
    var fwd = netForwards(), only = d.fw && d.fw.active && d.fw.lanOnly;
    var bad = d.alerts.filter(function (a) { return a.level === 'bad' || a.level === 'warn'; }).length + (fwd.length ? 1 : 0);
    $('netSum').textContent = (bad ? bad + (bad === 1 ? ' thing' : ' things') + ' to look at' :
      only ? 'The firewall is on' : 'Nothing public found') +
      ' \u00b7 ' + d.listen.length + ' open ports \u00b7 ' + d.conns.filter(function (c) { return c.where !== 'local'; }).length + ' connections';
    // what to look at. The green boxes say only what was checked, and what can't be seen from the Pi.
    var al = $('netAlerts'); al.textContent = '';
    if (fwd.length) al.appendChild(netAlert('warn', 'Your router sends ' + (fwd.length === 1 ? 'a port' : fwd.length + ' ports') + ' from the internet to this Pi',
      'Router port ' + fwd.slice(0, 6).map(function (m) { return m.ext + '/' + m.proto.toLowerCase(); }).join(', ') + ', opened with UPnP. ' +
      (only ? 'The firewall still blocks visitors whose address isn\u2019t private or in your rules. ' : '') + 'Close what you don\u2019t need under Router (UPnP) below.'));
    d.alerts.forEach(function (a) { al.appendChild(netAlert(a.level, a.title, a.text, a.fixes)); });
    if (!bad && only) al.insertBefore(netAlert('good', d.fw.outside.length ? 'The firewall lets in private networks and the addresses in your rules' : 'The firewall only lets in private networks',
      'That\u2019s your own network, VPNs and any other private address' + (d.fw.docker ? ' (Docker\u2019s ports aren\u2019t covered, see below)' : '') + '. It goes by address, so it can\u2019t stop visitors ' +
      'who come in through a tunnel or remote-access app on the Pi, or through a router or proxy that hides where they\u2019re from: those look local.'), al.firstChild);
    else if (!bad) al.insertBefore(netAlert('good', 'Nothing public found', 'The Pi has no public address, and nobody is connected from one right now. ' +
      'Your router decides what gets in from the internet. Ports you forwarded by hand on it can\u2019t be seen from here, so check its own settings too' +
      (NT.upnpBusy ? ' (checking it for UPnP ports now\u2026)' : NT.upnp && !NT.upnp.error ? '' : ', and use Router (UPnP) below') + '.'), al.firstChild);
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
    else if (fw.active && fw.lanOnly) line(['good', 'On'], fw.anywhere.length ? 'Lets in private networks, and anyone where the rules below say so.' : fw.outside.length ? 'Lets in private networks and the other addresses in your rules.' : 'Lets in private networks only.');
    else if (fw.active) line(['warning', 'On, with your own rules'], 'Incoming: ' + (fw.incoming || '?') + '. Open Ports shows who each port lets in.');
    else line(['idle', 'Off'], 'ufw is installed but switched off.');
    if (fw.error) box.appendChild(el('p', { cls: 'muted', text: 'ufw said: ' + fw.error }));
    box.appendChild(el('p', { cls: 'muted', text: 'Your network: ' + (d.lans.join(', ') || 'none found') + (d.vpns.length ? ' \u00b7 VPN: ' + d.vpns.join(', ') : '') }));
    var ids = ['ufw-install', 'fw-lan'].concat(Object.keys(d.fixes).filter(function (k) { return k.indexOf('rule-del:') === 0; }), ['fw-off']);
    var fx = ids.map(function (k) { return d.fixes[k]; }).filter(Boolean);
    if (fx.length) box.appendChild(el('div', { cls: 'nfixes' }, fx.map(function (f) { return netFixBox(f); })));
    netRulesRender();
  }
  var NWHO = { default: 'Main setting', local: 'Only this Pi', private: 'Private networks', anyone: 'Anyone', ips: 'Only certain addresses\u2026' };
  // Changes to who can reach a port and to the defaults wait here until you press Apply changes (then one window shows
  // every command). The 5-second refresh redraws from the Pi's state with these on top, so nothing is lost.
  NT.pend = {};
  function netPendCount() { return Object.keys(NT.pend).length; }
  function netMain() { var fw = NT.data.fw; return fw.active ? (fw.lanOnly ? 'private networks' : 'your rules') : 'firewall off, anyone who can reach the Pi'; }
  function netPendItems() {                // each change as "what: how it is -> how it will be"
    var fw = NT.data.fw, word = { allow: 'Allow', deny: 'Block (deny)', reject: 'Refuse (reject)' };
    return Object.keys(NT.pend).sort().map(function (k) {
      var p = NT.pend[k];
      if (p.kind === 'policy') return ['Defaults, ' + p.dir, (word[fw[p.dir]] || fw[p.dir] || 'unknown') + ' \u2192 ' + word[p.policy]];
      var r = NT.data.listen.filter(function (x) { return x.port === p.port && x.proto === p.proto; })[0] || {};
      return ['Port ' + p.port + '/' + p.proto + (p.name ? ' (' + p.name + ')' : ''), (r.fwMode === 'ips' ? 'Only ' + (r.fwIps || []).join(', ') : netWhoText(r.fwMode || 'default', [], netMain())) + ' \u2192 ' +
        (p.who === 'ips' ? 'Only ' + p.ips.join(', ') : netWhoText(p.who, [], netMain()))];
    });
  }
  // Who can reach one port: a button on the row opens a card (like Compress) with every choice explained and
  // the whole address list in a box you can read and edit, however long it is.
  var NWHO_HINT = { default: 'Follows Defaults at the top of this page.', local: 'Only programs on the Pi itself. Every other device is blocked.',
    anyone: 'Any device that can reach the Pi. That includes the internet if your router forwards this port or the Pi has a public address (IPv6 often is).', ips: 'Only the addresses and networks you list. Every other device is blocked.' };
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
      $('whoWhat').textContent = (o.name ? o.name + (o.unit ? ' (' + o.unit + ')' : '') + ' listens on this port. ' : '') + 'The change waits until you press Apply changes.';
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
    if (!on) { NT.pend = {}; barPaint(); return; }
    if (NT.drag) return;                                                            // never redraw under a rule being dragged
    if (!force && (menuFrom || !$('modal').hidden || !$('who').hidden)) return;     // don't redraw under a menu or a question
    var main = netMain();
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
    netSvcFill();
    if (!$('narPre').textContent) netAddPreview();
    barPaint();
  }
  // Rules: press and hold one (mouse or finger), then drag it up or down. That only rearranges the list here:
  // Apply changes shows the ufw commands that make it so (take each moved rule out, put it back in its place), Discard
  // changes puts it back. Every change on the Rules tab (move, remove, add) only changes the list here until then. NT.rl is that list:
  // {rule} for a rule the Pi has, {rule, gone} for one to remove, {add, show} for a new one. null when nothing changed.
  NT.rl = null;
  function netRlBase() { return NT.data.fw.added.slice(); }
  function netRlKeep() { return (NT.rl || []).filter(function (x) { return x.rule && !x.gone; }).map(function (x) { return x.rule; }); }
  function netRlStart() { if (!NT.rl) NT.rl = netRlBase().map(function (l) { return { rule: l }; }); return NT.rl; }
  function netRlMoved() {                 // the rules that are taken out and puts back (worked out the same way as on the Pi)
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
    if (it.rule) it = rl.filter(function (x) { return x.rule === it.rule; })[0];     // (with nothing changed yet, the row isn't from this list)
    if (!it) return;
    if (!it.rule) rl.splice(rl.indexOf(it), 1); else it.gone = !it.gone;
    if (!netRlCount()) NT.rl = null;
    netRulesRender(true);
  }
  function netRlItems() {
    var out = [], moved = netRlMoved(), left = (NT.rl || []).filter(function (x) { return !x.gone; });
    (NT.rl || []).forEach(function (x) { if (x.gone) out.push([x.rule.replace(/^ufw /, ''), 'place ' + (netRlBase().indexOf(x.rule) + 1) + ' \u2192 removed']); });
    left.forEach(function (x, i) {
      if (!x.rule) out.push([x.show, 'new \u2192 place ' + (i + 1)]);
      else if (moved.indexOf(x.rule) >= 0) out.push([x.rule.replace(/^ufw /, ''), 'place ' + (netRlBase().indexOf(x.rule) + 1) + ' \u2192 place ' + (i + 1)]);
    });
    return out;
  }
  async function netOrderSave() {
    if (!NT.rl) return true;
    var ok = await netRule({ kind: 'rules', gone: NT.rl.filter(function (x) { return x.gone; }).map(function (x) { return x.rule; }),
      final: NT.rl.filter(function (x) { return !x.gone; }).map(function (x) { return x.rule ? { rule: x.rule } : { add: x.add }; }) });
    if (ok) { NT.rl = null; netRulesRender(true); }
    return ok;
  }
  async function netRlQueue(sp) {          // a rule made somewhere else (Connections): it joins the Rules list, and waits there for Apply changes
    var p = await api('net/rule/preview', { spec: sp });
    if (p.status !== 200) { if (p.status !== 401) errorFlash(p); return; }
    var rl = netRlStart(), it = { add: sp, show: p.title };
    if (sp.action === 'deny' || sp.action === 'reject') rl.unshift(it); else rl.push(it);
    location.hash = '#net/rules'; netRulesRender(true);
  }
  function netOrderDiscard() { NT.rl = null; if (NT.data) netRulesRender(true); }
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
      if (y < 70) window.scrollBy(0, -12); else if (y > innerHeight - 90 - ($('applyBar').hidden ? 0 : $('applyBar').offsetHeight)) window.scrollBy(0, 12);   // near an edge: scroll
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
      NT.rl = map; if (!netRlCount()) NT.rl = null; netRulesRender(true);       // only rearranged here until Apply changes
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
  UNSAVED.push({ name: 'firewall', count: netPendCount, items: netPendItems, save: netSave, discard: netDiscard,
    keeps: function (h) { return h === '#net' || h === '#net/firewall'; } });
  // (after the firewall's, so on the Firewall tab its own changes come first; these keep on every Network tab)
  UNSAVED.push({ name: 'rule', count: function () { return NT.data ? netRlCount() : 0; }, items: netRlItems, save: netOrderSave, discard: netOrderDiscard,
    keeps: function (h) { return h.indexOf('#net') === 0; } });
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
    // goes into the list (blocks at the top, the rest at the bottom); nothing runs until Apply changes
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
        r.reach === 'fw-ips' ? 'Only ' + r.from.join(', ') + (r.out ? ' (not all of these are private)' : '') : r.reach === 'fw-out' ? 'Your rules also let in ' + r.from.filter(function (x) { return netPrivList().indexOf(x) < 0; }).join(', ') :
        r.dock ? 'A Docker container: the firewall doesn\u2019t limit it' : r.quiet ? r.quiet : r.open === 'lan' ? 'on ' + r.addrs.join(', ') : '';
      if (r.six) note += (note ? '. ' : '') + 'The internet too, if your router lets IPv6 in';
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
  function netIfShown(i) { return i.addrs.length || i.rx || i.tx; }
  function netIfBox(i) {                              // one interface: here and in the dashboard's Network card
    return el('div', { cls: 'netif' }, [
      el('div', { cls: 'top' }, [el('b', { text: i.name }), el('div', { cls: 'rates' }, [
        el('span', { text: '\u2193 ' + (i.rxRate !== undefined ? rate(i.rxRate) : '\u2026') }), el('span', { text: '\u2191 ' + (i.txRate !== undefined ? rate(i.txRate) : '\u2026') })])]),
      kvList([['Type', NKIND[i.kind] || 'Network'], ['State', i.up ? 'up' : 'down'], ['Wi-Fi network', i.ssid ? '\u201c' + i.ssid + '\u201d' : null],
        ['Signal', i.signal !== null && i.signal !== undefined ? i.signal + ' dBm' : null], ['Router', i.gw || null, 'mono'],
        ['Received', i.rx !== null && i.rx !== undefined ? fmt(i.rx) : null], ['Sent', i.tx !== null && i.tx !== undefined ? fmt(i.tx) : null]], 'tight meta'),
      i.addrs.length ? el('div', { cls: 'ntags' }, i.addrs.filter(function (a) { return !a.temp; }).map(function (a) {
        return el('span', { cls: 'ntag' + (a.tag === 'public6' || a.tag === 'internet' ? ' warn' : '') }, [el('b', { text: NTAG[a.tag] || a.tag }), a.a + '/' + a.p]);
      })) : null]);
  }
  function netIfRender() {
    var d = NT.data, box = $('netIf'); box.textContent = '';
    d.ifaces.filter(netIfShown).forEach(function (i) { box.appendChild(netIfBox(i)); });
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
    if (!u.found) { box.appendChild(netAlert('info', 'No router answered', 'UPnP is probably switched off on your router, which is the safer setting: programs can\u2019t open ports on it. Ports forwarded by hand don\u2019t show here, only in the router\u2019s own settings.')); return; }
    var mine = u.mappings.filter(function (m) { return u.mine.indexOf(m.ip) >= 0; });
    box.appendChild(el('p', { cls: 'muted', text: 'Your router' + (u.external ? ' (internet address ' + u.external + ')' : '') + ' has ' + u.mappings.length +
      ' port' + (u.mappings.length === 1 ? '' : 's') + ' opened with UPnP, ' + (mine.length ? mine.length + ' to this Pi.' : 'none to this Pi.') + (u.cut ? ' It didn\u2019t give the whole list, so there may be more.' : '') +
      ' Ports forwarded by hand may only show in the router\u2019s own settings.' }));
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
    var d = await get('net/upnp');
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
    var job = d.job, miss = 0; actOne('net', job); NT.busy = true;
    try {
      while (job && job.state === 'running') {
        await sleep(1000);
        var j = await get('net/job', { timeout: 20000 });
        if (j.status === 200 && j.job && j.job.id === job.id) { job = j.job; miss = 0; actOne('net', job); }
        else if (j.status === 401) break;
        else if (j.status === 200 || ++miss > 60) {
          job = Object.assign({}, job, { state: 'error', ended: Date.now() / 1000, error: 'The Pi lost track of this change (did it restart?). The page shows how things stand now.' });
          actOne('net', job);
        }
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
  var MIB = 1048576;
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
  function fsName(p) { return p.fstype ? ({ vfat: 'FAT32', exfat: 'exFAT', ntfs: 'NTFS', iso9660: 'ISO 9660', swap: 'swap' }[p.fstype] || p.fstype) : p.ext ? 'extended (holds the partitions from 5 up)' : 'no file system'; }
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
  // How full a partition is: from the system when it's mounted, else read from its own file system (ext4, FAT32) by the
  // Pi, like GParted shows it. null when it isn't known (an unmounted NTFS, a change that's still waiting).
  function roomOf(p) { return p.total ? { total: p.total, used: p.used, avail: p.avail || 0 } : p.pend ? null : p.room || null; }
  function isRootfs(p) { return p.mounts.indexOf('/') >= 0 || /^(rootfs|writable)$/i.test(p.label || p.partlabel || ''); }
  function roomBar(r, color, cls) {          // used (solid) and free (striped green), side by side
    var pct = r.used > 0 ? Math.max(1, Math.min(100, Math.round(100 * r.used / Math.max(1, r.total)))) : 0;
    var b = el('div', { cls: 'room-bar ' + (cls || '') }), u = el('span', { cls: 'room-used' }); seg(b, color); u.style.width = pct + '%'; b.appendChild(u);
    return b;
  }
  // a partition's cells, as on the Storage page: name and device, file system and size, room used, where it's mounted
  function partCells(p, disk) {
    var n = el('td', { cls: 'pnm' }); n.appendChild(seg(el('span', { cls: 'swatch' }), FS_COLOR[p.fstype] || '#6b7385'));
    n.appendChild(el('strong', { text: partName(p) })); n.appendChild(el('div', { cls: 'muted mono', text: p.path }));
    var ids = !p.pend && idLine(p, disk); if (ids) n.appendChild(ids);
    var fs = el('td', { cls: 'pfs' }, [el('div', { text: fsName(p) }), el('div', { cls: 'muted', text: fmt(p.ext && p.extEnd ? p.extEnd + 1 - p.start : p.size) })]);
    var u = el('td', { cls: 'use' });
    var r = roomOf(p);
    if (r) {
      u.appendChild(el('div', {}, [el('b', { cls: 'pfree', text: fmt(r.avail) + ' free' })]));
      u.appendChild(el('div', { cls: 'muted', text: fmt(r.used) + ' used of ' + fmt(r.total) }));
      u.appendChild(roomBar(r, FS_COLOR[p.fstype] || '#6b7385'));
    } else u.appendChild(el('span', { cls: 'muted', text: p.pend || p.ext || p.mounts.length ? '' : p.fstype === 'swap' ? '' : 'free space not known (not mounted)' }));
    return [n, fs, u, el('td', { cls: 'mp', text: p.mounts.join(', ') })];
  }
  async function driveLoad() {
    var d = await get('storage');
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
      if (document.hidden || !S.csrf || !DV.view || PE.on || menuFrom || tipOpen || !$('dop').hidden) return;
      driveLoad().then(function (d) { if (d && !PE.on) driveRender(true); });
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
  async function needAdmin(what, each) {
    if (adminLeft() && !each) return true;
    if (!S.mayAdmin) { flash('error', (what || 'Changing drives') + ' needs admin mode, which your user isn\u2019t allowed to unlock.'); return false; }
    if (!S.adminAvailable) { flash('error', (what || 'Changing drives') + ' needs admin unlock, which is turned off. Re-run setup to turn it on.'); return false; }
    return (await unlockAdmin(true, what || 'Changing drives', each)) === true && adminLeft() > 0;
  }
  // An answer that never came (browsers stop waiting after a few minutes, and a big drive can take hours; or the phone
  // slept) doesn't mean the Pi stopped: ask until it's done with the drive. -> how a list of changes ended (id), or what's
  // known of the drives then; null: signed out
  function noAnswer(d) { return d.status === 0 || d.status === 502 || d.status === 503 || d.status === 504; }
  async function driveWait(name, id) {
    var told = false, idle = 0;
    for (;;) {
      var d = await get('storage', { quiet: true, timeout: 60000 });
      if (d.status === 401) return null;
      if (d.status === 200) {
        if (id && d.applied && d.applied[id]) return d.applied[id];
        if (!(d.busy || {})[name]) { if (++idle > 1) return { status: 0, data: d }; }
        else { idle = 0; if (!told) { told = true; flash('ok', 'The Pi is still working on ' + name + '. Don\u2019t unplug it. This page says so when it\u2019s finished.'); } }
      }
      await sleep(4000);
    }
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
      if (!k.parts.length) body.appendChild(el('tr', {}, [el('td', { cls: 'muted', text: k.pttype ? 'No partitions yet.' : 'No partitions on it yet. Use the Partition Manager to set it up.' })]));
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
      box.appendChild(el('div', { cls: 'df-sub', text: (k.parts.length ? 'Mount a partition to see how much room is left on it.' : 'Nothing is stored on it yet.') + (unpart ? ' ' + fmt(unpart) + ' is unallocated.' : '') }));
      return box;
    }
    var free = 0, total = 0, used = 0;
    m.forEach(function (p) { free += p.avail || 0; total += p.total; used += p.used; });
    var pct = Math.round(100 * used / Math.max(1, total));
    box.appendChild(el('div', { cls: 'df-n' }, [el('b', { text: fmt(free) }), ' free']));
    box.appendChild(el('div', { cls: 'df-sub', text: fmt(used) + ' used of ' + fmt(total) + ' (' + pct + '%)' + (m.length > 1 ? ' across ' + m.length + ' mounted partitions' : '') }));
    if (m.length < k.parts.length) box.appendChild(el('div', { cls: 'df-sub', text: (k.parts.length - m.length) + (k.parts.length - m.length === 1 ? ' partition isn\u2019t' : ' partitions aren\u2019t') + ' mounted' }));
    if (unpart) box.appendChild(el('div', { cls: 'df-sub', text: fmt(unpart) + ' unallocated' }));
    var b = el('div', { cls: 'bar df-bar' + (pct >= 90 ? ' hot' : '') }), bi = el('span'); bi.style.width = pct + '%'; b.appendChild(bi); box.appendChild(b);
    return box;
  }
  function diskBar(k) {                            // the small bar on the Storage page (Partition Manager's own is peBar)
    var bar = el('div', { cls: 'pbar' }), items = [];
    k.parts.forEach(function (p) { items.push({ start: p.start, size: p.size, p: p }); });
    k.free.forEach(function (f) { if (f.size >= 16 * MIB) items.push({ start: f.start, size: f.size, free: f }); });
    items.sort(function (a, b) { return a.start - b.start; });
    if (!items.length) { var e = el('div', { cls: 'pseg free', text: k.pttype ? 'Nothing on it yet' : 'No partition table' }); e.style.flex = '1'; bar.appendChild(e); return bar; }
    items.forEach(function (it) {
      var b = el('div', { cls: 'pseg' + (it.free ? ' free' : '') });
      b.style.flex = String(Math.max(it.size / k.size, 0.025));              // small pieces stay visible
      if (it.size / k.size < 0.12) b.classList.add('tiny');                  // too narrow for its words on a phone (the list under it has them)
      if (it.p) {
        var r = roomOf(it.p); seg(b, FS_COLOR[it.p.fstype] || '#6b7385');
        b.appendChild(el('span', { text: partName(it.p) }));
        if (r) { b.classList.add('has-room'); var f = el('span', { cls: 'fill' }); f.style.width = Math.max(1, Math.round(100 * r.used / r.total)) + '%'; b.insertBefore(f, b.firstChild); }
        b.title = partName(it.p) + ' (' + it.p.path + '): ' + fsName(it.p) + ', ' + fmt(it.p.size) + (r ? ', ' + fmt(r.avail) + ' free' : '');
      } else { b.appendChild(el('span', { cls: 'pseg-n', text: 'Unallocated' })); b.appendChild(el('small', { text: fmt(it.size) })); b.title = 'Unallocated: ' + fmt(it.size); }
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
      text: 'Every partition on ' + k.name + ' is unmounted, and the drive is switched off if it can be, so you can unplug it.' }))) return;
    if (!(await needAdmin())) return;
    var d = await api('storage/eject', { dev: k.name, fp: k.fp });
    if (noAnswer(d)) {
      var w = await driveWait(k.name); if (!w) return;
      var now = w.data && w.data.disks.filter(function (x) { return x.name === k.name; })[0];
      d = !now ? { status: 200, poweredOff: true } : !mounted(now).length && !now.mounts.length ? { status: 200 } : { status: 500, error: k.model + ' is still mounted, so don\u2019t unplug it yet. Try again.' };
    }
    if (d.status !== 200) { if (d.status !== 401) errorFlash(d); }
    else if ((d.others || []).length) flash('ok', k.model + ' (' + k.name + ') is unmounted, so you can take the card or drive out. Don\u2019t unplug the whole reader or dock: ' + d.others.join(' and ') + ' in it ' + (d.others.length === 1 ? 'is' : 'are') + ' still in use.');
    else flash('ok', k.model + (d.poweredOff ? ' is switched off. You can unplug it now.' : ' is unmounted. You can unplug it now.'));
    if (d.status !== 401) { await driveLoad(); driveRender(); }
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
        var err = o.check ? o.check() : '', mine = dopDone;
        if (o.confirm && $('dopConfirm').value !== o.confirm) return;
        if (err && err.then) {                         // it asks the Pi first
          $('dopOk').disabled = true; $('dopErr').textContent = '';
          err.catch(function () { return 'The Pi did not answer.'; }).then(function (e) {
            if (dopDone !== mine) return;
            upd(); $('dopErr').textContent = e || ''; if (!e) dopDone(true);
          });
          return;
        }
        if (err) { $('dopErr').textContent = err; return; }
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

  // ---------------------------------------------------------------- the partition view of Partition Manager and SD Imager's Edit image: a bar with a
  // handle to drag, the space used, free and unallocated in words, and one size control (slider, buttons, a number)
  var PE = { on: false };                          // a size is being dragged or slid: the page doesn't draw itself again under the finger
  // t: {used, free, none (unallocated), odd: [{name, size, why}] (the used space isn't known)}: together they're the whole image or drive
  function peTotals(box, t) {
    box.textContent = '';
    var odd = t.odd.reduce(function (a, x) { return a + x.size; }, 0);
    [['used', 'Used', t.used, 'by files and the file systems'],
      ['free', 'Free', t.free, 'inside the partitions'],
      ['none', 'Unallocated', t.none, 'in no partition'],
      odd ? ['odd', 'Not known', odd, 'used and free on ' + t.odd.slice(0, t.odd.length > 5 ? 4 : 5).map(function (x) { return x.name + ' (' + x.why + ')'; }).join(', ') + (t.odd.length > 5 ? ' and ' + (t.odd.length - 4) + ' more' : '')] : null].forEach(function (x) {
      if (x) box.appendChild(el('div', { cls: 'pe-t ' + x[0] }, [el('span', { cls: 'pe-tl', text: x[1] }), el('b', { text: fmt(x[2]) }), el('small', { text: x[3] })]));
    });
  }
  // The bar. c: {items(): [{key, start, size, name, text, color, used, free, kind: 'part' | 'none' | 'gone'}], sel(): key, pick(key), range(): what the
  // chosen one's size can be ({lo, hi, step, was, size, name}) or null, start(), set(bytes), done()}
  function peBar(host, c) {
    var bar = el('div', { cls: 'pbar big' }), grip = el('button', { type: 'button', cls: 'pe-h' }), bub = el('div', { cls: 'pe-b' }), drag = null, per = 1;
    host.textContent = ''; host.classList.add('pe'); bar.setAttribute('role', 'group'); bar.setAttribute('aria-label', 'Partitions');
    grip.setAttribute('role', 'slider'); grip.hidden = bub.hidden = true;
    host.appendChild(bar); host.appendChild(grip); host.appendChild(bub);
    function paint() {
      var items = c.items(), wide = host.clientWidth || 600, gap = items.length > 12 ? 1 : 4, px = Math.max(items.length * 4, wide - gap * (items.length - 1));
      var least = Math.min(wide < 500 ? 46 : 74, Math.floor(px / Math.max(1, items.length))), all = items.reduce(function (a, x) { return a + x.size; }, 0) || 1, small = 0, big = 0;
      items.forEach(function (x) { x.min = x.kind === 'part' ? least : Math.min(26, least); x.fix = false; });
      for (var again = true; again;) {             // the small ones get a width you can still see and tap, the rest is to scale
        again = false; small = big = 0;
        items.forEach(function (x) { if (x.fix) small += x.min; else big += x.size; });
        per = big / Math.max(1, px - small);
        items.forEach(function (x) { if (!x.fix && x.size / Math.max(1, per) < x.min) { x.fix = again = true; } });
      }
      var had = document.activeElement && bar.contains(document.activeElement) ? document.activeElement.dataset.key : '', left = 0, sel = c.sel(), at = null;
      bar.textContent = '';
      items.forEach(function (x) {
        var w = x.fix ? x.min : x.size / per, part = x.kind === 'part', tap = x.kind !== 'gone', s = el(tap ? 'button' : 'div', { cls: 'pseg' + (part ? '' : ' free') + (x.kind === 'gone' ? ' gone' : '') + (w < 60 ? ' tiny' : '') });
        if (tap) { s.type = 'button'; s.dataset.key = x.key; s.setAttribute('aria-pressed', String(x.key === sel)); s.addEventListener('click', function () { c.pick(x.key); }); }
        if (x.key === sel) { s.classList.add('sel'); if (part && !x.fix) at = left + w; }
        s.style.width = w + 'px'; s.style.marginLeft = left ? gap + 'px' : '0';
        var words = x.kind === 'gone' ? 'No longer in the image' : part ? x.name : 'Unallocated';
        if (w >= (part ? 40 : 66)) {
          s.appendChild(el('span', { cls: 'pseg-n', text: words }));
          s.appendChild(el('small', { text: part && w >= 100 ? x.text + ' \u00b7 ' + fmt(x.size) : fmt(x.size) }));
        }
        if (part) {
          seg(s, x.color);
          var lane = el('div', { cls: 'room-bar lane' + (x.used === null ? ' none' : '') });
          if (x.used !== null) {
            var u = seg(el('span', { cls: 'room-used' }), x.color), pc = Math.min(100, 100 * x.used / Math.max(1, x.size)); u.style.width = (x.used > 0 ? Math.max(1, pc) : 0) + '%'; lane.appendChild(u);
            if (w * (1 - pc / 100) > 84) lane.appendChild(el('span', { cls: 'room-n', text: fmt(x.free) + ' free' }));
          }
          s.appendChild(lane);
        }
        s.title = words + ': ' + (part ? x.text + ', ' + fmt(x.size) + (x.used === null ? '' : ', ' + fmt(x.used) + ' used, ' + fmt(x.free) + ' free') : fmt(x.size));
        if (tap) s.setAttribute('aria-label', s.title);
        bar.appendChild(s); left += w + gap;
      });
      if (!items.length) bar.appendChild(el('div', { cls: 'pseg free all', text: c.none || 'No partition table' }));
      if (had) { var f = bar.querySelector('[data-key="' + had + '"]'); if (f) f.focus(); }
      var r = c.range();
      grip.hidden = !drag && !(r && at !== null && r.hi > r.lo);
      if (at !== null) grip.style.left = Math.min(at + gap / 2, wide - 5) + 'px';
      if (r) {
        grip.setAttribute('aria-label', 'Size of ' + r.name); grip.setAttribute('aria-valuetext', fmt(r.size));
        grip.setAttribute('aria-valuemin', Math.round(r.lo / MIB)); grip.setAttribute('aria-valuemax', Math.round(r.hi / MIB)); grip.setAttribute('aria-valuenow', Math.round(r.size / MIB));
      }
      bub.hidden = !drag;
      if (drag && r) { bub.textContent = fmt(r.size); bub.style.left = Math.max(40, Math.min(wide - 40, parseFloat(grip.style.left) || 0)) + 'px'; }
    }
    function stop() { if (!drag) return; drag = null; PE.on = false; c.done(); }
    grip.addEventListener('pointerdown', function (ev) {
      var r = c.range(); if (!r || drag || ev.button) return;
      ev.preventDefault(); try { grip.setPointerCapture(ev.pointerId); } catch (e) { /* it's followed anyway */ }
      drag = { id: ev.pointerId, x: ev.clientX, size: r.size, per: per, key: c.sel() }; PE.on = true; c.start(); paint();
    });
    grip.addEventListener('pointermove', function (ev) {
      if (!drag || ev.pointerId !== drag.id) return;
      if (c.sel() !== drag.key || !c.range()) { stop(); return; }          // (it isn't there any more)
      c.set(peSnap(c.range(), drag.size + (ev.clientX - drag.x) * drag.per));
    });
    ['pointerup', 'pointercancel', 'lostpointercapture'].forEach(function (t) { grip.addEventListener(t, function (ev) { if (drag && ev.pointerId === drag.id) stop(); }); });
    grip.addEventListener('touchstart', function (ev) { ev.preventDefault(); }, { passive: false });          // (iOS: the page doesn't scroll along)
    grip.addEventListener('keydown', function (ev) {
      var d = { ArrowLeft: -1, ArrowDown: -1, ArrowRight: 1, ArrowUp: 1, PageDown: -10, PageUp: 10 }[ev.key], r = c.range(); if (!r || drag || (!d && ev.key !== 'Home' && ev.key !== 'End')) return;
      ev.preventDefault(); c.start(); c.set(ev.key === 'Home' ? r.lo : ev.key === 'End' ? r.hi : peStep(r, d)); c.done(); grip.focus();
    });
    return { paint: paint };
  }
  function peSnap(r, b) {                          // whole steps, and it catches on the size it had
    b = Math.round(b / r.step) * r.step;
    if (Math.abs(b - r.was) < r.step * 0.75) b = r.was;
    return Math.max(r.lo, Math.min(r.hi, b));
  }
  function peStep(r, d) {
    var b = d > 0 ? (Math.floor(r.size / r.step) + d) * r.step : (Math.ceil(r.size / r.step) + d) * r.step;
    return Math.max(r.lo, Math.min(r.hi, b));
  }
  // The size control under it, for the chosen partition; the same c as the bar. note(): a line of help under it. -> show(): the size changed
  function peSize(host, c, o) {
    var r = c.range(), GB = 1024 * MIB, unit = Math.max(r.was, r.size) >= GB || r.lo >= GB ? GB : MIB, sliding = false;
    var val = el('b'), room = el('span', { cls: 'pe-room' }), minus = el('button', { type: 'button', cls: 'btn', text: '\u2212' }), plus = el('button', { type: 'button', cls: 'btn', text: '+' });
    var sl = el('input', { type: 'range', min: 0, max: 1000, step: 1 }), num = el('input', { type: 'text', autocomplete: 'off' }), note = el('p', { cls: 'pe-note' }), said = '';
    minus.setAttribute('aria-label', 'Smaller'); plus.setAttribute('aria-label', 'Bigger'); sl.setAttribute('aria-label', 'Size of ' + r.name); num.inputMode = 'decimal';
    host.appendChild(el('div', { cls: 'pe-size' }, [
      el('div', { cls: 'pe-lab' }, [el('span', {}, ['Size ', val]), room]), el('div', { cls: 'pe-row' }, [minus, sl, plus]),
      el('div', { cls: 'pe-ends' }, [el('span', { text: (o.about ? 'Smallest: about ' : 'Smallest: ') + fmt(r.lo) }), el('span', { text: (r.most ? 'Biggest: ' : 'Slider up to ') + fmt(r.hi) })]),
      el('label', { cls: 'pe-type' }, ['Or type it ', num, el('span', { text: unit === GB ? 'GB' : 'MB' })]), note]));
    function show() {
      var x = c.range(); if (!x) return;
      if (!sliding) sl.value = Math.round(1000 * (x.size - r.lo) / Math.max(1, r.hi - r.lo));
      sl.style.setProperty('--v', Math.max(0, Math.min(100, 100 * (x.size - r.lo) / Math.max(1, r.hi - r.lo))) + '%'); sl.setAttribute('aria-valuetext', fmt(x.size));
      val.textContent = fmt(x.size); room.textContent = o.room();
      if (document.activeElement !== num) num.value = unit === GB ? String(+(x.size / GB).toFixed(2)) : String(Math.round(x.size / MIB));
      minus.disabled = x.size <= x.lo; plus.disabled = x.size >= x.hi;
      note.textContent = [said, o.note()].filter(Boolean).join(' '); note.hidden = !note.textContent;
    }
    function by(d) { return function () { c.start(); c.set(peStep(c.range(), d)); c.done(); var b = host.querySelectorAll('.pe-row .btn')[d < 0 ? 0 : 1]; if (b) b.focus({ preventScroll: true }); }; }
    minus.addEventListener('click', by(-1)); plus.addEventListener('click', by(1));
    sl.addEventListener('input', function () {
      if (!sliding) { sliding = PE.on = true; said = ''; c.start(); }
      var x = +sl.value; c.set(x <= 0 ? r.lo : x >= 1000 ? r.hi : peSnap(c.range(), r.lo + x / 1000 * (r.hi - r.lo)));
    });
    ['change', 'pointerup', 'touchend', 'blur', 'keyup'].forEach(function (t) { sl.addEventListener(t, function () { if (sliding) { sliding = PE.on = false; c.done(); } }); });
    num.addEventListener('focus', function () { num.select(); });
    num.addEventListener('keydown', function (ev) { if (ev.key === 'Enter') { ev.preventDefault(); num.blur(); } });
    num.addEventListener('change', function () {
      var m = /^\s*(\d+(?:[.,]\d+)?|[.,]\d+)\s*([mgt])?i?b?\s*$/i.exec(num.value), x = c.range(); if (!x) return;
      if (!m) { said = 'Type a number, like ' + (unit === GB ? '7.5' : '512') + '.'; show(); return; }
      var u = m[2] ? { m: MIB, g: GB, t: 1024 * GB }[m[2].toLowerCase()] : unit, b = Math.round(+m[1].replace(',', '.') * u / MIB) * MIB, top = x.top || x.hi, to = Math.max(x.lo, Math.min(top, b));
      if (Math.abs(to - x.was) < u / 100) to = x.was;                       // (what it had, typed with two decimals)
      said = b < x.lo - u / 100 ? 'It can\u2019t be smaller than ' + fmt(x.lo) + '.' : b > top + u / 100 ? 'It can\u2019t be bigger than ' + fmt(top) + '.' : '';
      c.start(); c.set(to); c.said = said; c.done();
    });
    said = c.said || ''; c.said = '';
    show();
    return show;
  }
  // after a change the bar with the list of changes comes up: what was just changed stays in view
  function peClear(host) {
    var a = $('applyBar'); if (a.hidden) return;
    var b = host.getBoundingClientRect(), d = b.bottom + 34 - a.getBoundingClientRect().top; if (d > 0 && b.top > 0) window.scrollBy(0, Math.max(0, Math.min(d, b.top - 70)));
  }
  window.addEventListener('resize', function () { if (PE.on) return; if (DV.view === 'parts' && DV.data) ptRender(true); else if (DV.view === 'sdimg' && ED.lay) edPaint(true); });

  // a partition's used and free space for its row in the list, in words and as a bar. odd: why it isn't known
  function peUse(it, odd) {
    return el('td', { cls: 'use' }, it.used === null ? [el('div', { text: 'Used and free: not known' }), el('div', { cls: 'muted', text: odd })]
      : [el('div', {}, [el('b', { cls: 'pfree', text: (it.fresh ? 'about ' : '') + fmt(it.free) + ' free' })]), el('div', { cls: 'muted', text: it.fresh ? 'empty once it\u2019s formatted' : fmt(it.used) + ' used of ' + fmt(it.size) }), roomBar({ used: it.used, total: it.size }, it.color)]);
  }
  function peNoneRow(it, note) {
    return el('tr', { cls: 'free' }, [el('td', { cls: 'pnm' }, [el('span', { cls: 'swatch free' }), el('strong', { text: it.kind === 'gone' ? 'No longer in the image' : 'Unallocated' })]),
      el('td', { cls: 'pfs' }, [el('div', { text: fmt(it.size) }), el('div', { cls: 'muted', text: note })]), el('td')]);
  }
  function peRow(tr, label, on, pick) {            // a row you can choose, like the bar's pieces
    tr.tabIndex = 0; tr.setAttribute('role', 'button'); tr.setAttribute('aria-label', label + ': show what can be done with it');
    if (on) { tr.classList.add('sel'); tr.setAttribute('aria-current', 'true'); }
    tr.addEventListener('click', function (ev) { if (!ev.target.closest('button,a')) pick(); });
    tr.addEventListener('keydown', function (ev) { if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); pick(); } });
  }

  // partition manager. Like GParted, every change waits in a list (DV.qs[drive]) and the bar shows the drive as it
  // will be; Apply runs them all in order on the Pi after one warning. On a system drive (the Pi runs from it) Apply
  // asks for the admin password for just those changes; the partitions the running system uses stay locked even then.
  DV.qs = {};
  function pmOps(k) { return (k && DV.qs[k.name]) || []; }
  function pmCount() { return Object.keys(DV.qs).reduce(function (n, x) { return n + DV.qs[x].length; }, 0); }
  function pmPartPath(k, n) { return k.path + (/\d$/.test(k.name) ? 'p' : '') + n; }
  // What's used in a partition, as GParted counts it: everything that isn't free, with what the file system needs for itself, so used and
  // free add up to its size. null: not known. (A file system much smaller than its partition: what's outside it counts as free.)
  function pmUsed(p) {
    var r = p.ext ? null : p.total ? { total: p.total, used: p.used } : p.room; if (!r) return null;
    var rest = p.size - r.total;
    return Math.max(0, Math.min(p.size, rest > Math.max(p.size / 20, 64 * MIB) ? r.used : r.used + Math.max(0, rest)));
  }
  function pmOdd(p) {                                // why it isn't known
    return !p.fstype ? 'no file system' : p.fstype === 'swap' ? 'swap space' : /^(ntfs|exfat|btrfs|xfs)$/.test(p.fstype) && !p.mounts.length ? 'mount it to see' : 'can\u2019t be read from ' + fsName(p);
  }
  function pmSim(k) {                       // the drive as it will be once the list has run
    var v = { name: k.name, path: k.path, model: k.model, size: k.size, logsec: k.logsec, pttype: k.pttype, fp: k.fp, protect: k.protect, sysEdit: k.sysEdit,
      kind: k.kind, parts: k.parts.map(function (p) { return Object.assign({}, p, { usedNow: pmUsed(p) }); }) };
    pmOps(k).forEach(function (o) {
      var p = v.parts.filter(function (x) { return x.partn === o.partn; })[0];
      if (o.op === 'table') { v.pttype = o.table; v.parts = []; }
      else if (o.op === 'create') {
        var s = Math.ceil(Math.max(o.start, MIB) / MIB) * MIB, e = Math.floor((o.end + 1) / MIB) * MIB - 1;
        v.parts.push({ partn: o.want, name: pmPartPath(k, o.want).replace('/dev/', ''), path: pmPartPath(k, o.want), start: s, size: e - s + 1,
          fstype: o.fs === 'fat32' ? 'vfat' : o.fs, label: o.label, mounts: [], pend: 'new', usedNow: o.fs ? 0 : null, fresh: !!o.fs });
      } else if (p && o.op === 'delete') v.parts.splice(v.parts.indexOf(p), 1);
      else if (p && o.op === 'format') { p.fstype = o.fs === 'fat32' ? 'vfat' : o.fs; p.label = o.label; p.usedNow = 0; p.fresh = true; p.pend = p.pend || 'format'; }
      else if (p && o.op === 'resize') { p.size = o.size; p.pend = p.pend || 'resize'; }
      else if (p && o.op === 'flag') { p.pend = p.pend || 'flag'; }
    });
    v.parts.sort(function (a, b) { return a.start - b.start; });
    var hi = v.pttype === 'gpt' ? v.size - 34 * (v.logsec || 512) : v.size; hi -= hi % MIB;
    var cur = MIB; v.free = [];
    v.parts.forEach(function (p) { if (p.start - cur >= MIB) v.free.push({ start: cur, end: p.start - 1, size: p.start - cur }); cur = Math.max(cur, Math.ceil((p.start + p.size) / MIB) * MIB); });
    if (v.pttype && hi - cur >= MIB) v.free.push({ start: cur, end: hi - 1, size: hi - cur });
    var x = extOf(v), cut = x && x.extEnd ? Math.floor((x.extEnd + 1) / MIB) * MIB : 0;      // where the extended partition ends, free space does too
    v.free = v.free.reduce(function (a, f) {
      return a.concat(f.start < cut && cut <= f.end ? [{ start: f.start, end: cut - 1, size: cut - f.start }, { start: cut, end: f.end, size: f.end + 1 - cut }] : [f]);
    }, []).filter(function (f) { return f.size >= (x && f.start > x.start && f.start < cut ? 2 : 1) * MIB; });
    return v;
  }
  function extOf(v) { return v.parts.filter(function (p) { return p.ext; })[0]; }         // MBR: the one that holds partitions 5 and up
  function inExt(v, f) { var x = extOf(v); return !!x && f.start > x.start && f.start <= x.extEnd; }
  function pmNextN(v, from) { var n = from || 1; while (v.parts.some(function (p) { return p.partn === n; })) n++; return n; }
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
    if (PE.on) return;                               // (a size is being dragged: it draws itself, and again when that's done)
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
    if (!k) { $('ptInfo').textContent = 'No drive can be changed here. Plug in a USB drive or SD card reader.'; $('ptBar').hidden = $('ptTot').hidden = true; PT.v = PT.k = null; $('ptSel').textContent = ''; $('ptTable').hidden = true; $('ptList').textContent = ''; $('ptSys').hidden = true; return; }
    sel.value = k.name; $('ptBar').hidden = false;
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
    ptViewPaint(k, v);
    if (!quiet || !DV.sel.key || PT.fp !== k.fp) ptSelPaint(k, v);         // (another drive, or a changed one, in its place: never the old one's buttons)
    barPaint();
  }
  var PT = { v: null, k: null, fp: '', show: null };         // the drive that's shown, with its changes
  function ptViewPaint(k, v) {
    PT.k = k; PT.v = v;
    var used = 0, free = 0, sum = 0, odd = [];
    v.parts.forEach(function (p) {
      if (p.ext) return; sum += p.size;
      if (p.usedNow === null) odd.push({ name: partName(p), size: p.size, why: pmOdd(p) }); else { used += p.usedNow; free += p.size - p.usedNow; }
    });
    $('ptTot').hidden = !v.pttype;
    peTotals($('ptTot'), { used: used, free: free, none: Math.max(0, v.size - sum), odd: odd });
    ptBar.paint();
    ptRoomPaint(v);
    ptListPaint(k, v);
  }
  function ptItems(all) {                            // the bar's pieces, from the start of the drive to the end
    var a = PT.v.parts.filter(function (p) { return !p.ext; }).map(function (p) {
      return { key: 'p' + p.partn, start: p.start, size: p.size, kind: 'part', name: partName(p), text: fsName(p), color: FS_COLOR[p.fstype] || '#6b7385', used: p.usedNow, free: p.usedNow === null ? null : p.size - p.usedNow, fresh: !!p.fresh, p: p };
    });
    PT.v.free.forEach(function (f) { if (all || f.size >= 16 * MIB) a.push({ key: 'f' + f.start, start: f.start, size: f.size, kind: 'none', f: f }); });
    return a.sort(function (x, y) { return x.start - y.start; });
  }
  function ptPart() { return PT.v && PT.v.parts.filter(function (p) { return 'p' + p.partn === DV.sel.key; })[0]; }
  function ptNoSize(k, p) {                          // why its size can't be changed, or ''
    if (p.pend === 'new') return '';
    if (!p.fstype) return 'It has no file system, so there\u2019s nothing to resize. Delete it and make a new one instead.';
    return ['ext4', 'ext3', 'ext2', 'ntfs'].indexOf(p.fstype) < 0 ? 'Its size can\u2019t be changed here: that works for ext4 and NTFS, and this one is ' + fsName(p) + '.' : '';
  }
  function ptLimit(p) {                              // where the space after it ends
    var v = PT.v, next = v.parts.filter(function (x) { return x.start > p.start && !(p.ext); }).map(function (x) { return x.start - (p.partn > 4 && v.pttype === 'msdos' && x.partn > 4 ? MIB : 0); });
    var end = v.pttype === 'gpt' ? v.size - 34 * (v.logsec || 512) : v.size, x = extOf(v);
    if (x && x.extEnd && p.start > x.start && p.start <= x.extEnd) end = Math.min(end, x.extEnd + 1);
    return Math.floor(Math.min.apply(null, next.concat(end)) / MIB) * MIB;
  }
  function ptRange() {
    var k = PT.k, p = ptPart(); if (!p || !k || p.ext || p.inUse || pmLocked(k) || ptNoSize(k, p)) return null;
    if (p.pend === 'new' && (!p.fstype || ['ext4', 'ntfs'].indexOf(p.fstype) < 0)) return null;
    var q = pmOps(k), last = q[q.length - 1], was = last && last.op === 'resize' && last.partn === p.partn ? last.from : p.size;
    var hi = Math.max(p.size, was, ptLimit(p) - p.start), lo = Math.min(was, p.size, Math.max(8, Math.ceil(p.usedNow * 1.1 / MIB) + (p.usedNow ? 16 : 0)) * MIB);
    return { lo: lo, hi: hi, most: true, step: (hi - lo > 6144 * MIB ? 128 : hi - lo > 1024 * MIB ? 16 : 1) * MIB, was: was, size: p.size, name: partName(p) };
  }
  // A size from the bar, the slider or the number: it joins the list as one change, and the same partition's last one is changed instead of added to
  function ptSet(b) {
    var k = PT.k, p = ptPart(), q = pmOps(k), last = q[q.length - 1]; if (!p || b === p.size) return;
    if (last && last.op === 'resize' && last.partn === p.partn) {
      if (b === last.from) { q.pop(); if (!q.length) delete DV.qs[k.name]; } else { last.size = b; last.desc = ptSizeText(p, last.from, b); }
    } else { if (!DV.qs[k.name]) DV.qs[k.name] = []; DV.qs[k.name].fp = k.fp; DV.qs[k.name].push({ op: 'resize', partn: p.partn, size: b, from: p.size, desc: ptSizeText(p, p.size, b) }); }
    ptViewPaint(k, pmSim(k)); if (PT.show) PT.show(); barPaint();
  }
  function ptSizeText(p, a, b) { return ['Size of ' + (partName(p) === p.name ? p.path : partName(p) + ' (' + p.path + ')'), fmt(a) + ' \u2192 ' + fmt(b)]; }
  var ptC = { items: function () { return ptItems(); }, sel: function () { return DV.sel && DV.sel.key; }, range: ptRange, none: 'Nothing on it yet',
    pick: function (key) { DV.sel = { disk: PT.k.name, key: key }; ptRender(); }, start: function () { /* (the list itself remembers) */ }, set: ptSet, done: function () { ptRender(); peClear($('ptBar')); } };
  var ptBar = peBar($('ptBar'), ptC);
  // the free space on the Pi's own system partition (rootfs), big and on its own
  function ptRoomPaint(v) {
    var box = $('ptRoom'), root = v.parts.filter(function (p) { return isRootfs(p) && p.usedNow !== null; })[0];
    box.textContent = ''; box.hidden = !root;
    if (!root) return;
    var u = root.usedNow, f = root.size - u;
    box.appendChild(el('div', { cls: 'pr-head' }, [el('span', { cls: 'pr-l', text: 'Free space on ' + partName(root) }), el('span', { cls: 'pm-tag', text: root.mounts.indexOf('/') >= 0 ? 'The system this Pi runs' : 'A Pi\u2019s system' })]));
    box.appendChild(el('div', { cls: 'pr-n' }, [el('b', { text: fmt(f) }), ' free of ' + fmt(root.size)]));
    box.appendChild(roomBar({ used: u, total: root.size }, FS_COLOR[root.fstype] || '#6b7385', 'pr-bar'));
    box.appendChild(el('div', { cls: 'pr-sub', text: fmt(u) + ' used (' + Math.round(100 * u / Math.max(1, root.size)) + '%)' + (root.mounts.length || root.pend ? '' : ', read from the partition without mounting it') }));
  }
  // the partitions and unallocated space under the bar, one row each and readable on a phone; a row picks it like the bar does
  function ptListPaint(k, v) {
    var tb = $('ptList'), body = el('tbody'), items = ptItems();
    v.parts.forEach(function (p) { if (p.ext) items.push({ key: 'p' + p.partn, start: p.start, p: p, color: '#6b7385' }); });      // (the box for partitions 5 and up is only in the list)
    items.sort(function (a, b) { return a.start - b.start; });
    items.forEach(function (it) {
      var tr, p = it.p;
      if (p) {
        var c = partCells(p, k.name), tag = p.pend === 'new' ? 'New' : p.pend ? 'Changed' : p.inUse ? 'In use' : '', was = k.parts.filter(function (x) { return x.partn === p.partn && x.start === p.start; })[0];
        if (!p.ext) c[2] = peUse(it, pmOdd(p));
        if (p.pend && was && was.size !== p.size && p.pend !== 'new') c[1].lastChild.textContent += ' (was ' + fmt(was.size) + ')';
        tr = el('tr', {}, c);
        if (isRootfs(p)) tr.classList.add('rootfs');
        if (tag) tr.firstChild.querySelector('strong').after(el('span', { cls: 'pm-tag' + (p.pend ? ' pend' : ''), text: tag }));
      } else { tr = peNoneRow(it, 'in no partition'); tr.appendChild(el('td')); }
      peRow(tr, p ? partName(p) + ' (' + p.path + ')' : 'Unallocated, ' + fmt(it.size), DV.sel && DV.sel.key === it.key, function () { DV.sel = { disk: k.name, key: it.key }; ptRender(); });
      body.appendChild(tr);
    });
    tb.textContent = ''; tb.appendChild(body);
  }
  pickSelect($('ptDisk'), { cls: 'pick field-pick' });
  $('ptDisk').addEventListener('change', function () { DV.sel = { disk: $('ptDisk').value }; ptRender(); });
  $('ptRefresh').addEventListener('click', function () { driveLoad().then(function () { driveRender(); }); });
  function ptSelPaint(k, v) {
    var box = $('ptSel'); box.textContent = ''; PT.show = null; PT.fp = k.fp;
    var key = DV.sel.key, p = null, f = null, locked = pmLocked(k), q = pmOps(k).length > 0;
    if (key && key[0] === 'p') p = v.parts.filter(function (x) { return 'p' + x.partn === key; })[0];
    if (key && key[0] === 'f') f = v.free.filter(function (x) { return 'f' + x.start === key; })[0];
    var btns = el('div', { cls: 'pm-btns' });
    var b = function (label, fn, cls) { btns.appendChild(el('button', { type: 'button', cls: 'btn small ' + (cls || ''), text: label })).addEventListener('click', fn); };
    if (p) {
      box.appendChild(el('h4', { text: partName(p) + (p.pend === 'new' ? ' (new)' : p.pend ? ' (changed)' : '') }));
      box.appendChild(kvList([['Device', p.path, 'mono'], ['File system', fsName(p)], ['Size', ptRange() ? null : fmt(p.ext && p.extEnd ? p.extEnd + 1 - p.start : p.size)], ['Starts at', fmt(p.start)],
        ['Used', p.ext || ptRange() ? null : p.usedNow === null ? 'not known (' + pmOdd(p) + ')' : fmt(p.usedNow)],
        ['Free', p.ext || ptRange() || p.usedNow === null ? null : el('b', { cls: 'pfree', text: fmt(p.size - p.usedNow) })],
        ['Mounted at', p.ext ? null : p.mounts.join(', ') || 'not mounted', p.mounts.length ? 'mono' : ''], ['Label', p.label || '\u2013'],
        ['PARTUUID', !p.pend && p.partuuid ? idChip('PARTUUID', p.partuuid, k.name, true) : null],
        ['UUID', !p.pend && p.uuid ? idChip('UUID', p.uuid, k.name, true) : null]], 'pm-kv'));
      if (p.inUse) box.appendChild(el('p', { cls: 'pm-inuse', text: 'In use: the running system needs this partition (' + (p.mounts.join(', ') || 'swap') + '), so it can\u2019t be changed while the Pi runs from it.' }));
      else if (!locked) {
        if (ptRange()) PT.show = peSize(box, ptC, { about: true, room: function () { var x = ptPart(); return !x || x.usedNow === null ? 'Used space not known' : x.fresh ? 'Empty once it’s formatted' : fmt(x.usedNow) + ' used, ' + fmt(x.size - x.usedNow) + ' free'; }, note: function () {
          var r = ptRange(), x = ptPart(), t = []; if (!r || !x) return '';
          if (x.usedNow === null) t.push('How much is used on it isn\u2019t known (' + pmOdd(x) + '). If its files need more than the size you choose, it stops before changing it.');
          else if (x.size < r.was) t.push('The files are kept. Before it changes the size it checks that they fit.');
          if (x.size > r.was) t.push('It grows into the unallocated space after it.');
          else if (r.hi <= r.was) t.push('It can only get smaller: there\u2019s no unallocated space right after it.');
          return t.join(' ');
        } });
        else if (!p.ext && ptNoSize(k, p)) box.appendChild(el('p', { cls: 'pe-note', text: ptNoSize(k, p) }));
        if (!p.pend && !q) { if (p.mounts.length) b('Unmount', function () { stMount(k, p, false); }, 'ghost'); else if (p.fstype) b('Mount', function () { stMount(k, p, true); }, 'ghost'); }
        if (!p.ext) b('Format\u2026', function () { ptFormat(k, v, p); });
        if (p.pend !== 'new') b('Flags\u2026', function () { ptFlags(k, v, p); });
        b('Delete\u2026', function () { ptDelete(k, v, p); }, 'ghost danger-text');
      }
    } else if (f) {
      box.appendChild(el('h4', { text: 'Unallocated space' }));
      box.appendChild(kvList([['Size', fmt(f.size)], ['From', fmt(f.start)], ['To', fmt(f.end + 1)], ['Drive', k.path, 'mono']], 'pm-kv'));
      if (!locked) b('New partition\u2026', function () { ptCreate(k, v, f); }, 'primary');
    } else {
      box.appendChild(el('div', { cls: 'muted', text: v.pttype ? 'Pick a partition, or the unallocated space, in the bar or the list above.' : 'This drive has no partition table. Create one to start: GPT for most uses, MBR for older devices and some bootable sticks.' }));
      if (!v.pttype && !locked) b('New partition table\u2026', function () { ptTable(k, v); }, 'primary');
    }
    box.appendChild(btns);
  }
  // The bar is about one drive at a time: the one that's chosen, or if that has no changes, one that has
  function pmHere() { var k = diskByName($('ptDisk').value); return pmOps(k).length ? k : diskByName(Object.keys(DV.qs)[0]); }
  function pmUndo(all) {
    var k = pmHere(), q = k && DV.qs[k.name]; if (!q) return;
    if (!all) q.pop();
    if (all || !q.length) delete DV.qs[k.name];
    if (!DV.sel || DV.sel.disk !== k.name) DV.sel = { disk: k.name };                // (the same partition stays chosen)
    ptRender();
  }
  async function pmApply(k) {
    var ops = pmOps(k); if (!ops.length) return true;
    if (!k.protect && !(await needAdmin('Applying the changes'))) return false;
    var was = (DV.qs[k.name] || {}).fp;
    k = diskByName(k.name) || k;
    if (was && was !== k.fp) { delete DV.qs[k.name]; flash('error', 'The pending changes for ' + k.name + ' were dropped: the drive changed or went away.'); if (DV.view === 'parts') ptRender(); return false; }
    var erase = ops.some(function (o) { return /^(table|delete|format)$/.test(o.op); });
    var ol = el('ol', { cls: 'pm-qlist' }); ops.forEach(function (o) { ol.appendChild(changeLi(o.desc)); });
    var m = mounted(k).filter(function (x) { return !k.parts.some(function (p) { return p.inUse && p.mounts.indexOf(x) >= 0; }); });
    if (!(await dop({ title: 'Apply ' + ops.length + (ops.length === 1 ? ' change' : ' changes') + ' to ' + k.model + ' (' + k.name + ')?', fields: [ol], confirm: k.name, danger: true, ok: 'Apply changes',
      warn: (erase ? 'Are you sure? ' + W('Deleting or formatting a partition, or a new partition table, erases its files for good: there is no undo once it runs.') + ' ' : 'Are you sure? ') +
        'The changes run in this order. Resizing rewrites the file system, so back up anything important first. Don\u2019t unplug the drive or switch off the Pi until it\u2019s finished.' +
        (m.length ? ' Mounted partitions are unmounted first (' + m.join(', ') + ').' : '') }))) return false;
    if (k.protect) { flash('error', k.name + ' is locked: ' + k.protect + '.'); return false; }      // (never offered: protected drives are read-only)
    flash('ok', 'Applying ' + ops.length + (ops.length === 1 ? ' change' : ' changes') + ' to ' + k.name + '\u2026 this can take a while.');
    var id = Date.now().toString(16) + Math.floor(Math.random() * 0x100000000).toString(16);
    var d = await api('disk/apply', { dev: k.name, fp: k.fp, id: id, confirm: k.name, ops: ops.map(function (o) { var x = Object.assign({}, o); delete x.desc; delete x.fp; delete x.from; return x; }) });
    if (noAnswer(d)) {
      d = await driveWait(k.name, id); if (!d) return false;
      if (!d.status) d = { status: 0, error: 'The Pi\u2019s answer got lost, so it isn\u2019t known how far the changes on ' + k.name + ' got.' };
    }
    if (d.status === 200 || d.done) delete DV.qs[k.name];
    DV.sel = { disk: k.name };
    await driveLoad(); driveRender();
    if (d.status === 200) { flash('ok', 'Done: ' + d.done + (d.done === 1 ? ' change' : ' changes') + ' applied to ' + k.name + '.'); return true; }
    if (d.status !== 401) errorFlash({ error: d.error + (d.done ? (d.done === 1 ? ' The one before it was done' : ' The ' + d.done + ' before it were done') + '; the rest were not run, and the list was cleared.' : d.status >= 400 && d.status < 500 ? ' Nothing was changed; the list is kept.' : '') +
      (d.status >= 400 && d.status < 500 ? '' : ' The change that failed may be partly done, so look at the drive before you try again.') });
    return false;
  }
  UNSAVED.push({ name: 'partition', count: pmCount, items: function () { return pmOps(pmHere()).map(function (o) { return o.desc; }); }, where: function () { return ' to ' + pmHere().name; },
    here: { count: function () { return DV.data ? pmOps(pmHere()).length : 0; }, save: function () { return pmApply(pmHere()); }, discard: function () { pmUndo(true); } },
    extra: { text: 'Undo last', fn: function () { pmUndo(false); } }, save: function () { var k = diskByName(Object.keys(DV.qs)[0]); return k ? pmApply(k) : true; },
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
    pmQueue(k, { op: 'table', table: t.input.value, desc: ['Partition table of ' + k.name, (v.pttype === 'gpt' ? 'GPT' : v.pttype === 'msdos' ? 'MBR' : v.pttype || 'none') + ' \u2192 ' + (t.input.value === 'gpt' ? 'GPT' : 'MBR') + ' ' + W('(erases everything on ' + k.name + ')')] });
  }
  $('ptTable').addEventListener('click', function () { var k = diskByName($('ptDisk').value); if (k && !pmLocked(k)) ptTable(k); });
  async function ptCreate(k, v, f) {
    var inside = inExt(v, f);
    if (v.pttype === 'msdos' && !inside && v.parts.filter(function (p) { return p.partn <= 4; }).length >= 4) { flash('error', 'MBR drives can hold only 4 partitions. Use a GPT table for more.'); return; }
    var max = Math.floor(f.size / MIB), fs = fSelect('File system', fsOptions(true), (DV.data.tools || {}).ext4 ? 'ext4' : ''), lab = fText('Name (label)', '', 32), size = fSize('Size', 1, max, max);
    var note = el('p', { cls: 'dop-note' });
    var upd = function () { var m = (DV.data.labelMax || {})[fs.input.value] || 16; lab.input.maxLength = m; note.textContent = 'Labels can be up to ' + m + ' characters' + (fs.input.value === 'fat32' ? ', and FAT labels are stored in capitals.' : '.'); };
    fs.input.addEventListener('change', upd); upd();
    if (!(await dop({ title: 'New partition on ' + k.name, fields: [size, fs, lab, note], ok: 'Add to the list',
      warn: 'A new partition goes in the free space' + (fs.input.value ? ' and is formatted' : '') + ' when you apply the list. Other partitions are not changed.',
      check: function () { var x = size.value(); return x < 1 || x > max ? 'Choose a size between 1 and ' + max + ' MiB.' : ''; } }))) return;
    var end = size.value() === max ? f.end : f.start + size.value() * MIB - 1, n = pmNextN(v, inside ? 5 : 1);
    DV.sel = { disk: k.name, key: 'p' + n };
    pmQueue(k, { op: 'create', want: n, start: f.start, end: end, fs: fs.input.value, label: lab.input.value,
      desc: [pmPartPath(k, n), 'new \u2192 ' + fmt(end - f.start + 1) + ', ' + (fs.input.value ? fsName({ fstype: fs.input.value === 'fat32' ? 'vfat' : fs.input.value }) : 'unformatted') + (lab.input.value ? ', \u201c' + lab.input.value + '\u201d' : '')] });
  }
  async function ptFormat(k, v, p) {
    var fs = fSelect('File system', fsOptions(false), p.fstype === 'vfat' ? 'fat32' : (['ext4', 'exfat', 'ntfs'].indexOf(p.fstype) >= 0 ? p.fstype : 'ext4')), lab = fText('Name (label)', p.label || '', 32);
    if (!(await dop({ title: 'Format ' + partName(p) + ' (' + p.path + ')', fields: [fs, lab], ok: 'Add to the list',
      warn: W('When applied, this erases every file on ' + p.path + ' (' + fmt(p.size) + ', ' + fsName(p) + ').') }))) return;
    pmQueue(k, { op: 'format', partn: p.partn, fs: fs.input.value, label: lab.input.value,
      desc: ['Format ' + p.path, fsName(p) + ' \u2192 ' + fsName({ fstype: fs.input.value === 'fat32' ? 'vfat' : fs.input.value }) + (lab.input.value ? ', \u201c' + lab.input.value + '\u201d' : '') + ' ' + W('(erases its files)')] });
  }
  async function ptDelete(k, v, p) {
    if (p.ext && v.parts.some(function (x) { return x.partn > 4; })) { flash('error', p.path + ' is an extended partition, and the ones from ' + pmPartPath(k, 5) + ' up are inside it. Delete those first.'); return; }
    if (!(await dop({ title: 'Delete ' + partName(p) + ' (' + p.path + ')', ok: 'Add to the list',
      warn: W('When applied, the partition and every file on it (' + fmt(p.size) + ', ' + fsName(p) + ') are deleted.') }))) return;
    if (p.pend === 'new') {                // a partition that only exists in the list: take it (and its changes) out instead
      var made = DV.qs[k.name].map(function (o) { return o.op === 'create' && o.want === p.partn; }).lastIndexOf(true), fp = DV.qs[k.name].fp;
      DV.qs[k.name] = DV.qs[k.name].filter(function (o, i) { return i < made || (i > made && o.partn !== p.partn); });   // (what's before it was for another one with that number)
      DV.qs[k.name].fp = fp;
      if (!DV.qs[k.name].length) delete DV.qs[k.name];
      DV.sel = { disk: k.name }; ptRender(); return;
    }
    DV.sel = { disk: k.name };
    pmQueue(k, { op: 'delete', partn: p.partn, desc: [p.path, fmt(p.size) + ', ' + fsName(p) + ' \u2192 ' + W('deleted')] });
  }
  async function ptFlags(k, v, p) {
    if (!k.protect && !(await needAdmin('Reading the flags'))) return;      // (a system drive's flags can be read without it)
    var lay = await get('disk/layout?dev=' + encodeURIComponent(k.name) + '&fp=' + encodeURIComponent(k.fp));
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
    changed.forEach(function (n) { (DV.qs[k.name] = DV.qs[k.name] || []).push({ op: 'flag', partn: p.partn, flag: n, on: boxes[n].checked, desc: [n + ' flag on ' + p.path, boxes[n].checked ? 'off \u2192 on' : 'on \u2192 off'] }); });
    if (DV.qs[k.name]) DV.qs[k.name].fp = k.fp;
    ptRender();
  }
  // the file picker (SD Imager sets PICK for its own files and folders)
  var PICK = null;
  async function pickOpen(path) {
    var P = PICK; if (!P) return;
    $('pickTitle').textContent = P.title;
    var d = await get('list' + q(path));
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
  // ---------------------------------------------------------------- SD Imager: its four tabs under Drives. It's part of Pi-Manager and drives parted, resize2fs,
  // e2fsck and e2image itself, the tools GParted uses
  var SD = { op: 'backup', info: null, job: null, timer: null, picks: {} };
  var SD_TABS = ['backup', 'restore', 'edit', 'verify'];
  var SD_PAGES = {                                 // one page, four tabs
    backup: ['Back up a card', 'Copies a Pi card or USB drive (in a USB reader or port) to an image file. Only the space in use is copied, and the image is made as small as GParted would make it, plus the free space you choose. (A card that isn\u2019t ext4, or wasn\u2019t shut down cleanly, is copied in full.) With Verify on, it\u2019s then compared with the card. The backup only reads the drive and never changes it.'],
    restore: ['Restore a card', 'Writes an image (made here or anywhere else) to a card or USB drive. With the boxes ticked, it reads it back to check it and expands the Pi\u2019s main partition to fill the drive.'],
    edit: ['Edit an image', 'Changes the size of the partitions in an image, like in GParted: make it as small as its files allow, give the boot partition more room, or have the Pi grow its system to fill the card the first time it starts. The changes wait in a list until you apply them. They go into a new image, which is checked before it gets its name, and the original is only read. Choosing to change the image itself is quicker, but there\u2019s no going back.'],
    verify: ['Verify an image', 'Checks an image\u2019s filesystems and boot settings, and its checksum if it has one, and can compare it byte for byte with a card or USB drive. Nothing is written.'] };
  function sdSub(op) {
    SD.op = op;
    SD_TABS.forEach(function (x) { $('sd' + x[0].toUpperCase() + x.slice(1)).hidden = x !== op; });
    $('sdLead').textContent = SD_PAGES[op][1];
    SD_TABS.forEach(function (x) { $('sdTab' + x[0].toUpperCase() + x.slice(1)).classList.toggle('active', x === op); });
    sdCheck(); if (op === 'edit' && ED.lay) edPaint();
  }
  // The card at the top of the ISOImager page, like Ventoy's "Ventoy on this Pi": the version that's
  // ready, or that it isn't installed yet, and Install / Update when GitHub has one to install.
  function toolCard(p, name, i) {
    var card = $(p + 'Inst'), t = $(p + 'InstTitle'), btn = $(p + 'InstBtn'), busy = btn.dataset.busy === '1';
    card.hidden = false;
    card.classList.toggle('ready', !!i.installed && !i.remote);
    t.textContent = '';
    if (i.installed) {
      t.appendChild(el('b', { cls: 'ok', text: name + ' ' + i.installed + ' is ready.' }));
      t.appendChild(document.createTextNode(i.remote ? ' Version ' + i.latest + ' is available.' : i.latest ? ' It ' + (verOld(i.checked) ? 'was the newest ' + ago(i.checked) + '.' : 'is the newest.') : ''));
    } else t.appendChild(el('b', { text: name + ' isn\u2019t installed yet.' }));
    var note = $(p + 'InstNote');
    note.textContent = !i.latest && i.latestErr ? i.latestErr : '';
    note.hidden = !note.textContent;
    $(p + 'InstTxt').textContent = i.installed ? name + ' ' + i.installed + ' is in ' + i.path + ', from GitHub (' + i.repo + ').' +
      (i.remote ? ' Updating downloads ' + i.latest + ' and checks it against GitHub\u2019s checksums first.' : '')
      : i.latest ? 'Installing downloads ' + i.latest + ' from GitHub (' + i.repo + '), checks it against GitHub\u2019s checksums and puts it in ' + i.path + '.'
      : 'Installing downloads the newest version from GitHub (' + i.repo + '), checks it against GitHub\u2019s checksums and puts it in ' + i.path + '.';
    btn.hidden = !!i.installed && !i.remote && !busy;
    if (!busy) { btn.textContent = i.installed ? 'Update to ' + i.latest : 'Install ' + name; btn.disabled = false; }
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
    var d = await get('sdimg/info');
    if (d.status !== 200) return;
    SD.info = d; sdMissPaint(); sdCheck();
  }
  // Everything it uses is an ordinary package of the OS; setup adds them, and the dashboard's Versions card can too.
  function sdMissPaint() {
    var m = (SD.info && SD.info.missing) || [], comp = (SD.info && SD.info.comp) || [];
    $('sdMiss').hidden = !m.length;
    $('sdMissTxt').textContent = 'SD Imager needs ' + m.join(', ') + '. Install ' + (m.length === 1 ? 'it' : 'them') + ' from the Versions card on the dashboard.';
    document.querySelectorAll('input[name="sdbkcomp"]').forEach(function (r) {
      var off = r.value !== '' && comp.indexOf(r.value) < 0; r.disabled = off; r.parentNode.classList.toggle('off', off);
      r.parentNode.title = off ? 'The tool for this isn\u2019t installed on the Pi' : ''; if (off && r.checked) document.querySelector('input[name="sdbkcomp"][value=""]').checked = true;
    });
  }
  // the free space to leave: None, one of the sizes, or your own number of MB or GB. -> MB, or null when it isn't a number
  function sdExtra() {
    var v = sdVal('sdbkextra'); if (v !== 'custom') return +v;
    var t = $('sdBkExtraN').value.trim().replace(',', '.');
    if (!/^\d+(\.\d+)?$|^\.\d+$/.test(t)) return null;
    var mb = Math.round(+t * +sdVal('sdbkextrau')); return mb >= 0 && mb <= 1048576 ? mb : null;
  }
  function sdExtraText(mb) { return mb === 0 ? 'no free space' : fmt(mb * 1048576) + ' of free space'; }
  function sdExtraPaint() {
    var custom = sdVal('sdbkextra') === 'custom', x = sdExtra(), n = $('sdBkExtraNote');
    $('sdBkExtraBox').hidden = !custom;
    n.textContent = custom && x === null ? ($('sdBkExtraN').value.trim() ? 'Enter a number from 0 to 1 TB.' : 'How much?')
      : x === 0 ? 'The image is as small as it can be. A Pi can\u2019t start properly on a completely full system, so grow it when you use it: Restore does that here, or tick the box below for other tools.' : '';
    n.hidden = !n.textContent;
    sdCheck();
  }
  document.querySelectorAll('input[name="sdbkextra"],input[name="sdbkextrau"]').forEach(function (r) {
    r.addEventListener('change', function () { sdExtraPaint(); if (r.value === 'custom') $('sdBkExtraN').focus(); });
  });
  $('sdBkExtraN').addEventListener('input', sdExtraPaint);
  sdExtraPaint();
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
    var inst = !!(SD.info && !SD.info.missing.length), run = !!(SD.job && SD.job.state === 'running');
    var img = /\.img(\.(gz|xz|zst))?$/i;
    $('sdBkGo').disabled = !inst || run || !sdDisk('sdbkdisk') || !/\.img$/i.test($('sdBkName').value.trim()) || sdExtra() === null;
    $('sdRsGo').disabled = !inst || run || !sdDisk('sdrsdisk') || !img.test($('sdRsImg').value.trim());
    $('sdVfGo').disabled = !inst || run || !img.test($('sdVfImg').value.trim());
  }
  ['sdBkName', 'sdBkDir', 'sdRsImg', 'sdVfImg'].forEach(function (id) { $(id).addEventListener('input', sdCheck); });
  function sdPick(input, title, re, folder) {
    PICK = { title: title, re: re, folder: folder, cb: function (rel) { $(input).value = show(rel); sdCheck(); if (input === 'sdEdImg') edLoad(); } };
    var v = sdRel($(input).value);
    pickOpen(folder ? v : parent(v) || (S.home || ''));
  }
  $('sdBkRefresh').addEventListener('click', function () { driveLoad().then(function () { driveRender(); }); });
  $('sdBkBrowse').addEventListener('click', function () { sdPick('sdBkDir', 'Choose a folder for the backup', null, true); });
  $('sdRsBrowse').addEventListener('click', function () { sdPick('sdRsImg', 'Choose the image to restore', /\.img(\.(gz|xz|zst))?$/i); });
  $('sdEdBrowse').addEventListener('click', async function () { if (edBusy() || (edWaits().length && !(await leaveOk('')))) return; sdPick('sdEdImg', 'Choose the image to edit', /\.img$/i); });
  $('sdVfBrowse').addEventListener('click', function () { sdPick('sdVfImg', 'Choose the image to check', /\.img(\.(gz|xz|zst))?$/i); });
  async function sdStart(body) {
    var d = await api('sdimg/start', body);
    if (d.status !== 200) { if (d.status !== 401) errorFlash(d); if (d.refresh) { await driveLoad(); driveRender(); } return false; }
    SD.job = d; sdJobPaint(); sdPoll(); return true;
  }
  $('sdBkGo').addEventListener('click', async function () {
    var k = sdDisk('sdbkdisk'); if (!k) return;
    if (!(await needAdmin('SD Imager'))) return;
    k = diskByName(k.name); if (!k || k.protect) { flash('error', 'That drive can\u2019t be backed up here.'); sdRender(); return; }
    var name = $('sdBkName').value.trim(), dir = sdRel($('sdBkDir').value);
    if (!(await ask({ title: 'Back up ' + k.model + ' (' + k.name + ')?', input: false, ok: 'Back up',
      text: 'Saves ' + k.name + ' (' + fmt(k.size) + ') as ' + show(join(dir, name)) + ', with ' + sdExtraText(sdExtra()) + ' in it. The card is only read, never written, and its partitions are unmounted first. This can take a while on a slow card reader.' }))) return;
    sdStart({ op: 'backup', dev: k.name, fp: k.fp, p: dir, name: name, extra: sdExtra(), compress: sdVal('sdbkcomp') || '',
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
  $('sdVfGo').addEventListener('click', async function () {
    if (!(await needAdmin('SD Imager'))) return;
    var k = sdDisk('sdvfdisk'), b = { op: 'verify', img: sdRel($('sdVfImg').value) };
    if (k) { b.dev = k.name; b.fp = k.fp; }
    sdStart(b);
  });
  var SD_OP = { backup: 'Back up', restore: 'Restore', shrink: 'Shrink', expand: 'Add auto-expand to', edit: 'Edit', verify: 'Verify' };
  function sdJobPaint() {
    var j = SD.job; $('sdJob').hidden = !j; if (!j) return;
    var run = j.state === 'running', what = SD_OP[j.op] + ' ' + (j.op === 'backup' ? j.dev : (j.src || '').split('/').pop());
    $('sdPhase').textContent = run ? what + ': ' + (j.phase || 'Working\u2026') : j.state === 'done' ? 'Done: ' + sdDoneText(j) : j.state === 'cancelled' ? 'Stopped' : 'Failed';
    var secs = Math.round(((j.ended || Date.now() / 1000) - j.started));
    $('sdTime').textContent = ' ' + (secs >= 60 ? Math.floor(secs / 60) + ' min ' : '') + (secs % 60) + ' s';
    var st = [];
    if (run) st.push(sdProgress(j));
    if (j.error) st.push(j.error);
    (j.warnings || []).forEach(function (w) { st.push('Warning: ' + w); });
    $('sdStats').textContent = st.join('\n');
    $('sdLog').textContent = j.log || '';
    $('sdBar').hidden = !run; $('sdBarN').style.width = (typeof j.pct === 'number' ? j.pct : 0) + '%';
    var res = $('sdResult'), r = j.state === 'done' && j.result; res.textContent = ''; res.hidden = !r;
    if (r && r.parts) {                         // the numbers GParted shows, to compare
      res.appendChild(kvList([['Image size', fmt(r.size) + ' (' + (r.size / 512).toLocaleString() + ' sectors)'], typeof r.min === 'number' ? ['Smallest it could be', fmt(r.size - r.extra * 1048576)] : null,
        typeof r.extra === 'number' ? ['Free space added', r.extra ? fmt(r.extra * 1048576) : 'none'] : null].concat(r.parts.map(function (p) {
        return ['Partition ' + p.n, 'sectors ' + p.start.toLocaleString() + ' to ' + p.end.toLocaleString() + ' \u00b7 ' + fmt(p.size)];
      }))));
    }
    $('sdCancel').hidden = !run || (j.nostop && (j.op === 'shrink' || j.op === 'expand'));
    sdCheck(); edJobDone(j);
    actImage(j);
  }
  function sdProgress(j) {                       // "42% · 3.1 GB of 7.4 GB · 88 MB/s · about 1 min left"
    if (typeof j.pct !== 'number') return 'Working\u2026';
    var t = [j.pct + '% of this step'];
    if (j.total > 1048576) t.push(fmt(j.done) + ' of ' + fmt(j.total));
    if (j.speed > 0) { t.push(fmt(j.speed) + '/s'); var left = (j.total - j.done) / j.speed; if (left > 5) t.push('about ' + (left >= 90 ? Math.round(left / 60) + ' min' : Math.round(left) + ' s') + ' left'); }
    return t.join(' \u00b7 ');
  }
  function sdDoneText(j) {
    if (j.op === 'edit') { var a = (j.src || '').split('/').pop(), b = (j.dest || '').split('/').pop(); return (a === b ? a + ' is replaced by the edited image' : b + ' is made from ' + a) + (j.size ? ' (' + fmt(j.size) + ')' : '') + '.'; }
    return j.op === 'backup' ? j.dev + ' is saved as ' + show((j.dest || '').replace(/^\//, '')) + (j.size ? ' (' + fmt(j.size) + ')' : '') + '.' : j.op === 'restore' ? (j.src || '').split('/').pop() + ' is on ' + j.dest + '.'
      : j.op === 'shrink' ? (j.src || '').split('/').pop() + ' is shrunk' + (j.size ? ' to ' + fmt(j.size) : '') + '.' : j.op === 'expand' ? (j.src || '').split('/').pop() + ' grows to fill the card the first time a Pi starts from it.' : (j.src || '').split('/').pop() + ' checks out' + (j.dev2 ? ' and matches ' + j.dev2 : '') + '.';
  }
  // the Pi doesn't know the job any more: its helper restarted, and jobs live in its memory
  function jobLost(j) {
    return Object.assign({}, j, { status: 200, state: 'error', ended: Date.now() / 1000,
      error: 'The Pi lost track of this job, most likely because Pi-Manager or the Pi restarted. Check what it was working on before you use it.' });
  }
  function sdPoll() {
    clearTimeout(SD.timer);
    if (!SD.job || SD.job.state !== 'running') return;
    SD.timer = setTimeout(async function () {
      var id = SD.job.id, d = await get('image/status?id=' + id);
      if (!SD.job || SD.job.id !== id) return;
      if (d.status === 404) d = jobLost(SD.job);
      if (d.status === 200) { SD.job = d; sdJobPaint(); if (d.state !== 'running') { await driveLoad(); driveRender(); } }
      sdPoll();
    }, document.hidden || DV.view !== 'sdimg' ? 4000 : 1000);
  }
  async function sdPollJobs() {
    var d = await get('image/status');
    if (d.status !== 200 || !d.jobs) return;
    var js = d.jobs.filter(function (j) { return j.kind === 'sdimg'; });
    var j = js.filter(function (x) { return x.state === 'running'; })[0] || js.sort(function (a, b) { return b.started - a.started; })[0];
    if (j && !j.dismissed && (!SD.job || SD.job.id === j.id || j.state === 'running')) { SD.job = j; sdJobPaint(); sdPoll(); }
  }
  $('sdCancel').addEventListener('click', function () { if (SD.job) sdCancelJob(SD.job.id); });
  async function sdCancelJob(id) {
    var j = SD.job && SD.job.id === id ? SD.job : null;
    if (!(await ask({ title: 'Stop SD Imager?', input: false, danger: true, ok: 'Stop',
      text: j && j.op === 'restore' ? W('The card will be left half-written and won\u2019t start until you restore it again or format it.') : j && j.op === 'shrink' ? 'If it has started moving data, it finishes that first, so the image stays usable.' : j && j.op === 'expand' ? 'The image stays usable.' : j && j.op === 'edit' ? 'The original image isn\u2019t touched, and the unfinished new one is deleted.' : j && j.op === 'verify' ? 'Nothing has been changed: it only reads.' : 'An unfinished image is deleted. A card that was only read isn\u2019t changed.' }))) return;
    await api('image/cancel', { id: id });
  }

  // ---------------------------------------------------------------- SD Imager > Edit image: the partitions in an image. The changes wait in the list until
  // Apply, and then go into a new image made from this one, which is only read; or, for what can be done safely, into the image itself.
  var ED = { lay: null, path: '', sizes: {}, auto: false, trim: false, undo: [], sel: 0, job: '', n: 0, show: null };
  var ED_TAIL = 16 * MIB;                          // less than this unused at the end isn't worth a word
  function edPlan(sizes) {                         // where everything goes: the same sums as img_plan() on the Pi, which has the last word
    var out = [], prev = null, was = null, end;
    ED.lay.parts.forEach(function (p) {
      var start = p.start, size = sizes[p.n] || p.size;
      if (prev !== null) { var d = prev - was; start += d < 0 ? -Math.floor(-d / MIB) * MIB : Math.ceil(Math.max(0, d - (p.start - was)) / MIB) * MIB; }
      out.push({ n: p.n, p: p, start: start, size: size, moved: start !== p.start }); prev = start + size; was = p.start + p.size;
    });
    end = prev; if (ED.lay.table === 'gpt') end = Math.ceil(end / MIB) * MIB + MIB;
    return { parts: out, end: end };
  }
  function edBusy() { return !!(ED.job && SD.job && SD.job.id === ED.job && SD.job.state === 'running'); }
  function edSized() { return ED.lay ? ED.lay.parts.filter(function (p) { return ED.sizes[p.n] && ED.sizes[p.n] !== p.size; }) : []; }
  function edAny() { return !!ED.lay && !edBusy() && (edSized().length > 0 || ED.auto || ED.trim); }
  function edTail() { return Math.max(0, ED.lay.size - edPlan({}).end); }        // unused at the end of the image as it is
  function edLast() { return ED.lay.parts[ED.lay.parts.length - 1]; }
  function edRoot() { return /^ext/.test(edLast().fs || '') && edLast().can === 'both' ? edLast() : null; }        // what shrinking and growing by itself are about
  function edBoot() { var i = ED.lay.parts.filter(function (p) { return p.fs === 'vfat' && p.can; })[0]; return i && i !== edLast() && !ED.lay.why ? i : null; }
  function edSelfOk() {                            // small enough a change to make in the image itself: nothing has to move
    var z = edSized(), last = edLast(), root = edRoot();
    return !!root && z.every(function (p) { return p === last && ED.sizes[p.n] < p.size; });
  }
  function edSave() { return sdVal('sdedsave') || 'new'; }
  function edEnd() {                               // how big the image comes out
    if (!edSized().length && !ED.trim && (!ED.auto || edSave() === 'self')) return ED.lay.size;
    return Math.min(edPlan(ED.sizes).end, edSized().length ? Infinity : ED.lay.size);
  }
  function edName(p) { return p.label || p.name || 'Partition ' + p.n; }
  function edBase() { return ED.path.split('/').pop(); }
  function edOdd(p) { return p.fs ? 'can\u2019t be read from ' + (p.fs === 'swap' ? 'swap space' : fsName({ fstype: p.fs })) + ' in an image' : 'no file system that can be read'; }
  function edItems() {                             // what the bar shows, from the start of the image to the end
    var pl = edPlan(ED.sizes), end = edEnd(), at = 0, a = [];
    pl.parts.forEach(function (x) {
      if (x.start - at >= ED_TAIL) a.push({ key: 'f' + at, start: at, size: x.start - at, kind: 'none' });
      a.push({ key: 'p' + x.n, start: x.start, size: x.size, kind: 'part', name: edName(x.p), text: fsName({ fstype: x.p.fs }), color: FS_COLOR[x.p.fs] || '#6b7385', used: x.p.used, free: x.p.used === null ? null : x.size - x.p.used });
      at = x.start + x.size;
    });
    if (end - at >= ED_TAIL) a.push({ key: 'f' + at, start: at, size: end - at, kind: 'none' });
    if (ED.lay.size - end >= ED_TAIL) a.push({ key: 'gone', start: end, size: ED.lay.size - end, kind: 'gone' });
    return a;
  }
  function edPart(key) { return ED.lay && ED.lay.parts.filter(function (p) { return 'p' + p.n === key; })[0]; }
  function edWhy(p) {                              // why its size can't be changed, or ''
    if (edBusy()) return 'It can be changed again when the job below is done.';
    if (ED.lay.why && p !== edRoot()) return 'Only the last partition can be changed in this image, because ' + ED.lay.why + '.';
    if (!p.can) return 'Its size can\u2019t be changed: ' + p.why + '.';
    return ED.lay.why && p.min >= p.size ? 'It\u2019s as small as its files allow, and in this image it can only be made smaller, because ' + ED.lay.why + '.' : '';
  }
  function edRange() {
    var p = edPart(ED.sel); if (!p || edWhy(p)) return null;
    var GB = 1024 * MIB, size = ED.sizes[p.n] || p.size, lo = p.can === 'both' ? Math.min(p.min, p.size) : p.size, top = ED.lay.why ? p.size : 2048 * GB - (edPlan(ED.sizes).end - size);
    var hi = ED.lay.why ? p.size : Math.min(top, Math.max(size, 2 * p.size, (p.fs === 'vfat' ? 2 : 16) * GB));
    hi = Math.floor(hi / MIB) * MIB; if (hi < p.size) hi = p.size;
    return { lo: lo, hi: hi, top: Math.max(hi, Math.floor(top / MIB) * MIB), most: !!ED.lay.why, step: (hi - lo > 6 * GB ? 128 : hi - lo > GB ? 32 : 16) * MIB, was: p.size, size: size, name: edName(p) };
  }
  function edSnap() { ED.undo.push({ sizes: Object.assign({}, ED.sizes), auto: ED.auto, trim: ED.trim }); }
  function edTidy() {                              // a step that changed nothing isn't one
    var u = ED.undo[ED.undo.length - 1]; if (u && JSON.stringify([u.sizes, u.auto, u.trim]) === JSON.stringify([ED.sizes, ED.auto, ED.trim])) ED.undo.pop();
  }
  function edSet(p, b) { if (b === p.size) delete ED.sizes[p.n]; else ED.sizes[p.n] = b; }
  var edC = { items: edItems, sel: function () { return ED.sel; }, range: edRange, none: '',
    pick: function (key) { if (key === ED.sel) return; ED.sel = key; edPaint(); },
    start: edSnap, set: function (b) { edSet(edPart(ED.sel), b); edPaint(true); }, done: function () { edTidy(); edPaint(); peClear($('sdEdBar')); } };
  var edBar = peBar($('sdEdBar'), edC);
  function edChange(fn) { if (edBusy()) return; edSnap(); fn(); edTidy(); edPaint(); }           // one of the quick choices
  function edNeed() {                              // room to make the new image: the same sums as img_need() on the Pi
    var pl = edPlan(ED.sizes), n = ED.lay.parts[0].start + 64 * MIB;
    if (!ED.lay.room.sparse) return Math.max.apply(null, [pl.end].concat(pl.parts.map(function (x) { return x.start + Math.max(x.size, x.p.size); }))) + 64 * MIB;
    pl.parts.forEach(function (x) { n += x.p.used !== null && /^ext/.test(x.p.fs || '') && !x.p.dirty ? x.p.used + Math.floor(Math.max(0, x.size - x.p.size) / 50) : x.p.size; });
    return n;
  }
  function edNoRoom() {                            // why it can't be made there, or ''
    if (edSave() === 'self') return '';
    var need = edNeed();
    if (ED.lay.why) return 'A new image can\u2019t be made from this one, because ' + ED.lay.why + '. The last partition can be made smaller in the image itself.';
    if (ED.lay.room.fat32 && need - 64 * MIB >= 4096 * MIB) return 'This drive is FAT32, which can\u2019t hold a file over 4 GB. Move the image to an ext4, NTFS or exFAT drive first.';
    return need > ED.lay.room.free ? 'There isn\u2019t enough room for a new image next to this one: it needs about ' + fmt(need) + ' and ' + fmt(ED.lay.room.free) + ' is free.' +
      (edSelfOk() ? ' You can change the image itself instead.' : ' Free some space, or move the image to a bigger drive.') : '';
  }
  function edPaint(live) {
    var L = ED.lay; $('sdEdMain').hidden = !L; if (!L) { barPaint(); return; }
    var pl = edPlan(ED.sizes), end = edEnd(), used = 0, free = 0, sum = 0, odd = [];
    pl.parts.forEach(function (x) {
      sum += x.size; if (x.p.used === null) odd.push({ name: edName(x.p), size: x.size, why: x.p.fs === 'swap' ? 'swap space' : fsName({ fstype: x.p.fs }) }); else { used += x.p.used; free += x.size - x.p.used; }
    });
    var s = $('sdEdSum'); s.textContent = '';
    s.appendChild(el('span', {}, [el('b', { text: fmt(end) }), edAny() ? ' image size after the changes' : ' image size'])); if (Math.abs(end - L.size) >= MIB) s.appendChild(el('span', { cls: 'was', text: 'was ' + fmt(L.size) }));
    s.appendChild(el('span', { cls: 'was', text: ptName(L.table) + ', ' + L.parts.length + (L.parts.length === 1 ? ' partition' : ' partitions') }));
    peTotals($('sdEdTot'), { used: used, free: free, none: Math.max(0, end - sum), odd: odd, where: 'image' });
    edBar.paint(); edList(pl, end);
    if (live && ED.show) ED.show(); else edSelPaint();
    edSavePaint(); edQuick();
    barPaint();
  }
  function edList(pl, end) {
    var tb = el('tbody'), t = $('sdEdList');
    edItems().forEach(function (it) {
      var x = pl.parts.filter(function (y) { return 'p' + y.n === it.key; })[0], tr;
      if (x) {
        var n = el('td', { cls: 'pnm' }, [seg(el('span', { cls: 'swatch' }), it.color), el('strong', { text: it.name })]), was = x.size !== x.p.size;
        if (was || x.moved) n.appendChild(el('span', { cls: 'pm-tag pend', text: was ? 'Changed' : 'Moves along' }));
        if (x.p.label || x.p.name) n.appendChild(el('div', { cls: 'muted', text: 'Partition ' + x.n }));
        tr = el('tr', {}, [n, el('td', { cls: 'pfs' }, [el('div', { text: it.text }), el('div', { cls: 'muted', text: fmt(x.size) + (was ? ' (was ' + fmt(x.p.size) + ')' : '') })]), peUse(it, edOdd(x.p))]);
      } else tr = peNoneRow(it, it.kind === 'gone' ? 'cut off the end' : 'in no partition');
      if (it.kind === 'part') peRow(tr, it.name + ', partition ' + x.n, it.key === ED.sel, function () { if (ED.sel !== it.key) { ED.sel = it.key; edPaint(); } });
      tb.appendChild(tr);
    });
    t.textContent = ''; t.appendChild(tb);
  }
  function edSelPaint() {
    var box = $('sdEdSel'), p = edPart(ED.sel); box.textContent = ''; ED.show = null; if (!p) { box.appendChild(el('div', { cls: 'muted', text: 'Pick a partition in the bar or the list above to change its size.' })); return; }
    box.appendChild(el('h4', { text: edName(p) + (p.label || p.name ? ' (partition ' + p.n + ')' : '') }));
    var why = edWhy(p);
    if (why) { box.appendChild(el('p', { cls: 'pe-note', text: why })); return; }
    ED.show = peSize(box, edC, { room: function () { var z = ED.sizes[p.n] || p.size; return p.used === null ? 'Used space not known' : fmt(p.used) + ' used, ' + fmt(z - p.used) + ' free'; }, note: function () {
      var z = ED.sizes[p.n] || p.size, i = ED.lay.parts.indexOf(p), t = [];
      if (p.can === 'grow') t.push('FAT32 can only be made bigger here.');
      if (z !== p.size && i < ED.lay.parts.length - 1) t.push('What comes after it moves along, with the same size and files.');
      if (p.can === 'both' && z <= p.min) t.push('That\u2019s the smallest size its files fit in.' + (p === edRoot() && !ED.auto && !ED.lay.grows ? ' A Pi can\u2019t start properly on a completely full system, so grow it when you use it: Restore does that here, or tick Grow to fill the card below.' : ''));
      if (p.dirty && z !== p.size) t.push('It wasn\u2019t shut down cleanly, so its file system is repaired first' + (edSave() === 'self' ? '.' : ', in the new image. Its files can\u2019t be compared with the original then.'));
      return t.join(' ');
    } });
  }
  function edQuick() {
    var root = edRoot(), boot = edBoot(), tail = edTail(), off = edBusy(), q;
    $('sdEdQs').hidden = !root; $('sdEdQb').hidden = !boot; $('sdEdQt').hidden = tail < ED_TAIL || !root && !!ED.lay.why;
    if (root) {
      $('sdEdQsN').textContent = 'Size of ' + edName(root) + ': what its files need, plus';
      q = $('sdEdShrink'); q.textContent = '';
      [['Nothing', 0], ['512 MB', 512], ['1 GB', 1024], ['2 GB', 2048], ['4 GB', 4096]].forEach(function (x) {
        var want = Math.min(root.min, root.size) + x[1] * MIB, is = (ED.sizes[root.n] || root.size) === want, b = el('button', { type: 'button', cls: is ? 'on' : '', text: x[0] });
        b.setAttribute('aria-pressed', String(is)); b.disabled = off || !!ED.lay.why && want > root.size;
        b.addEventListener('click', function () { edChange(function () { ED.sel = 'p' + root.n; edSet(root, want); }); }); q.appendChild(b);
      });
    }
    if (boot) {
      q = $('sdEdBoot'); q.textContent = ''; $('sdEdQbN').textContent = 'Size of ' + edName(boot);
      [256, 512, 1024].forEach(function (x) {
        var is = Math.abs((ED.sizes[boot.n] || boot.size) - x * MIB) < MIB, b = el('button', { type: 'button', cls: is ? 'on' : '', text: x < 1024 ? x + ' MB' : '1 GB' });
        b.setAttribute('aria-pressed', String(is)); b.disabled = off || !is && x * MIB < boot.size; if (b.disabled && !off) b.title = 'It\u2019s bigger than that already, and FAT32 can only be made bigger here';
        b.addEventListener('click', function () { edChange(function () { ED.sel = 'p' + boot.n; edSet(boot, Math.abs(boot.size - x * MIB) < MIB ? boot.size : x * MIB); }); }); q.appendChild(b);
      });
    }
    $('sdEdAuto').checked = ED.auto || !!ED.lay.grows; $('sdEdAuto').disabled = off || !root || !!ED.lay.grows;
    $('sdEdAutoN').textContent = !root ? 'Not for this image: its last partition has to be ext4.' : ED.lay.grows ? 'This image already does that.' : ''; $('sdEdAutoN').hidden = !$('sdEdAutoN').textContent;
    $('sdEdQtN').textContent = 'Unallocated space at the end: ' + fmt(tail);
    var z = edSized().length > 0 || (ED.auto && edSave() !== 'self');
    $('sdEdTrim').checked = ED.trim || z; $('sdEdTrim').disabled = off || z;
  }
  function edSavePaint() {
    var ok = edSelfOk() && !(ED.auto && !edRoot()), n = edBase(), off = edBusy();
    var self = document.querySelector('input[name="sdedsave"][value="self"]');
    self.disabled = off || !ok; if (!ok && self.checked) { document.querySelector('input[name="sdedsave"][value="new"]').checked = true; }
    document.querySelectorAll('input[name="sdedsave"]').forEach(function (r) { if (r !== self) r.disabled = off || !!ED.lay.why; });
    if (ED.lay.why && ok && !self.checked) self.checked = true;
    self.parentNode.classList.toggle('off', self.disabled);
    $('sdEdNewT').textContent = n + ' stays exactly as it is.'; $('sdEdRepT').textContent = 'Replace ' + n; $('sdEdSelfT').textContent = 'Change ' + n + ' itself';
    var m = edSave(), bad = edNoRoom(); $('sdEdNameBox').hidden = m !== 'new'; $('sdEdName').disabled = off;
    var r = $('sdEdRoom'); r.classList.toggle('bad', !!bad);
    r.textContent = bad || (m === 'self' ? 'It needs no extra room. There\u2019s no second copy while it works, so keep one if it\u2019s the only one.' :
      'It needs about ' + fmt(edNeed()) + ' free while it works, and this drive has ' + fmt(ED.lay.room.free) + ' free.' + (m === 'rep' ? ' The new image is made next to the old one first.' : ''));
  }
  function edWaits() {                             // what waits in the list
    if (!edAny()) return [];
    var a = edSized().map(function (p) { return ['Size of ' + edName(p) + ' (partition ' + p.n + ')', fmt(p.size) + ' \u2192 ' + fmt(ED.sizes[p.n])]; }), tail = edTail();
    if (tail >= ED_TAIL && edEnd() < ED.lay.size && (ED.trim || edSized().length || ED.auto && edSave() !== 'self')) a.push(['Unallocated space at the end', fmt(tail) + ' \u2192 cut off']);
    if (ED.auto) a.push(['Grow to fill the card on first boot', 'off \u2192 on']);
    return a;
  }
  function edDrop() { ED.sizes = {}; ED.auto = ED.trim = false; ED.undo = []; if (ED.lay) edPaint(); }
  async function edApply() {
    if (!edAny()) return true;
    var n = edBase(), m = edSave(), name = $('sdEdName').value.trim(), bad = edNoRoom(), b;
    if (SD.job && SD.job.state === 'running') { flash('error', 'SD Imager is busy. Wait until its job is done, or stop it.'); return false; }
    if (!bad && m === 'new' && (!/\.img$/i.test(name) || /[\/\\]/.test(name) || /^\.img$/i.test(name))) bad = 'Give the new image a name that ends in .img.';
    if (!bad && m === 'new' && name === n) bad = 'That\u2019s the image\u2019s own name. Choose another one, or Replace.';
    if (bad) { flash('error', bad); $('sdEdSaveCard').scrollIntoView({ block: 'center' }); return false; }
    if (!(await needAdmin('SD Imager'))) return false;
    var ol = el('ol', { cls: 'pm-qlist' }), end = edEnd(); edWaits().forEach(function (x) { ol.appendChild(changeLi(x)); });
    if (!(await dop({ title: m === 'new' ? 'Make ' + name + '?' : m === 'rep' ? 'Replace ' + n + '?' : 'Change ' + n + ' itself?', ok: 'Apply changes', danger: m !== 'new', fields: [ol, el('p', { cls: 'dop-note', text: Math.abs(end - ED.lay.size) < MIB ? 'The image stays ' + fmt(end) + '.' : 'Image size: ' + fmt(ED.lay.size) + ' \u2192 ' + fmt(end) + '.' })],
      warn: m === 'new' ? n + ' is only read. The new image is checked before it gets its name.' : m === 'rep' ? 'The new image is made and checked next to ' + n + ' first, and takes its place at the very end. ' + W('After that the old one is gone.')
        : W('The image is changed in place, so there\u2019s no going back.') + ' Keep a copy first if it\u2019s the only one.' }))) return false;
    if (!edAny()) return false;
    var z = {}; edSized().forEach(function (p) { z[p.n] = ED.sizes[p.n]; });
    if (m === 'self') {
      var last = edLast(); b = z[last.n] || ED.trim ? { op: 'shrink', img: ED.path, fp: ED.lay.fp, extra: 0, size: z[last.n] || last.size, autoexpand: ED.auto } : { op: 'expand', img: ED.path, fp: ED.lay.fp };
    } else {
      if (ED.trim && !Object.keys(z).length && !ED.auto) z[edLast().n] = edLast().size;
      b = { op: 'edit', img: ED.path, fp: ED.lay.fp, sizes: z, autoexpand: ED.auto, replace: m === 'rep', name: name };
    }
    if (!(await sdStart(b))) return false;
    ED.job = SD.job.id; edPaint(); $('sdJob').scrollIntoView({ block: 'center' });
    return true;
  }
  function edJobDone(j) {                          // the changes are in: show how the image is now. Not: they're still in the list
    if (j.id !== ED.job || j.state === 'running') return;
    ED.job = '';
    if (j.state === 'done') { ED.sizes = {}; ED.auto = ED.trim = false; ED.undo = []; edLoad(false); } else edLoad(true);
  }
  async function edLoad(keep) {                    // keep: the same image again; its changes stay if it's still what it was
    var path = keep === undefined ? sdRel($('sdEdImg').value) : ED.path, msg = $('sdEdMsg'), my = ++ED.n, was = ED.lay;
    if (!/\.img$/i.test(path)) {
      ED.lay = null; msg.textContent = path ? (/\.img\.(gz|xz|zst)$/i.test(path) ? 'It\u2019s compressed. Unpack it in Files first, then choose the .img.' : 'Choose a file that ends in .img.') : ''; msg.className = 'pe-note' + (path ? ' bad' : ''); msg.hidden = !path; edPaint(); return;
    }
    msg.hidden = false; msg.className = 'pe-note'; msg.textContent = 'Reading the partitions\u2026';
    if (path !== ED.path) { ED.lay = null; ED.sizes = {}; ED.auto = ED.trim = false; ED.undo = []; edPaint(); }
    var d = await get('sdimg/layout' + q(path), { timeout: 120000 });
    if (my !== ED.n) return;
    if (d.status !== 200) { ED.lay = null; ED.path = ''; ED.sizes = {}; ED.auto = ED.trim = false; ED.undo = []; msg.className = 'pe-note bad'; msg.textContent = d.status === 401 ? 'Sign in again to see it.' : d.error || 'It couldn\u2019t be read.'; edPaint(); return; }
    msg.hidden = true;
    var same = keep && was && was.fp === d.fp, fresh = path !== ED.path;
    ED.lay = d; ED.path = path;
    if (!same) { if (keep && (Object.keys(ED.sizes).length || ED.auto || ED.trim)) flash('error', 'The image changed, so the changes that were waiting were dropped.'); ED.sizes = {}; ED.auto = ED.trim = false; ED.undo = []; }
    if (fresh) { $('sdEdName').value = edBase().replace(/(-edited(-\d+)?)?\.img$/i, '') + '-edited.img'; document.querySelector('input[name="sdedsave"][value="new"]').checked = true; }
    if (fresh || !edPart(ED.sel)) ED.sel = 'p' + (edRoot() || edLast()).n;
    edPaint();
  }
  $('sdEdImg').addEventListener('change', function () { edLoad(); });
  $('sdEdImg').addEventListener('keydown', function (ev) { if (ev.key === 'Enter') { ev.preventDefault(); this.blur(); } });
  $('sdEdAuto').addEventListener('change', function () { var on = this.checked; edChange(function () { ED.auto = on; }); });
  $('sdEdTrim').addEventListener('change', function () { var on = this.checked; edChange(function () { ED.trim = on; }); });
  document.querySelectorAll('input[name="sdedsave"]').forEach(function (r) { r.addEventListener('change', function () { edPaint(); }); });
  UNSAVED.push({ name: 'image', count: function () { return edWaits().length; }, items: edWaits, where: function () { return ' to ' + edBase(); }, save: edApply, discard: edDrop,
    extra: { text: 'Undo last', fn: function () { var u = ED.undo.pop(); if (!u) { edDrop(); return; } ED.sizes = u.sizes; ED.auto = u.auto; ED.trim = u.trim; edPaint(); } }, keeps: function (h) { return h === '#sdimg/edit'; } });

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
    var d = await get('isoimager/info');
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
      var id = ISO.job.id, d = await get('image/status?id=' + id);
      if (!ISO.job || ISO.job.id !== id) return;
      if (d.status === 404) d = jobLost(ISO.job);
      if (d.status === 200) { ISO.job = d; isoJobPaint(); if (d.state !== 'running') { await driveLoad(); driveRender(); } }
      isoPoll();
    }, document.hidden || DV.view !== 'isoimager' ? 4000 : 1000);
  }
  async function isoPollJobs() {
    var d = await get('image/status');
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
    var d = await get('list' + q(path) + '&hidden=1');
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
    var d = await get('image/status');
    if (d.status !== 200 || !d.jobs) return;
    var js = d.jobs.filter(function (j) { return j.kind === 'ventoy'; });
    var vrun = js.filter(function (j) { return j.state === 'running'; })[0] || js.sort(function (a, b) { return b.started - a.started; })[0];
    if (vrun && !vrun.dismissed && (!VT.job || VT.job.id === vrun.id || vrun.state === 'running')) { VT.job = vrun; vtJobPaint(); vtPoll(); }
  }
  async function vtLoad() {
    var d = await get('ventoy/info');
    if (d.status !== 200) {
      if (noReply(d) && VT.info && VT.info.download && VT.info.download.state === 'running') { clearTimeout(VT.dlTimer); VT.dlTimer = setTimeout(vtLoad, 3000); return; }
      if (d.status !== 401) $('vtState').textContent = d.error || 'Couldn\u2019t check for Ventoy.';
      return;
    }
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
      get('ventoy/disk?dev=' + encodeURIComponent(k.name)).then(function (d) {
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
      var id = VT.job.id, d = await get('image/status?id=' + id);
      if (!VT.job || VT.job.id !== id) return;
      if (d.status === 404) d = jobLost(VT.job);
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
      $('termEmpty').textContent = d.off && S.mayTerm ? 'The terminal is turned off on this Pi (set "terminal": true in config.json and restart the service).' : (d.error || 'The terminal isn\u2019t available.');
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
      'Closes after 30 minutes with nothing typed or printed, 10 minutes after you leave this page if nothing is printed by then, and when you sign out.';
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
      var n = Math.min(t.q.length, 30000);          // the Pi takes at most 64 KB at a time
      if (n < t.q.length && /[\ud800-\udbff]/.test(t.q.charAt(n - 1))) n--;            // (not through the middle of an emoji)
      var data = t.q.slice(0, n); t.q = t.q.slice(n);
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
    if (t.alive && !(await ask({ title: 'Close ' + (t.root ? 'root ' : '') + 'terminal ' + t.n + '?', danger: true, input: false, ok: 'Close',
      text: W('Anything still running in it is stopped') + ', except programs in tmux or screen, or started with nohup.' }))) return;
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
    api('procs').then(function (d) { if (d.status === 200) { S.pr.data = d; paintProcs(); } else if (d.status !== 401) errorFlash(d); }, function () { /* the next tick asks again */ });
  }
  var svcN = 0;
  function svcTick(force) {                                   // services change rarely: every other tick (6 s)
    if (!force && svcN++ % 2) return;
    api('services').then(function (d) {
      if (d.status === 200) { S.pr.svc = d; paintSvcs(); }
      else if (d.status !== 401) { $('procSum').textContent = d.error || 'Services are not available.'; $('svcRows').textContent = ''; }
    }, function () { /* the next tick asks again */ });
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
    var d = await get('services/status?u=' + encodeURIComponent(unit));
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
      stop: ['Stop ' + name + '?', 'Stop', W('It stays stopped until you or something else on the Pi starts it again') + ' (or until the Pi reboots, if it starts at boot).'],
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
    api('sysinfo?io=' + IO.at).then(function (d) { if (d.status === 200) paintDash(d); }, function () {});   // (the Pi may be restarting)
    if (Date.now() - NT.dashAt > 15000) { NT.dashAt = Date.now(); netLoad(); }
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
  // Who can reach the open ports, with the firewall taken into account (the same answers as on Network > Open Ports)
  function netPortsRow(d, row) {
    var n = { net: 0, any: 0, some: 0, out: 0, rules: 0, lan: 0, only: 0, here: 0 }, fw = d.fw || {}, bits = [], fwd = netForwards().length;
    var G = { internet: 'net', any: 'any', 'fw-ips': 'some', 'fw-out': 'out', 'fw-rules': 'rules', lan: 'lan', 'lan-fw': 'only', local: 'here', 'fw-local': 'here' };
    var six = d.listen.some(function (r) { return r.six; }), outs = d.listen.some(function (r) { return r.out; });
    d.listen.forEach(function (r) { n[G[r.reach] || 'any']++; });
    if (n.any) bits.push(n.any + ' from any network the Pi is on');
    if (n.lan) bits.push(n.lan + ' from your network');               // (no firewall says so: a port opened on the router isn't seen here)
    if (n.only) bits.push(n.only + ' from private networks');
    if (n.some) bits.push(n.some + ' from certain addresses only');
    if (n.out) bits.push(n.out + ' from private networks and certain addresses');
    if (fwd) bits.push('your router forwards ' + fwd + ' to this Pi');
    if (n.rules) bits.push(n.rules + ' as the firewall\u2019s rules say');
    if (n.here) bits.push(n.here + ' on this Pi only');
    // Green only says what the firewall does (it goes by address), never that nothing can get in: tunnels and forwards made by
    // hand can't be seen from here. Not said when something is known to go round it.
    var shut = fw.active && fw.lanOnly && !fw.docker && !d.tunnels.length && d.listen.length && !n.any && !n.rules && !n.lan && !outs;
    row('Open ports', n.net ? ['critical', n.net + ' from the internet'] : n.any || fwd || six ? ['warning', 'Check'] : shut ? ['good', 'Private networks only'] : null,
      bits.map(function (b) { return b.length < 26 ? b.replace(/ /g, '\u00a0') : b; }).join(', ') || (n.net ? '' : 'none'));   // (a line breaks between two of them)
  }
  // Network: the same interfaces as Network > Connections > Interfaces, asked for every 15 s; the rates and totals in
  // them come with everything else on the dashboard, every 2 s. Above them the firewall, SSH and what's open.
  function netDash(live) {
    var d = NT.data, nl = $('netList'), kvl = $('netKv'); nl.textContent = ''; kvl.textContent = '';
    if (!d) { nl.appendChild(el('span', { cls: 'empty-note', text: NT.err || 'Reading the network\u2026' })); return; }
    function row(k, chip, txt) {
      kvl.appendChild(el('dt', { text: k }));
      kvl.appendChild(el('dd', {}, [chip ? el('span', { cls: 'chip ' + chip[0] }, [el('i'), chip[1]]) : null, txt ? el('span', { text: txt }) : null]));
    }
    var fw = d.fw;
    if (!fw) row('Firewall (ufw)', ['idle', 'Unknown'], d.helper ? '' : 'the admin helper is off');
    else if (!fw.ufw) row('Firewall (ufw)', ['idle', 'Not installed']);
    else if (fw.active) row('Firewall (ufw)', ['good', 'On'], fw.lanOnly && !fw.anywhere.length && !fw.outside.length ? 'only lets in private networks' : fw.lanOnly ? 'lets in private networks and what your rules allow' : 'incoming: ' + (fw.incoming || '?'));
    else row('Firewall (ufw)', ['warning', 'Off']);
    var ssh = d.listen.filter(function (r) { var o = r.owner || {}; return r.proto === 'tcp' && (o.name === 'sshd' || /^sshd?(@.*)?\.(service|socket)$/.test(o.unit || '')) && r.reach !== 'local'; });
    var ports = ssh.map(function (r) { return r.port; }).filter(function (p, i, a) { return a.indexOf(p) === i; });
    if (ports.length) row('SSH', ['good', 'On'], 'port ' + ports.join(', '));
    else if (d.full) row('SSH', ['idle', 'Off']);
    var gw = d.ifaces.map(function (i) { return i.gw; }).filter(function (g, i, a) { return g && a.indexOf(g) === i; });
    if (gw.length) row('Router', null, gw.join(', '));
    netPortsRow(d, row);
    row('Connections', null, d.conns.filter(function (x) { return x.where !== 'local'; }).length + ' now');
    var bad = d.alerts.filter(function (a) { return a.level === 'bad' || a.level === 'warn'; }).length;
    if (bad) row('To look at', ['warning', bad + (bad === 1 ? ' thing' : ' things')]);
    d.ifaces.forEach(function (i) {
      var o = (live || []).filter(function (x) { return x.name === i.name; })[0], j = {}, k;
      for (k in i) j[k] = i[k];
      if (o) { j.rx = o.rx; j.tx = o.tx; j.rxRate = o.rxRate; j.txRate = o.txRate; }
      if (netIfShown(j)) nl.appendChild(netIfBox(j));
    });
    if (!nl.firstChild) nl.appendChild(el('span', { cls: 'empty-note', text: 'No network interfaces with an address.' }));
  }

  // Storage Activity: what each drive reads and writes a second. The Pi itself measures it every 2 s and keeps the last
  // 3 minutes, so the graph has no gap for the time you were on another page or the phone was locked.
  var IO = { at: 0, h: {}, power: {}, powerAt: 0, used: {}, WIN: 180 };
  function ioName(x) {
    return x.kind === 'nvme' ? 'NVMe drive' : x.kind === 'sd' ? 'SD card' : x.usb ? 'USB drive' : x.kind === 'hdd' ? 'Hard disk' : x.name.indexOf('vd') === 0 ? 'Virtual drive' : 'SSD';
  }
  function ioDash(d) {
    var now = Date.now(), list = d.io || [], box = $('ioList'), at = IO.at;
    if (d.ioT < at) { IO.h = {}; at = IO.at = 0; }                    // the Pi was restarted: its clock starts again
    list.forEach(function (x) {
      var q = IO.h[x.name] = IO.h[x.name] || [];
      (x.hist || []).forEach(function (y) {                           // [the Pi's clock, read, write, busy]; an answer that came late adds nothing twice
        if (y[0] > at) { q.push({ t: now - (d.ioT - y[0]) * 1000, r: y[1], w: y[2], busy: !!y[3] }); IO.at = Math.max(IO.at, y[0]); }
      });
      while (q.length && now - q[0].t > IO.WIN * 1000) q.shift();
    });
    if (now - IO.powerAt > 60000 && list.some(function (x) { return x.kind === 'hdd'; })) {
      IO.powerAt = now;
      api('storage/power').then(function (r) { if (r.status === 200) IO.power = r.disks || {}; }, function () {});
    }
    var sig = list.map(function (x) { return x.name + x.model + x.size + x.kind; }).join('|') || '-';
    if (box.dataset.sig !== sig) {
      box.dataset.sig = sig; box.textContent = '';
      if (!list.length) box.appendChild(el('span', { cls: 'empty-note', text: 'No drives found.' }));
      list.forEach(function (x) {
        var p = {}, title = x.model || ioName(x);
        p.box = el('div', { cls: 'io' }, [
          el('div', { cls: 'top' }, [el('b', { text: title }), p.chip = el('span', { cls: 'chip idle' })]),
          el('div', { cls: 'meta', text: [x.model ? ioName(x) : null, x.name, fmt(x.size), x.system ? 'the system runs from it' : null].filter(Boolean).join(' \u00b7 ') }),
          el('div', { cls: 'io-now' }, [el('span', { cls: 'io-k r' }, [el('i'), 'Read ', p.r = el('b')]), el('span', { cls: 'io-k w' }, [el('i'), 'Write ', p.w = el('b')])]),
          p.plot = el('div', { cls: 'io-plot' }),
          el('div', { cls: 'io-x' }, [el('span', { text: '3 min ago' }), el('span', { text: 'now' })]),
          p.sum = el('div', { cls: 'meta' })]);
        p.name = title; IO.used[x.name] = p; box.appendChild(p.box);
      });
    }
    list.forEach(function (x) {
      var p = IO.used[x.name], q = IO.h[x.name], n = q[q.length - 1];
      if (n && now - n.t > 10000) n = null;
      var moving = n && (n.r > 0 || n.w > 0 || n.busy), sleep = !moving && (x.asleep || IO.power[x.name] === 'sleeping');
      if (moving && IO.power[x.name]) delete IO.power[x.name];        // it was woken: ask again before saying it sleeps
      var lastUse = null; q.forEach(function (y) { if (y.r > 0 || y.w > 0) lastUse = y.t; });
      var st = !n ? ['idle', 'Measuring\u2026'] : moving ? ['good', 'Active'] : sleep ? ['sleep', 'Sleeping'] : ['idle', 'Idle'];
      p.chip.className = 'chip ' + st[0]; p.chip.textContent = ''; p.chip.appendChild(el('i')); p.chip.appendChild(document.createTextNode(st[1]));
      p.r.textContent = n ? rate(Math.round(n.r)) : '\u2026'; p.w.textContent = n ? rate(Math.round(n.w)) : '\u2026';
      ioPlot(p, q, now);
      p.sum.textContent = 'Since the Pi started: read ' + fmt(x.read) + ', written ' + fmt(x.write) +
        (!moving && lastUse ? '. Last used ' + (now - lastUse < 60000 ? Math.round((now - lastUse) / 1000) + ' s' : Math.round((now - lastUse) / 60000) + ' min') + ' ago.' : '');
    });
  }
  function ioTop(v) {                                 // a round number just above the busiest moment: 1, 2 or 5 of a unit
    var u = 1024 * 100; if (v <= u) return u;
    u = 1024; while (v > u * 1000) u *= 1024;
    var m = Math.pow(10, Math.floor(Math.log(v / u) / Math.LN10)), k = v / u / m;
    return Math.max(1, (k <= 1 ? 1 : k <= 2 ? 2 : k <= 5 ? 5 : 10) * m) * u;
  }
  function ioPlot(p, q, now) {
    var W = 600, H = 64, box = p.plot, most = 0;
    q.forEach(function (y) { most = Math.max(most, y.r, y.w); });
    var top = ioTop(most), X = function (t) { return Math.max(0, W - (now - t) / 1000 / IO.WIN * W); }, Y = function (v) { return H - 1 - v / top * (H - 3); };
    var s = svg('svg', { viewBox: '0 0 ' + W + ' ' + H, preserveAspectRatio: 'none', role: 'img',
      'aria-label': p.name + ', last 3 minutes: busiest ' + rate(Math.round(most)) });
    [0, 0.5, 1].forEach(function (g) { s.appendChild(svg('line', { 'class': 'grid', x1: 0, x2: W, y1: Y(top * g), y2: Y(top * g), 'vector-effect': 'non-scaling-stroke' })); });
    [['r', 'line r'], ['w', 'line w']].forEach(function (k) {
      var d = '', was = 0;
      q.forEach(function (y) { d += (was && y.t - was < 10000 ? 'L' : 'M') + X(y.t).toFixed(1) + ' ' + Y(y[k[0]]).toFixed(1); was = y.t; });   // (a gap when Pi-Manager wasn't running)
      if (d) s.appendChild(svg('path', { 'class': k[1], d: d, 'vector-effect': 'non-scaling-stroke' }));
    });
    var cross = svg('line', { 'class': 'cross', y1: 0, y2: H, 'vector-effect': 'non-scaling-stroke', visibility: 'hidden' }); s.appendChild(cross);
    var tip = el('div', { cls: 'io-tip', hidden: true });
    box.textContent = ''; box.appendChild(s); box.appendChild(el('span', { cls: 'io-y', text: rate(top) })); box.appendChild(tip);
    function at(fx) {
      if (!q.length) return;
      var t = now - (1 - fx) * IO.WIN * 1000, b = q[0];
      q.forEach(function (y) { if (Math.abs(y.t - t) < Math.abs(b.t - t)) b = y; });
      var x = X(b.t), ago = Math.round((Date.now() - b.t) / 1000);
      cross.setAttribute('x1', x); cross.setAttribute('x2', x); cross.setAttribute('visibility', 'visible');
      tip.textContent = '';
      tip.appendChild(el('span', { cls: 'when', text: ago < 3 ? 'now' : ago + ' s ago' }));
      tip.appendChild(el('span', { cls: 'io-k r' }, [el('i'), 'Read ', el('b', { text: rate(Math.round(b.r)) })]));
      tip.appendChild(el('span', { cls: 'io-k w' }, [el('i'), 'Write ', el('b', { text: rate(Math.round(b.w)) })]));
      tip.hidden = false; tip.classList.toggle('left', x > W / 2);
      if (x > W / 2) { tip.style.left = ''; tip.style.right = (100 - x / W * 100) + '%'; } else { tip.style.right = ''; tip.style.left = (x / W * 100) + '%'; }
    }
    box.onmousemove = box.ontouchstart = box.ontouchmove = function (ev) {
      var r = box.getBoundingClientRect(), e = ev.touches && ev.touches[0] || ev;
      p.hover = Math.max(0, Math.min(1, (e.clientX - r.left) / r.width)); p.show(p.hover);
    };
    box.onmouseleave = box.ontouchend = box.ontouchcancel = function () { p.hover = null; p.hide(); };
    p.show = at; p.hide = function () { cross.setAttribute('visibility', 'hidden'); tip.hidden = true; };
    if (p.hover !== null && p.hover !== undefined) at(p.hover);        // stays under your finger or pointer as new points come in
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

    netDash(d.net);
    ioDash(d);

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
    // Opening the page checks nothing: it shows what the last check found. A scheduled one that ended meanwhile shows by itself.
    if (!VER.asked || (d.checked && VER.seen !== d.checked && !VER.check)) { VER.asked = true; VER.seen = d.checked; verQuiet(true); }
  }

  // ---------------------------------------------------------------- versions and updates
  // The short view (verKv) is the normal one. "Check for updates" opens the full list (verList), which goes back to
  // the short view 15 s later, unless an update is running or a dialog is open. Both views show what the last check
  // found: the Pi checks at the times chosen under Settings, Updates, and when Check for updates (or Check now there) is
  // pressed. asking: this page is checking; check: how far the Pi is with it ({phase}); seen: the end of the last check the page has shown
  var VER = { data: null, polling: false, v: null, view: 'kv', sig: '', back: null, asked: false, check: null, seen: null, asking: false, err: null };
  $('verCheck').addEventListener('click', function () { verCheck(); });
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
  async function verFetch(how) {   // how: 'fresh' asks GitHub right here (only when the root helper can't do the check); 'auto': by itself, so it doesn't keep you signed in
    var n = ++verSeq;
    var d = await api('versions/check' + (how ? '?' + how + '=1' : ''), undefined, { timeout: 60000 }).catch(function () { return { status: 0, error: 'The Pi didn\u2019t answer.' }; });
    d.stale = n !== verSeq;                       // a newer check was asked for while this one ran: its answer wins
    if (d.status === 200 && !d.stale) VER.data = d;
    if (!d.stale) { VER.err = d.status === 200 ? null : d.error || 'The Pi didn\u2019t answer.'; updFetched(d); }
    if (d.status === 200 && !(d.sizes && d.sizes.pending)) verSizeTries = 0;   // sizes known: a later change may ask again
    return d;
  }
  async function verQuiet(auto) {   // on load, after an update or a scheduled check: labels for the short view (or the list, if it's open), no flash on failure
    var d = await verFetch(auto ? 'auto' : ''); if (d.stale) return;
    if (VER.view === 'kv' || !VER.data) { VER.sig = ''; verKvPaint(); } else verPaint();
  }
  // One check for both places: Check for updates on the Versions card, and Check now under Settings, Updates (set: the card
  // stays as it is, and the updates show there).
  async function verCheck(set) {
    if (VER.asking) return;
    var b = $('verCheck'); VER.asking = true; b.disabled = true; b.textContent = 'Checking\u2026'; updPaint();
    try { await verCheckRun(set); } finally { VER.asking = false; VER.check = null; b.disabled = false; verBtns(); updPaint(); }
    if (VER.view === 'list') verBackLater();
  }
  async function verCheckRun(set) {      // the Pi asks GitHub first, which is quick: the list opens then, and apt's part follows
    function paint() { if (VER.view === 'kv') { VER.sig = ''; verKvPaint(); } else verPaint(); }
    var c = await api('versions/checknow', {}, { timeout: 20000 }).catch(function () { return { status: 0 }; });
    if (c.status === 401) return;
    VER.check = c.status === 200 && c.run ? c : null;
    if (VER.check) await verCheckWait(true);
    var d = await verFetch(c.status === 200 ? '' : 'fresh');
    if (d.status !== 200) { if (d.status !== 401) errorFlash(d); return; }
    if (!set) VER.view = 'list';
    paint();
    if (VER.check) {
      await verCheckWait(false);
      VER.check = null;
      await verFetch();
      if (VER.data) VER.seen = VER.data.check.done;
      paint();
    }
  }
  async function verCheckWait(github) {     // until the check has ended, or (github) until GitHub's part has
    for (var miss = 0; VER.check && miss < 20;) {
      if (github && VER.check.stage !== 'github') return;
      await sleep(700);
      var c = await api('versions/checknow', undefined, { timeout: 10000 }).catch(function () { return null; });
      if (c && c.status === 401) { VER.check = null; return; }
      if (!c || c.status !== 200) { miss++; continue; }
      miss = 0; VER.check = c.run ? c : null;
      var n = $('verRun'); if (n && c.run) n.textContent = c.phase;
      updPaint();
    }
    VER.check = null;
  }
  function verBackLater() {
    clearTimeout(VER.back);
    VER.back = setTimeout(function () {
      if (VER.view !== 'list') return;
      if (VER.polling || VER.check || !$('modal').hidden) { verBackLater(); return; }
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
  // An update or install running (from this card, the ISOImager page, or another device): no new ones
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
  function verJobFor(key) {           // key: self, ventoy, isoimager or apt:<package>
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
  // "Up to date" is only as good as the last check that got an answer (t): after two days it says how old that is
  function verOld(t) { return !t || Date.now() / 1000 - t > 2 * 86400; }
  function verOkTxt(t) { return !t ? 'Not checked yet' : verOld(t) ? 'Up to date ' + ago(t) : 'Up to date'; }
  function verOkTag(t) { return el('span', { cls: 'ver-tag' + (verOld(t) ? '' : ' ok'), text: '(' + verOkTxt(t) + ')' }); }
  // Under both views: when the Pi looks for updates, when it last did, and that it never installs them
  function verSchedPaint() {
    var c = VER.data && VER.data.check, box = $('verSched'); box.hidden = !c; box.textContent = ''; if (!c) return;
    var man = c.sched.mode === 'manual', me = VER.data.self || {};
    box.appendChild(el('span', { text: (man ? 'Checks for updates only when you press Check for updates, or Check now in Settings.' : 'Checks for updates ' + c.words + '.') + ' ' +
      (c.done ? 'Last checked ' + ago(c.done) + '.' : 'Not checked yet.') +
      (man ? '' : c.next ? ' Next check: ' + c.next + '.' : ' These checks aren\u2019t running now, because the root helper (pi-manager-admin) isn\u2019t.') +
      ' It only checks: nothing is installed until you press Update. ' }));
    box.appendChild(el('a', { href: '#settings/updates', text: 'Change when' }));
    [me.error, c.aptErr].forEach(function (e) { if (e) box.appendChild(el('span', { cls: 'ver-warn', text: e })); });
  }
  function verKvPaint() {
    var v = VER.v; if (!v) return;
    var d = VER.data, sig = JSON.stringify([v, d && d.packages, d && d.ventoy, d && d.isoimager, d && d.self, d && d.sizes, d && d.check, d && d.listsTime, d && Math.floor(Date.now() / 60000), VER.polling, VER.view, VER.job]);
    if (sig === VER.sig) return;      // the dashboard repaints every 2 s: rebuild only when something changed
    VER.sig = sig;
    verSchedPaint();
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
      return verOkTag(p.t);
    }
    function aptSt(p) {   // a packaging-only update (same upstream version) shows apt's full version, so it doesn't read "8.5.0 available" next to 8.5.0
      var sh = verShortVer(p.candidate);
      return stOf({ t: d.listsTime, installed: p.installed, candidate: p.candidate, short: sh === verShortVer(p.installed) ? p.candidate : sh }, function () { verApt([p.pkg]); });
    }
    var vt = d && d.ventoy, vtSt = vt && vt.installed && !vt.latest && !vt.error ? verOkTag(null) : null;
    if (vt && vt.installed && vt.latest) vtSt = stOf({ t: vt.checked, installed: vt.installed, candidate: vt.newer ? vt.latest : vt.installed, short: vt.latest }, function () { verVentoy(vt.latest); });
    var me = d && d.self;
    row('Pi-Manager', v.fileManager, !me ? null : !me.latest ? (me.error ? null : verOkTag(null)) : me.newer
      ? el('span', { cls: 'ver-tag up' }, [el('span', { text: '(' + me.latest + ' available)' }), el('span', { cls: 'ver-btns' }, [
        busy ? null : verUpBtn('Update', function () { verSelf(me); }), verChangesBtn('self', 'Pi-Manager')])])
      : verOkTag(me.checked), 'self');
    if (me && me.last && me.last.state === 'error') row('Last update', 'to ' + me.last.version + ' failed', el('span', { cls: 'ver-tag bad', text: '(setup stopped with code ' + me.last.rc + ')' }));
    var vtv = (vt && vt.installed) || v.ventoy;
    row('Ventoy', vtv || (vt && !vt.supported ? 'Not available' : 'Not installed' + verSizeTxt('ventoy')), vtv ? vtSt : vt && vt.supported && !busy ? verVtBtn() : null, 'ventoy');
    var isi = d && d.isoimager, isv = (isi && isi.installed) || v.isoimager;
    var ist = ghTarget(isi);
    row('ISOImager', isv || 'Not installed' + verSizeTxt('isoimager'), !isi ? null : !isv ? (ist && !busy ? verIsoBtn('Install') : null)
      : ist ? el('span', { cls: 'ver-tag up' }, [el('span', { text: '(' + ist.ver + ' available)' }), el('span', { cls: 'ver-btns' }, [
        busy ? null : verUpBtn('Update', verIsoInstall), verChangesBtn('isoimager', 'ISOImager')])])
      : isi.latest || !isi.latestErr ? verOkTag(isi.latest ? isi.checked : null) : null, 'isoimager');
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
  function verUnwrap(t) { return String(t || '').replace(/\n[ \t]{2,}(?![-*] )(?=\S)/g, ' '); }
  // The changelog as it's laid out: a version, **Bug fixes** or **Changes**, a part of Pi-Manager ("- **Files**"), and what
  // changed in it ("  - ..."). A line of any other kind (ISOImager's changelog has its own layout) is shown as it is.
  function mdDoc(node, text) {
    node.textContent = '';
    text.split('\n').forEach(function (t) {
      var m, c = 'cl-p', x = t;
      if (!t.trim()) return;
      if (/^\d{1,3}\.\d{1,3}\.\d{1,3}( \(|$)/.test(t)) c = 'cl-v';
      else if ((m = /^\*\*([^*]+)\*\*$/.exec(t))) { c = 'cl-h'; x = m[1]; }
      else if ((m = /^- \*\*([^*]+)\*\*$/.exec(t))) { c = 'cl-part'; x = m[1]; }
      else if ((m = /^ +[-*] (.*)$/.exec(t))) { c = 'cl-li in'; x = m[1]; }
      else if ((m = /^[-*] (.*)$/.exec(t))) { c = 'cl-li'; x = m[1]; }
      var d = el('div', { cls: c }); mdPaint(d, x); node.appendChild(d);
    });
  }
  // the changelog's **bold** and `code`, everything else as plain text
  function mdPaint(node, text) {
    node.textContent = '';
    text.split(/(\*\*[^*\n]+\*\*|`[^`\n]+`)/).forEach(function (t, i) {
      if (t) node.appendChild(i % 2 ? el(t[0] === '*' ? 'b' : 'code', { text: t[0] === '*' ? t.slice(2, -2) : t.slice(1, -1) }) : document.createTextNode(t));
    });
  }
  // ver: only that version (the Changelog button on an update in Activity or in Notifications)
  async function verChanges(what, name, b, ver) {
    if (b) b.disabled = true;
    var d = await api('versions/changes?what=' + what + (ver ? '&version=' + encodeURIComponent(ver) : ''), undefined, { timeout: 30000 }).catch(function () { return { status: 0, error: 'The Pi didn\u2019t answer.' }; });
    if (b) b.disabled = false;
    if (d.status !== 200) { if (d.status !== 401) errorFlash(d); return; }
    if (ver) {
      var it = d.items[0];
      ask({ title: 'What changed in ' + name + ' ' + ver, input: false, info: true, ok: 'Close', wide: true, preMd: true,
        pre: it ? it.version + (it.title ? ' (' + it.title + ')' : '') + '\n' + verUnwrap(it.text) : '',
        text: d.error ? d.error + ' The changes are also listed at github.com/' + d.repo + '/commits/main.'
          : it ? 'From ' + name + '\u2019s changelog on GitHub:'
          : name + '\u2019s changelog doesn\u2019t list ' + ver + '. It\u2019s at github.com/' + d.repo + '/blob/main/CHANGELOG.md.' });
      return;
    }
    var txt = d.items.map(function (x) { return x.version + (x.title ? ' (' + x.title + ')' : '') + '\n' + verUnwrap(x.text); }).join('\n\n');
    var vd = VER.data || {}, upd = what === 'self' ? !!(vd.self && vd.self.newer) : !!(vd[what] && vd[what].remote);   // a newer one is out
    ask({ title: 'What\u2019s new in ' + name, input: false, info: true, ok: 'Close', wide: true, preMd: true, pre: txt,
      text: d.error ? d.error + ' The changes are also listed at github.com/' + d.repo + '/commits/main.'
        : d.newer ? (d.newer === 1 ? 'One version is' : d.newer + ' versions are') + ' newer than yours' + (d.installed ? ' (' + d.installed + ')' : '') + ':'
        : upd ? 'A newer version is out, but its changelog doesn\u2019t list it yet. The latest changes it has:'
        : 'You have the newest. The latest changes:' });
  }
  function verIsoMissing() { var i = VER.data && VER.data.isoimager; return !!(i && !i.installed && i.latest); }
  // Which ISOImager Install / Update brings: the newest on its own GitHub repo, when it isn't installed or that's
  // newer. null: nothing to do.
  function ghTarget(i) {
    if (!i) return null;
    if (i.remote && i.latest) return { ver: i.latest, gh: true };
    return null;
  }
  // ISOImager (since 2.26.0): installed and updated from its own GitHub repo
  function verIsoBtn(label) { var x = el('button', { type: 'button', cls: 'btn small', text: label }); x.addEventListener('click', verIsoInstall); return x; }
  function verIsoInstall() {
    var i = VER.data && VER.data.isoimager || {}, t = ghTarget(i); if (!t) return;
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
    var vt = d.ventoy, isi = d.isoimager, me = d.self, t;
    if (vt && vt.installed && vt.newer && vt.latest) { u.ventoy = vt.latest; u.names.push('Ventoy ' + vt.latest); }
    if (isi && isi.installed && (t = ghTarget(isi))) { u.isoimager = t.ver; u.names.push('ISOImager ' + t.ver); }
    u.names = u.names.concat(u.pkgs);          // the order they're done in: GitHub downloads one by one, then the packages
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
      text: (u.ventoy || u.isoimager ? 'First what comes from GitHub, one at a time' + (pk.length ? ', then the packages all together' : '') + ': ' : 'Updates ') + u.names.join(', ') + '.' + (u.self ? ' Pi-Manager is always last, and only once everything else worked.' : '') +
        ' If one of them fails, ' + (u.self ? 'the rest still go ahead without Pi-Manager' : 'the others still go ahead') + ', and you\u2019re told which one didn\u2019t work.' +
        (pk.length ? '\nPackages come from your OS\u2019s package servers with apt (your settings in /etc are kept).' : '') +
        (u.ventoy || u.isoimager ? '\n' + (u.ventoy && u.isoimager ? 'Ventoy and ISOImager are' : u.ventoy ? 'Ventoy is' : 'ISOImager is') + ' only used if the download matches the checksums published for it.' : '') +
        (pk.indexOf('lighttpd') >= 0 || pk.indexOf('lighttpd-mod-openssl') >= 0 ? '\n' + W('lighttpd restarts as part of its update, so this page and your other sites blink for a moment.') : '') +
        (pk.indexOf('python3') >= 0 && !u.self ? '\n' + W('Pi-Manager keeps using the Python it started with until it restarts') + ' (sudo systemctl restart pi-manager pi-manager-admin).' : '') +
        (u.self ? '\n' + W('\u26a0 When Pi-Manager updates, the site restarts, so this page stops answering for a minute or so. Open terminal tabs close') + ' (anything in tmux keeps running). ' +
          W('When it\u2019s done, press OK to sign out, then sign in again on the new version. Other devices are signed out too.') : '') }).then(function (ok) {
      if (ok) verStart('versions/update', { pkgs: pk, ventoy: u.ventoy || null, isoimager: u.isoimager || null, self: u.self || null }, 'Updating');
    });
  }
  function verMissPaint() {
    verUpPaint();
    var m = verMissing(), iso = verIsoMissing(), n = m.length + (iso ? 1 : 0);
    var s = VER.data && VER.data.sizes, vt = s && s.ventoy, on = (n > 0 || !!vt) && !verBusy();
    $('verMissing').hidden = !on;
    $('verInstAll').hidden = n < 2;
    if (!on) return;
    var box = $('verMissTxt'), names = (iso ? ['ISOImager'] : []).concat(m);
    box.textContent = '';
    var t = n ? (n === 1 ? names[0] + ' isn\u2019t installed.' : n + ' add-ons aren\u2019t installed: ' + names.join(', ') + '.') : '';
    if (s && n) {
      var a = s.apt, inst = 0, dl = 0, unknown = [], pend = false;
      m.forEach(function (p) { var z = verSize('apt:' + p); if (z && z.pending) pend = true; else if (!z || !z.size) unknown.push(p); });
      if (a && a.all && m.length) { inst += a.all.size; dl += a.all.dl; }
      if (iso) {
        var iz = verSize('isoimager');
        if (iz && iz.pending) pend = true; else if (iz && iz.size) inst += iz.size; else unknown.push('ISOImager');
      }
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
  $('verInstAll').addEventListener('click', function () { var m = verMissing(), iso = verIsoMissing(); if (m.length || iso) verInstall(m, iso); });
  function verInstall(pkgs, iso) {
    var names = (iso ? ['ISOImager'] : []).concat(pkgs);
    ask({ title: 'Install ' + (names.length === 1 ? names[0] : names.length + ' add-ons') + '?', input: false, ok: 'Install',
      text: (iso ? (pkgs.length ? 'First downloads' : 'Downloads') + ' ISOImager (isoimager) from GitHub, checks it against GitHub\u2019s checksums and puts it in /usr/local/sbin.' : '') +
        (pkgs.length ? (iso ? ' Then runs' : 'Runs') + ' apt to install ' + pkgs.join(', ') + ' from your OS\u2019s package servers (signed, made for this OS). apt also installs anything ' + (pkgs.length === 1 ? 'it needs' : 'they need') + '.' : '') +
        (pkgs.indexOf('ufw') >= 0 ? '\nInstalling ufw doesn\u2019t turn the firewall on: you choose that under Network, Firewall.' : '') + verInstSize(pkgs, iso) }).then(function (ok) {
      if (ok) verStart('versions/install', { pkgs: pkgs, isoimager: !!iso }, 'Installing add-ons');
    });
  }
  function verInstSize(pkgs, iso) {   // "It takes about ..." for the Install pop-up, when every part of it is known
    var s = VER.data && VER.data.sizes, sum = 0, dl = 0, i, z;
    if (!s) return '';
    for (i = 0; i < pkgs.length; i++) { z = verSize('apt:' + pkgs[i]); if (!z || !z.size) return ''; }
    if (pkgs.length === 1) { z = verSize('apt:' + pkgs[0]); sum += z.size; dl += z.dl || 0; }
    else if (pkgs.length > 1) {                    // several: apt's total for all that's missing (shared packages once)
      if (!(s.apt && s.apt.all) || verMissing().length !== pkgs.length) return '';
      sum += s.apt.all.size; dl += s.apt.all.dl;
    }
    var tools = iso ? ['isoimager'] : [];
    for (i = 0; i < tools.length; i++) { z = verSize(tools[i]); if (!z || !z.size) return ''; sum += z.size; }
    if (!sum) return '';
    return '\nIt takes about ' + fmt(sum + dl) + (dl ? ' (' + fmt(sum) + ' installed, plus ' + fmt(dl) + ' of downloaded packages apt keeps)' : '') + '.' +
      (typeof s.free === 'number' ? ' ' + fmt(s.free) + ' is free.' : '') + (typeof s.free === 'number' && sum + dl > s.free ? ' ' + W('That\u2019s more than the free space.') : '');
  }
  function verShortVer(x) {   // 1:2022.10.3-1.2ubuntu3.2 -> 2022.10.3 (epoch and Debian revision dropped)
    return String(x || '').replace(/^\d+:/, '').replace(/-[^-]*$/, '').replace(/[+~].*$/, '') || x;
  }
  function verPaint() {
    verSchedPaint();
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
    function okSt(t) { return verOld(t) ? status('', verOkTxt(t)) : status('ok', '\u2713 Up to date'); }
    var upBtn = verUpBtn;
    var busy = verBusy();
    if (d.sizes && d.sizes.pending) verSizesLater();
    var me = d.self || {};
    var notes = verChangesBtn('self', 'Pi-Manager');
    var selfSt = me.newer ? status('up', me.latest + ' is out', busy ? notes : el('span', { cls: 'ver-btns' }, [upBtn('Update', function () { verSelf(me); }), notes]))
      : me.latest ? okSt(me.checked) : status('', me.error || 'Not checked yet.');
    if (me.last && me.last.state === 'error') selfSt.appendChild(el('small', { cls: 'ver-fail', text: 'The last update, to ' + me.last.version + ', failed (setup stopped with code ' + me.last.rc + '). Pi-Manager ' + d.fileManager + ' is still running. Details: sudo cat /var/cache/pi-manager-update/update.log' }));
    row('Pi-Manager', 'this dashboard and file manager', d.fileManager, selfSt, 'self');
    var v = d.ventoy;
    if (!v.supported && !v.installed) row('Ventoy', 'USB boot sticks (Drives \u2192 Ventoy)', null, status('', 'Not available on this system.'));
    else if (!v.installed) row('Ventoy', 'USB boot sticks (Drives \u2192 Ventoy)', null, status('', (v.latest ? 'Not installed (' + v.latest + ' is the newest). Add it on the Ventoy page.' : 'Not installed. Add it on the Ventoy page.') + verSizeTxt('ventoy', true).replace(' \u00b7 a', ' A') , busy ? null : verVtBtn()));
    else if (v.newer) row('Ventoy', 'USB boot sticks (Drives \u2192 Ventoy)', v.installed, status('up', v.latest + ' is out', busy ? null : upBtn('Update', function () { verVentoy(v.latest); })), 'ventoy');
    else if (v.latest) row('Ventoy', 'USB boot sticks (Drives \u2192 Ventoy)', v.installed, okSt(v.checked));
    else row('Ventoy', 'USB boot sticks (Drives \u2192 Ventoy)', v.installed, status('', v.error || 'Not checked yet.'));
    var isi = d.isoimager || {}, ist = ghTarget(isi), isNotes = isi.latest ? verChangesBtn('isoimager', 'ISOImager') : null, isSt;
    if (!isi.installed) isSt = status('', (ist ? 'Not installed (' + ist.ver + ' is on GitHub)' : 'Not installed') + verSizeTxt('isoimager', true) + '.', ist && !busy ? verIsoBtn('Install') : null);
    else if (ist) isSt = status('up', ist.ver + ' is out', busy ? isNotes : el('span', { cls: 'ver-btns' }, [upBtn('Update', verIsoInstall), isNotes]));
    else isSt = isi.latest ? okSt(isi.checked) : status('', isi.latestErr ? '' : 'Not checked yet.');
    if (isi.latestErr) isSt.appendChild(el('small', { cls: 'ver-note muted', text: isi.latestErr }));   // its repo isn't public yet, or GitHub didn't answer
    row('ISOImager', 'write, verify, create and back up ISO files (isoimager)', isi.installed, isSt, 'isoimager');
    if (!d.packages) row('Packages', '', null, status('', 'apt isn\u2019t available here, so packages can\u2019t be checked.'));
    (d.packages || []).forEach(function (p) {
      var st;
      if (!p.installed) st = status('', 'Not installed' + (p.optional ? ' (optional)' : '') + (p.candidate ? ' \u00b7 ' + p.candidate + ' in apt' + verSizeTxt('apt:' + p.pkg, true) : ''), p.candidate && !busy ? verInstBtn([p.pkg]) : null);
      else if (p.candidate && p.candidate !== p.installed) { st = status('up', p.candidate, busy ? null : upBtn('Update', function () { verApt([p.pkg]); })); }
      else st = okSt(d.listsTime);
      row(p.label, p.role + (p.label !== p.pkg ? '\npackage ' + p.pkg : ''), p.installed, st, 'apt:' + p.pkg);
    });
    foot.appendChild(el('span', { text: 'Packages come from apt (signed, made for this OS). ' + (d.listsTime ? 'The package lists are from ' + ago(d.listsTime) + '.' : 'The package lists haven\u2019t been read yet.') +
      ' Zip and tar need no package: Pi-Manager does those itself.' }));
    if (VER.check) { foot.appendChild(el('span', { cls: 'sp' })); foot.appendChild(el('span', { cls: 'ver-run', id: 'verRun', text: VER.check.phase })); }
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
      text: 'Downloads Pi-Manager ' + ver + ' from GitHub (' + me.repo + ', the main branch) and only uses it if every file matches the checksum GitHub lists for it (so a damaged download is never installed). Then it runs the new setup with all your settings kept as they are: passwords, port, folders, firewall and the rest. Nothing else is asked.' +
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
    S.selfUpd = true; S.updTo = ver; S.updJob = j;
    VER.polling = true; VER.sig = '';
    function step(ph, more) { j = Object.assign({}, was, { state: 'running', step: 'restart', item: 'self', pct: null, done: null, total: null, phase: ph }, more || {}); actOne('ver', j); }
    step(why === 'gone' ? 'Pi-Manager is restarting. This page reconnects by itself\u2026' : 'Setup finished. Pi-Manager restarts now\u2026');
    flash('ok', 'Installing Pi-Manager ' + ver + '. The site is restarting\u2026');
    var err = null, waited = 0, last = Date.now();
    while (waited < 600000) {                        // time the page was awake: a phone that slept through it still looks again
      await sleep(3000);
      if (updOver()) return;                         // seen elsewhere on the page meanwhile
      var d = await api('state', undefined, { quiet: true, timeout: 5000 }).catch(function () { return null; });
      waited += Math.min(Date.now() - last, 10000); last = Date.now();
      if (updOver()) return;
      if (d && d.status === 200 && d.version === ver) { S.updJob = j; updDone(); return; }
      if (!d || d.status !== 200) { step('Pi-Manager is restarting. This page reconnects by itself\u2026'); continue; }
      var jb = await api('versions/job', undefined, { quiet: true, timeout: 5000 }).catch(function () { return null; });
      var cur = jb && jb.status === 200 && jb.job && jb.job.id === was.id ? jb.job : null;
      if (cur && cur.state === 'error') { err = cur.error; break; }
      if (cur && cur.state === 'running') { was = cur; actOne('ver', cur); continue; }   // the old helper still follows setup
      step('Pi-Manager answers again (still ' + (d.version || S.pageVer) + '). Waiting for ' + ver + '\u2026');
      if (waited > 20000) {               // back up but still the old one: did setup fail?
        var c = await api('versions/check', undefined, { quiet: true }).catch(function () { return null; });
        var res = c && c.status === 200 && c.self && c.self.last;
        if (res && res.version === ver && res.state === 'error') { err = 'Pi-Manager ' + ver + '\u2019s setup stopped with code ' + res.rc + '.'; break; }
      }
    }
    if (updOver()) return;
    updFail(ver, j, err);
    await verQuiet();
  }
  async function verPoll(j) {                        // its progress, result and apt's output show in Notifications
    VER.polling = true; clearTimeout(VER.back);
    var selfish = j.kind === 'self' || (j.items || []).indexOf('self') >= 0;   // Pi-Manager itself (alone, or last in Update all)
    if (selfish) { S.updTo = j.version; updMark(j.version); }
    if (j.kind === 'self') S.selfUpd = true;       // from now on the new version's sign-out mustn't show the sign-in page first (Update all: once it gets to Pi-Manager)
    var misses = 0;
    actOne('ver', j);
    for (;;) {
      await sleep(1500);
      if (selfish && updOver()) return;               // the new version was seen elsewhere on the page, and says so
      S.updJob = j;
      var d = await api('versions/job', undefined, { quiet: selfish, timeout: 20000 }).catch(function () { return null; });
      if (selfish && updOver()) return;
      if (selfish && d && (d.status === 401 || (d.status === 200 && (!d.job || d.job.id !== j.id)))) {     // is that the new version?
        var seen = await updSeen();
        if (seen) return;
        if (seen === null && ++misses <= 80) continue;
      }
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
        flash('ok', j.kind === 'install' || j.kind === 'isoimager' ? 'Installed.' : 'Updated.');
        if (j.kind === 'install' || j.kind === 'all' || j.kind === 'upgrade') sdLoad();
        if (j.kind === 'install' || j.kind === 'isoimager' || (j.kind === 'all' && (j.items || []).indexOf('isoimager') >= 0)) isoLoad();
      } else flash('error', j.error || 'The update failed.');
      break;
    }
    VER.polling = false;
    if (selfish) { S.selfUpd = false; S.updTo = null; updMark(''); }
    if (VER.view === 'list') { await verFetch(); verPaint(); VER.sig = ''; verKvPaint(); verBackLater(); }   // the new state, then the short view 15 s later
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

  // ---------------------------------------------------------------- SSH and Settings: shared
  function subTabs(T, sub) {
    T.sub = sub;
    T.tabs.forEach(function (x) { $(x[1]).hidden = x[0] !== sub; $(x[2]).classList.toggle('active', x[0] === sub); });
  }
  function setCard(title, kids, tip, btn) {
    return el('div', { cls: 'card net-card' }, [el('div', { cls: 'net-card-head' }, [el('h3', {}, [title, tip ? infoBtn(tip, title) : null]), btn || null])].concat(kids));
  }
  function setField(label, inp, hint) {
    return el('label', { cls: 'field' }, [el('span', { text: label }), inp, hint ? el('small', { cls: 'muted', text: hint }) : null]);
  }
  function setPw(auto, name) {
    var i = el('input', { type: 'password', autocomplete: auto, maxLength: 4096, name: name || 'password' });
    // Browsers drop line breaks from what's pasted here without a word, and the password would be another one than you copied
    i.addEventListener('paste', function (e) {
      var t = (e.clipboardData && e.clipboardData.getData('text/plain')) || '';
      if (/[\r\n]/.test(t.replace(/^[\r\n]+|[\r\n]+$/g, ''))) { e.preventDefault(); flash('error', 'What you pasted has a line break in the middle, so it wasn\u2019t put in. Copy only the password.'); }
      else if (/[\r\n]/.test(t)) flash('ok', 'Left out the line break around what you pasted. The rest is exactly as you copied it.');
    });
    return i;
  }
  function setBtn(text, fn, cls) { var b = el('button', { type: 'button', cls: 'btn small' + (cls ? ' ' + cls : ''), text: text }); b.addEventListener('click', fn); return b; }
  function setCheck(text, on, hint) {
    var i = el('input', { type: 'checkbox', checked: !!on }), l = el('label', { cls: 'check top' }, [i, el('span', {}, [el('b', { text: text }), hint ? el('small', { cls: 'muted', text: hint }) : null])]);
    l.box = i; return l;
  }
  function setPick(opts, val, label) {
    var s = el('select'); s.setAttribute('aria-label', label);
    opts.forEach(function (o) { s.appendChild(el('option', { value: String(o[0]), text: o[1] })); });
    s.value = String(val);
    var w = el('div', { cls: 'set-pick' }, [s]); pickSelect(s, { cls: 'pick field-pick' }); w.sel = s; return w;
  }

  // ---------------------------------------------------------------- Settings
  var ST = { sub: 'account', data: null, tabs: [['account', 'setAccount', 'setTabAccount'], ['users', 'setUsers', 'setTabUsers'], ['updates', 'setUpdates', 'setTabUpdates'], ['session', 'setSession', 'setTabSession']] };
  async function setLoad() {
    var d = await api('settings').catch(function () { return { status: 0, error: 'The Pi did not answer.' }; });
    if (d.status === 401) return;
    $('setErr').textContent = '';
    if (d.status !== 200) { $('setErr').appendChild(el('div', { cls: 'flash error', text: d.error || 'Couldn\u2019t read the settings.' })); return; }
    ST.data = d; setAccount(); setUsers(); setUpdates(); setSession(); barPaint();
    if (ST.sub === 'updates' && !VER.asking) verQuiet(true);    // what the last check found (nobody is asked)
  }
  function whoName(n) { return n || 'Main account'; }
  function setAccount() {
    var d = ST.data, me = d.me, box = $('setAccount'); box.textContent = '';
    box.appendChild(setCard('Your account', [kvList([['Signed in as', whoName(me.name)], ['Admin mode', me.admin ? 'You may unlock it with the admin password' : 'Not allowed'],
      ['Terminal', me.terminal ? 'Allowed' : 'Not allowed'], ['Files and commands run as', d.linux + ' (the Linux user Pi-Manager runs as)']])]));
    var cur = setPw('current-password'), nw = setPw('new-password', 'new'), again = setPw('new-password', 'again'), err = el('div', { cls: 'set-err' });
    var go = el('button', { type: 'submit', cls: 'btn primary', text: 'Change password', disabled: !d.helper });
    var f = el('form', { cls: 'set-form' }, [el('input', { type: 'text', name: 'username', autocomplete: 'username', value: me.name || 'pi-manager', cls: 'sr', tabIndex: -1 }),
      setField('Current password', cur), setField('New password', nw, 'At least ' + d.pwMin + ' characters.'), setField('New password again', again), err, go]);
    f.addEventListener('submit', async function (e) {
      e.preventDefault(); err.textContent = '';
      if (!cur.value) { err.textContent = 'Type your current password.'; return; }
      if (nw.value.length < d.pwMin) { err.textContent = 'The new password needs at least ' + d.pwMin + ' characters.'; return; }
      if (nw.value !== again.value) { err.textContent = 'The two new passwords aren\u2019t the same.'; return; }
      go.disabled = true;
      var r = await api('settings/password', { current: cur.value, new: nw.value });
      go.disabled = false;
      if (r.status === 401 && r.login) return;
      if (r.status !== 200) { err.textContent = r.error || 'That didn\u2019t work.'; return; }
      cur.value = nw.value = again.value = '';
      flash('ok', 'Your password is changed. Other devices signed in to this account were signed out.');
      err.appendChild(el('span', { cls: 'ok-txt', text: 'Your password is changed.' }));
    });
    box.appendChild(setCard('Change your password', [f, d.helper ? null : el('p', { cls: 'muted', text: 'Changing it needs the admin helper, which is turned off. Re-run setup to turn it on.' })],
      'This is the password you sign in with. Other devices signed in to this account are signed out; this one stays.' + (me.admin ? '\nThe admin password is a separate one. To change it, run on the Pi: sudo pi-manager-passwd --admin' : '')));
  }
  function setUsers() {
    var d = ST.data, box = $('setUsers'); box.textContent = '';
    if (!d.users) { box.appendChild(el('p', { cls: 'muted', text: 'Only someone who may unlock admin mode can see and add users.' })); return; }
    var add = setBtn('Add a user', setUserAdd, 'primary'); add.disabled = !d.helper;
    var ul = el('div', { cls: 'set-list' });
    function row(name, meta, chips, menu) {
      var mb = null;
      if (menu) {
        mb = el('button', { type: 'button', cls: 'menubtn' }, [el('span', { cls: 'kebab' })]);
        mb.setAttribute('aria-haspopup', 'menu'); mb.setAttribute('aria-expanded', 'false'); mb.setAttribute('aria-label', 'Actions for ' + name);
        mb.addEventListener('click', function (e) { e.stopPropagation(); openMenu(mb, name, menu); });
      }
      ul.appendChild(el('div', { cls: 'set-row' }, [el('div', { cls: 'set-main' }, [el('b', { text: name }), el('div', { cls: 'set-chips' }, chips), el('small', { cls: 'muted', text: meta })]), mb]));
    }
    function chip(on, yes, no) { return el('span', { cls: 'chip ' + (on ? 'good' : 'idle') }, [el('i'), on ? yes : no]); }
    row('Main account', 'Signs in as pi-manager. It can\u2019t be deleted.' + (d.me.name ? '' : ' This is you.'), [chip(1, 'Admin mode'), chip(1, 'Terminal')]);
    d.users.forEach(function (u) {
      if (u.guest) return;
      row(u.name, 'Added ' + when(u.created) + ' \u00b7 ' + (u.devices ? 'signed in on ' + u.devices + (u.devices === 1 ? ' device' : ' devices') : 'not signed in') + (u.name === d.me.name ? ' \u00b7 this is you' : ''),
        [chip(u.admin, 'Admin mode', 'No admin mode'), chip(u.terminal, 'Terminal', 'No Terminal')],
        [{ label: 'Change what they may do\u2026', icon: 'lock', fn: function () { setUserRights(u); } },
          { label: 'Give a new password\u2026', icon: 'edit', fn: function () { setUserPw(u); } }, '-',
          { label: 'Delete\u2026', icon: 'trash', danger: true, fn: function () { setUserDel(u); } }]);
    });
    box.appendChild(setCard('Users', [ul, d.helper ? null : el('p', { cls: 'muted', text: 'Adding users needs the admin helper, which is turned off. Re-run setup to turn it on.' })],
      'Each person signs in to Pi-Manager with their own name and password, and Activity shows who did what.\nThese are Pi-Manager accounts, not Linux accounts: files and commands all belong to the Linux user ' + d.linux + ', whoever is signed in.\nPeople without admin mode can use Files, Dashboard and the rest as ' + d.linux + ', and change their own password here.', add));
    setSharing(d, box);
  }
  // Guests of the sharing page: requests waiting for an answer, who has access to which folder, and the page's address.
  function setSharing(d, box) {
    var list = el('div', { cls: 'set-list' }), guests = d.users.filter(function (u) { return u.guest; });
    (d.requests || []).forEach(function (r) {
      var yes = setBtn('Approve\u2026', function () { shareGive(r, null); }, 'primary'), no = setBtn('Decline', function () { shareNo(r); });
      yes.disabled = !d.helper || r.taken;
      list.appendChild(el('div', { cls: 'set-row req-row' }, [el('div', { cls: 'set-main' }, [el('b', { text: r.name }), el('div', { cls: 'set-chips' }, [el('span', { cls: 'chip warning' }, [el('i'), 'Asks for access'])]),
        el('small', { cls: 'muted', text: when(r.t) + ' \u00b7 ' + r.dev + ' \u00b7 ' + r.ip + (r.taken ? ' \u00b7 there already is a user with this name, so it can only be declined' : '') })]), el('div', { cls: 'req-act' }, [no, yes])]));
    });
    guests.forEach(function (u) {
      var mb = el('button', { type: 'button', cls: 'menubtn' }, [el('span', { cls: 'kebab' })]);
      mb.setAttribute('aria-haspopup', 'menu'); mb.setAttribute('aria-expanded', 'false'); mb.setAttribute('aria-label', 'Actions for ' + u.name);
      mb.addEventListener('click', function (e) {
        e.stopPropagation();
        openMenu(mb, u.name, [{ label: 'Change folder or rights\u2026', icon: 'lock', fn: function () { shareGive(null, u); } }, { label: 'Give a new password\u2026', icon: 'edit', fn: function () { setUserPw(u); } }, '-',
          { label: 'Remove access\u2026', icon: 'trash', danger: true, fn: function () { setUserDel(u); } }]);
      });
      list.appendChild(el('div', { cls: 'set-row' }, [el('div', { cls: 'set-main' }, [el('b', { text: u.name }), el('div', { cls: 'set-chips' }, [
        el('span', { cls: 'chip ' + (u.guest.ok ? 'good' : 'critical') }, [el('i'), u.guest.ok ? show(u.guest.folder) : 'No access: ' + show(u.guest.folder) + ' can\u2019t be shared']),
        el('span', { cls: 'chip ' + (u.guest.write ? 'good' : 'idle') }, [el('i'), u.guest.write ? 'Upload, create and delete' : 'Look and download only'])]),
        el('small', { cls: 'muted', text: 'Added ' + when(u.created) + ' \u00b7 ' + (u.devices ? 'signed in on ' + u.devices + (u.devices === 1 ? ' device' : ' devices') : 'not signed in') })]), mb]));
    });
    if (!list.firstChild) list.appendChild(el('p', { cls: 'muted', text: 'Nobody has access yet.' + (d.signup ? ' People can ask for it on the page below, or you can add a guest yourself.' : ' Add a guest, or let people ask for it.') }));
    var on = setCheck('People can ask for access', d.signup, 'They choose a name and a password on the sharing page. Nothing is made until you approve it here. A request nobody answers is dropped after 14 days.');
    on.box.disabled = !d.helper;
    on.box.addEventListener('change', async function () {
      var v = on.box.checked;
      if (!(await needAdmin('Changing who may ask for access'))) { on.box.checked = !v; return; }
      var r = await api('settings/session', { signup: v });
      if (r.status !== 200) { on.box.checked = !v; userErr(r); return; }
      flash('ok', v ? 'People can ask for access on the sharing page.' : 'Nobody can ask for access any more. Guests who have it keep it.'); setLoad();
    });
    var url = location.origin + location.pathname.replace(/[^\/]*$/, '') + 'share';
    var add = setBtn('Add a guest', function () { shareGive(null, null); }, 'primary'); add.disabled = !d.helper;
    box.appendChild(setCard('Sharing', [list, on, el('p', { cls: 'share-url' }, ['The page for guests: ', el('a', { href: 'share', target: '_blank', rel: 'noopener', text: url })])],
      'Guests get a page of their own, with only the folder you choose and what is inside it. They never see the rest of Pi-Manager, hidden files, links, or where the folder is.\nThey can look at and download files and, if you allow it, upload, create and delete files. They can\u2019t edit, rename or move a file, an upload never replaces one, and they can\u2019t touch folders, permissions and owners. Someone who may delete can still delete a file and upload another one under its name.\nTheir logins only work there. They aren\u2019t Linux users, so they can\u2019t be used for SSH.\nTheir sign-ins, downloads, uploads, new files and deletions are in Activity, with their name. Just looking at a folder isn\u2019t.', add));
  }
  // Approve a request (req), change a guest (u), or add one (neither)
  async function shareGive(req, u) {
    var d = ST.data, n = el('input', { type: 'text', autocomplete: 'off', autocapitalize: 'none', spellcheck: false, maxLength: 32 }), p = setPw('new-password'), p2 = setPw('new-password', 'again');
    var f = el('input', { type: 'text', autocomplete: 'off', autocapitalize: 'none', spellcheck: false, value: show(u ? u.guest.folder : join(S.home, 'Shared')) });
    var br = setBtn('Browse', function (e) {
      e.preventDefault();
      PICK = { title: 'Choose the folder to share', re: null, folder: true, cb: function (rel) { f.value = show(rel); $('dopErr').textContent = ''; } };
      var at = sdRel(f.value); get('list' + q(at)).then(function (r) { pickOpen(r.status === 200 ? at : S.home); });
    });
    var w = setCheck('May upload, create and delete files', u ? u.guest.write : true, 'Without it they can only look and download.'), name = req ? req.name : u ? u.name : '', rel = '', miss = false;
    var fields = [setField('Folder', el('div', { cls: 'share-pick' }, [f, br]), 'They get this folder and everything inside it, and nothing else. It is made if it isn\u2019t there.'), w];
    if (!req && !u) fields = [setField('Name', n, 'Small letters, numbers, dots, dashes and underscores.'), setField('Password', p, 'At least ' + d.pwMin + ' characters. They can change it themselves later.'), setField('Password again', p2)].concat(fields);
    var ok = await dop({ title: req ? 'Give ' + name + ' access' : u ? 'What ' + name + ' gets' : 'Add a guest', ok: req ? 'Approve' : u ? 'Save' : 'Add', fields: fields,
      check: async function () {
        if (!req && !u) {
          name = n.value.trim().toLowerCase();
          if (!/^[a-z][a-z0-9._-]{0,31}$/.test(name)) return 'Type a name: small letters, numbers, dots, dashes and underscores, starting with a letter.';
          if (p.value.length < d.pwMin) return 'The password needs at least ' + d.pwMin + ' characters.';
          if (p.value !== p2.value) return 'The two passwords aren\u2019t the same.';
        }
        var c = await api('settings/users/folder', { p: sdRel(f.value) });
        if (c.status !== 200) return c.error || 'That folder can\u2019t be shared.';
        rel = c.path; miss = c.missing;
        return !miss && w.box.checked && !c.write ? c.me + ', the user Pi-Manager runs as, can\u2019t write in that folder. Give it to ' + c.me + ' in Files first, or untick uploading.' : '';
      } });
    if (!ok || !(await needAdmin(req ? 'Approving a guest' : u ? 'Changing what a guest gets' : 'Adding a guest'))) return;
    if (miss) { var m = await api('settings/users/folder', { p: rel, make: true }); if (m.status !== 200) { userErr(m); return; } }
    var b = { name: name, folder: rel, write: w.box.checked };
    if (req) b.id = req.id; else if (!u) b.password = p.value;
    var r = await api('settings/users/' + (req ? 'approve' : u ? 'rights' : 'add'), b);
    p.value = p2.value = '';
    if (r.status !== 200) { userErr(r); setLoad(); return; }
    flash('ok', u ? 'Saved for ' + name + '.' : name + ' can sign in on the sharing page now and gets ' + show(rel) + '.'); setLoad(); reqPoll();
  }
  async function shareNo(r0) {
    if (!(await ask({ title: 'Decline ' + r0.name + '?', input: false, ok: 'Decline', text: 'The request is thrown away. They aren\u2019t told, and they can ask again.' }))) return;
    var r = await api('settings/users/decline', { id: r0.id, name: r0.name });
    if (r.status !== 200) userErr(r); else flash('ok', 'Declined ' + r0.name + '.');
    setLoad(); reqPoll();
  }
  // Someone new asked for access: a number next to Settings, and a message in Notifications once
  var REQ = { seen: {}, timer: 0, n: 0 };
  // What setup removed that older versions had left on the Pi: said once in this browser (Activity keeps it)
  var cleanSeen = 0;
  function cleanedNote(c) {
    if (!c || c.t === cleanSeen) return;
    cleanSeen = c.t;
    try { if (localStorage.getItem('pfm.cleaned') === String(c.t)) return; localStorage.setItem('pfm.cleaned', String(c.t)); } catch (e) { /* private mode: once per page */ }
    var bits = [];
    if (c.removed.length) bits.push('Pi-Manager ' + c.version + ' cleaned up after older versions. Removed:\n' + c.removed.map(function (x) { return '\u2022 ' + x; }).join('\n'));
    flash('ok', bits.concat(c.notes).join('\n'));
  }
  function reqPoll() {
    clearTimeout(REQ.timer);
    if (!S.mayAdmin || $('app').hidden) return;
    REQ.timer = setTimeout(reqPoll, 60000);
    if (document.hidden) return;
    api('requests').then(function (d) {
      if (d.status !== 200 || !Array.isArray(d.requests)) return;
      cleanedNote(d.cleaned);
      if (d.finishing) { clearTimeout(REQ.timer); REQ.timer = setTimeout(reqPoll, 3000); }   // an update's setup is still cleaning up
      var b = $('reqCount'), n = d.requests.length; b.textContent = n || ''; b.hidden = !n; b.setAttribute('aria-label', n + (n === 1 ? ' request' : ' requests') + ' waiting');
      try { REQ.seen = JSON.parse(localStorage.getItem('pfm.reqs') || '{}') || {}; } catch (e) { /* private mode: only for this page */ }
      var keep = {}, news = d.requests.filter(function (r) { keep[r.id] = 1; return !REQ.seen[r.id]; });
      REQ.seen = keep; try { localStorage.setItem('pfm.reqs', JSON.stringify(keep)); } catch (e) { /* the same */ }
      if (news.length) flash('ok', news.length === 1 ? news[0].name + ' asks for access to shared files.' : news.length + ' people ask for access to shared files.', setBtn('Look at it', function () { location.hash = '#settings/users'; }));
      if (n !== REQ.n && S.view === 'settings' && ST.sub === 'users') setLoad();
      REQ.n = n;
    }).catch(function () { /* next time */ });
  }
  document.addEventListener('visibilitychange', function () { if (!document.hidden) reqPoll(); });
  var RIGHT_ADMIN = 'They still need the admin password. It also lets them add users, see SSH settings and see everyone\u2019s activity.';
  function rightTerm() { return 'They can do anything the Linux user ' + ST.data.linux + ' can, outside Pi-Manager\u2019s own limits too. That includes reading and changing everyone\u2019s activity log.'; }
  function userErr(r) { if (r.status !== 401) errorFlash(r); }
  async function setUserAdd() {
    var n = el('input', { type: 'text', autocomplete: 'off', autocapitalize: 'none', spellcheck: false, maxLength: 32 }), p = setPw('new-password'), p2 = setPw('new-password', 'again');
    var a = setCheck('May unlock admin mode', false, RIGHT_ADMIN), t = setCheck('May use the Terminal', false, rightTerm());
    var ok = await dop({ title: 'Add a user', ok: 'Add', fields: [setField('Name', n, 'Small letters, numbers, dots, dashes and underscores.'), setField('Password', p, 'At least ' + ST.data.pwMin + ' characters. They can change it themselves later.'), setField('Password again', p2), a, t],
      check: function () {
        var v = n.value.trim().toLowerCase();
        if (!/^[a-z][a-z0-9._-]{0,31}$/.test(v)) return 'Type a name: small letters, numbers, dots, dashes and underscores, starting with a letter.';
        if (p.value.length < ST.data.pwMin) return 'The password needs at least ' + ST.data.pwMin + ' characters.';
        return p.value !== p2.value ? 'The two passwords aren\u2019t the same.' : '';
      } });
    if (!ok || !(await needAdmin('Adding a user'))) return;
    var r = await api('settings/users/add', { name: n.value.trim().toLowerCase(), password: p.value, admin: a.box.checked, terminal: t.box.checked });
    p.value = p2.value = '';
    if (r.status !== 200) { userErr(r); return; }
    flash('ok', 'Added ' + n.value.trim().toLowerCase() + '. The sign-in page asks for a name from now on; yours is ' + (ST.data.me.name || 'pi-manager') + '.');
    S.names = true; setLoad();
  }
  async function setUserRights(u) {
    var a = setCheck('May unlock admin mode', u.admin, RIGHT_ADMIN), t = setCheck('May use the Terminal', u.terminal, rightTerm());
    if (!(await dop({ title: 'What ' + u.name + ' may do', ok: 'Save', fields: [a, t] })) || (a.box.checked === u.admin && t.box.checked === u.terminal)) return;
    if (!(await needAdmin('Changing what a user may do'))) return;
    var r = await api('settings/users/rights', { name: u.name, admin: a.box.checked, terminal: t.box.checked });
    if (r.status !== 200) { userErr(r); return; }
    flash('ok', 'Saved for ' + u.name + '.'); setLoad();
  }
  async function setUserPw(u) {
    var p = setPw('new-password'), p2 = setPw('new-password', 'again');
    var ok = await dop({ title: 'New password for ' + u.name, ok: 'Set password', fields: [setField('New password', p, 'At least ' + ST.data.pwMin + ' characters.'), setField('New password again', p2)],
      warn: W(u.name + ' is signed out everywhere') + ' and signs in again with the new password.',
      check: function () { return p.value.length < ST.data.pwMin ? 'The password needs at least ' + ST.data.pwMin + ' characters.' : p.value !== p2.value ? 'The two passwords aren\u2019t the same.' : ''; } });
    if (!ok || !(await needAdmin('Setting a user\u2019s password'))) return;
    var r = await api('settings/users/password', { name: u.name, password: p.value });
    p.value = p2.value = '';
    if (r.status !== 200) { userErr(r); return; }
    flash('ok', u.name + ' has a new password.'); setLoad();
  }
  async function setUserDel(u) {
    if (!(await ask({ title: 'Delete ' + u.name + '?', input: false, danger: true, ok: 'Delete', text: W(u.name + ' is signed out everywhere and can\u2019t sign in any more.') + ' Files they made stay, and so does what they did in Activity.' }))) return;
    if (!(await needAdmin('Deleting a user'))) return;
    var r = await api('settings/users/delete', { name: u.name });
    if (r.status !== 200) { userErr(r); return; }
    flash('ok', 'Deleted ' + u.name + '.'); setLoad();
  }
  function spanTxt(s) { return s >= 86400 && s % 86400 === 0 ? s / 86400 + (s === 86400 ? ' day' : ' days') : s >= 3600 && s % 3600 === 0 ? s / 3600 + (s === 3600 ? ' hour' : ' hours') : Math.round(s / 60) + ' minutes'; }
  // Session and Display: what you change waits in ST.form for Apply changes (This device's own switch works right away)
  ST.form = {};
  ST.names = { idle: 'Sign out when nothing is done', hours: 'Sign out at the latest after', days: '\u201cKeep me signed in\u201d lasts', keep: 'New private SSH keys are kept for', updates: 'Check for updates' };
  function setWord(k, v) { return k === 'updates' ? updWords(v) : k === 'idle' ? (v ? 'After ' + spanTxt(v) : 'Never') : k === 'hours' ? spanTxt(v * 3600) : k === 'days' ? v + (v === 1 ? ' day' : ' days') : minSec(v); }
  function setKeep() {                   // the time typed in: {t: seconds} or {err: what's wrong with it}
    var m = ST.form.keep[0] || '0', s = ST.form.keep[1] || '0', t = +m * 60 + +s;
    if (!/^\d+$/.test(m) || !/^\d+$/.test(s)) return { err: 'Use whole numbers.' };
    if (+s > 59) return { err: 'Seconds go from 0 to 59.' };
    return t < 60 || t > 86400 ? { err: 'It can be from 1 minute to 1440 minutes (24 hours).' } : { t: t };
  }
  var UPD_DAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
  function hhmm(u) { return ('0' + u.hour).slice(-2) + ':' + ('0' + u.minute).slice(-2); }
  function updWords(u) {
    return u.mode === 'manual' ? 'Only when you press the button' : (u.mode === 'daily' ? 'Every day' : u.mode === 'weekly' ? 'Every ' + UPD_DAYS[u.wday] : 'Every month on day ' + u.mday + (u.mday > 28 ? ' (or the last day)' : '')) + ' at ' + hhmm(u);
  }
  function setChanged() {
    var d = ST.data; if (!d || !d.me.admin) return [];
    return ['idle', 'hours', 'days', 'keep', 'updates'].filter(function (k) {
      if (ST.form[k] === undefined) return false;
      if (k === 'updates') return ST.form[k].noTime || updWords(ST.form[k]) !== updWords(d.updates.sched);
      return k === 'keep' ? !!d.sshKeep && setKeep().t !== d.sshKeep : ST.form[k] !== d.session[k];
    });
  }
  function setItems() {
    return setChanged().map(function (k) {
      if (k === 'updates') return [ST.names[k], updWords(ST.data.updates.sched) + ' \u2192 ' + (ST.form[k].noTime ? W('no time chosen') : updWords(ST.form[k]))];
      if (k !== 'keep') return [ST.names[k], setWord(k, ST.data.session[k]) + ' \u2192 ' + setWord(k, ST.form[k])];
      var n = setKeep(); return [ST.names.keep, setWord(k, ST.data.sshKeep) + ' \u2192 ' + (n.err ? W('not a time that works') : setWord(k, n.t))];
    });
  }
  async function setApply() {
    var c = setChanged(), body = {}; if (!c.length) return true;
    var keep = c.indexOf('keep') >= 0 ? setKeep() : null;
    if (keep && keep.err) { if (ST.keepErr) ST.keepErr.textContent = keep.err; flash('error', ST.names.keep + ': ' + keep.err); return false; }
    var up = c.indexOf('updates') >= 0 ? ST.form.updates : null;
    if (up && up.noTime) { if (ST.updErr) ST.updErr.textContent = 'Choose a time.'; flash('error', ST.names.updates + ': choose a time.'); return false; }
    if (up) body.updates = up;
    if (c.some(function (k) { return k !== 'keep' && k !== 'updates'; })) ['idle', 'hours', 'days'].forEach(function (k) { body[k] = c.indexOf(k) >= 0 ? ST.form[k] : ST.data.session[k]; });
    if (keep) body.ssh_keep = keep.t;
    if (!(await needAdmin('Changing these settings'))) return false;
    var r = await api('settings/session', body);
    if (r.status !== 200) { userErr(r); return false; }
    if (body.days) S.days = body.days;
    ST.form = {};
    flash('ok', 'Settings changed.' + (body.days ? ' The sign-out times count for everyone from now on.' : '') + (keep ? ' The Pi keeps the private half of keys you make from now on for ' + minSec(keep.t) + '.' : '') +
      (up ? up.mode === 'manual' ? ' The Pi checks for updates only when you press Check now, or Check for updates on the dashboard.' : ' The Pi checks for updates ' + updWords(up).replace(/^E/, 'e') + '. You still install them yourself.' : ''));
    if (up) verQuiet();
    await setLoad(); return true;
  }
  UNSAVED.push({ name: 'settings', count: function () { return setChanged().length; }, items: setItems, save: setApply,
    discard: function () { ST.form = {}; if (ST.data) { setSession(); setUpdates(); } }, keeps: function (h) { return h.indexOf('#settings') === 0; } });
  // Updates: what the last check found, and when the Pi looks for them. It never installs one by itself. The list is the
  // Versions card's own data (VER.data), so the two always say the same.
  function updRows() {
    var d = VER.data, u = verUpdates(), r = [];
    if (u.self) r.push(['Pi-Manager', d.fileManager, u.self]);
    if (u.ventoy) r.push(['Ventoy', d.ventoy.installed, u.ventoy]);
    if (u.isoimager) r.push(['ISOImager', d.isoimager.installed, u.isoimager]);
    (d && d.packages || []).forEach(function (p) {
      if (u.pkgs.indexOf(p.pkg) < 0) return;
      var a = verShortVer(p.installed), b = verShortVer(p.candidate);
      r.push(a === b ? [p.label, p.installed, p.candidate] : [p.label, a, b]);     // only the packaging changed: apt's full versions
    });
    return r;
  }
  function updPaint() {
    var box = ST.updBox, d = VER.data, up = ST.data && ST.data.updates; if (!box || !up) return;
    ST.updBtn.disabled = VER.asking; ST.updBtn.textContent = VER.asking ? 'Checking\u2026' : 'Check now';
    ST.updSt.textContent = VER.asking ? (VER.check && VER.check.phase) || 'Checking\u2026' : up.done ? 'Last checked ' + ago(up.done) + '.' : 'Not checked yet.';
    ST.updNext.textContent = ''; ST.updNext.appendChild(updKv(up));
    box.textContent = '';
    if (!d) { box.appendChild(el('p', { cls: 'muted', text: VER.err || 'Loading\u2026' })); return; }
    var rows = updRows(), me = d.self || {}, vt = d.ventoy || {}, isi = d.isoimager || {}, bad = [me.error, d.check.aptErr];
    if (!me.error) bad.push(vt.installed && vt.error, isi.installed && isi.latestErr);     // (no internet: once is enough)
    bad = bad.filter(function (x, i) { return x && bad.indexOf(x) === i; });
    if (rows.length) {
      box.appendChild(el('div', { cls: 'set-list' }, rows.map(function (r) {
        return el('div', { cls: 'set-row upd-row' }, [el('b', { text: r[0] }), el('span', { cls: 'upd-v' }, [r[1] + ' \u2192 ', el('b', { text: r[2] })])]);
      })));
    } else if (up.done) box.appendChild(el('p', { text: bad.length ? 'No updates found, but not everything could be checked.' : 'No updates found.' }));
    else if (!VER.asking) box.appendChild(el('p', { cls: 'muted', text: 'The updates it finds show here.' }));
    bad.forEach(function (x) { box.appendChild(el('span', { cls: 'ver-warn', text: x })); });
    if (!d.packages) box.appendChild(el('p', { cls: 'muted', text: 'apt isn\u2019t available here, so packages can\u2019t be checked.' }));
    if (verBusy()) box.appendChild(el('p', { cls: 'muted', text: 'Something is being installed right now.' }));
    else if (rows.length) {
      var a = el('a', { href: '#dash', text: 'Versions card' }); a.addEventListener('click', updGo);
      box.appendChild(el('p', {}, ['To install ' + (rows.length === 1 ? 'it' : 'them') + ', press Update on the ', a, ' of the dashboard.']));
    }
  }
  function updKv(up) {
    return kvList([['Now', ST.data.me.admin ? null : updWords(up.sched)],
      ['Next check', up.sched.mode === 'manual' ? 'When you press Check now' : up.next || 'Not known: the root helper (pi-manager-admin) isn\u2019t running'], ['Time on the Pi', up.clock]]);
  }
  function updFetched(d) {               // the Pi answered (for whichever page asked): the last and next check here too
    if (!ST.data || !ST.updBox) return;
    if (d.status === 200) {
      var was = updWords(ST.data.updates.sched); ST.data.updates = d.check;
      if (was !== updWords(d.check.sched) && ST.form.updates === undefined) { setUpdates(); return; }      // changed on another device
    }
    updPaint();
  }
  function updGo() {                     // to the Versions card, once the dashboard is there
    var n = 0, t = setInterval(function () {
      if (++n > 40) clearInterval(t);
      if (S.view === 'dash' && !$('dash').hidden && VER.v) { clearInterval(t); setTimeout(function () { $('verCard').scrollIntoView({ block: 'start' }); }, 50); }
    }, 100);
  }
  // left open, the page still shows a check that ran meanwhile (it asks the Pi only, and doesn't keep you signed in)
  setInterval(function () { if (S.csrf && S.view === 'settings' && ST.sub === 'updates' && !document.hidden && !VER.asking) verQuiet(true); }, 60000);
  function setUpdates() {
    var d = ST.data, up = d.updates, box = $('setUpdates'); box.textContent = '';
    ST.updBtn = setBtn('Check now', function () { verCheck(true); });
    ST.updSt = el('p', { cls: 'muted upd-st' }); ST.updSt.setAttribute('role', 'status'); ST.updBox = el('div', { cls: 'upd-box' }); ST.updNext = el('div');
    box.appendChild(setCard('Updates', [ST.updSt, ST.updBox], 'The newer versions the last check found, of Pi-Manager and of what it uses and is installed: the same as on the Versions card of the dashboard.\nCheck now looks for them right away. It does the same as Check for updates on that card, needs no admin password and installs nothing.', ST.updBtn));
    updPaint();
    var note = el('p', {}, [el('b', { text: 'This only checks. It never installs anything.' }), ' You do that yourself, with Update on the Versions card of the dashboard.']);
    var last = ST.updNext;
    var tip = 'The Pi asks GitHub for the newest version of Pi-Manager, ISOImager and Ventoy, and has apt read the lists of its package servers again. Opening the page doesn\u2019t check: it shows what the last check found.\nThe time is the Pi\u2019s own. If the Pi was off then, it checks a few minutes after it starts. If it couldn\u2019t reach the internet, it tries up to 3 more times, half an hour apart.\nYou can also check at any time with the button, whatever you choose here. Installing or updating a package reads the lists again too, so you get the newest one.';
    if (!d.me.admin) { box.appendChild(setCard('Checking for updates', [note, last], tip)); return; }
    var f = Object.assign({}, up.sched, ST.form.updates), err = el('div', { cls: 'set-err', role: 'alert' }); ST.updErr = err;
    var put = function (o, again) { ST.form.updates = Object.assign(f, o); if (f.mode === 'manual' || !f.noTime) delete f.noTime; err.textContent = ''; barPaint(); if (again) setUpdates(); };
    var pick = function (opts, k, label, again) {
      var w = setPick(opts, f[k], label); w.sel.disabled = !d.helper;
      w.sel.addEventListener('change', function () { var o = {}; o[k] = k === 'mode' ? w.sel.value : +w.sel.value; put(o, again); }); return w;
    };
    var kids = [setField('How often', pick([['daily', 'Every day'], ['weekly', 'Every week'], ['monthly', 'Every month'], ['manual', 'Only when I check myself']], 'mode', 'How often', true))];
    if (f.mode === 'weekly') kids.push(setField('Day of the week', pick(UPD_DAYS.map(function (x, i) { return [i, x]; }), 'wday', 'Day of the week')));
    if (f.mode === 'monthly') kids.push(setField('Day of the month', pick(Array.apply(null, Array(31)).map(function (x, i) { return [i + 1, String(i + 1)]; }), 'mday', 'Day of the month', true), f.mday > 28 ? 'In a month without that day, it checks on the last day.' : null));
    if (f.mode !== 'manual') {
      var t = el('input', { type: 'time', value: f.noTime ? '' : hhmm(f), step: 60, required: true }); t.disabled = !d.helper;
      t.addEventListener('input', function () { var m = /^(\d\d):(\d\d)/.exec(t.value); put(m ? { hour: +m[1], minute: +m[2], noTime: undefined } : { noTime: true }); });
      kids.push(setField('Time', t));
    }
    kids.push(err);
    box.appendChild(setCard('Checking for updates', [note, el('div', { cls: 'set-form' }, kids), last], tip));
  }
  function setSession() {
    var d = ST.data, se = d.session, box = $('setSession'); box.textContent = '';
    if (d.me.admin) {
      var idles = [300, 600, 900, 1800, 3600, 7200, 14400, 28800, 86400], hours = [1, 4, 8, 12, 24, 48, 168], days = [7, 14, 30, 60, 90, 180, 365];
      if (se.idle && idles.indexOf(se.idle) < 0) idles.push(se.idle);
      if (hours.indexOf(se.hours) < 0) hours.push(se.hours);
      if (days.indexOf(se.days) < 0) days.push(se.days);
      var num = function (a, b) { return a - b; };
      var pick = function (k, opts, now, label) {
        var w = setPick(opts, ST.form[k] !== undefined ? ST.form[k] : now, label); w.sel.disabled = !d.helper;
        w.sel.addEventListener('change', function () { ST.form[k] = +w.sel.value; barPaint(); }); return w;
      };
      box.appendChild(setCard('Automatic sign-out', [el('div', { cls: 'set-form' }, [
        setField(ST.names.idle, pick('idle', idles.sort(num).concat([0]).map(function (x) { return [x, setWord('idle', x)]; }), se.idle, ST.names.idle)),
        setField(ST.names.hours, pick('hours', hours.sort(num).map(function (x) { return [x, setWord('hours', x)]; }), se.hours, ST.names.hours)),
        setField(ST.names.days, pick('days', days.sort(num).map(function (x) { return [x, setWord('days', x)]; }), se.days, ST.names.days))])],
        'The first two are for devices that signed in without \u201cKeep me signed in\u201d. Looking at a page that updates itself doesn\u2019t count as doing something; pressing, opening or typing something does.\nA device that was remembered isn\u2019t signed out for doing nothing: it stays signed in for the days chosen here.\nThis device ' + (d.remembered ? 'is remembered.' : 'isn\u2019t remembered.')));
    }
    if (d.me.admin && d.sshKeep) {
      var f = ST.form.keep || [String(Math.floor(d.sshKeep / 60)), String(d.sshKeep % 60)], ke = el('div', { cls: 'set-err', role: 'alert' });
      var nf = function (v, max) {
        var i = el('input', { type: 'number', min: 0, max: max, step: 1, value: v }); i.setAttribute('inputmode', 'numeric'); i.disabled = !d.helper;
        i.addEventListener('input', function () { ST.form.keep = [km, ks].map(function (x) { return x.validity.badInput ? '?' : x.value.trim(); }); ke.textContent = ''; barPaint(); }); return i;
      };
      var km = nf(f[0], 1440), ks = nf(f[1], 59); ST.keepErr = ke;
      box.appendChild(setCard('New SSH keys', [el('p', { cls: 'muted', text: 'How long the Pi keeps the private half of a key it made, so you can download it. After that the Pi deletes it.' }),
        el('div', { cls: 'set-form' }, [el('div', { cls: 'set-two' }, [setField('Minutes', km), setField('Seconds', ks)]), ke])],
        'From 1 minute to 24 hours, 30 minutes unless you change it. A key that\u2019s waiting already keeps the time it was made with. The public half isn\u2019t deleted.'));
    }
    var aw = setCheck('Keep the screen on', WAKE.on, 'While Pi-Manager is open and you\u2019re signed in, this phone or tablet doesn\u2019t dim or lock by itself. Low power mode too.');
    aw.box.addEventListener('change', function () {
      WAKE.on = aw.box.checked; try { localStorage.setItem('pfm.awake', WAKE.on ? '1' : '0'); } catch (e) { /* private mode */ }
      wakeSync();
    });
    var can = wakeCan(), mob = wakeMobile(); aw.box.disabled = !can || !mob;
    box.appendChild(setCard('This device', [aw, can && mob ? null : el('p', { cls: 'muted', text: !can ? 'This browser can\u2019t keep the screen on.' : 'It\u2019s for phones and tablets. On a computer the screen is only kept on during uploads, zips and copies.' })]));
  }

  // ---------------------------------------------------------------- SSH
  var SH = { sub: 'status', data: null, form: {}, near: null, tabs: [['status', 'sshStatus', 'sshTabStatus'], ['hardening', 'sshHard', 'sshTabHard'], ['keys', 'sshKeys', 'sshTabKeys'], ['backups', 'sshBack', 'sshTabBack']] };
  async function sshLoad(keep) {
    var d = await api('ssh').catch(function () { return { status: 0, error: 'The Pi did not answer.' }; });
    if (d.status === 401) return;
    $('sshErr').textContent = '';
    if (d.status !== 200) { SH.data = null; ['sshStatus', 'sshHard', 'sshKeys', 'sshBack'].forEach(function (x) { $(x).textContent = ''; }); $('sshErr').appendChild(el('div', { cls: 'flash error', text: d.error || 'Couldn\u2019t read the SSH settings.' })); return; }
    SH.data = d; SH.at = Date.now(); SH.checked = '';
    if (d.installed && !d.error) await sshNear();
    if (d.error) $('sshErr').appendChild(netAlertBox('bad', 'The SSH settings have a mistake in them', d.error + ' Restoring a backup can put it right.'));
    if (!d.installed) $('sshErr').appendChild(netAlertBox('info', 'The SSH server isn\u2019t installed', 'Install it in the Terminal with: sudo apt install openssh-server'));
    sshStatus(); if (!keep) SH.form = {}; sshHard(); sshKeys(); sshBacks();
  }
  $('sshRefresh').addEventListener('click', function () { sshLoad(true); });
  function netAlertBox(level, title, text) { return el('div', { cls: 'nalert set-alert ' + level }, [el('h4', {}, [el('i'), title]), el('p', { text: text })]); }
  // Who can reach SSH, from the same look at the network as Network > Open Ports: 'lan' when it's only your own network
  // (as far as the Pi can tell), 'out' when others can too, null when it isn't known
  async function sshNear() {
    var n = await api('net').catch(function () { return {}; });
    var ports = SH.data.ports.map(String), rows = (n.listen || []).filter(function (r) { return r.proto === 'tcp' && ports.indexOf(String(r.port)) >= 0; });
    SH.near = !rows.length ? null : rows.some(function (r) { return ['local', 'fw-local', 'lan', 'lan-fw', 'fw-ips', 'fw-rules'].indexOf(r.reach) < 0 || r.out; }) ? 'out' : 'lan';
  }
  function sshPwOn() { var d = SH.data, n = d.now || {}; return n.PasswordAuthentication === 'yes' || (n.KbdInteractiveAuthentication === 'yes' && d.pam); }
  // Keys that could get someone in now: how many, and the last time one did (as far as the Pi's log goes back)
  function sshKeyState() {
    var n = 0, used = null;
    SH.data.accounts.forEach(function (a) { if (a.ways.indexOf('key') >= 0) a.keys.forEach(function (k) { n++; if (k.used && (!used || k.used.t > used.t)) used = k.used; }); });
    return { n: n, used: used };
  }
  // Passwords for SSH, on or off in one step
  function sshPwCard() {
    var on = sshPwOn(), key = SH.data.accounts.some(function (a) { return a.ways.indexOf('key') >= 0; });
    var ks = sshKeyState(), sw = setCheck('Allow signing in with a password', on, !on ? 'Off: only a key gets in.' : 'On, so it can be guessed. ' + (SH.near === 'out' ? 'The firewall lets more than your own network reach SSH, and on the internet programs try passwords all day. ' : '') +
      (ks.used ? 'Your key works, so you can turn this off.' : ks.n ? 'Sign in with your key once, then turn this off.' : ''));
    if (on && !key) sw.box.disabled = true;
    sw.box.addEventListener('change', async function () {
      var off = !sw.box.checked; sw.box.checked = off; sw.box.disabled = true;      // (shows how it is until it's really changed)
      if (!off || await ask({ title: 'Turn off passwords for SSH?', input: false, ok: 'Turn off', text: 'From then on only a key gets in over SSH. If something goes wrong, turn it back on here: this page keeps working with its own password. Connections that are open stay open.' })) {
        var r = await sshDo('ssh/apply', { set: off ? { PasswordAuthentication: 'no', KbdInteractiveAuthentication: 'no' } : { PasswordAuthentication: 'yes', KbdInteractiveAuthentication: null } }, 'Changing the SSH settings');
        if (r) { flash('ok', off ? 'SSH takes keys only now.' : 'SSH takes passwords again.'); await sshLoad(true); return; }
      }
      sw.box.disabled = false;
    });
    var card = setCard('Passwords', [sw, on && !key ? el('p', { cls: 'muted' }, ['To turn this off, an account needs a key first. ', SH.sub === 'keys' ? null : el('a', { href: '#ssh/keys', text: 'Make or add one under Keys.' })]) : null],
      'This is about SSH only: signing in to Pi-Manager and sudo aren\u2019t affected. A backup of the SSH settings is made before each change.');
    card.classList.add('ssh-pw'); return card;
  }
  function sshHasKey() { return SH.data.accounts.some(function (a) { return a.keys.length && !a.root; }); }
  // {setting: [recommended value, why]}: what "Use the recommended settings" fills in
  function sshRec() {
    var key = sshHasKey(), r = { PermitRootLogin: 'no', PermitEmptyPasswords: 'no', PubkeyAuthentication: 'yes', MaxAuthTries: 4, LoginGraceTime: 30, X11Forwarding: 'no', ClientAliveInterval: 300, ClientAliveCountMax: 2 };
    if (key) { r.PasswordAuthentication = 'no'; r.KbdInteractiveAuthentication = 'no'; }
    return r;
  }
  function sshStatus() {
    var d = SH.data, n = d.now || {}, u = d.unit, box = $('sshStatus'); box.textContent = '';
    if (!d.installed || d.error) return;
    var ck = el('ul', { cls: 'checks' });
    function line(cls, t) { ck.appendChild(el('li', { cls: cls }, [el('i'), el('span', { text: t })])); }
    var pw = sshPwOn(), cr = d.crypto || {};
    line(n.PermitRootLogin === 'yes' ? 'warning' : 'good', n.PermitRootLogin === 'yes' ? 'root can sign in, with a password too' : n.PermitRootLogin === 'no' ? 'root can\u2019t sign in' : 'root can only sign in with a key');
    line(pw ? 'warning' : 'good', pw ? 'Signing in with a password is on, so it can be guessed. A key can\u2019t.' : 'Only a key gets you in, so there is no password to guess');
    var ks = sshKeyState();
    if (n.PubkeyAuthentication === 'no') line('warning', 'Signing in with a key is off');
    else if (!ks.n) line('warning', 'Keys are on, but no account has one that can sign in');
    else if (!ks.used) line('warning', 'Keys are on, but none has been used to sign in yet, as far as the Pi\u2019s log goes back');
    else line('good', 'Keys are on. One was last used ' + fullTime(ks.used.t) + '.');
    if (cr.kex === 'on') line('good', 'Post-quantum encryption is on (' + cr.with + '). It\u2019s used whenever your SSH app can do it too.');
    else if (cr.kex === 'off') line('warning', 'This SSH can do post-quantum encryption, but KexAlgorithms in its configuration leaves it out');
    else line('', 'This version of SSH can\u2019t do post-quantum encryption yet (OpenSSH 9.0 and newer can)');
    if (n.PermitEmptyPasswords === 'yes') line('critical', 'Accounts without a password can sign in');
    line(n.MaxAuthTries > 6 ? 'warning' : 'good', n.MaxAuthTries + ' tries before the connection is closed');
    line(n.X11Forwarding === 'yes' ? 'warning' : 'good', n.X11Forwarding === 'yes' ? 'Programs with windows can be shown on the other computer (X11 forwarding). Rarely needed.' : 'X11 forwarding is off');
    if (!n.ClientAliveInterval) line('warning', 'A connection that went quiet is never closed');
    var todo = ck.querySelectorAll('.warning,.critical').length;
    box.appendChild(setCard('SSH server', [kvList([['State', el('span', { cls: 'chip ' + (u && u.active ? 'good' : 'idle') }, [el('i'), !u ? 'Unknown' : u.active ? 'On' : 'Off'])],
      ['Starts with the Pi', u ? (u.enabled ? 'yes' : 'no') : null], ['Port', d.ports.join(', ')],
      ['Changed by Pi-Manager', Object.keys(d.managed).length ? Object.keys(d.managed).map(function (k) { return d.names[k] || k; }).join(', ') : 'nothing yet']])]));
    box.appendChild(setCard('How it\u2019s protected', [ck, todo ? el('p', {}, [el('a', { href: '#ssh/hardening', cls: 'btn small', text: 'Go to Hardening' })]) : null]));
    box.appendChild(sshPwCard());
    var who = el('div', { cls: 'set-list' });
    d.accounts.forEach(function (a) {
      who.appendChild(el('div', { cls: 'set-row' }, [el('div', { cls: 'set-main' }, [el('b', { text: a.name }),
        el('small', { cls: 'muted', text: a.ways.length ? 'Can sign in with ' + a.ways.map(function (w) { return w === 'key' ? 'a key' : 'a password'; }).join(' or ') : 'Can\u2019t sign in over SSH' })])]));
    });
    box.appendChild(setCard('Who can sign in', [who], 'The Linux accounts on the Pi, and how each could sign in over SSH with the settings as they are now. Pi-Manager\u2019s own users aren\u2019t Linux accounts.'));
    if (d.host && d.host.length) box.appendChild(setCard('The Pi\u2019s own fingerprints', [kvList(d.host.map(function (h) { return [h.type, h.fp, 'mono']; }))],
      'The first time you connect, SSH shows a fingerprint and asks whether to trust it. If it\u2019s one of these, you\u2019re really talking to this Pi.'));
  }
  var SSH_TXT = {
    PermitRootLogin: ['Whether the root account can sign in directly. Most attacks try root first. You can still use sudo after signing in as yourself.', [['no', 'No'], ['prohibit-password', 'Only with a key'], ['yes', 'Yes']]],
    PasswordAuthentication: ['Passwords can be guessed by programs that try all day. Turn this off once your key works (Keys tab): then only the key gets in.', [['no', 'Off'], ['yes', 'On']]],
    KbdInteractiveAuthentication: ['Another way a password is asked for, through the system\u2019s sign-in modules (PAM). If this stays on, passwords can still work with the setting above off. Leave it on if you use one-time codes.', [['no', 'Off'], ['yes', 'On']]],
    PubkeyAuthentication: ['Signing in with a key file instead of a password. It should stay on.', [['yes', 'On'], ['no', 'Off']]],
    PermitEmptyPasswords: ['Whether an account that has no password can sign in without one. Never a good idea.', [['no', 'No'], ['yes', 'Yes']]],
    MaxAuthTries: ['How many wrong tries one connection gets before it\u2019s closed. With several keys on your computer each one counts as a try, so don\u2019t go below 3.', 1, 20],
    LoginGraceTime: ['How long someone may take to sign in before the connection is closed.', 10, 600],
    X11Forwarding: ['Shows programs with windows from the Pi on the computer you connect from. Leave it off unless you use that.', [['no', 'Off'], ['yes', 'On']]],
    AllowTcpForwarding: ['Lets a connection carry other traffic, like reaching a website on the Pi through SSH. VS Code\u2019s Remote SSH needs it, so turning it off isn\u2019t part of the recommended settings.', [['yes', 'On'], ['no', 'Off']]],
    AllowAgentForwarding: ['Lets you use the keys of your own computer from the Pi, to go on to another machine.', [['yes', 'On'], ['no', 'Off']]],
    ClientAliveInterval: ['After this many quiet seconds the Pi asks whether you\u2019re still there. 0 never asks.', 0, 3600],
    ClientAliveCountMax: ['After this many questions without an answer the connection is closed. A connection that\u2019s only idle answers by itself and stays open.', 0, 20],
    AllowUsers: ['When there are names here, only those accounts can sign in. Separate them with spaces. Empty means every account that has a password or a key.']
  };
  function sshSame(k, a, b) { return k === 'AllowUsers' ? [].concat(a || []).slice().sort().join(' ') === [].concat(b || []).slice().sort().join(' ') : String(a) === String(b); }
  function sshChanged() { return Object.keys(SH.form).filter(function (k) { return SH.data && SH.data.now && !sshSame(k, SH.form[k], SH.data.now[k]); }); }
  function sshWord(k, v) {            // as the lists on the page say it
    if (k === 'AllowUsers') return [].concat(v || []).join(' ') || 'everyone';
    var o = Array.isArray(SSH_TXT[k][1]) && SSH_TXT[k][1].filter(function (x) { return x[0] === v; })[0];
    return o ? o[1] : String(v);
  }
  // Under the settings, before you apply them: every change, and the file as Pi-Manager will write it. The Pi works the text out
  // with the code that writes it, so it's the same
  var pendN = 0;
  function sshPend(box, c) {
    var n = ++pendN, d = SH.data; box.hidden = !c.length;
    if (!c.length) { box.textContent = ''; return; }
    var ul = el('ul', {}, sshItems().map(function (x) { return el('li', {}, [el('b', { text: x[0] }), ': ' + x[1]]); }));
    var old = box.querySelector('.ssh-lines'), lines = old || el('div', { cls: 'ssh-lines', role: 'status' });
    box.textContent = ''; box.appendChild(el('h4', { text: 'What will change' })); box.appendChild(ul); box.appendChild(lines);
    setTimeout(async function () {
      if (n !== pendN) return;
      var set = {}; c.forEach(function (k) { set[k] = SH.form[k]; });
      var r = await api('ssh/preview', { set: set }, { quiet: true, timeout: 20000 });
      if (n !== pendN) return;
      lines.textContent = '';
      if (r.status !== 200) { lines.appendChild(el('p', { cls: 'set-err', text: r.error || 'Couldn\u2019t work out the lines.' })); return; }
      var a = r.old.split('\n').filter(Boolean), b = r.new.split('\n').filter(Boolean), pre = el('div', { cls: 'set-pre ssh-diff' });
      function row(t, cls, mark) { pre.appendChild(el('div', { cls: cls }, [el('span', { cls: 'm', text: mark }), t])); }
      var del = a.filter(function (x) { return b.indexOf(x) < 0; });
      function drop(name) { del = del.filter(function (x) { if (name && x.split(' ')[0] !== name) return true; row(x, 'del', '\u2212 '); return false; }); }
      b.forEach(function (x) { if (a.indexOf(x) >= 0) { row(x, '', '  '); return; } drop(x.split(' ')[0]); row(x, 'add', '+ '); });      // old above new
      drop();
      lines.appendChild(el('p', { cls: 'muted' }, [r.new ? 'Pi-Manager writes this to ' : 'Nothing of Pi-Manager\u2019s is left then, so it deletes ', el('code', { text: r.file }), a.length ? '. + is new, \u2212 goes away.' : r.new ? '. The file is new.' : '.']));
      lines.appendChild(pre);
      if (r.mainAdd) {
        lines.appendChild(el('p', { cls: 'muted' }, ['And these lines at the top of ', el('code', { text: r.main }), ', which doesn\u2019t read that file yet:']));
        lines.appendChild(el('div', { cls: 'set-pre ssh-diff' }, r.mainAdd.split('\n').map(function (x) { return el('div', { cls: 'add' }, [el('span', { cls: 'm', text: '+ ' }), x]); })));
      }
    }, 200);
  }
  function sshHard() {
    var d = SH.data, box = $('sshHard'); box.textContent = '';
    if (!d.installed || d.error) return;
    var rec = sshRec(), list = el('div', { cls: 'set-opts' }), pend = el('div', { cls: 'ssh-pend' });
    function paint() {
      var c = sshChanged();
      Array.prototype.forEach.call(list.children, function (r) { r.classList.toggle('changed', c.indexOf(r.dataset.k) >= 0); });
      sshPend(pend, c); barPaint();
    }
    Object.keys(SSH_TXT).forEach(function (k) {
      var t = SSH_TXT[k], v = SH.form[k] !== undefined ? SH.form[k] : d.now[k], ctl;
      if (Array.isArray(t[1])) { ctl = setPick(t[1], v, d.names[k]); ctl.sel.addEventListener('change', function () { SH.form[k] = ctl.sel.value; paint(); }); }
      else if (k === 'AllowUsers') {
        ctl = el('input', { type: 'text', value: [].concat(v || []).join(' '), placeholder: 'Everyone', autocapitalize: 'none', spellcheck: false });
        ctl.addEventListener('input', function () { SH.form[k] = ctl.value.trim().split(/[\s,]+/).filter(Boolean); paint(); });
      } else {
        ctl = el('input', { type: 'number', min: t[1], max: t[2], step: 1, value: v }); ctl.inputMode = 'numeric';
        ctl.addEventListener('input', function () { SH.form[k] = ctl.value === '' ? d.now[k] : Math.round(+ctl.value); paint(); });
      }
      if (ctl.tagName === 'INPUT') ctl.setAttribute('aria-label', d.names[k]);
      var good = rec[k] === undefined || sshSame(k, rec[k], d.now[k]) || (k === 'MaxAuthTries' && d.now[k] <= rec[k] && d.now[k] >= 3) || (k === 'LoginGraceTime' && d.now[k] <= rec[k]);
      var word = rec[k] === undefined ? '' : Array.isArray(t[1]) ? t[1].filter(function (o) { return o[0] === rec[k]; })[0][1] : rec[k];
      var row = el('div', { cls: 'set-opt' }, [el('div', { cls: 'set-main' }, [el('div', {}, [el('b', { text: d.names[k] }), infoBtn(t[0], d.names[k])]),
        el('small', { cls: 'muted', text: good ? (rec[k] === undefined ? 'Your choice' : 'As recommended') : 'Recommended: ' + word })]), ctl]);
      row.dataset.k = k; list.appendChild(row);
    });
    var recBtn = setBtn('Use the recommended settings', function () {
      Object.keys(rec).forEach(function (k) { if (!((k === 'MaxAuthTries' && d.now[k] <= rec[k] && d.now[k] >= 3) || (k === 'LoginGraceTime' && d.now[k] <= rec[k]))) SH.form[k] = rec[k]; });
      sshHard();
    });
    box.appendChild(setCard('Hardening', [
      sshHasKey() ? null : el('p', { cls: 'muted', text: 'There is no SSH key on the Pi yet, so the recommended settings leave signing in with a password on. Add your key under Keys first, then come back to turn passwords off.' }),
      list, pend, Object.keys(d.managed).length ? el('p', {}, [setBtn('Take back all of Pi-Manager\u2019s SSH settings\u2026', sshReset)]) : null],
      'Nothing changes until you press Apply changes and confirm. A backup is made first, the SSH server checks the new settings, and if anything is wrong they\u2019re taken back. Connections that are open now stay open, so keep one open while you try a new one.\nPi-Manager writes its settings in a file of its own, /etc/ssh/sshd_config.d/00-pi-manager.conf, and leaves your main file alone. Only if that one doesn\u2019t read the folder yet, it gets one line at the top, which is shown here before you apply the changes.', recBtn));
    paint();
  }
  // A change that would lock an account out comes back with its name: ask, then send it again
  // these decide who gets in, so they take the admin password every time (the Pi insists too)
  var SSH_EACH = { 'ssh/key/make': 1, 'ssh/key/add': 1, 'ssh/key/delete': 1, 'ssh/apply': 1, 'ssh/reset': 1, 'ssh/backup/restore': 1 };
  async function sshDo(ep, body, what) {
    var each = !!SSH_EACH[ep] || (ep === 'ssh/key/done' && !!body.drop);
    if (!(await needAdmin(what, each))) return null;
    var b = {}; for (var k in body) b[k] = body[k];
    var r = await api(ep, b, { timeout: 150000 });
    while (r.status === 409 && ((r.untried && !b.untried) || (r.lost && !b.sure))) {
      if (!(await ask({ title: r.untried ? 'Your key hasn\u2019t been tried yet' : 'This locks someone out', input: false, danger: true, ok: 'Do it anyway', text: W(r.error) }))) return null;
      if (!(ONCE.on && adminLeft()) && !(await needAdmin(what, each))) return null;       // (still unlocked for this one)
      if (r.untried) b.untried = true; else b.sure = true;
      r = await api(ep, b, { timeout: 150000 });
    }
    if (r.status !== 200) { if (r.status !== 401) errorFlash(r); return null; }
    return r;
  }
  async function sshSave() {
    var c = sshChanged(), d = SH.data, set = {}; if (!c.length) return true;
    var bad = c.filter(function (k) { var t = SSH_TXT[k]; return typeof t[1] === 'number' && !(SH.form[k] >= t[1] && SH.form[k] <= t[2]); })[0];
    if (bad) { flash('error', d.names[bad] + ' has to be from ' + SSH_TXT[bad][1] + ' to ' + SSH_TXT[bad][2] + '.'); return false; }
    c.forEach(function (k) { set[k] = SH.form[k]; });
    var v = function (k) { return set[k] !== undefined ? set[k] : d.now[k]; }, notes = [];
    if (set.PasswordAuthentication === 'no') notes.push(W('Passwords stop working for SSH.') + ' Make sure you can sign in with your key before you close the connection you have.');
    if (set.PasswordAuthentication === 'no' && v('KbdInteractiveAuthentication') === 'yes' && d.pam) notes.push('\u201c' + d.names.KbdInteractiveAuthentication + '\u201d is still on, so a password can still be asked for that way.');
    if (set.PermitRootLogin === 'yes') notes.push(W('root can sign in with a password: the first account attackers try.'));
    if (set.PermitEmptyPasswords === 'yes') notes.push(W('Accounts without a password can sign in without one.'));
    if (!(await ask({ title: 'Apply ' + (c.length === 1 ? 'this SSH change' : 'these ' + c.length + ' SSH changes') + '?', input: false, ok: 'Apply changes', pre: sshItems().map(function (x) { return x.join(': '); }).join('\n'),
      text: (notes.length ? notes.join(' ') + ' ' : '') + 'A backup of the settings is made first.' }))) return false;
    var r = await sshDo('ssh/apply', { set: set }, 'Changing the SSH settings');
    if (!r) return false;
    flash('ok', 'SSH settings changed. ' + (r.message || '')); SH.form = {}; await sshLoad(); return true;
  }
  function sshItems() { return sshChanged().map(function (k) { return [SH.data.names[k], sshWord(k, SH.data.now[k]) + ' \u2192 ' + sshWord(k, SH.form[k])]; }); }
  UNSAVED.push({ name: 'SSH', count: function () { return sshChanged().length; }, items: sshItems, save: sshSave, discard: function () { SH.form = {}; if (SH.data) sshHard(); },
    keeps: function (h) { return h.indexOf('#ssh') === 0; } });
  async function sshReset() {
    var k = Object.keys(SH.data.managed);
    if (!(await ask({ title: 'Take back Pi-Manager\u2019s SSH settings?', input: false, ok: 'Take them back', text: 'These go back to what the rest of the SSH configuration says: ' + k.map(function (x) { return SH.data.names[x] || x; }).join(', ') + '. Pi-Manager deletes its file /etc/ssh/sshd_config.d/00-pi-manager.conf. A backup is made first.' }))) return;
    var r = await sshDo('ssh/reset', {}, 'Changing the SSH settings');
    if (r) { flash('ok', 'Pi-Manager\u2019s SSH settings are gone. ' + (r.message || '')); sshLoad(); }
  }
  function sshKeys() {
    var d = SH.data, box = $('sshKeys'); box.textContent = '';
    if (!d.installed || d.error) return;
    (d.fresh || []).forEach(function (f) { box.appendChild(sshFreshCard(f)); });
    d.accounts.forEach(function (a) {
      if (!a.keys.length) return;
      var ul = el('div', { cls: 'set-list' });
      a.keys.forEach(function (k) {
        ul.appendChild(el('div', { cls: 'set-row' }, [el('div', { cls: 'set-main' }, [el('b', { text: k.comment || 'No name' }), el('small', { cls: 'muted', text: k.type.replace(/^ssh-/, '') + (k.bits ? ', ' + k.bits + ' bits' : '') + (k.opts ? ', with limits set in the file' : '') }),
          el('small', { cls: 'muted mono', text: k.fp }), sshUsedEl(a.name, k),
          el('div', { cls: 'btn-row' }, [sshCheckBtn(), sshViewBtn(k), setBtn('Remove\u2026', function () { sshKeyDel(a, k); })])])]));
      });
      box.appendChild(setCard('Keys of ' + a.name, [ul, el('p', { cls: 'muted', text: 'Check if used looks in the Pi\u2019s SSH log for a sign-in with that key, so sign in with it once first.' })]));
    });
    if (!box.firstChild) box.appendChild(netAlertBox('info', 'No SSH keys yet', 'Everyone who signs in over SSH uses a password now. With a key you can turn passwords off.'));
    if (d.crypto && d.crypto.kinds.length) box.appendChild(sshMakeCard());
    var who = setPick(d.accounts.map(function (a) { return [a.name, a.name]; }), (d.accounts.filter(function (a) { return !a.root; })[0] || d.accounts[0] || {}).name, 'Account');
    var ta = el('textarea', { rows: 4, spellcheck: false, placeholder: 'ecdsa-sha2-nistp384 AAAA\u2026 my phone', cls: 'mono' }); ta.setAttribute('autocapitalize', 'none');
    var saved = d.saved || [], known = saved.slice(), from;           // the saved ones, then others an account has
    d.accounts.forEach(function (a) { a.keys.forEach(function (k) { if (!k.opts && !known.some(function (x) { return x.fp === k.fp; })) known.push(k); }); });
    from = setPick([['', 'Paste a key']].concat(known.map(function (k) { return [k.fp, sshSavedName(k)]; })), '', 'Key to add');
    var taF = setField('Public key', ta);
    from.sel.addEventListener('change', function () { taF.hidden = !!from.sel.value; err.textContent = ''; });
    var err = el('div', { cls: 'set-err' }), go = setBtn('Add the key', async function () {
      err.textContent = '';
      if (from.sel.value) {
        var s = await sshDo('ssh/key/add', { user: who.sel.value, saved: from.sel.value }, 'Adding an SSH key');
        if (s) { flash('ok', 'Added the key' + (s.comment ? ' \u201c' + s.comment + '\u201d' : '') + ' to ' + who.sel.value + '. Whoever has its private half can sign in as ' + who.sel.value + ' now.'); sshLoad(true); }
        return;
      }
      if (/PRIVATE KEY/.test(ta.value)) { ta.value = ''; err.textContent = 'That was the private key: it stays on your computer and is never given to anyone. It wasn\u2019t sent anywhere. Paste the public one, from the file that ends in .pub.'; return; }
      if (!ta.value.trim()) { err.textContent = 'Paste the public key.'; return; }
      var r = await sshDo('ssh/key/add', { user: who.sel.value, key: ta.value.trim() }, 'Adding an SSH key');
      if (r) { ta.value = ''; flash('ok', 'Added the key' + (r.comment ? ' \u201c' + r.comment + '\u201d' : '') + '. Try signing in with it before you turn passwords off.'); sshLoad(true); }
    }, 'primary');
    box.appendChild(setCard('Add a key you have', [el('div', { cls: 'set-form' }, [setField('Account', who), known.length ? setField('Key', from, 'Paste one, or choose one the Pi has already.') : null, taF, err, go]),
      el('details', {}, [el('summary', { text: 'How do I make a key?' }), el('p', { cls: 'muted', text: 'On the computer you connect from, open a terminal (PowerShell on Windows) and run this. Press Enter for the file name, and choose a passphrase if you like:' }), el('pre', { cls: 'set-pre', text: 'ssh-keygen -t ecdsa -b 384' }),
        el('p', { cls: 'muted', text: 'Then show the public half and paste it here:' }), el('pre', { cls: 'set-pre', text: 'Linux and Mac:  cat ~/.ssh/id_ecdsa.pub\nWindows:        type $env:USERPROFILE\\.ssh\\id_ecdsa.pub' }), el('p', { cls: 'muted', text: 'SSH apps on a phone usually have a Keys page that makes one and copies its public half. If it asks, choose ECDSA with P-384, or Ed25519.' })])],
      'A key is a pair of files: the private half stays on your computer, the public half goes on the Pi. Whoever has the private half can sign in without a password.'));
    if (saved.length) box.appendChild(sshSavedCard(saved));
    box.appendChild(sshPwCard());
  }
  // The public halves of keys made on the Pi, kept under their names. Being on this list is separate from being on an account
  function sshSavedName(k) { return (k.comment || 'No name') + ' (' + (k.type === 'ecdsa-sha2-nistp384' ? 'P-384' : k.type === 'ssh-ed25519' ? 'Ed25519' : k.type === 'ssh-rsa' ? 'RSA' : 'post-quantum') + ')'; }
  function sshOn(fp) { return SH.data.accounts.filter(function (a) { return a.keys.some(function (k) { return k.fp === fp; }); }).map(function (a) { return a.name; }); }
  function sshSavedCard(saved) {
    var ul = el('div', { cls: 'set-list' });
    saved.forEach(function (k) {
      var on = sshOn(k.fp);
      ul.appendChild(el('div', { cls: 'set-row' }, [el('div', { cls: 'set-main' }, [el('b', { text: sshSavedName(k) }), el('small', { cls: 'muted', text: on.length ? 'Can sign in as ' + on.join(', ') : 'Not on any account, so it can\u2019t sign in' }),
        el('small', { cls: 'muted mono', text: k.fp }), k.t ? el('small', { cls: 'muted', text: 'Made ' + fullTime(k.t) }) : null,
        el('div', { cls: 'btn-row' }, [sshViewBtn(k), setBtn('Take off the list\u2026', async function () {
        if (!(await ask({ title: 'Take this key off the list?', input: false, ok: 'Take off the list', text: '\u201c' + (k.comment || k.fp) + '\u201d can\u2019t be chosen under Add a key any more. ' + (on.length
          ? 'It can still sign in as ' + on.join(', ') + '. To stop that, use Remove under Keys of ' + on[0] + '.' : 'Nobody\u2019s access changes, as it isn\u2019t on any account.') }))) return;
        var r = await sshDo('ssh/key/forget', { fp: k.fp }, 'Changing the saved SSH keys');
        if (r) { flash('ok', 'Took the key off the list.'); sshLoad(true); }
      })])])]));
    });
    return setCard('Saved keys', [ul], 'Public halves of the keys made on this Pi, so you can add one to another account or add it back. Only an account that has the key lets it in: this list alone doesn\u2019t. The private halves aren\u2019t kept.');
  }
  function sshUsedTxt(k) { return k.used ? 'Last used ' + fullTime(k.used.t) + ' from ' + k.used.ip : 'Not used yet, as far as the Pi\u2019s log goes back'; }
  // The Pi's log says which key signed in, so this works for every key, with or without its private half on the Pi.
  // Looked up again in place: nothing typed on this page is lost
  function sshUsedEl(user, k) {
    var e = el('small', { cls: 'muted' });
    e.paint = function () { e.textContent = sshUsedTxt(k) + (SH.checked ? '. Checked at ' + SH.checked : ''); };
    e.setAttribute('role', 'status'); e.className += ' ssh-used'; e.paint(); return e;
  }
  function sshCheckBtn() {
    var b = setBtn('Check if used', async function () {
      b.disabled = true;
      var d = await api('ssh', undefined, { timeout: 60000 }).catch(function () { return { status: 0, error: 'The Pi did not answer.' }; });
      b.disabled = false;
      if (d.status !== 200) { if (d.status !== 401) errorFlash(d); return; }
      if (!SH.data) return;
      SH.data.accounts.forEach(function (a) {
        var x = (d.accounts || []).filter(function (y) { return y.name === a.name; })[0];
        a.keys.forEach(function (k) { var y = x && x.keys.filter(function (z) { return z.fp === k.fp; })[0]; if (y) k.used = y.used; });
      });
      SH.checked = new Date().toTimeString().slice(0, 8);
      Array.prototype.forEach.call(document.querySelectorAll('#sshKeys .ssh-used'), function (e) { e.paint(); });
      sshStatus(); var p = $('sshKeys').querySelector('.ssh-pw'); if (p) p.replaceWith(sshPwCard());
    });
    return b;
  }
  // A key pair made on the Pi: the public half goes to the account, the private half is saved from here and then deleted there
  var SSH_KIND = { p384: 'ECDSA P-384 (recommended)', pq: 'Post-quantum: ML-DSA with Ed25519', ed25519: 'Ed25519', rsa: 'RSA, 4096 bits (older apps)' };
  function sshMakeCard() {
    var d = SH.data, who = setPick(d.accounts.map(function (a) { return [a.name, a.name]; }), (d.accounts.filter(function (a) { return !a.root; })[0] || d.accounts[0] || {}).name, 'Account');
    var name = el('input', { type: 'text', maxLength: 60, placeholder: 'My phone', autocomplete: 'off' }), kind = setPick(d.crypto.kinds.map(function (k) { return [k, SSH_KIND[k] || k]; }), d.crypto.kinds[0], 'Kind of key');
    var ph = setPw('new-password', 'passphrase'), err = el('div', { cls: 'set-err' });
    var go = setBtn('Make the key', async function () {
      err.textContent = '';
      if (ph.value && ph.value.length < 5) { err.textContent = 'A passphrase needs at least 5 characters. Leave it empty for none.'; return; }
      if (/^ | $/.test(ph.value) && !(await ask({ title: 'Keep the space?', input: false, ok: 'Keep it', text: 'The passphrase starts or ends with a space. That works, but the space is part of it, so your SSH app needs it too.' }))) return;
      go.disabled = true;
      var r = await sshDo('ssh/key/make', { user: who.sel.value, kind: kind.sel.value, label: name.value.trim(), phrase: ph.value }, 'Making an SSH key');
      go.disabled = false;
      if (!r) return;
      ph.value = ''; flash('ok', 'Made the key. Save its private half now, at the top of this page.');
      await sshLoad(true); if (S.view === 'ssh') window.scrollTo(0, 0);
    }, 'primary');
    return setCard('Make a key', [el('div', { cls: 'set-form' }, [setField('Account', who), setField('Name', name, 'So you know later which device has it.'), setField('Kind', kind,
      d.crypto.kinds.indexOf('pq') >= 0 ? 'The post-quantum kind only works if your SSH app knows it too.' : 'Post-quantum keys need a newer OpenSSH than this Pi has, and show up here by themselves once it has one.' + (d.crypto.kex === 'on' ? ' The connection is post-quantum already when your app can do it too.' : '')),
      setField('Passphrase (optional)', ph, '5 to 200 characters. All symbols and spaces are fine, it\u2019s used exactly as you enter it. Not needed if your app protects its keys, as most do on a phone.'), err, go])],
      'Makes a pair of files on the Pi. The public half goes to the account you choose. You download the private half, put it in your SSH app, and then delete it from the Pi. Until then it\u2019s only in the Pi\u2019s memory: Pi-Manager never saves it to a drive.\nThe Pi deletes it by itself after ' + minSec(d.keep) + '. You can change that time in Settings, under Session and Display.');
  }
  function dlNow(href, name) { var a = el('a', { href: href, download: name }); document.body.appendChild(a); a.click(); a.remove(); }
  function sshPubBtn(k) { return setBtn('Download public key', function () { sshPubGet(k); }); }
  function sshPubGet(k) { dlNow('api/ssh/key/public?fp=' + encodeURIComponent(k.fp), k.file + '-public'); }
  function sshViewBtn(k) {
    return setBtn('View public key', async function () {
      var a = await ask({ title: 'Public key: ' + (k.comment || 'no name'), input: false, pre: k.pub, ok: 'Copy', alt: 'Download', cancel: 'Close',
        text: 'It\u2019s safe to share: it only lets the matching private key in where you add it.' + (k.opts ? ' This account also has limits set for it, which aren\u2019t part of the key.' : '') });
      if (a === 'alt') { sshPubGet(k); return; }
      if (a !== true) return;
      try { await navigator.clipboard.writeText(k.pub); flash('ok', 'Copied the public key.'); }
      catch (e) { flash('error', 'The browser didn\u2019t allow copying. Select the key and copy it, or download it.'); }
    });
  }
  function minSec(s) {
    var m = Math.floor(s / 60), r = s % 60;
    return [m ? m + (m === 1 ? ' minute' : ' minutes') : '', r || !m ? r + (r === 1 ? ' second' : ' seconds') : ''].filter(Boolean).join(' ');
  }
  // How long the Pi still has a new private key. It says how many seconds are left, and the page counts on from there
  function sshLeft(f) { return Math.max(0, Math.round(f.left - (Date.now() - SH.at) / 1000)); }
  function sshClock(f, gone) {
    var t = el('b', { cls: 'ssh-left' }), iv = setInterval(tick, 1000);
    t.setAttribute('role', 'timer');
    function tick() {
      var s = sshLeft(f), out = !s;
      if (iv && !document.body.contains(t) && started) { clearInterval(iv); return; }
      var h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60;
      t.textContent = (h ? h + ':' + ('0' + m).slice(-2) : m) + ':' + ('0' + s % 60).slice(-2); t.classList.toggle('soon', s < Math.min(300, f.keep / 4));
      if (out) { clearInterval(iv); gone(); }
      started = true;
    }
    var started = false; tick(); return t;
  }
  // back on the page, after the phone was locked for example: ask the Pi how long it is now
  document.addEventListener('visibilitychange', async function () {
    if (document.hidden || S.view !== 'ssh' || !SH.data || !(SH.data.fresh || []).length) return;
    var d = await api('ssh', undefined, { quiet: true }).catch(function () { return {}; });
    if (d.status !== 200 || !SH.data) return;
    SH.at = Date.now();
    SH.data.fresh.forEach(function (f) { var x = (d.fresh || []).filter(function (y) { return y.id === f.id; })[0]; f.left = x ? x.left : 0; });
  });
  function sshFreshCard(f) {
    var acc = SH.data.accounts.filter(function (a) { return a.name === f.user; })[0], k = acc && acc.keys.filter(function (x) { return x.fp === f.fp; })[0], port = SH.data.ports[0] || '22';
    var get = 'api/ssh/key/get?id=' + encodeURIComponent(f.id);
    var dl = setBtn('Download private key', async function () {
      if (!(await needAdmin('Downloading the private key', true))) return;
      dlNow(get, f.file + '-private');
    }, 'primary');
    var cp = setBtn('Copy private key', async function () {
      if (!(await needAdmin('Copying the private key', true))) return;
      var r = await fetch(get, { credentials: 'same-origin' }).catch(function () { return null; }), key = r && r.ok ? await r.text() : '';
      if (!key) { flash('error', 'Couldn\u2019t get the private key.'); return; }
      for (var i = 0; ; i++) {
        try { await navigator.clipboard.writeText(key); flash('ok', 'Copied the private key. Paste it in your SSH app, then copy something else so it doesn\u2019t stay on the clipboard.'); return; }
        catch (e) { if (i) { flash('error', 'The browser didn\u2019t allow copying. Download the key instead.'); return; } }
        // iPhones only allow it right after a press
        if ((await ask({ title: 'Copy the private key', input: false, ok: 'Copy', text: 'The key is ready. Press Copy to put it on the clipboard.' })) !== true) return;
      }
    });
    var done = setBtn('It\u2019s saved, delete it from the Pi', async function () {
      if (!(await ask({ title: 'Delete the private key from the Pi?', input: false, danger: true, ok: 'Delete', text: W('It can\u2019t be downloaded again.') + (k && k.used ? ' It has been used to sign in, so it works.' : ' Check first that your SSH app opened it, best by signing in with it once.') + ' The public half stays, so the key keeps working.' }))) return;
      var r = await sshDo('ssh/key/done', { id: f.id }, 'Deleting the private key');
      if (r) { flash('ok', 'The private key is gone from the Pi.'); sshLoad(true); }
    });
    var drop = setBtn('I don\u2019t want this key', async function () {
      var oth = sshOn(f.fp).filter(function (n) { return n !== f.user; });      // added to another account since
      if (!(await ask({ title: 'Remove this key again?', input: false, danger: true, ok: 'Remove', text: oth.length ? 'The private half is deleted from the Pi, and the public half is taken off ' + f.user + '. It can still sign in as ' + oth.join(', ') + ': use Remove there too.' : 'Both halves are deleted from the Pi, so nobody can sign in with it.' }))) return;
      var r = await sshDo('ssh/key/done', { id: f.id, drop: true }, 'Removing the key');
      if (r) { flash('ok', 'Removed the key.'); sshLoad(true); }
    });
    var chip = el('span', { cls: 'ssh-used' });
    chip.paint = function () { var on = k && k.used; chip.className = 'chip ssh-used ' + (on ? 'good' : 'idle'); chip.textContent = ''; chip.appendChild(el('i')); chip.appendChild(document.createTextNode(on ? 'It works' : 'Not used yet')); };
    chip.paint();
    var clock = sshClock(f, function () {
      if (card) card.replaceWith(netAlertBox('info', 'The private key of \u201c' + (f.comment || f.user) + '\u201d is gone from the Pi', 'The key keeps working if your SSH app has it. If not, remove it below and make a new one.'));
    }), card;
    card = setCard('Save your new key: ' + (f.comment || f.user), [el('ol', { cls: 'ssh-steps' }, [
      el('li', {}, [el('b', { text: 'Save the key' }), el('p', { cls: 'ssh-timer' }, ['The Pi deletes its copy of the private key in ', clock, '. After that it can\u2019t be downloaded or brought back, so save it before then.']), el('p', { cls: 'muted', text: 'Your SSH app needs the private half: \u201c' + f.file + '-private\u201d, in Files on an iPhone. Or copy it and paste it in the app.' }), el('div', { cls: 'btn-row' }, [dl, cp]),
        el('p', { cls: 'muted', text: 'The public half is on the Pi already and stays under Saved keys. Download it too if you want it for other computers.' }), el('div', { cls: 'btn-row' }, [sshPubBtn(f), sshViewBtn(f)])]),
      el('li', {}, [el('b', { text: 'Try it' }), el('p', { cls: 'muted' }, ['Import it in your SSH app and connect to ', el('code', { text: location.hostname }), ', port ' + port + ', as ', el('code', { text: f.user }), '. Then press Check if used: it looks in the Pi\u2019s SSH log for a sign-in with this key.']),
        el('p', {}, [chip, ' ', k ? sshCheckBtn() : null])]),
      el('li', {}, [el('b', { text: 'Delete it from the Pi' }), el('p', { cls: 'muted', text: 'Do it now if you don\u2019t want to wait for the countdown. The private key is only in the Pi\u2019s memory, so it\u2019s also gone when the Pi or Pi-Manager restarts.' }), el('div', { cls: 'btn-row' }, [done, drop])])])]);
    return card;
  }
  async function sshKeyDel(a, k) {
    if (!(await ask({ title: 'Remove this key from ' + a.name + '?', input: false, danger: true, ok: 'Remove', text: W('Whoever uses \u201c' + (k.comment || k.fp) + '\u201d can\u2019t sign in with it any more.') + ' The key itself stays on their computer.' + ((SH.data.saved || []).some(function (x) { return x.fp === k.fp; }) ? ' It stays under Saved keys too, so you can add it back.' : '') }))) return;
    var r = await sshDo('ssh/key/delete', { user: a.name, fp: k.fp }, 'Removing an SSH key');
    if (r) { flash('ok', 'Removed the key.'); sshLoad(true); }
  }
  var SSH_WHY = { 'before-change': 'Made before a change', 'before-restore': 'Made before a restore' };
  function sshBacks() {
    var d = SH.data, box = $('sshBack'); box.textContent = '';
    var ul = el('div', { cls: 'set-list' });
    d.backups.forEach(function (b) {
      var mb = el('button', { type: 'button', cls: 'menubtn' }, [el('span', { cls: 'kebab' })]);
      mb.setAttribute('aria-haspopup', 'menu'); mb.setAttribute('aria-expanded', 'false'); mb.setAttribute('aria-label', 'Actions for the backup of ' + fullTime(b.t));
      mb.addEventListener('click', function (e) { e.stopPropagation(); openMenu(mb, fullTime(b.t), [
        { label: 'Restore\u2026', icon: 'backup', fn: function () { sshRestore(b); } },
        { label: 'Download', icon: 'download', hint: fmt(b.size), fn: async function () {
          if (!(await needAdmin('Downloading the SSH backup'))) return;
          var a = el('a', { href: 'api/ssh/backup/get?name=' + encodeURIComponent(b.name), download: b.name }); document.body.appendChild(a); a.click(); a.remove();
        } }, '-',
        { label: 'Delete\u2026', icon: 'trash', danger: true, fn: async function () {
          if (!(await ask({ title: 'Delete this backup?', input: false, danger: true, ok: 'Delete', text: fullTime(b.t) + '. ' + W('It can\u2019t be brought back.') }))) return;
          if (await sshDo('ssh/backup/delete', { name: b.name }, 'Deleting an SSH backup')) { flash('ok', 'Deleted the backup.'); sshLoad(true); }
        } }]); });
      ul.appendChild(el('div', { cls: 'set-row' }, [el('div', { cls: 'set-main' }, [el('b', { text: fullTime(b.t) }), el('small', { cls: 'muted', text: (SSH_WHY[b.why] || 'Made by you') + ' \u00b7 ' + fmt(b.size) })]), mb]));
    });
    if (!d.backups.length) ul.appendChild(el('span', { cls: 'empty-note', text: 'No backups yet. One is made before every change.' }));
    var mk = setBtn('Back up now', async function () { var r = await sshDo('ssh/backup/make', {}, 'Backing up the SSH settings'); if (r) { flash('ok', 'Backed up the SSH settings.'); sshLoad(true); } }, 'primary');
    mk.disabled = !d.installed;
    box.appendChild(setCard('Backups', [ul], 'Each one holds the settings in /etc/ssh (sshd_config, ssh_config and the .conf files in their .d folders), not the keys. They are on the Pi in /var/backups/pi-manager-ssh, readable by root only. The newest 30 are kept.', mk));
  }
  async function sshRestore(b) {
    if (!(await ask({ title: 'Restore these SSH settings?', input: false, ok: 'Restore', text: 'The SSH settings go back to how they were on ' + fullTime(b.t) + '. ' + W('Changes made since then are undone.') + ' How it is now is backed up first.' }))) return;
    var r = await sshDo('ssh/backup/restore', { name: b.name }, 'Restoring the SSH settings');
    if (r) { flash('ok', 'Restored the SSH settings. ' + (r.message || '')); sshLoad(); }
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
  var FSORT = { k: 'new', dirs: false }, FSORT_SHORT = { name: 'A\u2013Z', 'name-': 'Z\u2013A', 'new': 'Newest', old: 'Oldest', big: 'Largest', small: 'Smallest', type: 'Type' };
  // newest first unless you chose something else (until 2.28.0 it was A to Z, so that one isn't taken over from before)
  try { var fs_ = JSON.parse(localStorage.getItem('pfm.fsort2') || 'null'), fs1 = fs_ ? null : JSON.parse(localStorage.getItem('pfm.fsort') || 'null');
    if (fs1 && fs1.k !== 'name') fs_ = fs1;
    if (fs_ && FSORT_SHORT[fs_.k]) { FSORT.k = fs_.k; FSORT.dirs = fs_.dirs !== false; } } catch (x) {}
  function fsortSave() { try { localStorage.setItem('pfm.fsort2', JSON.stringify(FSORT)); } catch (x) {} }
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
  // want: the folder asked for last, bad: it didn't load, n: only the newest request counts
  var LS = { want: null, bad: false, n: 0 };
  function fSpin(on) { $('fRefresh').classList.toggle('busy', on); }
  // The Pi didn't answer: what was on the page stays, with a way to try again without loading the whole page
  function listFail(path, why) {
    LS.bad = true; S.editing = null;
    S.path = S.listed;                                        // actions go by what the rows show
    if (S.view !== 'files') setView('files');
    $('browse').classList.toggle('noload', S.path === null);
    crumbs(S.path === null ? path || '' : S.path);
    var old = S.path !== null, same = S.path === path, box = netAlertBox('bad', (same ? 'Couldn\u2019t refresh ' : 'Couldn\u2019t open ') + show(path || ''),
      (why || 'The Pi didn\u2019t answer.') + (!old ? '' : same ? ' The list may be out of date.' : ' You still see ' + show(S.path) + '.'));
    box.appendChild(setBtn('Try again', refreshFiles)); $('listErr').textContent = ''; $('listErr').appendChild(box);
  }
  // After a change to files: show it, unless you went to another page meanwhile (Files loads the folder again when you come back)
  function relist() { return S.view === 'files' ? list(S.path) : Promise.resolve(); }
  function refreshFiles() { return list(LS.want === null ? S.path || '' : LS.want); }
  $('fRefresh').addEventListener('click', refreshFiles);
  // back from a dropped connection: try by itself what didn't load
  function listBack() { if (LS.bad && S.view === 'files' && S.csrf && !document.hidden) refreshFiles(); }
  window.addEventListener('online', listBack);
  document.addEventListener('visibilitychange', listBack);
  // the address already says this folder (it didn't load the first time), so the browser wouldn't do anything
  $('browse').addEventListener('click', function (e) {
    var a = e.target.closest('a[href^="#"]');
    if (a && !e.ctrlKey && !e.metaKey && !e.shiftKey && a.getAttribute('href') === location.hash) { e.preventDefault(); route(); }
  });
  function list(path) {
    var n = ++LS.n; LS.want = path; fSpin(true);
    return api('list' + q(path) + hq(), undefined, { retry: 1, timeout: 45000 }).then(function (d) {
      if (n !== LS.n) return;
      fSpin(false);
      if (d.status === 401) return;
      if (d.status >= 500) { listFail(path, d.status === 500 && !/^Unexpected reply/.test(d.error || '') ? d.error : ''); return; }
      LS.bad = false; $('listErr').textContent = ''; $('browse').classList.remove('noload');
      if (d.status !== 200) { errorFlash(d); if (S.path === null || S.path === path) { if (path !== S.home && path) go(S.home); } else go(S.path); return; }
      if (S.listed !== d.path) S.sel.clear();
      S.path = d.path; S.listed = d.path; S.editing = null; setView('files'); crumbs(d.path);
      d.entries = sortEntries(d.entries);
      S.entries = d.entries.map(function (e) { return { name: e.name, type: e.type, lock: !!e.lock }; });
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
          nameCell = el('td', {}, [el('div', { cls: 'fname' }, [icon(e), e.type === 'file' ? dlLink(dl, e) : el('span', { cls: 'n', text: e.name })])]);
          sizeCell = el('td', { cls: 'num', text: fmt(e.size) });
          if (e.type === 'file') {
            mi.push(e.lock ? { label: 'Download', icon: 'download', hint: 'needs admin mode', fn: function () { dlLocked(dl, e.name); } }
              : { label: 'Download', icon: 'download', href: dl, hint: fmt(e.size) });
            if (!isZip(e.name)) mi.push({ label: 'Edit', icon: 'edit', href: '#edit/' + pathHash(p) });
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
          el('td', { cls: 'own' }, [el('span', { cls: 'own-l', text: 'Owner ' }), el('b', { text: e.owner }), el('span', { cls: 'own-s', text: ':' }), el('span', { cls: 'own-l', text: ' \u00b7 Group ' }), el('b', { text: e.group })]), acts].forEach(function (td) { tr.appendChild(td); });
        rows.appendChild(tr);
      });
      paintSel();
      $('foot').textContent = nd + ' folder' + (nd === 1 ? '' : 's') + ' · ' + nf + ' file' + (nf === 1 ? '' : 's') +
        (d.hidden ? ' · ' + d.hidden + ' hidden' : '') + ' · ' + fmt(d.free) + ' free on this disk';
    }, function () { if (n === LS.n) { fSpin(false); listFail(path); } });
  }
  function after(d, okMsg) { if (d.status === 200) flash('ok', okMsg); else if (d.status !== 401) errorFlash(d); return relist(); }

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
  async function moveItems(src, items, copy) {
    if (copy && !(await mayTake(src, items, 'Copying'))) return;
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
    var d = await get('sysinfo');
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
    var n0 = MV.n = (MV.n || 0) + 1, d = await get('list' + q(path) + hq());
    if (d.status === 401 || n0 !== MV.n) return;          // (another folder was tapped meanwhile)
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
    relist();
  });

  // ---------------------------------------------------------------- file info
  function day(t) { return new Date(t * 1000).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' }); }
  function infoWhen(t) { return t ? [when(t), el('small', { text: ago(t) })] : null; }
  async function openInfo(p) {
    var kv = $('infoKv'); kv.textContent = ''; $('infoNote').textContent = '';
    $('infoTitle').textContent = p.split('/').pop(); $('infoPath').textContent = '/' + p;
    kv.appendChild(el('dt', { text: 'Loading…' })); $('info').hidden = false;
    setTimeout(function () { $('infoClose').focus(); }, 30);
    var d = await get('info' + q(p));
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
      var a = await get('accounts');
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
    relist();
  });
  // A folder with a drive mounted in it isn't deleted (the Pi refuses it). Unmount is offered only where the Storage page would
  // unmount it too, and only when nothing outside this folder goes with it. -> the partitions, or null: the plain message then.
  async function mountedParts(d) {
    if (!d.mounted || !d.mounted.length || !S.mayAdmin || !S.adminAvailable) return null;
    var s = await api('storage', undefined, { quiet: true }).catch(function () { return {}; }), res = [];
    if (s.status !== 200) return null;
    for (var i = 0; i < d.mounted.length; i++) {
      var m = d.mounted[i], hit = null;
      s.disks.forEach(function (k) { k.parts.forEach(function (x) { if (x.mounts.indexOf(m.at) >= 0) hit = { k: k, p: x }; }); });
      if (!hit || hit.k.protect || hit.k.ro || hit.p.inUse || (s.busy || {})[hit.k.name]) return null;
      if (hit.p.mounts.some(function (at) { return at !== m['in'] && at.indexOf(m['in'] + '/') !== 0; })) return null;
      if (!res.some(function (x) { return x.p.name === hit.p.name; })) res.push(hit);
    }
    return res;
  }
  // -> false when Unmount can't be offered. Unmounting and deleting are never one press: the folder is asked about again.
  async function mountedOffer(p, d) {
    var ps = await mountedParts(d);
    if (!ps) return false;
    var many = ps.length > 1, names = ps.map(function (x) { return (x.p.label ? '\u201c' + x.p.label + '\u201d' : x.k.model) + ' (' + x.p.name + ')'; }).join(', ');
    if (!(await ask({ title: many ? 'Drives are mounted in this folder' : 'A drive is mounted in this folder', input: false, ok: many ? 'Unmount them' : 'Unmount',
      text: show(p) + ' wasn\u2019t deleted, because that would also delete the files on ' + names + ', mounted at ' + d.mounted.map(function (m) { return m.at; }).join(', ') + '.\n' +
        'Unmount ' + (many ? 'them' : 'it') + ' first? The files on the drive' + (many ? 's' : '') + ' stay as they are. You\u2019re asked again before the folder is deleted.' }))) return true;
    if (!(await needAdmin('Unmounting'))) return true;
    for (var i = 0; i < ps.length; i++) {
      var r = await api('storage/unmount', { dev: ps[i].k.name, fp: ps[i].k.fp, partn: ps[i].p.partn });
      if (r.status !== 200) { if (r.status !== 401) flash('error', (r.error || 'Couldn\u2019t unmount ' + ps[i].p.name + '.') + ' The folder wasn\u2019t deleted.'); return true; }
    }
    var lk = ONCE.on ? await onceLock() : null;    // that password was for unmounting only: the delete below has the rights you had before
    if (lk && lk.status !== 200) { flash('error', names + (many ? ' are' : ' is') + ' unmounted, but admin mode couldn\u2019t be locked again (' + (lk.error || 'no answer') + '). The folder wasn\u2019t deleted.'); return true; }
    // what the drive was covering up shows again now, and would go with the folder
    function look(p) { return api('list' + q(p) + '&hidden=1', undefined, { quiet: true }).catch(function () { return {}; }); }
    var left = [], gone = await look(p);
    if (gone.status === 401) return true;
    if (gone.status === 404) { flash('ok', names + (many ? ' are' : ' is') + ' unmounted. ' + show(p) + ' was only the place it was mounted at, and is gone too.'); relist(); return true; }
    for (var j = 0; j < d.mounted.length; j++) {
      var l = await look(d.mounted[j].p);
      if (l.status === 200 && l.entries.length) left.push(show(d.mounted[j].p) + ' still has ' + l.entries.length + (l.entries.length === 1 ? ' item in it that the drive was covering up. It isn\u2019t on the drive, and' : ' items in it that the drive was covering up. They aren\u2019t on the drive, and') + ' would be deleted with the folder.');
      else if (l.status !== 200 && l.status !== 404) left.push('Pi-Manager couldn\u2019t look into ' + show(d.mounted[j].p) + ', so check first what\u2019s in it.');
    }
    await deleteItem(p, true, names + (many ? ' are' : ' is') + ' unmounted. Nothing was deleted yet.' + (left.length ? '\n' + W(left.join(' ')) : ''));
    return true;
  }
  async function deleteItem(p, isDir, note) {
    var rec = false;
    if (isDir) {
      var c = await ask({ title: 'Delete folder', danger: true, ok: 'Delete', label: 'Type DELETE to also remove everything inside it',
        text: (note ? note + '\n' : '') + show(p) + '\nLeave the box empty to delete it only if it is empty. ' + W('This cannot be undone.') });
      if (c === null) { if (note) relist(); return; } rec = c.trim() === 'DELETE';
    } else {
      var ok = await ask({ title: 'Delete file', text: show(p) + '\n' + W('This cannot be undone.'), input: false, danger: true, ok: 'Delete' });
      if (!ok) return;
    }
    var d = await api('delete', { p: p, recursive: rec });
    if (d.mounted && await mountedOffer(p, d)) return;
    after(d, 'Deleted "' + base(p) + '".');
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
    ].concat(S.mayTerm ? ['-',
      { label: 'Open a terminal here', icon: 'terminal', fn: function () { TM.openHere = S.path || ''; location.hash = '#term'; } }] : []));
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
  function setSelecting(on) { S.selecting = on; S.sel.clear(); relist(); }
  $('selBtn').addEventListener('click', function () { setSelecting(!S.selecting); });
  $('selDone').addEventListener('click', function () { setSelecting(false); });
  $('selAll').addEventListener('change', function () {
    S.sel.clear();
    if ($('selAll').checked) S.entries.forEach(function (e) { S.sel.add(e.name); });
    relist();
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
  // Files and folders you may not change can only be downloaded, zipped or copied in admin mode. The Pi checks it; this
  // only asks for the password first instead of showing the Pi's refusal afterwards.
  function mayTake(dir, names, what) {
    var no = dir === S.path && !adminLeft() ? S.entries.filter(function (e) { return e.lock && names.indexOf(e.name) >= 0; }) : [];
    return no.length ? needAdmin(what + ' ' + (no.length === 1 ? '\u201c' + no[0].name + '\u201d' : no.length + ' of these') + ', which you don\u2019t have permission to change,') : Promise.resolve(true);
  }
  async function dlLocked(href, name) { if (await mayTake(S.path, [name], 'Downloading')) location.href = href; }
  function dlLink(href, e) {
    var a = el('a', { href: href, text: e.name });
    if (e.lock) a.addEventListener('click', function (ev) { ev.preventDefault(); dlLocked(href, e.name); });
    return a;
  }
  async function zipDownload(dir, names, left) {
    if (!(await mayTake(dir, names, 'Downloading'))) return;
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
    var rec = typeof c === 'string' && c.trim() === 'DELETE', ok = 0, bad = [], mnt = [];
    for (var i = 0; i < items.length; i++) {
      var r = await api('delete', { p: join(S.path, items[i].name), recursive: rec });
      if (r.status === 401) return;
      if (r.status === 200) ok++; else bad.push(items[i].name + ': ' + (r.error || 'HTTP ' + r.status));
      if (r.mounted) mnt.push([join(S.path, items[i].name), r]);
    }
    S.sel.clear();
    if (bad.length) flash('error', 'Deleted ' + ok + ' of ' + items.length + '. Not deleted: ' + bad.slice(0, 3).join('; ') + (bad.length > 3 ? ' …' : ''));
    else flash('ok', 'Deleted ' + ok + ' item' + (ok === 1 ? '' : 's') + '.');
    relist();
    for (var m = 0; m < mnt.length; m++) await mountedOffer(mnt[m][0], mnt[m][1]);      // (the message above stays when it can't be offered)
  });
  function pathIn(p) { return S.whole ? '/' + p : p; }                      // a folder path as typed in a box
  function pathOut(v) { return String(v || '').trim().replace(/^\/+/, '').replace(/\/+$/, ''); }
  function stamp() { var d = new Date(), z = function (n) { return (n < 10 ? '0' : '') + n; }; return d.getFullYear() + '-' + z(d.getMonth() + 1) + '-' + z(d.getDate()) + '-' + z(d.getHours()) + z(d.getMinutes()); }
  // ---------------------------------------------------------------- Compress window: format, level, name, folder
  var CMP_FMT = { zip: 'Opens anywhere: Windows, Mac, phones. Each file is packed on its own.',
    'tar.gz': 'The Linux standard. Records owners and permissions too, so it\u2019s best for backups of Pi folders.',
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
    if (!cmpCaps) { var c = await get('zip/formats'); if (c.status !== 200) { if (c.status !== 401) errorFlash(c); return null; } cmpCaps = c; }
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
    if (!(await mayTake(p, items, title ? 'Backing up' : 'Compressing'))) return;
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
    if (!(await mayTake(p, [name], 'Extracting'))) return;
    var info = await get('unzip/info' + q(join(p, name)));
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
    var text = 'Makes a dated archive of ' + show(p) + ', with its permissions, dates and links kept. Free space is checked first, and anything that can\u2019t be included is listed at the end. '
      + 'Owners are kept in .tar.gz only. To get them back, unpack it in Terminal with sudo tar -xpzf; Extract here gives everything to the owner of the folder it goes into.';
    if (p) zipItems(parent(p), [base(p)], name, 'Back up "' + label + '"', text);
    else get('list' + q('') + '&hidden=1').then(function (d) {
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
    } else if (sd) {                                        // the percentage of the step it's on
      pct = j.state === 'done' ? 100 : run && typeof j.pct === 'number' ? j.pct : 0;
      var secs = Math.round(((j.ended || Date.now() / 1000) - j.started)), tm = (secs >= 60 ? Math.floor(secs / 60) + ' min ' : '') + (secs % 60) + ' s';
      rich(o.stat, run ? (j.phase || 'Working\u2026') + (typeof j.pct === 'number' ? ' ' + j.pct + '%' : '') + ' \u00b7 ' + tm : j.state === 'done' ? 'Done in ' + tm + ': ' + sdDoneText(j)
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
    return j.kind === 'ventoy' ? 'Ventoy ' + j.version + ' is installed and checked.'
      : j.kind === 'self' ? 'Pi-Manager ' + j.version + ' is installed. Close this page and open it again.'
      : (j.kind === 'install' || j.kind === 'isoimager' ? 'Installed ' : 'Updated ') + verPkgs(j) + '.';
  }
  function verName(j) {
    return j.kind === 'ventoy' ? 'Update Ventoy to ' + j.version : j.kind === 'self' ? 'Update Pi-Manager to ' + j.version
      : (j.kind === 'install' || j.kind === 'isoimager' ? 'Install ' : 'Update ') + verPkgs(j);
  }
  // The GitHub tools go by their own names here; apt packages keep their package names.
  function verPkgs(j) { return (j.pkgs || []).map(function (p) { return { isoimager: 'ISOImager', ventoy: 'Ventoy', 'pi-manager': 'Pi-Manager' }[p] || p; }).join(', '); }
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
      o.out = src === 'net' ? el('pre', { cls: 'act-out' }) : el('details', { cls: 'act-out' }, [el('summary', { text: /^(isoimager|ventoy|self)$/.test(j.kind) ? 'Show the output' : 'Show apt\u2019s output' }), el('pre')]);
      o.el.appendChild(o.out);
      m[j.id] = o; actAdd(o);
      if (!run) o.quiet = true;                      // finished while the page was away: no dot
    }
    if (src === 'ver') verJobSeen(j);
    var c = run ? ['warning', src === 'ver' ? verStepText(j) : j.phase || 'Running\u2026'] : j.state === 'done' ? ['good', src === 'net' ? 'Done' : verDone(j)]
      : ['critical', j.error || (src === 'net' ? 'Failed' : 'The update failed.')];
    o.stat.textContent = '';
    o.stat.appendChild(el('span', { cls: 'chip ' + c[0] }, [el('i'), c[1]]));
    var cl = src === 'ver' && (j.kind === 'self' || j.kind === 'isoimager') && /^\d{1,3}\.\d{1,3}\.\d{1,3}$/.test(j.version || '');
    if (cl) {                                        // Pi-Manager or ISOImager: what that version changes
      var nm = { self: 'Pi-Manager', isoimager: 'ISOImager' }[j.kind], clb = el('button', { type: 'button', cls: 'linkbtn act-notes', text: 'Changelog' });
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
  // The Versions card follows every update job it hears of (from this card, the ISOImager page, or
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
    var finished = false, t0 = Date.now(), d0 = null;
    function dismiss() { api('zip/dismiss?id=' + j.id, {}).catch(function () {}); actRemove(o); }
    o.dismiss = dismiss;
    function note(k, m) { if (!quiet) flash(k, m); }
    o.btn.addEventListener('click', function () {
      if (finished) return dismiss();
      o.btn.disabled = true; o.stat.textContent = 'Cancelling…';
      api('zip/cancel?id=' + j.id, {});
    });
    if (!quiet) wakeHold(true);
    function end(cls, msg) {
      if (!finished && !quiet) wakeHold(false);
      finished = true; o.stat.textContent = msg; actEnd(o, cls, quiet);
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
        if (z.status !== 200) return end('err', z.error || 'The Pi lost track of this job. Check the folder before you try again.');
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
            relist();
            return;
          }
          end(nk ? 'err' : 'done', (nm ? 'Moved ' + nm + ' item' + (nm === 1 ? '' : 's') + ' (' + fmt(z.size) + ' copied to the other drive, originals deleted).' : 'Nothing was moved.') +
            (nk ? ' Copied what could be of ' + z.kept.join(', ') + ', and kept ' + (nk === 1 ? 'its original' : 'their originals') + ', because something inside couldn\u2019t be copied.' : ''));
          skippedList(z);
          if (nm) note('ok', 'Moved to ' + where + '.');
          relist();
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
      if (d.status === 200) location.hash = '#edit/' + pathHash(d.path);
      else after(d, '');
    });
  });

  // ---------------------------------------------------------------- editor
  function edChanged() { return S.view === 'edit' && !!S.editing && $('edText').value !== S.editing.text; }
  UNSAVED.push({ name: 'text', count: function () { return edChanged() ? 1 : 0; }, say: function () { return 'What you changed in "' + base(S.editing.path) + '" isn\u2019t saved yet.'; },
    save: function () { return save(false); }, discard: function () { $('edText').value = S.editing.text; }, keeps: function (h) { return !!S.editing && dec(h.slice(1)) === 'edit/' + S.editing.path; } });
  function openEditor(p) {
    if (edChanged() && S.editing.path === p) return;        // signed in again with the text still here: keep it
    get('read' + q(p)).then(function (d) {
      if (d.status === 401 || dec(location.hash.slice(1)) !== 'edit/' + p) return;        // (went elsewhere meanwhile)
      if (d.status !== 200) { errorFlash({ status: d.status, error: '"' + base(p) + '": ' + d.error }); go(parent(p)); return; }
      S.editing = d; S.path = parent(p); setView('edit');
      $('edTitle').textContent = show(p); $('edState').textContent = '';
      $('edWarn').textContent = '';
      if (!d.writable) $('edWarn').appendChild(el('div', { cls: 'flash error', text: 'You can read this file but not save it' + (d.protected ? ': ' + d.protected + ' is protected here, also in admin mode.' : S.adminAvailable && !adminLeft() ? ' (unlock admin mode to edit it as root).' : '.') }));
      $('edText').value = d.content; d.text = $('edText').value;       // (as the box holds it: it only knows one kind of line end)
      $('edCancel').href = hashOf(parent(p));
      $('edText').focus();
    });
  }
  function save(close) {
    var d = S.editing; if (!d) return false;
    var text = $('edText').value;
    $('edState').textContent = 'Saving…';
    return api('save', { p: d.path, content: text, hash: d.hash, eol: d.eol }).then(function (r) {      // -> true when it's saved
      if (r.status === 200) {
        d.hash = r.hash; d.text = text; $('edState').textContent = 'Saved.';
        if (close && S.view === 'edit' && S.editing === d && !edChanged()) { S.pending = 'Saved "' + base(d.path) + '".'; go(parent(d.path)); }
        return true;
      }
      $('edState').textContent = r.status === 401 ? '' : r.status === 0 ? 'The Pi didn\u2019t answer, so this may not be saved. Press Save again.' : 'Not saved.';
      if (r.status !== 401 && r.status !== 0) errorFlash(r);
      return false;
    });
  }
  $('edText').addEventListener('input', function () { if ($('edState').textContent === 'Saved.') $('edState').textContent = ''; });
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
  function fail(d) { var e = new Error(d.error || ('HTTP ' + d.status)); e.fatal = [401, 403, 404, 413, 507].indexOf(d.status) >= 0; e.login = !!d.login;
    e.done = d.status > 0 && d.status < 500 && d.status !== 429; return e; }          // done: the Pi said no, so sending it again changes nothing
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
  // How big the pieces are: each should take about a third of a second, so the Pi and the connection are free again
  // often. While the Terminal is on the screen they are smaller still, with a short pause after each, so typing
  // and opening a terminal go in between instead of after the upload.
  var UP = { size: 1048576 };
  function upNext(ms, sent, max) {
    var term = S.view === 'term', want = sent * (term ? 60 : 350) / Math.max(1, ms);
    want = Math.min(want, UP.size * 2, term ? 2097152 : max);
    UP.size = Math.max(term ? 131072 : 262144, Math.round(want / 65536) * 65536);
    return term ? Math.min(80, Math.max(15, ms / 3)) : 0;
  }
  async function send(f, o, dir, overwrite) {
    if (S.maxUpload && f.size > S.maxUpload) throw Object.assign(new Error('Too large: the limit is ' + fmt(S.maxUpload) + '.'), { fatal: true });
    var d = await upCall(o, 'upload/start', { p: dir, name: f.name, size: f.size, lm: f.lastModified || 0, overwrite: overwrite, keep: keepPerm() });
    if (d.status !== 200) throw fail(d);
    var id = d.id, off = d.received, CH = d.chunk || 8388608, t0 = Date.now(), start = off; o.id = id;
    if (d.resumed && off > 0) say(o, 'Resuming at ' + fmt(off) + '…');
    while (off < f.size) {
      if (o.cancel) throw new Error('cancelled');
      var from = off, sent = Date.now();
      for (var tries = 1; ; tries++) {
        try {
          sent = Date.now();
          var r = await fetch('api/upload/chunk?id=' + id + '&offset=' + off, {
            method: 'PUT', credentials: 'same-origin', priority: 'low',
            headers: { 'X-PFM-CSRF': S.csrf, 'Content-Type': 'application/octet-stream' },
            body: f.slice(off, Math.min(f.size, off + Math.min(CH, S.view === 'term' ? Math.min(UP.size, 1048576) : UP.size)))
          });
          var c = await parse(r);
          if (c.status === 200 || (c.status === 409 && typeof c.received === 'number')) { off = c.received; break; }
          if (c.status === 401 && c.login) showLogin('Your session ended. Please sign in again.');
          throw fail(c);
        } catch (e) {
          if (e.fatal || o.cancel || tries >= 6) throw e;
          say(o, 'Connection problem (' + e.message + '). Retrying in ' + (2 * tries) + ' s…');
          UP.size = 1048576;
          await sleep(2000 * tries);
        }
      }
      var rest = off > from ? upNext(Date.now() - sent, off - from, CH) : 0;
      if (rest && off < f.size) await sleep(rest);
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
    if (S.uploading || !files.length || S.path === null) return;
    S.uploading = true; $('upBtn').disabled = true;
    var dir = S.path, overwrite = $('overwrite').checked, ok = 0, failed = 0, rows = [];
    files.forEach(function (f, i) { rows.push(upRow(f, dir, rows[i - 1])); });     // in the order chosen, above older items
    wakeHold(true);
    for (var i = 0; i < files.length; i++) {
      var o = rows[i];
      try { await send(files[i], o, dir, overwrite); ok++; }
      catch (err) {
        if (err.message === 'cancelled') {
          say(o, 'Cancelled.', 'err'); upEnd(o);
          if (o.id) api('upload/cancel', { id: o.id }).catch(function () {});
        } else {
          failed++;
          say(o, 'Failed: ' + err.message + (err.fatal || err.done ? '' : ' Choose the same file again to continue where it stopped.'), 'err'); upEnd(o);
          if (err.login) { rows.slice(i + 1).forEach(function (r) { say(r, 'Not sent: signed out.', 'err'); upEnd(r); }); break; }
        }
      }
    }
    wakeHold(false);
    S.uploading = false; $('upBtn').disabled = false; $('upfiles').value = '';
    if (ok && S.path === dir && S.view === 'files') list(dir);
  }
  try { localStorage.removeItem('pfm-iw-mode'); } catch (e) { /* private mode */ }   // settings of older versions
  // An iPhone or iPad turns photos into JPEG for a page that doesn't say it takes the other kinds. Naming them (and then
  // everything else) makes it hand over the picture as it is. Other systems never convert, so nothing is asked there.
  if (/iPhone|iPad|iPod/.test(navigator.userAgent) || (/Macintosh/.test(navigator.userAgent) && TOUCH))
    $('upfiles').accept = 'image/png,image/jpeg,image/heic,image/heif,image/heic-sequence,image/webp,image/gif,image/tiff,image/avif,image/bmp,image/svg+xml,image/x-adobe-dng,video/quicktime,video/mp4,video/*,audio/*,text/*,application/*,*/*';
  $('upBtn').addEventListener('click', function () { $('upfiles').click(); });
  $('upfiles').addEventListener('change', function () { uploadFiles(Array.prototype.slice.call($('upfiles').files || [])); });
  var dz = $('dropzone'), depth = 0;
  dz.addEventListener('dragenter', function (e) { if (e.dataTransfer && Array.prototype.indexOf.call(e.dataTransfer.types, 'Files') >= 0) { e.preventDefault(); depth++; dz.classList.add('drag'); } });
  dz.addEventListener('dragover', function (e) { if (dz.classList.contains('drag')) e.preventDefault(); });
  dz.addEventListener('dragleave', function () { if (--depth <= 0) { depth = 0; dz.classList.remove('drag'); } });
  dz.addEventListener('drop', function (e) {
    e.preventDefault(); depth = 0; dz.classList.remove('drag');
    var its = Array.prototype.slice.call(e.dataTransfer.items || []).filter(function (i) { return i.kind === 'file'; });
    var fs = Array.prototype.slice.call(e.dataTransfer.files || []);
    if (its.length === fs.length) fs = fs.filter(function (f, i) { var x = its[i].webkitGetAsEntry && its[i].webkitGetAsEntry(); return !(x && x.isDirectory); });
    var dirs = (e.dataTransfer.files || []).length - fs.length;
    if (dirs) flash('error', (dirs === 1 ? 'A folder' : dirs + ' folders') + ' can\u2019t be uploaded by dropping ' + (dirs === 1 ? 'it' : 'them') + ' here. Compress ' + (dirs === 1 ? 'it' : 'them') + ' first, upload that, and use Extract.');
    if (S.uploading && fs.length) { flash('error', 'An upload is still running. Drop these again when it\u2019s done.'); return; }
    uploadFiles(fs);
  });
  window.addEventListener('beforeunload', function (e) { if (S.uploading) { e.preventDefault(); e.returnValue = ''; } });

  // ---------------------------------------------------------------- start
  refreshState().then(function (d) {
    var upd = null, mark = updMarked(); try { upd = sessionStorage.getItem('pfm.updated'); sessionStorage.removeItem('pfm.updated'); } catch (e) { /* private mode */ }
    if (!d || !d.version) {
      if (mark && Date.now() - mark.t < 900000) {      // opened while the update this browser started restarts it
        showLogin('Pi-Manager is being updated to ' + mark.v + ' and restarts. This page tries again by itself\u2026', true);
        setTimeout(function () { location.reload(); }, 5000);
      } else showLogin('The Pi did not answer.');
      return;
    }
    if (mark && mark.v === d.version) { if (!d.auth) upd = mark.v; updMark(''); }
    if (d.auth) enter(d);
    else if (upd && upd === d.version) showLogin('Pi-Manager ' + upd + ' is installed and your settings were kept. Sign in again to carry on.', true);
    else showLogin(d.passwordSet === false ? 'No password is set on the Pi yet. Run: sudo pi-manager-passwd' : '');
  });
})();

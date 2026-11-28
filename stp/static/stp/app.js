(function () {
  // Countdown: <span data-countdown="UNIX_SECONDS">
  document.querySelectorAll('[data-countdown]').forEach(function (el) {
    var target = parseInt(el.getAttribute('data-countdown'), 10) * 1000;
    var persian = document.documentElement.lang === 'fa';
    function pad(n) { return (n < 10 ? '0' : '') + n; }
    function fmt(s) {
      var out = pad(Math.floor(s / 3600)) + ':' + pad(Math.floor(s / 60) % 60) + ':' + pad(s % 60);
      return persian ? out.replace(/\d/g, function (d) { return '۰۱۲۳۴۵۶۷۸۹'[d]; }) : out;
    }
    function tick() {
      var left = Math.round((target - Date.now()) / 1000);
      if (left <= 0) { el.textContent = fmt(0); window.location.reload(); return; }
      el.textContent = fmt(left);
      setTimeout(tick, 1000);
    }
    tick();
  });
  // Copy buttons: <button data-copy="#input-id">
  document.querySelectorAll('[data-copy]').forEach(function (btn) {
    btn.addEventListener('click', function () {
      var src = document.querySelector(btn.getAttribute('data-copy'));
      if (!src) return;
      var text = src.value || src.textContent;
      var done = function () { var old = btn.textContent; btn.textContent = '✓'; setTimeout(function () { btn.textContent = old; }, 1200); };
      if (navigator.clipboard && window.isSecureContext) { navigator.clipboard.writeText(text).then(done); }
      else { src.select && src.select(); document.execCommand('copy'); done(); }
    });
  });
  // Student waiting page: poll until the instructor has joined, then submit the join form.
  document.querySelectorAll('[data-wait-url]').forEach(function (box) {
    var url = box.getAttribute('data-wait-url');
    var form = document.getElementById(box.getAttribute('data-wait-form'));
    function check() {
      fetch(url, { cache: 'no-store', credentials: 'same-origin' })
        .then(function (r) { return r.json(); })
        .then(function (d) {
          if (d.ready) { if (form) form.submit(); return; }
          if (d.status !== 'open') { window.location.reload(); return; }
          setTimeout(check, 5000);
        })
        .catch(function () { setTimeout(check, 8000); });
    }
    setTimeout(check, 3000);
  });
  // Confirm dangerous forms: <form data-confirm="text">
  document.querySelectorAll('form[data-confirm]').forEach(function (f) {
    f.addEventListener('submit', function (e) { if (!window.confirm(f.getAttribute('data-confirm'))) e.preventDefault(); });
  });
})();

/* ===== Date & time pickers (Jalali / Gregorian, no external libraries) ===== */
(function () {
  var I = document.getElementById('stp-i18n');
  var T = I ? I.dataset : {};
  var PD = '۰۱۲۳۴۵۶۷۸۹', AD = '٠١٢٣٤٥٦٧٨٩';
  function toLatin(s) {
    return String(s == null ? '' : s).replace(/[۰-۹]/g, function (d) { return PD.indexOf(d); }).replace(/[٠-٩]/g, function (d) { return AD.indexOf(d); });
  }
  function dig(s, lang) { s = String(s); return lang === 'fa' ? s.replace(/\d/g, function (d) { return PD[d]; }) : s; }
  function pad(n) { return (n < 10 ? '0' : '') + n; }
  function div(a, b) { return ~~(a / b); }
  function mod(a, b) { return a - ~~(a / b) * b; }

  /* --- calendar maths (Jalali algorithm after jalaali-js; all conversions go through the Julian day number) --- */
  var BREAKS = [-61, 9, 38, 199, 426, 686, 756, 818, 1111, 1181, 1210, 1635, 2060, 2097, 2192, 2262, 2324, 2394, 2456, 3178];
  function jalCal(jy) {
    var bl = BREAKS.length, gy = jy + 621, leapJ = -14, jp = BREAKS[0], jm, jump = 0, leap, leapG, march, n, i;
    for (i = 1; i < bl; i += 1) {
      jm = BREAKS[i]; jump = jm - jp;
      if (jy < jm) break;
      leapJ = leapJ + div(jump, 33) * 8 + div(mod(jump, 33), 4);
      jp = jm;
    }
    n = jy - jp;
    leapJ = leapJ + div(n, 33) * 8 + div(mod(n, 33) + 3, 4);
    if (mod(jump, 33) === 4 && jump - n === 4) leapJ += 1;
    leapG = div(gy, 4) - div((div(gy, 100) + 1) * 3, 4) - 150;
    march = 20 + leapJ - leapG;
    if (jump - n < 6) n = n - jump + div(jump + 4, 33) * 33;
    leap = mod(mod(n + 1, 33) - 1, 4);
    if (leap === -1) leap = 4;
    return { leap: leap, gy: gy, march: march };
  }
  function g2d(gy, gm, gd) {
    var d = div((gy + div(gm - 8, 6) + 100100) * 1461, 4) + div(153 * mod(gm + 9, 12) + 2, 5) + gd - 34840408;
    return d - div(div(gy + 100100 + div(gm - 8, 6), 100) * 3, 4) + 752;
  }
  function d2g(jdn) {
    var j = 4 * jdn + 139361631;
    j = j + div(div(4 * jdn + 183187720, 146097) * 3, 4) * 4 - 3908;
    var i = div(mod(j, 1461), 4) * 5 + 308;
    var gd = div(mod(i, 153), 5) + 1, gm = mod(div(i, 153), 12) + 1;
    return { y: div(j, 1461) - 100100 + div(8 - gm, 6), m: gm, d: gd };
  }
  function j2d(jy, jm, jd) {
    var r = jalCal(jy);
    return g2d(r.gy, 3, r.march) + (jm - 1) * 31 - div(jm, 7) * (jm - 7) + jd - 1;
  }
  function d2j(jdn) {
    var gy = d2g(jdn).y, jy = gy - 621, r = jalCal(jy), jdn1f = g2d(gy, 3, r.march), k = jdn - jdn1f, jm, jd;
    if (k >= 0) {
      if (k <= 185) return { y: jy, m: 1 + div(k, 31), d: mod(k, 31) + 1 };
      k -= 186;
    } else {
      jy -= 1; k += 179;
      if (r.leap === 1) k += 1;
    }
    jm = 7 + div(k, 30); jd = mod(k, 30) + 1;
    return { y: jy, m: jm, d: jd };
  }
  function toJdn(cal, o) { return cal === 'jalali' ? j2d(o.y, o.m, o.d) : g2d(o.y, o.m, o.d); }
  function fromJdn(cal, j) { return cal === 'jalali' ? d2j(j) : d2g(j); }
  function monthLen(cal, y, m) {
    var ny = m === 12 ? y + 1 : y, nm = m === 12 ? 1 : m + 1;
    return toJdn(cal, { y: ny, m: nm, d: 1 }) - toJdn(cal, { y: y, m: m, d: 1 });
  }
  window.STPCal = { j2d: j2d, d2j: d2j, g2d: g2d, d2g: d2g };

  var MONTHS = {
    jalali: ['فروردین', 'اردیبهشت', 'خرداد', 'تیر', 'مرداد', 'شهریور', 'مهر', 'آبان', 'آذر', 'دی', 'بهمن', 'اسفند'],
    gregorian: ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'],
    gregorian_fa: ['ژانویه', 'فوریه', 'مارس', 'آوریل', 'مه', 'ژوئن', 'ژوئیه', 'اوت', 'سپتامبر', 'اکتبر', 'نوامبر', 'دسامبر']
  };
  var DOW = {
    jalali: ['ش', 'ی', 'د', 'س', 'چ', 'پ', 'ج'],          // Saturday first
    gregorian: ['Su', 'Mo', 'Tu', 'We', 'Th', 'Fr', 'Sa'],  // Sunday first
    gregorian_fa: ['ی', 'د', 'س', 'چ', 'پ', 'ج', 'ش']
  };

  function parseDate(str, cal) {
    str = toLatin(str).trim();
    var m = cal === 'jalali' ? /^(\d{4})[\/\-.](\d{1,2})[\/\-.](\d{1,2})$/.exec(str) : /^(\d{4})-(\d{1,2})-(\d{1,2})$/.exec(str);
    if (!m) return null;
    var o = { y: +m[1], m: +m[2], d: +m[3] };
    return (o.m >= 1 && o.m <= 12 && o.d >= 1 && o.d <= monthLen(cal, o.y, o.m)) ? o : null;
  }
  function formatDate(o, cal, lang) {
    var s = cal === 'jalali' ? o.y + '/' + pad(o.m) + '/' + pad(o.d) : o.y + '-' + pad(o.m) + '-' + pad(o.d);
    return dig(s, lang);
  }

  /* --- popover plumbing --- */
  var current = null;
  function closePicker() {
    if (!current) return;
    document.removeEventListener('mousedown', current.outside, true);
    document.removeEventListener('keydown', current.key, true);
    window.removeEventListener('resize', current.place);
    current.el.remove(); current.back.remove();
    current = null;
  }
  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
  function btn(text, cls, fn, label) {
    var b = el('button', cls, text); b.type = 'button';
    if (label) b.setAttribute('aria-label', label);
    b.addEventListener('click', function (ev) { ev.preventDefault(); fn(); });
    return b;
  }
  function openPopover(input, title, build) {
    closePicker();
    var lang = input.getAttribute('data-lang') || 'en';
    var back = el('div', 'pk-back');
    var box = el('div', 'pk');
    box.setAttribute('role', 'dialog'); box.setAttribute('aria-label', title);
    box.dir = (lang === 'fa' || input.getAttribute('data-calendar') === 'jalali') ? 'rtl' : 'ltr';
    document.body.appendChild(back); document.body.appendChild(box);
    function place() {
      if (window.innerWidth <= 560) return;
      var r = input.getBoundingClientRect(), sx = window.pageXOffset, sy = window.pageYOffset;
      var w = box.offsetWidth, h = box.offsetHeight;
      var left = r.left + sx; if (left + w > sx + window.innerWidth - 8) left = sx + window.innerWidth - w - 8;
      var top = r.bottom + sy + 6; if (r.bottom + h + 12 > window.innerHeight && r.top > h + 12) top = r.top + sy - h - 6;
      box.style.left = Math.max(sx + 8, left) + 'px'; box.style.top = top + 'px';
    }
    current = {
      el: box, back: back, place: place,
      outside: function (e) { if (!box.contains(e.target) && e.target !== input) closePicker(); },
      key: function (e) { if (e.key === 'Escape') { closePicker(); input.focus(); } }
    };
    document.addEventListener('mousedown', current.outside, true);
    document.addEventListener('keydown', current.key, true);
    window.addEventListener('resize', place);
    back.addEventListener('click', closePicker);
    build(box, lang, place);
    place();
  }
  function commit(input, value) {
    input.value = value;
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new Event('change', { bubbles: true }));
    closePicker(); input.focus();
  }

  /* --- date picker --- */
  function openDate(input) {
    var cal = input.getAttribute('data-calendar') === 'jalali' ? 'jalali' : 'gregorian';
    var iso = (input.getAttribute('data-today') || '').split('-');
    var g = iso.length === 3 ? { y: +iso[0], m: +iso[1], d: +iso[2] } : (function () { var n = new Date(); return { y: n.getFullYear(), m: n.getMonth() + 1, d: n.getDate() }; })();
    var today = fromJdn(cal, g2d(g.y, g.m, g.d));
    var sel = parseDate(input.value, cal);
    var view = { y: (sel || today).y, m: (sel || today).m };
    openPopover(input, T.pickDate || 'Select a date', function (box, lang, place) {
      var key = cal === 'jalali' ? 'jalali' : (lang === 'fa' ? 'gregorian_fa' : 'gregorian');
      function render() {
        box.textContent = '';
        var head = el('div', 'pk-head');
        var rtl = box.dir === 'rtl';
        var prev = btn(rtl ? '›' : '‹', 'nv', function () { step(-1); }, T.prev);
        var next = btn(rtl ? '‹' : '›', 'nv', function () { step(1); }, T.next);
        var ms = el('select'); MONTHS[key].forEach(function (n, i) { var o = el('option', null, n); o.value = i + 1; if (i + 1 === view.m) o.selected = true; ms.appendChild(o); });
        ms.addEventListener('change', function () { view.m = +ms.value; render(); });
        var ys = el('select'), lo = Math.min(view.y, today.y) - 12, hi = Math.max(view.y, today.y) + 20;
        for (var y = lo; y <= hi; y++) { var o = el('option', null, dig(y, lang)); o.value = y; if (y === view.y) o.selected = true; ys.appendChild(o); }
        ys.addEventListener('change', function () { view.y = +ys.value; render(); });
        head.appendChild(prev); head.appendChild(ms); head.appendChild(ys); head.appendChild(next);
        box.appendChild(head);
        var dow = el('div', 'pk-dow'); DOW[key].forEach(function (n) { dow.appendChild(el('span', null, n)); }); box.appendChild(dow);
        var days = el('div', 'pk-days');
        var firstJ = toJdn(cal, { y: view.y, m: view.m, d: 1 }), wd = mod(firstJ, 7); // 0 = Monday
        var offset = cal === 'jalali' ? mod(wd + 2, 7) : mod(wd + 1, 7);
        for (var i = 0; i < offset; i++) days.appendChild(el('span'));
        var n = monthLen(cal, view.y, view.m);
        for (let d = 1; d <= n; d++) {
          var b = btn(dig(d, lang), '', function () { commit(input, formatDate({ y: view.y, m: view.m, d: d }, cal, lang)); });
          if (cal === 'jalali' && mod(offset + d - 1, 7) === 6) b.classList.add('fri');
          if (today.y === view.y && today.m === view.m && today.d === d) b.classList.add('today');
          if (sel && sel.y === view.y && sel.m === view.m && sel.d === d) { b.classList.add('sel'); b.setAttribute('aria-pressed', 'true'); }
          days.appendChild(b);
        }
        box.appendChild(days);
        var foot = el('div', 'pk-foot');
        foot.appendChild(btn(T.today || 'Today', 'ghost sm', function () { commit(input, formatDate(today, cal, lang)); }));
        if (input.hasAttribute('data-clearable')) foot.appendChild(btn(T.clear || 'Clear', 'ghost sm', function () { commit(input, ''); }));
        foot.appendChild(btn(T.close || 'Close', 'ghost sm', function () { closePicker(); input.focus(); }));
        box.appendChild(foot);
        place();
      }
      function step(dm) {
        view.m += dm;
        if (view.m < 1) { view.m = 12; view.y--; } else if (view.m > 12) { view.m = 1; view.y++; }
        render();
      }
      render();
    });
  }

  /* --- time picker --- */
  function openTime(input) {
    var m = /^(\d{1,2}):(\d{2})/.exec(toLatin(input.value).trim());
    var pick = m ? { h: Math.min(23, +m[1]), mi: Math.min(59, +m[2]) } : { h: new Date().getHours(), mi: 0 };
    openPopover(input, T.pickTime || 'Select a time', function (box, lang, place) {
      var wrap = el('div', 'pk-time'), cols = {};
      function column(title, count, key) {
        var c = el('div'); c.appendChild(el('h4', null, title));
        var list = el('div', 'pk-col');
        for (let v = 0; v < count; v++) {
          var b = btn(dig(pad(v), lang), '', function () {
            pick[key] = v;
            [].forEach.call(list.children, function (x, i) { x.classList.toggle('sel', i === v); });
          });
          if (v === pick[key]) b.classList.add('sel');
          list.appendChild(b);
        }
        c.appendChild(list); wrap.appendChild(c); cols[key] = list;
      }
      column(T.hour || 'Hour', 24, 'h'); column(T.minute || 'Minute', 60, 'mi');
      box.appendChild(wrap);
      var foot = el('div', 'pk-foot');
      foot.appendChild(btn(T.ok || 'OK', 'sm', function () { commit(input, dig(pad(pick.h) + ':' + pad(pick.mi), lang)); }));
      foot.appendChild(btn(T.close || 'Close', 'ghost sm', function () { closePicker(); input.focus(); }));
      box.appendChild(foot);
      place();
      Object.keys(cols).forEach(function (k) { var s = cols[k].children[pick[k]]; if (s) cols[k].scrollTop = s.offsetTop - 80; });
    });
  }

  function open(input) { if (input.getAttribute('data-picker') === 'time') openTime(input); else openDate(input); }
  document.querySelectorAll('input[data-picker]').forEach(function (input) {
    input.addEventListener('click', function () { open(input); });
    input.addEventListener('keydown', function (e) {
      if (e.key === 'Enter' || e.key === ' ' || e.key === 'ArrowDown') { e.preventDefault(); open(input); }
    });
  });
  // a required picker left empty opens instead of silently posting
  document.querySelectorAll('form').forEach(function (f) {
    f.addEventListener('submit', function (e) {
      var bad = [].filter.call(f.querySelectorAll('input[data-picker][required]'), function (i) { return !i.value; })[0];
      if (bad) { e.preventDefault(); bad.scrollIntoView({ block: 'center' }); open(bad); }
    });
  });

  /* --- live filter for a list of rows (instructor portal search box) --- */
  function normText(t) {
    return (t || '').toLowerCase().replace(/\u064A/g, '\u06CC').replace(/\u0643/g, '\u06A9').replace(/\u200c/g, '').replace(/\u0640/g, '').replace(/\s+/g, ' ').trim();
  }
  document.querySelectorAll('input[data-filter-rows]').forEach(function (input) {
    var table = document.querySelector(input.getAttribute('data-filter-rows'));
    if (!table) return;
    var none = document.getElementById('class-nomatch');
    var rows = [].slice.call(table.querySelectorAll('tr[data-search]'));
    function apply() {
      var needle = normText(input.value), shown = 0;
      rows.forEach(function (tr) {
        var ok = !needle || (tr.getAttribute('data-search') || '').indexOf(needle) !== -1;
        tr.hidden = !ok;
        if (ok) shown++;
      });
      if (none) none.hidden = shown !== 0;
    }
    input.addEventListener('input', apply);
    input.form && input.form.addEventListener('submit', function (e) { e.preventDefault(); apply(); });
    apply();
  });

  /* --- password show/hide on the sign-in page --- */
  document.querySelectorAll('[data-toggle-password]').forEach(function (b) {
    b.addEventListener('click', function () {
      var i = document.querySelector(b.getAttribute('data-toggle-password'));
      if (!i) return;
      var show = i.type === 'password';
      i.type = show ? 'text' : 'password';
      b.setAttribute('aria-label', show ? (T.hidePw || 'Hide password') : (T.showPw || 'Show password'));
      b.style.opacity = show ? '.6' : '1';
    });
  });
})();

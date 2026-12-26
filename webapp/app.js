const CFG = {
  address: 'г. Москва, Ленинский проспект, 99',
  menuUrl: 'https://storage.yandexcloud.net/hookah-menu-feed/menu/index.html',
  mapUrl: 'https://yandex.ru/maps/org/myata_lounge/189592990840/?ll=37.518353%2C55.668346&z=16',
  telegramUrl: 'https://t.me/Myataleninsky',
  instagramUrl: 'https://www.instagram.com/myata_leninskiy?avpt=MTZ0NGphcGQyZXprZQ==',
};

const tg = typeof window !== "undefined" ? window.Telegram?.WebApp : null;
tg?.ready(); tg?.expand();

const $ = s => document.querySelector(s);
const pad = n => String(n).padStart(2, '0');
const MOSCOW_TZ = 'Europe/Moscow';
function moscowParts(date = new Date()) {
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: MOSCOW_TZ, year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', hourCycle: 'h23'
  }).formatToParts(date);
  const v = Object.fromEntries(parts.map(p => [p.type, p.value]));
  return { year: +v.year, month: +v.month, day: +v.day, hour: +v.hour, minute: +v.minute };
}
function toInputMoscow(p) {
  return `${p.year}-${pad(p.month)}-${pad(p.day)}T${pad(p.hour)}:${pad(p.minute)}`;
}
function moscowInputDate(value) {
  const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})$/.exec(value || '');
  return m ? new Date(Date.UTC(+m[1], +m[2]-1, +m[3], +m[4]-3, +m[5])) : null;
}
function moscowNowInput() { return toInputMoscow(moscowParts()); }
const HOURS = [
  { open: 12, close: 2 }, { open: 12, close: 2 }, { open: 12, close: 2 }, { open: 12, close: 2 },
  { open: 12, close: 2 }, { open: 12, close: 4 }, { open: 14, close: 4 }
];
function isWithinOpeningHours(value) {
  const startDate = moscowInputDate(value);
  if (!startDate) return false;
  const p = moscowParts(startDate);
  const startMs = startDate.getTime();
  
  for (const offset of [0, -1]) {
    const shiftDate = new Date(Date.UTC(p.year, p.month - 1, p.day + offset));
    const weekday = shiftDate.getUTCDay();
    const h = HOURS[weekday];
    const open = Date.UTC(shiftDate.getUTCFullYear(), shiftDate.getUTCMonth(), shiftDate.getUTCDate(), h.open - 3);
    let close = Date.UTC(shiftDate.getUTCFullYear(), shiftDate.getUTCMonth(), shiftDate.getUTCDate(), h.close - 3);
    if (h.close <= h.open) close += 24 * 60 * 60 * 1000;
    
    if (startMs >= open && startMs + (40 * 60 * 1000) <= close) return true;
  }
  return false;
}
function nextAvailableStart() {
  const p = moscowParts();
  const candidate = new Date(Date.UTC(p.year, p.month - 1, p.day, p.hour - 3, 0));
  candidate.setUTCHours(candidate.getUTCHours() + 2);
  for (let i = 0; i < 14 * 48; i++) {
    const value = toInputMoscow(moscowParts(candidate));
    if (value >= moscowNowInput() && isWithinOpeningHours(value)) return value;
    candidate.setUTCMinutes(candidate.getUTCMinutes() + 30);
  }
  return toInputMoscow(addMoscowHours(moscowParts(), 2));
}
function tariffQuote(p, value, hours) {
  const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(value || '');
  if (!m) return null;
  const night = +m[4] < 12;
  const wd = new Date(Date.UTC(+m[1], +m[2] - 1, +m[3] - (night ? 1 : 0))).getUTCDay();
  const a = (+m[4] + (night ? 24 : 0)) * 60 + +m[5], h = HOURS[wd];
  const close = (h.close + (h.close <= h.open ? 24 : 0)) * 60;
  const rules = p.tariff.filter(r => r.days.includes(wd));
  const active = rules.find(r => a >= r.from * 60 && a < r.to * 60);
  const max = Math.max(1, Math.floor((close - a) / 60));
  hours = hours || Math.min(active.min, max);
  const b = Math.min(a + hours * 60, close), parts = [];
  rules.forEach(r => {
    const s = Math.max(a, r.from * 60), e = Math.min(b, r.to * 60);
    if (e > s) parts.push({ s, e, rate: r.rate, sum: (e - s) * r.rate / 60 });
  });
  return { active, min: active.min, max, hours, a, b, parts,
    total: Math.floor(parts.reduce((x, y) => x + y.sum, 0) + 0.5) };
}
const clock = min => pad(Math.floor(min / 60) % 24) + ':' + pad(min % 60);
const plural = (n, a, b, c) => { const m = n % 10, h = n % 100; return m === 1 && h !== 11 ? a : (m >= 2 && m <= 4 && (h < 10 || h >= 20)) ? b : c; };
const money = n => n.toLocaleString('ru-RU') + ' ₽/час';

let PLACES = [], busy = new Set(), selected = null, guests = 2, bookHours = 0, sending = false, cur = 'home', level = 'main';

function show(id) {
  cur = id;
  document.querySelectorAll('.screen').forEach(s => s.classList.toggle('active', s.id === id));
  if (tg) id === 'home' ? tg.BackButton.hide() : tg.BackButton.show();
  window.scrollTo(0, 0);
}
function goBack() {
  if ($('#lightbox').classList.contains('open')) return closeLb();
  if ($('#sheet').classList.contains('open')) return closeSheet();
  if (cur === 'booking' && level === 'vip') return setLevel('main');
  show('home');
}
tg?.BackButton.onClick(goBack);
document.querySelectorAll('[data-back]').forEach(b => b.onclick = goBack);
$('#bookBack').onclick = goBack;

function openLink(url) {
  if (!url) return;
  if (tg) /^https?:\/\/t\.me\//.test(url) ? tg.openTelegramLink(url) : tg.openLink(url);
  else window.open(url, '_blank');
}
function toast(msg) {
  const t = $('#toast'); t.textContent = msg; t.classList.add('show');
  clearTimeout(toast.t); toast.t = setTimeout(() => t.classList.remove('show'), 2800);
}

$('#address').textContent = CFG.address;
document.querySelectorAll('[data-link]').forEach(b => {
  const url = CFG[b.dataset.link];
  if (!url) { b.hidden = true; return; }
  b.addEventListener('click', () => openLink(url));
});
$('#goBooking').onclick = () => { setLevel('main'); show('booking'); loadBusy(); };
$('#goHall').onclick = () => show('hall');
$('#goMenu').onclick = () => show('menu');

function openLb(src) { $('#lbImg').src = src; $('#lightbox').classList.add('open'); $('#lightbox .lb-scroll').scrollTo(0, 0); }
function closeLb() { $('#lightbox').classList.remove('open'); }
document.querySelectorAll('.menu-img').forEach(i => i.onclick = () => openLb(i.src));
$('#lbClose').onclick = closeLb;

const dt = $('#dt');
function addMoscowHours(parts, hours) {
  const d = new Date(Date.UTC(parts.year, parts.month - 1, parts.day, parts.hour + hours, 0));
  return { year: d.getUTCFullYear(), month: d.getUTCMonth() + 1, day: d.getUTCDate(),
    hour: d.getUTCHours(), minute: 0 };
}
dt.min = moscowNowInput();
dt.value = nextAvailableStart();
dt.addEventListener('change', () => {
  closeSheet();
  if (dt.value < moscowNowInput()) {
    dt.value = moscowNowInput();
    toast('Нельзя выбрать прошедшее время. Время указано по Москве');
  } else if (!isWithinOpeningHours(dt.value)) {
    toast('Выберите время в рамках графика работы заведения');
  }
  loadBusy();
});

const gInput = $('#gCount');
function setGuests(n) { guests = Math.max(1, Math.min(999, Math.floor(n) || 1)); gInput.value = guests; }
gInput.addEventListener('input', () => { const n = parseInt(gInput.value, 10); if (n >= 1) guests = Math.min(999, n); });
gInput.addEventListener('blur', () => setGuests(parseInt(gInput.value, 10)));
$('#gMinus').onclick = () => setGuests(guests - 1);
$('#gPlus').onclick = () => setGuests(guests + 1);

const phoneEl = $('#sheet').phone;
let prevDigits = '';
function fmtPhone(d) {
  let o = '+7';
  if (d.length > 1) o += ' (' + d.slice(1, 4);
  if (d.length >= 5) o += ') ' + d.slice(4, 7);
  if (d.length >= 8) o += '-' + d.slice(7, 9);
  if (d.length >= 10) o += '-' + d.slice(9, 11);
  return o;
}
phoneEl.addEventListener('input', e => {
  let d = phoneEl.value.replace(/\D/g, '');
  if (d[0] === '8') d = '7' + d.slice(1); else if (d && d[0] !== '7') d = '7' + d;
  d = d.slice(0, 11);
  if (e.inputType === 'deleteContentBackward' && d.length === prevDigits.length) d = d.slice(0, -1);
  if (d.length <= 1 && e.inputType === 'deleteContentBackward') d = '';
  prevDigits = d; phoneEl.value = d ? fmtPhone(d) : '';
});
phoneEl.addEventListener('focus', () => { if (!phoneEl.value) { prevDigits = '7'; phoneEl.value = '+7'; } });

const byId = id => PLACES.find(p => p.id === id);
function setLevel(l) { level = l; renderChoices(); }

function renderChoices() {
  const box = $('#choices'); box.innerHTML = '';
  $('#bookBack').hidden = false;
  const items = level === 'vip'
    ? PLACES.filter(p => p.group === 'vip')
    : [byId('hall'), { id: 'vip', name: 'VIP комнаты', desc: 'Караоке или PlayStation 5', menu: true }, byId('t5')].filter(Boolean);
  if (!items.length) box.innerHTML = '<p class="sub">Список мест не загрузился. Закройте и откройте приложение заново.</p>';
  items.forEach(p => {
    const isBusy = busy.has(p.id);
    const d = document.createElement('div');
    d.className = 'place' + (p.deposit ? ' dep' : '') + (isBusy ? ' booked' : '');
    if (p.photos?.length) {
      const ph = document.createElement('div'); ph.className = 'photos';
      p.photos.forEach(src => { const i = new Image(); i.src = src; i.alt = p.name; i.onerror = () => i.remove(); ph.appendChild(i); });
      d.appendChild(ph);
    }
    const act = p.tariff && isWithinOpeningHours(dt.value) ? tariffQuote(p, dt.value).active : null;
    const price = p.tariff
      ? '<div class="tariff">' + p.tariff.map(r => `<div${r === act ? ' class="on"' : ''}><span>${r.label}</span><b>${money(r.rate)}</b><small>мин. ${r.min} ч</small></div>`).join('') + '</div>'
      : p.deposit ? `<div class="price">${p.id === 't5' ? 'Аренда' : 'Депозит'}: ${money(p.deposit)}</div>` : '';
    d.insertAdjacentHTML('beforeend',
      `<h3>${p.name}${p.id === 't5' ? '<span class="gta-tag">GTA VI</span>' : ''}${isBusy ? '<span class="tag">занято</span>' : p.menu ? '<span class="tag">›</span>' : ''}</h3><p>${p.desc || ''}</p>` + price);
    d.onclick = () => {
      if (p.menu) return setLevel('vip');
      if (isBusy) return toast('Занято на выбранное время');
      openSheet(p);
    };
    box.appendChild(d);
  });
}
async function init(retry = 2) {
  try {
    const j = await (await fetch('tables.json?t=' + Date.now(), { cache: 'no-store' })).json();
    PLACES = j.tables; renderChoices();
  } catch {
    if (retry > 0) setTimeout(() => init(retry - 1), 1500);
    else toast('Не удалось загрузить данные. Откройте приложение заново');
  }
}
async function loadBusy() {
  busy = new Set();
  renderChoices();
}

function renderHours() {
  const q = tariffQuote(selected, dt.value, bookHours);
  $('#hNote').textContent = `${q.active.label}: депозит ${money(q.active.rate)}, минимум ${q.min} ${plural(q.min, 'час', 'часа', 'часов')}` +
    q.parts.slice(1).map(x => `. С ${clock(x.s)} — ${money(x.rate)}`).join('');
  $('#hCount').textContent = q.b - q.a >= 60 ? q.hours + ' ч' : (q.b - q.a) + ' мин';
  $('#hMinus').disabled = q.hours <= 1; $('#hPlus').disabled = q.hours >= q.max;
}
$('#hMinus').onclick = () => { bookHours--; renderHours(); };
$('#hPlus').onclick = () => { bookHours++; renderHours(); };

function openSheet(p) {
  if (p.tariff) {
    if (!isWithinOpeningHours(dt.value)) return toast('Выберите время в рамках графика работы заведения');
    bookHours = tariffQuote(p, dt.value).hours;
  }
  selected = p;
  $('#sTitle').textContent = p.name;
  const when = new Intl.DateTimeFormat('ru-RU', {
    timeZone: MOSCOW_TZ, day: 'numeric', month: 'long', hour: '2-digit', minute: '2-digit'
  }).format(moscowInputDate(dt.value));
  $('#sSub').innerHTML = `${when} · ${guests} ${plural(guests, 'гость', 'гостя', 'гостей')}` +
    (p.deposit && !p.tariff ? `<br>${p.id === 't5' ? 'Аренда' : 'Депозит'}: ${money(p.deposit)} (уточнит администратор)` : '');
  $('#hoursBox').hidden = !p.tariff;
  if (p.tariff) renderHours();
  const u = tg?.initDataUnsafe?.user, f = $('#sheet');
  if (u && !f.name.value) f.name.value = [u.first_name, u.last_name].filter(Boolean).join(' ');
  f.classList.add('open'); $('#overlay').classList.add('open');
}
function closeSheet() {
  $('#sheet').classList.remove('open'); $('#overlay').classList.remove('open');
  selected = null;
}
$('#sheetClose').onclick = closeSheet;
$('#overlay').onclick = closeSheet;

$('#sheet').addEventListener('submit', async e => {
  e.preventDefault();
  if (sending || !selected) return;
  setGuests(parseInt(gInput.value, 10));
  const f = e.target, name = f.name.value.trim(), phone = f.phone.value.trim(), place = selected;
  if (name.length < 2) return toast('Введите имя');
  if (phone.replace(/\D/g, '').length !== 11) return toast('Введите номер полностью: +7 и 10 цифр');
  if (dt.value < moscowNowInput()) return toast('Нельзя забронировать задним числом. Время указано по Москве');
  if (!isWithinOpeningHours(dt.value)) return toast('Выберите время в рамках графика работы заведения');

  const q = place.tariff ? tariffQuote(place, dt.value, bookHours) : null;
  sending = true; $('#sSubmit').disabled = true;
  try {
    const r = await fetch('/api/book', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ initData: tg?.initData || '', table: place.id, start: dt.value, hours: q?.hours, guests, name, phone, comment: f.comment.value.trim() }),
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) { toast(j.error || 'Ошибка, попробуйте ещё раз'); if (r.status === 409) { closeSheet(); loadBusy(); } return; }
    tg?.HapticFeedback?.notificationOccurred('success');
    $('#doneText').textContent = `Заявка отправлена!\nМесто: ${place.name}\n${q ? `${clock(q.a)}–${clock(q.b)}\n` : ''}Администратор подтвердит бронь в этом чате.`;
    $('#done').classList.add('show');
    setTimeout(() => { resetUI(); tg ? tg.close() : location.reload(); }, 2200);
  } catch { toast('Нет связи с сервером'); }
  finally { sending = false; $('#sSubmit').disabled = false; }
});

const NS = 'http://www.w3.org/2000/svg';
const el = (tag, attrs, parent) => {
  const e = document.createElementNS(NS, tag);
  for (const k in attrs) e.setAttribute(k, attrs[k]);
  parent && parent.appendChild(e); return e;
};
const HALL = [
  { room: 1, x: 20, y: 20, w: 110, h: 122, t: 'VIP КАРАОКЕ' },
  { room: 1, x: 400, y: 343, w: 82, h: 75, t: 'VIP PS5' },
  { x: 141, y: 41, w: 56, h: 43, t: 'PS5', dep: 1 },
  { x: 250, y: 27, w: 90, h: 80 },
  { bar: 1, x: 345, y: 134, w: 28, h: 140 },
  { x: 21, y: 168, w: 56, h: 42, sofa: 1 }, { x: 21, y: 240, w: 57, h: 45, sofa: 1 },
  { x: 20, y: 310, w: 57, h: 44, sofa: 1 }, { x: 20, y: 377, w: 57, h: 44, sofa: 1 },
  { x: 141, y: 238, w: 56, h: 45 }, { x: 140, y: 304, w: 56, h: 43 }, { x: 141, y: 376, w: 56, h: 44 },
  { x: 239, y: 297, w: 56, h: 44 }, { x: 239, y: 375, w: 56, h: 44 },
];
function drawHall() {
  const svg = $('#hallMap'); svg.classList.add('static');
  HALL.forEach(o => {
    const cx = o.x + o.w / 2, cy = o.y + o.h / 2;
    if (o.room) {
      el('rect', { class: 'room', x: o.x, y: o.y, width: o.w, height: o.h, rx: 12, 'stroke-width': 2 }, svg);
      const lbl = el('text', { class: 'hall-t dep room-lbl', x: cx, y: cy - 2 }, svg);
      o.t.split(' ').forEach((w, k) => { el('tspan', { x: cx, dy: k ? 13 : 0 }, lbl).textContent = w; }); return;
    }
    if (o.bar) {
      el('rect', { class: 'bar-body', x: o.x, y: o.y, width: o.w, height: o.h, rx: 6 }, svg);
      el('text', { class: 'hall-t', x: cx, y: cy, transform: `rotate(-90 ${cx} ${cy})`, dy: 4 }, svg).textContent = 'БАР'; return;
    }
    const g = el('g', { class: 'tbl' + (o.dep ? ' deposit' : '') }, svg);
    if (o.sofa) el('rect', { class: 'sofa', x: o.x - 10, y: o.y + 4, width: 8, height: o.h - 8, rx: 4 }, g);
    el('rect', { class: 'body', x: o.x, y: o.y, width: o.w, height: o.h, rx: 9 }, g);
    if (o.t) el('text', { class: 'hall-t' + (o.dep ? ' dep' : ''), x: cx, y: cy + 4 }, g).textContent = o.t;
  });
  el('path', { class: 'screen-arc', d: 'M22 478 Q204 455 386 478' }, svg);
  el('text', { class: 'screen-label', x: 204, y: 506 }, svg).textContent = 'ЭКРАН';
}
drawHall();

(function snow() {
  const cv = $('#snow'), ctx = cv.getContext('2d');
  if (!ctx) return;
  let W, H, flakes = [];
  const N = 40, dpr = Math.min(window.devicePixelRatio || 1, 2);
  const mk = (top) => ({ x: Math.random() * W, y: top ? -10 : Math.random() * H, r: 0.8 + Math.random() * 1.8,
    v: 0.4 + Math.random() * 1, a: Math.random() * 6.28, s: 0.005 + Math.random() * 0.015, o: 0.18 + Math.random() * 0.32 });
  function resize() {
    W = innerWidth; H = innerHeight; cv.width = W * dpr; cv.height = H * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    flakes = Array.from({ length: N }, () => mk(false));
  }
  function tick() {
    if (!document.hidden) {
      ctx.clearRect(0, 0, W, H);
      for (const f of flakes) {
        f.y += f.v; f.a += f.s; f.x += Math.sin(f.a) * 0.6;
        if (f.y > H + 10) Object.assign(f, mk(true));
        ctx.beginPath(); ctx.arc(f.x, f.y, f.r, 0, 6.283);
        ctx.fillStyle = `rgba(255,255,255,${f.o})`; ctx.fill();
      }
    }
    requestAnimationFrame(tick);
  }
  addEventListener('resize', resize); resize(); tick();
})();

function resetUI() {
  $('#done').classList.remove('show');
  closeSheet(); $('#sheet').reset();
  sending = false; $('#sSubmit').disabled = false;
  setLevel('main'); show('home');
}
function refreshTime() {
  const current = moscowNowInput();
  dt.min = current;
  if (!dt.value || dt.value < current) {
    dt.value = nextAvailableStart();
  }
}
document.addEventListener('visibilitychange', () => {
  if (document.hidden) return;
  if ($('#done').classList.contains('show')) resetUI();
  refreshTime();
  if (!PLACES.length) init();
  if (cur === 'booking') loadBusy();
});
addEventListener('pageshow', e => { if (e.persisted) location.reload(); });

function updateOpenStatus() {
  const el = $('#openStatus'); if (!el) return;
  const p = moscowParts(), now = Date.now(), H = 3600e3;
  const shift = off => {
    const d = new Date(Date.UTC(p.year, p.month - 1, p.day + off)), h = HOURS[d.getUTCDay()];
    const base = Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate());
    const open = base + (h.open - 3) * H;
    return { wd: d.getUTCDay(), h, open, close: base + (h.close - 3) * H + (h.close <= h.open ? 24 * H : 0) };
  };
  const hh = n => pad(n) + ':00';
  let activeWd = shift(0).wd, text = '', cls = '';
  const cur = [-1, 0].map(shift).find(s => now >= s.open && now < s.close);
  if (cur) { activeWd = cur.wd; text = 'Открыто · закроемся в ' + hh(cur.h.close); cls = 'open-ok'; }
  else {
    const nx = [0, 1].map(shift).find(s => s.open > now);
    text = 'Закрыто · откроемся ' + (nx.wd === shift(0).wd ? '' : 'завтра ') + 'в ' + hh(nx.h.open); cls = 'open-closed';
  }
  el.textContent = text; el.className = cls;
  document.querySelectorAll('.hours-list>div').forEach(r => r.classList.toggle('today', r.dataset.days.split(',').includes(String(activeWd))));
}
updateOpenStatus(); setInterval(updateOpenStatus, 60e3);

init();

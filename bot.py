import asyncio, hashlib, hmac, html, json, logging, os, sqlite3, time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qsl
from zoneinfo import ZoneInfo

from aiohttp import web
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (BotCommand, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup,
                           MenuButtonWebApp, Message, WebAppInfo)

from google_creds import CredsError, get_credentials
from sheets import Sheets

log = logging.getLogger("myata")

TOKEN = os.environ["BOT_TOKEN"]
STAFF_TOKEN = os.environ["STAFF_BOT_TOKEN"]
STAFF_IDS = {int(x) for x in os.environ["STAFF_IDS"].replace(" ", "").split(",") if x}
STAFF_GROUP_ID = int(os.getenv("STAFF_GROUP_ID") or 0)
STAFF_TOPIC_ID = int(os.getenv("STAFF_TOPIC_ID") or 0)
WEBAPP_URL = os.environ["WEBAPP_URL"].rstrip("/")
PORT = int(os.getenv("PORT", "8080"))
TZ = ZoneInfo("Europe/Moscow")
DURATION = timedelta(hours=int(os.getenv("BOOKING_HOURS", "3")))
SHEET_ID = os.getenv("SHEET_ID")

WEB = Path(__file__).parent / "webapp"
class _Places(dict):
    def __missing__(self, k): return {"id": k, "name": f"Столик {k}"}
TABLES = _Places({t["id"]: t for t in json.loads((WEB / "tables.json").read_text("utf-8"))["tables"]})
DB = Path(__file__).parent / "bookings.db"
esc = html.escape

STATUS_RU = {"new": "⏳ ожидает", "confirmed": "✅ подтверждена", "arrived": "🙋 гость пришёл",
             "noshow": "🚫 не пришёл", "rejected": "❌ отклонена", "cancelled": "↩️ отменена"}
ACTIVE = ("new", "confirmed", "arrived")

GUEST_BOT: Bot = None
STAFF_BOT: Bot = None
SHEETS: Sheets | None = None
SHEETS_LOCK = asyncio.Lock()
_tasks: set = set()

def db():
    c = sqlite3.connect(DB); c.row_factory = sqlite3.Row; return c

def init_db():
    with db() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS bookings(
            id INTEGER PRIMARY KEY AUTOINCREMENT, table_id TEXT, start TEXT, guests INT, name TEXT, phone TEXT,
            comment TEXT, user_id INT, username TEXT, status TEXT DEFAULT 'new', created TEXT, handled_by TEXT)""")
        c.execute("""CREATE TABLE IF NOT EXISTS guests(
            user_id INTEGER PRIMARY KEY, username TEXT, name TEXT, phone TEXT, first_seen TEXT, last_seen TEXT)""")
        for col in ("handled_by TEXT", "hours INT", "total INT"):
            try: c.execute(f"ALTER TABLE bookings ADD COLUMN {col}")
            except sqlite3.OperationalError: pass

OPERATING_HOURS = {
    0: (12, 2), 1: (12, 2), 2: (12, 2), 3: (12, 2),
    4: (12, 4), 5: (14, 4), 6: (12, 2),
}

def now(): return datetime.now(TZ).replace(tzinfo=None)

def is_open_for_booking(start):
    for offset in (0, -1):
        shift_day = (start + timedelta(days=offset)).date()
        opening, closing = OPERATING_HOURS[shift_day.weekday()]
        opens = datetime.combine(shift_day, datetime.min.time()).replace(hour=opening)
        closes = datetime.combine(shift_day, datetime.min.time()).replace(hour=closing)
        if closing <= opening:
            closes += timedelta(days=1)
        if opens <= start and start + timedelta(minutes=40) <= closes:
            return True
    return False

def tariff_quote(t, start, hours=None):
    day = start.date() if start.hour >= 12 else start.date() - timedelta(days=1)
    midnight = datetime.combine(day, datetime.min.time())
    a = int((start - midnight).total_seconds() // 60)
    opening, closing = OPERATING_HOURS[day.weekday()]
    close = (closing + (24 if closing <= opening else 0)) * 60
    rules = [r for r in t["tariff"] if (day.weekday() + 1) % 7 in r["days"]]
    min_h = next(r["min"] for r in rules if r["from"] * 60 <= a < r["to"] * 60)
    max_h = max(1, (close - a) // 60)
    hours = hours or min(min_h, max_h)
    b = min(a + hours * 60, close)
    parts = []
    for r in rules:
        m = min(b, r["to"] * 60) - max(a, r["from"] * 60)
        if m > 0: parts.append((m, r["rate"]))
    return {"min": min_h, "max": max_h, "hours": hours, "end": midnight + timedelta(minutes=b),
            "len": f"{hours} ч" if b - a >= 60 else f"{b - a} мин", "parts": parts,
            "total": int(sum(m * rate for m, rate in parts) / 60 + 0.5)}

def rub(n): return f"{n:,}".replace(",", " ") + " ₽"

def price_line(r, guest=False):
    t = TABLES[r["table_id"]]
    if r["hours"]:
        start = datetime.fromisoformat(r["start"]); q = tariff_quote(t, start, r["hours"])
        s = f"\n⏱ {start:%H:%M}–{q['end']:%H:%M} ({q['len']})\n💰 {charge_label(t)}: "
        if guest:
            s += f"{rub(q['parts'][0][1])}/час"
            at = start
            for (m, _), (_, rate) in zip(q["parts"], q["parts"][1:]):
                at += timedelta(minutes=m); s += f", с {at:%H:%M} — {rub(rate)}/час"
            return s
        s += rub(r["total"])
        if q["total"] == r["total"]:
            s += " (" + " + ".join(f"{m / 60:.2f}".rstrip("0").rstrip(".").replace(".", ",") + f" ч × {rub(rate)}" for m, rate in q["parts"]) + ")"
        return s
    return f"\n💰 {charge_label(t)}: {rub(t['deposit'])}/час" if t.get("deposit") else ""

def stamp(): return now().strftime("%d.%m.%Y %H:%M")

def parse_dt(s):
    try: return datetime.strptime(s, "%Y-%m-%dT%H:%M")
    except (TypeError, ValueError): return None

def fmt(iso): return datetime.fromisoformat(iso).strftime("%d.%m в %H:%M")

def get_booking(bid):
    with db() as c: return c.execute("SELECT * FROM bookings WHERE id=?", (bid,)).fetchone()

def busy_tables(start):
    with db() as c:
        rows = c.execute(f"SELECT table_id, start FROM bookings WHERE status IN {ACTIVE}").fetchall()
    return sorted({r["table_id"] for r in rows if not TABLES[r["table_id"]].get("shared")
                   and abs(datetime.fromisoformat(r["start"]) - start) < DURATION})

def touch_guest(uid, username=None, tg_name=None, form_name=None, phone=None):
    with db() as c:
        c.execute("INSERT OR IGNORE INTO guests(user_id, first_seen) VALUES(?,?)", (uid, stamp()))
        c.execute("UPDATE guests SET username=?, last_seen=? WHERE user_id=?", (username, stamp(), uid))
        if tg_name: c.execute("UPDATE guests SET name=? WHERE user_id=? AND COALESCE(name,'')=''", (tg_name, uid))
        if form_name: c.execute("UPDATE guests SET name=?, phone=? WHERE user_id=?", (form_name, phone, uid))

def guest_row(uid):
    with db() as c:
        g = c.execute("SELECT * FROM guests WHERE user_id=?", (uid,)).fetchone()
        if not g: return None
        cnt = lambda q: c.execute(f"SELECT COUNT(*) FROM bookings WHERE user_id=? {q}", (uid,)).fetchone()[0]
        return [uid, g["username"] or "", g["name"] or "", g["phone"] or "", g["first_seen"] or "", g["last_seen"] or "",
                cnt(""), cnt("AND status='arrived'"), cnt("AND status IN ('cancelled','rejected')"), cnt("AND status='noshow'")]

def charge_label(t): return "Аренда" if t["id"] == "t5" else "Депозит"

def booking_row(b):
    t = TABLES[b["table_id"]]; d = datetime.fromisoformat(b["start"])
    comment = b["comment"] or ""
    if b["hours"]:
        q = tariff_quote(t, d, b["hours"]); comment = f"[{q['len']}, до {q['end']:%H:%M}] {comment}".strip()
    return [b["id"], b["created"], d.strftime("%d.%m.%Y"), d.strftime("%H:%M"), t["name"], b["guests"], b["name"],
            b["phone"], f"@{b['username']}" if b["username"] else str(b["user_id"]), comment,
            b["total"] if b["hours"] else t.get("deposit", 0), STATUS_RU[b["status"]], b["handled_by"] or ""]

async def sync_sheets(uid=None, bid=None):
    if not SHEETS: return
    try:
        g = guest_row(uid) if uid else None
        b = booking_row(get_booking(bid)) if bid else None
        async with SHEETS_LOCK:
            await asyncio.to_thread(SHEETS.sync, g, b)
    except Exception: log.exception("Не удалось записать в Google Таблицу")

def background(coro):
    t = asyncio.create_task(coro); _tasks.add(t); t.add_done_callback(_tasks.discard)

async def notify_staff(text, kb=None):
    targets = [STAFF_GROUP_ID] if STAFF_GROUP_ID else sorted(STAFF_IDS)
    sent = False
    for chat in targets:
        try:
            kwargs = {}
            if STAFF_GROUP_ID and chat == STAFF_GROUP_ID and STAFF_TOPIC_ID:
                kwargs["message_thread_id"] = STAFF_TOPIC_ID

            await STAFF_BOT.send_message(chat, text, reply_markup=kb, **kwargs)
            sent = True
        except Exception as e:
            log.warning("Не удалось отправить в чат %s: %s", chat, e)

    if not sent and STAFF_GROUP_ID:
        for uid in sorted(STAFF_IDS):
            try: await STAFF_BOT.send_message(uid, text, reply_markup=kb)
            except Exception as e: log.warning("Сотрудник %s не получил сообщение: %s", uid, e)

async def notify_guest(uid, text, kb=None):
    try: await GUEST_BOT.send_message(uid, text, reply_markup=kb)
    except Exception: log.warning("Гость %s недоступен", uid)

def card(r):
    t = TABLES[r["table_id"]]
    dep = price_line(r)
    who = f"@{r['username']}" if r["username"] else '<a href="tg://user?id=%s">профиль</a>' % r["user_id"]
    s = (f"<b>Бронь №{r['id']}</b> · {STATUS_RU[r['status']]}\n{esc(t['name'])}\n"
         f"🗓 {fmt(r['start'])} · {r['guests']} гост.{dep}\n👤 {esc(r['name'])} · {esc(r['phone'])} · {who}")
    if r["comment"]: s += f"\n💬 {esc(r['comment'])}"
    if r["handled_by"]: s += f"\n<i>Обработал: {esc(r['handled_by'])}</i>"
    return s

def card_kb(r):
    b = lambda text, act: InlineKeyboardButton(text=text, callback_data=f"st:{act}:{r['id']}")
    rows = []
    if r["status"] == "new":
        rows.append([b("✅ Подтвердить", "ok"), b("❌ Отклонить", "no")])
    rows.append([InlineKeyboardButton(text="📋 Ближайшие брони", callback_data="near")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def open_kb():
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="✅ Забронировать стол", web_app=WebAppInfo(url=WEBAPP_URL))]])

def main_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Забронировать стол", web_app=WebAppInfo(url=WEBAPP_URL))],
        [InlineKeyboardButton(text="📋 Мои брони", callback_data="my")]])

def check_init_data(init_data):
    data = dict(parse_qsl(init_data, keep_blank_values=True))
    got = data.pop("hash", None)
    if not got: return None
    check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    secret = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    if not hmac.compare_digest(hmac.new(secret, check.encode(), hashlib.sha256).hexdigest(), got): return None
    if time.time() - int(data.get("auth_date", 0)) > 86400: return None
    try: return json.loads(data["user"])
    except Exception: return None

async def api_booked(req):
    start = parse_dt(req.query.get("start"))
    if not start: return web.json_response({"error": "bad start"}, status=400)
    return web.json_response({"booked": []})

async def api_book(req):
    try: d = await req.json()
    except Exception: return web.json_response({"error": "bad json"}, status=400)
    user = check_init_data(d.get("initData", ""))
    if not user: return web.json_response({"error": "Откройте приложение из Telegram"}, status=403)

    t = TABLES.get(d.get("table")); start = parse_dt(d.get("start"))
    name = str(d.get("name", "")).strip()[:60]; phone = str(d.get("phone", "")).strip()[:20]
    comment = str(d.get("comment", "")).strip()[:200]
    try: guests = int(d.get("guests"))
    except (TypeError, ValueError): guests = 0
    if not t or not start or len(name) < 2 or not 10 <= sum(ch.isdigit() for ch in phone) <= 11:
        return web.json_response({"error": "Проверьте данные"}, status=400)
    if start < now(): return web.json_response({"error": "Нельзя забронировать задним числом"}, status=400)
    if not is_open_for_booking(start):
        return web.json_response({"error": "Выбранное время не входит в график работы"}, status=400)
    if not 1 <= guests <= 999:
        return web.json_response({"error": "Укажите число гостей"}, status=400)

    hours = total = None
    if t.get("tariff"):
        q = tariff_quote(t, start)
        try: hours = int(d.get("hours"))
        except (TypeError, ValueError):
            return web.json_response({"error": "Условия обновились. Закройте и откройте приложение заново"}, status=400)
        if not 1 <= hours <= q["max"]:
            return web.json_response({"error": f"До закрытия можно забронировать не больше {q['max']} ч"}, status=400)
        total = tariff_quote(t, start, hours)["total"]

    uid = user["id"]
    with db() as c:
        bid = c.execute("INSERT INTO bookings(table_id,start,guests,name,phone,comment,user_id,username,created,hours,total) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        (t["id"], start.isoformat(), guests, name, phone, comment, uid, user.get("username"), stamp(), hours, total)).lastrowid
    touch_guest(uid, user.get("username"), form_name=name, phone=phone)
    r = get_booking(bid)

    await notify_staff("🆕 " + card(r), card_kb(r))
    dep = price_line(r, guest=True)
    await notify_guest(uid, f"✅ Заявка принята\nМесто: {esc(t['name'])}, {fmt(r['start'])}, {guests} гост.{dep}\n"
                            "Администратор подтвердит бронь здесь же. Мои брони — /my")
    background(sync_sheets(uid, bid))
    return web.json_response({"ok": True, "id": bid})

guest_router = Router()

@guest_router.message(CommandStart())
async def g_start(m: Message, command: CommandObject):
    u = m.from_user
    touch_guest(u.id, u.username, tg_name=u.full_name)
    background(sync_sheets(uid=u.id))
    if command.args == "my": return await show_my(m, u.id)
    if command.args == "book":
        return await m.answer("Отлично! 💚 Чтобы забронировать стол, нажмите кнопку ниже:", reply_markup=open_kb())
    await m.answer("Добро пожаловать в <b>Мяту Lounge</b> 🌿\nЛенинский проспект 99\n\nЧто хотите сделать?", reply_markup=main_kb())

async def show_my(msg: Message, uid):
    with db() as c:
        rows = c.execute("SELECT * FROM bookings WHERE user_id=? AND status IN ('new','confirmed') AND start>=? ORDER BY start",
                         (uid, now().isoformat())).fetchall()
    if not rows: return await msg.answer("У вас пока нет броней.", reply_markup=open_kb())
    for r in rows:
        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Отменить бронь", callback_data=f"cancel:{r['id']}")]])
        await msg.answer(f"<b>{esc(TABLES[r['table_id']]['name'])}</b>\n{fmt(r['start'])} · {r['guests']} гост. · {STATUS_RU[r['status']]}{price_line(r, guest=True)}", reply_markup=kb)

@guest_router.message(Command("my"))
async def g_my(m: Message): await show_my(m, m.from_user.id)

@guest_router.callback_query(F.data == "my")
async def g_my_btn(cb: CallbackQuery):
    try: await cb.answer()
    except TelegramBadRequest: pass
    await show_my(cb.message, cb.from_user.id)

@guest_router.callback_query(F.data.startswith("cancel:"))
async def g_cancel(cb: CallbackQuery):
    bid = int(cb.data.split(":")[1])
    r = get_booking(bid)
    if not r or r["user_id"] != cb.from_user.id or r["status"] not in ("new", "confirmed"):
        return await cb.answer("Нельзя отменить", show_alert=True)
    with db() as c: c.execute("UPDATE bookings SET status='cancelled', handled_by='гость' WHERE id=?", (bid,))
    await cb.message.edit_text("Бронь отменена.")
    await notify_staff("🚫 Гость отменил бронь\n" + card(get_booking(bid)))
    background(sync_sheets(r["user_id"], bid))
    try: await cb.answer()
    except TelegramBadRequest: pass

@guest_router.message()
async def g_any(m: Message):
    u = m.from_user
    touch_guest(u.id, u.username, tg_name=u.full_name)
    await m.answer("Здравствуйте! 🌿 Могу помочь забронировать стол или показать ваши брони:", reply_markup=main_kb())

SECRETARY_COOLDOWN = float(os.getenv("SECRETARY_COOLDOWN_H", "0")) * 3600
MINIAPP_LINK = os.getenv("MINIAPP_LINK", "").strip()
BOT_USERNAME = os.getenv("BOT_USERNAME", "").lstrip("@")
SECRETARY_TEXT = ("🌿 Приветствуем тебя в <b>Мята Lounge Ленинский!</b>\n"
                  "Я — твой виртуальный помощник. С моей помощью ты можешь быстро и удобно забронировать столик или VIP-комнату.\n"
                  "<b>🥂 Хочешь забронировать столик или VIP-комнату?</b>\n"
                  "Нажми на кнопку ниже, чтобы перейти к бронированию.\n"
                  "Если у тебя возникнут дополнительные вопросы, ты можешь связаться с нашим администратором по телефону:\n"
                  "📞 +7(925)901-44-59\n"
                  "Будем рады видеть тебя в гостях! 💚")
_biz_owner: dict = {}
_biz_last: dict = {}

async def _biz_owner_id(conn_id):
    if conn_id not in _biz_owner:
        try: _biz_owner[conn_id] = (await GUEST_BOT.get_business_connection(conn_id)).user.id
        except Exception: _biz_owner[conn_id] = 0
    return _biz_owner[conn_id]

def _biz_kb():
    book = MINIAPP_LINK or f"https://t.me/{BOT_USERNAME}?start=book"
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Забронировать стол", url=book)],
        [InlineKeyboardButton(text="📋 Мои брони", url=f"https://t.me/{BOT_USERNAME}?start=my")]])

if hasattr(guest_router, "business_message"):
    @guest_router.business_connection()
    async def biz_connection(bc):
        _biz_owner[bc.id] = bc.user.id
        log.info("Бизнес-подключение %s %s", bc.id, "включено" if bc.is_enabled else "отключено")

    @guest_router.business_message()
    async def biz_message(m: Message):
        if m.chat.type != "private" or not m.from_user or m.from_user.is_bot: return
        cid, key, now_ = m.business_connection_id, (m.business_connection_id, m.chat.id), time.time()
        if m.from_user.id == await _biz_owner_id(cid):
            _biz_last[key] = now_; return
        if now_ - _biz_last.get(key, 0) < SECRETARY_COOLDOWN: return
        _biz_last[key] = now_
        try: await GUEST_BOT.send_message(m.chat.id, SECRETARY_TEXT, business_connection_id=cid, reply_markup=_biz_kb())
        except Exception: log.exception("Секретарь не смог ответить")

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject
from aiogram.dispatcher.event.bases import SkipHandler

class StaffGuard(BaseMiddleware):
    async def __call__(self, handler, event: TelegramObject, data):
        user = getattr(event, "from_user", None)
        chat = None
        if isinstance(event, Message): chat = event.chat
        elif isinstance(event, CallbackQuery) and event.message: chat = event.message.chat

        if STAFF_GROUP_ID and chat and chat.id == STAFF_GROUP_ID:
            return await handler(event, data)
        if chat and chat.type == "private" and user and user.id in STAFF_IDS:
            return await handler(event, data)
        raise SkipHandler()

staff_router = Router()
staff_router.message.middleware(StaffGuard())
staff_router.callback_query.middleware(StaffGuard())

staff_fallback = Router()

@staff_fallback.message(Command("id"))
async def s_id(m: Message):
    thread_id = m.message_thread_id
    text = f"ID группы: <code>{m.chat.id}</code>\nВаш ID: <code>{m.from_user.id}</code>"
    if thread_id:
        text += f"\n<b>ID этой темы (подчата):</b> <code>{thread_id}</code>"
    else:
        text += "\n<i>(Вы написали в общий чат, ID темы отсутствует)</i>"
    await m.answer(text)

@staff_fallback.callback_query()
async def s_denied_cb(cb: CallbackQuery):
    await cb.answer()

@staff_router.message(CommandStart())
async def s_start(m: Message):
    await m.answer("Бот сотрудников <b>Мята Lounge</b> 🌿\nСюда приходят новые брони с кнопками подтверждения.")

@staff_router.message(Command("clear"))
async def s_clear(m: Message):
    if m.from_user.id not in STAFF_IDS:
        return await m.answer("У вас нет прав для этой команды.")

    with db() as c:
        c.execute("DELETE FROM bookings")
        c.execute("DELETE FROM sqlite_sequence WHERE name='bookings'")

    await m.answer("✅ Брони улетели на гаити.")

async def send_cards(m: Message, title, rows, limit=25):
    if not rows: return await m.answer(f"{title}\nБроней нет.")
    await m.answer(f"{title}\nВсего: {len(rows)}")
    visible_rows = rows if limit is None else rows[:limit]
    for r in visible_rows:
        await m.answer(card(r), reply_markup=card_kb(r))
    if limit is not None and len(rows) > limit:
        await m.answer(f"…и ещё {len(rows) - limit}.")

@staff_router.callback_query(F.data == "near")
async def s_near(cb: CallbackQuery):
    with db() as c:
        rows = c.execute(
            "SELECT * FROM bookings "
            "WHERE start>=? AND status IN ('new','confirmed','arrived') "
            "ORDER BY start",
            (now().isoformat(),)
        ).fetchall()
    await cb.answer()
    await send_cards(cb.message, "📋 Ближайшие брони", rows, limit=None)

TRANSITIONS = {"ok": ("new", "confirmed"), "no": ("new", "rejected")}

@staff_router.callback_query(F.data.startswith("st:"))
async def s_decide(cb: CallbackQuery):
    _, act, bid = cb.data.split(":"); bid = int(bid)
    if act not in TRANSITIONS:
        return await cb.answer("Это действие больше недоступно", show_alert=True)
    r = get_booking(bid)
    if not r: return await cb.answer("Бронь не найдена", show_alert=True)
    allowed, new_status = TRANSITIONS[act]
    if r["status"] not in ((allowed,) if isinstance(allowed, str) else allowed):
        await cb.answer(f"Уже: {STATUS_RU[r['status']]}", show_alert=True)
    else:
        with db() as c: c.execute("UPDATE bookings SET status=?, handled_by=? WHERE id=?", (new_status, cb.from_user.full_name, bid))
        r = get_booking(bid)
        t = TABLES[r["table_id"]]
        if act == "ok":
            await notify_guest(r["user_id"], f"✅ Бронь подтверждена!\nМесто: {esc(t['name'])}, {fmt(r['start'])}{price_line(r, guest=True)}\nЖдём вас 🌿")
        elif act == "no":
            await notify_guest(r["user_id"], f"😔 К сожалению, бронь не удалось подтвердить. Попробуйте другое время:", open_kb())
        background(sync_sheets(r["user_id"], bid))
        await cb.answer("Готово")
    try: await cb.message.edit_text(("🆕 " if r["status"] == "new" else "") + card(r), reply_markup=card_kb(r))
    except TelegramBadRequest: pass

async def connect_sheets():
    if not SHEET_ID:
        log.warning("Google Таблица отключена: не задана переменная SHEET_ID")
        return None
    try: creds = get_credentials()
    except CredsError as e:
        log.error("Google Таблица отключена: %s", e)
        return None
    sheets = await asyncio.to_thread(Sheets, creds, SHEET_ID)
    log.info("Google Таблица подключена")
    return sheets

async def main():
    global GUEST_BOT, STAFF_BOT, SHEETS, BOT_USERNAME
    logging.basicConfig(level=logging.INFO)
    init_db()
    SHEETS = await connect_sheets()

    props = DefaultBotProperties(parse_mode="HTML")
    GUEST_BOT, STAFF_BOT = Bot(TOKEN, default=props), Bot(STAFF_TOKEN, default=props)
    BOT_USERNAME = BOT_USERNAME or (await GUEST_BOT.get_me()).username
    gdp, sdp = Dispatcher(), Dispatcher()
    gdp.include_router(guest_router)

    sdp.include_router(staff_router)
    sdp.include_router(staff_fallback)

    @web.middleware
    async def no_cache(req, handler):
        resp = await handler(req); resp.headers["Cache-Control"] = "no-cache, must-revalidate"; return resp

    app = web.Application(middlewares=[no_cache])
    app.router.add_get("/api/booked", api_booked)
    app.router.add_post("/api/book", api_book)
    app.router.add_get("/", lambda r: web.FileResponse(WEB / "index.html"))
    app.router.add_static("/", WEB)
    runner = web.AppRunner(app); await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()

    await GUEST_BOT.set_chat_menu_button(menu_button=MenuButtonWebApp(text="Забронировать", web_app=WebAppInfo(url=WEBAPP_URL)))
    await GUEST_BOT.set_my_commands([BotCommand(command="start", description="Забронировать столик"), BotCommand(command="my", description="Мои брони")])

    try:
        await asyncio.gather(
            gdp.start_polling(GUEST_BOT, handle_signals=False),
            sdp.start_polling(STAFF_BOT, handle_signals=False)
        )
    finally:
        log.info("Завершение работы, закрываем сессии...")
        await GUEST_BOT.session.close()
        await STAFF_BOT.session.close()

if __name__ == "__main__":
    asyncio.run(main())

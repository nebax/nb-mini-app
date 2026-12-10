"""NB Tutorial Service bot – payments, yearly (Hamle 1) access, /myaccess, /stats.
Secrets come from environment variables (Render > Environment), never from the code."""
import os, json, asyncio, threading, hmac, hashlib, time, pathlib, datetime as dt
from urllib.parse import parse_qsl
from zoneinfo import ZoneInfo
import requests
from flask import Flask, request, Response, send_from_directory
from telegram import Update, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb, WebAppInfo
from telegram.ext import (ApplicationBuilder, CommandHandler, CallbackQueryHandler,
                          MessageHandler, filters, ContextTypes)

BOT_TOKEN = os.environ["9245323400:AAGVDTelxTavL12dSWL-xnagya2aaoC7rQQ"]
ADMIN_GROUP_ID = int(os.getenv("ADMIN_GROUP_ID", "-1003871242942"))
ADMIN_IDS = {int(x) for x in os.getenv("1751874610", "").split(",") if x.strip()}   # your Telegram ID
MINI_APP_URL = os.getenv("MINI_APP_URL") or os.environ["RENDER_EXTERNAL_URL"]   # your Render address (https://...onrender.com)
R_URL, R_TOK = os.environ["https://humble-camel-190106.upstash.io"], os.environ["********"]

PACKAGES = {   # key: (button, price ETB, what is included)
    "grade_9":      ("📗 Grade 9 Student", 200, "All Grade 9 subjects, unit by unit"),
    "grade_10":     ("📙 Grade 10 Student", 200, "All Grade 10 subjects, unit by unit"),
    "grade_11_nat": ("🧪 Grade 11 Natural Science", 200, "All Grade 11 Natural Science subjects"),
    "grade_11_soc": ("📜 Grade 11 Social Science", 200, "All Grade 11 Social Science subjects"),
    "grade_12_nat": ("🔬 Grade 12 Natural Science", 300, "Grade 12 units + Entrance exam practice"),
    "grade_12_soc": ("📚 Grade 12 Social Science", 300, "Grade 12 units + Entrance exam practice"),
}
pretty = lambda k: PACKAGES[k][0].split(" ", 1)[1]

# ---------- database (Upstash Redis over HTTPS) ----------
def _redis(*cmd):
    r = requests.post(R_URL, headers={"Authorization": f"Bearer {R_TOK}"}, json=list(cmd), timeout=10)
    r.raise_for_status()
    return r.json()["result"]
async def rd(*cmd): return await asyncio.to_thread(_redis, *cmd)

# ---------- yearly season: every access ends at Hamle 1 (July 8, 00:00 Ethiopian time) ----------
EAT = ZoneInfo("Africa/Addis_Ababa")
def season_end(now=None):
    now = now or dt.datetime.now(EAT)
    y = now.year if now < dt.datetime(now.year, 7, 8, tzinfo=EAT) else now.year + 1
    return dt.datetime(y, 7, 8, tzinfo=EAT)
def season(): return season_end().year
def until_text():
    e = season_end(); return f"Hamle 1, {e.year - 8} E.C. (July 8, {e.year})"
def acc_key(grade, s=None): return f"acc:{s or season()}:{grade}"

# ---------- web server: shows the mini app + the locked question API (also keeps Render awake) ----------
BASE = pathlib.Path(__file__).parent
GRADES = ["G9", "G10", "G11_NAT", "G11_SOC", "G12_NAT", "G12_SOC"]
gkey = lambda g: "grade_" + g[1:].lower()                         # G11_NAT -> grade_11_nat
web = Flask(__name__, static_folder=None)

def _pipeline(cmds):
    r = requests.post(R_URL + "/pipeline", headers={"Authorization": f"Bearer {R_TOK}"}, json=cmds, timeout=10)
    r.raise_for_status()
    return [x["result"] for x in r.json()]

def verify(init_data):                                           # checks Telegram's signature
    if not init_data: return None
    d = dict(parse_qsl(init_data, keep_blank_values=True)); h = d.pop("hash", None)
    if not h: return None
    check = "\n".join(f"{k}={d[k]}" for k in sorted(d))
    secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
    if not hmac.compare_digest(hmac.new(secret, check.encode(), hashlib.sha256).hexdigest(), h): return None
    try:
        if time.time() - int(d.get("auth_date", "0")) > 86400: return None
        return int(json.loads(d["user"])["id"])
    except Exception: return None

def owned_grades(uid):                                           # grades this student paid for this season
    if uid in ADMIN_IDS: return GRADES[:]
    s = season()
    res = _pipeline([["SISMEMBER", acc_key(gkey(g), s), str(uid)] for g in GRADES])
    return [g for g, x in zip(GRADES, res) if x == 1]

def out(obj, code=200, raw=False):
    return Response(obj if raw else json.dumps(obj), status=code, mimetype="application/json", headers={"Cache-Control": "no-store"})

@web.route("/")
def index(): return send_from_directory(BASE / "static", "index.html")
@web.route("/health")
def health(): return "NB Tutorial Bot is alive and running!"

@web.route("/api/q")
def api_q():
    uid = verify(request.headers.get("X-Init-Data"))
    if not uid: return out({"error": "open from the bot"}, 401)
    owned = owned_grades(uid)
    g, s = request.args.get("g"), request.args.get("s", "")
    if not g: return out({"grades": owned, "until": until_text()})
    if g not in GRADES or not s or not all(c.islower() and c.isalnum() or c.isdigit() or c == "-" for c in s):
        return out({"error": "bad request"}, 400)
    if g not in owned: return out({"error": "locked"}, 403)
    f = BASE / "private" / "q" / g / f"{s}.json"
    return out(f.read_text(encoding="utf-8"), raw=True) if f.is_file() else out({}, 404)

@web.route("/api/progress", methods=["GET", "POST"])
def api_progress():
    uid = verify(request.headers.get("X-Init-Data"))
    if not uid: return out({"error": "open from the bot"}, 401)
    key = f"prog:{season()}:{uid}"
    if request.method == "POST":
        b = request.get_json(silent=True) or {}; k, c, n = b.get("k"), b.get("c"), b.get("n")
        ok = isinstance(k, str) and len(k) <= 160 and k.split("/")[0] in GRADES
        ok = ok and all(type(x) is int for x in (c, n)) and 1 <= n <= 300 and 0 <= c <= n
        if not ok: return out({"error": "bad request"}, 400)
        if k.split("/")[0] not in owned_grades(uid): return out({"error": "locked"}, 403)
        try: old = json.loads(_redis("HGET", key, k) or "null")
        except Exception: old = None
        keep = old and old["b"] / old["n"] >= c / n
        rec = {"b": old["b"] if keep else c, "n": old["n"] if keep else n, "l": c, "a": (old["a"] if old else 0) + 1}
        _redis("HSET", key, k, json.dumps(rec))
        return out(rec)
    flat = _redis("HGETALL", key) or []
    return out({flat[i]: json.loads(flat[i + 1]) for i in range(0, len(flat), 2)})

def run_web():
    from waitress import serve
    serve(web, host="0.0.0.0", port=int(os.getenv("PORT", 10000)), threads=8)

def portal_kb(): return Kb([[Btn("🚀 Open NB Exam Portal", web_app=WebAppInfo(url=MINI_APP_URL))]])
def is_admin(update: Update):
    u, c = update.effective_user, update.effective_chat
    return (u.id in ADMIN_IDS) if ADMIN_IDS else (c.id == ADMIN_GROUP_ID)

# ---------- student flow ----------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await rd("SADD", "users", update.effective_user.id)
    kb = Kb([[Btn(v[0], callback_data=f"select_{k}")] for k, v in PACKAGES.items()])
    await update.message.reply_text("👋 Welcome to <b>NB Tutorial Service</b>!\n\nPlease select your grade and stream below 👇🏽:",
                                    reply_markup=kb, parse_mode="HTML")

async def grade_selection(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query; await q.answer()
    key = q.data[len("select_"):]
    if key not in PACKAGES: return
    await rd("SET", f"pending:{q.from_user.id}", key, "EX", 604800)
    _, price, info = PACKAGES[key]
    text = (f"📌 <b>Selected Package:</b> {pretty(key)}\n💰 <b>Price:</b> {price} ETB\n📚 <b>Includes:</b> {info}\n"
            f"📅 <b>Valid until:</b> {until_text()}\n\n💳 <b>Payment Instructions:</b>\n"
            "Please transfer the amount via CBE or Telebirr, then send your payment receipt screenshot here!")
    await q.message.edit_text(text, parse_mode="HTML",
                              reply_markup=Kb([[Btn("💳 Payment Info (CBE / Telebirr)", callback_data="pay_info")]]))

async def payment_info(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query; await q.answer()
    await q.message.reply_text(
        "💳 <b>Official Payment Details</b>\n\n• <b>Telebirr Name:</b> Nebyu Endashaw\n• <b>Telebirr Number:</b> <code>0974539791</code>\n\n"
        "• <b>CBE Account Name:</b> Nebyu Endashaw\n• <b>CBE Account Number:</b> <code>1000724373686</code>\n\n"
        "📸 After the transfer, <b>send a screenshot of the receipt</b> here so our admin can verify and approve your access!",
        parse_mode="HTML")

async def handle_screenshot(update: Update, context: ContextTypes.DEFAULT_TYPE):
    m, user = update.message, update.effective_user
    if m.photo: fid, uniq, kind = m.photo[-1].file_id, m.photo[-1].file_unique_id, "photo"
    elif m.document and (m.document.mime_type or "").startswith("image/"):
        fid, uniq, kind = m.document.file_id, m.document.file_unique_id, "document"
    else:
        await m.reply_text("⚠️ Please send the receipt as an image (screenshot)."); return
    pkg = await rd("GET", f"pending:{user.id}")
    if not pkg or pkg not in PACKAGES:
        await m.reply_text("⚠️ Please select your grade package first using /start before sending payment proof."); return
    dup = await rd("SET", f"receipt:{uniq}", str(user.id), "NX", "EX", 31536000) is None
    caption = ("🔔 New Payment Verification Request!\n\n"
               f"👤 User: {user.full_name} (@{user.username or 'None'})\n🆔 User ID: {user.id}\n"
               f"📦 Package: {pretty(pkg)} — {PACKAGES[pkg][1]} ETB" + ("\n\n⚠️ THIS RECEIPT IMAGE WAS ALREADY SENT BEFORE" if dup else ""))
    kb = Kb([[Btn("✅ Approve", callback_data=f"approve|{user.id}|{pkg}"), Btn("❌ Reject", callback_data=f"reject|{user.id}|{pkg}")]])
    send = context.bot.send_photo if kind == "photo" else context.bot.send_document
    await send(chat_id=ADMIN_GROUP_ID, **{kind: fid}, caption=caption, reply_markup=kb)
    await m.reply_text("✅ Your payment screenshot has been submitted! We will verify it shortly.")

# ---------- admin decision (only the admin, only in the admin group, only once) ----------
async def admin_decision(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if q.message.chat_id != ADMIN_GROUP_ID or (ADMIN_IDS and q.from_user.id not in ADMIN_IDS):
        await q.answer("Not allowed", show_alert=True); return
    action, uid, pkg = q.data.split("|"); uid = int(uid)
    if pkg not in PACKAGES: await q.answer("Unknown package", show_alert=True); return
    if await rd("SET", f"decided:{q.message.chat_id}:{q.message.message_id}", action, "NX", "EX", 2592000) is None:
        await q.answer("Already handled", show_alert=True); return
    await q.answer()
    note = ""
    try:
        if action == "approve":
            await rd("SADD", acc_key(pkg), uid)
            await rd("RPUSH", "payments", json.dumps({"uid": uid, "pkg": pkg, "etb": PACKAGES[pkg][1],
                                                      "season": season(), "at": dt.datetime.now(EAT).isoformat()}))
            await context.bot.send_message(uid, f"🎉 <b>Payment Approved!</b> You now have full access to <b>{pretty(pkg)}</b>.\n"
                                           f"📅 Valid until {until_text()}.\n\nClick below to start practicing:",
                                           reply_markup=portal_kb(), parse_mode="HTML")
        else:
            await context.bot.send_message(uid, "❌ <b>Payment Rejected.</b> Your receipt could not be verified. "
                                           "Please contact support or re-submit a clear screenshot.", parse_mode="HTML")
    except Exception as e:
        note = f"\n⚠️ Could not message the student ({type(e).__name__})." + (" Access was saved." if action == "approve" else "")
    await q.message.edit_caption(caption=q.message.caption + ("\n\n✅ APPROVED" if action == "approve" else "\n\n❌ REJECTED") + note)

# ---------- extra commands ----------
async def myaccess(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    have = [k for k in PACKAGES if await rd("SISMEMBER", acc_key(k), uid)]
    if not have:
        await update.message.reply_text("You have no active access yet. Send /start to choose a package."); return
    await update.message.reply_text("✅ <b>Your active access</b>\n" + "\n".join(f"• {pretty(k)}" for k in have) +
                                    f"\n\n📅 Valid until {until_text()}", parse_mode="HTML", reply_markup=portal_kb())

async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update): return
    lines, total, money = [], 0, 0
    for k, (_, price, _) in PACKAGES.items():
        n = await rd("SCARD", acc_key(k)); total += n; money += n * price
        lines.append(f"• {pretty(k)}: {n}")
    users = await rd("SCARD", "users")
    await update.message.reply_text(f"📊 <b>Season until {until_text()}</b>\n" + "\n".join(lines) +
                                    f"\n\n💳 Paid packages: {total}\n💰 Income: {money} ETB\n👥 Bot users: {users}", parse_mode="HTML")

if __name__ == "__main__":
    threading.Thread(target=run_web, daemon=True).start()
    app = ApplicationBuilder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start, filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("myaccess", myaccess, filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("stats", stats))
    app.add_handler(CallbackQueryHandler(grade_selection, pattern="^select_"))
    app.add_handler(CallbackQueryHandler(payment_info, pattern="^pay_info$"))
    app.add_handler(CallbackQueryHandler(admin_decision, pattern="^(approve|reject)\\|"))
    app.add_handler(MessageHandler((filters.PHOTO | filters.Document.IMAGE) & filters.ChatType.PRIVATE, handle_screenshot))
    print("Bot is running and polling...")
    app.run_polling(drop_pending_updates=True)

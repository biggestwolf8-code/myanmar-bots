#!/usr/bin/env python3
"""
Biggest Seller Myanmar - Telegram catalog bot.

Browse 80+ digital subscriptions by category (tap buttons) or search by
typing a product name. Unknown questions are forwarded to the admin, and
the admin's reply to a forwarded message is relayed back to the customer.

Env vars:
    BOT_TOKEN        - from @BotFather (create a NEW bot for this business)
    ADMIN_CHAT_ID    - your Telegram user id (from @userinfobot)
    CONTACT_USERNAME - order contact shown to customers (default @biggestseller1)
"""

import json
import os
import threading
import time
import unicodedata

import requests

import vpn as vpn_mod
import currency as currency_mod

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# Railway volume support (same pattern as vpn.py): when DATA_DIR is set,
# runtime state files live there so they survive redeploys; static
# assets (catalog, APKs, photos) stay under BASE_DIR.
DATA_DIR = os.environ.get("DATA_DIR", "").strip() or BASE_DIR
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
ADMIN_CHAT_ID = os.environ.get("ADMIN_CHAT_ID", "").strip()
CONTACT = os.environ.get("CONTACT_USERNAME", "@biggestseller1").strip() or "@biggestseller1"

if not BOT_TOKEN:
    raise SystemExit("Set the BOT_TOKEN env var (get it from @BotFather).")
if not ADMIN_CHAT_ID:
    print("WARNING: ADMIN_CHAT_ID not set - questions can't be forwarded.")

API = f"https://api.telegram.org/bot{BOT_TOKEN}"
STATE_FILE = os.path.join(DATA_DIR, "forward_map.json")

with open(os.path.join(BASE_DIR, "catalog.json"), encoding="utf-8") as f:
    CATALOG = json.load(f)

CATS = sorted({it["category"] for it in CATALOG})
PRODUCTS = {c: sorted({it["product"] for it in CATALOG if it["category"] == c})
            for c in CATS}

WELCOME = (
    "👋 Biggest Seller Myanmar မှ ကြိုဆိုပါတယ်!\n"
    "Subscription 80+ ကို category ရွေးပြီး ကြည့်နိုင်ပါတယ်၊ "
    "သို့မဟုတ် နာမည်ရိုက်ရှာပါ (ဥပမာ 'spotify', 'netflix', 'canva').\n\n"
    "👋 Welcome to Biggest Seller Myanmar!\n"
    "Browse 80+ subscriptions by category, or just type a name "
    "(e.g. 'spotify', 'netflix', 'canva')."
    "\n\nDeveloped by Arkar Myowin"
)

FALLBACK = (
    "Thanks! I've passed your question to the admin — they'll reply here soon. 🙏\n"
    "ကျေးဇူးပါ! မေးခွန်းကို admin ထံပို့ပေးလိုက်ပါပြီ — "
    "မကြာခင် ဒီမှာပဲ ပြန်ဖြေပေးပါမယ်။ 🙏"
)

ADMIN_NOTE = (
    "(Admin note: no product matched this, so nothing was forwarded — "
    "you're the admin. A customer asking this would be forwarded to you.)"
)

RECEIPT_MSG = (
    "📸 Receipt received! The admin will check it and confirm here soon. 🙏\n"
    "📸 ပြေစာရရှိပါပြီ! Admin စစ်ဆေးပြီး ဒီမှာပဲ အတည်ပြုပေးပါမယ်။ 🙏"
)

# ---------- persistent visible Commands tab ----------
COMMANDS_BTN = "📋 Commands"
COMMANDS_KEYBOARD = {
    "keyboard": [[{"text": COMMANDS_BTN}]],
    "resize_keyboard": True,
}
COMMANDS_TEXT = (
    "📋 Commands — tap a button above or type your question.\n\n"
    "/start — show the main menu again\n"
    "🧮 Currency Calculator — tap the button on the main menu or on\n"
    "any product's price section; tap currency tabs and digits,\n"
    "no typing needed (rate: 1 USD = 5,000 Ks)\n\n"
    "📋 လုပ်ဆောင်ချက်များ — အပေါ်က ခလုတ်များကို နှိပ်၍ဖြစ်စေ၊ "
    "မေးခွန်းကို ရိုက်၍ဖြစ်စေ မေးနိုင်ပါသည်။\n\n"
    "/start — main menu ကို ပြန်ပြရန်\n"
    "/convert 10 USD — ငွေလဲနှုန်း တွက်ရန် (1 USD = 5,000 Ks)"
)
COMMANDS_TEXT_ADMIN = COMMANDS_TEXT + (
    "\n\n👑 Admin commands\n"
    "/vpnlist — list active VPN customers\n"
    "/vpnrenew CODE days — extend a VPN customer\n"
    "/vpnrevoke CODE — revoke a VPN customer\n"
    "/vpntrials — list active trial customers\n"
    "/expiretrials — revoke expired trials now\n"
    "/newcode [name] [claude|gpt] [1mo|3mo|6mo|1yr] — mint an app invite code\n"
    "  (e.g. /newcode, /newcode Cucumber, /newcode Cucumber gpt 3mo;\n"
    "  no args = Claude 1 Month)\n"
    "/apk [vpn|claude|gpt] — send an app APK to this chat\n"
    "  (/apk = WireGuard VPN; /apk claude = Claude AI Pro;\n"
    "  /apk gpt = Chat GPT Plus — forward it to your customer)\n"
    "/setrate CODE mmk_per_unit — add/update a currency rate\n"
    "  (e.g. /setrate THB 1500 means 1 THB = 1,500 Ks)\n"
    "/updaterates — refresh all rates from online USD rates\n"
    "  (still anchored at 1 USD = 5,000 Ks)"
)

# ---------- VPN purchase flow ----------
# Pending VPN orders: customer chat_id -> plan label. Set when they tap Buy,
# cleared when the receipt arrives (forwarded to admin for approval).
VPN_ORDERS_FILE = os.path.join(DATA_DIR, "vpn_pending.json")

# Pending app orders: customer chat_id -> {product, plan}. For Chat GPT Plus / Claude AI Pro.
APP_ORDERS_FILE = os.path.join(DATA_DIR, "app_pending.json")

# Web app URLs for instant code generation
APP_URLS = {
    "Chat GPT Plus": "https://gpt-web-production-ba94.up.railway.app",
    "Claude AI Pro": "https://claude-web-production-6603.up.railway.app",
}
APP_PRODUCTS = ["Chat GPT Plus", "Claude AI Pro"]

# Plan label -> days for code expiry
APP_PLAN_DAYS = {
    "1 Month": 30, "3 Months": 90, "6 Months": 180, "1 Year": 365,
}

# USDT deposit address, shown as tappable code + a blue BscScan link and
# via a one-tap Copy button (copy_text) on every payment screen, so buyers
# never have to select the long hex string by hand.
USDT_ADDRESS = "0xffef0a1f5b075ed8763d7e0b13c9e3df04819222"
USDT_BSCSCAN_URL = "https://bscscan.com/address/" + USDT_ADDRESS
USDT_COPY_KEYBOARD = {"inline_keyboard": [
    [{"text": "📋 Copy USDT address",
      "copy_text": {"text": USDT_ADDRESS}}],
]}

VPN_PAYMENT_MSG = (
    "💳 To order WireGuard VPN ({plan} — {price:,} Ks):\n\n"
    "1️⃣ Pay to any of these:\n"
    "• KBZPay: 09403720481 (Arkar Myo Win)\n"
    "• WavePay: 09780695959 (Arkar Myo Win)\n"
    "• AYAPay: 09754926216 (Arkar Myowin)\n"
    "• PayPal (USD): arkarhlwenmoe@gmail.com\n"
    "• USDT (crypto): BSC network (BEP20) only\n"
    "  Address: <code>0xffef0a1f5b075ed8763d7e0b13c9e3df04819222</code>\n"
    "  \U0001f517 <a href=\"https://bscscan.com/address/0xffef0a1f5b075ed8763d7e0b13c9e3df04819222\">View on BscScan</a>\n"
    "  Binance ID: 793685010\n"
    "  ⚠️ Send on BSC (BEP20) only — other networks may lose your payment.\n\n"
    "2️⃣ Send your payment receipt screenshot HERE.\n\n"
    "⚠️ Not for MPT — WireGuard is blocked on the MPT network. "
    "If you use MPT, message @biggestseller1 before paying.\n\n"
    "⚡ Your VPN configs (4 countries) arrive right after admin confirms. 🙏\n\n"
    "💳 WireGuard VPN ({plan} — {price:,} ကျပ်) မှာယူရန်:\n\n"
    "1️⃣ ငွေလွှဲရန်:\n"
    "• KBZPay: 09403720481 (Arkar Myo Win)\n"
    "• WavePay: 09780695959 (Arkar Myo Win)\n"
    "• AYAPay: 09754926216 (Arkar Myowin)\n"
    "• PayPal (USD): arkarhlwenmoe@gmail.com\n"
    "• USDT (crypto): BSC network (BEP20) only\n"
    "  Address: <code>0xffef0a1f5b075ed8763d7e0b13c9e3df04819222</code>\n"
    "  \U0001f517 <a href=\"https://bscscan.com/address/0xffef0a1f5b075ed8763d7e0b13c9e3df04819222\">View on BscScan</a>\n"
    "  Binance ID: 793685010\n"
    "  ⚠️ Send on BSC (BEP20) only — other networks may lose your payment.\n\n"
    "2️⃣ ပြေစာ screenshot ကို ဒီမှာပို့ပေးပါ။\n\n"
    "⚠️ MPT နဲ့ အဆင်မပြေပါ — MPT က WireGuard ကို ပိတ်ထားပါတယ်။ "
    "MPT သုံးနေရင် ငွေမလွှဲခင် @biggestseller1 ကို အရင် ဆက်သွယ်ပါ။\n\n"
    "⚡ Admin အတည်ပြုပြီးတာနဲ့ VPN config (၄ နိုင်ငံ) ချက်ချင်းရပါမယ်။ 🙏"
)

# NOTE: Burmese wording below is a DRAFT — owner must verify before final.
VPN_WELCOME_MSG = (
    "🎉 Your WireGuard VPN is ready! ({plan})\n"
    "Code: {code}\n"
    "Expires: {expires}\n\n"
    "{app_section}"
    "📲 SETUP — do this once (takes 2 minutes):\n\n"
    "1️⃣ Install the free \"WireGuard\" app from Play Store (Android) "
    "or App Store (iPhone).\n\n"
    "2️⃣ You'll see 4 files above — one per country "
    "(Singapore, Japan, UK, USA). Save all 4 to your phone.\n\n"
    "3️⃣ Open the WireGuard app → tap the + button → "
    "\"Import from file\" → choose the first .conf file. "
    "Repeat for the other 3. You'll now see 4 tunnels listed.\n\n"
    "4️⃣ To connect: tap the toggle switch next to the country you want. "
    "That's it — you're on VPN! ✅\n\n"
    "🔄 TO SWITCH COUNTRIES: turn OFF the current tunnel first, "
    "then turn ON the one you want. (Only one can be active at a time.)\n\n"
    "💡 TIP: start with Singapore — it's closest and usually fastest.\n\n"
    "❓ Problems? Message @biggestseller1.\n"
    "━━━━━━━━━━━━━━━\n"
    "🎉 WireGuard VPN ရပါပြီ! ({plan})\n"
    "ကုဒ်: {code}\n"
    "သက်တမ်း: {expires} ထိ\n\n"
    "📲 တပ်ဆင်နည်း — တစ်ခါပဲလုပ်ရန် (၂ မိနစ်ခန့်):\n\n"
    "1️⃣ \"WireGuard\" app အခမဲ့ကို Play Store (Android) သို့မဟုတ် "
    "App Store (iPhone) မှ install လုပ်ပါ။\n\n"
    "2️⃣ အပေါ်မှာ file ၄ ခု တွေ့ပါမယ် — တစ်နိုင်ငံတစ်ခု "
    "(Singapore, Japan, UK, USA)။ ၄ ခုလုံး ဖုန်းထဲသိမ်းပါ။\n\n"
    "3️⃣ WireGuard app ဖွင့် → + ခလုတ်နှိပ် → \"Import from file\" → "
    "ပထမ .conf file ရွေး။ ကျန် ၃ ခုလည်း ဒီလိုပဲလုပ်။ "
    "Tunnel ၄ ခု စာရင်းပေါ်လာပါမယ်။\n\n"
    "4️⃣ ချိတ်ဆက်ရန်: လိုချင်တဲ့နိုင်ငံ ဘေးက ခလုတ်ကိုနှိပ်။ "
    "ရပါပြီ! ✅\n\n"
    "🔄 နိုင်ငံပြောင်းရန်: လက်ရှိဟာကို အရင် ပိတ် (OFF), "
    "ပြီးမှ နောက်တစ်ခုကို ဖွင့် (ON)။ "
    "(တစ်ချိန်မှာ တစ်ခုပဲသုံးလို့ရပါတယ်။)\n\n"
    "💡 အကြံ: Singapore က အနီးဆုံးမို့ အမြန်ဆုံးဖြစ်တတ်ပါတယ်။\n\n"
    "❓ အခက်အခဲရှိရင် @biggestseller1 ကို ဆက်သွယ်ပါ။"
)


# App section inserted into VPN_WELCOME_MSG ({app_section}) when the
# customer's code was registered with the vpn-api, i.e. the Android app
# will actually accept it. When registration failed the section is
# empty and the customer only gets the WireGuard steps. The app is a
# WireGuard client for the same servers — it does NOT fix MPT blocking,
# so no such claim is made here.
VPN_APP_SECTION = (
    "📱 EASIER WAY — WireGuard VPN app (Android only):\n"
    "The app file is attached above (BiggestVPN.apk). Install it, open it, "
    "and enter your code {code} — then tap a country to connect. "
    "No .conf files needed. Your code works on 1 device — the first phone "
    "you activate it on.\n"
    "(iPhone / Windows / Mac: use the WireGuard steps below instead — "
    "the app is Android-only.)\n\n"
    "📱 ပိုလွယ်တဲ့နည်း — WireGuard VPN app (Android သာ):\n"
    "အပေါ်မှာ app file (BiggestVPN.apk) တွဲပေးထားပါတယ်။ Install လုပ်ပြီး "
    "ဖွင့်လိုက်ပါ၊ ပြီးရင် ကုဒ် {code} ကို ရိုက်ထည့်ပါ — "
    "နိုင်ငံတစ်ခုကို နှိပ်လိုက်ရင် ချိတ်ဆက်ပြီးပါပြီ။ "
    ".conf file တွေ မလိုပါဘူး။ ကုဒ်တစ်ခုက ဖုန်း ၁ လုံးပဲ သုံးလို့ရပါတယ်။\n"
    "(iPhone / Windows / Mac ကတော့ အောက်က WireGuard နည်းအတိုင်း သုံးပါ — "
    "app က Android ပဲရပါတယ်။)\n\n"
)


# NOTE: Burmese wording below is a DRAFT — owner must verify before final.
# Computer and iPhone setup messages (product page download buttons).
# There is NO branded WireGuard VPN app for computers or iPhone — both use
# the official WireGuard app; the .conf files arrive with the code when
# the customer buys a plan or starts the free trial.
VPN_PC_MSG = (
    "💻 Computer — WireGuard (Windows, macOS, Linux):\n\n"
    "1️⃣ Download the free official WireGuard app:\n"
    "https://www.wireguard.com/install/\n\n"
    "2️⃣ When you buy a plan or start the free trial, your code arrives "
    "with 4 .conf files (one per country). Save them to your computer.\n\n"
    "3️⃣ Open WireGuard → Add Tunnel → Import from file → choose a "
    ".conf file. Repeat for the other countries.\n\n"
    "4️⃣ Tap the toggle next to the country you want to connect. "
    "That's it — you're on VPN! ✅\n\n"
    "There is no separate WireGuard VPN app for computers — computers use "
    "the official WireGuard app above.\n\n"
    "💻 ကွန်ပျူတာ — WireGuard (Windows, macOS, Linux):\n\n"
    "1️⃣ တရားဝင် WireGuard app အခမဲ့ကို ဒီမှာ download လုပ်ပါ:\n"
    "https://www.wireguard.com/install/\n\n"
    "2️⃣ plan ဝယ်တာ ဒါမှမဟုတ် free trial စတာနဲ့ ကုဒ်နဲ့အတူ "
    ".conf file ၄ ခု (တစ်နိုင်ငံတစ်ခု) ရပါမယ်။ "
    "ကွန်ပျူတာထဲသိမ်းပါ။\n\n"
    "3️⃣ WireGuard ဖွင့် → Add Tunnel → Import from file → "
    ".conf file ရွေး။ ကျန်တာတွေလည်း ဒီလိုပဲလုပ်။\n\n"
    "4️⃣ ချိတ်ဆက်ချင်တဲ့နိုင်ငံ ဘေးက ခလုတ်ကိုနှိပ်။ ရပါပြီ! ✅\n\n"
    "ကွန်ပျူတာအတွက် WireGuard VPN app သီးသန့် မရှိပါဘူး — "
    "တရားဝင် WireGuard app ကိုပဲ သုံးပါတယ်။"
)

VPN_IOS_MSG = (
    "🍎 iPhone — WireGuard:\n\n"
    "1️⃣ Download the free official WireGuard app from the App Store:\n"
    "https://itunes.apple.com/us/app/wireguard/id1441195209?ls=1&mt=8\n\n"
    "2️⃣ When you buy a plan or start the free trial, your code arrives "
    "with 4 .conf files (one per country). Save them to your iPhone.\n\n"
    "3️⃣ Open WireGuard → tap the + button → Import from file → choose "
    "a .conf file. Repeat for the other countries.\n\n"
    "4️⃣ Tap the toggle next to the country you want to connect. "
    "That's it — you're on VPN! ✅\n\n"
    "There is no separate WireGuard VPN app for iPhone — iPhone uses the "
    "official WireGuard app above. (Android has its own WireGuard VPN "
    "app — see the 📱 Android button.)\n\n"
    "🍎 iPhone — WireGuard:\n\n"
    "1️⃣ တရားဝင် WireGuard app အခမဲ့ကို App Store က download လုပ်ပါ:\n"
    "https://itunes.apple.com/us/app/wireguard/id1441195209?ls=1&mt=8\n\n"
    "2️⃣ plan ဝယ်တာ ဒါမှမဟုတ် free trial စတာနဲ့ ကုဒ်နဲ့အတူ "
    ".conf file ၄ ခု (တစ်နိုင်ငံတစ်ခု) ရပါမယ်။ iPhone ထဲသိမ်းပါ။\n\n"
    "3️⃣ WireGuard ဖွင့် → + ခလုတ်နှိပ် → Import from file → "
    ".conf file ရွေး။ ကျန်တာတွေလည်း ဒီလိုပဲလုပ်။\n\n"
    "4️⃣ ချိတ်ဆက်ချင်တဲ့နိုင်ငံ ဘေးက ခလုတ်ကိုနှိပ်။ ရပါပြီ! ✅\n\n"
    "iPhone အတွက် WireGuard VPN app သီးသန့် မရှိပါဘူး — "
    "တရားဝင် WireGuard app ကိုပဲ သုံးပါတယ်။ (Android ကတော့ ကိုယ်ပိုင် "
    "WireGuard VPN app ရှိပါတယ် — 📱 Android ခလုတ်ကို နှိပ်ပါ။)"
)


def load_vpn_orders():
    try:
        with open(VPN_ORDERS_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_vpn_orders(d):
    tmp = VPN_ORDERS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f)
    os.replace(tmp, VPN_ORDERS_FILE)


def load_app_orders():
    try:
        with open(APP_ORDERS_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_app_orders(d):
    tmp = APP_ORDERS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f)
    os.replace(tmp, APP_ORDERS_FILE)


# Pending manual deliveries: admin chat_id -> {customer, step, product,
# candidates}. Set when the admin taps 📦 Deliver on a receipt that had
# no pending VPN/app order. One delivery at a time; a second tap
# replaces it.
DELIVERY_FILE = os.path.join(DATA_DIR, "delivery_pending.json")


def load_delivery():
    try:
        with open(DELIVERY_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_delivery(d):
    tmp = DELIVERY_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f)
    os.replace(tmp, DELIVERY_FILE)


def kb_app_buy(product):
    """Buy buttons for each app plan (Chat GPT Plus / Claude AI Pro).
    Callback data must stay under Telegram's 64-byte limit, so buttons
    carry short indexes (app index + plan index) instead of the full
    product and plan names — the old full-name form was 65-66 bytes,
    which made Telegram reject the whole plan screen and the tap
    looked dead."""
    app_idx = APP_PRODUCTS.index(product)
    items = [it for it in CATALOG if it["product"] == product]
    rows = [[{"text": f"🛒 Buy {it['plan']} — {it['price_ks']:,} Ks",
              "callback_data": f"appbuy:{app_idx}:{idx}"}]
            for idx, it in enumerate(items)]
    rows.append([{"text": "⬅️ Back", "callback_data": prod_callback(product)}])
    return {"inline_keyboard": rows}


def create_app_code(product, plan_label, customer_id):
    """Call the web app's subscription API to generate an invite code.
    Returns (ok, code, link) or (False, error_message, None)."""
    import urllib.request
    base_url = APP_URLS.get(product)
    if not base_url:
        return False, f"Unknown app: {product}", None
    secret = os.environ.get("SUBSCRIPTION_SECRET", "").strip()
    if not secret:
        return False, "SUBSCRIPTION_SECRET not configured", None
    # Extract days from plan label (e.g. "Private Access / Unlimited Devices / 1 Month")
    days = 30
    for label, d in APP_PLAN_DAYS.items():
        if label in plan_label:
            days = d
            break
    payload = json.dumps({
        "secret": secret,
        "days": days,
        "label": f"subscription-bot/{customer_id}",
    }).encode()
    try:
        req = urllib.request.Request(
            f"{base_url}/api/subscription/create_code",
            data=payload, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as r:
            resp = json.loads(r.read().decode())
        if resp.get("ok"):
            return True, resp["code"], resp["link"]
        return False, resp.get("error", "unknown error"), None
    except Exception as e:
        return False, str(e), None


TRIAL_PLAN = vpn_mod.TRIAL_PLAN  # "7-Day Trial / 1 Device"

# Short plan labels for the manual /vpnprovision admin command.
MANUAL_VPN_PLANS = {
    "1mo": "1 Month / 1 Device",
    "3mo": "3 Months / 1 Device",
    "6mo": "6 Months / 1 Device",
    "1yr": "1 Year / 1 Device",
}


def kb_vpn_buy(product):
    """Buy buttons for each VPN plan, with the download buttons for
    Android, computer and iPhone on top, then the free trial."""
    items = [it for it in CATALOG if it["product"] == product]
    rows = [[{"text": "📱 Android — Download the app (APK)",
              "callback_data": "vpnapk"}],
            [{"text": "💻 Computer — Get WireGuard",
              "callback_data": "vpnpc"}],
            [{"text": "🍎 iPhone — Get WireGuard",
              "callback_data": "vpnios"}]]
    rows.append([{"text": "🎁 FREE 7-Day Trial — try it first",
                  "callback_data": "vpntrial"}])
    rows += [[{"text": f"🛒 Buy {it['plan']} — {it['price_ks']:,} Ks",
               "callback_data": f"vpnbuy:{it['plan']}"}] for it in items]
    rows.append([{"text": "⬅️ Back", "callback_data": prod_callback(product)}])
    return {"inline_keyboard": rows}


def kb_deliver_vpn(cust_id):
    """Plan buttons for a manual no-order delivery: tap a WireGuard VPN
    plan to provision + deliver it in one step, or fall back to typing
    another product name. Callback data stays well under Telegram's
    64-byte limit (delvpn:<customer_id>:<plan_short>)."""
    rows = []
    for short, label in MANUAL_VPN_PLANS.items():
        price = next((it["price_ks"] for it in CATALOG
                      if it["product"] == "WireGuard VPN"
                      and it["plan"] == label), None)
        text = (f"🛡️ {label} — {price:,} Ks" if price is not None
                else f"🛡️ {label}")
        rows.append([{"text": text,
                      "callback_data": f"delvpn:{cust_id}:{short}"}])
    rows.append([{"text": "📝 Other product — type the name",
                  "callback_data": f"delother:{cust_id}"}])
    return {"inline_keyboard": rows}


def notify_trial_expired(revoked):
    """Tell each expired trial customer (and the admin) their trial ended."""
    for r in revoked:
        tid = r.get("telegram_id")
        if tid:
            api("sendMessage", chat_id=tid,
                text=("⏰ Your FREE 7-day WireGuard VPN trial has ended, "
                      "so those configs no longer work.\n\n"
                      "Want to keep going? Open the bot → WireGuard VPN "
                      "and pick a paid plan (from 7,000 Ks/month). 🙏"))
        if ADMIN_CHAT_ID:
            api("sendMessage", chat_id=ADMIN_CHAT_ID,
                text=f"⏰ Trial expired & revoked: {r['code']} ({tid}).")


def trial_sweeper():
    """Background thread: revoke expired trials once an hour."""
    while True:
        try:
            revoked = vpn_mod.expire_due_trials()
            if revoked:
                notify_trial_expired(revoked)
        except Exception as e:
            print("Trial sweeper error:", e)
        try:
            # Re-add peers after a node reboot (no-op when peers exist).
            vpn_mod.resync_peers()
        except Exception as e:
            print("Peer resync error:", e)
        time.sleep(3600)


# WireGuard VPN Android app (v3 build — a code-login client: the customer
# enters their VPN code in the app and it fetches the configs from the
# vpn-api; it does NOT import .conf files and does NOT scan QR codes).
# Shipped in the repo so the bot can send it with sendDocument (17 MB,
# under Telegram's 50 MB bot limit). Android only.
APK_FILE = "biggest-vpn.apk"
APK_FILENAME = "BiggestVPN.apk"

# Other installable apps the bot can send on /apk: key -> (repo file,
# filename the customer sees, caption). The Claude/GPT apps are WebView
# wrappers around the web apps (source ~/workspace/app-wrappers/).
APP_APKS = {
    "vpn": (APK_FILE, APK_FILENAME,
            "📱 WireGuard VPN app for Android (BiggestVPN.apk)."),
    "claude": ("claude-app.apk", "ClaudeAIPro.apk",
               "🤖 Claude AI Pro app for Android (ClaudeAIPro.apk)."),
    "gpt": ("gpt-app.apk", "ChatGPTPlus.apk",
            "🤖 Chat GPT Plus app for Android (ChatGPTPlus.apk)."),
}


def send_apk(chat_id, caption, filename=APK_FILE, display=APK_FILENAME):
    """Send an app APK to a chat. Defaults to the WireGuard VPN app.
    Returns True on success, False if the file is missing from the
    deploy or Telegram refuses it (the caller decides what to tell
    the customer/admin)."""
    path = os.path.join(BASE_DIR, filename)
    try:
        f = open(path, "rb")
    except OSError:
        print("APK file missing:", path)
        return False
    with f:
        r = requests.post(
            f"{API}/sendDocument", data={"chat_id": chat_id, "caption": caption},
            files={"document": (display, f,
                                "application/vnd.android.package-archive")},
            timeout=120)
    if not r.json().get("ok"):
        print("Failed to send APK:", r.text)
        return False
    return True


def send_vpn_configs(chat_id, result):
    """Deliver the 4 .conf files + the Android app + setup instructions
    to the customer. The app section of the welcome message is only
    included when the code was registered with the vpn-api
    (result["app_registered"]) — otherwise the app login would fail and
    the customer only gets the WireGuard steps, while the admin is told
    the registration failed."""
    for srv in result["configs"]:
        country = vpn_mod.SERVERS[srv]["country"]
        # WireGuard tunnel names are capped at 15 characters, so the
        # file name (which becomes the tunnel name on import) must stay
        # short: "BiggestVPN-Singapore" (20) is rejected as invalid.
        filename = f"VPN-{country}.conf"
        content = result["configs"][srv]
        r = requests.post(
            f"{API}/sendDocument", data={"chat_id": chat_id,
                                         "caption": f"🌍 {country}"},
            files={"document": (filename, content.encode())}, timeout=60)
        if not r.json().get("ok"):
            print("Failed to send conf:", r.text)
    app_registered = result.get("app_registered", False)
    apk_ok = send_apk(
        chat_id,
        "📱 WireGuard VPN app for Android (BiggestVPN.apk) — "
        "see the message below for how to use it.")
    if not apk_ok and ADMIN_CHAT_ID:
        api("sendMessage", chat_id=ADMIN_CHAT_ID,
            text=(f"⚠️ Could not send the VPN app APK to {chat_id} "
                  f"(code {result.get('code')}). Check biggest-vpn.apk "
                  "is deployed with the bot."))
    if not app_registered and ADMIN_CHAT_ID:
        api("sendMessage", chat_id=ADMIN_CHAT_ID,
            text=(f"⚠️ VPN delivered to {chat_id} "
                  f"(code {result.get('code')}) but the code was NOT "
                  "registered with the app API — the customer can use "
                  "the .conf files, but the app login will fail until "
                  "this is fixed. Check VPN_API_ADMIN_SECRET on this bot."))
    app_section = ""
    if app_registered:
        app_section = VPN_APP_SECTION.format(code=result["code"])
    exp = result["expires_at"][:10]
    api("sendMessage", chat_id=chat_id,
        text=VPN_WELCOME_MSG.format(plan=result.get("plan", ""),
                                    code=result["code"], expires=exp,
                                    app_section=app_section))

# Fixed answers, checked before product search. [PAYMENT] is a placeholder
# until the owner provides the real payment methods.
FAQ = [
    {"keywords": ["how can i pay", "how do i pay", "pay", "payment", "kbzpay",
                  "wavepay", "aya pay", "ayapay", "bank transfer", "qr",
                  "promptpay", "prompt pay", "usdt", "crypto", "tether",
                  "paypal", "pay pal",
                  "ငွေပေး", "ငွေချေ"],
     "photo": "thai-qr.jpg",
     "answer": (
         "💳 Payment methods:\n"
         "• KBZPay: 09403720481 (Arkar Myo Win)\n"
         "• WavePay: 09780695959 (Arkar Myo Win)\n"
         "• AYAPay: 09754926216 (Arkar Myowin)\n"
         "• Thailand: bank QR code (see QR below)\n"
         "• PayPal (USD): arkarhlwenmoe@gmail.com\n"
         "• USDT (crypto): BSC network (BEP20) only\n"
         "  Address: <code>0xffef0a1f5b075ed8763d7e0b13c9e3df04819222</code>\n"
    "  \U0001f517 <a href=\"https://bscscan.com/address/0xffef0a1f5b075ed8763d7e0b13c9e3df04819222\">View on BscScan</a>\n"
         "  Binance ID: 793685010\n"
         "  ⚠️ Send on BSC (BEP20) only — other networks may lose your payment.\n\n"
         "⚠️ Please confirm the price with @biggestseller1 before paying, "
         "then send your receipt here. 🙏\n\n"
         "💳 ပေးချေနည်းများ:\n"
         "• KBZPay: 09403720481 (Arkar Myo Win)\n"
         "• WavePay: 09780695959 (Arkar Myo Win)\n"
         "• AYAPay: 09754926216 (Arkar Myowin)\n"
         "• ထိုင်း: ဘဏ် QR code (အောက် QR ကို scan ဖတ်ပါ)\n"
         "• PayPal (USD): arkarhlwenmoe@gmail.com\n"
         "• USDT (crypto): BSC network (BEP20) only\n"
         "  Address: <code>0xffef0a1f5b075ed8763d7e0b13c9e3df04819222</code>\n"
    "  \U0001f517 <a href=\"https://bscscan.com/address/0xffef0a1f5b075ed8763d7e0b13c9e3df04819222\">View on BscScan</a>\n"
         "  Binance ID: 793685010\n"
         "  ⚠️ Send on BSC (BEP20) only — other networks may lose your payment.\n\n"
         "⚠️ ငွေမလွှဲခင် @biggestseller1 နဲ့ ဈေးနှုန်းအတည်ပြုပါ၊ "
         "ပြီးရင် ပြေစာကို ဒီမှာပို့ပေးပါ။ 🙏")},
    {"keywords": ["warranty", "guarantee", "refund", "replacement", "အာမခံ"],
     "answer": (
         "✅ 100% warranty for the full subscription period — if your account "
         "has any problem, contact @biggestseller1 for a fix or replacement.\n\n"
         "✅ Subscription ကာလအပြည့်အဝ 100% warranty ပေးပါတယ် — "
         "ပြဿနာရှိရင် @biggestseller1 ကို ဆက်သွယ်ပါ။")},
    {"keywords": ["reseller", "resell", "20%"],
     "answer": (
         "🤝 Resellers get 20% off! Message @biggestseller1 for reseller details.\n\n"
         "🤝 Reseller များအတွက် 20% off ပေးပါတယ်! "
         "အသေးစိတ်ကို @biggestseller1 ကို ဆက်သွယ်ပါ။")},
]


def find_faq(text):
    """Best FAQ entry by keyword hits, ties broken by keyword coverage."""
    t = norm(text)
    best, best_key = None, (0, 0)
    for entry in FAQ:
        kws = entry["keywords"]
        hits = sum(1 for kw in kws if norm(kw) and norm(kw) in t)
        if not hits:
            continue
        key = (hits, hits / len(kws))
        if key > best_key:
            best, best_key = entry, key
    return best


def api(method, **params):
    r = requests.post(f"{API}/{method}", json=params, timeout=60)
    data = r.json()
    if not data.get("ok"):
        print("Telegram API error:", data)
    return data


def send_photo(chat_id, photo_file, caption, msg=None, reply_markup=None,
               parse_mode=None):
    path = os.path.join(BASE_DIR, photo_file)
    params = {"chat_id": chat_id, "caption": caption}
    if reply_markup is not None:
        params["reply_markup"] = json.dumps(reply_markup)
    if parse_mode:
        params["parse_mode"] = parse_mode
    if msg and msg.get("chat", {}).get("type") in ("group", "supergroup"):
        params["reply_to_message_id"] = msg["message_id"]
    with open(path, "rb") as f:
        r = requests.post(f"{API}/sendPhoto", data=params,
                          files={"photo": f}, timeout=60)
    data = r.json()
    if not data.get("ok"):
        print("Telegram API error:", data)
    return data


def send_threaded(chat_id, text, msg, reply_markup=None, parse_mode=None):
    """Send a message; in groups, thread it as a reply to the user's message."""
    params = {"chat_id": chat_id, "text": text}
    if parse_mode:
        params["parse_mode"] = parse_mode
    if msg.get("chat", {}).get("type") in ("group", "supergroup"):
        params["reply_to_message_id"] = msg["message_id"]
    # Persistent visible tab: keep the Commands keyboard on every message
    # unless the caller passes an explicit markup (inline keyboards etc.).
    params["reply_markup"] = COMMANDS_KEYBOARD if reply_markup is None else reply_markup
    return api("sendMessage", **params)


def load_map():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_map(mapping):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(mapping, f)


def norm(s):
    return unicodedata.normalize("NFC", s or "").lower().strip()


# ---------- catalog helpers ----------

def kb_cats():
    rows = [[{"text": c, "callback_data": f"c:{i}"}] for i, c in enumerate(CATS)]
    rows.append([{"text": "🧮 Currency Calculator", "callback_data": "calcopen"}])
    return {"inline_keyboard": rows}


def kb_products(ci):
    rows = [[{"text": p, "callback_data": f"p:{ci}:{j}"}]
            for j, p in enumerate(PRODUCTS[CATS[ci]])]
    rows.append([{"text": "⬅️ Categories", "callback_data": "home"}])
    return {"inline_keyboard": rows}


def kb_back(ci):
    return {"inline_keyboard": [[{"text": "⬅️ Back", "callback_data": f"c:{ci}"}]]}


def prod_callback(product):
    for ci, c in enumerate(CATS):
        if product in PRODUCTS[c]:
            return f"p:{ci}:{PRODUCTS[c].index(product)}"
    return "home"


def product_text(product, cur="MMK"):
    """Product price list. cur is the display currency (default Ks);
    prices are stored in Ks and converted via the currency converter."""
    items = [it for it in CATALOG if it["product"] == product]
    lines = [f"📦 {product}"]
    for it in items:
        if cur == "MMK":
            line = f"• {it['plan']} — {it['price_ks']:,} Ks (${it['price_ks'] / 5000:,.2f})"
        else:
            try:
                value, _, _ = currency_mod.convert(
                    it['price_ks'], "MMK", cur)
                line = f"• {it['plan']} — {currency_mod.fmt(value, cur)} ({it['price_ks']:,} Ks)"
            except ValueError:
                line = f"• {it['plan']} — {it['price_ks']:,} Ks"
        if it.get("notes"):
            line += f"\n  ({it['notes']})"
        lines.append(line)
    lines.append(f"\n📩 Order: {CONTACT}")
    return "\n".join(lines)


def kb_price(ci, j, cur="MMK"):
    """Price-section keyboard: a pop-up currency toggle on top, Back below.
    Tapping the toggle opens the currency menu; tapping a currency
    re-renders the same product's prices in that currency."""
    toggle = {"text": f"💱 Price in: {cur} ▾",
              "callback_data": f"xm:{ci}:{j}"}
    calc = {"text": "🧮 Currency Calculator",
            "callback_data": f"calcopen:{ci}:{j}"}
    return {"inline_keyboard": [[toggle],
                                [calc],
                                [{"text": "⬅️ Back",
                                  "callback_data": f"c:{ci}"}]]}


def kb_currency_menu(ci, j):
    """Grid of all convertible currencies for one product."""
    codes = sorted(currency_mod.load_rates())
    rows, row = [], []
    for code in codes:
        row.append({"text": code, "callback_data": f"xc:{ci}:{j}:{code}"})
        if len(row) == 4:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([{"text": "⬅️ Back to product",
                  "callback_data": f"p:{ci}:{j}"}])
    return {"inline_keyboard": rows}


# ---------- Currency calculator (tabs + keypad, no typing) ----------
# Transient per-chat calculator state: chat_id -> {amount, src, show_all,
# back (callback to return to, e.g. "p:ci:j" or "home")}.
CALC_STATE = {}
CALC_TOP = ["USD", "MMK", "THB", "EUR", "SGD", "GBP", "JPY", "CNY", "INR", "AUD"]
CALC_TABS = ["MMK", "USD", "THB", "EUR", "SGD", "GBP", "JPY", "CNY"]


def calc_text(state):
    amount = float(state["amount"] or 0)
    src = state["src"]
    rates = currency_mod.load_rates()
    lines = [f"🧮 Currency Calculator",
             f"Amount: {currency_mod.fmt(amount, src)}",
             "",
             "Equals:"]
    codes = CALC_TOP if not state["show_all"] else sorted(rates)
    for code in codes:
        if code == src:
            continue
        try:
            value, _, _ = currency_mod.convert(amount, src, code, rates)
            lines.append(f"• {currency_mod.fmt(value, code)}")
        except ValueError:
            pass
    lines.append("")
    lines.append("Tap a currency tab to change the input currency, "
                 "then tap the digits. No typing needed.")
    lines.append("Rate: 1 USD = 5,000 Ks.")
    return "\n".join(lines)


def kb_calc(state):
    rows = []
    # Currency tabs (the input currency)
    tabs, row = [], []
    for code in CALC_TABS:
        label = f"[{code}]" if code == state["src"] else code
        row.append({"text": label, "callback_data": f"calc:src:{code}"})
        if len(row) == 4:
            tabs.append(row)
            row = []
    if row:
        tabs.append(row)
    rows += tabs
    # Keypad
    for digits in ("123", "456", "789"):
        rows.append([{"text": d, "callback_data": f"calc:d:{d}"}
                     for d in digits])
    rows.append([{"text": "C", "callback_data": "calc:clear"},
                 {"text": "0", "callback_data": "calc:d:0"},
                 {"text": "⌫", "callback_data": "calc:back"}])
    rows.append([{"text": "Show all currencies" if not state["show_all"]
                  else "Show fewer",
                  "callback_data": "calc:all"}])
    back = state.get("back") or "home"
    rows.append([{"text": "⬅️ Done", "callback_data": back}])
    return {"inline_keyboard": rows}


def search_products(query):
    # A match needs substance: the full query, a long word (>=4 chars),
    # or at least two short words — so "do you sell steam wallets?"
    # doesn't match Adobe/Windows/YouTube on "do"/"you".
    qt = norm(query)
    words = [w for w in qt.split() if len(w) > 1]
    if not words:
        return []
    names = sorted({it["product"] for it in CATALOG})
    scored = []
    for p in names:
        pn = norm(p)
        if qt in pn and len(qt) >= 3:
            scored.append((p, 100))
            continue
        strong = sum(1 for w in words if len(w) >= 4 and w in pn)
        total = sum(1 for w in words if w in pn)
        if strong or total >= 2:
            scored.append((p, 100 if strong else total))
    scored.sort(key=lambda x: (-x[1], x[0]))
    return [p for p, _ in scored]


# ---------- update handling ----------

def forward_to_admin(chat_id, message_id, fwd_map):
    if not ADMIN_CHAT_ID:
        return
    res = api("forwardMessage", chat_id=ADMIN_CHAT_ID,
              from_chat_id=chat_id, message_id=message_id)
    if res.get("ok"):
        fwd_map[str(res["result"]["message_id"])] = str(chat_id)
        save_map(fwd_map)


def handle_delivery_input(chat_id, text, msg, delivery):
    """Admin is delivering a receipt manually. Step 'product': match the
    typed name against the catalogue. Step 'details': the message IS the
    delivery (account/code/login info) and goes to the customer."""
    cust_id = delivery["customer"]
    if delivery["step"] == "product":
        matches = search_products(text)
        if not matches:
            send_threaded(chat_id,
                          "No product matched that name — try again, or /cancel.",
                          msg)
            return
        if len(matches) == 1:
            delivery["product"] = matches[0]
            delivery["step"] = "details"
            d = load_delivery()
            d[chat_id] = delivery
            save_delivery(d)
            send_threaded(
                chat_id,
                f"Product: {matches[0]}\n"
                f"Now send the delivery details for customer {cust_id} — "
                "account email/password, code, or login info — "
                "as your next message.",
                msg)
            return
        delivery["candidates"] = matches[:8]
        d = load_delivery()
        d[chat_id] = delivery
        save_delivery(d)
        rows = [[{"text": p, "callback_data": f"delpick:{i}"}]
                for i, p in enumerate(matches[:8])]
        send_threaded(chat_id, "Several products match — tap the right one:",
                      msg, reply_markup={"inline_keyboard": rows})
        return
    product = delivery.get("product", "your subscription")
    api("sendMessage", chat_id=cust_id,
        text=f"🎉 Your {product} is ready!\n\n{text}\n\n"
             "Thanks for buying from Biggest Seller Myanmar! 🙏")
    api("sendMessage", chat_id=chat_id,
        text=f"✅ {product} delivered to {cust_id}.")
    d = load_delivery()
    d.pop(chat_id, None)
    save_delivery(d)


def handle_message(msg, fwd_map):
    chat_id = str(msg["chat"]["id"])
    is_admin = bool(ADMIN_CHAT_ID) and chat_id == ADMIN_CHAT_ID

    # Photo (e.g. payment receipt screenshot): forward to admin, acknowledge.
    if "photo" in msg:
        if not is_admin:
            forward_to_admin(chat_id, msg["message_id"], fwd_map)
            send_threaded(chat_id, RECEIPT_MSG, msg)
            # If this customer tapped a VPN Buy button, give admin one-tap approve.
            orders = load_vpn_orders()
            order = orders.get(chat_id)
            if order and ADMIN_CHAT_ID:
                plan = order["plan"]
                price = next((it["price_ks"] for it in CATALOG
                              if it["product"] == "WireGuard VPN"
                              and it["plan"] == plan), 0)
                api("sendMessage", chat_id=ADMIN_CHAT_ID,
                    text=(f"🛡️ VPN order: {plan} — {price:,} Ks\n"
                          f"Customer: {chat_id}\n"
                          "Tap to approve & auto-deliver configs, or decline."),
                    reply_markup={"inline_keyboard": [[
                        {"text": "✅ Approve & Deliver",
                         "callback_data": f"vpnok:{chat_id}:{plan}"},
                        {"text": "❌ Decline",
                         "callback_data": f"vpnno:{chat_id}"}]]})
                return
            # If this customer tapped an app Buy button, give admin one-tap approve.
            app_orders = load_app_orders()
            app_order = app_orders.get(chat_id)
            if app_order and ADMIN_CHAT_ID:
                product, plan = app_order["product"], app_order["plan"]
                price = next((it["price_ks"] for it in CATALOG
                              if it["product"] == product
                              and it["plan"] == plan), 0)
                api("sendMessage", chat_id=ADMIN_CHAT_ID,
                    text=(f"🤖 {product} order: {plan} — {price:,} Ks\n"
                          f"Customer: {chat_id}\n"
                          "Tap to approve & auto-deliver invite code, or decline."),
                    reply_markup={"inline_keyboard": [[
                        {"text": "✅ Approve & Deliver",
                         "callback_data": f"appok:{chat_id}"},
                        {"text": "❌ Decline",
                         "callback_data": f"appno:{chat_id}"}]]})
                return
            # Any other product: no pending order exists, so give the admin
            # one-tap Deliver / Decline options instead of just the receipt.
            if ADMIN_CHAT_ID:
                api("sendMessage", chat_id=ADMIN_CHAT_ID,
                    text=(f"📸 Receipt from customer {chat_id} — no order "
                          "matched this receipt.\n"
                          "Tap to deliver the product, or decline."),
                    reply_markup={"inline_keyboard": [[
                        {"text": "📦 Deliver product",
                         "callback_data": f"deliver:{chat_id}"},
                        {"text": "❌ Decline",
                         "callback_data": f"decline:{chat_id}"}]]})
        return

    if "text" not in msg:
        return
    text = msg["text"]

    # Admin in the middle of a receipt delivery: /cancel aborts, other
    # commands pass through to normal handling, anything else is flow input.
    if is_admin:
        delivery = load_delivery().get(chat_id)
        if delivery:
            if text.strip() == "/cancel":
                d = load_delivery()
                d.pop(chat_id, None)
                save_delivery(d)
                send_threaded(chat_id, "Delivery cancelled.", msg)
                return
            if not text.startswith("/"):
                handle_delivery_input(chat_id, text, msg, delivery)
                return

    # Admin replying to a forwarded customer message -> relay it back.
    if is_admin and msg.get("reply_to_message"):
        student_id = fwd_map.get(str(msg["reply_to_message"]["message_id"]))
        if student_id:
            api("sendMessage", chat_id=student_id, text=text)
            return

    # ---- VPN admin commands ----
    if is_admin and text.startswith("/vpnlist"):
        custs = vpn_mod.list_active()
        if not custs:
            send_threaded(chat_id, "No active VPN customers.", msg)
        else:
            lines = ["🛡️ VPN customers:"]
            for code, c in custs.items():
                exp = c.get("expires_at", "?")[:10]
                lines.append(f"• {code} — {c.get('name')} "
                             f"({c.get('plan')}) — until {exp}")
            send_threaded(chat_id, "\n".join(lines), msg)
        return

    if is_admin and text.startswith("/vpnrenew"):
        parts = text.split()
        if len(parts) != 3:
            send_threaded(chat_id,
                          "Usage: /vpnrenew CODE days  (e.g. /vpnrenew VPN-123456 30)",
                          msg)
            return
        _, code, days = parts
        try:
            days = int(days)
        except ValueError:
            send_threaded(chat_id, "Days must be a number.", msg)
            return
        ok, res = vpn_mod.renew(code, days)
        if not ok:
            send_threaded(chat_id, f"❌ {res}", msg)
            return
        exp = res[:10]
        send_threaded(chat_id,
                      f"✅ {code} extended — now expires {exp}. "
                      "Customer keeps using their existing configs.", msg)
        # notify the customer
        cust = vpn_mod.get(code)
        if cust and cust.get("telegram_id"):
            api("sendMessage", chat_id=cust["telegram_id"],
                text=f"🎉 Your WireGuard VPN has been extended until {exp}! "
                     "No need to change anything — your existing setup keeps working. ✅")
        return

    if is_admin and text.startswith("/vpnrevoke"):
        parts = text.split()
        if len(parts) != 2:
            send_threaded(chat_id, "Usage: /vpnrevoke CODE", msg)
            return
        ok, res = vpn_mod.revoke(parts[1])
        if not ok:
            send_threaded(chat_id, f"❌ {res}", msg)
        else:
            send_threaded(chat_id,
                          f"✅ {parts[1]} revoked and removed from all servers."
                          + (f" (notes: {res})" if res else ""), msg)
        return

    if is_admin and text.startswith("/vpntrials"):
        trials = vpn_mod.list_trials()
        if not trials:
            send_threaded(chat_id, "No active trial customers.", msg)
        else:
            lines = ["🎁 Active trials:"]
            for code, c in trials.items():
                exp = c.get("expires_at", "?")[:10]
                lines.append(f"• {code} — {c.get('telegram_id')} — until {exp}")
            send_threaded(chat_id, "\n".join(lines), msg)
        return

    if is_admin and text.startswith("/expiretrials"):
        revoked = vpn_mod.expire_due_trials()
        if revoked:
            notify_trial_expired(revoked)
            send_threaded(chat_id,
                          f"✅ Expired {len(revoked)} trial(s).", msg)
        else:
            send_threaded(chat_id, "No expired trials to revoke.", msg)
        return

    if is_admin and text.startswith("/vpnprovision"):
        parts = text.split()
        if len(parts) != 3:
            send_threaded(chat_id,
                          "Usage: /vpnprovision <name> <plan>  (plans: 1mo, 3mo, 6mo, 1yr)",
                          msg)
            return
        _, name, plan_short = parts
        plan_label = MANUAL_VPN_PLANS.get(plan_short.lower())
        if not plan_label:
            send_threaded(chat_id,
                          f"❌ Unknown plan: {plan_short} "
                          "(use 1mo, 3mo, 6mo or 1yr)", msg)
            return
        # telegram_id is "" — the customer's Telegram id is unknown for a
        # manual provision; provision() stores it as "" which stays falsy,
        # so the renew-notify path skips it.
        ok, result = vpn_mod.provision(name, "", plan_label)
        if not ok:
            send_threaded(chat_id, f"❌ {result}", msg)
            return
        result["plan"] = plan_label
        exp = result["expires_at"][:10]
        countries = ", ".join(result.get("countries") or [])
        lines = [f"✅ VPN provisioned for {name} ({plan_label}).",
                 f"Code: {result['code']}",
                 f"Expires: {exp}",
                 f"Countries: {countries}"]
        if result.get("app_registered"):
            lines.append("📱 App login: registered — the code works in the "
                         "WireGuard VPN app.")
        else:
            lines.append("⚠️ App registration failed — the code will NOT "
                         "work in the WireGuard VPN app until registered")
        send_threaded(chat_id, "\n".join(lines), msg)
        # .conf files + APK to the admin DM — forward to the customer.
        send_vpn_configs(chat_id, result)
        return

    if is_admin and text.startswith("/newcode"):
        # Admin-only: mint an app invite code on demand, for buyers
        # who paid outside the bot (no pending order to approve).
        # Works like /vpnprovision: name first, then product + plan.
        #   /newcode                   -> Claude AI Pro, 1 Month
        #   /newcode Cucumber          -> Claude 1 Month, for Cucumber
        #   /newcode Cucumber gpt 3mo  -> Chat GPT Plus, 3 Months
        # Plans: 1mo, 3mo, 6mo, 1yr. The code goes to this admin chat
        # to forward manually — it is NOT sent to any customer. The
        # buyer name is stored as the code's label (like a VPN code
        # is stored under the customer name).
        args = text.split()[1:]
        product_arg, plan_arg, buyer = "claude", "1mo", "manual"
        rest = args
        if rest and rest[0].lower() not in ("claude", "gpt"):
            buyer = rest[0]
            rest = rest[1:]
        bad = len(rest) > 2
        for tok in rest:
            low = tok.lower()
            if low in ("claude", "gpt"):
                product_arg = low
            elif low in ("1mo", "3mo", "6mo", "1yr"):
                plan_arg = low
            else:
                bad = True
        products = {"claude": "Claude AI Pro", "gpt": "Chat GPT Plus"}
        plans = {"1mo": "1 Month", "3mo": "3 Months",
                 "6mo": "6 Months", "1yr": "1 Year"}
        product = products[product_arg]
        plan_short = plans[plan_arg]
        if bad:
            send_threaded(chat_id,
                          "Usage: /newcode [name] [claude|gpt] [1mo|3mo|6mo|1yr]\n"
                          "(e.g. /newcode, /newcode Cucumber, "
                          "/newcode Cucumber gpt 3mo)",
                          msg)
            return
        plan = f"Private Access / Unlimited Devices / {plan_short}"
        ok, code, link = create_app_code(product, plan, buyer)
        if not ok:
            send_threaded(chat_id,
                          f"❌ Code generation failed ({product}, {plan}): {code}",
                          msg)
            return
        send_threaded(chat_id,
                      f"🎉 {product} code ready for {buyer}!\n\n"
                      f"📋 Plan: {plan}\n"
                      f"🔑 Invite code: `{code}`\n"
                      f"🔗 Or tap to redeem: {link}\n\n"
                      f"Forward this code to your buyer.",
                      msg,
                      reply_markup={"inline_keyboard": [
                          [{"text": "📋 Copy code",
                            "copy_text": {"text": code}}]]},
                      parse_mode="Markdown")
        return

    if is_admin and text.startswith("/apk"):
        # Admin-only: send an app APK to this admin chat, to forward
        # to a customer. No arg = the WireGuard VPN app (same file the
        # product page and purchase/trial delivery send).
        parts = text.split()
        which = parts[1].lower() if len(parts) == 2 else "vpn"
        if len(parts) > 2 or which not in APP_APKS:
            send_threaded(chat_id,
                          "Usage: /apk [vpn|claude|gpt]\n"
                          "  /apk — WireGuard VPN app\n"
                          "  /apk claude — Claude AI Pro app\n"
                          "  /apk gpt — Chat GPT Plus app", msg)
            return
        filename, display, caption = APP_APKS[which]
        ok = send_apk(chat_id, caption, filename, display)
        if ok:
            send_threaded(chat_id,
                          "📱 APK sent above — forward it to your customer.",
                          msg)
        else:
            send_threaded(chat_id,
                          f"❌ Could not send the APK — {filename} is "
                          "missing from the bot's files.", msg)
        return

    if text.startswith("/start"):
        send_threaded(chat_id, WELCOME, msg, reply_markup=kb_cats())
        return

    if text == COMMANDS_BTN:
        send_threaded(chat_id,
                      COMMANDS_TEXT_ADMIN if is_admin else COMMANDS_TEXT, msg)
        return

    # ---- Currency converter (rate: 1 USD = 5,000 Ks) ----
    if text.startswith("/convert"):
        parsed = currency_mod.parse_convert(text)
        if not parsed:
            send_threaded(chat_id,
                          "Usage: /convert <amount> <currency> [to <currency>]\n"
                          "Examples:\n"
                          "/convert 10 USD\n"
                          "/convert 50000 Ks to USD\n"
                          "/convert 100 USD to THB  (once THB is set)\n"
                          "Rate: 1 USD = 5,000 Ks.", msg)
            return
        amount, src, dst = parsed
        rates = currency_mod.load_rates()
        if dst:
            try:
                value, s, d = currency_mod.convert(amount, src, dst, rates)
                send_threaded(chat_id,
                              f"💱 {currency_mod.fmt(amount, s)} = "
                              f"{currency_mod.fmt(value, d)}\n"
                              f"Rate used: 1 USD = 5,000 Ks.", msg)
            except ValueError as e:
                send_threaded(chat_id, f"❌ {e}", msg)
        else:
            send_threaded(chat_id,
                          currency_mod.convert_all_text(amount, src, rates), msg)
        return

    if text.startswith("/rates"):
        rates = currency_mod.load_rates()
        lines = ["💱 Current conversion rates (MMK per 1 unit):"]
        for code in sorted(rates):
            if code == "MMK":
                continue
            lines.append(f"• 1 {code} = {rates[code]:,.0f} Ks")
        lines.append("\nAdmin: /setrate CODE mmk_per_unit to add a currency.")
        send_threaded(chat_id, "\n".join(lines), msg)
        return

    if is_admin and text.startswith("/setrate"):
        parts = text.split()
        if len(parts) != 3:
            send_threaded(chat_id,
                          "Usage: /setrate CODE mmk_per_unit\n"
                          "(e.g. /setrate THB 1500 = 1 THB is 1,500 Ks)", msg)
            return
        try:
            value = float(parts[2].replace(",", ""))
            if value <= 0:
                raise ValueError
        except ValueError:
            send_threaded(chat_id, "Rate must be a positive number.", msg)
            return
        rates = currency_mod.load_rates()
        code = currency_mod.norm_code(parts[1])
        rates[code] = value
        currency_mod.save_rates(rates)
        send_threaded(chat_id,
                      f"✅ Rate set: 1 {code} = {value:,.0f} Ks.\n"
                      f"That is ${value / 5000:,.2f} per {code} at "
                      f"1 USD = 5,000 Ks, and /convert now works "
                      f"to/from {code}.", msg)
        return

    if is_admin and text.startswith("/updaterates"):
        try:
            derived, src_date = currency_mod.fetch_online_rates()
            rates = currency_mod.load_rates()
            rates.update(derived)
            currency_mod.save_rates(rates)
            lines = [f"✅ Rates refreshed from online USD rates "
                     f"(feed date {src_date}), anchored at "
                     f"1 USD = 5,000 Ks:"]
            for code in sorted(derived):
                lines.append(f"• 1 {code} = {derived[code]:,.2f} Ks")
            send_threaded(chat_id, "\n".join(lines), msg)
        except Exception as e:
            send_threaded(chat_id,
                          f"❌ Could not refresh online rates ({e}). "
                          f"Existing rates are unchanged.", msg)
        return

    faq = find_faq(text)
    if faq:
        # Payment FAQ shows the USDT address: make it one-tap copiable
        # (Copy button) and render its code + blue BscScan link.
        if "USDT" in faq["answer"]:
            if faq.get("photo"):
                send_photo(chat_id, faq["photo"], faq["answer"], msg,
                           reply_markup=USDT_COPY_KEYBOARD,
                           parse_mode="HTML")
            else:
                send_threaded(chat_id, faq["answer"], msg,
                              reply_markup=USDT_COPY_KEYBOARD,
                              parse_mode="HTML")
        elif faq.get("photo"):
            send_photo(chat_id, faq["photo"], faq["answer"], msg)
        else:
            send_threaded(chat_id, faq["answer"], msg)
        return

    matches = search_products(text)
    if len(matches) == 1:
        send_threaded(chat_id, product_text(matches[0]), msg)
    elif matches:
        rows = [[{"text": p, "callback_data": prod_callback(p)}]
                for p in matches[:8]]
        send_threaded(chat_id, "Found these — tap one:", msg,
            reply_markup={"inline_keyboard": rows})
    elif is_admin:
        send_threaded(chat_id, ADMIN_NOTE, msg)
    else:
        forward_to_admin(chat_id, msg["message_id"], fwd_map)
        send_threaded(chat_id, FALLBACK, msg)


def handle_callback(cb):
    data = cb.get("data", "")
    msg = cb.get("message") or {}
    chat_id = str(msg.get("chat", {}).get("id", ""))
    msg_id = msg.get("message_id")
    api("answerCallbackQuery", callback_query_id=cb["id"])
    if not chat_id or not msg_id:
        return

    def edit(text, markup, parse_mode=None):
        params = {"chat_id": chat_id, "message_id": msg_id,
                  "text": text, "reply_markup": markup}
        if parse_mode:
            params["parse_mode"] = parse_mode
        api("editMessageText", **params)

    if data == "home":
        edit(WELCOME, kb_cats())
    elif data.startswith("c:"):
        try:
            ci = int(data[2:])
            edit(f"📂 {CATS[ci]} — choose a product:", kb_products(ci))
        except (ValueError, IndexError):
            pass
    elif data.startswith("p:"):
        try:
            _, ci, j = data.split(":")
            product = PRODUCTS[CATS[int(ci)]][int(j)]
            if product == "WireGuard VPN":
                edit(f"🛡️ {product} — choose a plan:\n"
                     "⬇️ Download WireGuard VPN — for Android, iPhone and computers:\n"
                     "4 countries included: Singapore, Japan, UK, USA.\n"
                     "⚠️ Not for MPT — WireGuard is blocked on the MPT network.",
                     kb_vpn_buy(product))
            elif product in APP_PRODUCTS:
                edit(f"🤖 {product} — choose a plan:\n"
                     "Private Access / Unlimited Devices.\n"
                     "Instant invite code on approval.",
                     kb_app_buy(product))
            else:
                edit(product_text(product), kb_price(int(ci), int(j)))
        except (ValueError, IndexError, KeyError):
            pass
    elif data.startswith("calcopen"):
        # Open the tab-and-keypad calculator (no typing at all).
        parts = data.split(":")
        if len(parts) == 3:
            _, ci, j = parts
            back = f"p:{ci}:{j}"
        else:
            back = "home"
        CALC_STATE[chat_id] = {"amount": "0", "src": "USD",
                               "show_all": False, "back": back}
        edit(calc_text(CALC_STATE[chat_id]), kb_calc(CALC_STATE[chat_id]))
    elif data.startswith("calc:"):
        state = CALC_STATE.get(chat_id)
        if not state:
            state = {"amount": "0", "src": "USD",
                     "show_all": False, "back": "home"}
            CALC_STATE[chat_id] = state
        action = data[len("calc:"):]
        if action.startswith("d:"):
            digit = action[2:]
            if state["amount"] == "0":
                state["amount"] = digit
            elif len(state["amount"]) < 12:
                state["amount"] += digit
        elif action.startswith("src:"):
            state["src"] = action[4:]
        elif action == "clear":
            state["amount"] = "0"
        elif action == "back":
            state["amount"] = state["amount"][:-1] or "0"
        elif action == "all":
            state["show_all"] = not state["show_all"]
        edit(calc_text(state), kb_calc(state))
    elif data.startswith("xm:"):
        # Currency toggle pop-up: show the currency menu for this product.
        try:
            _, ci, j = data.split(":")
            product = PRODUCTS[CATS[int(ci)]][int(j)]
            edit(f"📦 {product}\n\n💱 Choose the currency for the prices:",
                 kb_currency_menu(int(ci), int(j)))
        except (ValueError, IndexError, KeyError):
            pass
    elif data.startswith("xc:"):
        # A currency was picked: re-render prices in that currency.
        try:
            _, ci, j, cur = data.split(":")
            product = PRODUCTS[CATS[int(ci)]][int(j)]
            edit(product_text(product, cur), kb_price(int(ci), int(j), cur))
        except (ValueError, IndexError, KeyError):
            pass
    elif data == "vpnapk":
        # Standalone app download from the product page (before buying).
        # The app needs an activation code: the customer gets one when
        # they buy a plan or start the free trial.
        if send_apk(chat_id,
                    "📱 WireGuard VPN app for Android (BiggestVPN.apk).\n\n"
                    "Install it, open it, and enter your activation code.\n"
                    "No code yet? Tap 🎁 FREE 7-Day Trial on the product "
                    "page, or buy a plan — your code arrives with your VPN."):
            edit("📱 App sent — install the file below, then open it and "
                 "enter your activation code.",
                 kb_vpn_buy("WireGuard VPN"))
        else:
            edit("⚠️ The app file isn't available right now — please "
                 "contact @biggestseller1.",
                 kb_vpn_buy("WireGuard VPN"))
    elif data == "vpnpc":
        # Computer setup: official WireGuard app + .conf files, which
        # arrive with the code on purchase / free trial. No branded
        # computer app exists.
        edit(VPN_PC_MSG, kb_vpn_buy("WireGuard VPN"))
    elif data == "vpnios":
        # iPhone setup: official WireGuard app from the App Store +
        # .conf files on purchase / free trial. No branded iOS app.
        edit(VPN_IOS_MSG, kb_vpn_buy("WireGuard VPN"))
    elif data == "vpntrial":
        # Free 7-day trial: auto-delivered, no receipt, one per customer.
        # Only mark the trial used AFTER provisioning succeeds, so a
        # failed setup doesn't burn the customer's one trial.
        if vpn_mod.has_used_trial(chat_id):
            edit("🎁 You've already used your FREE 7-day trial.\n\n"
                 "Pick a paid plan below to keep using WireGuard VPN:",
                 kb_vpn_buy("WireGuard VPN"))
            return
        edit("🎁 Setting up your FREE 7-day trial… ⚡",
             {"inline_keyboard": []})
        ok, result = vpn_mod.provision(chat_id, chat_id, TRIAL_PLAN)
        if ok:
            result["plan"] = TRIAL_PLAN
            vpn_mod.mark_trial_used(chat_id, result["code"],
                                    result["expires_at"])
            send_vpn_configs(chat_id, result)
            api("sendMessage", chat_id=chat_id,
                text=(f"🎁 Your FREE trial is live until "
                      f"{result['expires_at'][:10]}!\n\n"
                      "When it ends, those configs stop working. "
                      "To keep going, open the bot → WireGuard VPN "
                      "and buy a paid plan (from 7,000 Ks/month). 🙏"))
            if ADMIN_CHAT_ID:
                api("sendMessage", chat_id=ADMIN_CHAT_ID,
                    text=(f"🎁 Trial delivered to {chat_id} "
                          f"(code {result['code']}, "
                          f"until {result['expires_at'][:10]})."))
        else:
            api("sendMessage", chat_id=chat_id,
                text=("⚠️ Your trial couldn't be set up right now. "
                      "Please contact @biggestseller1 — "
                      "your one trial has NOT been used up."))
            if ADMIN_CHAT_ID:
                api("sendMessage", chat_id=ADMIN_CHAT_ID,
                    text=f"❌ Trial provisioning failed for {chat_id}: {result}")
    elif data.startswith("vpnbuy:"):
        plan = data[len("vpnbuy:"):]
        price = next((it["price_ks"] for it in CATALOG
                      if it["product"] == "WireGuard VPN"
                      and it["plan"] == plan), 0)
        orders = load_vpn_orders()
        orders[chat_id] = {"plan": plan, "at": time.time()}
        save_vpn_orders(orders)
        edit(VPN_PAYMENT_MSG.format(plan=plan, price=price),
             {"inline_keyboard": [
                 [{"text": "📋 Copy USDT address",
                   "copy_text": {"text": USDT_ADDRESS}}],
                 [{"text": "⬅️ Plans",
                   "callback_data": prod_callback("WireGuard VPN")}]]},
             parse_mode="HTML")
    elif data.startswith("appbuy:"):
        # Customer tapped Buy for Chat GPT Plus / Claude AI Pro.
        # Callback is short indexes: appbuy:<app_idx>:<plan_idx>.
        try:
            _, app_idx, plan_idx = data.split(":")
            product = APP_PRODUCTS[int(app_idx)]
            items = [it for it in CATALOG if it["product"] == product]
            plan = items[int(plan_idx)]["plan"]
        except (ValueError, IndexError, KeyError):
            return
        price = next((it["price_ks"] for it in CATALOG
                      if it["product"] == product
                      and it["plan"] == plan), 0)
        orders = load_app_orders()
        orders[chat_id] = {"product": product, "plan": plan, "at": time.time()}
        save_app_orders(orders)
        edit(f"💳 To order {product} ({plan} — {price:,} Ks):\n\n"
             f"KBZPay: 09403720481\nWavePay: 09780695959\nAYAPay: 09754926216\n"
             f"(Account: Arkar Myo Win)\n"
             f"PayPal (USD): arkarhlwenmoe@gmail.com\n"
             f"USDT (crypto): BSC network (BEP20) only\n"
             f"Address: <code>0xffef0a1f5b075ed8763d7e0b13c9e3df04819222</code>\n"
             f"\U0001f517 <a href=\"https://bscscan.com/address/0xffef0a1f5b075ed8763d7e0b13c9e3df04819222\">View on BscScan</a>\n"
             f"Binance ID: 793685010\n"
             f"⚠️ Send on BSC (BEP20) only — other networks may lose your payment.\n\n"
             f"📸 Send your payment receipt screenshot here.",
             {"inline_keyboard": [
                 [{"text": "📋 Copy USDT address",
                   "copy_text": {"text": USDT_ADDRESS}}],
                 [{"text": "⬅️ Plans",
                   "callback_data": prod_callback(product)}]]},
             parse_mode="HTML")
    elif data.startswith("vpnok:"):
        # Admin approved a VPN order: vpnok:<customer_chat_id>:<plan>
        try:
            _, cust_id, plan = data.split(":", 2)
        except ValueError:
            return
        if chat_id != ADMIN_CHAT_ID:
            return
        api("sendMessage", chat_id=cust_id,
            text="✅ Payment confirmed! Setting up your VPN… ⚡")
        ok, result = vpn_mod.provision(cust_id, cust_id, plan)
        if ok:
            result["plan"] = plan
            send_vpn_configs(cust_id, result)
            api("sendMessage", chat_id=chat_id,
                text=f"✅ VPN delivered to {cust_id} ({plan}, code {result['code']}).")
            orders = load_vpn_orders()
            orders.pop(cust_id, None)
            save_vpn_orders(orders)
        else:
            api("sendMessage", chat_id=chat_id,
                text=f"❌ VPN provisioning failed for {cust_id}: {result}")
    elif data.startswith("vpnno:"):
        try:
            _, cust_id = data.split(":", 1)
        except ValueError:
            return
        if chat_id != ADMIN_CHAT_ID:
            return
        api("sendMessage", chat_id=cust_id,
            text="❌ We couldn't confirm your payment. Please contact @biggestseller1.")
        orders = load_vpn_orders()
        orders.pop(cust_id, None)
        save_vpn_orders(orders)
    elif data.startswith("appok:"):
        # Admin approved an app order: appok:<customer_chat_id>
        try:
            _, cust_id = data.split(":", 1)
        except ValueError:
            return
        if chat_id != ADMIN_CHAT_ID:
            return
        orders = load_app_orders()
        order = orders.get(cust_id)
        if not order:
            api("sendMessage", chat_id=chat_id,
                text=f"❌ No pending app order for {cust_id}.")
            return
        product, plan = order["product"], order["plan"]
        api("sendMessage", chat_id=cust_id,
            text=f"✅ Payment confirmed! Generating your {product} invite code… ⚡")
        ok, code, link = create_app_code(product, plan, cust_id)
        if ok:
            api("sendMessage", chat_id=cust_id,
                text=f"🎉 Your {product} is ready!\n\n"
                     f"📋 Plan: {plan}\n"
                     f"🔑 Invite code: `{code}`\n"
                     f"🔗 Or tap to redeem: {link}\n\n"
                     f"Enter the code in the app to activate.",
                parse_mode="Markdown")
            api("sendMessage", chat_id=chat_id,
                text=f"✅ {product} delivered to {cust_id} ({plan}, code {code}).")
        else:
            api("sendMessage", chat_id=chat_id,
                text=f"❌ Code generation failed for {cust_id} ({product}): {code}")
            api("sendMessage", chat_id=cust_id,
                text="⚠️ There was an issue generating your code. "
                     "Please contact @biggestseller1.")
        orders.pop(cust_id, None)
        save_app_orders(orders)
    elif data.startswith("appno:"):
        try:
            _, cust_id = data.split(":", 1)
        except ValueError:
            return
        if chat_id != ADMIN_CHAT_ID:
            return
        api("sendMessage", chat_id=cust_id,
            text="❌ We couldn't confirm your payment. Please contact @biggestseller1.")
        orders = load_app_orders()
        orders.pop(cust_id, None)
        save_app_orders(orders)
    elif data.startswith("deliver:"):
        # Admin starts a manual delivery for a receipt with no pending order.
        if chat_id != ADMIN_CHAT_ID:
            return
        try:
            _, cust_id = data.split(":", 1)
        except ValueError:
            return
        d = load_delivery()
        d[chat_id] = {"customer": cust_id, "step": "product"}
        save_delivery(d)
        api("sendMessage", chat_id=chat_id,
            text=f"📦 Delivering to customer {cust_id}.\n"
                 "Which product is this receipt for?\n"
                 "Tap a WireGuard VPN plan to provision and deliver it "
                 "automatically, or tap below to type another product name.",
            reply_markup=kb_deliver_vpn(cust_id))
    elif data.startswith("delother:"):
        # Admin wants the typed flow instead: type another product name.
        if chat_id != ADMIN_CHAT_ID:
            return
        try:
            _, cust_id = data.split(":", 1)
        except ValueError:
            return
        d = load_delivery()
        delivery = d.get(chat_id)
        if not delivery or delivery.get("customer") != cust_id:
            api("sendMessage", chat_id=chat_id,
                text=f"❌ No pending delivery for {cust_id}.")
            return
        api("sendMessage", chat_id=chat_id,
            text=f"📦 Delivering to customer {cust_id}.\n"
                 "Which product is this receipt for?\n"
                 "Type the product name (e.g. Spotify Premium), or /cancel.")
    elif data.startswith("decline:"):
        if chat_id != ADMIN_CHAT_ID:
            return
        try:
            _, cust_id = data.split(":", 1)
        except ValueError:
            return
        api("sendMessage", chat_id=cust_id,
            text="❌ We couldn't confirm your payment. Please contact @biggestseller1.")
        api("sendMessage", chat_id=chat_id,
            text=f"Declined receipt from {cust_id}.")
    elif data.startswith("delpick:"):
        # Admin picked one of several matching products for a delivery.
        if chat_id != ADMIN_CHAT_ID:
            return
        try:
            idx = int(data.split(":", 1)[1])
        except ValueError:
            return
        d = load_delivery()
        delivery = d.get(chat_id)
        if not delivery or delivery.get("step") != "product":
            return
        cands = delivery.get("candidates", [])
        if idx >= len(cands):
            return
        delivery["product"] = cands[idx]
        delivery["step"] = "details"
        delivery.pop("candidates", None)
        save_delivery(d)
        api("sendMessage", chat_id=chat_id,
            text=f"Product: {cands[idx]}\n"
                 f"Now send the delivery details for customer "
                 f"{delivery['customer']} — account email/password, code, "
                 "or login info — as your next message.")
    elif data.startswith("delvpn:"):
        # Admin tapped a WireGuard VPN plan on a no-order receipt:
        # provision that plan and deliver it straight to the customer,
        # exactly like the approved-order (vpnok:) path.
        if chat_id != ADMIN_CHAT_ID:
            return
        try:
            _, cust_id, plan_short = data.split(":", 2)
        except ValueError:
            return
        plan = MANUAL_VPN_PLANS.get(plan_short)
        if not plan:
            return
        d = load_delivery()
        delivery = d.get(chat_id)
        if not delivery or delivery.get("customer") != cust_id:
            api("sendMessage", chat_id=chat_id,
                text=f"❌ No pending delivery for {cust_id}.")
            return
        api("sendMessage", chat_id=cust_id,
            text="✅ Payment confirmed! Setting up your VPN… ⚡")
        ok, result = vpn_mod.provision(cust_id, cust_id, plan)
        if ok:
            result["plan"] = plan
            send_vpn_configs(cust_id, result)
            api("sendMessage", chat_id=chat_id,
                text=f"✅ VPN delivered to {cust_id} ({plan}, code {result['code']}).")
            d.pop(chat_id, None)
            save_delivery(d)
        else:
            # Keep the receipt pending so the admin can tap the plan
            # button again or fall back to typing a product — nothing is
            # marked delivered and the customer gets no half-delivery.
            api("sendMessage", chat_id=chat_id,
                text=f"❌ VPN provisioning failed for {cust_id}: {result}")


def main():
    print(f"Catalog bot started: {len(CATALOG)} plans, {len(CATS)} categories. Polling…")
    # Revoke expired trials in the background, once an hour, so a
    # 7-day trial really ends after 7 days.
    threading.Thread(target=trial_sweeper, daemon=True).start()
    fwd_map = load_map()
    offset = 0
    while True:
        try:
            data = api("getUpdates", offset=offset, timeout=50,
                       allowed_updates=["message", "callback_query"])
            for upd in data.get("result", []):
                offset = upd["update_id"] + 1
                if "callback_query" in upd:
                    handle_callback(upd["callback_query"])
                elif "message" in upd:
                    handle_message(upd["message"], fwd_map)
        except Exception as e:  # keep polling through network blips
            print("Polling error:", e)
            time.sleep(5)


if __name__ == "__main__":
    main()

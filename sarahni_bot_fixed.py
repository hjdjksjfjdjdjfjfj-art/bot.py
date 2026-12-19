# -*- coding: utf-8 -*-
import atexit
import hashlib
import datetime
import gzip
import html
import io
import json
import os
import random
import re
import threading
import time

import telebot
from telebot import types
from telebot.apihelper import ApiTelegramException

# ═══════════════════════════════════════════════════════════════
# ⚙️ إعدادات البوت
# ═══════════════════════════════════════════════════════════════
BOT_TOKEN = os.environ.get("BOT_TOKEN", "9262886630:AAEob_KIgVc3eKCes1jBmXjWFEny2AtrJAs")
BOT_USERNAME = "ZZZZZQAAABOT"
DEV_USERNAME = "@u_8_y"
DEV_ID = 1920665874
LOG_CHANNEL = -1004379634093  # لازم البوت يكون مشرف هنا

# جلسة الصراحة ما تنتهي تلقائياً: الشخص يبقى داخل الرابط لين يفتح رابط ثاني أو يرسل /exit أو يضغط (الغاء)

bot = telebot.TeleBot(BOT_TOKEN, threaded=True, parse_mode='HTML')

# اتصال تيليجرام على Railway ينقطع احياناً (Connection reset by peer) => نجدد الاتصال ونعيد المحاولة تلقائياً
from telebot import apihelper as _api
_api.SESSION_TIME_TO_LIVE = 5 * 60   # يجدد جلسة requests كل 5 دقايق (يمنع الاتصالات القديمة الميتة)
_api.RETRY_ON_ERROR = True
_api.MAX_RETRIES = 3
_api.RETRY_TIMEOUT = 2

# يجلب يوزر البوت الجديد تلقائياً من التوكن (حتى تشتغل الروابط مع البوت الجديد)
try:
    BOT_USERNAME = bot.get_me().username or BOT_USERNAME
except Exception as _e:
    print(f"get_me failed, using fallback username: {_e}")

# ═══════════════════════════════════════════════════════════════
# 😀 الايموجيات (قابلة للتغيير من لوحة التحكم بالترتيب)
# ═══════════════════════════════════════════════════════════════
DEFAULT_E = {
    'fire': '5424972470023104089', 'check': '5206607081334906820',
    'sparkles': '5325547803936572038', 'gem': '5427168083074628963',
    'pencil': '5395444784611480792', 'settings': '5341715473882955310',
    'crown': '5217822164362739968', 'chart': '5231200819986047254',
    'warning': '5447644880824181073', 'trophy': '5188344996356448758',
    'people': '5258513401784573443', 'link': '5271604874419647061',
    'picture': '5375074927252621134', 'arrow': '5416117059207572332',
    'cross': '5210952531676504517', 'bulb': '5422439311196834318',
    'bell': '5458603043203327669',
}
E = dict(DEFAULT_E)
# ايموجيات عادية داخل النصوص (ما لها مميز افتراضي) - تتحول لمميزة عند تطبيق حزمة
PLAIN_EMOJIS = [('1️⃣', 'n1'), ('2️⃣', 'n2'), ('3️⃣', 'n3'), ('4️⃣', 'n4'), ('◾️', 'sq_big'), ('▪️', 'sq_small')]
# ترتيب ايموجيات صفحة الأوامر (حسب ظهورها بالرسالة) - تنضاف بعد القديمة حتى ما يتغير ترتيب الباقي
CMD_KEYS = ['h_q', 'h_circle', 'h_note', 'h_update', 'h_star', 'c_unban', 'c_unbanall',
            'c_report', 'c_link', 'c_exit', 'c_privacy', 'c_terms', 'f_heart', 'f_leaf', 'f_gift',
            'a_title', 'a_sq', 'a_phone', 'a_circle', 'a_bulb', 'a_php', 'a_dev',
            'l_title', 'l_mega', 'l_bulb', 'l_pin', 'l_repeat', 'l_palette']
ALL_KEYS = list(DEFAULT_E.keys()) + [k for _, k in PLAIN_EMOJIS] + CMD_KEYS
EMOJI_PACK = {}  # {'name': ..., 'ids': [...]}


def apply_emoji_pack(ids):
    """يوزع ايموجيات الحزمة على مفاتيح البوت بالترتيب (يعيد من البداية اذا الحزمة أقل)."""
    if not ids:
        return
    for i, key in enumerate(ALL_KEYS):
        E[key] = ids[i % len(ids)]


def reset_emojis():
    E.clear()
    E.update(DEFAULT_E)
    EMOJI_PACK.clear()


def tg_emoji(char, emoji_key):
    if emoji_key in E:
        return f'<tg-emoji emoji-id="{E[emoji_key]}">{char}</tg-emoji>'
    return char


RAW_MARK = '\u2063\u2060'  # علامة خفية: النص اللي فيها يرسل مثل ما هو بدون ما يبدّل البوت ايموجياته


def entities_to_html(text, entities):
    """يحوّل نص تيليجرام + entities (عريض، مائل، روابط، ايموجي مميز...) الى HTML بدون ما يضيع شي."""
    if not entities:
        return html.escape(text)
    u16 = text.encode('utf-16-le')
    n = len(u16) // 2

    def tags(e):
        t = e.type
        simple = {'bold': 'b', 'italic': 'i', 'underline': 'u', 'strikethrough': 's',
                  'spoiler': 'tg-spoiler', 'code': 'code', 'blockquote': 'blockquote'}
        if t in simple:
            return f"<{simple[t]}>", f"</{simple[t]}>"
        if t == 'expandable_blockquote':
            return "<blockquote expandable>", "</blockquote>"
        if t == 'pre':
            lang = getattr(e, 'language', None)
            if lang:
                return f'<pre><code class="language-{html.escape(lang)}">', "</code></pre>"
            return "<pre>", "</pre>"
        if t == 'text_link' and getattr(e, 'url', None):
            return f'<a href="{html.escape(e.url, quote=True)}">', "</a>"
        if t == 'text_mention' and getattr(e, 'user', None):
            return f'<a href="tg://user?id={e.user.id}">', "</a>"
        if t == 'custom_emoji' and getattr(e, 'custom_emoji_id', None):
            return f'<tg-emoji emoji-id="{e.custom_emoji_id}">', "</tg-emoji>"
        return None

    ents = []
    for e in sorted(entities, key=lambda x: (x.offset, -x.length)):
        tg = tags(e)
        if tg:
            ents.append((e.offset, e.offset + e.length, tg))
    points = sorted({0, n, *[a for a, _, _ in ents], *[b for _, b, _ in ents]})
    out, stack = [], []
    for a, b in zip(points, points[1:]):
        active = [i for i, (x, y, _) in enumerate(ents) if x <= a and y >= b]
        k = 0
        while k < len(stack) and k < len(active) and stack[k] == active[k]:
            k += 1
        for i in reversed(stack[k:]):
            out.append(ents[i][2][1])
        for i in active[k:]:
            out.append(ents[i][2][0])
        stack = active
        out.append(html.escape(u16[a * 2:b * 2].decode('utf-16-le')))
    for i in reversed(stack):
        out.append(ents[i][2][1])
    return ''.join(out)


def decorate(text):
    """يبدل الايموجيات العادية بالنصوص (1️⃣ ◾️ ▪️ ...) بمميزة اذا في حزمة مطبقة."""
    if not text:
        return text
    if RAW_MARK in text:  # محتوى المطور / رسالة المستخدم: يبقى مثل ما هو
        return text.replace(RAW_MARK, '')
    for ch, key in PLAIN_EMOJIS:
        if key in E and ch in text:
            text = text.replace(ch, tg_emoji(ch, key))
    return text


def strip_emoji(text):
    return re.sub(r'[\U00010000-\U0010ffff]|[\u2600-\u27BF]|[\uFE00-\uFE0F]', '', text).strip()


def create_btn(text, callback=None, url=None, switch_inline_query=None, emoji_id=None, color=None,
               copy_text=None):
    text = LABELS.get(text, text)  # اسم الزر اذا غيّره المطور
    if emoji_id:
        text = strip_emoji(text)
    base = {'text': text}
    if callback is not None:
        base['callback_data'] = callback
    if url is not None:
        base['url'] = url
    if switch_inline_query is not None:
        base['switch_inline_query'] = switch_inline_query
    if copy_text is not None:
        # زر نسخ النص (ينسخ للحافظة مباشرة). اذا المكتبة قديمة نستعمل الرابط كبديل
        if hasattr(types, 'CopyTextButton'):
            base['copy_text'] = types.CopyTextButton(text=copy_text)
        else:
            base['url'] = copy_text
    extra = {}
    if emoji_id:
        extra['icon_custom_emoji_id'] = emoji_id
    if color:
        extra['style'] = color
    try:
        return types.InlineKeyboardButton(**base, **extra)
    except TypeError:
        # نسخة مكتبة قديمة ما تدعم الايموجي/اللون بالزر
        try:
            return types.InlineKeyboardButton(**base)
        except TypeError:
            base.pop('copy_text', None)
            if copy_text is not None:
                base['url'] = copy_text
            return types.InlineKeyboardButton(**base)


# ═══════════════════════════════════════════════════════════════
# 💾 التخزين (ملف الأعضاء + ملف البيانات)
# ═══════════════════════════════════════════════════════════════
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
USERS_FILE = os.path.join(BASE_DIR, "users.json")  # ملف الأعضاء
DATA_FILE = os.path.join(BASE_DIR, "data.json")    # الاعدادات/القنوات/الحظر/الردود
LOCK = threading.RLock()

USERS = {}            # {"id": {name, username, joined, last_seen}}
BANS = {}             # {owner_id: set(user_ids)}
LABELS = {}           # {اسم الزر الأصلي: الاسم الجديد} (يتغير من لوحة المطور وينحفظ بالنسخة)
CONTENT = {}          # {مفتاح الصفحة: نص HTML جديد} (محتوى الصفحات يتغير من لوحة المطور)
EDITABLE = {}         # {مفتاح: (الاسم, الدالة الأصلية)}
REPLY_MAPPING = {}    # {chat_id: {msg_id: sender_id}}
CHANNELS = []         # [{chat_id, link, title}]
S = {'maintenance': False, 'mandatory_sub': True}
GLOBAL_BANNED = set()  # محظورين نهائياً من البوت
RPS_SCORES = {}       # {user_id: [فوز, خسارة, تعادل]}
BACKUP = {'msg_id': None}                    # رسالة النسخة الاحتياطية المثبتة عند المطور
BACKUP_STATE = {'pending': True, 'hash': None}
BACKUP_LOCK = threading.Lock()
RESTORE_WORDS = ('استرجاع', 'استرجاع النسخة', 'استرجاع النسخه', 'استرجع')
DIRTY = {'users': False, 'data': False}

ACTIVE_TARGETS = {}   # {user_id: (target_id, last_activity)}
PENDING_START = {}    # {user_id: target_id}  (ينتظر الاشتراك ثم يكمل)
PENDING_ADMIN = {}    # {DEV_ID: 'broadcast' | 'add_channel' | 'add_emoji'}
SUB_CACHE = {}
SUB_CACHE_TTL = 3  # ثواني: التحقق من الاشتراك شبه فوري (غيرها 0 لفحص كل ضغطة)
MAP_LIMIT = 300


def _load_json(path, default):
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except Exception as e:
        print(f"⚠️ تعذر قراءة {path}: {e}")
        return default


def _write_json_str(path, s):
    tmp = path + ".tmp"
    with open(tmp, 'w', encoding='utf-8') as f:
        f.write(s)
    os.replace(tmp, path)


def apply_data(d):
    """يطبق قاموس بيانات (من data.json أو من نسخة احتياطية) - يستبدل الموجود."""
    S.update(d.get('settings', {}))
    GLOBAL_BANNED.clear()
    GLOBAL_BANNED.update(int(x) for x in d.get('global_banned', []))
    CHANNELS[:] = d.get('channels', [])
    BANS.clear()
    for k, v in d.get('bans', {}).items():
        BANS[int(k)] = set(int(x) for x in v)
    REPLY_MAPPING.clear()
    for k, v in d.get('reply_mapping', {}).items():
        REPLY_MAPPING[int(k)] = {int(m): int(s) for m, s in v.items()}
    RPS_SCORES.clear()
    for k, v in d.get('rps_scores', {}).items():
        RPS_SCORES[int(k)] = list(v)
    LABELS.clear()
    LABELS.update({str(k): str(v) for k, v in (d.get('labels') or {}).items()})
    CONTENT.clear()
    CONTENT.update({str(k): str(v) for k, v in (d.get('content') or {}).items()})
    if 'sessions' in d:
        ACTIVE_TARGETS.clear()
        for k, v in (d.get('sessions') or {}).items():
            try:
                ACTIVE_TARGETS[int(k)] = (int(v), time.time())
            except (ValueError, TypeError):
                pass
    reset_emojis()
    pack = d.get('emoji_pack') or {}
    if pack.get('ids'):
        EMOJI_PACK.update(pack)
        apply_emoji_pack(pack['ids'])
    if 'backup_msg_id' in d:
        BACKUP['msg_id'] = d['backup_msg_id']


def load_all():
    USERS.update(_load_json(USERS_FILE, {}))
    apply_data(_load_json(DATA_FILE, {}))


def snapshot_data():
    return {
        'settings': S,
        'channels': CHANNELS,
        'global_banned': sorted(GLOBAL_BANNED),
        'bans': {str(k): list(v) for k, v in BANS.items()},
        'reply_mapping': {str(k): {str(m): s for m, s in v.items()} for k, v in REPLY_MAPPING.items()},
        'emoji_pack': EMOJI_PACK,
        'rps_scores': {str(k): v for k, v in RPS_SCORES.items()},
        'labels': LABELS,
        'content': CONTENT,
        'sessions': {str(k): v[0] for k, v in list(ACTIVE_TARGETS.items())},
        'backup_msg_id': BACKUP['msg_id'],
    }


def save_all(force=False):
    users_s = data_s = None
    with LOCK:
        if force or DIRTY['users']:
            users_s = json.dumps(USERS, ensure_ascii=False, indent=1)
            DIRTY['users'] = False
        if force or DIRTY['data']:
            data_s = json.dumps(snapshot_data(), ensure_ascii=False)
            DIRTY['data'] = False
    if users_s is not None or data_s is not None:
        BACKUP_STATE['pending'] = True
    try:
        if users_s is not None:
            _write_json_str(USERS_FILE, users_s)
        if data_s is not None:
            _write_json_str(DATA_FILE, data_s)
    except Exception as e:
        print(f"❌ فشل الحفظ: {e}")


BACKUP_FORMAT = "sarahni-backup"
RESTORE_WORDS = {"استرجاع", "استرجاع النسخة", "استعادة", "restore", "Restore"}


def build_backup():
    """نسخة كاملة: الأعضاء + القنوات + الحظر + الاعدادات + الايموجيات + خريطة الردود."""
    with LOCK:
        return json.dumps({
            'format': BACKUP_FORMAT,
            'version': 1,
            'exported_at': datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            'users': USERS,
            'settings': S,
            'channels': CHANNELS,
            'global_banned': list(GLOBAL_BANNED),
            'bans': {str(k): list(v) for k, v in BANS.items()},
            'reply_mapping': {str(k): {str(m): s_ for m, s_ in v.items()} for k, v in REPLY_MAPPING.items()},
            'emoji_pack': EMOJI_PACK,
            'labels': LABELS,
            'content': CONTENT,
        }, ensure_ascii=False, indent=1)


def send_backup(chat_id, caption):
    bio = io.BytesIO(build_backup().encode('utf-8'))
    fname = f"sarahni_backup_{datetime.datetime.now().strftime('%Y-%m-%d_%H-%M')}.json"
    bio.name = fname
    bot.send_document(chat_id, bio, visible_file_name=fname, caption=caption)


def _extract_users_any(d):
    """يستخرج الأعضاء من اي شكل نسخة احتياطية: قاموس {id: بيانات} أو قائمة ايديات أو قائمة قواميس،
    سواء كانت مباشرة أو داخل مفتاح مثل users / members / user_ids ..."""
    def conv(x):
        out = {}
        if isinstance(x, dict):
            for k, v in x.items():
                if str(k).lstrip('-').isdigit():
                    out[str(k)] = v if isinstance(v, dict) else {}
        elif isinstance(x, list):
            for it in x:
                if isinstance(it, (int, str)) and str(it).lstrip('-').isdigit():
                    out[str(it)] = {}
                elif isinstance(it, dict):
                    uid = it.get('id') or it.get('user_id') or it.get('uid')
                    if uid is not None and str(uid).lstrip('-').isdigit():
                        out[str(uid)] = it
        return out

    r = conv(d)
    if r:
        return r
    if isinstance(d, dict):
        for key in ('users', 'members', 'user_ids', 'ids', 'users_data', 'all_users', 'subscribers'):
            if key in d:
                r = conv(d[key])
                if r:
                    return r
        for v in d.values():  # كحل اخير: أكبر قسم يشبه قائمة أعضاء
            r = conv(v)
            if len(r) > 1:
                return r
    return {}


def restore_backup(raw):
    """يسترجع من ملف نسخة كاملة، أو من ملف users.json القديم (أعضاء فقط). يرجع نص ملخص."""
    if raw[:2] == b'\x1f\x8b':  # ملف مضغوط gzip (مثل bot_backup.json.gz من بوتات ثانية)
        raw = gzip.decompress(raw)
    d = json.loads(raw.decode('utf-8-sig'))
    full = isinstance(d, dict) and d.get('format') == BACKUP_FORMAT
    if full:
        users = d.get('users', {})
        users = {str(k): v for k, v in users.items() if str(k).isdigit() and isinstance(v, dict)}
    else:
        users = _extract_users_any(d)
        if not users:
            keys = list(d.keys())[:8] if isinstance(d, dict) else type(d).__name__
            raise ValueError(f"ما لقيت أعضاء بالملف. محتوياته: {keys}")

    with LOCK:
        for k, v in users.items():
            old = USERS.get(k)
            if old is None:
                USERS[k] = v
            else:  # ندمج: نحتفظ بأقدم تاريخ دخول
                if v.get('joined') and (not old.get('joined') or v['joined'] < old['joined']):
                    old['joined'] = v['joined']
        DIRTY['users'] = True

        if full:
            st = d.get('settings', {})
            for key in ('maintenance', 'mandatory_sub'):
                if key in st:
                    S[key] = bool(st[key])
            CHANNELS[:] = [c for c in d.get('channels', []) if isinstance(c, dict) and 'chat_id' in c]
            GLOBAL_BANNED.clear()
            GLOBAL_BANNED.update(int(x) for x in d.get('global_banned', []))
            BANS.clear()
            for k, v in d.get('bans', {}).items():
                BANS[int(k)] = set(int(x) for x in v)
            REPLY_MAPPING.clear()
            for k, v in d.get('reply_mapping', {}).items():
                REPLY_MAPPING[int(k)] = {int(m): int(x) for m, x in v.items()}
            LABELS.clear()
            LABELS.update({str(k): str(v) for k, v in (d.get('labels') or {}).items()})
            CONTENT.clear()
            CONTENT.update({str(k): str(v) for k, v in (d.get('content') or {}).items()})
            pack = d.get('emoji_pack') or {}
            if pack.get('ids'):
                EMOJI_PACK.clear()
                EMOJI_PACK.update(pack)
                apply_emoji_pack(pack['ids'])
            else:
                reset_emojis()
        DIRTY['data'] = True
        n_users, n_ch, n_gb = len(USERS), len(CHANNELS), len(GLOBAL_BANNED)
    save_all(force=True)
    SUB_CACHE.clear()
    kind = "نسخة كاملة" if full else "ملف أعضاء فقط"
    extra = f"\n📢 القنوات: {n_ch}\n🚫 المحظورين نهائياً: {n_gb}\n😀 الايموجيات: {'حزمة مخصصة' if EMOJI_PACK.get('ids') else 'الافتراضية'}" if full else ""
    return f"✅ تم الاسترجاع ({kind})\n\n👥 الأعضاء: {n_users}{extra}"


def do_restore(chat_id, doc):
    try:
        if doc.file_size and doc.file_size > 15 * 1024 * 1024:
            return safe_send(chat_id, "❌ الملف كبير جداً.")
        fi = bot.get_file(doc.file_id)
        raw = bot.download_file(fi.file_path)
        safe_send(chat_id, restore_backup(raw))
    except Exception as e:
        safe_send(chat_id, f"❌ فشل الاسترجاع: {html.escape(str(e))}")


def auto_backup():
    """نسخة تلقائية كل 24 ساعة ترسل للمطور (حتى تتوفر عند تغيير الاستضافة)."""
    if not USERS:
        return
    if time.time() - float(S.get('last_backup', 0) or 0) < 86400:
        return
    with LOCK:
        S['last_backup'] = time.time()
        DIRTY['data'] = True
    send_backup(DEV_ID, f"💾 نسخة احتياطية تلقائية ({len(USERS)} عضو)\nللاسترجاع: رد على الملف بكلمة «استرجاع»")


def saver_loop():
    last_push = 0
    while True:
        time.sleep(5)
        save_all()
        # نسخة احتياطية تلقائية للمطور (على الأكثر مرة بالدقيقة)
        if BACKUP_STATE['pending'] and time.time() - last_push >= 60:
            BACKUP_STATE['pending'] = False
            last_push = time.time()
            push_backup()


# ═══════════════════════════════════════════════════════════════
# 💾 النسخة الاحتياطية (ملف واحد مثبت عند المطور فقط) + الاسترجاع
# ═══════════════════════════════════════════════════════════════
_BOT_ID = {}


def get_bot_id():
    if 'id' not in _BOT_ID:
        _BOT_ID['id'] = bot.get_me().id
    return _BOT_ID['id']


def build_backup_body():
    with LOCK:
        data = snapshot_data()
        data.pop('backup_msg_id', None)
        return json.dumps({'version': 1, 'users': USERS, 'data': data}, ensure_ascii=False, sort_keys=True)


def push_backup(force=False):
    """يحدّث ملف النسخة الاحتياطية المثبت عند المطور (يعدّل نفس الرسالة، وينشئ وحدة جديدة اذا ضاعت)."""
    with BACKUP_LOCK:
        try:
            if not USERS and not CHANNELS:
                return False
            body = build_backup_body()
            h = hashlib.md5(body.encode('utf-8')).hexdigest()
            if not force and h == BACKUP_STATE['hash']:
                return True
            path = os.path.join(BASE_DIR, "sarahni_backup.json")
            with open(path, 'w', encoding='utf-8') as f:
                f.write(body)
            with LOCK:
                n_users, n_ch = len(USERS), len(CHANNELS)
                n_bans = len(GLOBAL_BANNED)
            now = datetime.datetime.now().strftime("%Y/%m/%d - %I:%M %p")
            cap = (f"💾 <b>نسخة احتياطية تلقائية</b>\n👥 الأعضاء: {n_users}\n📢 القنوات: {n_ch}\n"
                   f"🚫 محظورين نهائياً: {n_bans}\n🕒 {now}\n\n"
                   "↩️ للاسترجاع (حتى لو تغيرت الاستضافة): رد على هذا الملف بكلمة <code>استرجاع</code>")
            msg_id = BACKUP['msg_id']
            done = False
            if msg_id:
                try:
                    with open(path, 'rb') as f:
                        bot.edit_message_media(types.InputMediaDocument(f, caption=cap, parse_mode='HTML'),
                                               chat_id=DEV_ID, message_id=msg_id)
                    done = True
                except ApiTelegramException as e:
                    if 'not modified' in str(e).lower():
                        done = True
                    else:
                        print(f"backup edit failed, sending new: {e}")
            if not done:
                with open(path, 'rb') as f:
                    m = bot.send_document(DEV_ID, f, caption=cap, visible_file_name="sarahni_backup.json")
                try:
                    bot.pin_chat_message(DEV_ID, m.message_id, disable_notification=True)
                except Exception as e:
                    print(f"backup pin failed: {e}")
                old = msg_id
                BACKUP['msg_id'] = m.message_id
                DIRTY['data'] = True
                if old:
                    try:
                        bot.unpin_chat_message(DEV_ID, old)
                    except Exception:
                        pass
            BACKUP_STATE['hash'] = h
            return True
        except Exception as e:
            print(f"❌ backup error: {e}")
            return False


def restore_command(message):
    """استرجاع من ملف نسخة احتياطية: رد على الملف بكلمة استرجاع (او ارسل الملف مع كابشن استرجاع)."""
    chat_id = message.chat.id
    src = None
    if message.reply_to_message and message.reply_to_message.document:
        src = message.reply_to_message
    elif message.document:
        src = message
    if src is None:
        safe_send(chat_id, "↩️ رد على ملف النسخة الاحتياطية بكلمة: <code>استرجاع</code>")
        return
    doc = src.document
    try:
        if doc.file_size and doc.file_size > 20 * 1024 * 1024:
            safe_send(chat_id, "❌ الملف كبير جداً.")
            return
        fi = bot.get_file(doc.file_id)
        raw = bot.download_file(fi.file_path)
        if raw[:2] == b'\x1f\x8b':
            raw = gzip.decompress(raw)
        obj = json.loads(raw.decode('utf-8-sig'))
        if isinstance(obj, dict) and obj.get('format') == BACKUP_FORMAT:  # نسخة من الصيغة الثانية
            safe_send(chat_id, restore_backup(raw))
            return
        if not isinstance(obj, dict) or ('users' not in obj and 'data' not in obj):
            # صيغة نسخة ثانية/قديمة: نستخرج الأعضاء بالطريقة المرنة
            safe_send(chat_id, restore_backup(raw))
            return
        users = obj.get('users', {})
        data = obj.get('data', {})
        data.pop('backup_msg_id', None)
        with LOCK:
            for k, v in users.items():     # الأعضاء تندمج (النسخة تغلب، والجدد الموجودين يبقون)
                USERS[str(k)] = v
            apply_data(data)               # باقي الاعدادات تستبدل بالكامل
            DIRTY['users'] = True
            DIRTY['data'] = True
        SUB_CACHE.clear()

        # نكمل التحديث على نفس الملف المثبت
        try:
            if src.from_user and src.from_user.id == get_bot_id():
                old = BACKUP['msg_id']
                BACKUP['msg_id'] = src.message_id
                if old and old != src.message_id:
                    for fn in (bot.unpin_chat_message, bot.delete_message):
                        try:
                            fn(DEV_ID, old)
                        except Exception:
                            pass
                try:
                    bot.pin_chat_message(DEV_ID, src.message_id, disable_notification=True)
                except Exception:
                    pass
        except Exception as e:
            print(f"restore pin error: {e}")
        save_all(force=True)
        BACKUP_STATE['hash'] = None
        BACKUP_STATE['pending'] = True
        with LOCK:
            report = (f"✅ <b>تم الاسترجاع بنجاح</b>\n\n👥 الأعضاء: {len(USERS)}\n📢 القنوات: {len(CHANNELS)}\n"
                      f"🚫 محظورين نهائياً: {len(GLOBAL_BANNED)}\n🔗 ردود/حظر الروابط: {len(REPLY_MAPPING)} محادثة\n"
                      f"✨ الايموجيات: {'حزمة مخصصة' if EMOJI_PACK.get('ids') else 'الافتراضية'}")
        safe_send(chat_id, report)
    except Exception as e:
        safe_send(chat_id, f"❌ فشل الاسترجاع: {html.escape(str(e))}")


@bot.message_handler(commands=['restore'])
def restore_cmd(message):
    if message.from_user.id == DEV_ID:
        restore_command(message)
        try:
            auto_backup()
        except Exception as e:
            print(f"auto backup error: {e}")


def register_user(u, via=None):
    if u is None:
        return
    uid = str(u.id)
    name = f"{getattr(u, 'first_name', '') or ''} {getattr(u, 'last_name', '') or ''}".strip()
    uname = getattr(u, 'username', None) or ''
    now = datetime.datetime.now()
    new_info = None
    with LOCK:
        info = USERS.get(uid)
        if info is None:
            USERS[uid] = {'name': name, 'username': uname,
                          'joined': now.strftime("%Y-%m-%d %H:%M:%S"),
                          'last_seen': now.strftime("%Y-%m-%d %H:%M:%S")}
            DIRTY['users'] = True
            today = now.strftime("%Y-%m-%d")
            new_info = (len(USERS), sum(1 for v in USERS.values() if str(v.get('joined', '')).startswith(today)))
        else:
            changed = info.get('name') != name or info.get('username') != uname
            try:
                old = datetime.datetime.strptime(info.get('last_seen', ''), "%Y-%m-%d %H:%M:%S")
                stale = (now - old).total_seconds() > 3600
            except Exception:
                stale = True
            if changed or stale:
                info['name'] = name
                info['username'] = uname
                info['last_seen'] = now.strftime("%Y-%m-%d %H:%M:%S")
                DIRTY['users'] = True


def is_banned(owner_id, user_id):
    with LOCK:
        return user_id in BANS.get(owner_id, set())


def ban_add(owner_id, user_id):
    with LOCK:
        BANS.setdefault(owner_id, set()).add(user_id)
        DIRTY['data'] = True


def ban_remove(owner_id, user_id):
    with LOCK:
        if user_id in BANS.get(owner_id, set()):
            BANS[owner_id].discard(user_id)
            DIRTY['data'] = True
            return True
    return False


def map_msg(owner_id, msg_id, sender_id):
    with LOCK:
        m = REPLY_MAPPING.setdefault(owner_id, {})
        m[msg_id] = sender_id
        if len(m) > MAP_LIMIT:
            for k in list(m.keys())[:len(m) - MAP_LIMIT]:
                del m[k]
        DIRTY['data'] = True


def get_mapping(owner_id, msg_id):
    with LOCK:
        return REPLY_MAPPING.get(owner_id, {}).get(msg_id)


# ───── الحظر النهائي من البوت (من لوحة المطور)
def is_global_banned(uid):
    return uid != DEV_ID and uid in GLOBAL_BANNED


def blocked(user_id, chat_id):
    if is_global_banned(user_id):
        safe_send(chat_id, "🚫 أنت محظور نهائياً من استخدام هذا البوت.")
        return True
    return False


def user_label(uid):
    info = USERS.get(str(uid), {})
    name = html.escape(info.get('name') or 'بلا اسم')
    un = info.get('username')
    return name + (f" (@{un})" if un else "") + f" [<code>{uid}</code>]"


def resolve_user(ident):
    """يحوّل يوزر أو آيدي الى آيدي رقمي. اليوزر لازم يكون سبق واستخدم البوت (أو تيليجرام يعرفه)."""
    ident = (ident or '').strip()
    ident = re.sub(r'^(https?://)?t\.me/', '', ident).lstrip('@').strip()
    if not ident:
        return None
    if ident.isdigit():
        return int(ident)
    low = ident.lower()
    with LOCK:
        for k, v in USERS.items():
            if (v.get('username') or '').lower() == low:
                return int(k)
    try:
        chat = bot.get_chat('@' + ident)
        if chat.type == 'private':
            return chat.id
    except Exception:
        pass
    return None


def ban_user_global(uid):
    with LOCK:
        new = uid not in GLOBAL_BANNED
        GLOBAL_BANNED.add(uid)
        DIRTY['data'] = True
    clear_session(uid)
    PENDING_START.pop(uid, None)
    SUB_CACHE.pop(uid, None)
    if new:
        safe_send(uid, "🚫 تم حظرك نهائياً من استخدام البوت.")
    return new


def unban_user_global(uid):
    with LOCK:
        had = uid in GLOBAL_BANNED
        GLOBAL_BANNED.discard(uid)
        DIRTY['data'] = True
    if had:
        safe_send(uid, "✅ تم فك الحظر عنك، تقدر تستخدم البوت من جديد. أرسل /start")
    return had


load_all()

# ═══════════════════════════════════════════════════════════════
# 🎁 التبرع + روابط القناة
# ═══════════════════════════════════════════════════════════════
def create_donate_link():
    try:
        prices = [types.LabeledPrice(label="تبرع", amount=20)]
        return bot.create_invoice_link(title="تبرع لدعم بوت صارحني",
                                       description="تبرع بـ 20 نجمة لدعم استمرار عمل البوت.",
                                       payload="donate_stars_20", provider_token="",
                                       currency="XTR", prices=prices)
    except Exception:
        return None


DONATE_LINK = create_donate_link()


def donate_line():
    if DONATE_LINK:
        return f'{tg_emoji("🎁", "trophy")} <a href="{DONATE_LINK}">- تبرع لإستمرار عمل بوت صارحني</a>'
    return f'{tg_emoji("🎁", "trophy")} - تبرع لإستمرار عمل بوت صارحني'


def channel_line():
    return f'{tg_emoji("💜", "gem")} - فضلاً تابع قناتنا <a href="https://t.me/FD_CQ">مَشاعِر .</a> {tg_emoji("🌿", "check")}'


def footer():
    return channel_line() + "\n" + donate_line()


try:
    bot.set_my_commands([
        types.BotCommand("start", "🚀 رسالة البدء"), types.BotCommand("help", "⚙️ أوامر البوت"),
        types.BotCommand("termsofuse", "📝 شروط الإستخدام"), types.BotCommand("privacy", "🔒 سياسة الخصوصية"),
        types.BotCommand("exit", "🚪 للخروج من رابط الصراحة"), types.BotCommand("link", "🔗 إنشاء رابط صراحة"),
        types.BotCommand("unbanall", "🚫 رفع حظر الجميع"), types.BotCommand("unban", "⛔ رفع الحظر"),
        types.BotCommand("ban", "🛑 حظر"), types.BotCommand("report", "⚠️ ابلاغ"),
    ])
except Exception:
    pass


def strip_switch_inline(markup):
    """نسخة من الأزرار بدون أزرار switch_inline (تُستعمل اذا تيليجرام رفضها)."""
    try:
        new = types.InlineKeyboardMarkup()
        for row in markup.keyboard:
            keep = [b for b in row if getattr(b, 'switch_inline_query', None) is None]
            if keep:
                new.row(*keep)
        return new
    except Exception:
        return markup


def safe_send(chat_id, text, **kw):
    kw.setdefault('disable_web_page_preview', True)
    try:
        return bot.send_message(chat_id, decorate(text), **kw)
    except Exception as e:
        print(f"send error ({chat_id}): {e}")
        if kw.get('reply_markup') is not None and 'BUTTON' in str(e).upper():
            try:
                kw['reply_markup'] = strip_switch_inline(kw['reply_markup'])
                return bot.send_message(chat_id, decorate(text), **kw)
            except Exception as e2:
                print(f"send retry error ({chat_id}): {e2}")
        return None


# ═══════════════════════════════════════════════════════════════
# 📩 سجلات القناة
# ═══════════════════════════════════════════════════════════════
def log_to_channel(user, action, target_id=None, content_type=None, extra_text=None, src=None):
    try:
        first_name = getattr(user, 'first_name', '') or ''
        last_name = getattr(user, 'last_name', '') or ''
        full_name = f"{first_name} {last_name}".strip() or "مستخدم بلا اسم"
        uname = getattr(user, 'username', None)
        username = f"@{uname}" if uname else "لا يوجد"
        user_id = getattr(user, 'id', 'غير معروف')

        if target_id:
            title = "📩 رسالة صراحة جديدة!" if content_type != 'reply' else "💌 رد على رسالة!"
        else:
            title = "🔔 نشاط جديد في البوت"

        def build(name_html):
            t = f"{title}\n\n👤 معلومات المرسل:\n"
            t += f"• الاسم: {name_html}\n"
            t += f"• اليوزر: {username}\n"
            t += f"• الآيدي: <code>{user_id}</code>\n\n"
            if target_id:
                t += f"🎯 معرف المستلم:\n• الآيدي: <code>{target_id}</code>\n\n"
                t += f"💬 النوع: {content_type}\n"
            t += f"⚡ الإجراء: {action}"
            if extra_text:
                t += f"\n\n📝 المحتوى:\n{str(extra_text)[:3000]}"
            return t

        btn_name = full_name[:20]
        # عنده يوزر => رابط t.me (يشتغل دائماً) | ما عنده => فتح بالآيدي
        open_url = f"https://t.me/{uname}" if uname else f"tg://user?id={user_id}"
        markup = types.InlineKeyboardMarkup()
        markup.row(types.InlineKeyboardButton(text=f"👤 فتح حساب {btn_name}", url=open_url))

        info_id = None
        try:
            info_id = bot.send_message(LOG_CHANNEL, build(html.escape(full_name)), reply_markup=markup,
                                       disable_web_page_preview=True).message_id
        except ApiTelegramException as e:
            msg = str(e)
            if "BUTTON" in msg.upper() or "can't be used" in msg:
                # تيليجرام رفض الزر (خصوصية الشخص) => نخلي الاسم نفسه منشن يفتح الحساب
                mention = f'<a href="tg://user?id={user_id}">{html.escape(full_name)}</a>'
                info_id = bot.send_message(LOG_CHANNEL, build(mention), disable_web_page_preview=True).message_id
            else:
                print(f"❌ [سجل] فشل الإرسال. تأكد أن البوت مشرف والآيدي صحيح: {e}")

        # نسخة من الرسالة نفسها بالقناة كما هي (صورة/فيديو/ملصق/صوت/ملف...) رد على رسالة المعلومات
        if src is not None:
            is_plain_text = src.content_type == 'text' and len(src.text or '') <= 3000
            if not is_plain_text:
                try:
                    kw = {'reply_to_message_id': info_id} if info_id else {}
                    bot.copy_message(chat_id=LOG_CHANNEL, from_chat_id=src.chat.id,
                                     message_id=src.message_id, **kw)
                except Exception as e:
                    print(f"❌ [سجل] تعذر نسخ الرسالة للقناة: {e}")
    except Exception as e:
        print(f"❌ [سجل] خطأ غير متوقع: {e}")


def bg_notify(user, action, target_id=None, content_type=None, extra_text=None, src=None):
    threading.Thread(target=log_to_channel, args=(user, action, target_id, content_type, extra_text, src),
                     daemon=True).start()


# ═══════════════════════════════════════════════════════════════
# 🛡️ الاشتراك الاجباري
# ═══════════════════════════════════════════════════════════════
def is_subscribed(user_id, force=False):
    if user_id == DEV_ID or not S['mandatory_sub'] or not CHANNELS:
        return True
    now = time.time()
    ts = SUB_CACHE.get(user_id)
    if not force and ts and now - ts < SUB_CACHE_TTL:  # كاش قصير جداً (ثواني) حتى ما نكرر الفحص بنفس الضغطة
        return True

    for ch in list(CHANNELS):
        try:
            m = bot.get_chat_member(ch['chat_id'], user_id)
            ok = m.status in ('member', 'administrator', 'creator') or \
                (m.status == 'restricted' and getattr(m, 'is_member', False))
            if not ok:
                SUB_CACHE.pop(user_id, None)
                return False
        except ApiTelegramException as e:
            err = str(e).lower()
            if 'participant' in err or 'user not found' in err:
                SUB_CACHE.pop(user_id, None)
                return False
            # البوت ما يكدر يفحص القناة (مو مشرف / قناة محذوفة) => ما نحبس المستخدمين بسببها
            print(f"⚠️ تعذر فحص القناة {ch.get('title')}: {e}")
        except Exception as e:
            print(f"⚠️ خطأ فحص الاشتراك: {e}")

    SUB_CACHE[user_id] = now
    return True


def send_subscription_message(chat_id):
    if not CHANNELS:
        return
    markup = types.InlineKeyboardMarkup()
    for ch in CHANNELS:
        markup.row(create_btn(ch['title'], url=ch['link'], emoji_id=E['bell'], color='primary'))
    markup.row(create_btn("تحقق من الاشتراك", callback="check_sub", emoji_id=E['check'], color='success'))
    safe_send(chat_id, f"{tg_emoji('⚠️', 'warning')} عذراً، يجب عليك الاشتراك في القنوات/الكروبات التالية أولاً:",
              reply_markup=markup)


def gate(user_id, chat_id):
    """صيانة + اشتراك. يرجع True اذا مسموح يكمل."""
    if blocked(user_id, chat_id):
        return False
    if S['maintenance'] and user_id != DEV_ID:
        safe_send(chat_id, f"{tg_emoji('⚠️', 'warning')} جاري تصليح وتحديث البوت يرجى الانتظار.")
        return False
    if not is_subscribed(user_id):
        send_subscription_message(chat_id)
        return False
    return True


# ═══════════════════════════════════════════════════════════════
# 📝 النصوص والواجهات (دوال حتى تتحدث الايموجيات مباشرة)
# ═══════════════════════════════════════════════════════════════
def render_content(c):
    return RAW_MARK + c.replace('{footer}', footer()).replace('{dev}', DEV_USERNAME)


def editable(key, label):
    """يخلي نص الصفحة قابل للتعديل من لوحة المطور (اذا المطور عدّله يظهر نصه بدل الأصلي)."""
    def deco(fn):
        def wrapper(*a, **k):
            c = CONTENT.get(key)
            if c:
                return render_content(c).replace('{name}', k.get('name') or '')
            return fn(*a, **k)
        wrapper.__name__ = fn.__name__
        EDITABLE[key] = (label, fn)
        return wrapper
    return deco


@editable('privacy', 'سياسة الخصوصية')
def privacy_text():
    return (f"{tg_emoji('🔐', 'cross')} سياسة الخصوصية\n\nفي بوت صارحني، ندرك أن خصوصية معلوماتك الشخصية هامة لك ولنا.\n\n"
            "◾️ من خلال الاستمرار في استخدام بوت صارحني، فإنك توافق على سياسة الخصوصية لدينا.\n\n"
            "◾️ إذا كان لديك أي سؤال الرجاء مراسلتنا: " + DEV_USERNAME + "\n\n" + footer())


@editable('terms', 'شروط الاستخدام')
def terms_text():
    return (f"{tg_emoji('📝', 'pencil')} شروط الاستخدام\n\nمن خلال استخدامك لبوت صارحني، فإنك توافق على الالتزام بالشروط والأحكام:\n\n"
            "1️⃣ استخدام البوت بطريقة قانونية.\n2️⃣ عدم تعطيل أو إتلاف البوت.\n3️⃣ عدم الإعلان أو التسويق دون إذن.\n"
            "4️⃣ عدم نشر الكراهية أو المحتوى الإباحي.\n\n◾️ إذا كان لديك أي سؤال الرجاء مراسلتنا: "
            + DEV_USERNAME + "\n\n" + footer())


@editable('commands', 'اوامر البوت')
def commands_text():
    return (f"اهلاً بك:\n\n"
            f"{tg_emoji('⁉️', 'h_q')} إذا ظهرت لك رسالة :\n"
            "{ ▪️ رسالة غير مفهومة .}\n"
            f"{tg_emoji('⚪️', 'h_circle')} يوجد لديك 4 أسباب لظهور هذه الرسالة\n\n"
            "1️⃣. لم تقم بالدخول إلى رابط أيّ شخص حتى ترسل رسائل المصارحة له\n"
            "2️⃣. قمت بارسال رسالتك دون عمل رد على شيء\n"
            "3️⃣. قمت بعمل رد على رسالة بوت وليس على رسالة الشخص الذي قام بارسال رسالة صراحة لك\n"
            "4️⃣. قمت بعمل رد على رسالة مصارحة وصلتك قبل أكثر من يومين (هذا التقييد من تيليجرام وليس منا)\n\n"
            f"{tg_emoji('❗️', 'h_note')} <b>ملاحظة :</b> إن واجهتك مشاكل أخرى لاتتردد في إخبارنا بها على بوت التواصل : " + DEV_USERNAME + "\n\n"
            f"{tg_emoji('✨', 'h_update')} تحديث جديد لبوت صارحني\n\n"
            f"{tg_emoji('🌟', 'h_star')} بعض الأوامر الخاصة بك:\n\n"
            "◾️ /ban - مع الرد على الرسالة - حظر\n"
            f"{tg_emoji('◻️', 'c_unban')} /unban - مع الرد على الرسالة - رفع الحظر\n"
            f"{tg_emoji('⚪️', 'c_unbanall')} /unbanall - لرفع الحظر عن جميع المحظورين - رفع حظر الجميع\n"
            f"{tg_emoji('⚠️', 'c_report')} /report - للابلاغ عن محتوى مخالف شروط الاستخدام - ابلاغ\n"
            f"{tg_emoji('📎', 'c_link')} /link - لإنشاء رابط صراحة خاص بك - الرابط\n"
            f"{tg_emoji('🚸', 'c_exit')} /exit - للخروج من رابط الصراحة الذي دخلت إليه - خروج\n"
            f"{tg_emoji('✒️', 'c_privacy')} /privacy - لقراءة سياسة الخصوصية بوت صارحني\n"
            f"{tg_emoji('📝', 'c_terms')} /termsofuse - لقراءة شروط إستخدام بوت صارحني\n\n"
            f'- فضلاً تابع قناتنا <a href="https://t.me/FD_CQ">{{جديدنا على التيليجرام}}</a> '
            f"{tg_emoji('🤍', 'f_heart')}{tg_emoji('🌿', 'f_leaf')}\n\n"
            + (f'<a href="{DONATE_LINK}">- تبرع لإستمرار عمل بوت صارحني</a>' if DONATE_LINK
               else "- تبرع لإستمرار عمل بوت صارحني") + f" {tg_emoji('🎁', 'f_gift')}")


@editable('about', 'عن بوت صارحني')
def about_text():
    sq = tg_emoji('◻️', 'a_sq')
    return (f"{tg_emoji('📩', 'a_title')} بوت صارحني\n"
            f"{sq} صارحني لتلقي النقد البناء بسرية تامة لتنمية الذات مع الحفاظ على سرية هوية المرسل وخصوصية الرسائل\n\n"
            f"{sq} احصل على نقد بناء بسرية تامة من زملائك في العمل وأصدقائك.\n\n"
            "◾️ الفائدة .\n"
            f"{sq} عزز نقاط القوة لديك\n"
            f"{sq} عالج نقاط ضعفك\n"
            f"{sq} عزز صداقاتك بمعرفة مزاياك وعيوبك\n"
            f"{sq} مكّن أصحابك من مصارحتك\n\n"
            f"{tg_emoji('📱', 'a_phone')} يتيح لك بوت صارحني مشاركة الرابط والرد على الرسائل بسهولة وحظر المستخدمين المزعجين\n\n"
            f"{tg_emoji('⚪️', 'a_circle')} هل أنت مستعد لمعرفة ملاحظات الناس عنك بدون أن تعرفهم ؟\n\n"
            f"{tg_emoji('💡', 'a_bulb')} إصدار البوت : <b>V1.4</b>\n"
            f"{tg_emoji('🐘', 'a_php')} إصدار ملف البوت : <b>Php8.1.13</b>\n"
            f"{tg_emoji('👨🏻‍🔧', 'a_dev')} حساب المبرمج : " + DEV_USERNAME + "\n\n"
            f'- فضلاً تابع قناتنا <a href="https://t.me/FD_CQ">{{جديدنا على التيليجرام}}</a> '
            f"{tg_emoji('🤍', 'f_heart')}{tg_emoji('🌿', 'f_leaf')}\n\n"
            + (f'<a href="{DONATE_LINK}">- تبرع لإستمرار عمل بوت صارحني</a>' if DONATE_LINK
               else "- تبرع لإستمرار عمل بوت صارحني") + f" {tg_emoji('🎁', 'f_gift')}")


@editable('welcome', 'رسالة الترحيب (/start)')
def welcome_text(name=None):
    return (f"{tg_emoji('📮', 'sparkles')} اهلاً بك {name or ''}:\n\nبوت صارحني\n\nاحصل على نقد بناء بسرية تامة من زملائك في العمل وأصدقائك.\n\n"
            f"{tg_emoji('🌐', 'link')} احصل على الرابط الخاص بك.\n"
            f"{tg_emoji('❤️', 'gem')} إقرأ ما كتبه الناس عنك.\n"
            f"{tg_emoji('⚙️', 'settings')} أوامر البوت - /help\n\n" + footer())


def get_back_markup():
    markup = types.InlineKeyboardMarkup()
    markup.row(create_btn("رجوع", callback="back", emoji_id=E['arrow'], color='danger'))
    return markup


def get_main_markup(user_id):
    markup = types.InlineKeyboardMarkup()
    if DONATE_LINK:
        markup.row(create_btn("تبرع - Donate", url=DONATE_LINK, emoji_id=E['trophy'], color='success'))
    markup.row(create_btn("المطور", url="https://t.me/u_8_y", emoji_id=E['people'], color='primary'))
    markup.row(
        create_btn("شروط الاستخدام", callback="terms", emoji_id=E['pencil'], color='primary'),
        create_btn("سياسة الخصوصية", callback="privacy", emoji_id=E['check'], color='primary'))
    markup.row(
        create_btn("اوامر البوت", callback="commands", emoji_id=E['settings'], color='primary'),
        create_btn("عن بوت صارحني", callback="about", emoji_id=E['bulb'], color='primary'))
    markup.row(create_btn("انشاء رابط خاص", callback="generate_link", emoji_id=E['link'], color='success'))
    markup.row(create_btn("قسم الألعاب", callback="games", emoji_id=E['fire'], color='primary'))
    if user_id == DEV_ID:
        markup.row(create_btn("لوحة التحكم", callback="admin_panel", emoji_id=E['crown'], color='danger'))
    return markup


def get_admin_markup():
    markup = types.InlineKeyboardMarkup()
    m_text = "تشغيل البوت" if S['maintenance'] else "تعطيل البوت (الصيانة)"
    m_color = "success" if S['maintenance'] else "danger"
    markup.row(create_btn(m_text, callback="admin_toggle_maintenance", emoji_id=E['settings'], color=m_color))
    markup.row(create_btn("إذاعة جماعية", callback="admin_broadcast", emoji_id=E['bell'], color='success'))
    markup.row(create_btn("ادارة القنوات", callback="admin_channels", emoji_id=E['link'], color='primary'),
               create_btn("الاعدادات", callback="admin_settings", emoji_id=E['sparkles'], color='primary'))
    markup.row(create_btn("الاحصائيات", callback="admin_stats", emoji_id=E['chart'], color='primary'),
               create_btn("نسخة احتياطية", callback="admin_export", emoji_id=E['people'], color='primary'))
    markup.row(create_btn("حظر مستخدم", callback="admin_gban", emoji_id=E['cross'], color='danger'),
               create_btn("فك الحظر", callback="admin_gunban", emoji_id=E['check'], color='success'))
    markup.row(create_btn("قائمة المحظورين", callback="admin_gbanlist", emoji_id=E['warning'], color='primary'))
    markup.row(create_btn("نسخة احتياطية الآن", callback="admin_backup_now", emoji_id=E['bulb'], color='primary'))
    markup.row(create_btn("ايموجيات (رابط حزمة)", callback="admin_emojis", emoji_id=E['gem'], color='success'))
    markup.row(create_btn("تسمية الأزرار", callback="admin_labels", emoji_id=E['pencil'], color='primary'))
    markup.row(create_btn("تعديل محتوى الصفحات", callback="admin_content", emoji_id=E['settings'], color='success'))
    return markup


def display_name(uid):
    """اسم المستخدم كمنشن (رابط) لحسابه، للعرض في رسالة الترحيب."""
    info = USERS.get(str(uid), {})
    nm = (info.get('name') or '').strip() or 'صديقي'
    return f'<a href="tg://user?id={uid}">{html.escape(nm)}</a>'


def link_text(uid):
    """رسالة (رابطك الخاص جاهز) مع الاقتباسات + نصائح + القنوات والتبرع."""
    return (f"{tg_emoji('🔗', 'l_title')} <b>رابطك الخاص جاهز</b>\n\n"
            f"<blockquote>{tg_emoji('📣', 'l_mega')} انشره في البايو، القصص، القروبات — وكل من يفتحه "
            "يستطيع مصارحتك <b>دون أن تعرف هويته.</b></blockquote>\n\n"
            f"<blockquote expandable>{tg_emoji('💡', 'l_bulb')} <b>نصائح لزيادة رسائلك</b>\n"
            f"{tg_emoji('📌', 'l_pin')} ثبّته في بايو انستقرام وتيك توك\n"
            f"{tg_emoji('🔁', 'l_repeat')} أعد نشره كل فترة — الجدد لا يرون القديم\n"
            f"{tg_emoji('🎨', 'l_palette')} شارك بطاقات أجمل الرسائل فيزيد الفضول</blockquote>\n\n"
            + footer())


def welcome_menu(chat_id, user_id):
    safe_send(chat_id, welcome_text(name=display_name(user_id)), reply_markup=get_main_markup(user_id))


PENDING_CUSTOM = {}   # {user_id: True} ينتظر المستخدم يكتب نص رسالته الخاصة
PENDING_SAVE = {}     # {user_id: True} ينتظر المستخدم يرسل رسالته المحفوظة (بايموجياته المميزة)
CUSTOM_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "custom_msgs.json")
try:
    with open(CUSTOM_FILE, encoding='utf-8') as _f:
        CUSTOM_SAVED = json.load(_f)  # {user_id(str): html}
except Exception:
    CUSTOM_SAVED = {}


def _save_custom():
    try:
        with open(CUSTOM_FILE, 'w', encoding='utf-8') as f:
            json.dump(CUSTOM_SAVED, f, ensure_ascii=False)
    except Exception as e:
        print(f"[رسالة مخصصة] فشل الحفظ: {e}")


@bot.message_handler(commands=['msg'])
def cmd_msg(message):
    if message.chat.type != 'private':
        return
    uid = message.from_user.id
    PENDING_CUSTOM.pop(uid, None)
    PENDING_SAVE[uid] = True
    safe_send(message.chat.id,
              f"{tg_emoji('✏️', 'pencil')} <b>اكتب رسالتك الحين</b> بالإيموجيات اللي تريدها (حتى المميزة)\n\n"
              f"{tg_emoji('✨', 'sparkles')} بعدها اكتب <code>@{BOT_USERNAME}</code> بأي محادثة واختر <b>رسالتك المحفوظة</b>، "
              "وتطلع بالضبط مثل ما كتبتها.")


@bot.message_handler(commands=['delmsg'])
def cmd_delmsg(message):
    if message.chat.type != 'private':
        return
    uid = message.from_user.id
    PENDING_SAVE.pop(uid, None)
    if CUSTOM_SAVED.pop(str(uid), None) is not None:
        _save_custom()
    safe_send(message.chat.id, f"{tg_emoji('✅', 'check')} انحذفت رسالتك المحفوظة.")
CUSTOM_MAX = 700

EMOJI_RE = re.compile(r'(?:[\U00010000-\U0010ffff]|[☀-➿])[️‍]?')
EMOJI_MAP = {'❤': 'gem', '🖤': 'gem', '💜': 'gem', '💙': 'gem', '💚': 'gem', '💛': 'gem', '🧡': 'gem',
             '🤍': 'gem', '🤎': 'gem', '💔': 'gem', '💎': 'gem', '🔥': 'fire', '✨': 'sparkles',
             '⭐': 'sparkles', '🌟': 'sparkles', '💡': 'bulb', '👑': 'crown', '🏆': 'trophy',
             '✅': 'check', '❌': 'cross', '⚠': 'warning', '🔔': 'bell'}
EMOJI_FALLBACK = ['gem', 'fire', 'sparkles', 'trophy', 'bulb', 'crown', 'bell', 'check', 'chart', 'people']


def premiumize(html_text):
    """يحوّل الايموجيات العادية بالنص الى ايموجيات مميزة (ويترك المميزة الموجودة كما هي)."""
    def repl(m):
        s = m.group(0)
        ch = s[0]
        key = EMOJI_MAP.get(ch) or EMOJI_FALLBACK[ord(ch) % len(EMOJI_FALLBACK)]
        eid = E.get(key)
        return f'<tg-emoji emoji-id="{eid}">{s}</tg-emoji>' if eid else s

    parts = re.split(r'(<tg-emoji[^>]*>.*?</tg-emoji>)', html_text, flags=re.S)
    return ''.join(p if p.startswith('<tg-emoji') else EMOJI_RE.sub(repl, p) for p in parts)


def send_share_card(chat_id, user_id, custom=None):
    """رسالة مرتبة بايموجيات مميزة وزر ملون. المستخدم يحولها للقناة/الكروب (التحويل يحافظ على الشكل).
    custom: نص المستخدم الخاص (اذا None تنرسل الرسالة الجاهزة)."""
    user_link = f"https://t.me/{BOT_USERNAME}?start={user_id}"
    if custom:
        card = RAW_MARK + custom  # نص المستخدم فقط، وايموجياته تتحول لمميزة
    else:
        card = (f"{tg_emoji('💜', 'gem')} <b>صارحني بكل راحة وبسرية تامة!</b> {tg_emoji('✨', 'sparkles')}\n\n"
                f"<blockquote>{tg_emoji('🔥', 'fire')} قل اللي بقلبك وبدون ما أعرف من انت، "
                "ولا تخاف ولا تستحي، الهوية تبقى سر بينك وبين نفسك.</blockquote>\n\n"
                f"{tg_emoji('📮', 'sparkles')} <b>شنو تكدر ترسل؟</b>\n"
                f"{tg_emoji('💡', 'bulb')} نقد بناء يخليني أتطور وأصير أحسن\n"
                f"{tg_emoji('🔥', 'fire')} رأي صريح عني وعن شخصيتي\n"
                f"{tg_emoji('💜', 'gem')} كلمة حلوة تفرّح القلب وتغيّر مزاج يومي\n"
                f"{tg_emoji('👑', 'crown')} سؤال، اعتراف، أو أي شي يدور ببالك\n\n"
                f"{tg_emoji('✅', 'check')} <b>بدون اسم، بدون حساب، بدون أي تتبع.</b>\n"
                f"{tg_emoji('🏆', 'trophy')} اضغط الزر تحت واكتب صراحتك الحين، وراح توصلني مباشرة!")
    markup = types.InlineKeyboardMarkup()
    markup.row(create_btn("أرسل لي صراحتك", url=user_link, emoji_id=E['gem'], color='success'))
    safe_send(chat_id, card, reply_markup=markup)
    safe_send(chat_id, f"{tg_emoji('💡', 'bulb')} حوّل رسالتك لقناتك أو كروبك أو أي شخص")


_INLINE_CACHE = {'t': 0, 'v': True}


def inline_enabled():
    """هل الوضع الانلاين مفعّل للبوت (من BotFather /setinline)؟ يتحدث كل دقيقة."""
    if time.time() - _INLINE_CACHE['t'] > 60:
        try:
            _INLINE_CACHE['v'] = bool(getattr(bot.get_me(), 'supports_inline_queries', True))
        except Exception:
            pass
        _INLINE_CACHE['t'] = time.time()
    return _INLINE_CACHE['v']


def share_url(uid):
    """نافذة المشاركة الرسمية بتيليجرام: يختار المحادثة، ويكدر يرسل الرابط جاهز أو يكتب نص ويا.
    تشتغل سواء الوضع المضمن (inline) مفعّل أو لا."""
    from urllib.parse import quote
    link = f"https://t.me/{BOT_USERNAME}?start={uid}"
    text = "صارحني بكل راحة وبسرية تامة 💜 (هويتك تبقى سر)"
    return "https://t.me/share/url?url=" + quote(link, safe='') + "&text=" + quote(text, safe='')


def link_markup(back_cb="back", uid=None):
    """أزرار شاشة (رابطك الخاص جاهز): مشاركة الرابط + نسخ الرابط + رجوع."""
    markup = types.InlineKeyboardMarkup()
    # زر مشاركة الرابط: يفتح قائمة المحادثات، يختار المستخدم محادثة وتطلع له بطاقة الصراحة تلقائياً
    # (الرابط بالبطاقة يحمل رقم صاحب الزر، فكل الرسائل توصل له هو). اذا الانلاين مطفي نستعمل نافذة المشاركة.
    if inline_enabled():
        markup.row(create_btn("مشاركة الرابط", switch_inline_query=" ", emoji_id=E['link'], color='primary'))
    else:
        markup.row(create_btn("مشاركة الرابط", url=share_url(uid), emoji_id=E['link'], color='primary'))
    if uid:
        # زر نسخ الرابط: بس يضغط عليه ينسخ رابطه للحافظة مباشرة
        markup.row(create_btn("نسخ الرابط", copy_text=f"https://t.me/{BOT_USERNAME}?start={uid}",
                              emoji_id=E['link'], color='success'))
    if back_cb:
        markup.row(create_btn("رجوع", callback=back_cb, emoji_id=E['arrow'], color='danger'))
    return markup


# ═══════════════════════════════════════════════════════════════
# 🔐 جلسات الصراحة (تنتهي تلقائياً حتى ما تروح رسالة لرابط غلط)
# ═══════════════════════════════════════════════════════════════
def get_session(uid):
    s = ACTIVE_TARGETS.get(uid)
    return s[0] if s else None


def touch_session(uid):
    s = ACTIVE_TARGETS.get(uid)
    if s:
        ACTIVE_TARGETS[uid] = (s[0], time.time())


def set_session(uid, target_id):
    with LOCK:
        ACTIVE_TARGETS[uid] = (target_id, time.time())
        DIRTY['data'] = True


def clear_session(uid):
    with LOCK:
        if ACTIVE_TARGETS.pop(uid, None) is not None:
            DIRTY['data'] = True


def begin_session(chat_id, uid, target_id):
    if uid == target_id:
        safe_send(chat_id, f"{tg_emoji('❌', 'cross')} لا يمكنك إرسال رسالة لنفسك!\n\n" + footer())
        return
    if is_global_banned(target_id):
        safe_send(chat_id, f"{tg_emoji('⚠️', 'warning')} هذا الرابط غير متاح حالياً.")
        return
    if is_banned(target_id, uid):
        safe_send(chat_id, f"{tg_emoji('⚠️', 'warning')} أنت محظور من هذا الرابط.")
        return
    set_session(uid, target_id)
    markup = types.InlineKeyboardMarkup().row(
        create_btn("الغاء ارسال الرسائل", callback="cancel_send", emoji_id=E['cross'], color='danger'))
    safe_send(chat_id, "أهلاً بك ..\n\n▪️ سوف يتم إرسال الرسالة بسرية تامة.\n▪️ اكتب ماتريد.\n\n"
                       f"{tg_emoji('💡', 'bulb')} عند الانتهاء اضغط (الغاء) أو أرسل /exit\n▪️ تبقى داخل الرابط حتى تفتح رابط ثاني.\n\n" + footer(), reply_markup=markup)


# ═══════════════════════════════════════════════════════════════
# 🚀 الأوامر
# ═══════════════════════════════════════════════════════════════
@bot.message_handler(commands=['start'])
def send_welcome(message):
    try:
        uid = message.from_user.id
        _p = (message.text or '').split(maxsplit=1)
        register_user(message.from_user, via=(_p[1].strip() if len(_p) > 1 else None))
        if blocked(uid, message.chat.id):
            return

        # الجلسة تبقى لين يفتح رابط جديد (begin_session يبدلها) أو /exit أو (الغاء)
        PENDING_START.pop(uid, None)
        PENDING_CUSTOM.pop(uid, None)

        if S['maintenance'] and uid != DEV_ID:
            safe_send(message.chat.id, f"{tg_emoji('⚠️', 'warning')} جاري تصليح وتحديث البوت يرجى الانتظار.")
            return

        parts = message.text.split(maxsplit=1)
        param = parts[1].strip() if len(parts) > 1 else None

        if param and param.isdigit():
            target_id = int(param)
            begin_session(message.chat.id, uid, target_id)  # بدون اشتراك اجباري لمن يفتح رابط صراحة
            return

        if not is_subscribed(uid):
            send_subscription_message(message.chat.id)
            return
        welcome_menu(message.chat.id, uid)
        if get_session(uid) is not None:
            safe_send(message.chat.id, f"{tg_emoji('💡', 'bulb')} ما زلت داخل رابط صراحة، رسائلك تنرسل له. للخروج: /exit")
    except Exception as e:
        print(f"start error: {e}")


@bot.message_handler(commands=['help'])
def send_help(message):
    register_user(message.from_user)
    if gate(message.from_user.id, message.chat.id):
        safe_send(message.chat.id, commands_text())


@bot.message_handler(commands=['privacy'])
def send_privacy(message):
    register_user(message.from_user)
    if gate(message.from_user.id, message.chat.id):
        safe_send(message.chat.id, privacy_text())


@bot.message_handler(commands=['termsofuse'])
def send_terms(message):
    register_user(message.from_user)
    if gate(message.from_user.id, message.chat.id):
        safe_send(message.chat.id, terms_text())


@bot.message_handler(commands=['link'])
def send_link_command(message):
    register_user(message.from_user)
    if not gate(message.from_user.id, message.chat.id):
        return
    user_link = f"https://t.me/{BOT_USERNAME}?start={message.from_user.id}"
    safe_send(message.chat.id, link_text(message.from_user.id), reply_markup=link_markup(back_cb=None, uid=message.from_user.id))


@bot.message_handler(commands=['exit'])
def exit_session_command(message):
    register_user(message.from_user)
    clear_session(message.from_user.id)
    PENDING_START.pop(message.from_user.id, None)
    safe_send(message.chat.id, f"{tg_emoji('✅', 'check')} تم الخروج من جلسة الصراحة.")


@bot.message_handler(commands=['ban'])
def ban_user_command(message):
    register_user(message.from_user)
    if not message.reply_to_message:
        return safe_send(message.chat.id, f"{tg_emoji('⚠️', 'warning')} يجب الرد على رسالة الشخص الذي تريد حظره.")
    owner_id = message.from_user.id
    sender_id = get_mapping(owner_id, message.reply_to_message.message_id)
    if sender_id is None:
        return safe_send(message.chat.id, f"{tg_emoji('⚠️', 'warning')} لا يمكنني التعرف على هذا المستخدم.")
    ban_add(owner_id, sender_id)
    safe_send(message.chat.id, f"{tg_emoji('✅', 'check')} تم حظر هذا المستخدم من رابطك.")
    safe_send(sender_id, f"{tg_emoji('⚠️', 'warning')} تم حظرك من هذا الرابط.")


@bot.message_handler(commands=['unban'])
def unban_user_command(message):
    register_user(message.from_user)
    if not message.reply_to_message:
        return safe_send(message.chat.id, f"{tg_emoji('⚠️', 'warning')} يجب الرد على رسالة الشخص الذي تريد رفع الحظر عنه.")
    owner_id = message.from_user.id
    sender_id = get_mapping(owner_id, message.reply_to_message.message_id)
    if sender_id is None:
        return safe_send(message.chat.id, f"{tg_emoji('⚠️', 'warning')} لا يمكنني التعرف على هذا المستخدم.")
    if ban_remove(owner_id, sender_id):
        safe_send(message.chat.id, f"{tg_emoji('✅', 'check')} تم رفع الحظر عن هذا المستخدم.")
        safe_send(sender_id, f"{tg_emoji('✅', 'check')} تم رفع الحظر عنك من هذا الرابط.")
    else:
        safe_send(message.chat.id, f"{tg_emoji('⚠️', 'warning')} هذا المستخدم غير محظور أصلاً.")


@bot.message_handler(commands=['unbanall'])
def unban_all_command(message):
    register_user(message.from_user)
    with LOCK:
        BANS.pop(message.from_user.id, None)
        DIRTY['data'] = True
    safe_send(message.chat.id, f"{tg_emoji('✅', 'check')} تم رفع الحظر عن جميع المحظورين من رابطك.")


REPORTED = set()  # (chat_id, msg_id) بلاغات مرسلة - لمنع التكرار


@bot.message_handler(commands=['report'])
def report_command(message):
    """ابلاغ: بالرد على رسالة وصلتك عن طريق البوت -> يوصل البلاغ للمطور مع أزرار تصرف."""
    try:
        if message.chat.type != 'private':
            return
        chat_id = message.chat.id
        reporter = message.from_user
        register_user(reporter)
        if blocked(reporter.id, chat_id):
            return
        rm = message.reply_to_message
        if not rm:
            return safe_send(chat_id, f"{tg_emoji('⚠️', 'warning')} للابلاغ: اعمل <b>رد (Reply)</b> على الرسالة المخالفة "
                                      "اللي وصلتك عن طريق البوت، ثم اكتب /report")
        sender_id = get_mapping(chat_id, rm.message_id)
        if sender_id is None:
            return safe_send(chat_id, f"{tg_emoji('⚠️', 'warning')} لا يمكنني التعرف على هذه الرسالة، "
                                      "الابلاغ يكون فقط بالرد على رسالة صراحة وصلتك عن طريق البوت.")
        key = (chat_id, rm.message_id)
        if key in REPORTED:
            return safe_send(chat_id, f"{tg_emoji('✅', 'check')} سبق وأبلغت عن هذه الرسالة، المطور راح يراجعها.")

        now = datetime.datetime.now().strftime("%Y/%m/%d - %I:%M:%S %p")
        try:
            bot.copy_message(DEV_ID, chat_id, rm.message_id)  # نسخة من الرسالة المُبلَّغ عنها
        except Exception as e:
            print(f"report copy error: {e}")
        markup = types.InlineKeyboardMarkup()
        if sender_id != DEV_ID:
            markup.row(create_btn("حظر نهائي من البوت", callback=f"admin_rpban_{sender_id}",
                                  emoji_id=E['cross'], color='danger'))
            markup.row(create_btn("تحذير", callback=f"admin_rpwarn_{sender_id}", emoji_id=E['warning'], color='primary'),
                       create_btn("تجاهل", callback="admin_rpign", emoji_id=E['check'], color='success'))
        else:
            markup.row(create_btn("تجاهل", callback="admin_rpign", emoji_id=E['check'], color='success'))
        sent = safe_send(DEV_ID,
                         f"{tg_emoji('⚠️', 'warning')} <b>بلاغ جديد</b>\n"
                         f"{tg_emoji('🕒', 'bell')} {now}\n⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯\n\n"
                         f"👤 المُبلِّغ: {user_label(reporter.id)}\n"
                         f"🎯 صاحب الرسالة: {user_label(sender_id)}\n\n"
                         "⬆️ الرسالة المُبلَّغ عنها أعلاه، اختر التصرف:", reply_markup=markup)
        if sent:
            REPORTED.add(key)
            safe_send(chat_id, f"{tg_emoji('✅', 'check')} تم ارسال البلاغ للمطور، شكراً لك.")
        else:
            safe_send(chat_id, f"{tg_emoji('❌', 'cross')} تعذر ارسال البلاغ حالياً، حاول لاحقاً.")
    except Exception as e:
        print(f"report error: {e}")


# ═══════════════════════════════════════════════════════════════
# 👑 ادارة القنوات (مشتركة بين الأمر والزر)
# ═══════════════════════════════════════════════════════════════
def extract_forwarded_chat(msg):
    origin = getattr(msg, 'forward_origin', None)
    if origin is not None:
        ch = getattr(origin, 'chat', None)
        if ch:
            return ch.id
    fc = getattr(msg, 'forward_from_chat', None)
    if fc:
        return fc.id
    return None


def add_channel_core(identifier):
    if isinstance(identifier, str):
        identifier = identifier.strip()
        identifier = identifier.replace("https://t.me/", "@").replace("http://t.me/", "@").replace("t.me/", "@")
        if identifier.lstrip('-').isdigit():
            identifier = int(identifier)
        elif not identifier.startswith('@'):
            identifier = '@' + identifier
    chat = bot.get_chat(identifier)
    with LOCK:
        if any(c['chat_id'] == chat.id for c in CHANNELS):
            return False, "⚠️ هذي القناة مضافة من قبل."

    link = f"https://t.me/{chat.username}" if chat.username else None
    if not link:
        try:
            link = bot.create_chat_invite_link(chat.id, name="Sub").invite_link
        except Exception:
            return False, "❌ القناة خاصة ولازم البوت يكون مشرف حتى ينشئ رابط دعوة."

    warn = ""
    try:
        me = bot.get_me()
        m = bot.get_chat_member(chat.id, me.id)
        if m.status not in ('administrator', 'creator'):
            warn = "\n\n⚠️ البوت مو مشرف بالقناة، لازم ترفعه مشرف حتى يكدر يتحقق من المشتركين."
    except Exception:
        warn = "\n\n⚠️ تعذر التأكد من صلاحيات البوت، تأكد أنه مشرف بالقناة."

    with LOCK:
        CHANNELS.append({'chat_id': chat.id, 'link': link, 'title': chat.title or str(chat.id)})
        DIRTY['data'] = True
    SUB_CACHE.clear()
    return True, f"✅ تمت اضافة: {html.escape(chat.title or str(chat.id))}\n🔗 {link}{warn}"


@bot.message_handler(commands=['admin'])
def admin_panel(message):
    if message.from_user.id == DEV_ID:
        safe_send(message.chat.id, "👑 لوحة تحكم المطور:", reply_markup=get_admin_markup())


@bot.message_handler(commands=['addchannel'])
def add_channel_command(message):
    if message.from_user.id != DEV_ID:
        return
    try:
        ident = None
        if message.reply_to_message:
            ident = extract_forwarded_chat(message.reply_to_message)
        parts = message.text.split(maxsplit=1)
        if ident is None and len(parts) > 1:
            ident = parts[1].strip()
        if ident is None:
            return safe_send(message.chat.id, "⚠️ أرسل: <code>/addchannel @username</code>")
        ok, txt = add_channel_core(ident)
        safe_send(message.chat.id, txt)
    except Exception as e:
        safe_send(message.chat.id, f"❌ خطأ: {html.escape(str(e))}")


@bot.message_handler(commands=['removechannel'])
def remove_channel_command(message):
    if message.from_user.id != DEV_ID:
        return
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2:
        return safe_send(message.chat.id, "⚠️ أرسل: <code>/removechannel @username</code> أو استخدم لوحة التحكم.")
    try:
        ident = parts[1].strip().replace("https://t.me/", "@")
        chat = bot.get_chat(ident)
        with LOCK:
            CHANNELS[:] = [c for c in CHANNELS if c['chat_id'] != chat.id]
            DIRTY['data'] = True
        SUB_CACHE.clear()
        safe_send(message.chat.id, "✅ تم حذف القناة.")
    except Exception as e:
        safe_send(message.chat.id, f"❌ خطأ: {html.escape(str(e))}")


# ═══════════════════════════════════════════════════════════════
# ⚡ الأزرار
# ═══════════════════════════════════════════════════════════════
def edit(call, text, markup=None):
    try:
        bot.edit_message_text(chat_id=call.message.chat.id, message_id=call.message.message_id,
                              text=decorate(text), reply_markup=markup, disable_web_page_preview=True)
    except ApiTelegramException as e:
        if "not modified" not in str(e).lower():
            print(f"Edit error: {e}")
            if markup is not None and 'BUTTON' in str(e).upper():
                try:
                    bot.edit_message_text(chat_id=call.message.chat.id, message_id=call.message.message_id,
                                          text=decorate(text), reply_markup=strip_switch_inline(markup),
                                          disable_web_page_preview=True)
                except Exception as e2:
                    print(f"Edit retry error: {e2}")


def emoji_menu_text():
    if EMOJI_PACK.get('ids'):
        cur = f"الحزمة الحالية: <code>{html.escape(str(EMOJI_PACK.get('name', 'مخصصة')))}</code> ({len(EMOJI_PACK['ids'])} ايموجي)"
    else:
        cur = "الحزمة الحالية: الافتراضية"
    return (f"✨ <b>ايموجيات البوت</b>\n\n{cur}\n\n"
            "اضغط (اضافة رابط) وأرسل رابط حزمة ايموجي مميز مثل:\n"
            "<code>https://t.me/addemoji/اسم_الحزمة</code>\n"
            "أو أرسل رسالة فيها ايموجيات مميزة مباشرة.\n\n"
            "راح تتوزع على نصوص وأزرار البوت بالترتيب وتستبدل القديمة.")


# ═══════════════════════════════════════════════════════════════
# 🎮 قسم الألعاب
# ═══════════════════════════════════════════════════════════════
RPS_NAMES = {'rock': '✊ حجرة', 'paper': '✋ ورقة', 'scissors': '✌️ مقص'}
RPS_BEATS = {'rock': 'scissors', 'scissors': 'paper', 'paper': 'rock'}

# ───────────────────────────────────────────────────────────────
# ألعاب أونلاين: تنرسل للقناة/الكروب عبر الانلاين (@البوت) واللعب يصير هناك
# كل لعبة = رسالة لها gid خاص، وحالتها تنحفظ بالذاكرة (مؤقتة)
# ───────────────────────────────────────────────────────────────
GAMES = {}
GAMES_LOCK = threading.Lock()
GAMES_REQUIRE_SUB = True   # اجبار الاشتراك على من يضغط ازرار الالعاب (غيرها False اذا ما تريد)
GAME_TYPES = {}
GAME_GROUPS = {}


def _reg(code, group, title, desc, new, view, act):
    GAME_TYPES[code] = {'title': title, 'desc': desc, 'new': new, 'view': view, 'act': act}
    GAME_GROUPS.setdefault(group, []).append(code)


def new_gid():
    return os.urandom(4).hex()


def _pl(call):
    u = call.from_user
    return (u.id, (u.first_name or 'لاعب')[:25])


def _m(p):
    return f'<a href="tg://user?id={p[0]}">{html.escape(p[1])}</a>'


def _bar(p, n=10):
    f = max(0, min(n, round(p * n / 100)))
    return '▓' * f + '░' * (n - f)


def _head(title, ekey='fire', emo='🔥'):
    return f"{tg_emoji(emo, ekey)} <b>{title}</b>"


def gbtn(text, gtype, gid, action, ekey=None, color=None):
    # الايموجي المميز بالزر ما يظهر برسائل الانلاين، فنخلي الايموجي العادي بالنص
    return create_btn(text, callback=f"g:{gtype}:{gid}:{action}", color=color)


def _gcb(g, action, text, ekey=None, color=None):
    return gbtn(text, g['code'], g['gid'], action, ekey, color)


def get_game(code, gid):
    with GAMES_LOCK:
        g = GAMES.get(gid)
        if g is None or g.get('code') != code:
            if len(GAMES) > 3000:
                for k in sorted(GAMES, key=lambda x: GAMES[x]['ts'])[:500]:
                    GAMES.pop(k, None)
            g = GAME_TYPES[code]['new'](gid)
            g['code'] = code
            g['gid'] = gid
            g['lock'] = threading.Lock()
            GAMES[gid] = g
        g['ts'] = time.time()
        return g


SEP = "━━━━━━━━━━━━"


def _card(emo, ekey, title, how, status, todo=None):
    t = f"{_head(title, ekey, emo)}\n{SEP}\n"
    if how:
        t += f"📖 <b>طريقة اللعب:</b>\n{how}\n{SEP}\n"
    t += status
    if todo:
        t += f"\n{SEP}\n👉 <b>{todo}</b>"
    return t + _tail()


def _result(p1, p2, win):
    """اعلان النتيجة: اسم الفائز واضح + الخاسر، او تعادل."""
    if win is None:
        return "🤝 <b>تعادل! ما في فائز</b>"
    lose = p2 if win == p1 else p1
    return f"🎉🏆 <b>الفائز: {_m(win)}</b> 🏆🎉\n💔 الخاسر: {_m(lose)}"


def _score(t, g):
    if g.get('wins'):
        t = t.replace("\n" + SEP + "\n👉", "\n\n📊 النتيجة: " + " | ".join(
            f"{html.escape(n)}: <b>{w}</b>" for n, w in g['wins'].values()) + "\n" + SEP + "\n👉", 1)
    return t


def _tail():
    return "\n\n" + channel_line()


# ═════════ حجرة ورقة مقص (تحدي لاعبين، الاختيار مخفي) ═════════
def rps_new(gid):
    return {'p1': None, 'c1': None, 'p2': None, 'c2': None, 'done': False, 'win': None,
            'wins': {}, 'round': 1}


def rps_view(g):
    how = ("1) لاعب يختار (حجرة / ورقة / مقص) واختياره يبقى سر 🔒\n"
           "2) لاعب ثاني يختار\n"
           "3) البوت يكشف الاختيارين ويعلن الفائز 🏆\n"
           "الحجرة تكسر المقص • المقص يقص الورقة • الورقة تغطي الحجرة")
    if g['p1'] is None:
        t = _card('✊', 'trophy', f"حجرة ورقة مقص (الجولة {g['round']})", how,
                  "⚪ ما بدأ أحد باللعب", "اختار حركتك من الأزرار تحت")
    elif not g['done']:
        t = _card('✊', 'trophy', f"حجرة ورقة مقص (الجولة {g['round']})", None,
                  f"🔒 {_m(g['p1'])} اختار حركته (سر)\n⏳ بانتظار خصم...", "لاعب ثاني: اختار حركتك الحين")
    else:
        res = _result(g['p1'], g['p2'], g['win'])
        t = _card('✊', 'trophy', f"حجرة ورقة مقص (الجولة {g['round']})", None,
                  f"{_m(g['p1'])}: {RPS_NAMES[g['c1']]}\n{_m(g['p2'])}: {RPS_NAMES[g['c2']]}\n\n{res}",
                  "اضغط (جولة جديدة) تلعبون مرة ثانية")
    t = _score(t, g)
    mk = types.InlineKeyboardMarkup()
    if g['done']:
        mk.row(_gcb(g, 'again', "🔄 جولة جديدة", None, 'success'))
    else:
        mk.row(_gcb(g, 'rock', RPS_NAMES['rock'], None, 'danger'),
               _gcb(g, 'paper', RPS_NAMES['paper'], None, 'primary'),
               _gcb(g, 'scissors', RPS_NAMES['scissors'], None, 'success'))
    return t, mk


def rps_act(g, call, action):
    me = _pl(call)
    if action == 'again':
        if not g['done']:
            return "الجولة ما خلصت بعد!", False
        g.update(p1=None, c1=None, p2=None, c2=None, done=False, win=None)
        g['round'] += 1
        return None, True
    if action not in RPS_NAMES:
        return None, False
    if g['done']:
        return "الجولة انتهت، اضغط (جولة جديدة)", False
    if g['p1'] is None:
        g['p1'], g['c1'] = me, action
        return f"اخترت {RPS_NAMES[action]} 🔒 (اختيارك مخفي)", True
    if g['p1'][0] == me[0]:
        return "انت اخترت من قبل، انتظر خصم! ⏳", False
    g['p2'], g['c2'] = me, action
    g['done'] = True
    c1, c2 = g['c1'], g['c2']
    if c1 == c2:
        g['win'] = None
    else:
        g['win'] = g['p1'] if RPS_BEATS[c1] == c2 else g['p2']
        rec = g['wins'].setdefault(g['win'][0], [g['win'][1], 0])
        rec[1] += 1
    return None, True


# ═════════ إكس أو XO ═════════
XO_LINES = [(0, 1, 2), (3, 4, 5), (6, 7, 8), (0, 3, 6), (1, 4, 7), (2, 5, 8), (0, 4, 8), (2, 4, 6)]


def xo_new(gid):
    return {'b': [None] * 9, 'px': None, 'po': None, 'turn': 'X', 'done': False, 'win': None, 'line': None}


def xo_view(g):
    how = ("لاعبين اثنين يلعبون بالدور:\n"
           "• أول لاعب يضغط خانة يصير ❌\n"
           "• أول لاعب ثاني يضغط خانة يصير ⭕\n"
           "• اللي يكمل 3 بخط واحد يفوز 🏆")
    px = _m(g['px']) if g['px'] else "—"
    po = _m(g['po']) if g['po'] else "—"
    status = f"❌ {px}\n⭕ {po}\n"
    if g['done']:
        wp = (g['px'] if g['win'] == 'X' else g['po']) if g['win'] else None
        status += "\n" + _result(g['px'], g['po'], wp)
        todo = "اضغط (لعبة جديدة) تلعبون مرة ثانية"
    else:
        cur = g['px'] if g['turn'] == 'X' else g['po']
        sym = '❌' if g['turn'] == 'X' else '⭕'
        status += f"\nالدور الآن: {sym} " + (_m(cur) if cur else "")
        todo = "اضغط على خانة فارغة" if cur else "اي لاعب جديد يضغط على خانة فارغة"
    show_how = how if not g['px'] else None
    t = _card('❌', 'fire', "إكس أو XO", show_how, status, None if g['done'] else todo)
    if g['done']:
        t += ""
    mk = types.InlineKeyboardMarkup()
    for r in range(3):
        row = []
        for c in range(3):
            i = r * 3 + c
            v = g['b'][i]
            text = '❌' if v == 'X' else '⭕' if v == 'O' else '⬜'
            if g['line'] and i in g['line']:
                color = 'success'
            else:
                color = 'danger' if v == 'X' else 'primary' if v == 'O' else None
            row.append(_gcb(g, str(i), text, None, color))
        mk.row(*row)
    if g['done']:
        mk.row(_gcb(g, 'new', "🔄 لعبة جديدة", None, 'success'))
    return t, mk


def xo_act(g, call, action):
    me = _pl(call)
    if action == 'new':
        if not g['done']:
            return "اللعبة ما خلصت بعد!", False
        g.update(xo_new(g['gid']))
        return None, True
    if not action.isdigit() or not 0 <= int(action) <= 8:
        return None, False
    if g['done']:
        return "اللعبة انتهت، اضغط (لعبة جديدة)", False
    i = int(action)
    if g['b'][i]:
        return "الخانة محجوزة! 🚫", False
    turn = g['turn']
    key = 'px' if turn == 'X' else 'po'
    other = g['po' if turn == 'X' else 'px']
    if g[key] is None:
        if other and other[0] == me[0]:
            return "انتظر لاعب ثاني يلعب! ⏳", False
        g[key] = me
    elif g[key][0] != me[0]:
        return "مو دورك! ⏳", False
    g['b'][i] = turn
    for ln in XO_LINES:
        if g['b'][ln[0]] and g['b'][ln[0]] == g['b'][ln[1]] == g['b'][ln[2]]:
            g['done'], g['win'], g['line'] = True, turn, ln
            return None, True
    if all(g['b']):
        g['done'] = True
        return None, True
    g['turn'] = 'O' if turn == 'X' else 'X'
    return None, True


# ═════════ تسجيل الألعاب (الترتيب = ترتيب ظهورها بالانلاين) ═════════
_reg('rps', 'rps', "✊ حجرة ورقة مقص", "تحدي لاعبين - اختيارك مخفي", rps_new, rps_view, rps_act)
_reg('xo', 'xo', "❌⭕ إكس أو XO", "العب XO ضد شخص ثاني", xo_new, xo_view, xo_act)



def game_result(code):
    spec = GAME_TYPES[code]
    gid = new_gid()
    g = spec['new'](gid)
    g['code'], g['gid'] = code, gid
    text, markup = spec['view'](g)
    return types.InlineQueryResultArticle(
        id=f"{code}_{gid}", title=spec['title'], description=spec['desc'],
        input_message_content=types.InputTextMessageContent(
            message_text=decorate(text), parse_mode='HTML', disable_web_page_preview=True),
        reply_markup=markup)


def edit_inline(call, text, markup):
    try:
        if getattr(call, 'inline_message_id', None):
            bot.edit_message_text(text=decorate(text), inline_message_id=call.inline_message_id,
                                  reply_markup=markup, disable_web_page_preview=True)
        else:
            bot.edit_message_text(text=decorate(text), chat_id=call.message.chat.id,
                                  message_id=call.message.message_id, reply_markup=markup,
                                  disable_web_page_preview=True)
    except ApiTelegramException as e:
        err = str(e).lower()
        if getattr(e, 'error_code', 0) == 429 or 'too many requests' in err:
            try:
                wait = int(e.result_json.get('parameters', {}).get('retry_after', 2))
            except Exception:
                wait = 2
            if wait <= 5:
                time.sleep(wait + 0.5)
                return edit_inline(call, text, markup)
        elif "not modified" not in err:
            print(f"game edit error: {e}")


def game_callback(call):
    uid = call.from_user.id

    def ans(text=None, alert=False):
        try:
            bot.answer_callback_query(call.id, text=text, show_alert=alert)
        except Exception:
            pass

    try:
        parts = call.data.split(':', 3)
        if len(parts) != 4 or parts[1] not in GAME_TYPES:
            return ans("اللعبة غير متوفرة", True)
        _, code, gid, action = parts
        register_user(call.from_user)
        if is_global_banned(uid):
            return ans("🚫 أنت محظور من استخدام البوت.", True)
        if S['maintenance'] and uid != DEV_ID:
            return ans("🛠️ البوت تحت التحديث حالياً.", True)
        if GAMES_REQUIRE_SUB and not is_subscribed(uid):
            return ans("⚠️ لازم تشترك بقنوات البوت أولاً، افتح البوت وأرسل /start", True)
        g = get_game(code, gid)
        with g['lock']:
            toast, changed = GAME_TYPES[code]['act'](g, call, action)
            ans(toast)
            if changed:
                text, markup = GAME_TYPES[code]['view'](g)
                edit_inline(call, text, markup)
    except Exception as e:
        print(f"game callback error: {e}")
        ans()


# ───── قائمة الألعاب داخل البوت: كل زر يفتح اختيار القناة/الكروب ويرسل اللعبة هناك
GAME_MENU = [
    ("حجرة ورقة مقص", 'rps', 'trophy', 'success'),
    ("إكس أو XO", 'xo', 'fire', 'danger'),
]


# ───── كل الأزرار اللي يكدر المطور يغير اسمها (بالاسم الأصلي بالكود)
BTN_REGISTRY = (["تبرع - Donate", "المطور", "شروط الاستخدام", "سياسة الخصوصية", "اوامر البوت", "عن بوت صارحني",
                 "انشاء رابط خاص", "قسم الألعاب", "لوحة التحكم", "رجوع",
                 "رسالة جاهزة للمشاركة", "اصنع رسالتك", "الجاهزة", "مشاركة الرابط", "نسخ الرابط", "أرسل لي صراحتك", "أرسل لي هنا",
                 "تحقق من الاشتراك", "الغاء ارسال الرسائل", "يمكنك الرد", "يمكنك الرد مجدداً"]
                + [g[0] for g in GAME_MENU]
                + ["🔄 جولة جديدة", "🔄 لعبة جديدة"])
LBL_PER_PAGE = 8


def labels_page(page):
    total = len(BTN_REGISTRY)
    pages = max(1, (total + LBL_PER_PAGE - 1) // LBL_PER_PAGE)
    page = max(0, min(page, pages - 1))
    markup = types.InlineKeyboardMarkup()
    for i in range(page * LBL_PER_PAGE, min(total, (page + 1) * LBL_PER_PAGE)):
        orig = BTN_REGISTRY[i]
        mark = "✏️ " if orig in LABELS else ""
        markup.row(create_btn(mark + LABELS.get(orig, orig), callback=f"admin_lbl_{i}"))
    nav = []
    if page > 0:
        nav.append(create_btn("◀️ السابق", callback=f"admin_lblpg_{page - 1}"))
    if page < pages - 1:
        nav.append(create_btn("التالي ▶️", callback=f"admin_lblpg_{page + 1}"))
    if nav:
        markup.row(*nav)
    markup.row(create_btn("ارجاع كل الأسماء الأصلية", callback="admin_lblresetall", emoji_id=E['cross'], color='danger'))
    markup.row(create_btn("لوحة التحكم", callback="admin_panel", emoji_id=E['crown'], color='primary'))
    text = (f"✏️ <b>تسمية الأزرار</b> (صفحة {page + 1}/{pages})\n\n"
            "اضغط على الزر اللي تريد تغير اسمه.\n✏️ = اسمه معدّل\n\n"
            "الأسماء تنحفظ بالنسخة الاحتياطية.")
    return text, markup


@editable('games', 'قسم الألعاب')
def games_text():
    return (f"{tg_emoji('🔥', 'fire')} <b>قسم الألعاب</b>\n\n"
            "ألعاب أونلاين تلعبها مع أصدقائك بالقناة أو الكروب 👥\n\n"
            "◾️ اختار اللعبة من الأزرار تحت\n"
            "◾️ اختار القناة أو الكروب اللي تريد ترسلها له\n"
            "◾️ الكل يضغط على الأزرار هناك وتلعبون سوا!\n\n" + footer())


def games_markup():
    markup = types.InlineKeyboardMarkup()
    row = []
    for label, key, ekey, color in GAME_MENU:
        row.append(create_btn(label, switch_inline_query=key, emoji_id=E[ekey], color=color))
        if len(row) == 2:
            markup.row(*row)
            row = []
    if row:
        markup.row(*row)
    markup.row(create_btn("رجوع", callback="back", emoji_id=E['arrow'], color='danger'))
    return markup


@bot.callback_query_handler(func=lambda call: True)
def callback_query(call):
    data = call.data
    uid = call.from_user.id
    if data.startswith('g:'):
        return game_callback(call)
    chat_id = call.message.chat.id

    if data != 'check_sub':
        try:
            bot.answer_callback_query(call.id)
        except Exception:
            pass

    try:
        register_user(call.from_user)
        if blocked(uid, chat_id):
            return

        if S['maintenance'] and uid != DEV_ID:
            safe_send(chat_id, "🛠️ البوت تحت التحديث حالياً، يرجى الانتظار.")
            return

        # ───── التحقق من الاشتراك
        if data == "check_sub":
            if is_subscribed(uid, force=True):
                try:
                    bot.answer_callback_query(call.id)
                except Exception:
                    pass
                try:
                    bot.delete_message(chat_id, call.message.message_id)
                except Exception:
                    pass
                pend = PENDING_START.pop(uid, None)
                if pend:
                    begin_session(chat_id, uid, pend)
                else:
                    welcome_menu(chat_id, uid)
            else:
                try:
                    bot.answer_callback_query(call.id, "❌ لم تشترك بعد! اشترك ثم اضغط تحقق.", show_alert=True)
                except Exception:
                    pass
            return

        # ───── أزرار ما تحتاج اشتراك
        if data == "cancel_send":
            clear_session(uid)
            PENDING_START.pop(uid, None)
            edit(call, f"{tg_emoji('✅', 'check')} تم الغاء ارسال الرسالة.\n\n" + footer())
            return
        if data == "reply_info":
            safe_send(chat_id, "الرجاء الضغط مطولا على الرسالة واختيار رد (Reply).")
            return

        # ───── أزرار الأدمن
        if data.startswith('admin_'):
            if uid != DEV_ID:
                return
            handle_admin_callback(call, data)
            return

        # ───── باقي الأزرار تحتاج اشتراك
        if not is_subscribed(uid):
            send_subscription_message(chat_id)
            return

        if data == "privacy":
            edit(call, privacy_text(), get_back_markup())
        elif data == "terms":
            edit(call, terms_text(), get_back_markup())
        elif data == "commands":
            edit(call, commands_text(), get_back_markup())
        elif data == "about":
            edit(call, about_text(), get_back_markup())
        elif data == "generate_link":
            PENDING_CUSTOM.pop(uid, None)
            edit(call, link_text(uid), link_markup(uid=uid))
        elif data == "share_card":
            PENDING_CUSTOM.pop(uid, None)
            edit(call, link_text(uid), link_markup(uid=uid))
        elif data == "games":
            edit(call, games_text(), games_markup())
        elif data == "back":
            edit(call, welcome_text(name=display_name(uid)), get_main_markup(uid))
    except Exception as e:
        print(f"Callback main error: {e}")


def handle_admin_callback(call, data):
    global SUB_CACHE
    chat_id = call.message.chat.id
    PENDING_ADMIN.pop(DEV_ID, None)

    if data in ("admin_panel", "admin_back", "admin_cancel"):
        edit(call, "👑 لوحة تحكم المطور:", get_admin_markup())

    elif data == "admin_toggle_maintenance":
        with LOCK:
            S['maintenance'] = not S['maintenance']
            DIRTY['data'] = True
        status = "تعطيل (الصيانة)" if S['maintenance'] else "تشغيل"
        safe_send(chat_id, f"✅ تم {status} البوت بنجاح!")
        edit(call, "👑 لوحة تحكم المطور:", get_admin_markup())

    elif data.startswith("admin_rpban_"):
        sid = int(data.rsplit('_', 1)[1])
        ban_user_global(sid)
        edit(call, f"{tg_emoji('✅', 'check')} تم حظر {user_label(sid)} نهائياً بسبب البلاغ.")

    elif data.startswith("admin_rpwarn_"):
        sid = int(data.rsplit('_', 1)[1])
        safe_send(sid, f"{tg_emoji('⚠️', 'warning')} <b>تحذير:</b> وصل بلاغ عن محتوى مخالف لشروط الاستخدام "
                       "من رسائلك، التكرار سيعرضك للحظر النهائي.")
        edit(call, f"{tg_emoji('⚠️', 'warning')} تم ارسال تحذير الى {user_label(sid)}.")

    elif data == "admin_rpign":
        edit(call, f"{tg_emoji('✅', 'check')} تم تجاهل البلاغ.")

    elif data == "admin_broadcast":
        PENDING_ADMIN[DEV_ID] = 'broadcast'
        markup = types.InlineKeyboardMarkup().row(
            create_btn("إلغاء الإذاعة", callback="admin_cancel", emoji_id=E['cross'], color='danger'))
        edit(call, f"📢 أرسل الآن الرسالة التي تريد إذاعتها (نص/صورة/فيديو...) وراح تنرسل لـ {len(USERS)} عضو.", markup)

    elif data == "admin_settings":
        status = "مفعل" if S['mandatory_sub'] else "معطل"
        markup = types.InlineKeyboardMarkup()
        markup.row(create_btn("الاشتراك الاجباري: " + status, callback="admin_toggle_sub",
                              emoji_id=E['warning'], color='primary' if S['mandatory_sub'] else 'danger'))
        markup.row(create_btn("رجوع", callback="admin_back", emoji_id=E['arrow'], color='danger'))
        edit(call, "⚙️ الاعدادات:", markup)

    elif data == "admin_toggle_sub":
        with LOCK:
            S['mandatory_sub'] = not S['mandatory_sub']
            DIRTY['data'] = True
        SUB_CACHE.clear()
        status = "مفعل" if S['mandatory_sub'] else "معطل"
        markup = types.InlineKeyboardMarkup()
        markup.row(create_btn("الاشتراك الاجباري: " + status, callback="admin_toggle_sub",
                              emoji_id=E['warning'], color='primary' if S['mandatory_sub'] else 'danger'))
        markup.row(create_btn("رجوع", callback="admin_back", emoji_id=E['arrow'], color='danger'))
        edit(call, f"⚙️ الاعدادات:\n\n✅ الاشتراك الاجباري الآن: {status}", markup)

    elif data == "admin_channels":
        lines = [f"• {html.escape(c['title'])}" for c in CHANNELS] or ["لا توجد قنوات مضافة"]
        markup = types.InlineKeyboardMarkup()
        markup.row(create_btn("اضافة قناة", callback="admin_add_channel", emoji_id=E['sparkles'], color='success'))
        markup.row(create_btn("حذف قناة", callback="admin_remove_channel", emoji_id=E['cross'], color='danger'))
        markup.row(create_btn("رجوع", callback="admin_back", emoji_id=E['arrow'], color='danger'))
        edit(call, "📢 ادارة القنوات:\n\n" + "\n".join(lines), markup)

    elif data == "admin_add_channel":
        PENDING_ADMIN[DEV_ID] = 'add_channel'
        markup = types.InlineKeyboardMarkup().row(
            create_btn("الغاء", callback="admin_channels", emoji_id=E['cross'], color='danger'))
        edit(call, "📌 أرسل يوزر القناة (@username) أو آيديها، أو حوّل لي رسالة من القناة.\n"
                   "تأكد أن البوت مشرف فيها.", markup)

    elif data == "admin_remove_channel":
        markup = types.InlineKeyboardMarkup()
        for c in CHANNELS:
            markup.row(create_btn("حذف: " + c['title'], callback=f"admin_delch_{c['chat_id']}",
                                  emoji_id=E['cross'], color='danger'))
        markup.row(create_btn("رجوع", callback="admin_channels", emoji_id=E['arrow'], color='primary'))
        edit(call, "اختر القناة اللي تريد تحذفها:" if CHANNELS else "لا توجد قنوات لحذفها.", markup)

    elif data.startswith("admin_delch_"):
        try:
            cid = int(data[len("admin_delch_"):])
            with LOCK:
                CHANNELS[:] = [c for c in CHANNELS if c['chat_id'] != cid]
                DIRTY['data'] = True
            SUB_CACHE.clear()
        except ValueError:
            pass
        call.data = "admin_channels"
        handle_admin_callback(call, "admin_channels")

    elif data == "admin_stats":
        today = datetime.datetime.now().strftime("%Y-%m-%d")
        with LOCK:
            total = len(USERS)
            new_today = sum(1 for u in USERS.values() if str(u.get('joined', '')).startswith(today))
            banned = sum(len(v) for v in BANS.values())
        markup = types.InlineKeyboardMarkup().row(
            create_btn("رجوع", callback="admin_back", emoji_id=E['arrow'], color='danger'))
        edit(call, f"📊 <b>الاحصائيات</b>\n\n👥 الأعضاء: <b>{total}</b>\n🆕 جدد اليوم: <b>{new_today}</b>\n"
                   f"🚫 محظورين (مجموع): <b>{banned}</b>\n📢 قنوات الاشتراك: <b>{len(CHANNELS)}</b>", markup)

    elif data == "admin_export":
        save_all(force=True)
        try:
            send_backup(chat_id, f"💾 نسخة احتياطية كاملة ({len(USERS)} عضو)\n"
                                 "للاسترجاع بأي استضافة: رد على الملف بكلمة «استرجاع»")
        except Exception as e:
            safe_send(chat_id, f"❌ تعذر إرسال الملف: {html.escape(str(e))}")

    elif data in ("admin_gban", "admin_gunban"):
        PENDING_ADMIN[DEV_ID] = 'gban' if data == "admin_gban" else 'gunban'
        what = "حظره نهائياً من البوت" if data == "admin_gban" else "فك الحظر عنه"
        markup = types.InlineKeyboardMarkup().row(
            create_btn("الغاء", callback="admin_cancel", emoji_id=E['cross'], color='danger'))
        edit(call, f"👤 أرسل يوزر الشخص (@username) أو آيديه (أرقام) لـ{what}، أو حوّل لي رسالة منه.", markup)

    elif data == "admin_gbanlist":
        ids = sorted(GLOBAL_BANNED)
        markup = types.InlineKeyboardMarkup()
        for i in ids[:40]:
            nm = (USERS.get(str(i), {}).get('name') or str(i))[:20]
            markup.row(create_btn("فك: " + nm, callback=f"admin_gunbanid_{i}", emoji_id=E['check'], color='success'))
        markup.row(create_btn("رجوع", callback="admin_back", emoji_id=E['arrow'], color='danger'))
        body = "\n".join("• " + user_label(i) for i in ids[:40]) or "لا يوجد محظورين."
        edit(call, f"🚫 المحظورين نهائياً ({len(ids)}):\n\n{body}", markup)

    elif data.startswith("admin_gunbanid_"):
        try:
            unban_user_global(int(data[len("admin_gunbanid_"):]))
        except ValueError:
            pass
        call.data = "admin_gbanlist"
        handle_admin_callback(call, "admin_gbanlist")

    elif data == "admin_backup_now":
        ok = push_backup(force=True)
        safe_send(chat_id, "💾 تم تحديث النسخة الاحتياطية (الملف المثبت فوق)." if ok
                  else "❌ تعذر انشاء النسخة، شوف رسائل الكونسل.")

    elif data == "admin_emojis":
        markup = types.InlineKeyboardMarkup()
        markup.row(create_btn("اضافة رابط ايموجيات", callback="admin_add_emoji", emoji_id=E['sparkles'], color='success'))
        markup.row(create_btn("استرجاع الايموجيات الاصلية", callback="admin_reset_emoji", emoji_id=E['cross'], color='danger'))
        markup.row(create_btn("رجوع", callback="admin_back", emoji_id=E['arrow'], color='primary'))
        edit(call, emoji_menu_text(), markup)

    elif data == "admin_add_emoji":
        PENDING_ADMIN[DEV_ID] = 'add_emoji'
        markup = types.InlineKeyboardMarkup().row(
            create_btn("الغاء", callback="admin_emojis", emoji_id=E['cross'], color='danger'))
        edit(call, "🔗 أرسل رابط حزمة الايموجي (t.me/addemoji/...) أو رسالة فيها ايموجيات مميزة.", markup)

    elif data == "admin_reset_emoji":
        with LOCK:
            reset_emojis()
            DIRTY['data'] = True
        call.data = "admin_emojis"
        handle_admin_callback(call, "admin_emojis")

    elif data == "admin_labels" or data.startswith("admin_lblpg_"):
        try:
            page = int(data.rsplit('_', 1)[1]) if data.startswith("admin_lblpg_") else 0
        except ValueError:
            page = 0
        t, mk = labels_page(page)
        edit(call, t, mk)

    elif data == "admin_lblresetall":
        with LOCK:
            LABELS.clear()
            DIRTY['data'] = True
        t, mk = labels_page(0)
        edit(call, t, mk)

    elif data.startswith("admin_lbl_"):
        try:
            idx = int(data[len("admin_lbl_"):])
            orig = BTN_REGISTRY[idx]
        except (ValueError, IndexError):
            return
        PENDING_ADMIN[DEV_ID] = f"label:{idx}"
        markup = types.InlineKeyboardMarkup().row(
            create_btn("الغاء", callback=f"admin_lblpg_{idx // LBL_PER_PAGE}", emoji_id=E['cross'], color='danger'))
        edit(call, f"✏️ <b>تغيير اسم الزر</b>\n\nالاسم الأصلي: <code>{html.escape(orig)}</code>\n"
                   f"الحالي: <code>{html.escape(LABELS.get(orig, orig))}</code>\n\n"
                   "أرسل الاسم الجديد.\nوأرسل <code>-</code> لارجاع الاسم الأصلي.", markup)


    elif data == "admin_content":
        markup = types.InlineKeyboardMarkup()
        for k, (label, _fn) in EDITABLE.items():
            mark = "✏️ " if k in CONTENT else ""
            markup.row(create_btn(mark + label, callback=f"admin_ct_{k}"))
        markup.row(create_btn("لوحة التحكم", callback="admin_panel", emoji_id=E['crown'], color='primary'))
        edit(call, "📝 <b>تعديل محتوى الصفحات</b>\n\nاختر الصفحة اللي تريد تغير نصها.\n✏️ = نصها معدّل", markup)

    elif data.startswith("admin_ct_"):
        key = data[len("admin_ct_"):]
        if key not in EDITABLE:
            return
        label = EDITABLE[key][0]
        PENDING_ADMIN[DEV_ID] = f"content:{key}"
        markup = types.InlineKeyboardMarkup()
        if key in CONTENT:
            markup.row(create_btn("ارجاع النص الأصلي", callback=f"admin_ctreset_{key}", emoji_id=E['cross'], color='danger'))
        markup.row(create_btn("الغاء", callback="admin_content", emoji_id=E['arrow'], color='primary'))
        safe_send(chat_id, "📄 النص الحالي (انسخه وعدّل عليه اذا تريد):")
        safe_send(chat_id, render_content(CONTENT[key]) if key in CONTENT else EDITABLE[key][1]())
        edit(call, f"✏️ <b>تعديل: {html.escape(label)}</b>\n\n"
                   "أرسل الحين النص الجديد. يقبل أي تنسيق (عريض، مائل، روابط، اقتباس...) وأي ايموجيات "
                   "(المميزة تحتاج حسابك بريميوم عند الارسال) وبنفس الترتيب اللي تكتبه.\n\n"
                   "• <code>{footer}</code> = يضيف سطري القناة والتبرع\n"
                   "• <code>{dev}</code> = يوزر المطور", markup)

    elif data.startswith("admin_ctreset_"):
        key = data[len("admin_ctreset_"):]
        with LOCK:
            CONTENT.pop(key, None)
            DIRTY['data'] = True
        call.data = "admin_content"
        handle_admin_callback(call, "admin_content")


def handle_admin_pending(message):
    """يرجع True اذا الرسالة انستهلكت كاجراء ادمن."""
    action = PENDING_ADMIN.get(DEV_ID)
    if not action:
        return False

    if action == 'broadcast':
        PENDING_ADMIN.pop(DEV_ID, None)
        users = [int(k) for k in list(USERS.keys())]
        safe_send(message.chat.id, f"📢 تم بدء الإذاعة لـ {len(users)} مستخدم في الخلفية...")

        def task():
            ok = fail = 0
            for uid in users:
                for _ in range(3):
                    try:
                        bot.copy_message(chat_id=uid, from_chat_id=message.chat.id, message_id=message.message_id)
                        ok += 1
                        break
                    except ApiTelegramException as e:
                        if e.error_code == 429:
                            try:
                                wait = int(e.result_json.get('parameters', {}).get('retry_after', 5))
                            except Exception:
                                wait = 5
                            time.sleep(wait + 1)
                            continue
                        fail += 1
                        break
                    except Exception:
                        fail += 1
                        break
                else:
                    fail += 1
                time.sleep(0.05)
            safe_send(DEV_ID, f"✅ انتهت الإذاعة!\n\nنجح: {ok}\nفشل: {fail}")

        threading.Thread(target=task, daemon=True).start()
        return True

    if action == 'add_channel':
        ident = extract_forwarded_chat(message)
        if ident is None and message.content_type == 'text':
            ident = message.text.strip()
        if ident is None:
            safe_send(message.chat.id, "⚠️ أرسل يوزر/آيدي القناة أو حوّل رسالة منها.")
            return True
        PENDING_ADMIN.pop(DEV_ID, None)
        try:
            ok, txt = add_channel_core(ident)
        except Exception as e:
            txt = f"❌ خطأ: {html.escape(str(e))}"
        safe_send(message.chat.id, txt, reply_markup=types.InlineKeyboardMarkup().row(
            create_btn("لوحة التحكم", callback="admin_panel", emoji_id=E['crown'], color='danger')))
        return True

    if action in ('gban', 'gunban'):
        origin = getattr(message, 'forward_origin', None)
        su = getattr(origin, 'sender_user', None) if origin is not None else None
        fwd_user = getattr(message, 'forward_from', None)
        target = None
        if su is not None:
            target = su.id
        elif fwd_user is not None:
            target = fwd_user.id
        elif origin is not None:
            safe_send(message.chat.id, "⚠️ حسابه مخفي بالتحويل. أرسل الآيدي أو اليوزر بدلها.")
            return True
        elif message.content_type == 'text':
            target = resolve_user(message.text)
        if target is None:
            safe_send(message.chat.id, "⚠️ ما لكيت المستخدم. أرسل الآيدي (أرقام)، أو اليوزر اذا سبق واستخدم البوت، أو حوّل لي رسالة منه.")
            return True
        PENDING_ADMIN.pop(DEV_ID, None)
        if target == DEV_ID:
            safe_send(message.chat.id, "❌ ما تكدر تحظر نفسك.")
            return True
        if action == 'gban':
            new = ban_user_global(target)
            txt = f"🚫 تم حظر {user_label(target)} نهائياً من البوت." if new else f"⚠️ {user_label(target)} محظور من قبل."
        else:
            had = unban_user_global(target)
            txt = f"✅ تم فك الحظر عن {user_label(target)}." if had else f"⚠️ {user_label(target)} مو محظور أصلاً."
        safe_send(message.chat.id, txt, reply_markup=types.InlineKeyboardMarkup().row(
            create_btn("لوحة التحكم", callback="admin_panel", emoji_id=E['crown'], color='danger')))
        return True

    if action == 'add_emoji':
        ids = []
        name = None
        ents = (message.entities or []) + (message.caption_entities or [])
        for en in ents:
            if en.type == 'custom_emoji' and getattr(en, 'custom_emoji_id', None):
                ids.append(en.custom_emoji_id)
        text = message.text or message.caption or ""
        if not ids:
            m = re.search(r'(?:addemoji|addstickers)/([A-Za-z0-9_]+)', text)
            name = m.group(1) if m else (text.strip() if re.fullmatch(r'[A-Za-z0-9_]+', text.strip() or '-') else None)
            if not name:
                safe_send(message.chat.id, "⚠️ ما لكيت رابط حزمة. أرسل مثل: https://t.me/addemoji/اسم_الحزمة")
                return True
            try:
                st = bot.get_sticker_set(name)
                ids = [s.custom_emoji_id for s in st.stickers if getattr(s, 'custom_emoji_id', None)]
            except Exception as e:
                safe_send(message.chat.id, f"❌ تعذر قراءة الحزمة: {html.escape(str(e))}")
                return True
        if not ids:
            safe_send(message.chat.id, "❌ هذي مو حزمة ايموجي مميز (Custom Emoji).")
            return True
        PENDING_ADMIN.pop(DEV_ID, None)
        with LOCK:
            EMOJI_PACK.clear()
            EMOJI_PACK.update({'name': name or 'رسالة مخصصة', 'ids': ids})
            apply_emoji_pack(ids)
            DIRTY['data'] = True
        used = min(len(ids), len(ALL_KEYS))
        safe_send(message.chat.id,
                  f"✅ تم تطبيق {len(ids)} ايموجي (استُخدم {used} من {len(ALL_KEYS)} مكان بالترتيب).\n"
                  "جرّب /start لتشوف التغيير.",
                  reply_markup=types.InlineKeyboardMarkup().row(
                      create_btn("لوحة التحكم", callback="admin_panel", emoji_id=E['crown'], color='danger')))
        return True

    if action.startswith('label:'):
        try:
            idx = int(action.split(':', 1)[1])
            orig = BTN_REGISTRY[idx]
        except (ValueError, IndexError):
            PENDING_ADMIN.pop(DEV_ID, None)
            return True
        if message.content_type != 'text' or not (message.text or '').strip():
            safe_send(message.chat.id, "⚠️ أرسل الاسم الجديد كتابة.")
            return True
        new = message.text.strip()[:60]
        PENDING_ADMIN.pop(DEV_ID, None)
        with LOCK:
            if new == '-' or new == orig:
                LABELS.pop(orig, None)
                done = f"✅ رجع الاسم الأصلي: {html.escape(orig)}"
            else:
                LABELS[orig] = new
                done = f"✅ تم تغيير <code>{html.escape(orig)}</code> الى <code>{html.escape(new)}</code>"
            DIRTY['data'] = True
        mk = types.InlineKeyboardMarkup()
        mk.row(create_btn("رجوع لقائمة الأزرار", callback=f"admin_lblpg_{idx // LBL_PER_PAGE}",
                          emoji_id=E['arrow'], color='primary'))
        safe_send(message.chat.id, done + "\nجرّب /start لتشوف التغيير.", reply_markup=mk)
        return True

    if action.startswith('content:'):
        key = action.split(':', 1)[1]
        if key not in EDITABLE:
            PENDING_ADMIN.pop(DEV_ID, None)
            return True
        if message.content_type != 'text' or not (message.text or '').strip():
            safe_send(message.chat.id, "⚠️ أرسل النص كتابة (أو - لارجاع الأصلي).")
            return True
        if message.text.strip() == '-':
            new = None
        else:
            new = entities_to_html(message.text, message.entities)
            if len(new) > 3800:
                safe_send(message.chat.id, "⚠️ النص طويل جداً، اختصره شوي.")
                return True
        PENDING_ADMIN.pop(DEV_ID, None)
        with LOCK:
            if new is None:
                CONTENT.pop(key, None)
            else:
                CONTENT[key] = new
            DIRTY['data'] = True
        mk = types.InlineKeyboardMarkup().row(
            create_btn("رجوع", callback="admin_content", emoji_id=E['arrow'], color='primary'))
        safe_send(message.chat.id, "✅ تم الحفظ، هذا شكله الآن:" if new else "✅ رجع النص الأصلي، هذا شكله:")
        safe_send(message.chat.id, EDITABLE[key][1]() if new is None else render_content(new), reply_markup=mk)
        return True

    return False


# ═══════════════════════════════════════════════════════════════
# 💳 التبرع بالنجوم
# ═══════════════════════════════════════════════════════════════
@bot.pre_checkout_query_handler(func=lambda q: True)
def checkout(q):
    try:
        bot.answer_pre_checkout_query(q.id, ok=True)
    except Exception as e:
        print(f"checkout error: {e}")


@bot.message_handler(content_types=['successful_payment'])
def paid(message):
    safe_send(message.chat.id, f"{tg_emoji('💜', 'gem')} شكراً لدعمك! تم استلام تبرعك ❤️")


# ═══════════════════════════════════════════════════════════════
# 🛡️ معالج الرسائل
# ═══════════════════════════════════════════════════════════════
def _is_net_err(e):
    """خطأ شبكة (انقطاع/مهلة) وليس رد من تيليجرام."""
    if isinstance(e, ApiTelegramException):
        return False
    t = (type(e).__name__ + ' ' + str(e)).lower()
    return any(x in t for x in ('connection', 'timeout', 'reset by peer', 'remotedisconnected'))


def _tg_retry(fn, *a, **kw):
    """يعيد المحاولة عند 429 (انتظار) أو انقطاع الشبكة."""
    for i in range(3):
        try:
            return fn(*a, **kw)
        except Exception as e:
            if isinstance(e, ApiTelegramException) and getattr(e, 'error_code', 0) == 429:
                try:
                    wait = int(e.result_json.get('parameters', {}).get('retry_after', 2))
                except Exception:
                    wait = 2
                time.sleep(min(wait, 10) + 0.5)
                continue
            if _is_net_err(e):
                time.sleep(1.5 * (i + 1))
                continue
            raise
    return fn(*a, **kw)


def _err_kind(e):
    """'blocked' فقط اذا تيليجرام قال فعلاً الشخص حظر البوت/حسابه محذوف. غير ذلك = خطأ ثاني."""
    t = str(e).lower()
    if getattr(e, 'error_code', 0) == 403 or 'blocked' in t or 'deactivated' in t:
        return 'blocked'
    return 'other'


def send_robust(chat_id, rich, plain, btn_text=None):
    """3 محاولات: غني (ايموجي مميز + زر ملون) -> بدون ايموجي مميز -> نص عادي. يرفع آخر خطأ اذا فشلت كلها."""
    rich_mk = plain_mk = None
    if btn_text:
        rich_mk = types.InlineKeyboardMarkup().row(
            create_btn(btn_text, callback="reply_info", emoji_id=E['pencil'], color='primary'))
        plain_mk = types.InlineKeyboardMarkup().row(
            types.InlineKeyboardButton(LABELS.get(btn_text, btn_text), callback_data="reply_info"))
    attempts = [(rich, 'HTML', rich_mk),
                (re.sub(r'</?tg-emoji[^>]*>', '', rich), 'HTML', plain_mk),
                (plain, '', plain_mk)]
    last = None
    for text, pm, mk in attempts:
        try:
            return _tg_retry(bot.send_message, chat_id, text, parse_mode=pm, reply_markup=mk,
                             disable_web_page_preview=True)
        except Exception as e:
            last = e
            print(f"send_robust attempt failed ({chat_id}): {e!r}")
            if _err_kind(e) == 'blocked' or _is_net_err(e):
                break
    raise last


def deliver(message, target_id, sender_id, kind):
    """يرسل الرسالة للمستلم ويسجل الماب للرد. يرجع (True, None) أو (False, 'blocked'|'other')."""
    now = datetime.datetime.now().strftime("%Y/%m/%d - %I:%M:%S %p")
    line = "⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯"
    if kind == 'reply':
        rich_h = f"{tg_emoji('💌', 'gem')} لقد تم الرد عليك\n{tg_emoji('🕒', 'bell')} {now}\n{line}"
        plain_h = f"💌 لقد تم الرد عليك\n🕒 {now}\n{line}"
        btn_text = "يمكنك الرد مجدداً"
    else:
        rich_h = f"{tg_emoji('📩', 'pencil')} رسالة جديدة\n{tg_emoji('🕒', 'bell')} {now}\n{line}"
        plain_h = f"📩 رسالة جديدة\n🕒 {now}\n{line}"
        btn_text = "يمكنك الرد"
    rich_f = footer()
    plain_f = "💜 - فضلاً تابع قناتنا: https://t.me/FD_CQ"

    try:
        if message.content_type == 'text' and len(message.text) < 3000:
            sent = send_robust(target_id,
                               f"{rich_h}\n\n{html.escape(message.text)}\n\n{line}\n{rich_f}",
                               f"{plain_h}\n\n{message.text}\n\n{line}\n{plain_f}", btn_text)
            map_msg(target_id, sent.message_id, sender_id)
        else:
            h_msg = send_robust(target_id, rich_h, plain_h)
            map_msg(target_id, h_msg.message_id, sender_id)
            sent = _tg_retry(bot.copy_message, chat_id=target_id, from_chat_id=message.chat.id,
                             message_id=message.message_id)
            map_msg(target_id, sent.message_id, sender_id)
            f_msg = send_robust(target_id, f"{line}\n{rich_f}", f"{line}\n{plain_f}", btn_text)
            map_msg(target_id, f_msg.message_id, sender_id)
        return True, None
    except Exception as e:
        print(f"deliver error ({kind}) {sender_id}->{target_id}: {e!r}")
        return False, _err_kind(e)


@bot.message_handler(content_types=['text', 'photo', 'video', 'voice', 'audio', 'document', 'sticker',
                                    'video_note', 'contact', 'location', 'animation', 'venue', 'dice', 'poll'])
def handle_message(message):
    try:
        if message.chat.type != 'private':
            return
        user_id = message.from_user.id
        chat_id = message.chat.id
        register_user(message.from_user)
        if blocked(user_id, chat_id):
            return

        if user_id == DEV_ID and message.content_type in ('text', 'document'):
            if (message.text or message.caption or '').strip() in RESTORE_WORDS:
                restore_command(message)
                return

        if message.content_type == 'text' and message.text.startswith('/'):
            PENDING_CUSTOM.pop(user_id, None)
            PENDING_SAVE.pop(user_id, None)
            return

        # حفظ رسالة المستخدم المخصصة بايموجياته المميزة (تظهر بالانلاين مثل ما كتبها)
        if PENDING_SAVE.get(user_id):
            if message.content_type != 'text' or not (message.text or '').strip():
                safe_send(chat_id, f"{tg_emoji('⚠️', 'warning')} أرسل النص كتابة فقط.")
                return
            if len(message.text) > CUSTOM_MAX:
                safe_send(chat_id, f"{tg_emoji('⚠️', 'warning')} النص طويل، اختصره لأقل من {CUSTOM_MAX} حرف.")
                return
            PENDING_SAVE.pop(user_id, None)
            CUSTOM_SAVED[str(user_id)] = entities_to_html(message.text, message.entities)
            send_share_card(chat_id, user_id, custom=CUSTOM_SAVED[str(user_id)])  # نفس ايموجياتك بالضبط، للتحويل
            _save_custom()
            safe_send(chat_id, f"{tg_emoji('✅', 'check')} انحفظت رسالتك. اكتب <code>@{BOT_USERNAME}</code> بأي محادثة "
                               "واختر <b>رسالتك المحفوظة</b>.\n\nلتغييرها ارسل /msg ، ولحذفها /delmsg")
            return

        # صنع رسالة مشاركة خاصة (المستخدم كتب النص)
        if PENDING_CUSTOM.get(user_id) and not message.reply_to_message:
            if message.content_type != 'text':
                safe_send(chat_id, f"{tg_emoji('⚠️', 'warning')} أرسل النص كتابة فقط.")
                return
            txt = message.text.strip()
            if not txt:
                return
            if len(txt) > CUSTOM_MAX:
                safe_send(chat_id, f"{tg_emoji('⚠️', 'warning')} النص طويل، اختصره لأقل من {CUSTOM_MAX} حرف.")
                return
            if not is_subscribed(user_id):
                send_subscription_message(chat_id)
                return
            PENDING_CUSTOM.pop(user_id, None)
            send_share_card(chat_id, user_id, custom=entities_to_html(message.text, message.entities))
            return

        # إجراءات المطور المعلقة (إذاعة / اضافة قناة / ايموجيات)
        if user_id == DEV_ID and PENDING_ADMIN.get(DEV_ID):
            if handle_admin_pending(message):
                return

        # استرجاع نسخة احتياطية: رد على الملف بكلمة «استرجاع» (أو ارسل الملف وبالوصف استرجاع)
        if user_id == DEV_ID:
            doc = None
            if message.content_type == 'document' and (message.caption or '').strip() in RESTORE_WORDS:
                doc = message.document
            elif (message.content_type == 'text' and message.text.strip() in RESTORE_WORDS
                  and message.reply_to_message and message.reply_to_message.content_type == 'document'):
                doc = message.reply_to_message.document
            if doc is not None:
                do_restore(chat_id, doc)
                return

        if S['maintenance'] and user_id != DEV_ID:
            safe_send(chat_id, f"{tg_emoji('⚠️', 'warning')} جاري تصليح وتحديث البوت يرجى الانتظار.")
            return

        extra = None
        if message.content_type == 'text':
            extra = html.escape(message.text[:2500])
        elif message.caption:
            extra = html.escape(message.caption[:2500])

        # ───── مسار الردود
        if message.reply_to_message:
            target_id = get_mapping(chat_id, message.reply_to_message.message_id)
            if target_id is not None:
                if message.content_type == 'text':
                    cmd = message.text.strip()
                    if cmd in ("حظر", "بان", "ban", "Ban"):
                        ban_add(chat_id, target_id)
                        safe_send(chat_id, f"{tg_emoji('✅', 'check')} تم حظر هذا المستخدم.")
                        safe_send(target_id, f"{tg_emoji('⚠️', 'warning')} تم حظرك من هذا الرابط.")
                        return
                    if cmd in ("رفع الحظر", "الغاء الحظر", "unban", "Unban"):
                        if ban_remove(chat_id, target_id):
                            safe_send(chat_id, f"{tg_emoji('✅', 'check')} تم رفع الحظر.")
                            safe_send(target_id, f"{tg_emoji('✅', 'check')} تم رفع الحظر عنك.")
                        else:
                            safe_send(chat_id, f"{tg_emoji('⚠️', 'warning')} غير محظور.")
                        return

                if user_id == target_id:
                    safe_send(chat_id, f"{tg_emoji('❌', 'cross')} لا يمكنك الرد على نفسك.")
                    return
                if is_banned(target_id, user_id):
                    safe_send(chat_id, f"{tg_emoji('⚠️', 'warning')} أنت محظور.")
                    return
                ok, why = deliver(message, target_id, user_id, 'reply')
                if ok:
                    safe_send(chat_id, f"{tg_emoji('✅', 'check')} تم الرد بنجاح.\n\n" + footer())
                    bg_notify(message.from_user, "قام بالرد على رسالة", target_id=target_id,
                              content_type='reply', extra_text=extra or "مرفق", src=message)
                else:
                    safe_send(chat_id, f"{tg_emoji('❌', 'cross')} " + (
                        "تعذر إيصال الرد: الشخص حظر البوت." if why == 'blocked'
                        else "صار خطأ مؤقت بالإرسال، جرّب مرة ثانية."))
                return

        # ───── مسار ارسال رسالة جديدة
        target_id = get_session(user_id)
        if target_id is not None:
            if is_global_banned(target_id):
                clear_session(user_id)
                safe_send(chat_id, f"{tg_emoji('⚠️', 'warning')} هذا الرابط غير متاح حالياً.")
                return
            if is_banned(target_id, user_id):
                clear_session(user_id)
                safe_send(chat_id, f"{tg_emoji('⚠️', 'warning')} أنت محظور.")
                return
            ok, why = deliver(message, target_id, user_id, 'new')
            if ok:
                touch_session(user_id)
                safe_send(chat_id, f"{tg_emoji('✅', 'check')} تم الإرسال بنجاح.\n\n" + footer())
                bg_notify(message.from_user, "قام بإرسال رسالة صراحة", target_id=target_id,
                          content_type=message.content_type, extra_text=extra, src=message)
            else:
                safe_send(chat_id, f"{tg_emoji('❌', 'cross')} " + (
                    "تعذر الإرسال: صاحب الرابط حظر البوت." if why == 'blocked'
                    else "صار خطأ مؤقت بالإرسال، جرّب مرة ثانية."))
            return

        if not is_subscribed(user_id):
            send_subscription_message(chat_id)
            return

        safe_send(chat_id, f"{tg_emoji('⚠️', 'warning')} أنت لست داخل رابط صراحة (أو خرجت منه).\n\n"
                           "افتح رابط الشخص من جديد لترسل له صراحة، أو استخدم /start للقائمة.")
    except Exception as e:
        print(f"Handle error: {e}")


# ═══════════════════════════════════════════════════════════════
# 🚀 الرابط عبر الانلاين
# ═══════════════════════════════════════════════════════════════
BOT_PHOTO_URL = os.environ.get("BOT_PHOTO_URL", "")  # يتعبى تلقائياً من صورة البوت عند التشغيل


def _check_img(url):
    """يتأكد الرابط يفتح فعلاً ويرجع صورة."""
    import requests
    try:
        r = requests.get(url, timeout=20, headers={"User-Agent": "Mozilla/5.0"})
        return r.ok and len(r.content) > 500 and r.headers.get("content-type", "").lower().startswith("image")
    except Exception:
        return False


def _upload_photo(data):
    """يرفع الصورة تلقائياً لأكثر من استضافة مجانية ويرجع أول رابط مباشر يشتغل."""
    import requests
    UA = {"User-Agent": "Mozilla/5.0"}
    hosts = []

    def catbox():
        r = requests.post("https://catbox.moe/user/api.php", data={"reqtype": "fileupload"},
                          files={"fileToUpload": ("bot.jpg", data, "image/jpeg")}, headers=UA, timeout=40)
        return r.text.strip()

    def litterbox():
        r = requests.post("https://litterbox.catbox.moe/resources/internals/api.php",
                          data={"reqtype": "fileupload", "time": "72h"},
                          files={"fileToUpload": ("bot.jpg", data, "image/jpeg")}, headers=UA, timeout=40)
        return r.text.strip()

    def x0():
        r = requests.post("https://0x0.st", files={"file": ("bot.jpg", data, "image/jpeg")}, headers=UA, timeout=40)
        return r.text.strip()

    def uguu():
        r = requests.post("https://uguu.se/upload", files={"files[]": ("bot.jpg", data, "image/jpeg")},
                          headers=UA, timeout=40)
        return r.json()["files"][0]["url"]

    def tmpfiles():
        r = requests.post("https://tmpfiles.org/api/v1/upload", files={"file": ("bot.jpg", data, "image/jpeg")},
                          headers=UA, timeout=40)
        return r.json()["data"]["url"].replace("tmpfiles.org/", "tmpfiles.org/dl/", 1).replace("http://", "https://")

    def telegraph():
        r = requests.post("https://telegra.ph/upload", files={"file": ("bot.jpg", data, "image/jpeg")}, timeout=40)
        return "https://telegra.ph" + r.json()[0]["src"]

    for fn in (catbox, litterbox, x0, uguu, tmpfiles, telegraph):
        try:
            url = fn()
            if url.startswith("https://") and _check_img(url):
                return url
            print(f"[صورة البوت] {fn.__name__}: رابط غير صالح -> {url[:80]}")
        except Exception as e:
            print(f"[صورة البوت] {fn.__name__} فشل: {e}")
    return ""


_PHOTO_STATE = {'uid': None}
_PHOTO_FIXED = bool(BOT_PHOTO_URL)  # اذا حاط رابط يدوي ما نغيره


def init_bot_photo():
    """يجيب صورة البوت الحالية ويرفعها ويستعملها كصورة مصغرة. اذا تغيرت الصورة يحدثها تلقائياً."""
    global BOT_PHOTO_URL
    if _PHOTO_FIXED:
        return
    try:
        me = bot.get_me()
        file_id = uid = None
        try:
            ph = bot.get_user_profile_photos(me.id, limit=1)
            if ph.total_count:
                f = ph.photos[0][-1]
                file_id, uid = f.file_id, f.file_unique_id
        except Exception as e:
            print(f"[صورة البوت] get_user_profile_photos: {e}")
        if not file_id:
            try:
                ch = bot.get_chat(me.id)
                if getattr(ch, 'photo', None):
                    file_id, uid = ch.photo.big_file_id, ch.photo.big_file_unique_id
            except Exception as e:
                print(f"[صورة البوت] get_chat: {e}")
        if not file_id:
            print("[صورة البوت] ما لقيت صورة للبوت. ضيفها من @BotFather > /setuserpic")
            return
        if uid == _PHOTO_STATE['uid'] and BOT_PHOTO_URL:
            return  # نفس الصورة، ما نرفع من جديد
        data = bot.download_file(bot.get_file(file_id).file_path)
        url = _upload_photo(data)
        if url:
            BOT_PHOTO_URL = url
            _PHOTO_STATE['uid'] = uid
            print(f"[صورة البوت] تحدثت. الرابط: {url}")
        else:
            print("[صورة البوت] فشل الرفع")
    except Exception as e:
        print(f"[صورة البوت] خطأ: {e}")


_PHOTO_CHECK = {'t': 0, 'busy': False}


def photo_check_async(min_gap=10):
    """يفحص (بالخلفية) اذا تغيرت صورة البوت. يُستدعى مع كل استعلام انلاين فيلتقط التغيير فوراً."""
    if _PHOTO_CHECK['busy'] or time.time() - _PHOTO_CHECK['t'] < min_gap:
        return
    _PHOTO_CHECK['busy'] = True
    _PHOTO_CHECK['t'] = time.time()

    def _run():
        try:
            init_bot_photo()
        finally:
            _PHOTO_CHECK['busy'] = False
    threading.Thread(target=_run, daemon=True).start()


def photo_refresh_loop():
    while True:
        time.sleep(60)
        photo_check_async(min_gap=0)


def _article(**kw):
    """نتيجة انلاين مع صورة البوت كصورة مصغرة (رابط t.me/i/userpic العام لصورة البوت، بدون كشف التوكن)."""
    url = BOT_PHOTO_URL or f"https://t.me/i/userpic/320/{BOT_USERNAME}.jpg"
    for name in ('thumbnail_url', 'thumb_url'):  # اسم الحقل يختلف حسب نسخة المكتبة
        try:
            return types.InlineQueryResultArticle(**kw, **{name: url, name.replace('_url', '_width'): 320, name.replace('_url', '_height'): 320})
        except TypeError:
            continue
    return types.InlineQueryResultArticle(**kw)


@bot.inline_handler(func=lambda query: True)
def query_text(inline_query):
    print(f"[inline] استعلام وصل من {inline_query.from_user.id}: {inline_query.query!r} | صورة: {BOT_PHOTO_URL or 'تلقائية'}")
    photo_check_async()
    try:
        user_id = inline_query.from_user.id
        register_user(inline_query.from_user)
        if is_global_banned(user_id):
            bot.answer_inline_query(inline_query.id, [], cache_time=0)
            return

        if S['maintenance'] and user_id != DEV_ID:
            bot.answer_inline_query(inline_query.id, [], cache_time=0)
            return

        user_link = f"https://t.me/{BOT_USERNAME}?start={user_id}"
        user_custom = inline_query.query.strip()
        if user_custom.lower() == 'share':  # الزر يرسل كلمة share بدل نص فارغ
            user_custom = ''
        results = []

        key = user_custom.lower()
        if key in GAME_GROUPS:  # طلب لعبة محددة من قائمة الألعاب بالبوت فقط
            bot.answer_inline_query(inline_query.id, [game_result(c) for c in GAME_GROUPS[key]],
                                    cache_time=0, is_personal=True)
            return

        clean_text = (f"{tg_emoji('📮', 'sparkles')} صارحني لتلقي النقد البناء بسرية تامة\n\n"
                      f"▪️ هنا يمكنك ارسال اي رسالة لي , انا مستعد لمواجهة الصراحة .{tg_emoji('😅', 'fire')}")
        markup = types.InlineKeyboardMarkup()
        markup.add(create_btn("أرسل لي هنا", url=user_link, emoji_id=E['gem'], color='primary'))
        results.append(_article(
            id="1", title="مشاركة رابط الصراحة", description="ارسل رسالة مجهولة",
            input_message_content=types.InputTextMessageContent(
                message_text=decorate(clean_text), parse_mode='HTML', disable_web_page_preview=True),
            reply_markup=markup))

        saved = CUSTOM_SAVED.get(str(user_id))
        if saved:
            saved_markup = types.InlineKeyboardMarkup()
            saved_markup.add(create_btn("أرسل لي هنا", url=user_link, emoji_id=E['gem'], color='primary'))
            preview = html.unescape(re.sub(r'<[^>]+>', '', saved))[:60]
            results.insert(0, _article(
                id="3", title="رسالتك المحفوظة", description=preview,
                input_message_content=types.InputTextMessageContent(
                    message_text=decorate(RAW_MARK + saved), parse_mode='HTML', disable_web_page_preview=True),
                reply_markup=saved_markup))

        if user_custom:
            custom_markup = types.InlineKeyboardMarkup()
            custom_markup.add(create_btn("أرسل لي هنا", url=user_link, emoji_id=E['gem'], color='primary'))
            results.append(_article(
                id="2", title="رسالة مخصصة: " + user_custom[:20], description="اضغط لارسال هذه الرسالة المخصصة",
                input_message_content=types.InputTextMessageContent(
                    message_text=html.escape(user_custom), parse_mode='HTML', disable_web_page_preview=True),
                reply_markup=custom_markup))

        try:
            bot.answer_inline_query(inline_query.id, results[:50], cache_time=0, is_personal=True)
        except Exception as e1:
            # اذا تيليجرام رفض الايموجي المميز/ألوان الأزرار نرسل نسخة بسيطة مضمونة
            print(f"Inline rich answer failed, using plain fallback: {e1}")
            plain_markup = types.InlineKeyboardMarkup()
            plain_markup.add(types.InlineKeyboardButton("أرسل لي هنا", url=user_link))
            plain = [_article(
                id="1", title="مشاركة رابط الصراحة", description="ارسل رسالة مجهولة",
                input_message_content=types.InputTextMessageContent(
                    message_text="📮 صارحني لتلقي النقد البناء بسرية تامة\n\n▪️ هنا يمكنك ارسال اي رسالة لي .",
                    disable_web_page_preview=True),
                reply_markup=plain_markup)]
            if user_custom:
                plain.append(_article(
                    id="2", title="رسالة مخصصة: " + user_custom[:20], description="اضغط لارسال هذه الرسالة",
                    input_message_content=types.InputTextMessageContent(
                        message_text=user_custom, disable_web_page_preview=True),
                    reply_markup=plain_markup))
            bot.answer_inline_query(inline_query.id, plain, cache_time=0, is_personal=True)
    except Exception as e:
        import traceback
        print(f"Inline error: {e}")
        traceback.print_exc()


# ═══════════════════════════════════════════════════════════════
# 🚀 التشغيل
# ═══════════════════════════════════════════════════════════════
if __name__ == "__main__":
    print("=" * 55)
    print(f"🤖 البوت يعمل (V56.1) - أعضاء محفوظين: {len(USERS)}")
    print("=" * 55)

    try:
        _me = bot.get_me()
        print(f"[تشخيص] @{_me.username} | الانلاين مفعّل: {getattr(_me, 'supports_inline_queries', None)}")
        if not getattr(_me, 'supports_inline_queries', False):
            print("[تشخيص] ⚠️ الانلاين مطفي لهذا البوت. فعّله: @BotFather > /setinline > اختر البوت > اكتب نص")
        _wh = bot.get_webhook_info()
        print(f"[تشخيص] webhook: {_wh.url!r} | allowed_updates القديمة: {getattr(_wh, 'allowed_updates', None)}")
    except Exception as _e:
        print(f"[تشخيص] فشل: {_e}")

    init_bot_photo()
    threading.Thread(target=photo_refresh_loop, daemon=True).start()
    atexit.register(lambda: save_all(force=True))
    threading.Thread(target=saver_loop, daemon=True).start()

    try:
        bot.delete_webhook(drop_pending_updates=True)
    except Exception:
        pass

    while True:
        try:
            # allowed_updates صريحة: تيليجرام يتذكر آخر قائمة، وممكن تكون مستثنية inline_query
            bot.infinity_polling(skip_pending=True, timeout=60, long_polling_timeout=60,
                                 allowed_updates=['message', 'edited_message', 'callback_query',
                                                  'inline_query', 'chosen_inline_result',
                                                  'pre_checkout_query', 'shipping_query',
                                                  'my_chat_member', 'chat_member'])
        except Exception as e:
            err = str(e).lower()
            if "conflict" in err or "409" in err:
                print("⚠️ [خطأ 409] نسخة أخرى تعمل! سيتم الانتظار 15 ثانية...")
                time.sleep(15)
            elif "unauthorized" in err or "401" in err:
                print("❌ [خطأ 401] التوكن خاطئ! تأكد من التوكن في الكود.")
                time.sleep(10)
            else:
                print(f"⚠️ خطأ غير متوقع: {e}")
            time.sleep(3)

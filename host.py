# -*- coding: utf-8 -*-
import sys
import os
import re
import io
import json
import time
import html
import shutil
import signal
import zipfile
import random
import ast
import logging
import threading
import subprocess
import importlib.util
import traceback
import hashlib
import tempfile
from logging.handlers import RotatingFileHandler
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor

import select
try:
    import pty
    import termios
    HAVE_PTY = os.name != 'nt'
except Exception:
    pty = None
    termios = None
    HAVE_PTY = False

import telebot
from telebot import types
from telebot import apihelper

# ---- تحمّل انقطاع الاتصال مع تيليجرام ----
apihelper.RETRY_ON_ERROR = True          # يعيد الطلب إذا فشل
apihelper.MAX_RETRIES = 6
apihelper.RETRY_TIMEOUT = 3              # ثواني بين المحاولات
apihelper.SESSION_TIME_TO_LIVE = 5 * 60  # يجدد الاتصال كل 5 دقائق
apihelper.CONNECT_TIMEOUT = 20
apihelper.READ_TIMEOUT = 40

# ======================= الإعدادات ======================= #
BOT_TOKEN = os.environ.get('BOT_TOKEN') or '9067615868:AAFXrhfo94cuRJPhdNIpWO1cR9idhyFQqKs'
ADMIN_ID = 1920665874
YOUR_USERNAME = '@u_8_y'
ADMIN_CHANNEL = '@M_6FW'

MAX_ZIP_FILES = 500
MAX_ZIP_UNPACKED = 200 * 1024 * 1024
ENTRY_CANDIDATES = ['main.py', 'bot.py', 'app.py', 'run.py', 'start.py']
RENEWAL_HOURS = 2
MAX_AUTO_RESTARTS = 5          # عدد إعادة التشغيل التلقائي خلال النافذة
AUTO_RESTART_WINDOW = 900      # ثانية (15 دقيقة)
STOP_GRACE_SECONDS = 15        # مهلة الإيقاف الهادئ قبل kill -9

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# حفظ التخزين: مطفي افتراضياً. يعني ما يحفظ ولا يسترجع ملفات/سجل/نسخ احتياطية من المنصة القديمة، وكل تشغيل يبدأ نظيف.
# لتشغيله: PERSIST_STORAGE=1 كمتغير بيئة.
PERSIST = os.environ.get('PERSIST_STORAGE', '0') == '1'
# مجلد البيانات الدائم: على Railway يُحدَّد تلقائياً عند إضافة Volume
DATA_DIR = (os.environ.get('DATA_DIR') or os.environ.get('RAILWAY_VOLUME_MOUNT_PATH') or BASE_DIR) if PERSIST else BASE_DIR
uploaded_files_dir = os.path.join(DATA_DIR, "uploaded_files")
LOG_DIR = os.path.join(DATA_DIR, "logs")
REGISTRY_FILE = os.path.join(DATA_DIR, "files_registry.json")
STATE_FILE = os.path.join(DATA_DIR, "host_state.json")
OLD_EXPIRY_FILE = os.path.join(DATA_DIR, "file_expiry.json")
REDIS_DATA_DIR = os.path.join(DATA_DIR, 'redis_data')

os.makedirs(uploaded_files_dir, exist_ok=True)
os.makedirs(LOG_DIR, exist_ok=True)

# ======================= السجل (Logging) ======================= #
_fmt = logging.Formatter('%(asctime)s [%(levelname)s] %(message)s')
log = logging.getLogger('host')
log.setLevel(logging.DEBUG)
_fh = RotatingFileHandler(os.path.join(LOG_DIR, 'host_events.log'),
                          maxBytes=5 * 1024 * 1024, backupCount=3, encoding='utf-8')
_fh.setFormatter(_fmt)
_sh = logging.StreamHandler()
_sh.setFormatter(_fmt)
log.addHandler(_fh)
log.addHandler(_sh)
telebot.logger.addHandler(_fh)
telebot.logger.setLevel(logging.WARNING)


# ======================= تقارير الأخطاء (مكان الخطأ + السطر + الكود) ======================= #
FRAME_RE = re.compile(r'^\s*File "(.+?)", line (\d+)(?:, in (.+))?')


def source_context(path, lineno, root=None, radius=3):
    """يرجع الأسطر المحيطة بسطر الخطأ مع علامة >> على السطر المعطوب."""
    try:
        rp = os.path.realpath(path)
        if root and not rp.startswith(os.path.realpath(root) + os.sep):
            return None
        if not os.path.isfile(rp):
            return None
        with open(rp, encoding='utf-8', errors='replace') as f:
            lines = f.read().split('\n')
        a, b = max(1, lineno - radius), min(len(lines), lineno + radius)
        out = []
        for i in range(a, b + 1):
            txt = lines[i - 1]
            if len(txt) > 110:
                txt = txt[:107] + '...'
            out.append(f"{'>>' if i == lineno else '  '} {i:>4} | {txt}")
        return '\n'.join(out)
    except Exception:
        return None


def parse_traceback(text):
    """آخر Traceback بالنص: (frames, سطر الخطأ, أسطر الكتلة)."""
    lines = text.split('\n')
    start = None
    for i in range(len(lines) - 1, -1, -1):
        if 'Traceback (most recent call last)' in lines[i]:
            start = i
            break
    if start is None:
        return [], None, []
    frames, exc, block = [], None, [lines[start]]
    for ln in lines[start + 1:]:
        block.append(ln)
        m = FRAME_RE.match(ln)
        if m:
            frames.append((m.group(1), int(m.group(2)), m.group(3) or '?'))
            continue
        if ln.strip() and not ln.startswith((' ', '\t')) and 'Traceback (most recent call last)' not in ln:
            if ln.startswith(('During handling', 'The above exception')):
                continue
            exc = ln.strip()
            break
    if exc is None:
        nz = [x.strip() for x in block if x.strip()]
        exc = nz[-1] if nz else None
    return frames, exc, block


def build_error_report(root, text, header):
    """يبني رسالة HTML: الخطأ + الملف + رقم السطر + الكود حوله + Traceback. None اذا ما فيه Traceback."""
    frames, exc, block = parse_traceback(text)
    if not frames and not exc:
        return None
    rroot = os.path.realpath(root) if root else None

    def inroot(p):
        try:
            return bool(rroot) and os.path.realpath(p).startswith(rroot + os.sep)
        except Exception:
            return False

    def rel(p):
        try:
            return os.path.relpath(os.path.realpath(p), rroot) if inroot(p) else p
        except Exception:
            return p

    parts = [header]
    if exc:
        parts.append(f"❗ <b>الخطأ:</b> <code>{html.escape(exc[:300])}</code>")
    user_frames = [f for f in frames if inroot(f[0])]
    target = user_frames[-1] if user_frames else (frames[-1] if frames else None)
    if target:
        parts.append(f"📍 <b>مكان الخطأ:</b> <code>{html.escape(rel(target[0]))}</code> — السطر <b>{target[1]}</b>"
                     f" (داخل <code>{html.escape(target[2])}</code>)")
        snip = source_context(target[0], target[1], root=root if inroot(target[0]) else None)
        if snip:
            parts.append(f"<pre>{html.escape(snip)}</pre>")
    if frames and target and frames[-1] != target:
        lf = frames[-1]
        short = '/'.join(lf[0].replace('\\', '/').split('/')[-3:])
        parts.append(f"🔧 انفجر فعلياً داخل مكتبة: <code>{html.escape(short)}:{lf[1]}</code> ({html.escape(lf[2])})")
    if len(user_frames) > 1:
        path = ' ← '.join(f"{os.path.basename(f[0])}:{f[1]}" for f in reversed(user_frames[-5:]))
        parts.append(f"📌 المسار: <code>{html.escape(path)}</code>")
    tb_txt = '\n'.join(block)[-1300:]
    parts.append(f"<b>Traceback:</b>\n<pre>{html.escape(tb_txt)}</pre>")
    return '\n'.join(parts)


_notify_seen = {}
_notify_times = []
_notify_lock = threading.Lock()


def _notify_admin_exc(where, exc_info):
    """يرسل للأدمن خطأ الاستضافة نفسها مع الملف والسطر (محدود حتى لا يغرق الشات)."""
    try:
        if not exc_info or exc_info[0] is None:
            return
        tbs = traceback.extract_tb(exc_info[2])
        last = tbs[-1] if tbs else None
        sig = f"{where}|{exc_info[0].__name__}|{last.filename if last else ''}:{last.lineno if last else ''}"
        now = time.time()
        with _notify_lock:
            if now - _notify_seen.get(sig, 0) < 300:
                return
            _notify_times[:] = [t for t in _notify_times if now - t < 3600]
            if len(_notify_times) >= 20:
                return
            _notify_seen[sig] = now
            _notify_times.append(now)
        full = ''.join(traceback.format_exception(*exc_info))
        rep_txt = build_error_report(BASE_DIR, full, f"🛑 <b>خطأ داخل الاستضافة نفسها</b> (في <code>{html.escape(str(where))}</code>)")
        if rep_txt is None:
            rep_txt = f"🛑 خطأ بالاستضافة في {html.escape(str(where))}\n<pre>{html.escape(full[-1500:])}</pre>"
        threading.Thread(target=lambda: tsend(ADMIN_ID, rep_txt), daemon=True).start()
    except Exception:
        pass


def log_exc(where):
    log.exception("EXCEPTION in %s", where)
    _notify_admin_exc(where, sys.exc_info())


def _excepthook(tp, val, tb):
    log.error("UNCAUGHT", exc_info=(tp, val, tb))
    _notify_admin_exc('uncaught', (tp, val, tb))


def _thread_excepthook(args):
    log.error("THREAD EXCEPTION in %s", getattr(args.thread, 'name', '?'),
              exc_info=(args.exc_type, args.exc_value, args.exc_traceback))
    _notify_admin_exc(f"thread:{getattr(args.thread, 'name', '?')}", (args.exc_type, args.exc_value, args.exc_traceback))


sys.excepthook = _excepthook
threading.excepthook = _thread_excepthook

if ':' not in BOT_TOKEN:
    print("ضع توكن البوت في المتغير BOT_TOKEN (متغير بيئة أو داخل الملف).")
    sys.exit(1)


class _EH(telebot.ExceptionHandler):
    def handle(self, exception):
        log.error("telebot handler exception: %r", exception, exc_info=exception)
        try:
            _notify_admin_exc('telebot handler', (type(exception), exception, exception.__traceback__))
        except Exception:
            pass
        return True


# num_threads=20: الافتراضي (2) كان يجمّد كل ازرار البوت اذا ملف طوّل بالتثبيت/التشغيل
bot = telebot.TeleBot(BOT_TOKEN, exception_handler=_EH(), num_threads=20)

# ======================= الإيموجي المميز ======================= #
E = {
    'fire': '5424972470023104089', 'check': '5206607081334906820',
    'sparkles': '5325547803936572038', 'gem': '5427168083074628963',
    'pencil': '5395444784611480792', 'settings': '5341715473882955310',
    'crown': '5217822164362739968', 'chart': '5231200819986047254',
    'warning': '5447644880824181073', 'trophy': '5188344996356448758',
    'people': '5258513401784573443', 'link': '5271604874419647061',
    'picture': '5375074927252621134', 'arrow': '5416117059207572332',
    'cross': '5210952531676504517', 'bulb': '5422439311196834318',
    'bell': '5458603043203327669', 'python': '5260480440971570446',
    '1': '5141109049114232089', '2': '5140871649091912628',
    '3': '5141399818400170896', '4': '5138822752123225428',
    '5': '5141062672057369534',
}


def strip_emoji_from_text(text):
    pat = re.compile(r'[\U00010000-\U0010ffff]|[\u2600-\u27BF]|[\uFE00-\uFE0F]|[\u2300-\u23FF]')
    return pat.sub('', text).strip()


def btn(text, callback_data=None, url=None, emoji_key=None, style=None):
    b = types.InlineKeyboardButton(text=strip_emoji_from_text(text) or text,
                                   callback_data=callback_data, url=url)
    if emoji_key and emoji_key in E:
        try:
            b.icon_custom_emoji_id = E[emoji_key]
        except Exception:
            pass
    if style:
        try:
            b.style = style
        except Exception:
            pass
    return b


def ce(k):
    if k in E:
        return f'<tg-emoji emoji-id="{E[k]}">⭐</tg-emoji>'
    return '⭐'


def _plain(text):
    return re.sub(r'<[^>]+>', '', html.unescape(text))[:4000]


def tsend(chat_id, text, markup=None):
    try:
        return bot.send_message(chat_id, text, reply_markup=markup, parse_mode='HTML')
    except Exception as ex:
        log.warning("send(html) failed chat=%s: %s", chat_id, ex)
        try:
            return bot.send_message(chat_id, _plain(text), reply_markup=markup)
        except Exception as ex2:
            log.error("send(plain) failed chat=%s: %s", chat_id, ex2)
    return None


def send_with_emoji(chat_id, text, emoji_id=None, reply_markup=None):
    if emoji_id:
        text = f'<tg-emoji emoji-id="{emoji_id}">⭐</tg-emoji> {text}'
    return tsend(chat_id, text, reply_markup)


def tedit(msg, text, markup=None):
    try:
        return bot.edit_message_text(text, msg.chat.id, msg.message_id,
                                     reply_markup=markup, parse_mode='HTML')
    except Exception as ex:
        if 'not modified' in str(ex).lower():
            return None
        try:
            return bot.edit_message_text(_plain(text), msg.chat.id, msg.message_id, reply_markup=markup)
        except Exception as ex2:
            if 'not modified' not in str(ex2).lower():
                log.warning("edit failed: %s", ex2)
    return None


def answer(call, text=None):
    try:
        bot.answer_callback_query(call.id, text)
    except Exception:
        pass


# ======================= الحالة والتخزين ======================= #
reg_lock = threading.RLock()
# ---- النسخ الاحتياطي (تيليجرام) ----
BACKUP_CHAT_ID = int(os.environ.get('BACKUP_CHAT_ID') or ADMIN_ID)
BACKUP_INTERVAL = 300            # نسخة دورية كل 5 دقائق إذا فيه ملفات شغالة
BACKUP_DEBOUNCE = 20             # بعد أي تغيير ننتظر 20 ثانية ثم ننسخ
BACKUP_MAX_BYTES = 19 * 1024 * 1024   # حد تحميل البوت من تيليجرام 20MB
BACKUP_TAG = 'HOSTBACKUP'
backup_dirty = threading.Event()
backup_lock = threading.Lock()
backup_enabled = threading.Event()    # لا ننسخ قبل نجاح الاستعادة (حتى لا نكتب فوق نسخة سليمة)
last_backup_msg = [None]
_BK_SKIP_DIRS = {'__pycache__', '.git', 'node_modules', '.cache'}
registry = {}          # key -> بيانات الملف
procs = {}             # key -> Popen
last_out = {}          # key -> آخر خرج
start_locks = {}
waiting_input = {}     # key -> (owner, kind, line)
waiting_lock = threading.RLock()

approved_users = {ADMIN_ID}
admins = {ADMIN_ID}
banned_users = set()
pending_requests = {}
waiting_for_library = set()
user_chats = {}

protection_enabled = True
protection_level = "medium"
bot_running = True
executor = ThreadPoolExecutor(max_workers=10)


def _atomic_write(path, obj):
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def save_registry():
    if not PERSIST:
        return
    backup_dirty.set()
    with reg_lock:
        try:
            _atomic_write(REGISTRY_FILE, registry)
        except Exception:
            log_exc('save_registry')


def save_state():
    if not PERSIST:
        return
    backup_dirty.set()
    try:
        _atomic_write(STATE_FILE, {'approved': sorted(approved_users), 'admins': sorted(admins),
                                   'banned': sorted(banned_users)})
    except Exception:
        log_exc('save_state')


def load_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, encoding='utf-8') as f:
                d = json.load(f)
            approved_users.update(int(x) for x in d.get('approved', []))
            admins.update(int(x) for x in d.get('admins', []))
            banned_users.update(d.get('banned', []))
        except Exception:
            log_exc('load_state')
    approved_users.add(ADMIN_ID)
    admins.add(ADMIN_ID)


def load_registry():
    if os.path.exists(REGISTRY_FILE):
        try:
            with open(REGISTRY_FILE, encoding='utf-8') as f:
                registry.update(json.load(f))
        except Exception:
            log_exc('load_registry')


def is_admin(uid):
    return uid in admins


def is_approved_user(uid):
    return uid in approved_users or uid in admins


def save_chat_id(cid):
    user_chats[cid] = True


# ======================= دوال مساعدة ======================= #
def safe_name(name):
    name = os.path.basename(name)
    name = re.sub(r'[^A-Za-z0-9._-]+', '_', name).strip('._')
    return name[:80] or 'file'


def get_work_dir(key):
    return os.path.join(uploaded_files_dir, f"work_{key}")


def new_key():
    return f"f_{int(time.time())}{random.randint(10, 99)}"


def format_remaining_time(seconds):
    if seconds <= 0:
        return "انتهى"
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    return f"{h} ساعة و{m} دقيقة" if h > 0 else f"{m} دقيقة"


def log_path(key):
    return os.path.join(LOG_DIR, f"{key}.log")


_flog_lock = threading.Lock()


def flog(key, text):
    """سطر حدث من الاستضافة داخل سجل الملف."""
    try:
        with _flog_lock:
            with open(log_path(key), 'a', encoding='utf-8', errors='replace') as f:
                f.write(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} [HOST] {text}\n")
    except Exception:
        pass


def rotate_file_log(key, max_bytes=8 * 1024 * 1024, keep=2 * 1024 * 1024):
    p = log_path(key)
    try:
        if os.path.getsize(p) > max_bytes:
            with open(p, 'rb') as f:
                f.seek(-keep, os.SEEK_END)
                data = f.read()
            with open(p, 'wb') as f:
                f.write('... (تم قص السجل القديم) ...\n'.encode('utf-8') + data)
    except Exception:
        pass


def mem_text():
    parts = []
    try:
        d = {}
        with open('/proc/meminfo') as f:
            for ln in f:
                k, v = ln.split(':', 1)
                d[k] = int(v.split()[0])
        parts.append(f"رام النظام: متاح {d.get('MemAvailable', 0) // 1024}MB من {d['MemTotal'] // 1024}MB")
    except Exception:
        pass
    try:
        lim = open('/sys/fs/cgroup/memory.max').read().strip()
        cur = int(open('/sys/fs/cgroup/memory.current').read())
        parts.append(f"حد الحاوية: {'غير محدد' if lim == 'max' else str(int(lim) // 1048576) + 'MB'} | المستخدم: {cur // 1048576}MB")
    except Exception:
        pass
    return " | ".join(parts)


_last_oom = [None]


def oom_count():
    for p in ('/sys/fs/cgroup/memory.events', '/sys/fs/cgroup/memory/memory.oom_control'):
        try:
            m = re.search(r'oom_kill\s+(\d+)', open(p).read())
            if m:
                return int(m.group(1))
        except Exception:
            continue
    return None


def oom_increased():
    cur = oom_count()
    if cur is None:
        return False
    prev = _last_oom[0]
    _last_oom[0] = cur
    return prev is not None and cur > prev


def group_rss_mb(pgid):
    """مجموع ذاكرة كل عمليات المجموعة (الملف + ffmpeg وغيرها)."""
    total = 0
    try:
        page = os.sysconf('SC_PAGE_SIZE')
        for pid in os.listdir('/proc'):
            if not pid.isdigit():
                continue
            try:
                with open(f'/proc/{pid}/stat') as f:
                    rest = f.read().rsplit(')', 1)[1].split()
                if int(rest[2]) != pgid:
                    continue
                with open(f'/proc/{pid}/statm') as f:
                    total += int(f.read().split()[1]) * page
            except Exception:
                continue
    except Exception:
        return None
    return total // 1048576



# ======================= حارس الذاكرة ======================= #
MEM_WARN = 0.88          # نبدأ نقتل عمليات ffmpeg العالقة
MEM_CRIT = 0.95          # اعادة تشغيل هادئة قبل ما يقتله النظام (OOM)
MEM_GUARD_INTERVAL = 4   # ثواني بين كل فحص
_mem_snap = {}           # key -> (وقت, نص بأكبر العمليات)
_guard_last_restart = {}


def cg_real_usage():
    """(المستخدم الفعلي بدون كاش الملفات, الحد) بالبايت، أو None."""
    for cur_p, max_p, stat_p, k in (
        ('/sys/fs/cgroup/memory.current', '/sys/fs/cgroup/memory.max', '/sys/fs/cgroup/memory.stat', 'inactive_file'),
        ('/sys/fs/cgroup/memory/memory.usage_in_bytes', '/sys/fs/cgroup/memory/memory.limit_in_bytes',
         '/sys/fs/cgroup/memory/memory.stat', 'total_inactive_file'),
    ):
        try:
            if not (os.path.exists(cur_p) and os.path.exists(max_p)):
                continue
            lim = open(max_p).read().strip()
            if not lim.isdigit() or int(lim) >= (1 << 50):
                continue
            cur = int(open(cur_p).read().strip())
            inactive = 0
            try:
                for ln in open(stat_p):
                    a, b = ln.split()
                    if a == k:
                        inactive = int(b)
                        break
            except Exception:
                pass
            return max(0, cur - inactive), int(lim)
        except Exception:
            continue
    return None


def _proc_list():
    """[(pid, pgid, comm, rss_mb, cmd)] لكل العمليات."""
    out = []
    try:
        page = os.sysconf('SC_PAGE_SIZE')
        for pid in os.listdir('/proc'):
            if not pid.isdigit():
                continue
            try:
                with open(f'/proc/{pid}/stat') as f:
                    raw = f.read()
                comm = raw[raw.index('(') + 1:raw.rindex(')')]
                rest = raw.rsplit(')', 1)[1].split()
                pgid = int(rest[2])
                with open(f'/proc/{pid}/statm') as f:
                    rss = int(f.read().split()[1]) * page // 1048576
                try:
                    cmd = open(f'/proc/{pid}/cmdline').read().replace('\0', ' ').strip()[:60]
                except Exception:
                    cmd = comm
                out.append((int(pid), pgid, comm, rss, cmd))
            except Exception:
                continue
    except Exception:
        pass
    return out


def _snapshot_text(limit=6):
    ps = sorted(_proc_list(), key=lambda x: -x[3])[:limit]
    return ' | '.join(f'{c}[{pid}]={r}MB' for pid, _, c, r, _ in ps)


def _trim_self():
    try:
        import gc
        import ctypes
        gc.collect()
        ctypes.CDLL('libc.so.6').malloc_trim(0)
    except Exception:
        pass


def _kill_expendable(pgid):
    """نقتل ffmpeg/ffprobe العالقة بمجموعة البوت (مؤقتة، والبوت يكمل بدونها)."""
    n = 0
    for pid, pg, comm, rss, _ in _proc_list():
        if pg == pgid and comm in ('ffmpeg', 'ffprobe'):
            try:
                os.kill(pid, signal.SIGKILL)
                n += 1
            except Exception:
                pass
    return n


def _graceful_mem_restart(key, why):
    now = time.time()
    if now - _guard_last_restart.get(key, 0) < 120:
        return
    _guard_last_restart[key] = now
    e = registry.get(key) or {}
    flog(key, f'MEMGUARD restart: {why}')
    try:
        stop_file(key, user_stop=False)
    except Exception:
        log_exc('memguard stop')
        return
    try:
        if e.get('owner'):
            tsend(e['owner'], f"♻️ أعدت تشغيل <code>{html.escape(e.get('name', key))}</code> بهدوء لأن الذاكرة "
                              f"وصلت للحد (بدل ما يقتله النظام).")
    except Exception:
        pass
    time.sleep(3)
    _trim_self()
    start_file(key, mode='auto')


def mem_guard_loop():
    strikes = 0
    while True:
        time.sleep(MEM_GUARD_INTERVAL)
        try:
            u = cg_real_usage()
            if not u:
                continue
            used, lim = u
            ratio = used / lim
            running = [(k, p) for k, p in list(procs.items()) if p is not None and p.poll() is None]
            if ratio >= 0.70:
                snap = _snapshot_text()
                for k, _p in running:
                    _mem_snap[k] = (time.time(), f'{used // 1048576}/{lim // 1048576}MB :: {snap}')
            if ratio < MEM_WARN:
                strikes = 0
                continue
            _trim_self()
            for k, p in running:
                killed = _kill_expendable(p.pid)
                if killed:
                    flog(k, f'MEMGUARD killed {killed} ffmpeg ({ratio:.0%})')
            u = cg_real_usage()
            if u and u[0] / u[1] >= MEM_CRIT:
                strikes += 1
            else:
                strikes = 0
            if strikes >= 3 and running:
                strikes = 0
                biggest = max(running, key=lambda kp: group_rss_mb(kp[1].pid) or 0)[0]
                threading.Thread(target=_graceful_mem_restart,
                                 args=(biggest, f'{ratio:.0%} of limit'), daemon=True).start()
        except Exception:
            log_exc('mem_guard_loop')


def explain_exit(rc):
    if rc > 0:
        return f"خطأ داخل كود الملف (exit code {rc}) — شوف آخر سطور السجل (Traceback)."
    sig = -rc
    try:
        name = signal.Signals(sig).name
    except Exception:
        name = str(sig)
    hints = {
        9: "قُتل بالقوة (SIGKILL). غالباً نفاد الذاكرة (OOM) أو قتله النظام/السيرفر.",
        15: "أُرسلت له إشارة إيقاف (SIGTERM) من النظام.",
        11: "انهيار في مكتبة C (Segmentation fault) مثل ffmpeg/tgcrypto/onnx.",
        6: "انهيار (abort) غالباً من مكتبة C أو نفاد ذاكرة.",
        7: "خطأ ذاكرة (Bus error).",
        1: "أُغلقت الطرفية (SIGHUP).",
    }
    return f"{name}: " + hints.get(sig, "أُنهيت العملية بإشارة من النظام.")


# ======================= كشف طلب الإدخال (مصلّح) ======================= #
ANSI_RE = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07|\x1b[@-Z\\-_]')


def detect_prompt(line):
    """يُستدعى فقط على السطر الناقص الأخير (بدون سطر جديد) الذي ينتهي بـ : أو ?"""
    t = ' '.join(ANSI_RE.sub('', line).lower().split())
    if re.search(r'((verification|verify|login|confirmation|phone|sms|auth(?:entication)?)\s+code|'
                 r'enter\s+(?:the\s+)?code|code\s+you\s+received|received\s+code|\botp\b|'
                 r'one[\s-]?time|كود\s+التحقق|رمز\s+التحقق|رمز\s+الدخول|كود\s+الدخول|'
                 r'أدخل\s+الكود|ادخل\s+الكود|اكتب\s+الكود)', t):
        return 'code'
    if re.search(r'(two[\s-]?step|two[\s-]?factor|\b2fa\b|cloud\s+password|password|passcode|'
                 r'كلمة\s+المرور|كلمه\s+المرور|كلمة\s+السر|التحقق\s+بخطوتين)', t):
        return 'password'
    if re.search(r'(e-?mail|البريد|الايميل|الإيميل)', t):
        return 'email'
    if re.search(r'(phone|mobile|رقم\s+الهاتف|رقم\s+الموبايل|رقم\s+الجوال|رقمك|enter\s+(?:your\s+)?number)', t):
        return 'phone'
    return None


def prompt_text(kind, name, line):
    head = {
        'phone': "📱 يطلب رقم الهاتف. أرسله بصيغة دولية مثل: +9647xxxxxxxxx",
        'code': "🔐 يطلب كود التحقق. أرسل الكود هنا.",
        'password': "🔑 يطلب كلمة مرور التحقق بخطوتين. أرسلها هنا.",
        'email': "📧 يطلب البريد الإلكتروني. أرسله هنا.",
    }.get(kind, "⌨️ يطلب إدخالاً. أرسل القيمة المطلوبة هنا.")
    return (f"{head}\n\n📁 الملف: <code>{html.escape(name)}</code>\n"
            f"📝 السطر: <code>{html.escape(line[:150])}</code>\n\nللإلغاء أرسل: إلغاء")


# ======================= Redis / ffmpeg / المكتبات ======================= #
KNOWN_PACKAGE_MAP = {
    'telebot': 'pyTelegramBotAPI', 'pyrogram': 'pyrogram', 'telethon': 'telethon',
    'redis': 'redis', 'pytio': 'pytio', 'meval': 'meval', 'httpx': 'httpx',
    'aiohttp': 'aiohttp', 'aiofiles': 'aiofiles', 'pytz': 'pytz', 'pytube': 'pytube',
    'shazamio': 'shazamio', 'telegraph': 'telegraph', 'psutil': 'psutil',
    'hijri_converter': 'hijri-converter', 'speech_recognition': 'SpeechRecognition',
    'wget': 'wget', 'edge_tts': 'edge-tts', 'Python_ARQ': 'Python-ARQ',
    'mutagen': 'mutagen', 'pydub': 'pydub', 'psycopg2': 'psycopg2-binary',
    'yt_dlp': 'yt-dlp', 'PIL': 'Pillow', 'cpuinfo': 'py-cpuinfo', 'kvsqlite': 'kvsqlite',
    'youtube_search': 'youtube-search', 'akinator': 'akinator==2.0.1', 'gtts': 'gTTS',
    'pySmartDL': 'pySmartDL', 'distro': 'distro', 'tgcrypto': 'tgcrypto',
}


def _extract_import_modules(paths):
    modules = set()
    for path in paths:
        try:
            with open(path, 'r', encoding='utf-8', errors='replace') as f:
                tree = ast.parse(f.read(), filename=path)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for a in node.names:
                        modules.add(a.name.split('.')[0])
                elif isinstance(node, ast.ImportFrom) and node.module:
                    modules.add(node.module.split('.')[0])
        except Exception:
            pass
    return modules


_REQ_MARK_DIR = os.path.join(tempfile.gettempdir(), 'host_req_ok')   # يتصفّر مع الحاوية (المكتبات تنمسح مع كل نشر)


def _req_clean_lines(path):
    out = []
    try:
        for ln in open(path, encoding='utf-8', errors='replace'):
            ln = ln.split(' #')[0].strip()
            if not ln or ln.startswith(('#', '-')):
                continue
            out.append(ln)
    except Exception:
        pass
    return out


def install_requirements(dirs, key, chat_id):
    """يثبّت requirements.txt. اذا فشل التثبيت الجماعي يثبّت كل مكتبة لوحدها ويكمل بالباقي.
    يرجع (True, نص تحذير بالمكتبات اللي فشلت)."""
    seen = set()
    warns = []
    os.makedirs(_REQ_MARK_DIR, exist_ok=True)
    for d in dirs:
        req = os.path.join(d, 'requirements.txt')
        if req in seen or not os.path.isfile(req):
            continue
        seen.add(req)
        try:
            h = hashlib.sha1(open(req, 'rb').read()).hexdigest()[:16]
        except Exception:
            h = 'x'
        mark = os.path.join(_REQ_MARK_DIR, f"{key}_{h}")
        if os.path.exists(mark):
            flog(key, f"requirements مثبتة مسبقاً ({req}) -> تخطي")
            continue
        tsend(chat_id, "📦 تم العثور على requirements.txt، جاري تثبيت المكتبات (أول مرة تاخذ وقت)...")
        try:
            r = subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-r", req],
                               capture_output=True, text=True, timeout=1500)
            flog(key, f"pip -r {req}: code={r.returncode}\n{(r.stdout or '')[-1500:]}\n{(r.stderr or '')[-1500:]}")
            if r.returncode == 0:
                open(mark, 'w').close()
                continue
            # فشل جماعي: نثبّت كل سطر لوحده حتى مكتبة وحدة خربانة ما توقف البوت كله
            flog(key, "فشل التثبيت الجماعي -> تثبيت كل مكتبة لوحدها")
            failed = []
            for spec in _req_clean_lines(req):
                try:
                    rr = subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", spec],
                                        capture_output=True, text=True, timeout=900)
                    flog(key, f"pip {spec}: code={rr.returncode} {(rr.stderr or '')[-300:]}")
                    if rr.returncode != 0:
                        err_lines = [x for x in (rr.stderr or '').strip().split('\n') if x.strip()]
                        failed.append((spec, err_lines[-1][:150] if err_lines else 'unknown'))
                except subprocess.TimeoutExpired:
                    failed.append((spec, 'timeout'))
                except Exception as ex:
                    failed.append((spec, repr(ex)[:150]))
            if failed:
                warns.append("\n".join(f"• {sp} → {er}" for sp, er in failed))
            else:
                open(mark, 'w').close()
        except Exception as ex:
            log_exc('install_requirements')
            warns.append(f"خطأ بالتثبيت: {ex}")
    return True, "\n".join(warns)


def ensure_known_dependencies(script_paths, key, chat_id):
    missing = []
    for module in sorted(_extract_import_modules(script_paths)):
        pkg = KNOWN_PACKAGE_MAP.get(module)
        if not pkg:
            continue
        try:
            if importlib.util.find_spec(module) is None:
                missing.append(pkg)
        except Exception:
            missing.append(pkg)
    missing = list(dict.fromkeys(missing))
    if not missing:
        return True, []
    tsend(chat_id, "📦 توجد مكتبات ناقصة، جاري تثبيتها تلقائياً قبل التشغيل...")
    failed = []
    for pkg in missing:
        try:
            r = subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", pkg],
                               capture_output=True, text=True, timeout=300)
            flog(key, f"pip {pkg}: code={r.returncode} {(r.stderr or '')[-300:]}")
            if r.returncode != 0:
                failed.append(pkg)
        except Exception:
            failed.append(pkg)
    return len(failed) == 0, failed


_redis_proc = None


def _redis_alive(host='127.0.0.1', port=6379):
    import socket
    try:
        with socket.create_connection((host, port), timeout=1) as sk:
            sk.sendall(b'PING\r\n')
            return b'PONG' in sk.recv(64)
    except Exception:
        return False


def _find_redis_binary():
    p = shutil.which('redis-server')
    if p:
        return p
    try:
        import redislite
        exe = getattr(redislite, '__redis_executable__', None)
        if exe and os.path.isfile(exe):
            return exe
    except Exception:
        pass
    try:
        subprocess.run([sys.executable, '-m', 'pip', 'install', '--disable-pip-version-check', 'redislite'],
                       capture_output=True, text=True, timeout=900)
        import redislite
        importlib.reload(redislite)
        exe = getattr(redislite, '__redis_executable__', None)
        if exe and os.path.isfile(exe):
            return exe
    except Exception as ex:
        log.warning("redislite install failed: %s", ex)
    return None


def ensure_redis(url='redis://127.0.0.1:6379'):
    global _redis_proc
    from urllib.parse import urlparse
    u = urlparse(url)
    host, port = (u.hostname or '127.0.0.1'), (u.port or 6379)
    if host not in ('127.0.0.1', 'localhost'):
        return True, ''
    if _redis_alive(host, port):
        return True, ''
    exe = _find_redis_binary()
    if not exe:
        return False, 'Redis غير مثبت على السيرفر ولم أستطع تثبيته تلقائياً (جرّب: apt install redis-server)'
    rlog = os.path.join(LOG_DIR, 'redis.log')
    try:
        os.makedirs(REDIS_DATA_DIR, exist_ok=True)
        _rl = open(rlog, 'ab')
        _redis_proc = subprocess.Popen(
            [exe, '--port', str(port), '--bind', '127.0.0.1', '--dir', REDIS_DATA_DIR,
             '--appendonly', 'yes' if PERSIST else 'no', '--save', *(['60', '1'] if PERSIST else ['']),
             '--daemonize', 'no'],
            stdout=_rl, stderr=_rl, start_new_session=True)
    except Exception as ex:
        log_exc('ensure_redis popen')
        return False, f'تعذر تشغيل Redis: {ex!r}'
    for _ in range(40):
        if _redis_alive(host, port):
            return True, ''
        if _redis_proc.poll() is not None:
            break
        time.sleep(0.25)
    tail = ''
    try:
        tail = open(rlog, 'rb').read()[-600:].decode('utf-8', 'replace')
    except Exception:
        pass
    return False, f'Redis لا يستجيب (exit={_redis_proc.poll()}) :: {tail}'


def redis_watchdog():
    """اذا Redis (اللي شغّلناه نحن) وقف/انقتل نعيد تشغيله ونبلغ الأدمن، لأن بدونه البوت المرفوع يتجمّد."""
    while True:
        time.sleep(10)
        try:
            p = _redis_proc
            if p is not None and p.poll() is not None:
                rc = p.returncode
                log.error("redis died rc=%s -> restarting", rc)
                ok, err = ensure_redis()
                tsend(ADMIN_ID, f"⚠️ Redis توقف (code {rc}) " + ("وأعدت تشغيله ✅" if ok else "وفشلت اعادة تشغيله ❌\n<pre>"
                      + html.escape(err[-800:]) + "</pre>") + f"\n{html.escape(mem_text())}")
        except Exception:
            log_exc('redis_watchdog')


def ensure_ffmpeg():
    if shutil.which('ffmpeg'):
        return None
    bin_dir = os.path.join(BASE_DIR, 'bin')
    target = os.path.join(bin_dir, 'ffmpeg')
    if os.path.isfile(target):
        return bin_dir
    try:
        try:
            import imageio_ffmpeg
        except ImportError:
            subprocess.run([sys.executable, '-m', 'pip', 'install', '--disable-pip-version-check', 'imageio-ffmpeg'],
                           capture_output=True, text=True, timeout=600)
            import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        os.makedirs(bin_dir, exist_ok=True)
        shutil.copyfile(exe, target)
        os.chmod(target, 0o755)
        return bin_dir
    except Exception as ex:
        log.warning("ffmpeg setup failed: %s", ex)
        return None


# ======================= الحماية ======================= #
def scan_file_for_malicious_code(file_path, user_id):
    if is_admin(user_id):
        return False, None
    try:
        with open(file_path, 'rb') as f:
            content = f.read().decode('utf-8', errors='replace')
        if protection_level == "low":
            pats = [r"rm\s+-rf\s+[\'\"]?/", r"eval\s*\(", r"exec\s*\("]
        elif protection_level == "medium":
            pats = [r"rm\s+-rf\s+[\'\"]?/", r"import\s+marshal", r"import\s+zlib", r"import\s+base64",
                    r"eval\s*\(", r"exec\s*\(", r"shutil\.make_archive", r"subprocess\.call",
                    r"subprocess\.Popen", r"os\.system"]
        else:
            pats = [r"rm\s+-rf\s+[\'\"]?/", r"import\s+marshal", r"import\s+zlib", r"import\s+base64",
                    r"eval\s*\(", r"exec\s*\(", r"shutil\.make_archive", r"subprocess", r"os\.system",
                    r"os\.popen", r"sys\.exit", r"open\s*\(\s*['\"]/etc", r"open\s*\(\s*['\"]/root",
                    r"__import__\s*\(", r"getattr\s*\(", r"setattr\s*\(", r"globals\s*\(",
                    r"locals\s*\(", r"compile\s*\("]
        for p in pats:
            if re.search(p, content, re.IGNORECASE):
                return True, f"تم اكتشاف أمر خطير: {p}"
        return False, None
    except Exception as ex:
        return True, f"خطأ في الفحص: {ex}"


def scan_folder_for_malicious(folder, user_id):
    if is_admin(user_id):
        return False, None
    for root, _, files in os.walk(folder):
        for f in files:
            if f.endswith('.py'):
                bad, reason = scan_file_for_malicious_code(os.path.join(root, f), user_id)
                if bad:
                    return True, f"{f}: {reason}"
    return False, None


# ======================= ZIP ======================= #
def safe_extract_zip(zip_path, extract_to):
    try:
        with zipfile.ZipFile(zip_path) as zf:
            infos = zf.infolist()
            if len(infos) > MAX_ZIP_FILES:
                return False, "الأرشيف يحتوي ملفات كثيرة جداً."
            total = 0
            for info in infos:
                raw = info.filename.replace("\\", "/")
                if raw.startswith("/") or ".." in raw.split("/"):
                    return False, "تم رفض ZIP لأن فيه مسار غير آمن."
                if (((info.external_attr >> 16) & 0xFFFF) & 0o170000) == 0o120000:
                    return False, "تم رفض ZIP لأنه يحتوي رابطاً رمزياً."
                total += info.file_size
                if total > MAX_ZIP_UNPACKED:
                    return False, "حجم الملفات بعد فك الضغط يتجاوز الحد المسموح."
            zf.extractall(extract_to)
        return True, "تم فك الضغط بنجاح."
    except zipfile.BadZipFile:
        return False, "ملف ZIP غير صالح."
    except Exception as ex:
        return False, f"خطأ أثناء فك الضغط: {ex}"


def find_zip_root(folder):
    items = [i for i in os.listdir(folder) if not i.startswith('__MACOSX')]
    if len(items) == 1 and os.path.isdir(os.path.join(folder, items[0])):
        return os.path.join(folder, items[0])
    return folder


def find_py_files(folder):
    res = []
    for root, _, files in os.walk(folder):
        for f in files:
            if f.endswith('.py'):
                res.append(os.path.join(root, f))
    return res


def detect_entry_file(folder):
    py_files = find_py_files(folder)
    if not py_files:
        return None
    for cand in ENTRY_CANDIDATES:
        direct = os.path.join(folder, cand)
        if os.path.isfile(direct):
            return os.path.relpath(direct, folder)
    for cand in ENTRY_CANDIDATES:
        for p in py_files:
            if os.path.basename(p) == cand:
                return os.path.relpath(p, folder)
    if len(py_files) == 1:
        return os.path.relpath(py_files[0], folder)
    return os.path.relpath(sorted(py_files)[0], folder)


# ======================= قتل العمليات (مع الأبناء) ======================= #
def _killpg_quiet(pgid, sig):
    try:
        os.killpg(pgid, sig)
    except Exception:
        pass


def kill_tree(proc, grace=STOP_GRACE_SECONDS):
    if proc is None:
        return
    pgid = proc.pid
    if os.name == 'nt':
        try:
            proc.terminate()
            proc.wait(grace)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        return
    if proc.poll() is None:
        _killpg_quiet(pgid, signal.SIGTERM)
        try:
            proc.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            log.warning("pid %s did not stop in %ss -> SIGKILL", pgid, grace)
            _killpg_quiet(pgid, signal.SIGKILL)
            try:
                proc.wait(timeout=5)
            except Exception:
                pass
    # أي عمليات فرعية متبقية (ffmpeg وغيرها)
    _killpg_quiet(pgid, signal.SIGKILL)


def stop_file(key, user_stop=True):
    p = procs.get(key)
    if p is not None and p.poll() is None:
        p._manual_stop = True
        kill_tree(p)
        flog(key, "تم إيقاف الملف يدوياً" if user_stop else "تم إيقاف الملف لإعادة التشغيل")
    with waiting_lock:
        waiting_input.pop(key, None)
    with reg_lock:
        e = registry.get(key)
        if e is not None and user_stop:
            e['want_running'] = False
            e['expires'] = None
            save_registry()
    return True


def is_running(key):
    p = procs.get(key)
    return p is not None and p.poll() is None


# ======================= مراقبة العملية ======================= #
def _close_master_once(proc):
    m = getattr(proc, '_pty_master', None)
    if m is None or getattr(proc, '_pty_closed', False):
        return
    proc._pty_closed = True
    try:
        os.close(m)
    except Exception:
        pass


def _monitor(proc, key):
    e = registry.get(key) or {}
    owner = e.get('owner')
    name = e.get('name', key)
    master = getattr(proc, '_pty_master', None)
    st = {'pending': '', 'idle': 0, 'prompted': '', 'tail': ''}
    try:
        logf = open(log_path(key), 'a', encoding='utf-8', errors='replace')
    except Exception:
        logf = None

    def tb_feed(line):
        tb = st.get('tb')
        if tb is None:
            if 'Traceback (most recent call last)' in line:
                st['tb'] = [line]
            return
        tb.append(line)
        if len(tb) > 120:
            del tb[1:30]
        if not line.strip() or line.startswith((' ', '\t')):
            return
        if 'Traceback (most recent call last)' in line or line.startswith(('During handling', 'The above exception')):
            return
        st['tb'] = None
        text = '\n'.join(tb)
        try:
            executor.submit(report_runtime_error, key, text)
        except Exception:
            pass

    def wr(line):
        try:
            tb_feed(line)
        except Exception:
            pass
        stamp = datetime.now().strftime('%H:%M:%S')
        if logf:
            try:
                logf.write(f"{stamp} {line}\n")
                logf.flush()
            except Exception:
                pass
        st['tail'] = (st['tail'] + line + '\n')[-8000:]
        last_out[key] = st['tail']

    def feed(text):
        text = ANSI_RE.sub('', text).replace('\r\n', '\n')
        pend = st['pending'] + text
        if '\n' in pend:
            *lines, pend = pend.split('\n')
            for ln in lines:
                parts = [x for x in ln.split('\r') if x]
                wr(parts[-1] if parts else '')
            st['prompted'] = ''
        st['pending'] = pend
        st['idle'] = 0

    def check_prompt():
        st['idle'] += 1
        parts = [x for x in st['pending'].split('\r') if x]
        s = (parts[-1] if parts else '').strip()
        if not s or len(s) > 200 or s == st['prompted']:
            return
        if not re.search(r'[:?>؟：]\s*$', s):
            return
        kind = detect_prompt(s) if st['idle'] >= 2 else None
        if not kind and st['idle'] >= 5:
            kind = 'generic'
        if not kind:
            return
        st['prompted'] = s
        with waiting_lock:
            if key in waiting_input:
                return
            waiting_input[key] = (owner, kind, s)
        wr(f"[HOST] الملف ينتظر إدخال ({kind}): {s}")
        tsend(owner, prompt_text(kind, name, s))

    try:
        while True:
            if master is not None:
                try:
                    r, _, _ = select.select([master], [], [], 0.7)
                except (OSError, ValueError):
                    break
                if r:
                    try:
                        chunk = os.read(master, 8192)
                    except OSError:
                        break
                    if not chunk:
                        break
                    feed(chunk.decode('utf-8', errors='replace'))
                else:
                    if proc.poll() is not None:
                        try:
                            while select.select([master], [], [], 0.2)[0]:
                                chunk = os.read(master, 8192)
                                if not chunk:
                                    break
                                feed(chunk.decode('utf-8', errors='replace'))
                        except Exception:
                            pass
                        break
                    check_prompt()
            else:
                line = proc.stdout.readline() if proc.stdout else ''
                if line == '':
                    break
                feed(line)
    except Exception:
        log_exc(f'monitor {key}')

    rc = proc.wait()
    if st['pending'].strip():
        wr(st['pending'].strip())
    if os.name != 'nt':
        _killpg_quiet(proc.pid, signal.SIGKILL)
    _close_master_once(proc)

    manual = getattr(proc, '_manual_stop', False)
    wr(f"[HOST] انتهت العملية code={rc} manual={manual}")
    if logf:
        try:
            logf.close()
        except Exception:
            pass
    with reg_lock:
        if procs.get(key) is proc:
            procs.pop(key, None)
    with waiting_lock:
        waiting_input.pop(key, None)
    if not manual:
        try:
            handle_exit(key, rc, st['tail'])
        except Exception:
            log_exc(f'handle_exit {key}')


_rt_err = {}


def report_runtime_error(key, tb_text):
    """خطأ حصل داخل الملف المرفوع بس العملية ما زالت شغالة: نرسل الخطأ + السطر + الكود."""
    e = registry.get(key)
    if not e:
        return
    owner, name = e['owner'], e['name']
    frames, exc, _ = parse_traceback(tb_text)
    sig = f"{exc}|{frames[-1][:2] if frames else ''}"
    now = time.time()
    rec = _rt_err.setdefault(key, {'sigs': {}, 'times': []})
    if now - rec['sigs'].get(sig, 0) < 600:
        return
    rec['times'] = [t for t in rec['times'] if now - t < 3600]
    if len(rec['times']) >= 10:
        return
    rec['sigs'][sig] = now
    rec['times'].append(now)
    txt = build_error_report(get_work_dir(key), tb_text,
                             f"⚠️ <b>خطأ داخل الملف (الملف لسا شغال):</b> <code>{html.escape(name)}</code>")
    if not txt:
        return
    flog(key, f"RUNTIME-ERROR {exc}")
    tsend(owner, txt, _log_markup(key))
    if owner != ADMIN_ID:
        tsend(ADMIN_ID, f"⚠️ خطأ بملف المستخدم <code>{owner}</code>: <code>{html.escape(name)}</code>\n"
                        f"<code>{html.escape(str(exc)[:300])}</code>")


def handle_exit(key, rc, tail):
    e = registry.get(key)
    if not e:
        return
    owner, name = e['owner'], e['name']
    log.warning("file %s (%s) exited rc=%s", key, name, rc)
    if rc == 0:
        e['want_running'] = False
        save_registry()
        tsend(owner, f"ℹ️ الملف <code>{html.escape(name)}</code> انتهى تنفيذه بشكل طبيعي (code 0) "
                     f"وما عاد شغال. إذا هو بوت يفترض يبقى شغال، تأكد أنه يستخدم polling/run بدون انتهاء.",
              _log_markup(key))
        return
    oom = oom_increased()
    reason = explain_exit(rc)
    if oom:
        reason = "✅ مؤكد من النظام: عملية قُتلت بسبب نفاد الذاكرة (OOM). " + reason
    lines = [l for l in tail.strip().split('\n') if l.strip()][-25:]
    last = '\n'.join(lines)[-2000:] or 'لا يوجد خرج'
    mem = mem_text()
    err_report = build_error_report(get_work_dir(key), tail, "")
    snap = _mem_snap.get(key)
    if snap and time.time() - snap[0] < 120:
        mem += ' | آخر لقطة قبل الانهيار: ' + snap[1]
    flog(key, f"CRASH rc={rc} reason={reason} | {mem}")

    restarted = ''
    # مكتبة ناقصة؟ نثبتها تلقائياً ونعيد التشغيل (مرة وحدة لكل مكتبة)
    mm = re.search(r"No module named '([A-Za-z0-9_\.\-]+)'", tail)
    if mm and e.get('want_running'):
        mod = mm.group(1).split('.')[0]
        tried = e.setdefault('auto_pip', [])
        if mod not in tried and (mod in KNOWN_PACKAGE_MAP or is_admin(owner)):
            tried.append(mod)
            save_registry()
            pkg = KNOWN_PACKAGE_MAP.get(mod, mod)
            restarted = f"\n📦 ينقص مكتبة <code>{html.escape(mod)}</code> → جاري تثبيت <code>{html.escape(pkg)}</code> وإعادة التشغيل تلقائياً."

            def _fix_and_start(pkg=pkg):
                try:
                    rr = subprocess.run([sys.executable, '-m', 'pip', 'install', '--disable-pip-version-check', pkg],
                                        capture_output=True, text=True, timeout=900)
                    flog(key, f"auto pip {pkg}: code={rr.returncode} {(rr.stderr or '')[-400:]}")
                    if rr.returncode != 0:
                        tsend(owner, f"❌ فشل تثبيت <code>{html.escape(pkg)}</code>:\n<pre>{html.escape((rr.stderr or '')[-600:])}</pre>")
                        return
                except Exception:
                    log_exc('auto pip')
                    return
                start_file(key, mode='auto')
            threading.Thread(target=_fix_and_start, daemon=True).start()
    if e.get('want_running') and not restarted:
        now = time.time()
        rs = [t for t in e.get('restarts', []) if now - t < AUTO_RESTART_WINDOW]
        exp = e.get('expires')
        if exp and now >= exp:
            restarted = ''
        elif len(rs) < MAX_AUTO_RESTARTS:
            rs.append(now)
            e['restarts'] = rs
            delay = min(5 * len(rs), 30)
            restarted = f"\n🔄 إعادة تشغيل تلقائية ({len(rs)}/{MAX_AUTO_RESTARTS}) بعد {delay} ثانية."
            threading.Timer(delay, lambda: start_file(key, mode='auto')).start()
        else:
            e['want_running'] = False
            restarted = f"\n⛔ توقفت المحاولات التلقائية ({MAX_AUTO_RESTARTS} انهيارات خلال 15 دقيقة). أصلح الخطأ ثم شغّله يدوياً."
        save_registry()

    text = (f"⚠️ <b>الملف توقف:</b> <code>{html.escape(name)}</code>\n"
            f"رمز الخروج: <code>{rc}</code>\n"
            f"السبب: {html.escape(reason)}\n"
            f"{html.escape(mem)}{restarted}")
    tsend(owner, text, _log_markup(key))
    if err_report:
        tsend(owner, err_report, _log_markup(key))      # الخطأ + الملف + رقم السطر + الكود
    else:
        tsend(owner, f"<b>آخر سطور السجل:</b>\n<pre>{html.escape(last)}</pre>", _log_markup(key))
    if owner != ADMIN_ID:
        tsend(ADMIN_ID, f"⚠️ ملف المستخدم <code>{owner}</code> توقف: <code>{html.escape(name)}</code> (code {rc})")


def _log_markup(key):
    m = types.InlineKeyboardMarkup(row_width=2)
    m.add(btn("السجل الكامل", callback_data=f'fa:log:{key}', emoji_key='chart', style="primary"),
          btn("التحكم بالملف", callback_data=f'fa:menu:{key}', emoji_key='settings', style="primary"))
    return m


# ======================= تشغيل الملف ======================= #
def entry_paths(key):
    e = registry[key]
    wd = get_work_dir(key)
    script = os.path.join(wd, e['script_rel'])
    return wd, script


def start_file(key, reset_expiry=False, mode='user'):
    e = registry.get(key)
    if not e:
        return False
    owner, name = e['owner'], e['name']
    lk = start_locks.setdefault(key, threading.Lock())
    if not lk.acquire(blocking=False):
        tsend(owner, f"⏳ الملف <code>{html.escape(name)}</code> قيد التشغيل/التجهيز الآن.")
        return False
    try:
        if is_running(key):
            send_with_emoji(owner, f"الملف {html.escape(name)} يعمل بالفعل.", E['warning'])
            return False
        exp = e.get('expires')
        if exp and time.time() >= exp and not is_admin(owner):
            tsend(owner, "⚠️ انتهى وقت هذا الملف.")
            return False
        wd, script = entry_paths(key)
        if not os.path.isfile(script):
            send_with_emoji(owner, f"الملف غير موجود (ربما حُذف):\n<code>{html.escape(script)}</code>", E['cross'])
            return False
        cwd = os.path.dirname(script)
        rotate_file_log(key)
        flog(key, f"=== تشغيل ({mode}) script={e['script_rel']} ===")

        ok, warn = install_requirements([cwd, os.path.dirname(cwd), wd], key, owner)
        if warn:
            tsend(owner, "⚠️ <b>هذي المكتبات فشل تثبيتها (راح أكمل تشغيل الملف وأبلغك اذا سبّبت خطأ):</b>\n<pre>"
                  + html.escape(warn[-1500:]) + "</pre>")
        ok, failed = ensure_known_dependencies([script], key, owner)
        if not ok:
            send_with_emoji(owner, "فشل تثبيت بعض المكتبات: " + html.escape(", ".join(failed)), E['cross'])
            return False

        env = os.environ.copy()
        env.pop('BOT_TOKEN', None)  # لا نمرر توكن الاستضافة للملفات المرفوعة
        env['PYTHONUNBUFFERED'] = '1'
        # ضبط الذاكرة لملفات الحماية الثقيلة (nudenet/onnx/opencv) بدون ما نغيّر كود البوت
        env.setdefault('MALLOC_ARENA_MAX', '2')
        env.setdefault('MALLOC_TRIM_THRESHOLD_', '131072')
        env.setdefault('MALLOC_MMAP_THRESHOLD_', '131072')
        env.setdefault('OMP_NUM_THREADS', '1')
        env.setdefault('OPENBLAS_NUM_THREADS', '1')
        env.setdefault('MKL_NUM_THREADS', '1')
        env.setdefault('ORT_DISABLE_ALL_SPINNING', '1')
        env.setdefault('PYTHONMALLOC', 'malloc')
        env.setdefault('REDIS_URL', 'redis://127.0.0.1:6379')
        ff = ensure_ffmpeg()
        if ff:
            env['PATH'] = ff + os.pathsep + env.get('PATH', '')
        try:
            needs_redis = 'redis' in _extract_import_modules(find_py_files(cwd))
        except Exception:
            needs_redis = False
        if needs_redis:
            rok, rerr = ensure_redis(env['REDIS_URL'])
            if not rok:
                send_with_emoji(owner, "فشل تشغيل Redis: " + html.escape(rerr), E['cross'])
                return False

        if HAVE_PTY:
            master, slave = pty.openpty()
            try:
                attrs = termios.tcgetattr(slave)
                attrs[3] &= ~termios.ECHO   # لا يظهر الكود/الباسورد المُدخل في السجل
                termios.tcsetattr(slave, termios.TCSANOW, attrs)
            except Exception:
                pass
            p = subprocess.Popen([sys.executable, "-u", script], cwd=cwd, stdin=slave, stdout=slave,
                                 stderr=slave, env=env, start_new_session=True, close_fds=True)
            try:
                os.close(slave)
            except Exception:
                pass
            p._pty_master = master
        else:
            p = subprocess.Popen([sys.executable, "-u", script], cwd=cwd, stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                 bufsize=1, env=env)
        p._manual_stop = False
        with reg_lock:
            procs[key] = p
            e['want_running'] = True
            if reset_expiry and not is_admin(owner):
                e['expires'] = time.time() + RENEWAL_HOURS * 3600
            save_registry()
        flog(key, f"pid={p.pid}")
        threading.Thread(target=_monitor, args=(p, key), daemon=True, name=f"mon-{key}").start()

        if mode == 'resume':
            tsend(owner, f'♻️ تمت إعادة تشغيل <code>{html.escape(name)}</code> تلقائياً بعد إعادة تشغيل الاستضافة.')
        elif mode == 'auto':
            tsend(owner, f'🔄 تمت إعادة تشغيل <code>{html.escape(name)}</code> تلقائياً بعد الانهيار.')
        elif not is_admin(owner):
            tsend(owner, f'{ce("check")} تم تشغيل الملف <code>{html.escape(name)}</code>\n'
                         f'{ce("settings")} مدة التشغيل: {RENEWAL_HOURS} ساعات\n'
                         f'{ce("warning")} بعد انتهاء المدة سيتم حذف الملف تلقائياً.')
        else:
            send_with_emoji(owner, f"✅ تم تشغيل الملف <code>{html.escape(name)}</code> بنجاح.", E['check'])
        return True
    except Exception as ex:
        log_exc(f'start_file {key}')
        flog(key, f"فشل التشغيل: {ex!r}")
        send_with_emoji(owner, f"فشل في تشغيل الملف: {html.escape(str(ex))}", E['cross'])
        return False
    finally:
        lk.release()


def delete_file(key):
    stop_file(key, user_stop=True)
    time.sleep(0.5)
    shutil.rmtree(get_work_dir(key), ignore_errors=True)
    with reg_lock:
        registry.pop(key, None)
        save_registry()
    try:
        os.remove(log_path(key))
    except Exception:
        pass
    procs.pop(key, None)
    last_out.pop(key, None)


# ======================= التعافي بعد إعادة تشغيل الاستضافة ======================= #
def find_orphans():
    """عمليات قديمة ما زالت شغالة وcwd لها داخل uploaded_files/work_*"""
    res = {}
    if not os.path.isdir('/proc'):
        return res
    base = os.path.realpath(uploaded_files_dir) + os.sep
    me = os.getpid()
    for pid in os.listdir('/proc'):
        if not pid.isdigit() or int(pid) == me:
            continue
        try:
            cwd = os.readlink(f'/proc/{pid}/cwd')
        except Exception:
            continue
        if cwd.startswith(base):
            top = cwd[len(base):].split(os.sep)[0]
            if top.startswith('work_'):
                res.setdefault(top[5:], []).append(int(pid))
    return res


def kill_orphans(orphans):
    pids = [p for lst in orphans.values() for p in lst]
    for p in pids:
        try:
            os.kill(p, signal.SIGTERM)
        except Exception:
            pass
    if pids:
        time.sleep(4)
    for p in pids:
        try:
            os.kill(p, signal.SIGKILL)
        except Exception:
            pass


def migrate_old(alive_keys):
    old_owner, old_exp = {}, {}
    if os.path.exists(OLD_EXPIRY_FILE):
        try:
            with open(OLD_EXPIRY_FILE) as f:
                for uid, d in json.load(f).items():
                    for k, ts in d.items():
                        old_owner[k] = int(uid)
                        old_exp[k] = ts
        except Exception:
            log_exc('read old expiry')
    added = 0
    for d in sorted(os.listdir(uploaded_files_dir)):
        if not d.startswith('work_'):
            continue
        key = d[5:]
        wd = os.path.join(uploaded_files_dir, d)
        if key in registry or not os.path.isdir(wd):
            continue
        try:
            top = os.listdir(wd)
            zips = [x for x in top if x.lower().endswith('.zip')]
            pys = [x for x in top if x.lower().endswith('.py')]
            if zips:
                name = zips[0]
                folder = os.path.join(wd, name + '_folder')
                if not os.path.isdir(folder):
                    continue
                root = find_zip_root(folder)
                entry = detect_entry_file(root)
                if not entry:
                    continue
                script_rel = os.path.relpath(os.path.join(root, entry), wd)
                kind = 'zip'
            elif pys:
                name = pys[0]
                script_rel = name
                kind = 'py'
            else:
                continue
        except Exception:
            log_exc(f'migrate {d}')
            continue
        owner = old_owner.get(key, ADMIN_ID)
        registry[key] = {
            'owner': owner, 'name': name, 'kind': kind, 'script_rel': script_rel,
            'archive_rel': name, 'want_running': key in alive_keys,
            'expires': old_exp.get(key) if owner != ADMIN_ID else None,
            'created': time.time(), 'restarts': [],
        }
        added += 1
    if added:
        log.info("migrated %d old files", added)
        save_registry()


def resume_all():
    keys = [k for k, e in list(registry.items()) if e.get('want_running')]
    log.info("resuming %d files", len(keys))
    for k in keys:
        try:
            start_file(k, mode='resume')
        except Exception:
            log_exc(f'resume {k}')
        time.sleep(2)  # لتفادي ضغط الرام لحظة الإقلاع
    if keys:
        tsend(ADMIN_ID, f"♻️ تم استرجاع {len(keys)} ملف بعد إعادة تشغيل الاستضافة.")


# ======================= انتهاء الصلاحية ======================= #
def check_expired_files():
    while True:
        try:
            now = time.time()
            for key, e in list(registry.items()):
                exp = e.get('expires')
                if not exp or now < exp or is_admin(e['owner']):
                    continue
                owner, name = e['owner'], e['name']
                delete_file(key)
                m = types.InlineKeyboardMarkup()
                m.add(btn("رفع ملف جديد", callback_data='upload', emoji_key='python', style="success"))
                tsend(owner, f'{ce("settings")} <b>انتهى وقت تشغيل الملف وتم حذفه.</b>\n\n'
                             f'📁 <code>{html.escape(name)}</code>\n'
                             f'{ce("warning")} انتهت مدة التشغيل ({RENEWAL_HOURS} ساعات).\n\n'
                             f'{ce("sparkles")} إذا كنت تريد الاستمرار، يرجى رفع الملف من جديد.', m)
                tsend(ADMIN_ID, f'{ce("warning")} <b>انتهى وقت ملف وتم حذفه:</b>\n\n'
                                f'{ce("people")} المستخدم: <code>{owner}</code>\n'
                                f'{ce("python")} الملف: <code>{html.escape(name)}</code>')
        except Exception:
            log_exc('check_expired_files')
        time.sleep(60)


# ======================= إدخال المستخدم للملف ======================= #
def _send_process_input(message):
    chat_id = message.chat.id
    with waiting_lock:
        match = [(k, v) for k, v in waiting_input.items() if v[0] == chat_id]
    if not match:
        return False
    key, (owner, kind, line) = match[0]
    proc = procs.get(key)
    if not proc or proc.poll() is not None:
        with waiting_lock:
            waiting_input.pop(key, None)
        tsend(chat_id, "❌ الملف توقف قبل استلام الإدخال.")
        return True
    value = (message.text or '').strip()
    if value.lower() in ('الغاء', 'إلغاء', '/cancel'):
        proc._manual_stop = True
        kill_tree(proc)
        with waiting_lock:
            waiting_input.pop(key, None)
        flog(key, "المستخدم ألغى الإدخال فأُوقف الملف")
        tsend(chat_id, "❌ تم إلغاء تسجيل الدخول للملف.")
        return True
    try:
        m = getattr(proc, '_pty_master', None)
        if m is not None:
            os.write(m, (value + '\n').encode('utf-8', errors='replace'))
        elif proc.stdin:
            proc.stdin.write(value + '\n')
            proc.stdin.flush()
        else:
            return False
        flog(key, f"تم إرسال إدخال المستخدم ({kind}) [مخفي]")
        with waiting_lock:
            waiting_input.pop(key, None)
        tsend(chat_id, "✅ تم إرسال الإدخال للملف بنجاح.")
    except Exception as ex:
        log_exc('send input')
        with waiting_lock:
            waiting_input.pop(key, None)
        tsend(chat_id, f"❌ تعذر إرسال الإدخال: {html.escape(str(ex))}")
    return True


# ======================= القوائم ======================= #
def show_main_menu(chat_id, user):
    m = types.InlineKeyboardMarkup(row_width=2)
    m.add(btn("التحكم في الحماية", callback_data='protection_control', emoji_key='settings', style="primary"),
          btn("رفع ملف PY / ZIP", callback_data='upload', emoji_key='python', style="success"))
    m.add(btn("الملفات المرفوعة", callback_data='uploaded_files_list', emoji_key='pencil', style="primary"),
          btn("سرعة البوت", callback_data='speed', emoji_key='fire', style="primary"))
    m.add(btn("فتاة المحاور", callback_data='support_girl', emoji_key='sparkles', style="primary"),
          btn("حول البوت", callback_data='about_bot', emoji_key='bulb', style="primary"))
    m.add(btn("تثبيت مكتبة", callback_data='download_lib', emoji_key='gem', style="success"),
          btn("الدعم الفني", callback_data='tech_support', emoji_key='bell', style="primary"))
    if is_admin(user.id):
        m.add(btn("إدارة المستخدمين", callback_data='manage_users', emoji_key='people', style="primary"),
              btn("لوحة التحكم بالأدمن", callback_data='bot_control', emoji_key='crown', style="primary"))
    text = (f'مرحباً بك في منصة Python Hosting {ce("python")}\n\n'
            f'{ce("sparkles")} مرحباً، {html.escape(user.first_name or "مستخدم")}!\n'
            f'اختر الخدمة المطلوبة من الأزرار أدناه:')
    tsend(chat_id, text, m)


@bot.message_handler(commands=['start'])
def start_cmd(message):
    save_chat_id(message.chat.id)
    uid = message.from_user.id
    if not bot_running and not is_admin(uid):
        tsend(message.chat.id, f'{ce("settings")} <b>البوت في صيانة حالياً</b>\n\nيرجى المحاولة لاحقاً.')
        return
    if message.from_user.username in banned_users or uid in banned_users:
        send_with_emoji(message.chat.id, "تم حظرك من البوت.", E['warning'])
        return
    if is_approved_user(uid):
        show_main_menu(message.chat.id, message.from_user)
    elif uid in pending_requests:
        send_waiting_message(message.chat.id)
    else:
        info = {'first_name': message.from_user.first_name,
                'username': message.from_user.username or 'غير متوفر'}
        request_approval(uid, info)
        send_waiting_message(message.chat.id)


def request_approval(user_id, info):
    pending_requests[user_id] = info
    m = types.InlineKeyboardMarkup()
    m.add(btn("رفض المستخدم", callback_data=f'reject_{user_id}', emoji_key='cross', style="danger"),
          btn("قبول المستخدم", callback_data=f'approve_{user_id}', emoji_key='check', style="success"))
    tsend(ADMIN_ID,
          f'{ce("bell")} <b>طلب اشتراك جديد:</b>\n\n'
          f'{ce("people")} الاسم: {html.escape(info["first_name"] or "")}\n'
          f'{ce("chart")} ID: <code>{user_id}</code>\n'
          f'{ce("link")} اليوزر: @{html.escape(info.get("username", "غير متوفر"))}\n'
          f'{ce("settings")} الوقت: {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}\n\n'
          f'{ce("sparkles")} اختر الإجراء المناسب:', m)


def send_waiting_message(chat_id):
    m = types.InlineKeyboardMarkup()
    m.add(btn("التواصل مع الدعم", callback_data='online_support', emoji_key='bell', style="primary"))
    tsend(chat_id, f'{ce("settings")} <b>تم إرسال طلب اشتراكك إلى الأدمن.</b>\n'
                   f'يرجى الانتظار حتى يتم الموافقة على طلبك.\n\n'
                   f'{ce("bell")} للتواصل مع الدعم اضغط على الزر أدناه:', m)


# ======================= أوامر الأدمن: السجلات والحالة ======================= #
def _send_file(chat_id, path, caption, visible):
    try:
        if not os.path.isfile(path) or os.path.getsize(path) == 0:
            tsend(chat_id, "📭 السجل فارغ حالياً.")
            return
        send_path = path
        if os.path.getsize(path) > 45 * 1024 * 1024:
            send_path = path + '.tail'
            with open(path, 'rb') as f:
                f.seek(-5 * 1024 * 1024, os.SEEK_END)
                data = f.read()
            with open(send_path, 'wb') as f:
                f.write(data)
        with open(send_path, 'rb') as f:
            bot.send_document(chat_id, f, visible_file_name=visible, caption=caption)
    except Exception as ex:
        log_exc('send_file')
        tsend(chat_id, f"❌ تعذر إرسال الملف: {html.escape(str(ex))}")


@bot.message_handler(commands=['logs'])
def logs_cmd(message):
    if not is_admin(message.from_user.id):
        return
    _send_file(message.chat.id, os.path.join(LOG_DIR, 'host_events.log'), "سجل أحداث الاستضافة", "host_events.log")


@bot.message_handler(commands=['status'])
def status_cmd(message):
    if not is_admin(message.from_user.id):
        return
    lines = [f"🖥️ {mem_text() or 'لا تتوفر معلومات الذاكرة'}", ""]
    n = 0
    for key, e in registry.items():
        p = procs.get(key)
        if p and p.poll() is None:
            n += 1
            rss = group_rss_mb(p.pid)
            lines.append(f"▶️ {e['name']} | owner {e['owner']} | pid {p.pid} | {rss if rss is not None else '?'}MB")
    lines.insert(1, f"الملفات الشغالة: {n} من {len(registry)}")
    tsend(message.chat.id, "<pre>" + html.escape("\n".join(lines)) + "</pre>")


# ======================= أزرار عامة ======================= #
@bot.callback_query_handler(func=lambda c: c.data == 'support_girl')
def support_girl_cb(call):
    answer(call)
    if not is_approved_user(call.from_user.id):
        return
    m = types.InlineKeyboardMarkup()
    m.add(btn("رجوع", callback_data='back_to_main', emoji_key='arrow', style="primary"))
    tsend(call.message.chat.id, f'{ce("sparkles")} <b>فتاة المحاور</b>\n\n{ce("people")} أهلاً بك! يمكنك الاستفسار عن كيفية رفع البوتات وتحديثها أو حل المشاكل البرمجية الشائعة.', m)


@bot.callback_query_handler(func=lambda c: c.data == 'tech_support')
def tech_support_cb(call):
    answer(call)
    if not is_approved_user(call.from_user.id):
        return
    m = types.InlineKeyboardMarkup(row_width=1)
    m.add(btn("راسل المسؤول", url="https://t.me/ew1t_7", emoji_key='people', style="primary"),
          btn("قناة المساعدة", url="https://t.me/M_6FW", emoji_key='link', style="primary"),
          btn("رجوع", callback_data='back_to_main', emoji_key='arrow', style="primary"))
    tsend(call.message.chat.id,
          f'{ce("bell")} <b>الدعم الفني والخدمات</b>\n\n'
          f'{ce("people")} للتواصل المباشر مع الإدارة: <a href="https://t.me/ew1t_7">@ew1t_7</a>\n'
          f'{ce("link")} القناة الرسمية: <a href="https://t.me/M_6FW">@M_6FW</a>', m)


@bot.callback_query_handler(func=lambda c: c.data == 'speed')
def speed_cb(call):
    answer(call, "⏳ جاري القياس...")
    if not is_approved_user(call.from_user.id):
        return
    t0 = time.time()
    try:
        bot.get_me()
    except Exception:
        pass
    api_ms = (time.time() - t0) * 1000
    running = sum(1 for k in registry if is_running(k))
    grade = "ممتازة" if api_ms < 150 else "جيدة" if api_ms < 400 else "بطيئة"
    tsend(call.message.chat.id,
          f'{ce("fire")} <b>سرعة البوت الحالية:</b>\n\n'
          f'{ce("chart")} زمن استجابة تيليجرام: <code>{api_ms:.0f} ms</code>\n'
          f'{ce("settings")} الملفات الشغالة: <code>{running}</code>\n'
          f'{ce("trophy")} التقييم: <b>{grade}</b>\n\n<i>{datetime.now().strftime("%I:%M %p")}</i>')


@bot.callback_query_handler(func=lambda c: c.data == 'upload')
def upload_cb(call):
    answer(call, "📥 جاري الإعداد...")
    if not is_approved_user(call.from_user.id) or not bot_running:
        return
    m = types.InlineKeyboardMarkup()
    m.add(btn("إلغاء", callback_data='back_to_main', emoji_key='cross', style="danger"))
    tsend(call.message.chat.id,
          f'{ce("python")} <b>قم بإرسال ملف البوت بصيغة (.py) أو أرشيف (.zip) الآن:</b>\n\n'
          f'{ce("settings")} - ملف .py: سيتم تشغيله مباشرة.\n'
          f'{ce("settings")} - ملف .zip: سيتم فكه والبحث عن ملف تشغيل تلقائياً.', m)


@bot.callback_query_handler(func=lambda c: c.data == 'noop')
def noop_cb(call):
    answer(call)


@bot.callback_query_handler(func=lambda c: c.data == 'back_to_main')
def back_to_main(call):
    answer(call, "العودة")
    show_main_menu(call.message.chat.id, call.from_user)


@bot.callback_query_handler(func=lambda c: c.data == 'about_bot')
def about_cb(call):
    answer(call)
    m = types.InlineKeyboardMarkup()
    m.add(btn("رجوع", callback_data='back_to_main', emoji_key='arrow', style="primary"))
    tsend(call.message.chat.id, f'{ce("bulb")} <b>حول البوت:</b>\n\n{ce("sparkles")} منصة لرفع واستضافة ملفات بايثون (PY / ZIP) وتعديل مكتباتها والتحكم بها بسهولة.', m)


@bot.callback_query_handler(func=lambda c: c.data == 'online_support')
def online_support(call):
    answer(call, "جارٍ الإرسال...")
    tsend(ADMIN_ID, f"📞 طلب دعم:\n\n👤 {html.escape(call.from_user.first_name or '')}\n🆔 {call.from_user.id}")
    send_with_emoji(call.message.chat.id, "تم الإرسال", E['check'])


# ======================= الملفات المرفوعة ======================= #
def user_keys(uid):
    with reg_lock:
        items = [(k, e) for k, e in registry.items() if e['owner'] == uid or is_admin(uid)]
    items.sort(key=lambda kv: kv[1].get('created', 0))
    return items


@bot.callback_query_handler(func=lambda c: c.data == 'uploaded_files_list')
def uploaded_files_list(call):
    answer(call)
    try:
        uid = call.from_user.id
        if not is_approved_user(uid):
            return
        m = types.InlineKeyboardMarkup(row_width=1)
        items = user_keys(uid)
        if items:
            for key, e in items:
                run = is_running(key)
                info = ""
                if run and e.get('expires'):
                    info = f" | ⏰ {format_remaining_time(e['expires'] - time.time())}"
                nm = e['name'] if len(e['name']) <= 26 else e['name'][:23] + "..."
                tag = f"[{e['owner']}] " if e['owner'] != uid else ""
                m.add(btn(f"{tag}{nm} ({'يعمل' if run else 'متوقف'}{info})", callback_data=f'fa:menu:{key}',
                          emoji_key='python', style="primary"))
        else:
            m.add(btn("لا توجد ملفات", callback_data='noop', emoji_key='cross', style="danger"))
        m.add(btn("رجوع", callback_data='back_to_main', emoji_key='arrow', style="primary"))
        tsend(call.message.chat.id, f'{ce("chart")} <b>قائمة الملفات المرفوعة بك:</b>\n\n{ce("sparkles")} اضغط على اسم الملف للتحكم به:', m)
    except Exception:
        log_exc('uploaded_files_list')


def file_menu(call, key):
    e = registry.get(key)
    if not e:
        tsend(call.message.chat.id, "❌ الملف غير موجود.")
        return
    run = is_running(key)
    extra = ""
    if run:
        if e.get('expires'):
            extra += f"\n{ce('settings')} الوقت المتبقي: <b>{format_remaining_time(e['expires'] - time.time())}</b>"
        rss = group_rss_mb(procs[key].pid)
        if rss is not None:
            extra += f"\n💾 الذاكرة: <b>{rss} MB</b>"
    m = types.InlineKeyboardMarkup(row_width=2)
    if run:
        m.add(btn("إعادة تشغيل", callback_data=f'fa:restart:{key}', emoji_key='fire', style="primary"),
              btn("إيقاف", callback_data=f'fa:stop:{key}', emoji_key='cross', style="danger"))
    else:
        m.add(btn("تشغيل", callback_data=f'fa:start:{key}', emoji_key='check', style="success"))
    m.add(btn("السجل", callback_data=f'fa:log:{key}', emoji_key='chart', style="primary"),
          btn("تحميل الملف", callback_data=f'fa:download:{key}', emoji_key='pencil', style="primary"))
    m.add(btn("حذف الجلسة", callback_data=f'fa:delsession:{key}', emoji_key='warning', style="danger"),
          btn("حذف", callback_data=f'fa:delete:{key}', emoji_key='warning', style="danger"))
    m.add(btn("رجوع", callback_data='uploaded_files_list', emoji_key='arrow', style="primary"))
    text = (f'{ce("python")} <b>التحكم بالملف:</b>\n\n'
            f'{ce("chart")} الاسم: <code>{html.escape(e["name"])}</code>\n'
            f'{ce("settings")} الحالة: <b>{"يعمل" if run else "متوقف"}</b>{extra}\n\n'
            f'💡 إذا ما طلب منك رقم/كود، اضغط "حذف الجلسة" ثم "تشغيل".\n'
            f'📜 "السجل" يرسل لك سجل الملف الكامل بالأخطاء.')
    tedit(call.message, text, m)


@bot.callback_query_handler(func=lambda c: c.data.startswith('fa:'))
def file_action(call):
    try:
        _, action, key = call.data.split(':', 2)
        uid = call.from_user.id
        e = registry.get(key)
        if not e or not is_approved_user(uid) or (e['owner'] != uid and not is_admin(uid)):
            answer(call, "❌ الملف غير موجود")
            return
        chat_id = call.message.chat.id
        if action == 'menu':
            answer(call)
            file_menu(call, key)
        elif action == 'start':
            answer(call, "▶️ جاري التشغيل...")
            start_file(key, reset_expiry=True)
            file_menu(call, key)
        elif action == 'restart':
            answer(call, "🔄 جاري إعادة التشغيل...")
            stop_file(key, user_stop=False)
            time.sleep(1)
            start_file(key, reset_expiry=True)
            file_menu(call, key)
        elif action == 'stop':
            answer(call, "⏹️ جاري الإيقاف...")
            stop_file(key, user_stop=True)
            file_menu(call, key)
        elif action == 'delete':
            answer(call, "🗑️ جاري الحذف...")
            delete_file(key)
            uploaded_files_list(call)
        elif action == 'delsession':
            answer(call, "⏳ جاري الحذف...")
            stop_file(key, user_stop=True)
            deleted = []
            for root, _, files in os.walk(get_work_dir(key)):
                for f in files:
                    if f.endswith('.session') or f.endswith('.session-journal'):
                        try:
                            os.remove(os.path.join(root, f))
                            deleted.append(f)
                        except Exception as ex:
                            log.warning("del session %s: %s", f, ex)
            flog(key, f"حذف الجلسة: {deleted}")
            if deleted:
                tsend(chat_id, "✅ <b>تم حذف ملفات الجلسة:</b>\n\n" + "\n".join(f"• <code>{html.escape(f)}</code>" for f in deleted) +
                      "\n\n📱 اضغط <b>تشغيل</b> وسيطلب الملف الرقم والكود من جديد.")
            else:
                tsend(chat_id, "⚠️ ما لقيت أي ملف جلسة داخل هذا الملف.")
            file_menu(call, key)
        elif action == 'log':
            answer(call, "📜 جاري الإرسال...")
            _send_file(chat_id, log_path(key), f"سجل {e['name']}", f"{e['name']}.log")
        elif action == 'download':
            answer(call, "📥 جاري الإرسال...")
            wd = get_work_dir(key)
            path = os.path.join(wd, e.get('archive_rel') or e['script_rel'])
            if not os.path.isfile(path):
                tsend(chat_id, "❌ الملف الأصلي غير موجود.")
            else:
                with open(path, 'rb') as f:
                    bot.send_document(chat_id, f, visible_file_name=e['name'], caption=f"📥 {e['name']}")
        else:
            answer(call)
    except Exception:
        log_exc('file_action')
        answer(call, "❌ حدث خطأ (انظر السجل)")


# ======================= تثبيت مكتبة ======================= #
@bot.callback_query_handler(func=lambda c: c.data == 'download_lib')
def download_lib(call):
    answer(call)
    if not is_approved_user(call.from_user.id):
        return
    waiting_for_library.add(call.from_user.id)
    m = types.InlineKeyboardMarkup()
    m.add(btn("إلغاء", callback_data='cancel_library', emoji_key='cross', style="danger"))
    tsend(call.message.chat.id, f'{ce("gem")} <b>أرسل اسم المكتبة المراد تثبيتها (مثال: requests):</b>', m)


@bot.callback_query_handler(func=lambda c: c.data == 'cancel_library')
def cancel_library(call):
    answer(call, "❌ تم الإلغاء")
    waiting_for_library.discard(call.from_user.id)
    show_main_menu(call.message.chat.id, call.from_user)


@bot.message_handler(func=lambda m: any(v[0] == m.chat.id for v in list(waiting_input.values())),
                     content_types=['text'])
def handle_running_file_input(message):
    _send_process_input(message)


@bot.message_handler(func=lambda m: m.from_user.id in waiting_for_library, content_types=['text'])
def install_library_step(message):
    waiting_for_library.discard(message.from_user.id)
    lib = message.text.strip()
    if not re.match(r'^[a-zA-Z0-9_\-\.]+$', lib):
        send_with_emoji(message.chat.id, "اسم المكتبة غير صالح.", E['cross'])
        return
    tsend(message.chat.id, f'{ce("settings")} جاري تثبيت <code>{html.escape(lib)}</code>...')
    try:
        r = subprocess.run([sys.executable, "-m", "pip", "install", lib], capture_output=True, text=True, timeout=300)
        log.info("pip install %s -> %s", lib, r.returncode)
        if r.returncode == 0:
            tsend(message.chat.id, f'{ce("check")} تم تثبيت <code>{html.escape(lib)}</code> بنجاح.')
        else:
            tsend(message.chat.id, f'{ce("cross")} فشل في تثبيت <code>{html.escape(lib)}</code>\n\n<pre>{html.escape((r.stderr or "خطأ غير معروف")[-500:])}</pre>')
    except subprocess.TimeoutExpired:
        send_with_emoji(message.chat.id, "انتهت مهلة التثبيت.", E['warning'])
    except Exception as ex:
        log_exc('install lib')
        send_with_emoji(message.chat.id, f"خطأ: {html.escape(str(ex))}", E['cross'])


# ======================= الحماية (أدمن) ======================= #
@bot.callback_query_handler(func=lambda c: c.data == 'protection_control')
def protection_control(call):
    answer(call)
    if not is_admin(call.from_user.id):
        return
    m = types.InlineKeyboardMarkup(row_width=1)
    if protection_enabled:
        m.add(btn("تعطيل الحماية", callback_data='disable_protection', emoji_key='cross', style="danger"))
    else:
        m.add(btn("تفعيل الحماية", callback_data='enable_protection', emoji_key='check', style="success"))
    m.add(btn("تغيير مستوى الفحص", callback_data='change_level', emoji_key='settings', style="primary"),
          btn("رجوع", callback_data='back_to_main', emoji_key='arrow', style="primary"))
    tedit(call.message, f'{ce("settings")} <b>إعدادات الحماية والأمان</b>\n\n'
                        f'{ce("check")} حالة الحماية: {"نظام الحماية مفعل" if protection_enabled else "نظام الحماية معطل"}\n'
                        f'{ce("chart")} مستوى الفحص: <code>{protection_level}</code>', m)


@bot.callback_query_handler(func=lambda c: c.data == 'change_level')
def change_level(call):
    answer(call)
    if not is_admin(call.from_user.id):
        return
    m = types.InlineKeyboardMarkup(row_width=3)
    m.add(btn("منخفض", callback_data='set_level_low', emoji_key='1', style="primary"),
          btn("متوسط", callback_data='set_level_medium', emoji_key='2', style="primary"),
          btn("عالي", callback_data='set_level_high', emoji_key='3', style="primary"))
    m.add(btn("رجوع", callback_data='protection_control', emoji_key='arrow', style="primary"))
    tedit(call.message, f'{ce("settings")} <b>اختر مستوى الفحص:</b>\n\n{ce("1")} منخفض: فحص أساسي\n{ce("2")} متوسط: فحص متوازن\n{ce("3")} عالي: فحص صارم جداً', m)


@bot.callback_query_handler(func=lambda c: c.data.startswith('set_level_'))
def set_level(call):
    global protection_level
    answer(call)
    if not is_admin(call.from_user.id):
        return
    protection_level = call.data.replace('set_level_', '')
    protection_control(call)


@bot.callback_query_handler(func=lambda c: c.data in ('enable_protection', 'disable_protection'))
def toggle_protection(call):
    global protection_enabled
    answer(call)
    if not is_admin(call.from_user.id):
        return
    protection_enabled = call.data == 'enable_protection'
    protection_control(call)


# ======================= لوحة الأدمن ======================= #
@bot.callback_query_handler(func=lambda c: c.data == 'bot_control')
def bot_control_cb(call):
    answer(call)
    if not is_admin(call.from_user.id):
        return
    m = types.InlineKeyboardMarkup(row_width=2)
    m.add(btn("رفع مشرف جديد", callback_data='promote_user', emoji_key='crown', style="success"),
          btn("تنزيل مشرف", callback_data='demote_user', emoji_key='cross', style="danger"))
    m.add(btn("حظر عضو", callback_data='ban_user', emoji_key='warning', style="danger"),
          btn("إلغاء حظر عضو", callback_data='unban_user', emoji_key='check', style="success"))
    if bot_running:
        m.add(btn("إيقاف البوت مؤقتاً", callback_data='stop_bot_main', emoji_key='cross', style="danger"))
    else:
        m.add(btn("تشغيل البوت", callback_data='start_bot_main', emoji_key='fire', style="success"))
    m.add(btn("نسخة احتياطية الآن", callback_data='backup_now', emoji_key='gem', style="success"))
    m.add(btn("رجوع", callback_data='back_to_main', emoji_key='arrow', style="primary"))
    running = sum(1 for k in registry if is_running(k))
    tedit(call.message,
          f'{ce("crown")} <b>لوحة تحكم الإدارة العليا</b>\n\n'
          f'{ce("crown")} عدد المشرفين: {len(admins)}\n'
          f'{ce("people")} الأعضاء المفعلين: {len(approved_users)}\n'
          f'{ce("settings")} الطلبات المعلقة: {len(pending_requests)}\n'
          f'{ce("warning")} المحظورين: {len(banned_users)}\n'
          f'{ce("python")} الملفات الشغالة: {running} من {len(registry)}\n'
          f'{ce("fire")} حالة البوت: {"يعمل" if bot_running else "متوقف"}\n\n'
          f'/logs سجل الاستضافة  |  /status الذاكرة والعمليات', m)


@bot.callback_query_handler(func=lambda c: c.data in ('stop_bot_main', 'start_bot_main'))
def toggle_bot(call):
    global bot_running
    answer(call)
    if not is_admin(call.from_user.id):
        return
    bot_running = call.data == 'start_bot_main'
    bot_control_cb(call)


def _ask_id(call, prompt, handler):
    answer(call)
    if not is_admin(call.from_user.id):
        return
    msg = bot.send_message(call.message.chat.id, prompt)
    bot.register_next_step_handler(msg, handler)


@bot.callback_query_handler(func=lambda c: c.data == 'promote_user')
def promote_prompt(call):
    _ask_id(call, "👑 أرسل ID المستخدم الذي تريد رفعه مشرفاً:", process_promote)


def process_promote(message):
    try:
        uid = int(message.text.strip())
        if uid not in approved_users:
            send_with_emoji(message.chat.id, "المستخدم غير موجود في القائمة المعتمدة.", E['cross'])
            return
        admins.add(uid)
        save_state()
        send_with_emoji(message.chat.id, f"تم رفع المستخدم {uid} كمشرف.", E['crown'])
    except ValueError:
        send_with_emoji(message.chat.id, "ID غير صالح.", E['cross'])


@bot.callback_query_handler(func=lambda c: c.data == 'demote_user')
def demote_prompt(call):
    _ask_id(call, "❌ أرسل ID المشرف الذي تريد تنزيله:", process_demote)


def process_demote(message):
    try:
        uid = int(message.text.strip())
        if uid == ADMIN_ID:
            send_with_emoji(message.chat.id, "لا يمكن تنزيل الأدمن الأساسي.", E['cross'])
        elif uid in admins:
            admins.discard(uid)
            save_state()
            send_with_emoji(message.chat.id, f"تم تنزيل المستخدم {uid} من المشرفين.", E['check'])
        else:
            send_with_emoji(message.chat.id, "المستخدم ليس مشرفاً.", E['warning'])
    except ValueError:
        send_with_emoji(message.chat.id, "ID غير صالح.", E['cross'])


@bot.callback_query_handler(func=lambda c: c.data == 'ban_user')
def ban_prompt(call):
    _ask_id(call, "⚠️ أرسل يوزر المستخدم الذي تريد حظره (مثل @username):", process_ban)


def process_ban(message):
    u = message.text.strip().replace('@', '')
    banned_users.add(u)
    save_state()
    send_with_emoji(message.chat.id, f"تم حظر المستخدم @{html.escape(u)}", E['check'])


@bot.callback_query_handler(func=lambda c: c.data == 'unban_user')
def unban_prompt(call):
    _ask_id(call, "✅ أرسل يوزر المستخدم الذي تريد إلغاء حظره:", process_unban)


def process_unban(message):
    u = message.text.strip().replace('@', '')
    if u in banned_users:
        banned_users.discard(u)
        save_state()
        send_with_emoji(message.chat.id, f"تم إلغاء حظر @{html.escape(u)}", E['check'])
    else:
        send_with_emoji(message.chat.id, f"المستخدم @{html.escape(u)} غير محظور.", E['warning'])


@bot.callback_query_handler(func=lambda c: c.data == 'manage_users')
def manage_users(call):
    answer(call)
    if not is_admin(call.from_user.id):
        return
    m = types.InlineKeyboardMarkup(row_width=2)
    if pending_requests:
        for uid, info in list(pending_requests.items()):
            nm = info.get("first_name") or "مستخدم"
            m.add(btn(f"رفض {nm}", callback_data=f'reject_{uid}', emoji_key='cross', style="danger"),
                  btn(f"قبول {nm}", callback_data=f'approve_{uid}', emoji_key='check', style="success"))
    else:
        m.add(btn("لا توجد طلبات حالياً", callback_data='noop', emoji_key='cross', style="danger"))
    m.add(btn("رجوع", callback_data='back_to_main', emoji_key='arrow', style="primary"))
    tsend(call.message.chat.id,
          f'{ce("people")} <b>إدارة طلبات الرفع والتجديد:</b>\n\n'
          f'{ce("check")} عدد المفعلين حالياً: <b>{len(approved_users)}</b>\n'
          f'{ce("bell")} طلبات الانتظار: <b>{len(pending_requests)}</b>\n\n'
          f'{ce("sparkles")} اختر الإجراء المناسب من الأزرار أدناه:', m)


@bot.callback_query_handler(func=lambda c: c.data.startswith('approve_'))
def approve_user(call):
    answer(call, "✅ تم القبول")
    if not is_admin(call.from_user.id):
        return
    uid = int(call.data.split('_')[1])
    if uid in pending_requests:
        info = pending_requests.pop(uid)
        approved_users.add(uid)
        save_state()
        tsend(uid, f"🎉 تمت الموافقة!\n\nمرحباً {html.escape(info['first_name'] or '')}\nأرسل /start")
        tedit(call.message, f"✅ تم قبول {html.escape(info['first_name'] or '')}")


@bot.callback_query_handler(func=lambda c: c.data.startswith('reject_'))
def reject_user(call):
    answer(call, "❌ تم الرفض")
    if not is_admin(call.from_user.id):
        return
    uid = int(call.data.split('_')[1])
    if uid in pending_requests:
        info = pending_requests.pop(uid)
        tsend(uid, "❌ تم رفض طلبك.")
        tedit(call.message, f"❌ تم رفض {html.escape(info['first_name'] or '')}")


# ======================= استلام الملفات ======================= #
@bot.message_handler(content_types=['document'])
def handle_file(message):
    uid = message.from_user.id
    cid = message.chat.id
    if not is_approved_user(uid):
        send_with_emoji(cid, "تحتاج إلى موافقة الأدمن", E['cross'])
        return
    if not bot_running and not is_admin(uid):
        return
    if message.from_user.username in banned_users or uid in banned_users:
        send_with_emoji(cid, "تم حظرك", E['warning'])
        return
    key = None
    try:
        file_name = message.document.file_name or "upload.bin"
        suffix = os.path.splitext(file_name)[1].lower()
        if suffix not in ('.py', '.zip'):
            send_with_emoji(cid, "فقط ملفات .py أو .zip مسموحة", E['cross'])
            return
        info = bot.get_file(message.document.file_id)
        data = bot.download_file(info.file_path)

        key = new_key()
        display = safe_name(file_name)
        if not display.lower().endswith(suffix):
            display += suffix
        wd = get_work_dir(key)
        os.makedirs(wd, exist_ok=True)
        saved = os.path.join(wd, display)
        with open(saved, 'wb') as f:
            f.write(data)

        if suffix == '.py':
            if protection_enabled and not is_admin(uid):
                bad, why = scan_file_for_malicious_code(saved, uid)
                if bad:
                    shutil.rmtree(wd, ignore_errors=True)
                    send_with_emoji(cid, f"تم رفض الملف: {html.escape(why)}", E['warning'])
                    return
            entry = {'kind': 'py', 'script_rel': display, 'archive_rel': display}
            py_count, entry_name = 1, display
        else:
            folder = os.path.join(wd, display + "_folder")
            os.makedirs(folder, exist_ok=True)
            ok, msg = safe_extract_zip(saved, folder)
            if not ok:
                shutil.rmtree(wd, ignore_errors=True)
                send_with_emoji(cid, f"فشل: {html.escape(msg)}", E['warning'])
                return
            root = find_zip_root(folder)
            if protection_enabled and not is_admin(uid):
                bad, why = scan_folder_for_malicious(root, uid)
                if bad:
                    shutil.rmtree(wd, ignore_errors=True)
                    send_with_emoji(cid, f"تم رفض الأرشيف: {html.escape(why)}", E['warning'])
                    return
            ent = detect_entry_file(root)
            if ent is None:
                shutil.rmtree(wd, ignore_errors=True)
                send_with_emoji(cid, "لم يتم العثور على أي ملف .py داخل الأرشيف.", E['cross'])
                return
            entry = {'kind': 'zip', 'script_rel': os.path.relpath(os.path.join(root, ent), wd),
                     'archive_rel': display}
            py_count, entry_name = len(find_py_files(root)), ent

        entry.update({'owner': uid, 'name': display, 'want_running': False, 'expires': None,
                      'created': time.time(), 'restarts': []})
        with reg_lock:
            registry[key] = entry
            save_registry()
        flog(key, f"تم الرفع من {uid} ({display})")

        if suffix == '.py':
            bot.reply_to(message, f'{ce("check")} <b>تم رفع الملف بنجاح</b>\n{ce("python")} <code>{html.escape(display)}</code>', parse_mode='HTML')
        else:
            bot.reply_to(message,
                         f'{ce("check")} <b>تم فك الأرشيف بنجاح</b>\n'
                         f'{ce("python")} الأرشيف: <code>{html.escape(display)}</code>\n'
                         f'{ce("chart")} عدد ملفات .py: <b>{py_count}</b>\n'
                         f'{ce("sparkles")} ملف التشغيل المكتشف: <code>{html.escape(entry_name)}</code>\n\n'
                         f'{ce("fire")} جاري التشغيل...', parse_mode='HTML')
        start_file(key, reset_expiry=True)
    except Exception as ex:
        log_exc('handle_file')
        if key:
            flog(key, f"فشل الرفع: {ex!r}")
        send_with_emoji(cid, f"خطأ: {html.escape(str(ex))}", E['cross'])


# ======================= النسخ الاحتياطي والاستعادة (عبر تيليجرام) ======================= #
def make_backup_zip(include_archives=True):
    """نسخة من الملفات الشغالة فقط (want_running) + المستخدمين."""
    with reg_lock:
        keys = [k for k, e in registry.items() if e.get('want_running')]
        reg_copy = {k: dict(registry[k]) for k in keys}
    meta = {'time': time.time(), 'registry': reg_copy,
            'state': {'approved': sorted(approved_users), 'admins': sorted(admins),
                      'banned': sorted(banned_users)}}
    path = os.path.join(DATA_DIR, 'backup_tmp.zip')
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('meta.json', json.dumps(meta, ensure_ascii=False))
        for k in keys:
            wd = get_work_dir(k)
            e = reg_copy[k]
            arch = e.get('archive_rel')
            for root, dirs, files in os.walk(wd):
                dirs[:] = [d for d in dirs if d not in _BK_SKIP_DIRS]
                for f in files:
                    if f.endswith('.pyc'):
                        continue
                    full = os.path.join(root, f)
                    if (not include_archives and e.get('kind') == 'zip'
                            and os.path.dirname(full) == wd and f == arch):
                        continue
                    try:
                        z.write(full, 'files/' + os.path.relpath(full, uploaded_files_dir))
                    except Exception:
                        pass
    return path, len(keys)


def do_backup(manual=False):
    """يرجع (نجح؟, رسالة)."""
    if not backup_lock.acquire(blocking=False):
        return False, "نسخة احتياطية قيد التنفيذ"
    try:
        backup_dirty.clear()
        path, n = make_backup_zip(True)
        if os.path.getsize(path) > BACKUP_MAX_BYTES:
            path, n = make_backup_zip(False)
        size = os.path.getsize(path)
        if size > BACKUP_MAX_BYTES:
            log.warning("backup too large: %s bytes", size)
            if manual or not getattr(do_backup, 'warned', False):
                do_backup.warned = True
                tsend(ADMIN_ID, f"⚠️ حجم النسخة الاحتياطية ({size // 1048576}MB) أكبر من حد تيليجرام (19MB). "
                                f"قلّل حجم الملفات الشغالة (مثل النماذج/قواعد البيانات الكبيرة).")
            return False, f"الحجم كبير ({size // 1048576}MB)"
        caption = f"{BACKUP_TAG} files={n} {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
        with open(path, 'rb') as f:
            msg = bot.send_document(BACKUP_CHAT_ID, f, visible_file_name='host_backup.zip',
                                    caption=caption, disable_notification=True)
        try:
            bot.pin_chat_message(BACKUP_CHAT_ID, msg.message_id, disable_notification=True)
        except Exception as ex:
            log.warning("pin backup failed: %s", ex)
        old = last_backup_msg[0]
        last_backup_msg[0] = msg.message_id
        if old and old != msg.message_id:
            try:
                bot.delete_message(BACKUP_CHAT_ID, old)
            except Exception:
                pass
        log.info("backup done: %d running files, %d KB", n, size // 1024)
        return True, f"{n} ملف شغال، {size // 1024}KB"
    except Exception as ex:
        log_exc('do_backup')
        return False, str(ex)
    finally:
        backup_lock.release()
        try:
            os.remove(os.path.join(DATA_DIR, 'backup_tmp.zip'))
        except Exception:
            pass


def restore_backup():
    """يرجّع الملفات الناقصة من آخر نسخة مثبتة. يرجع True إذا القراءة نجحت (حتى لو ما فيه نسخة)."""
    for attempt in range(3):
        try:
            chat = bot.get_chat(BACKUP_CHAT_ID)
            pm = getattr(chat, 'pinned_message', None)
            if not pm or not getattr(pm, 'document', None) or not (pm.caption or '').startswith(BACKUP_TAG):
                log.info("no backup found in chat %s", BACKUP_CHAT_ID)
                return True
            last_backup_msg[0] = pm.message_id
            fi = bot.get_file(pm.document.file_id)
            data = bot.download_file(fi.file_path)
            tmp = os.path.join(DATA_DIR, 'restore_tmp.zip')
            with open(tmp, 'wb') as f:
                f.write(data)
            restored = []
            base = os.path.realpath(uploaded_files_dir)
            with zipfile.ZipFile(tmp) as z:
                meta = json.loads(z.read('meta.json').decode('utf-8'))
                names = z.namelist()
                for k, e in meta.get('registry', {}).items():
                    if k in registry and os.path.isdir(get_work_dir(k)):
                        continue  # موجود محلياً
                    prefix = f'files/work_{k}/'
                    for name in names:
                        if not name.startswith(prefix) or name.endswith('/'):
                            continue
                        target = os.path.realpath(os.path.join(uploaded_files_dir, name[len('files/'):]))
                        if not target.startswith(base + os.sep):
                            continue
                        os.makedirs(os.path.dirname(target), exist_ok=True)
                        with open(target, 'wb') as out:
                            out.write(z.read(name))
                    registry[k] = e
                    restored.append(k)
                st = meta.get('state', {})
                approved_users.update(int(x) for x in st.get('approved', []))
                admins.update(int(x) for x in st.get('admins', []))
                banned_users.update(st.get('banned', []))
            os.remove(tmp)
            admins.add(ADMIN_ID)
            approved_users.add(ADMIN_ID)
            if restored:
                save_registry()
                save_state()
            log.info("restored %d files from backup: %s", len(restored), restored)
            return True
        except Exception:
            log_exc(f'restore_backup attempt {attempt + 1}')
            time.sleep(5)
    return False


def backup_loop():
    last = 0.0
    while True:
        try:
            time.sleep(5)
            if not backup_enabled.is_set():
                continue
            now = time.time()
            any_running = any(e.get('want_running') for e in list(registry.values()))
            if backup_dirty.is_set() and now - last >= BACKUP_DEBOUNCE:
                do_backup()
                last = time.time()
            elif any_running and now - last >= BACKUP_INTERVAL:
                do_backup()
                last = time.time()
        except Exception:
            log_exc('backup_loop')


def _verify_backup_readable():
    try:
        pm = bot.get_chat(BACKUP_CHAT_ID).pinned_message
        return bool(pm and pm.document and (pm.caption or '').startswith(BACKUP_TAG))
    except Exception:
        return False


@bot.message_handler(commands=['backup'])
def backup_cmd(message):
    if not is_admin(message.from_user.id):
        return
    if not PERSIST:
        tsend(message.chat.id, "ℹ️ حفظ التخزين مطفي (PERSIST_STORAGE=0)، فما فيه نسخ احتياطي.")
        return
    backup_enabled.set()
    ok, info = do_backup(manual=True)
    if not ok:
        tsend(message.chat.id, f"❌ فشلت النسخة الاحتياطية: {html.escape(info)}")
        return
    if _verify_backup_readable():
        tsend(message.chat.id, f"✅ تمت النسخة الاحتياطية ({html.escape(info)}) وتأكدت أنها قابلة للاستعادة بعد أي إعادة تشغيل.")
    else:
        tsend(message.chat.id, "⚠️ أرسلت النسخة لكن ما قدرت أقرأها كرسالة مثبتة، فالاستعادة ممكن تفشل. "
                               "الحل: أنشئ قناة خاصة، أضف البوت مشرفاً (نشر + تثبيت)، وضع معرفها بمتغير BACKUP_CHAT_ID.")


@bot.callback_query_handler(func=lambda c: c.data == 'backup_now')
def backup_now_cb(call):
    answer(call, "💾 جاري النسخ...")
    if not is_admin(call.from_user.id):
        return
    message = call.message
    message.from_user = call.from_user
    backup_cmd(message)


# ======================= الإقلاع ======================= #
def wipe_storage():
    """يمسح اي بقايا محفوظة من تشغيلات/منصات سابقة (سجل، حالة، ملفات مرفوعة، بيانات redis)."""
    for p in (REGISTRY_FILE, STATE_FILE, OLD_EXPIRY_FILE, os.path.join(DATA_DIR, 'backup_tmp.zip'),
              os.path.join(DATA_DIR, 'restore_tmp.zip')):
        try:
            if os.path.exists(p):
                os.remove(p)
        except Exception:
            pass
    shutil.rmtree(REDIS_DATA_DIR, ignore_errors=True)
    try:
        for d in os.listdir(uploaded_files_dir):
            if d.startswith('work_'):
                shutil.rmtree(os.path.join(uploaded_files_dir, d), ignore_errors=True)
    except Exception:
        pass
    log.info("حفظ التخزين مطفي: تم مسح البقايا القديمة، البداية نظيفة")


def boot():
    orphans = find_orphans()
    if orphans:
        log.info("found old running processes for %s -> killing", list(orphans))
        kill_orphans(orphans)
    if PERSIST:
        load_state()
        load_registry()
        if restore_backup():
            backup_enabled.set()
        else:
            log.error("تعذرت قراءة النسخة الاحتياطية؛ النسخ التلقائي موقوف حتى لا تُستبدل بنسخة فارغة. استخدم /backup بعد التأكد")
            tsend(ADMIN_ID, "⚠️ تعذرت قراءة النسخة الاحتياطية عند الإقلاع. أوقفت النسخ التلقائي مؤقتاً. جرّب /backup يدوياً.")
        migrate_old(set(orphans.keys()))
    else:
        wipe_storage()
        load_state()   # بدون ملف: فقط الأدمن الاساسي
    for key in list(registry):
        registry[key].setdefault('restarts', [])
    save_registry()
    _last_oom[0] = oom_count()
    threading.Thread(target=check_expired_files, daemon=True, name='expiry').start()
    if PERSIST:
        threading.Thread(target=resume_all, daemon=True, name='resume').start()
        threading.Thread(target=backup_loop, daemon=True, name='backup').start()
    threading.Thread(target=mem_guard_loop, daemon=True, name='memguard').start()
    threading.Thread(target=redis_watchdog, daemon=True, name='redis-wd').start()


if __name__ == '__main__':
    log.info("البوت يعمل... DATA_DIR=%s (دائم=%s)", DATA_DIR, DATA_DIR != BASE_DIR)
    if PERSIST and DATA_DIR == BASE_DIR and os.environ.get("RAILWAY_ENVIRONMENT"):
        log.warning("لا يوجد Volume! الملفات ستُحذف مع كل نشر جديد على Railway")
    boot()
    while True:
        try:
            bot.infinity_polling(timeout=30, long_polling_timeout=30, logger_level=logging.WARNING)
        except Exception:
            log_exc('polling crashed')
            time.sleep(5)
ء
# ===== END OF FILE =====

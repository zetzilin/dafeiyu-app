"""Stickers: she can send a mood sticker now and then.

The default pack is the fan-made "大肥鱼日常表情包" (CC BY-NC-SA 4.0, non-commercial). Its images are NOT
shipped with this app: on first run they are downloaded from the authors' own repository into the
player's data folder. Only our mood map (which number fits which mood) lives here.

She asks for a sticker by writing a line like  [贴纸:开心]  /  [sticker:happy]. The program decides
whether stickers are allowed right now (so she never spams), picks one from that mood and sends it.
"""
import json
import random
import re
import threading
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from . import config, lang

PACK_FILE = Path(__file__).resolve().parent / 'defaults' / 'stickers_dafeiyu.json'
TAG_RE = re.compile(r'[\[【［(（]\s*(?:贴纸|貼紙|表情包|表情|sticker)\s*[:：]\s*([^\]】］)）\n]{1,20})\s*[\]】］)）]', re.I)
ASK_RE = re.compile(r'表情包|贴纸|貼紙|表情|sticker|meme|gif', re.I)
RECENT_KEEP = 3                      # don't reuse one of the last few stickers of a mood
_download_lock = threading.Lock()
status = {'downloading': False, 'done': 0, 'total': 0, 'error': ''}


def pack():
    return json.loads(PACK_FILE.read_text(encoding='utf-8'))


def folder():
    path = config.data_dir() / 'stickers' / 'dafeiyu'
    path.mkdir(parents=True, exist_ok=True)
    return path


def _file(sid):
    return folder() / (sid + '.gif')


def path(sid):
    """The GIF file of one sticker (used by channels that upload the file each time)."""
    return _file(sid)


def _ok_file(p):
    try:
        with open(p, 'rb') as f:
            return f.read(4) == b'GIF8' and p.stat().st_size > 1000
    except OSError:
        return False


def downloaded():
    return sum(1 for i in range(1, pack()['count'] + 1) if _ok_file(_file('%03d' % i)))


def download(log=print):
    """Fetch any missing images from the original repository. Safe to call repeatedly."""
    if not _download_lock.acquire(blocking=False):
        return
    try:
        p = pack()
        base = p['repo'].replace('https://github.com/', 'https://raw.githubusercontent.com/') + '/' + p['commit'] + '/'
        # Stickers she can actually send come first, the rest of the pack after.
        wanted = [i for m in p['moods'].values() for i in m['ids']]
        order = list(dict.fromkeys(wanted + ['%03d' % i for i in range(1, p['count'] + 1)]))
        missing = [i for i in order if not _ok_file(_file(i))]
        status.update(downloading=bool(missing), done=p['count'] - len(missing), total=p['count'], error='')
        failed = 0
        for sid in missing:
            url = base + p['path'].format(id=sid)
            try:
                req = urllib.request.Request(url, headers={'User-Agent': 'dafeiyu-app'})
                with urllib.request.urlopen(req, timeout=60) as resp:
                    data = resp.read()
                if data[:4] != b'GIF8':
                    raise ValueError('not a GIF')
                part = _file(sid).with_suffix('.part')
                part.write_bytes(data)
                part.replace(_file(sid))
                status['done'] += 1
            except (urllib.error.URLError, OSError, ValueError, TimeoutError) as exc:
                failed += 1
                status['error'] = type(exc).__name__
                if failed >= 5:                  # offline or the repo moved: try again next start
                    break
        if missing:
            log('Stickers: ' + str(status['done']) + '/' + str(p['count']) + ' ready' +
                (' (some downloads failed, will retry next start)' if failed else '.'))
    finally:
        status['downloading'] = False
        _download_lock.release()


def start_download(log=print):
    if config.get('stickers', 'enabled'):
        threading.Thread(target=download, args=(log,), name='stickers', daemon=True).start()


# ---------- moods ----------

def moods():
    """{mood key: [ids that are on disk]} for the moods that have at least one image."""
    out = {}
    for key, m in pack()['moods'].items():
        ids = [i for i in m['ids'] if _ok_file(_file(i))]
        if ids:
            out[key] = ids
    return out


def _code():
    return 'zh' if lang.T.STICKER_TAG == '贴纸' else 'en'


def mood_names():
    code = _code()
    p = pack()['moods']
    return {k: p[k][code] for k in moods()}


def mood_key(word):
    word = (word or '').strip().lower()
    for key, m in pack()['moods'].items():
        if word in (key, m['zh'], m['en'].lower()):
            return key
    return None


def split_tags(reply):
    """Return (text without sticker lines, [mood keys asked for]), keeping the order of everything else."""
    keep, asked = [], []
    for line in reply.splitlines():
        for m in TAG_RE.finditer(line):            # the tag may sit at the end of a sentence, too
            key = mood_key(m.group(1))
            if key:
                asked.append(key)
        line = TAG_RE.sub('', line).rstrip()
        if line.strip():
            keep.append(line)
    return '\n'.join(keep).strip(), asked


def wanted(text):
    """The player is asking for a sticker, so the spacing rule doesn't apply this time."""
    return bool(ASK_RE.search(text or ''))


# ---------- pacing ----------

def _counter(db):
    row = db.execute("SELECT value FROM settings WHERE name='sticker_gap'").fetchone()
    try:
        return int(row[0]) if row else 999
    except ValueError:
        return 999


def _set(db, name, value):
    db.execute('INSERT OR REPLACE INTO settings VALUES (?,?)', (name, str(value)))
    db.commit()


def allowed(db, asked_for=False):
    if not config.get('stickers', 'enabled') or not moods():
        return False
    return asked_for or _counter(db) >= config.get('stickers', 'every')


def prompt_line(db, asked_for=False, optional=False):
    """System line about stickers. Nothing until one is due; when due, she should add one (as a small extra
    after her words, never instead of them). optional=True only offers it (used for messages she starts)."""
    if not allowed(db, asked_for):
        return ''
    names = list(mood_names().values())
    template = lang.T.STICKER_ASKED if asked_for else lang.T.STICKER_OK if optional else lang.T.STICKER_DUE
    return lang.fill(template, moods=lang.T.DIGEST_SEP.join(names), example=tag_line(names[0]))


def tag_line(name):
    return '[' + lang.T.STICKER_TAG + ':' + name + ']'


def note_reply(db, sent_sticker):
    _set(db, 'sticker_gap', 0 if sent_sticker else min(_counter(db), 998) + 1)


def pick(db, key):
    ids = moods().get(key) or []
    if not ids:
        return None
    recent = (_get(db, 'sticker_recent:' + key) or '').split(',')
    fresh = [i for i in ids if i not in recent] or ids
    sid = random.choice(fresh)
    _set(db, 'sticker_recent:' + key, ','.join(([sid] + [r for r in recent if r])[:RECENT_KEEP]))
    return sid


def _get(db, name):
    row = db.execute('SELECT value FROM settings WHERE name=?', (name,)).fetchone()
    return row[0] if row else None


# ---------- sending ----------

def _multipart(fields, file_field, filename, data):
    boundary = uuid.uuid4().hex
    out = []
    for k, v in fields.items():
        out += [('--' + boundary).encode(), ('Content-Disposition: form-data; name="%s"' % k).encode(), b'',
                str(v).encode('utf-8')]
    out += [('--' + boundary).encode(),
            ('Content-Disposition: form-data; name="%s"; filename="%s"' % (file_field, filename)).encode(),
            b'Content-Type: image/gif', b'', data, ('--' + boundary + '--').encode(), b'']
    return b'\r\n'.join(out), 'multipart/form-data; boundary=' + boundary


def send(db, token, chat_id, sid, tg):
    """Send one sticker. Uploads the GIF the first time, then reuses Telegram's file id."""
    fid = _get(db, 'sticker_fid:' + sid)
    if fid:
        try:
            tg('sendAnimation', {'chat_id': chat_id, 'animation': fid})
            return True
        except Exception:
            pass                                 # file id expired: upload again
    body, ctype = _multipart({'chat_id': chat_id}, 'animation', sid + '.gif', _file(sid).read_bytes())
    req = urllib.request.Request('https://api.telegram.org/bot' + token + '/sendAnimation', data=body,
                                 headers={'Content-Type': ctype})
    with urllib.request.urlopen(req, timeout=90) as resp:
        result = json.loads(resp.read().decode('utf-8'))
    if not result.get('ok'):
        return False
    msg = result['result']
    media = msg.get('animation') or msg.get('document') or msg.get('video') or {}
    if media.get('file_id'):
        _set(db, 'sticker_fid:' + sid, media['file_id'])
    return True

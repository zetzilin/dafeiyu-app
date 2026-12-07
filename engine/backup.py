"""One-click backup and restore of everything that makes her *her*.

A backup is one .zip holding a consistent snapshot of chat.sqlite3 (memories, chats, browsing),
persona.md and settings.json. Keys are never included: they live in Windows Credential Manager.
"""
import json
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import timedelta
from pathlib import Path

from . import config, memory

PREFIX = 'dafeiyu-backup-'
MANIFEST = 'dafeiyu-backup.json'
DB_NAME = 'chat.sqlite3'
TEXT_FILES = ('persona.md', 'settings.json')
AUTO_EVERY = timedelta(hours=24)
KINDS = ('manual', 'auto', 'before-restore', 'before-tidy')


def folder():
    custom = (config.get('backup', 'folder') or '').strip()
    path = Path(custom) if custom else config.data_dir() / 'backups'
    path.mkdir(parents=True, exist_ok=True)
    return path


def _kind(name):
    stem = name[:-4].rsplit('~', 1)[0]
    for kind in ('before-restore', 'before-tidy', 'auto'):
        if stem.endswith('-' + kind):
            return kind
    return 'manual'


def items(limit=None):
    """Backups in the folder, newest first."""
    found = []
    for p in folder().glob(PREFIX + '*.zip'):
        try:
            st = p.stat()
        except OSError:
            continue
        found.append({'path': str(p), 'name': p.name, 'size': st.st_size, 'mtime': st.st_mtime,
                      'kind': _kind(p.name)})
    found.sort(key=lambda x: (x['mtime'], x['name']), reverse=True)
    return found[:limit] if limit else found


def _snapshot_db(dest):
    """Copy the live database safely, even while the engine is writing to it."""
    src_path = config.db_path()
    if not src_path.exists():
        return False
    src = sqlite3.connect('file:' + str(src_path) + '?mode=ro', uri=True, timeout=15)
    try:
        out = sqlite3.connect(str(dest))
        try:
            src.backup(out)
        finally:
            out.close()
    finally:
        src.close()
    return True


def make(kind='manual'):
    """Write a new backup and return its entry."""
    kind = kind if kind in KINDS else 'manual'
    at = memory.now()
    name = PREFIX + at.strftime('%Y%m%d-%H%M%S') + ('' if kind == 'manual' else '-' + kind) + '.zip'
    dest = folder() / name
    n = 2
    while dest.exists():                                # two backups in the same second
        name = dest.name[:-4].rsplit('~', 1)[0] + '~' + str(n) + '.zip'
        dest, n = folder() / name, n + 1
    part = dest.with_name(dest.name + '.part')
    with tempfile.TemporaryDirectory() as tmp:
        snap = Path(tmp) / DB_NAME
        has_db = _snapshot_db(snap)
        with zipfile.ZipFile(part, 'w', zipfile.ZIP_DEFLATED) as z:
            z.writestr(MANIFEST, json.dumps({'app': 'dafeiyu', 'version': 1, 'kind': kind,
                                             'created_at': memory.iso(at)}, ensure_ascii=False))
            if has_db:
                z.write(snap, DB_NAME)
            for fname in TEXT_FILES:
                p = config.data_dir() / fname
                if p.exists():
                    z.write(p, fname)
    part.replace(dest)
    prune()
    return next((x for x in items() if x['name'] == name), {'path': str(dest), 'name': name, 'kind': kind})


def prune():
    """Keep only the newest N automatic backups (daily and before-tidy); manual ones are never deleted."""
    keep = config.get('backup', 'keep')
    for kind in ('auto', 'before-tidy'):
        for old in [x for x in items() if x['kind'] == kind][keep:]:
            try:
                Path(old['path']).unlink()
            except OSError:
                pass


def auto_due():
    if not config.get('backup', 'auto'):
        return False
    latest = items(1)
    return not latest or (memory.now().timestamp() - latest[0]['mtime']) >= AUTO_EVERY.total_seconds()


def check(path):
    """Make sure a file really is a usable Dafeiyu backup. Raises ValueError with a short code."""
    try:
        z = zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile):
        raise ValueError('not_a_backup')
    with z:
        names = set(z.namelist())
        if MANIFEST not in names or DB_NAME not in names:
            raise ValueError('not_a_backup')
        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / DB_NAME
            db_file.write_bytes(z.read(DB_NAME))
            db = sqlite3.connect(str(db_file))
            try:
                ok = db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
                tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            except sqlite3.DatabaseError:
                ok, tables = False, set()
            finally:
                db.close()
        if not ok or 'messages' not in tables:
            raise ValueError('damaged')
        try:
            meta = json.loads(z.read(MANIFEST).decode('utf-8'))
        except ValueError:
            meta = {}
    return meta


def restore(path):
    """Replace her current data with a backup. The engine must be stopped first.
    A safety backup of the current state is made before anything is overwritten."""
    check(path)
    safety = make('before-restore')
    keep_backup = dict(config.S['backup'])          # restoring shouldn't move where backups go
    data = config.data_dir()
    with zipfile.ZipFile(path) as z, tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        for fname in (DB_NAME,) + TEXT_FILES:
            if fname in z.namelist():
                (tmp / fname).write_bytes(z.read(fname))       # only known names: no path tricks possible
        for suffix in ('-wal', '-shm', '-journal'):
            side = data / (DB_NAME + suffix)
            if side.exists():
                side.unlink()
        for fname in (DB_NAME,) + TEXT_FILES:
            src = tmp / fname
            if src.exists():
                shutil.copyfile(src, data / (fname + '.restoring'))
                (data / (fname + '.restoring')).replace(data / fname)
    config.load()
    config.S['backup'] = keep_backup
    config.save()
    return safety

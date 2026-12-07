"""Today's numbers for the launcher's home screen. Opens its own read-only connection."""
import sqlite3

from . import config, memory


def today(db_file=None):
    path = db_file or config.db_path()
    out = {'chats': 0, 'proactive': 0, 'explores': 0, 'searches': 0}
    if not path.exists():
        return out
    day = memory.now().strftime('%Y-%m-%d') + '%'
    db = sqlite3.connect('file:' + str(path) + '?mode=ro', uri=True, timeout=5)
    try:
        def count(sql):
            try:
                return db.execute(sql, (day,)).fetchone()[0]
            except sqlite3.OperationalError:     # table not created yet
                return 0
        out['chats'] = count("SELECT COUNT(*) FROM messages WHERE role='user' AND status='ok' AND created_at LIKE ?")
        out['proactive'] = count("SELECT COUNT(*) FROM messages WHERE source='proactive' AND created_at LIKE ?")
        out['explores'] = count("SELECT COUNT(*) FROM explores WHERE created_at LIKE ?")
        out['searches'] = count("SELECT COUNT(*) FROM actions WHERE kind='search' AND created_at LIKE ?")
    finally:
        db.close()
    return out


def bound(db_file=None):
    path = db_file or config.db_path()
    if not path.exists():
        return False
    db = sqlite3.connect('file:' + str(path) + '?mode=ro', uri=True, timeout=5)
    try:
        return bool(db.execute("SELECT value FROM settings WHERE name='owner'").fetchone())
    except sqlite3.OperationalError:
        return False
    finally:
        db.close()

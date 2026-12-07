"""One Dafeiyu per data folder.

Two copies polling the same Telegram bot fight over messages (Telegram answers HTTP 409), so the first
copy holds a lock on <data folder>/app.lock. A second launch finds the lock, asks the first copy
(over a local-only socket) to show its window, and exits.
"""
import json
import os
import socket
import threading

from . import config

_handle = None


def _lock(f):
    if os.name == 'nt':
        import msvcrt
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)


def acquire(on_show=None):
    """True if this process is now the only Dafeiyu for this data folder."""
    global _handle
    f = open(config.data_dir() / 'app.lock', 'a+')
    try:
        _lock(f)
    except OSError:
        f.close()
        return False
    _handle = f
    if on_show:
        _serve(on_show)
    return True


def held_elsewhere():
    """Check without keeping the lock (used by tools that must not run while the app is open)."""
    f = open(config.data_dir() / 'app.lock', 'a+')
    try:
        _lock(f)
    except OSError:
        return True
    finally:
        f.close()
    return False


def _serve(on_show):
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(('127.0.0.1', 0))
    srv.listen(2)
    (config.data_dir() / 'instance.json').write_text(json.dumps({'port': srv.getsockname()[1]}))

    def loop():
        while True:
            try:
                conn, _ = srv.accept()
                with conn:
                    if conn.recv(16).startswith(b'show'):
                        on_show()
            except OSError:
                return
    threading.Thread(target=loop, name='instance', daemon=True).start()


def poke():
    """Ask the running copy to show its window. Returns True if it answered."""
    try:
        port = json.loads((config.data_dir() / 'instance.json').read_text())['port']
        with socket.create_connection(('127.0.0.1', port), timeout=3) as s:
            s.sendall(b'show')
        return True
    except (OSError, ValueError, KeyError):
        return False

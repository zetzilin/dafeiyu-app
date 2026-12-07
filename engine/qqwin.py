"""QQ through the real QQ window on this computer (QQ NT for Windows).

No protocol, no token, nothing to install: she uses the official QQ client, logged in with her own
account. We read the chat window through Windows UI Automation (the accessibility interface screen
readers use) and type into it with window messages, so the window never has to come to the front:

- reading: the message list is a tree of elements; every message carries a unique, increasing id
  (its AutomationId), so new messages are simply ids above the last one we saw.
- sending: if the chat window is minimized we make it fully transparent, show it without activating
  it, post the characters straight to its render window, press its Send button through UI
  Automation, then minimize it again. The player's game or browser keeps the keyboard throughout.

The chat with the player can live in its own window (preferred) or in QQ's main window.
Uses .NET's UI Automation through pythonnet, which pywebview already depends on on Windows.
"""
import ctypes
import os
import struct
import subprocess
import threading
import time
from ctypes import wintypes
from pathlib import Path

from . import stickers

POLL_SECONDS = 1.0


class QQWinError(Exception):
    pass


# ---------- Windows plumbing ----------

_ua = None
_ua_lock = threading.Lock()


def _uia():
    """Load .NET UI Automation once. Raises QQWinError when it is not available."""
    global _ua
    with _ua_lock:
        if _ua is None:
            if os.name != 'nt':
                raise QQWinError('QQ mode needs Windows')
            try:
                import clr                                    # pythonnet
            except Exception as exc:                          # noqa: BLE001
                raise QQWinError('pythonnet not available: ' + type(exc).__name__) from None
            tried = []
            for name in ('UIAutomationTypes', 'UIAutomationClient'):
                if not _add_reference(clr, name, tried):
                    raise QQWinError('cannot load ' + name + ' (' + _runtime() + '); tried: ' + '; '.join(tried[-4:]))
            try:
                from System.Windows.Automation import (AutomationElement, Condition, InvokePattern,
                                                       ScrollPattern, TreeScope, TreeWalker)
                from System.Diagnostics import Process
            except Exception as exc:                          # noqa: BLE001
                raise QQWinError('UI Automation not available: ' + type(exc).__name__ + ' (' + _runtime() + ')') from None
            _ua = {'AE': AutomationElement, 'Cond': Condition, 'Invoke': InvokePattern, 'Scope': TreeScope,
                   'Scroll': ScrollPattern,
                   'walker': TreeWalker.RawViewWalker, 'Process': Process}
        return _ua


def _runtime():
    try:
        from System.Runtime.InteropServices import RuntimeInformation
        return str(RuntimeInformation.FrameworkDescription)
    except Exception:                                         # noqa: BLE001
        try:
            from System import Environment
            return '.NET ' + str(Environment.Version)
        except Exception:                                     # noqa: BLE001
            return 'unknown .NET'


def _add_reference(clr, name, tried):
    """Load a WPF UI Automation assembly whichever .NET pythonnet runs on (Framework 4.x or .NET 6+)."""
    full = name + ', Version=4.0.0.0, Culture=neutral, PublicKeyToken=31bf3856ad364e35'
    for ref in (full, name):
        try:
            clr.AddReference(ref)
            return True
        except Exception as exc:                              # noqa: BLE001
            tried.append(ref.split(',')[0] + ':' + type(exc).__name__)
    windir = os.environ.get('WINDIR', r'C:\Windows')
    paths = [Path(windir) / 'Microsoft.NET' / 'assembly' / 'GAC_MSIL' / name /
             'v4.0_4.0.0.0__31bf3856ad364e35' / (name + '.dll'),
             Path(windir) / 'Microsoft.NET' / 'Framework64' / 'v4.0.30319' / 'WPF' / (name + '.dll'),
             Path(windir) / 'Microsoft.NET' / 'Framework' / 'v4.0.30319' / 'WPF' / (name + '.dll')]
    for root in (os.environ.get('ProgramFiles', r'C:\Program Files'), os.environ.get('ProgramFiles(x86)', '')):
        shared = Path(root) / 'dotnet' / 'shared' / 'Microsoft.WindowsDesktop.App' if root else None
        if shared and shared.is_dir():
            for ver in sorted(shared.iterdir(), key=lambda p: [int(x) if x.isdigit() else 0 for x in p.name.split('.')],
                              reverse=True):
                paths.insert(0 if '.NET Framework' not in _runtime() else len(paths), ver / (name + '.dll'))
    for path in paths:
        if not path.exists():
            continue
        try:
            from System.Reflection import Assembly
            Assembly.LoadFrom(str(path))              # pythonnet picks up namespaces of loaded assemblies
            return True
        except Exception as exc:                              # noqa: BLE001
            tried.append(str(path.parent.name) + ':' + type(exc).__name__)
    return False


if os.name == 'nt':
    _u32 = ctypes.WinDLL('user32', use_last_error=True)
    _dwm = ctypes.WinDLL('dwmapi')
    _k32 = ctypes.WinDLL('kernel32')
    _u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    _u32.GetForegroundWindow.restype = wintypes.HWND
    _u32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    _u32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
    _u32.SetLayeredWindowAttributes.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_ubyte, wintypes.DWORD]
    _u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    _u32.IsIconic.argtypes = [wintypes.HWND]
    _u32.IsWindow.argtypes = [wintypes.HWND]
    _u32.SetForegroundWindow.argtypes = [wintypes.HWND]
    _u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.c_void_p]
    _u32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    _dwm.DwmSetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
    _k32.GlobalAlloc.restype = ctypes.c_void_p
    _k32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    _k32.GlobalLock.restype = ctypes.c_void_p
    _k32.GlobalLock.argtypes = [ctypes.c_void_p]
    _k32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    _u32.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]
    _u32.SetClipboardData.restype = ctypes.c_void_p
    _u32.GetClipboardData.restype = ctypes.c_void_p
    _u32.GetClipboardData.argtypes = [wintypes.UINT]
    _u32.OpenClipboard.argtypes = [wintypes.HWND]
    _u32.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                                         wintypes.UINT, wintypes.UINT, ctypes.c_void_p]

WM_ACTIVATE, WM_SETFOCUS, WM_KILLFOCUS, WM_CHAR = 0x0006, 0x0007, 0x0008, 0x0102
GWL_EXSTYLE, WS_EX_LAYERED, LWA_ALPHA = -20, 0x80000, 2
SW_SHOWNOACTIVATE, SW_SHOWMINNOACTIVE, SW_RESTORE = 4, 7, 9
DWMWA_TRANSITIONS_FORCEDISABLED = 3


def _hwnd(value):
    return wintypes.HWND(int(value))


def _no_anim(hwnd, on):
    val = ctypes.c_int(1 if on else 0)
    _dwm.DwmSetWindowAttribute(hwnd, DWMWA_TRANSITIONS_FORCEDISABLED, ctypes.byref(val), 4)


def _give_back(prev):
    """Return the keyboard to the window the player was using, if QQ took it."""
    if not prev or not _u32.IsWindow(prev):
        return True
    fg = _u32.GetForegroundWindow()
    if fg == prev:
        return True
    me = _k32.GetCurrentThreadId()
    other = _u32.GetWindowThreadProcessId(fg, None) if fg else 0
    if other and other != me:
        _u32.AttachThreadInput(me, other, True)
    _u32.SetForegroundWindow(prev)
    if other and other != me:
        _u32.AttachThreadInput(me, other, False)
    return _u32.GetForegroundWindow() == prev


# ---------- clipboard and Ctrl+V (stickers are pasted as a file) ----------

CF_UNICODETEXT, CF_HDROP = 13, 15
WM_KEYDOWN, WM_KEYUP, VK_CONTROL, VK_V = 0x0100, 0x0101, 0x11, 0x56


def _clip_open():
    for _ in range(40):
        if _u32.OpenClipboard(None):
            return True
        time.sleep(0.05)
    return False


def _clip_put(fmt, data):
    h = _k32.GlobalAlloc(0x0042, len(data))
    p = _k32.GlobalLock(h)
    ctypes.memmove(p, data, len(data))
    _k32.GlobalUnlock(h)
    _u32.SetClipboardData(fmt, h)


def _clip_text():
    """The player's clipboard text, to put back afterwards (None if there is none)."""
    if not _clip_open():
        return None
    try:
        h = _u32.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return None
        p = _k32.GlobalLock(h)
        try:
            return ctypes.wstring_at(p)
        finally:
            _k32.GlobalUnlock(h)
    finally:
        _u32.CloseClipboard()


def _clip_set(text=None, file=None):
    if not _clip_open():
        return False
    try:
        _u32.EmptyClipboard()
        if file is not None:
            _clip_put(CF_HDROP, struct.pack('<IiiII', 20, 0, 0, 0, 1) + (str(file) + '\0\0').encode('utf-16-le'))
            _clip_put(_u32.RegisterClipboardFormatW('Preferred DropEffect'), struct.pack('<I', 1))
        elif text is not None:
            _clip_put(CF_UNICODETEXT, (text + '\0').encode('utf-16-le'))
        return True
    finally:
        _u32.CloseClipboard()


def _key_lparam(vk, up=False):
    v = 1 | (_u32.MapVirtualKeyW(vk, 0) << 16)
    return v | (3 << 30) if up else v


def _paste(rwh):
    """Ctrl+V into a background window: share its input state for a moment so it sees Ctrl held."""
    me = _k32.GetCurrentThreadId()
    tid = _u32.GetWindowThreadProcessId(rwh, None)
    res = ctypes.c_size_t(0)
    _u32.AttachThreadInput(me, tid, True)
    try:
        state = (ctypes.c_ubyte * 256)()
        _u32.GetKeyboardState(state)
        state[VK_CONTROL] |= 0x80
        _u32.SetKeyboardState(state)
        _u32.SendMessageTimeoutW(rwh, WM_KEYDOWN, VK_V, _key_lparam(VK_V), 2, 1500, ctypes.byref(res))
        _u32.SendMessageTimeoutW(rwh, WM_KEYUP, VK_V, _key_lparam(VK_V, True), 2, 1500, ctypes.byref(res))
        state[VK_CONTROL] &= 0x7F
        _u32.SetKeyboardState(state)
    finally:
        _u32.AttachThreadInput(me, tid, False)


def idle_seconds():
    """How long since the player last touched the keyboard or mouse."""
    class LII(ctypes.Structure):
        _fields_ = [('cbSize', wintypes.UINT), ('dwTime', wintypes.DWORD)]
    info = LII(ctypes.sizeof(LII), 0)
    if not _u32.GetLastInputInfo(ctypes.byref(info)):
        return 0.0
    return max(0.0, (_k32.GetTickCount() - info.dwTime) / 1000.0)


# ---------- reading the QQ windows ----------

def _cur(el, attr, default=''):
    try:
        return getattr(el.Current, attr)
    except Exception:                                         # element went away
        return default


def _children(el):
    w = _uia()['walker']
    out = []
    try:
        ch = w.GetFirstChild(el)
        while ch is not None:
            out.append(ch)
            ch = w.GetNextSibling(ch)
    except Exception:
        pass
    return out


def _walk(top, limit=20000):
    """Depth-first, in screen order. Yields (element, class name)."""
    stack, n = [top], 0
    while stack and n < limit:
        el = stack.pop()
        n += 1
        yield el, str(_cur(el, 'ClassName') or '')
        stack.extend(reversed(_children(el)))


def _find(top, token, limit=20000):
    for el, cls in _walk(top, limit):
        if (' ' + cls + ' ').find(' ' + token + ' ') >= 0:
            return el
    return None


def _find_exact(top, cls_name, limit=20000):
    for el, cls in _walk(top, limit):
        if cls == cls_name:
            return el
    return None


def _texts(el):
    """Visible text of a subtree, skipping timestamps, plus every class name seen."""
    texts, classes = [], []
    stack = [(el, False)]
    while stack:
        e, in_time = stack.pop()
        cls = str(_cur(e, 'ClassName') or '')
        classes.append(cls)
        in_time = in_time or 'message__timestamp' in cls
        try:
            if not in_time and e.Current.ControlType.ProgrammaticName == 'ControlType.Text':
                name = str(e.Current.Name or '')
                if name.strip():
                    texts.append(name)
        except Exception:
            pass
        stack.extend((c, in_time) for c in reversed(_children(e)))
    return texts, ' '.join(classes)


def _message_text(item):
    """Text of one message, with QQ's small faces as 🙂, plus every class name seen."""
    parts, classes = [], []
    stack = [(item, False)]
    while stack:
        e, in_time = stack.pop()
        cls = str(_cur(e, 'ClassName') or '')
        classes.append(cls)
        if ' face-element ' in ' ' + cls + ' ':
            parts.append('🙂')
            continue
        in_time = in_time or 'message__timestamp' in cls
        try:
            if not in_time and e.Current.ControlType.ProgrammaticName == 'ControlType.Text':
                name = str(e.Current.Name or '').replace('\u200b', '')
                if name.strip():
                    parts.append(name)
        except Exception:
            pass
        stack.extend((c, in_time) for c in reversed(_children(e)))
    return ''.join(parts).strip(), ' '.join(classes)


def _procs(read):
    """Read something from each QQ process, then release the process handles at once (they are
    asked for every second, so leaving them to the garbage collector would pile up handles)."""
    procs = _uia()['Process'].GetProcessesByName('QQ')
    try:
        return [read(p) for p in procs]
    finally:
        for p in procs:
            try:
                p.Dispose()
            except Exception:                                 # noqa: BLE001
                pass


def _mb_qq():
    try:
        return round(sum(_procs(lambda p: int(p.WorkingSet64))) / 1048576)
    except Exception:                                         # noqa: BLE001
        return '?'


def self_usage():
    """(memory MB, handle count) of this program."""
    try:
        me = _uia()['Process'].GetCurrentProcess()
        try:
            return round(int(me.WorkingSet64) / 1048576), int(me.HandleCount)
        finally:
            me.Dispose()
    except Exception:                                         # noqa: BLE001
        return '?', '?'


def _scroller(el):
    """The scrollable box around the message list, if QQ exposes one. Found once and kept: reading a
    kept element's properties costs QQ nothing, while every newly fetched element costs it memory."""
    ua = _uia()
    walker = ua['walker']
    try:
        for _ in range(6):
            if el is None:
                return None
            if el.GetCurrentPropertyValue(ua['AE'].IsScrollPatternAvailableProperty):
                return el
            el = walker.GetParent(el)
    except Exception:                                         # noqa: BLE001
        pass
    return None


def qq_pids():
    try:
        return set(_procs(lambda p: int(p.Id)))
    except QQWinError:
        raise
    except Exception:
        return set()


def qq_windows():
    """Top-level QQ windows (Electron/Chromium ones)."""
    ua = _uia()
    pids = qq_pids()
    if not pids:
        return []
    out = []
    try:
        for w in ua['AE'].RootElement.FindAll(ua['Scope'].Children, ua['Cond'].TrueCondition):
            if int(_cur(w, 'ProcessId', 0) or 0) in pids and _cur(w, 'ClassName') == 'Chrome_WidgetWin_1':
                out.append(w)
    except Exception:
        pass
    return out


def find_exe():
    """Where QQ NT is installed, or ''."""
    for p in qq_pids_paths():
        return p
    roots = [os.environ.get('ProgramFiles', r'C:\Program Files'), os.environ.get('ProgramFiles(x86)', ''),
             os.environ.get('LOCALAPPDATA', '')]
    for root in roots:
        if root:
            exe = Path(root) / 'Tencent' / 'QQNT' / 'QQ.exe'
            if exe.exists():
                return str(exe)
    try:
        import winreg
        for hive, flag in ((winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_64KEY),
                           (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_32KEY), (winreg.HKEY_CURRENT_USER, 0)):
            base = r'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall'
            try:
                with winreg.OpenKey(hive, base, 0, winreg.KEY_READ | flag) as key:
                    for i in range(winreg.QueryInfoKey(key)[0]):
                        try:
                            with winreg.OpenKey(key, winreg.EnumKey(key, i)) as sub:
                                name = str(winreg.QueryValueEx(sub, 'DisplayName')[0])
                                if name.strip() != 'QQ':
                                    continue
                                for val in ('DisplayIcon', 'InstallLocation'):
                                    try:
                                        v = str(winreg.QueryValueEx(sub, val)[0]).split(',')[0].strip('"')
                                    except OSError:
                                        continue
                                    exe = Path(v) if v.lower().endswith('.exe') else Path(v) / 'QQ.exe'
                                    if exe.exists():
                                        return str(exe)
                        except OSError:
                            continue
            except OSError:
                continue
    except ImportError:
        pass
    return ''


def qq_pids_paths():
    def path(p):
        try:
            return str(p.MainModule.FileName)
        except Exception:                                     # noqa: BLE001
            return ''
    try:
        return [x for x in _procs(path) if x][:1]
    except Exception:                                         # noqa: BLE001
        return []


def launch():
    exe = find_exe()
    if not exe:
        return False
    try:
        subprocess.Popen([exe], close_fds=True, creationflags=getattr(subprocess, 'DETACHED_PROCESS', 0))
        return True
    except OSError:
        return False


def _main_info(win):
    """For QQ's main window: (nickname, [sessions]). Nickname is '' while not logged in."""
    nick, sessions = '', []
    card = _find(win, 'user-profile-card', 3000)
    if card is not None:
        box = _find(card, 'profile-nickname__text', 200)
        if box is not None:
            texts, _ = _texts(box)
            nick = texts[0] if texts else ''
    lst = _find(win, 'recent-contact-list', 5000)
    if lst is not None:
        for item, cls in _walk(lst, 3000):
            if ' recent-contact-item ' not in ' ' + cls + ' ':
                continue
            info = _find(item, 'item__info', 100)
            texts, classes = _texts(info if info is not None else item)
            if not texts:
                continue
            unread = 'q-badge-num' in _texts(item)[1]
            sessions.append({'name': texts[0], 'unread': unread,
                             'time': texts[1] if len(texts) > 1 else ''})
            if len(sessions) >= 8:
                break
    return nick, sessions


def _header(win):
    el = _find(win, 'chat-header__contact-name', 5000)
    return (str(_cur(el, 'Name') or ''), el) if el is not None else ('', None)


def _is_main(win):
    return _find(win, 'recent-contact', 8000) is not None


def _who(win, main=None):
    """Whose chat a window shows. The main window says it in the chat header; a chat in its own
    window carries the contact's name as the window title (and may have no header at all)."""
    if main is None:
        main = _is_main(win)
    name, head = _header(win)
    if main:
        return name, head
    if _find(win, 'ml-list', 8000) is None:
        return '', None
    return (name or str(_cur(win, 'Name') or '')), head


def scan(contact=''):
    """Everything the setup page needs. Never raises (errors come back as 'error')."""
    out = {'installed': False, 'running': False, 'logged_in': False, 'nick': '', 'sessions': [],
           'chat': '', 'error': ''}
    try:
        _uia()
    except QQWinError as exc:
        out['error'] = str(exc)
        return out
    out['installed'] = bool(find_exe())
    wins = qq_windows()
    out['running'] = bool(qq_pids())
    for attempt in range(2):                 # Chromium switches accessibility on when first asked
        for w in wins:
            if _find(w, 'recent-contact', 8000) is not None or _find(w, 'user-profile-card', 3000) is not None:
                nick, sessions = _main_info(w)
                if nick:
                    out.update(logged_in=True, nick=nick, sessions=sessions)
            if contact:
                main = _is_main(w)
                if _who(w, main)[0] == contact:
                    out['chat'] = 'window' if not main else (out['chat'] or 'main')
        if out['logged_in'] or not wins or attempt:
            break
        time.sleep(1.2)
        wins = qq_windows()
    if out['chat'] and not out['logged_in']:
        out['logged_in'] = True              # main window is in the tray, but her chat is open: she is logged in
    return out


# ---------- opening the chat (one-time setup; uses the mouse) ----------

def _click(x, y, double):
    if hasattr(_u32, 'SetThreadDpiAwarenessContext'):
        _u32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))      # physical pixels, like UI Automation
    old = wintypes.POINT()
    _u32.GetCursorPos(ctypes.byref(old))
    _u32.SetCursorPos(int(x), int(y))
    for _ in range(2 if double else 1):
        _u32.mouse_event(0x0002, 0, 0, 0, 0)
        _u32.mouse_event(0x0004, 0, 0, 0, 0)
        time.sleep(0.05)
    time.sleep(0.05)
    _u32.SetCursorPos(old.x, old.y)


def _own_window(contact):
    for w in qq_windows():
        if not _is_main(w) and _who(w, False)[0] == contact:
            return w
    return None


def open_chat(contact, log=print):
    """Open the chat with `contact` in its own window and minimize it.
    Returns 'window', 'main' (only selected in the main window) or '' when it could not."""
    w = _own_window(contact)
    if w is not None:                                 # already open in its own window
        h = _hwnd(_cur(w, 'NativeWindowHandle', 0))
        if not _u32.IsIconic(h):
            _u32.ShowWindow(h, SW_SHOWMINNOACTIVE)
        log('QQ: the chat with', contact, 'is already open in its own window.')
        return 'window'
    main = next((w for w in qq_windows() if _is_main(w)), None)
    if main is None:
        log('QQ: open chat: main window not found.')
        return ''
    target = None
    lst = _find(main, 'recent-contact-list', 8000)
    names = []
    for item, cls in _walk(lst, 3000) if lst is not None else []:
        if ' recent-contact-item ' in ' ' + cls + ' ':
            info = _find(item, 'item__info', 100)
            texts, _ = _texts(info if info is not None else item)
            names.append(texts[0] if texts else '?')
            if texts and texts[0] == contact:
                target = item
                break
    if target is None:
        log('QQ: open chat:', contact, 'not in the recent list', names[:8])
        return ''
    hwnd = _hwnd(_cur(main, 'NativeWindowHandle', 0))
    prev = _u32.GetForegroundWindow()
    was_min = bool(_u32.IsIconic(hwnd))
    _u32.ShowWindow(hwnd, SW_RESTORE)
    _u32.keybd_event(0x12, 0, 0, 0)                 # lets us take the foreground once
    _u32.keybd_event(0x12, 0, 2, 0)
    _u32.SetForegroundWindow(hwnd)
    time.sleep(0.5)
    try:
        r = target.Current.BoundingRectangle
        log('QQ: open chat: double-click at', int(r.X + r.Width / 2), int(r.Y + r.Height / 2),
            'front:', _u32.GetForegroundWindow() == int(_cur(main, 'NativeWindowHandle', 0)))
        _click(r.X + r.Width / 2, r.Y + r.Height / 2, double=True)
    except Exception as exc:                          # noqa: BLE001
        log('QQ: could not click the chat:', type(exc).__name__)
        return ''
    found = ''
    for _ in range(16):
        time.sleep(0.25)
        w = _own_window(contact)
        if w is not None:
            _u32.ShowWindow(_hwnd(_cur(w, 'NativeWindowHandle', 0)), SW_SHOWMINNOACTIVE)
            found = 'window'
            break
    if not found and _header(main)[0] == contact:
        found = 'main'
    if not found:
        log('QQ: open chat: no window appeared; windows now:',
            [(str(_cur(x, 'Name')), _is_main(x)) for x in qq_windows()], 'main header:', _header(main)[0])
    if was_min or found == 'window':
        _u32.ShowWindow(hwnd, SW_SHOWMINNOACTIVE)
    _give_back(prev)
    return found


# ---------- the channel ----------

class QQWin:
    """One chat, one person: the player. Same interface as channels.Telegram."""
    name = 'qq'
    chunk = 2000

    def __init__(self, contact, last_id, save_last, log):
        self.contact = contact
        self.last_id = int(last_id or 0)
        self.save_last = save_last          # persist the newest message id we have seen
        self.log = log
        self.lock = threading.Lock()
        self.state = 'starting'             # ok | no_qq | logged_out | no_chat | error
        self._c = None                      # cached elements of the chat: window, list, editor, button, header

    # -- locating the chat --

    def _locate(self):
        best = None
        for w in qq_windows():
            main = _is_main(w)
            name, head = _who(w, main)
            if name != self.contact:
                continue
            if best is None or (best['main'] and not main):
                best = {'win': w, 'main': main, 'head': head}
        if best is None:
            return None
        w = best['win']
        c = dict(best, hwnd=_hwnd(_cur(w, 'NativeWindowHandle', 0)),
                 ml=_find(w, 'ml-list'), editor=_find(w, 'ProseMirror'), button=_find(w, 'send-msg'))
        rw = _find_exact(w, 'Chrome_RenderWidgetHostHWND')
        c['rwh'] = _hwnd(_cur(rw, 'NativeWindowHandle', 0)) if rw is not None else None
        if c['ml'] is None or c['editor'] is None or c['button'] is None or not c['rwh']:
            return None
        c['scroll'] = _scroller(c['ml'])
        return c

    def _alive(self):
        c = self._c
        if not c or not _u32.IsWindow(c['hwnd']):
            return False
        if 'ml-list' not in str(_cur(c['ml'], 'ClassName') or ''):
            return False
        if not c['main']:
            return True
        return str(_cur(c['head'], 'Name') or '') == self.contact     # main window may show another chat

    def chat(self):
        if self._alive():
            return self._c
        self._c = None
        for attempt in range(2):
            c = self._locate()
            if c:
                self._c = c
                return c
            if attempt == 0:
                time.sleep(1.0)               # first look wakes Chromium's accessibility up
        return None

    # -- reading --

    def _items(self, c):
        out = []
        for item in _children(c['ml']):
            mid = str(_cur(item, 'AutomationId') or '')
            if mid.isdigit():
                out.append((int(mid), item))
        return out

    def _signature(self, c):
        """Properties of elements we already hold, which change when a message arrives. Free for QQ."""
        sig = []
        try:
            r = c['ml'].Current.BoundingRectangle
            sig.append(round(r.Height))
        except Exception:                                     # noqa: BLE001
            pass
        if c.get('scroll') is not None:
            sp = _uia()['Scroll']
            for prop in (sp.VerticalScrollPercentProperty, sp.VerticalViewSizeProperty):
                try:
                    sig.append(round(float(c['scroll'].GetCurrentPropertyValue(prop)), 3))
                except Exception:                                 # noqa: BLE001
                    pass
        return tuple(sig)

    def read_new(self):
        """New messages from the player since the last call, oldest first.
        Cheap on purpose: every element QQ hands out costs QQ memory it never gives back (measured:
        about 0.8 KB each), while reading elements we already hold costs nothing. So each second we
        only read held elements; the last message is fetched when those change, every second while
        you are chatting, every 5 seconds otherwise; the whole list every 5 minutes, to be safe."""
        c = self.chat()
        if not c:
            return None
        now = time.time()
        sig = self._signature(c)
        changed = sig != getattr(self, '_sig', None)
        self._sig = sig
        chatting = now - getattr(self, '_active', 0) < 300
        if not changed and now - getattr(self, '_tail_at', 0) < (1 if chatting else 5):
            return []
        self._tail_at = now
        try:
            tail = _uia()['walker'].GetLastChild(c['ml'])
            tail_id = str(_cur(tail, 'AutomationId') or '') if tail is not None else ''
        except Exception:                                     # noqa: BLE001
            tail_id = ''
        full_due = now - getattr(self, '_full_at', 0) > 300
        if tail_id and tail_id == getattr(self, '_tail', None) and not full_due:
            return []
        if tail_id != getattr(self, '_tail', None) and getattr(self, '_tail', None) is not None:
            self._active = now
        self._tail, self._full_at = tail_id, now
        items = self._items(c)
        if not items:
            return []
        newest = max(m for m, _ in items)
        if not self.last_id:                  # first contact: everything already there is history
            self.last_id = newest
            self.save_last(newest)
            return []
        out = []
        for mid, item in sorted(items, key=lambda x: x[0]):
            if mid <= self.last_id:
                continue
            text, classes = _message_text(item)
            if 'container--self' in classes:
                continue
            kind = 'text'
            if 'container--pic' in classes:              # a picture or a saved sticker
                kind = 'picture' if not text else 'text'
                if text:
                    text += ' [图片]'
            elif not text:
                kind = 'other'
                self.log('QQ: unknown message, classes:', ' '.join(sorted(set(classes.split())))[:300])
            out.append({'ch': 'qq', 'uid': self.contact, 'chat': self.contact, 'text': text,
                        'date': time.time(), 'mid': mid, 'kind': kind, 'emoji': ''})
        if newest > self.last_id:
            self.last_id = newest
            self.save_last(newest)
        return out

    def poll(self, inbox, stop, on_state):
        """Runs in its own thread: watch the chat and put the player's messages in the inbox."""
        missing_since = 0.0
        while not stop.is_set():
            try:
                with self.lock:
                    if not qq_pids():
                        state = 'no_qq'
                        msgs = None
                    else:
                        msgs = self.read_new()
                        state = 'ok' if msgs is not None else 'no_chat'
                if state == 'no_chat':
                    missing_since = missing_since or time.time()
                    # Put the window back by itself, but only while the player is away from the keyboard.
                    if time.time() - missing_since > 20 and idle_seconds() > 60:
                        with self.lock:
                            how = open_chat(self.contact, self.log)
                        if how:
                            self.log('QQ: reopened the chat with', self.contact, '(' + how + ').')
                        missing_since = time.time()
                else:
                    missing_since = 0.0
                if state != self.state:
                    self.state = state
                    on_state(state)
                for msg in msgs or []:
                    self.log('QQ: message from', self.contact, '(' + msg['kind'] + ', ' + str(len(msg['text'])) + ' chars)')
                    inbox.put(('qq', None, msg))
            except Exception as exc:                          # noqa: BLE001 - keep watching
                if self.state != 'error':
                    self.state = 'error'
                    on_state('error')
                    self.log('QQ: reading failed:', type(exc).__name__, str(exc)[:120])
            if time.time() - getattr(self, '_beat', 0) > 3600:      # hourly: memory, to catch slow growth
                self._beat = time.time()
                mb, handles = self_usage()
                self.log('QQ: still watching (' + self.state + '). Memory: QQ', _mb_qq(), 'MB, launcher', mb,
                         'MB,', handles, 'handles')
            stop.wait(POLL_SECONDS)

    # -- sending --

    def send(self, chat, text):
        text = ' '.join(str(text).replace('\r', '').split('\n')).strip()
        for pos in range(0, len(text), self.chunk):
            self._send_one(text[pos:pos + self.chunk])

    def _in_window(self, put):
        """Show the chat invisibly (if minimized), let put(c) fill the chat box, press Send, hide it again.
        The player's foreground window keeps the keyboard. Returns True when something was sent."""
        from .channels import ChannelError
        with self.lock:
            c = self.chat()
            if not c:
                raise ChannelError('QQ: chat window not found')
            hwnd, rwh = c['hwnd'], c['rwh']
            prev = _u32.GetForegroundWindow()
            was_min = bool(_u32.IsIconic(hwnd))
            old_ex = _u32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            filled = False
            try:
                if was_min:
                    _no_anim(hwnd, True)
                    _u32.SetWindowLongW(hwnd, GWL_EXSTYLE, old_ex | WS_EX_LAYERED)
                    _u32.SetLayeredWindowAttributes(hwnd, 0, 0, LWA_ALPHA)
                    _u32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
                    time.sleep(0.2)
                _u32.PostMessageW(hwnd, WM_ACTIVATE, 1, 0)
                _u32.PostMessageW(rwh, WM_SETFOCUS, 0, 0)
                time.sleep(0.1)
                put(c)
                for _ in range(25):                       # wait until the chat box has it
                    time.sleep(0.1)
                    if 'is-empty' not in str(_cur(c['editor'], 'ClassName') or 'is-empty'):
                        filled = True
                        break
                if filled:
                    time.sleep(0.15)
                    pat = c['button'].GetCurrentPattern(_uia()['Invoke'].Pattern)
                    pat.GetType().GetMethod('Invoke').Invoke(pat, None)
                    time.sleep(0.3)
            finally:
                _u32.PostMessageW(rwh, WM_KILLFOCUS, 0, 0)
                _u32.PostMessageW(hwnd, WM_ACTIVATE, 0, 0)
                if was_min:
                    _u32.ShowWindow(hwnd, SW_SHOWMINNOACTIVE)
                    _u32.SetLayeredWindowAttributes(hwnd, 0, 255, LWA_ALPHA)
                    _u32.SetWindowLongW(hwnd, GWL_EXSTYLE, old_ex)
                    _no_anim(hwnd, False)
                time.sleep(0.15)
                if not _give_back(prev):
                    time.sleep(0.2)
                    _give_back(prev)
            if filled:
                # Remember our own message as seen, so it is never read back as the player's.
                items = self._items(c)
                if items:
                    newest = max(m for m, _ in items)
                    if newest > self.last_id:
                        self.last_id = newest
                        self.save_last(newest)
            return filled

    def _send_one(self, text):
        from .channels import ChannelError
        self._active = time.time()

        def put(c):
            units = text.encode('utf-16-le')
            for i in range(0, len(units), 2):
                _u32.PostMessageW(c['rwh'], WM_CHAR, int.from_bytes(units[i:i + 2], 'little'), 1)
        if not self._in_window(put):
            raise ChannelError('QQ: the text did not reach the chat box')

    def typing(self, chat, sticker=False):
        pass                                    # QQ shows "typing" by itself while she types

    def send_sticker(self, db, chat, sid):
        """Paste the sticker's GIF as a file (QQ keeps it animated), then send. The player's clipboard
        text is put back afterwards."""
        file = stickers.path(sid)
        if not file or not Path(file).exists():
            return False
        old = _clip_text()

        def put(c):
            if _clip_set(file=Path(file).resolve()):
                _paste(c['rwh'])
        try:
            return self._in_window(put)
        finally:
            if old is not None:
                _clip_set(text=old)

    def close(self):
        pass

"""API keys in the Windows Credential Manager (only the logged-in Windows user can read them).

Uses the Windows API directly through ctypes, no extra packages. On other systems nothing is
stored: keys come from environment variables (see ENV), used by the headless server mode.
"""
import ctypes
import os

NAMES = ('telegram', 'deepseek', 'tavily')
PREFIX = 'Dafeiyu/'
_memory = {}

if os.name == 'nt':
    from ctypes import wintypes

    CRED_TYPE_GENERIC = 1
    CRED_PERSIST_LOCAL_MACHINE = 2

    class CREDENTIAL(ctypes.Structure):
        _fields_ = [
            ('Flags', wintypes.DWORD),
            ('Type', wintypes.DWORD),
            ('TargetName', wintypes.LPWSTR),
            ('Comment', wintypes.LPWSTR),
            ('LastWritten', wintypes.FILETIME),
            ('CredentialBlobSize', wintypes.DWORD),
            ('CredentialBlob', ctypes.POINTER(ctypes.c_ubyte)),
            ('Persist', wintypes.DWORD),
            ('AttributeCount', wintypes.DWORD),
            ('Attributes', ctypes.c_void_p),
            ('TargetAlias', wintypes.LPWSTR),
            ('UserName', wintypes.LPWSTR),
        ]

    _advapi = ctypes.WinDLL('advapi32', use_last_error=True)
    _CredWrite = _advapi.CredWriteW
    _CredWrite.argtypes = [ctypes.POINTER(CREDENTIAL), wintypes.DWORD]
    _CredWrite.restype = wintypes.BOOL
    _CredRead = _advapi.CredReadW
    _CredRead.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.POINTER(CREDENTIAL))]
    _CredRead.restype = wintypes.BOOL
    _CredDelete = _advapi.CredDeleteW
    _CredDelete.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    _CredDelete.restype = wintypes.BOOL
    _CredFree = _advapi.CredFree
    _CredFree.argtypes = [ctypes.c_void_p]
    _CredFree.restype = None


ENV = {'telegram': 'DAFEIYU_TELEGRAM_TOKEN', 'deepseek': 'DAFEIYU_DEEPSEEK_KEY', 'tavily': 'DAFEIYU_TAVILY_KEY'}


def available():
    """True when keys can be stored permanently (Windows)."""
    return os.name == 'nt'


def get(name):
    if not available():
        return _memory.get(name)
    pcred = ctypes.POINTER(CREDENTIAL)()
    if not _CredRead(PREFIX + name, CRED_TYPE_GENERIC, 0, ctypes.byref(pcred)):
        return None
    try:
        cred = pcred.contents
        blob = ctypes.string_at(cred.CredentialBlob, cred.CredentialBlobSize)
        return blob.decode('utf-8')
    finally:
        _CredFree(pcred)


def set(name, value):
    if not available():
        _memory[name] = value
        return
    data = value.encode('utf-8')
    buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    cred = CREDENTIAL()
    cred.Type = CRED_TYPE_GENERIC
    cred.TargetName = PREFIX + name
    cred.CredentialBlobSize = len(data)
    cred.CredentialBlob = ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte))
    cred.Persist = CRED_PERSIST_LOCAL_MACHINE
    cred.UserName = 'dafeiyu'
    if not _CredWrite(ctypes.byref(cred), 0):
        raise OSError('Could not save the key to Windows Credential Manager (error '
                      + str(ctypes.get_last_error()) + ')')


def delete(name):
    _memory.pop(name, None)
    if available():
        _CredDelete(PREFIX + name, CRED_TYPE_GENERIC, 0)


def remember_for_this_run(name, value):
    """Use a key without saving it anywhere."""
    _memory[name] = value


def load(name):
    """Key for this run: one typed in this session first, otherwise the saved one."""
    return _memory.get(name) or os.environ.get(ENV.get(name, ''), '').strip() or (get(name) if available() else None)

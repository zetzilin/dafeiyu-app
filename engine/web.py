"""Web tools: Tavily search + read-only page fetching. Standard library only.

Read-only by design: GET requests only, no forms, no logins, no downloads of non-text files.
Page text is untrusted data, never instructions.
"""
import ipaddress
import json
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser

from . import config, lang, memory
from .lang import fill

MAX_TOOL_ROUNDS = 4
PAGE_CHARS = 6000
UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36'

# Small, obvious blocklist. The model rules and DeepSeek's own safety do the rest.
BLOCKED_WORDS = ('porn', 'xvideos', 'xnxx', 'xhamster', 'onlyfans', 'casino', 'betting', 'bet365', 'gambl',
                 'torrent', 'thepiratebay', '1337x', 'rarbg', 'nyaa', 'darkweb', '.onion', 'warez',
                 'keygen', 'carding', 'hack-forum', 'hackforums')

def tools():
    return [
        {'type': 'function', 'function': {
            'name': 'web_search', 'description': lang.T.TOOL_SEARCH_DESC,
            'parameters': {'type': 'object', 'properties': {
                'query': {'type': 'string', 'description': lang.T.TOOL_SEARCH_ARG}}, 'required': ['query']}}},
        {'type': 'function', 'function': {
            'name': 'read_page', 'description': lang.T.TOOL_READ_DESC,
            'parameters': {'type': 'object', 'properties': {
                'url': {'type': 'string', 'description': lang.T.TOOL_READ_ARG}}, 'required': ['url']}}},
    ]


def daily_searches():
    return config.get('web', 'daily_searches')


class WebError(Exception):
    pass


# ---------- action log ----------

def ensure_table(db):
    db.execute('''CREATE TABLE IF NOT EXISTS actions (
        id INTEGER PRIMARY KEY,
        created_at TEXT,
        kind TEXT,          -- search | read
        arg TEXT,           -- query or url
        ok INTEGER,
        purpose TEXT,       -- chat | explore
        msg_id INTEGER,     -- user message that triggered it (chat)
        note TEXT           -- short result: titles / page title / error
    )''')
    # Fix reads logged with a bot-check page title before challenge detection existed.
    for aid, url, note in db.execute("SELECT id,arg,note FROM actions WHERE kind='read' AND ok=1").fetchall():
        if _is_challenge(note or '', ''):
            parts = urllib.parse.urlsplit(url)
            label = (parts.hostname or url).removeprefix('www.') + (lang.T.HOME_PAGE if parts.path in ('', '/') else lang.T.OTHER_PAGE)
            db.execute('UPDATE actions SET note=? WHERE id=?', (label, aid))
    db.commit()


def log_action(db, kind, arg, ok, purpose, msg_id, note):
    cur = db.execute('INSERT INTO actions(created_at,kind,arg,ok,purpose,msg_id,note) VALUES (?,?,?,?,?,?,?)',
                     (memory.iso(memory.now()), kind, arg[:500], 1 if ok else 0, purpose, msg_id, note[:300]))
    db.commit()
    return cur.lastrowid


def searches_today(db):
    """Searches used today (local date), chat and exploring together."""
    today = memory.now().strftime('%Y-%m-%d')
    return db.execute("SELECT COUNT(*) FROM actions WHERE kind='search' AND created_at LIKE ?",
                      (today + '%',)).fetchone()[0]


# ---------- safety ----------

def blocked(url):
    low = url.lower()
    return any(w in low for w in BLOCKED_WORDS)


def _public_host(host):
    """Refuse localhost / private network addresses (only the open internet)."""
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        raise WebError(lang.T.E_NOT_FOUND)
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split('%')[0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            raise WebError(lang.T.E_PRIVATE)


# ---------- search ----------

def search(query, key):
    body = json.dumps({'query': query, 'max_results': 5, 'search_depth': 'basic'}).encode('utf-8')
    req = urllib.request.Request('https://api.tavily.com/search', data=body, headers={
        'Content-Type': 'application/json', 'Authorization': 'Bearer ' + key})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.load(resp)
    except urllib.error.HTTPError as exc:
        raise WebError(fill(lang.T.E_SEARCH_HTTP, code=exc.code)) from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        raise WebError(lang.T.E_SEARCH_NET) from None
    results = []
    for r in data.get('results') or []:
        url = str(r.get('url') or '')
        if not url or blocked(url):
            continue
        results.append({'title': str(r.get('title') or '')[:120], 'url': url,
                        'snippet': str(r.get('content') or '')[:400]})
    return results


# ---------- reading ----------

class _Text(HTMLParser):
    SKIP = {'script', 'style', 'noscript', 'svg', 'nav', 'footer', 'header', 'form', 'aside', 'iframe'}
    BLOCK = {'p', 'div', 'br', 'li', 'h1', 'h2', 'h3', 'h4', 'tr', 'section', 'article'}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.skip, self.title, self._in_title = [], 0, '', False

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif tag == 'title':
            self._in_title = True
        elif tag in self.BLOCK:
            self.out.append('\n')

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        elif tag == 'title':
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self.skip:
            self.out.append(data)


def _clean(text):
    text = re.sub(r'[ \t\r\f\v]+', ' ', text)
    lines = [l.strip() for l in text.split('\n')]
    return '\n'.join(l for l in lines if len(l) > 1)


def _fetch(url, limit=2_000_000):
    req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8'})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            ctype = resp.headers.get('Content-Type', '')
            raw = resp.read(limit)
            charset = resp.headers.get_content_charset() or 'utf-8'
    except urllib.error.HTTPError as exc:
        raise WebError(fill(lang.T.E_PAGE_HTTP, code=exc.code)) from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        raise WebError(lang.T.E_PAGE_NET) from None
    return ctype, raw.decode(charset, errors='replace')


CHALLENGE_TITLES = ('client challenge', 'just a moment', 'attention required', 'access denied',
                    'are you a robot', 'verify you are human', 'security check', 'ddos-guard', '请稍候', '安全验证')


def _is_challenge(title, text):
    head = (title + ' ' + text[:300]).lower()
    return any(t in head for t in CHALLENGE_TITLES)


def read(url):
    """Return (title, text). Own fetch first; Jina Reader when the page needs JavaScript."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ('http', 'https') or not parts.hostname:
        raise WebError(lang.T.E_SCHEME)
    if blocked(url):
        raise WebError(lang.T.E_BLOCKED)
    _public_host(parts.hostname)
    title, text = '', ''
    try:
        ctype, body = _fetch(url)
        if 'html' in ctype or body.lstrip()[:1] == '<':
            p = _Text()
            p.feed(body)
            title, text = p.title.strip(), _clean(''.join(p.out))
        elif ctype.startswith('text/') or 'json' in ctype:
            text = _clean(body)
        else:
            err = WebError(fill(lang.T.E_NOT_TEXT, type=ctype.split(';')[0]))
            err.final = True
            raise err
    except WebError as exc:
        if getattr(exc, 'final', False):
            raise
    if _is_challenge(title, text):           # bot-check page, not the real content
        title, text = '', ''
    if len(text) < 300:                      # empty shell -> let Jina render it
        try:
            _, body = _fetch('https://r.jina.ai/' + url)
            m = re.search(r'^Title:\s*(.+)$', body, re.M)
            jina_title = m.group(1).strip() if m else ''
            body = _clean(body.split('Markdown Content:', 1)[-1])
            if len(body) > len(text) and not _is_challenge(jina_title, body):
                title, text = jina_title or title, body
        except WebError:
            pass
    if len(text) < 50:
        raise WebError(lang.T.E_NO_TEXT)
    return title[:150], text[:PAGE_CHARS]


# ---------- tool runner ----------

def run_tool(db, name, args, key, purpose, msg_id, state):
    """Execute one tool call; returns text for the model. state tracks per-turn reads."""
    if name == 'web_search':
        query = str(args.get('query') or '').strip()
        if not query:
            return lang.T.R_EMPTY_QUERY
        if not key:
            return lang.T.R_NO_KEY
        limit = daily_searches() - state.get('reserve', 0)
        if 'max_searches' in state and state.get('searches', 0) >= state['max_searches']:
            return lang.T.R_ROUND_LIMIT
        if searches_today(db) >= limit:
            if purpose != 'chat':
                return lang.T.R_SELF_LIMIT
            log_action(db, 'search', query, False, purpose, msg_id, 'daily limit')
            return fill(lang.T.R_DAILY_LIMIT, n=daily_searches())
        state['searches'] = state.get('searches', 0) + 1
        try:
            results = search(query, key)
        except WebError as exc:
            log_action(db, 'search', query, False, purpose, msg_id, str(exc))
            return fill(lang.T.R_SEARCH_FAIL, err=exc)
        log_action(db, 'search', query, True, purpose, msg_id,
                   ' | '.join(r['title'] for r in results)[:300] or '-')
        if not results:
            return lang.T.R_NO_RESULTS
        return (lang.T.R_RESULTS + '\n' +
                '\n\n'.join(str(i + 1) + '. ' + r['title'] + '\n' + r['url'] + '\n' + r['snippet']
                            for i, r in enumerate(results)))
    if name == 'read_page':
        url = str(args.get('url') or '').strip()
        if state.get('reads', 0) >= state.get('reads_limit', config.get('web', 'reads_per_reply')):
            return lang.T.R_READ_LIMIT
        state['reads'] = state.get('reads', 0) + 1
        try:
            title, text = read(url)
        except WebError as exc:
            log_action(db, 'read', url, False, purpose, msg_id, str(exc))
            return fill(lang.T.R_READ_FAIL, err=exc)
        log_action(db, 'read', url, True, purpose, msg_id, title or lang.T.NO_TITLE)
        return fill(lang.T.R_PAGE, title=title, url=url, text=text)
    return lang.T.R_NO_TOOL


def chat_with_tools(llm_raw, messages, db, key, purpose, msg_id, on_tool=None, state=None):
    """Tool loop. llm_raw(messages, tools) -> assistant message dict. Returns final text."""
    state = {} if state is None else state
    for _ in range(MAX_TOOL_ROUNDS):
        msg = llm_raw(messages, tools())
        calls = msg.get('tool_calls') or []
        if not calls:
            return msg.get('content') or ''
        messages.append(msg)                 # keep the model's own message as returned
        for call in calls:
            fn = call.get('function') or {}
            try:
                args = json.loads(fn.get('arguments') or '{}')
            except ValueError:
                args = {}
            if on_tool:
                on_tool(fn.get('name'), args)
            result = run_tool(db, fn.get('name'), args, key, purpose, msg_id, state)
            messages.append({'role': 'tool', 'tool_call_id': call.get('id'), 'content': result})
    messages.append({'role': 'system', 'content': lang.T.R_TOOLS_DONE})
    msg = llm_raw(messages, None)
    return msg.get('content') or ''

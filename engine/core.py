"""The engine: messages from Telegram and QQ, replies, memory, proactive messages and self-browsing.

Engine(log=callback).run() blocks until stop() is called (from another thread) or Ctrl+C.
Keys come from engine.secrets, numbers from engine.config, texts from engine.lang.
"""
import json
import queue
import re
import secrets as pysecrets
import sqlite3
import threading
import time
import urllib.error
import urllib.request

from . import balance, channels, config, explore, games, lang, memory, pause, persona as persona_file, proactive, qqwin, secrets, stats, stickers, style, tidy, web


class ApiError(Exception):
    pass


OWNER_KEY = {'tg': 'owner', 'qq': 'owner_qq'}     # settings row holding each channel's bound account


def request(url, payload=None, key=None, timeout=90):
    service = 'Telegram' if url.startswith('https://api.telegram.org/') else 'DeepSeek'
    headers = {'Content-Type': 'application/json'}
    if key:
        headers['Authorization'] = 'Bearer ' + key
    data = None if payload is None else json.dumps(payload).encode('utf-8')
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        # Never print URLs or response bodies: Telegram URLs contain the token.
        raise ApiError(service + ': HTTP ' + str(exc.code)) from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise ApiError(service + ': Network connection failed') from None


def check_telegram(token):
    """Return the bot's @username, or raise ApiError."""
    result = request('https://api.telegram.org/bot' + token + '/getMe', {}, timeout=30)
    if not result.get('ok'):
        raise ApiError('Telegram rejected the token')
    return result['result'].get('username', '')


def check_deepseek(key):
    """Return the list of model ids available to this key, or raise ApiError."""
    models = request('https://api.deepseek.com/models', key=key, timeout=30)
    names = [m['id'] for m in models.get('data', [])]
    if not names:
        raise ApiError('No DeepSeek models available')
    return names


def check_tavily(key):
    """One basic search (1 credit) to prove the key works; raises ApiError."""
    body = json.dumps({'query': 'hello', 'max_results': 1, 'search_depth': 'basic'}).encode('utf-8')
    req = urllib.request.Request('https://api.tavily.com/search', data=body, headers={
        'Content-Type': 'application/json', 'Authorization': 'Bearer ' + key})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            json.load(resp)
    except urllib.error.HTTPError as exc:
        raise ApiError('Tavily: HTTP ' + str(exc.code)) from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        raise ApiError('Tavily: Network connection failed') from None


def default_model(names):
    return next((m for m in ['deepseek-flash', 'deepseek-chat'] if m in names), names[0])


def load_persona():
    """Persona text before the example marker is the system prompt; examples become chat turns."""
    text, _ = persona_file.upgrade(config.ensure_persona().read_text(encoding='utf-8'))
    text, _ = persona_file.strip_header(text)
    rules, _, examples = text.partition(lang.T.EXAMPLE_MARK)
    return rules.strip(), parse_examples(examples)


def parse_examples(text):
    turns = []
    for line in text.splitlines():
        line = line.strip()
        for prefix, role in ((lang.T.EXAMPLE_USER, 'user'), (lang.T.EXAMPLE_SELF, 'assistant')):
            if line.startswith(prefix):
                content = line[len(prefix):].strip()
                if turns and turns[-1]['role'] == role:
                    turns[-1]['content'] += '\n' + content   # consecutive lines = separate bubbles
                else:
                    turns.append({'role': role, 'content': content})
    while turns and turns[-1]['role'] == 'user':
        turns.pop()
    if not turns:
        return []
    return ([{'role': 'system', 'content': lang.T.EXAMPLES_START}] + turns +
            [{'role': 'system', 'content': lang.T.EXAMPLES_END}])


KAOMOJI_RE = re.compile(r'[(（][^()（）\n]{1,16}[)）][^\s(（]{0,3}')


def kaomoji_off(history):
    """Decided by the program at the persona's kaomoji level (see style.py)."""
    return style.kaomoji_off(next((c for _, r, c in reversed(history) if r == 'assistant'), ''))


def recent_kaomoji(history, replies=5):
    """Kaomoji in her last few replies, so she can vary them (action notes like "(尾巴拍拍)" are skipped)."""
    found = []
    for _, role, content in reversed(history):
        if role != 'assistant':
            continue
        for k in KAOMOJI_RE.findall(content):
            if not re.search(r'[\u4e00-\u9fff]|[A-Za-z]{3}', k) and k not in found:
                found.append(k)
        replies -= 1
        if replies <= 0:
            break
    return found


def bubbles(reply, limit=None):
    """Split a reply into chat bubbles: one per line, like a person texting."""
    limit = limit or config.get('chat', 'max_bubbles')
    if '```' in reply:                    # keep code intact
        return [reply.strip()]
    lines = [l.strip() for l in reply.splitlines() if l.strip()]
    lines = [l[len(lang.T.EXAMPLE_SELF):].strip() if l.startswith(lang.T.EXAMPLE_SELF) else l for l in lines]
    lines = [l for l in lines if l]
    if len(lines) > limit:                # never spam: fold the tail into the last bubble
        lines = lines[:limit - 1] + ['\n'.join(lines[limit - 1:])]
    return lines or [reply.strip()]


class Engine:
    def __init__(self, log=print):
        self._log_cb = log
        self._stop = threading.Event()
        self.tidy_request = False
        self.status = {'running': False, 'starting': False, 'bot': '', 'bind_code': '', 'bound': False,
                       'web': False, 'model': '', 'error': '', 'started_at': ''}

    # ---------- plumbing ----------

    def log(self, *parts):
        line = ' '.join(str(p) for p in parts)
        stamp = memory.now()
        try:
            with open(config.data_dir() / 'logs' / (stamp.strftime('%Y-%m-%d') + '.log'), 'a',
                      encoding='utf-8') as f:
                f.write(stamp.strftime('%H:%M:%S ') + line + '\n')
        except OSError:
            pass
        self._log_cb(line)

    # ---------- main ----------

    def run(self):
        config.load()
        lang.use(config.S['language'], config.S['name'] or None)
        token, key, tavily = secrets.load('telegram'), secrets.load('deepseek'), secrets.load('tavily')
        use_qq = bool(config.get('qq', 'enabled'))     # she lives on one app: Telegram or QQ
        if not key:
            raise ApiError('A DeepSeek key is required')
        if not use_qq and not token:
            raise ApiError('Telegram and DeepSeek keys are required')
        if not config.get('web', 'enabled'):
            tavily = None
        self.token, self.key, self.tavily = token, key, tavily

        bot_name = ''
        if not use_qq:
            bot_name = check_telegram(token)
            self.log('Telegram OK: @' + bot_name)
            if self.tg('getWebhookInfo').get('url'):
                raise ApiError('This bot has a webhook configured; remove it first')
        names = check_deepseek(key)
        model = config.S['model'] if config.S['model'] in names else default_model(names)
        self.model = model
        self.log('DeepSeek OK, model:', model)

        self.db = db = sqlite3.connect(config.db_path(), check_same_thread=False)
        backup = config.data_dir() / 'backups' / ('chat.backup-' + memory.now().strftime('%Y%m%d-%H%M%S') + '.sqlite3')
        if memory.migrate(db, backup):
            self.log('Database ready. Backup:', backup.name)
        memory.persona_v1(db)                   # legacy fixes for old databases; no-ops on new ones
        memory.retire_suppressed(db)
        web.ensure_table(db)
        explore.ensure_table(db)
        memory.fresh_context(db, 'context_reset_persona_v2')

        self.reload_persona(force=True)
        stickers.start_download(self.log)

        self.channels = {} if use_qq else {'tg': channels.Telegram(self.tg, token)}
        self.inbox = queue.Queue()
        self.start_qq()
        unbound = [c for c in self.channels if not self.owner_of(c)]
        code = pysecrets.token_urlsafe(12) if unbound else ''
        self.status.update(running=True, starting=False, bot=bot_name, bind_code=code, bound=bool(self.setting('owner')),
                           qq_bound=bool(self.owner_of('qq')), web=bool(tavily), model=model, error='',
                           started_at=memory.iso(memory.now()))
        if 'tg' in unbound:
            self.log('Telegram not bound yet. Send this in a private chat with @' + bot_name + ':  /bind ' + code)
        proactive.schedule_next(db, memory.now(), first=True)
        try:
            if not use_qq:
                self.tg('setMyCommands', {'commands': [
                    {'command': 'status', 'description': lang.T.CMD_STATUS},
                    {'command': 'pause', 'description': lang.T.CMD_PAUSE},
                    {'command': 'resume', 'description': lang.T.CMD_RESUME},
                    {'command': 'game', 'description': lang.T.CMD_GAME}]})
        except ApiError:
            pass
        self.log('Running. Web search:', 'on' if tavily else 'off', '| proactive:',
                 'on' if config.get('proactive', 'enabled') else 'off', '| explore:',
                 'on' if tavily and config.get('explore', 'enabled') else 'off')

        if 'tg' in self.channels:
            offset = int(self.setting('offset') or 0)
            threading.Thread(target=self.channels['tg'].poll, args=(self.inbox, offset, self._stop, self.poll_error),
                             daemon=True).start()
        if 'qq' in self.channels:
            threading.Thread(target=self.channels['qq'].poll, args=(self.inbox, self._stop, self.qq_state),
                             daemon=True).start()
        try:
            while not self._stop.is_set():
                try:
                    ch, mark, msg = self.inbox.get(timeout=20)
                except queue.Empty:
                    self.reload_persona()
                    self.tidy_memory(idle_only=True)
                    self.tidy_long()
                    self.wander()
                    self.reach_out()
                    continue
                if ch == 'stop':
                    break
                if ch == 'qq_mark':
                    self.save('qq_last_id', str(mark))
                    continue
                if ch == 'tg' and mark:
                    # Consume each update once to avoid repeating paid model requests on restart.
                    self.save('offset', mark)
                if msg:
                    self.reload_persona()
                    self.handle(msg)
        finally:
            self.status.update(running=False, stopping=False, bind_code='')
            db.close()
            self.log('Stopped.')

    def poll_error(self, exc):
        """Called by the Telegram thread. Returns how long to wait before polling again.
        A network outage is logged once when it starts and once when it ends, not on every retry."""
        fails = getattr(self, '_poll_fails', 0)
        if exc is None:
            if self.status.get('error') == 'conflict':
                self.status['error'] = ''
            if fails:
                mins = (time.time() - self._poll_since) / 60
                self.log('Polling: connection is back (was down for about', max(1, round(mins)), 'minute(s)).')
                self._poll_fails = 0
            return 0
        if 'HTTP 409' in str(exc):
            # Another program is polling this bot (old start.cmd, another computer...).
            self.status['error'] = 'conflict'
            self.log('Polling: another program is using this Telegram bot (HTTP 409). Retrying in 30 seconds.')
            return 30
        if not fails:
            self._poll_since = time.time()
            self.log('Polling:', exc, '- retrying quietly until the connection is back.')
        self._poll_fails = fails + 1
        return min(60, 5 * 2 ** min(fails, 4))          # 5, 10, 20, 40, 60, 60 ... seconds

    # ---------- QQ ----------

    def owner_of(self, ch):
        """The bound account on a channel: a Telegram user id, or for QQ the chat name picked in the launcher."""
        if ch == 'qq':
            return str(config.get('qq', 'contact') or '')
        return self.setting(OWNER_KEY[ch])

    def start_qq(self):
        """She lives on QQ: watch the chat with the player in the QQ window on this computer."""
        self.status.update(qq='', qq_name='')
        if not config.get('qq', 'enabled'):
            return None
        contact = self.owner_of('qq')
        if not contact:
            self.status['qq'] = 'unbound'
            self.log('QQ: no chat picked yet. Finish the QQ steps in the launcher (Settings > Chat app).')
            return None
        # The newest message id is saved by the main loop (one thread writes the database).
        qq = qqwin.QQWin(contact, self.setting('qq_last_id'), lambda mid: self.inbox.put(('qq_mark', mid, None)), self.log)
        self.channels['qq'] = qq
        self.status.update(qq='starting', qq_name=contact)
        return qq

    def qq_state(self, state):
        """Called by the QQ thread when the chat window is found, lost, or QQ closes."""
        self.status['qq'] = state
        words = {'ok': 'QQ OK: watching the chat with ' + self.owner_of('qq') + '.',
                 'no_qq': 'QQ is not running. She will pick the chat up again once QQ is open.',
                 'no_chat': 'QQ: the chat window with ' + self.owner_of('qq') + ' is not open (it may be minimized, '
                            'but not closed). She reopens it when you are away from the keyboard.',
                 'error': ''}
        if words.get(state):
            self.log(words[state])

    def stop(self):
        self._stop.set()
        inbox = getattr(self, 'inbox', None)
        if inbox:
            inbox.put(('stop', None, None))

    # ---------- helpers ----------

    def reload_persona(self, force=False):
        """Pick up edits from the launcher (persona file, name) without a restart."""
        try:
            mtime = config.persona_path().stat().st_mtime if config.persona_path().exists() else 0
        except OSError:
            mtime = 0
        name = config.S['name'] or None
        if not force and mtime == getattr(self, '_persona_mtime', None) and name == getattr(self, '_name', None):
            return
        self._persona_mtime, self._name = mtime, name
        lang.use(config.S['language'], name)
        persona, self.examples = load_persona()
        try:
            text = config.persona_path().read_text(encoding='utf-8') if config.persona_path().exists() else ''
            found = persona_file.emoji_level(persona_file.parse(text)['sections']) if text else 'normal'
        except Exception:
            found = 'normal'
        style.level = found if found in style.CHANCE else 'normal'     # hand-edited line: the middle rate
        caps = lang.T.CAPABILITIES_WEB + '\n\n' + lang.T.WEB_RULES if self.tavily else lang.T.CAPABILITIES
        self.system_base = persona + '\n\n' + caps
        if not force:
            self.log('Persona reloaded.')

    def tg(self, method, payload=None, timeout=40):
        result = request('https://api.telegram.org/bot' + self.token + '/' + method, payload or {}, timeout=timeout)
        if not result.get('ok'):
            raise ApiError('Telegram rejected request')
        return result['result']

    def setting(self, name):
        row = self.db.execute('SELECT value FROM settings WHERE name=?', (name,)).fetchone()
        return row[0] if row else None

    def save(self, name, value):
        self.db.execute('INSERT OR REPLACE INTO settings VALUES (?,?)', (name, str(value)))
        self.db.commit()

    def llm(self, messages, max_tokens=None, json_mode=False):
        payload = {'model': self.model, 'messages': messages,
                   'max_tokens': max_tokens or config.get('chat', 'max_reply_tokens')}
        if json_mode:
            # Background jobs (memory, tidying, planning) are filling in a form: a short think is enough, and
            # it leaves room in max_tokens for the answer itself. Chat replies keep the default.
            payload['response_format'] = {'type': 'json_object'}
            payload['reasoning_effort'] = 'low'
        result = request('https://api.deepseek.com/chat/completions', payload, self.key)
        choice = result['choices'][0]
        content = choice['message'].get('content')
        if not content:
            raise ApiError('Model returned no text (finish: ' + str(choice.get('finish_reason')) + ')')
        return content

    def llm_raw(self, messages, tools=None, max_tokens=None):
        payload = {'model': self.model, 'messages': messages,
                   'max_tokens': max_tokens or config.get('chat', 'max_reply_tokens')}
        if tools:
            payload['tools'] = tools
        result = request('https://api.deepseek.com/chat/completions', payload, self.key, timeout=120)
        msg = result['choices'][0]['message']
        out = {'role': 'assistant', 'content': msg.get('content') or ''}
        for extra in ('tool_calls', 'reasoning_content'):   # must be sent back unchanged
            if msg.get(extra):
                out[extra] = msg[extra]
        return out

    def send(self, ch, chat, text):
        try:
            self.channels[ch].send(chat, text)
        except channels.ChannelError as exc:
            raise ApiError(str(exc)) from None

    def prepare(self, reply, asked_for=False):
        """Split off a sticker request. Returns (text, sticker id or None, line to keep in history).
        A tag is always removed from the text, even when no sticker may be sent right now."""
        text, asked = stickers.split_tags(reply)
        sid = stickers.pick(self.db, asked[0]) if asked and stickers.allowed(self.db, asked_for) else None
        name = stickers.mood_names().get(asked[0], '') if sid else ''
        return text, sid, stickers.tag_line(name) if sid else ''

    def deliver(self, ch, chat, text, sid):
        """Send the text bubbles, then the sticker (if any). A sticker problem never breaks the reply."""
        if text:
            self.send_bubbles(ch, chat, text)
        sent = False
        if sid:
            try:
                self.channels[ch].typing(chat, sticker=True)
                sent = self.channels[ch].send_sticker(self.db, chat, sid)
            except Exception as exc:
                self.log('Sticker failed:', type(exc).__name__)
        stickers.note_reply(self.db, sent)
        return sent

    def send_bubbles(self, ch, chat, reply):
        parts = bubbles(reply)
        for i, part in enumerate(parts):
            if i:
                self.channels[ch].typing(chat)
                time.sleep(min(3.0, 0.8 + 0.06 * len(part)))   # "typing" pause between bubbles
            self.send(ch, chat, part)
        return parts

    def owner_target(self):
        """Where to reach the player first: the channel they last wrote from, else any bound one."""
        last = self.setting('last_channel') or 'tg'
        order = [last] + [c for c in ('tg', 'qq') if c != last]
        for ch in order:
            owner = self.owner_of(ch)
            if owner and ch in self.channels and (ch != 'qq' or self.status.get('qq') == 'ok'):
                return ch, (int(owner) if ch == 'tg' else owner)
        return None

    # ---------- background work ----------

    def tidy_memory(self, idle_only=False):
        if not memory.due(self.db, idle_only):
            return
        try:
            stats = memory.consolidate(self.db, self.llm, debug_path=config.data_dir() / 'logs' / 'memory_failed.txt')
            if stats:
                self.log('Memory consolidated:', ', '.join(k + ' ' + str(v) for k, v in stats.items()))
        except Exception as exc:
            self.log('Memory consolidation failed:', type(exc).__name__,
                     str(exc) if isinstance(exc, (ApiError, ValueError)) else '',
                     '(retry in', memory.RETRY_MINUTES, 'min)')

    def tidy_long(self):
        """Fold old browsing into weekly reviews and merge repeated memories, once enough has piled up."""
        force, self.tidy_request = self.tidy_request, False
        tidy.ensure_columns(self.db)
        expired = tidy.expire_promises(self.db)
        if expired:
            self.log('Put away', expired, 'old promise(s) nobody mentioned for a week.')
        faded = tidy.put_away_faded(self.db)
        if faded:
            self.log('Put away', faded, 'faded browsing interest(s).')
        gone = tidy.purge(self.db)
        if gone:
            self.log('Deleted', gone, 'archived item(s) older than', config.get('memory', 'archive_days'), 'day(s).')
        old = tidy.purge_chat(self.db)
        if old:
            self.log('Deleted', old, 'raw chat message(s) older than', config.get('memory', 'chat_days'),
                     'day(s); they live on in memories and summaries.')
        if not force and not tidy.due(self.db):
            return
        self.status['activity'] = 'tidy'
        # The launcher shows this as a progress bar on the Memory page.
        self.status['tidy'] = {'state': 'running', 'phase': 'backup', 'label': '', 'step': 0, 'steps': 0}

        def progress(phase, label, n, total):
            self.status['tidy'] = {'state': 'running', 'phase': phase, 'label': label, 'step': n, 'steps': total}
        try:
            result = tidy.run(self.db, self.llm, force=force, log=self.log, progress=progress)
            if result:
                self.log('Long-term tidy:', ', '.join(k + ' ' + str(v) for k, v in result.items()))
                self.status['tidy'] = {'state': 'done', 'result': result}
            else:
                if force:
                    self.log('Long-term tidy: nothing to tidy yet.')
                self.status['tidy'] = {'state': 'nothing'}
        except Exception as exc:
            self.log('Long-term tidy failed:', type(exc).__name__,
                     str(exc) if isinstance(exc, (ApiError, ValueError)) else '', '(retry later)')
            self.status['tidy'] = {'state': 'failed', 'error': type(exc).__name__}
        finally:
            self.status['activity'] = ''

    def wander(self):
        if not self.tavily or not explore.due(self.db):
            return
        self.status['activity'] = 'explore'      # the launcher shows a little magnifier meanwhile
        try:
            result = explore.run(self.db, self.llm, self.llm_raw, self.system_base, self.tavily)
            self.log('Explore:', result or 'woke up, did not feel like browsing.')
        except Exception as exc:
            self.log('Explore failed:', type(exc).__name__, str(exc) if isinstance(exc, (ApiError, ValueError)) else '')
        finally:
            self.status['activity'] = ''

    def reach_out(self):
        target = self.owner_target()
        if not target:
            return
        try:
            nudge = proactive.check(self.db)
            if not nudge:
                return
            invite = games.pick(self.db) if nudge in ('first', 'missed') and games.invite_due(self.db) else None
            text, shared_id = proactive.decide(self.db, self.llm, self.system_base, self.examples, nudge, invite=invite)
            if text and invite:
                text = games.invited(self.db, invite, text)
                self.log('Game: invited them to', invite + '.')
            elif text:
                text = games.split(text)[0]
            if not text:
                self.log('Proactive: woke up, chose to stay quiet.')
                return
            text, sid, tag = self.prepare(text)
            if not text and not sid:
                self.log('Proactive: woke up, chose to stay quiet.')
                return
            parts = bubbles(text) if text else []
            proactive.record(self.db, '\n'.join(parts + ([tag] if tag else [])))
            self.deliver(target[0], target[1], text, sid)
            told = set(explore.mark_mentioned(self.db, text))
            if shared_id:
                explore.mark_shared(self.db, shared_id)
                told.add(shared_id)
            if told:
                explore.note_share(self.db)
            shared_id = shared_id or bool(told)
            self.log('Proactive: sent', len(parts), 'message(s).' + (' (shared something she read)' if shared_id else ''))
        except Exception as exc:
            self.log('Proactive failed:', type(exc).__name__, str(exc) if isinstance(exc, (ApiError, ValueError)) else '')

    # ---------- incoming message ----------

    def handle(self, msg):
        ch, uid, chat, text = msg['ch'], msg['uid'], msg['chat'], msg.get('text', '')
        owner = self.owner_of(ch)
        mid = None
        try:
            if not owner:
                code = self.status['bind_code']
                if code and text.strip() == '/bind ' + code and uid:
                    self.save(OWNER_KEY[ch], uid)
                    self.save('last_channel', ch)
                    self.status.update(bound=True)
                    if all(self.owner_of(c) for c in self.channels):
                        self.status['bind_code'] = ''
                    self.send(ch, chat, lang.T.BIND_OK)
                    self.log('Bound to a', 'Telegram' if ch == 'tg' else 'QQ', 'account.')
                return
            if uid != owner:
                return
            self.save('last_channel', ch)
            if not text and msg.get('kind') == 'sticker':
                text = lang.fill(lang.T.GOT_STICKER, emoji=msg.get('emoji', ''))
            elif not text and msg.get('kind') == 'gif':
                text = lang.T.GOT_GIF
            elif not text and msg.get('kind') == 'picture':
                text = lang.T.GOT_PICTURE
            if not text:
                self.send(ch, chat, lang.T.TEXT_ONLY)
                return
            if text == '/start':
                self.send(ch, chat, lang.T.START)
                return
            if text.startswith('/'):
                command, _, arg = text[1:].partition(' ')
                command = command.split('@')[0].lower()
                if command in ('status', 'pause', 'resume'):
                    self.command(ch, chat, command, arg)
                    return
            if len(text) > 6000:
                self.send(ch, chat, lang.T.TOO_LONG)
                return
            db = self.db
            history = memory.recent(db)
            sent = memory.from_timestamp(msg.get('date') or time.time())
            mid = memory.log_user(db, text, sent, msg.get('mid') if ch == 'tg' else None)
            # Retrieval looks at the new message plus the previous user line.
            prev = next((c for _, r, c in reversed(history) if r == 'user'), '')
            system = memory.build_system(db, self.system_base, text + '\n' + prev, history[0][0] if history else None)
            used = recent_kaomoji(history)
            if kaomoji_off(history):
                system += '\n' + lang.T.KAOMOJI_SKIP       # the program, not the model, decides: about half the time
            elif used:
                system += '\n' + lang.fill(lang.T.KAOMOJI_USED, items=' '.join(used))
            single = style.one_bubble(text)
            if single:
                system += '\n' + lang.T.ONE_BUBBLE
            reaction = explore.share_reaction(db, text)
            if reaction:
                self.log('Share landed', reaction + ('; sharing less for a while.' if reaction == 'cold' else '.'))
            if explore.share_cold(db):
                system += '\n' + lang.T.SHARE_QUIET     # the program noticed: no fun facts this time
            game, asked_now = (games.current(db), False) if games.enabled() else (None, False)
            if not game and games.enabled():
                want = games.asked(text)
                if want:
                    game, asked_now = games.start(db, games.pick(db) if want == 'any' else want), True
                    self.log('Game: started', game['id'], '(they asked).')
            if game:
                system += '\n' + games.prompt(game, asked_now)
            want_sticker = stickers.wanted(text)
            offer = stickers.prompt_line(db, want_sticker)
            if offer:
                system += '\n' + offer
            messages = [{'role': 'system', 'content': system}] + self.examples
            messages += [{'role': r, 'content': c} for _, r, c in history]
            messages.append({'role': 'user', 'content': text})
            self.channels[ch].typing(chat)
            if self.tavily:
                def on_tool(name, args):
                    self.channels[ch].typing(chat)
                    self.log('Web:', name)
                reply = web.chat_with_tools(self.llm_raw, messages, db, self.tavily, 'chat', mid, on_tool)
            else:
                reply = self.llm(messages)
            reply, outcome = games.after(db, reply) if game else (games.split(reply)[0], None)
            if outcome:
                self.log('Game:', game['id'], 'declined.' if outcome == 'declined' else 'over after ' + str(game.get('round', 0) + 1) + ' round(s).')
            reply, sid, tag = self.prepare(reply, want_sticker)
            if single:
                reply = style.merge_bubbles(reply)
            if not reply.strip() and not sid:
                raise ApiError('Model returned no text')
            parts = bubbles(reply) if reply.strip() else []
            # Store what was actually sent, one bubble per line, so history keeps the style.
            memory.complete(db, mid, '\n'.join(parts + ([tag] if tag else [])))
            mid = None
            self.deliver(ch, chat, reply, sid)
            # Finds she brought up in chat count as told, so she won't repeat them later.
            explore.mark_mentioned(db, reply)
            self.log('Reply completed.')
            self.tidy_memory()
        except (ApiError, channels.ChannelError, KeyError, ValueError) as exc:
            if mid:
                memory.fail(self.db, mid)
            self.log('Request failed:', exc)
            no_money = 'HTTP 402' in str(exc)
            if no_money:
                self.status['error'] = 'no_balance'
                balance.forget()
            try:
                self.send(ch, chat, lang.fill(lang.T.NO_BALANCE, self=self.self_call()) if no_money else lang.T.FAILED)
            except ApiError:
                pass
            return
        if self.status.get('error') == 'no_balance':
            self.status['error'] = ''

    # ---------- commands ----------

    def self_call(self):
        return config.S.get('self_call') or lang.T.SELF_CALL

    def command(self, ch, chat, command, arg):
        me = self.self_call()
        if command == 'pause':
            minutes = pause.parse_duration(arg)
            if minutes == -1:
                self.send(ch, chat, lang.fill(lang.T.PAUSE_BAD, self=me))
                return
            end = pause.set_for(minutes)
            if end == 'forever':
                reply = lang.fill(lang.T.PAUSE_FOREVER, self=me)
            else:
                span = (lang.fill(lang.T.SPAN_D, n=round(minutes / 1440, 1)).replace('.0', '') if minutes >= 1440 else
                        lang.fill(lang.T.SPAN_H, n=round(minutes / 60, 1)).replace('.0', '') if minutes >= 60 else
                        lang.fill(lang.T.SPAN_M, n=minutes))
                reply = lang.fill(lang.T.PAUSE_FOR, self=me, span=span, until=lang.T.until_text(end))
            self.log('Paused from chat:', 'until resumed' if end == 'forever' else memory.iso(end))
        elif command == 'resume':
            was = pause.active()
            pause.clear()
            reply = lang.fill(lang.T.RESUMED if was else lang.T.NOT_PAUSED, self=me)
            if was:
                self.log('Resumed from chat.')
        else:
            reply = self.status_text()
        self.send_bubbles(ch, chat, reply)

    def status_text(self):
        me = self.self_call()
        end = pause.until()
        if end == 'forever':
            lines = [lang.fill(lang.T.ST_PAUSED_FOREVER, self=me)]
        elif end:
            lines = [lang.fill(lang.T.ST_PAUSED, self=me, until=lang.T.until_text(end))]
        else:
            lines = [lang.fill(lang.T.ST_AWAKE, self=me)]
        today = stats.today()
        lines.append(lang.fill(lang.T.ST_TODAY, chats=today['chats'], pro=today['proactive'], exp=today['explores']))
        parts = []
        if self.tavily:
            parts.append(lang.fill(lang.T.ST_SEARCH, used=today['searches'], daily=config.get('web', 'daily_searches')))
        info = balance.get(self.key)
        if info:
            parts.append(lang.fill(lang.T.ST_BALANCE, total='%.2f' % info['total'], spent='%.2f' % info['spent_today']))
        if parts:
            lines.append(lang.T.ST_SEP.join(parts))
        if info and info['low']:
            lines.append(lang.T.ST_LOW)
        return '\n'.join(lines)

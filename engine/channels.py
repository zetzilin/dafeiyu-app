"""Where messages come from and go to.

Two channels share one inbox, so she is the same person (same memory, same mood) on both:
- Telegram: the bot API, long polling in its own thread (this file).
- QQ: her own account in the QQ app on this computer, read and typed through its window (qqwin.py).

Every incoming message becomes a plain dict:
    {'ch': 'tg' | 'qq', 'uid': str, 'chat': id to reply to, 'text': str, 'date': unix time,
     'mid': message id or None, 'kind': 'text' | 'sticker' | 'gif' | 'other', 'emoji': str}
"""
import time

from . import stickers


class ChannelError(Exception):
    pass


# ---------- Telegram ----------

class Telegram:
    name = 'tg'
    chunk = 1800                        # conservative, also fits Telegram's UTF-16 limit

    def __init__(self, call, token):
        self.call = call                # engine.tg(method, payload, timeout)
        self.token = token

    def send(self, chat, text):
        for pos in range(0, len(text), self.chunk):
            self.call('sendMessage', {'chat_id': chat, 'text': text[pos:pos + self.chunk]})

    def typing(self, chat, sticker=False):
        try:
            self.call('sendChatAction', {'chat_id': chat, 'action': 'choose_sticker' if sticker else 'typing'})
        except Exception:
            pass

    def send_sticker(self, db, chat, sid):
        return stickers.send(db, self.token, chat, sid, self.call)

    @staticmethod
    def parse(update):
        msg = update.get('message') or {}
        if msg.get('chat', {}).get('type') != 'private':
            return None
        kind, emoji = 'text', ''
        if msg.get('sticker'):
            kind, emoji = 'sticker', msg['sticker'].get('emoji', '')
        elif msg.get('animation'):
            kind = 'gif'
        elif not msg.get('text'):
            kind = 'other'
        return {'ch': 'tg', 'uid': str(msg.get('from', {}).get('id', '')), 'chat': msg['chat']['id'],
                'text': msg.get('text', ''), 'date': msg.get('date') or time.time(),
                'mid': msg.get('message_id'), 'kind': kind, 'emoji': emoji}

    def poll(self, inbox, offset, stop, on_error):
        """Runs in its own thread: long-poll Telegram and put each message in the inbox."""
        while not stop.is_set():
            try:
                updates = self.call('getUpdates', {'offset': offset, 'timeout': 20,
                                                   'allowed_updates': ['message']}, 35)
                on_error(None)
            except Exception as exc:
                wait = on_error(exc)
                stop.wait(wait)
                continue
            for update in updates:
                offset = update['update_id'] + 1
                inbox.put(('tg', offset, self.parse(update)))

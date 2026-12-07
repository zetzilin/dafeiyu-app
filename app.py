"""Dafeiyu desktop launcher: a window (pywebview) plus a tray icon (pystray) around the engine.

Run:  pip install -r requirements.txt   then   python app.py
Closing the window hides it to the tray; the engine keeps running until you choose Quit.
"""
import collections
import json
import os
import sqlite3
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path

import webview

from engine import __version__, backup, balance, config, core, instance, lang, memview, pause, persona, qqwin, secrets, stats, stickers, style, update

HERE = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent))   # PyInstaller unpack dir
LOG_LINES = 300
RUN_KEY = r'Software\Microsoft\Windows\CurrentVersion\Run'


class Api:
    """Every public method is callable from the page as window.pywebview.api.<name>()."""

    def __init__(self):
        self._engine = None
        self._thread = None
        self._logs = collections.deque(maxlen=LOG_LINES)
        self._typed = {}                 # keys typed in the wizard but not saved
        self._window = None
        self._tray = None
        self._quitting = False
        self._warned = ''

    # ---------- state ----------

    def get_state(self):
        config.load()
        s = config.S
        pack = lang.PACKS[s['language']]          # don't call lang.use(): the engine thread shares it
        status = dict(self._engine.status) if self._engine else {'running': False, 'starting': False}
        if self._thread and self._thread.is_alive() and not status.get('running'):
            status['starting'] = True
        return {
            'settings': s,
            'name': s['name'] or pack.NAME,
            'self_call': s['self_call'] or pack.SELF_CALL,
            'ui_language': s['ui_language'] or s['language'],
            'keys': {n: bool(secrets.load(n)) for n in secrets.NAMES},
            'can_save_keys': secrets.available(),
            'status': status,
            'bound': status.get('bound') or stats.bound(),
            'today': stats.today(),
            'logs': list(self._logs)[-80:],
            'data_dir': str(config.data_dir()),
            'pause': self._pause_info(),
            'balance': self._balance(),
            'free_tier_daily': config.FREE_TIER_DAILY,
            'share': self._share_state(),
            'version': __version__,
            'update': self._update_offer(),
        }

    # ---------- new version on GitHub ----------

    _update = None
    _dl = None                                  # {'state': downloading|ready|failed, 'pct', 'path', 'version'}

    def _update_offer(self):
        u = self._update
        upd = config.S.get('update', {})
        if not u or not upd.get('check') or upd.get('skip') == u['version']:
            return None
        offer = {'version': u['version'], 'notes': u['notes'], 'url': u['url'],
                 'auto': bool(u.get('setup')) and update.installed()}
        dl = self._dl
        if dl and dl.get('version') == u['version']:
            offer.update(state=dl['state'], pct=dl.get('pct', 0))
        return offer

    def update_download(self):
        """The player clicked Update: fetch the installer in the background."""
        u = self._update
        if not u or not u.get('setup') or not update.installed():
            return False
        if self._dl and self._dl.get('version') == u['version'] and self._dl['state'] in ('downloading', 'ready'):
            return True
        self._dl = {'state': 'downloading', 'pct': 0, 'version': u['version'], 'path': ''}

        def work():
            try:
                path = update.download(u['setup'], lambda pct: self._dl.update(pct=pct))
                self._dl.update(state='ready', path=str(path))
                self._log('Version ' + u['version'] + ' downloaded; restart to finish updating.')
            except Exception as exc:                   # noqa: BLE001
                self._dl.update(state='failed')
                self._log('Update download failed: ' + type(exc).__name__ + ' ' + str(exc)[:120])
        threading.Thread(target=work, daemon=True).start()
        return True

    def update_apply(self):
        """Restart now: let her finish, start the silent installer, then leave for sure so the
        installer can replace our files. The installer reopens the app."""
        dl = self._dl
        if not dl or dl['state'] != 'ready' or not Path(dl['path']).exists():
            return False
        self._qqlog('Update: restarting to install version ' + dl['version'])
        self._quitting = True
        self.stop()
        if self._thread:
            self._thread.join(timeout=40)
        try:
            update.run_installer(dl['path'])
        except Exception as e:
            self._qqlog('Update: could not start the installer:', repr(e))
            self._quitting = False
            self._dl.update(state='failed')
            return False
        self._qqlog('Update: installer started, closing')
        threading.Timer(2.0, os._exit, (0,)).start()   # whatever else is still running, we are gone
        try:
            if self._tray:
                self._tray.visible = False
        except Exception:
            pass
        threading.Thread(target=self._window.destroy, daemon=True).start()
        return True

    def _update_watch(self):
        """Background: look on GitHub now and every 12 hours (only while the setting is on)."""
        import time
        while True:
            config.load()
            if config.get('update', 'check'):
                found = update.check()
                if found and (not self._update or found['version'] != self._update['version']):
                    self._log('A new version is out: ' + found['version'])
                self._update = found
            time.sleep(12 * 3600)

    def update_skip(self, version):
        config.load()
        config.S['update']['skip'] = str(version or '')
        config.save()
        return True

    def _share_state(self):
        """How her sharing reads the player right now: cold level and pause (shown under Settings > Web)."""
        out = {'cold': 0, 'pause_until': ''}
        path = config.db_path()
        if not path.exists():
            return out
        try:
            db = sqlite3.connect('file:' + str(path) + '?mode=ro', uri=True, timeout=5)
            try:
                rows = dict(db.execute("SELECT name, value FROM settings WHERE name IN "
                                       "('share_cold','share_pause_until')").fetchall())
            finally:
                db.close()
        except sqlite3.Error:
            return out
        try:
            out['cold'] = max(0, int(rows.get('share_cold') or 0))
        except ValueError:
            pass
        until = core.memory.parse(rows.get('share_pause_until') or '')
        if until and until > core.memory.now():
            out['pause_until'] = until.strftime('%m-%d %H:%M')
        return out

    def share_reset(self):
        db = sqlite3.connect(str(config.db_path()), timeout=15)
        try:
            db.executemany('INSERT OR REPLACE INTO settings VALUES (?,?)',
                           [('share_cold', '0'), ('share_pause_until', ''), ('share_wait', '0')])
            db.commit()
        except sqlite3.Error:
            return False
        finally:
            db.close()
        return True

    # ---------- wizard ----------

    def set_language(self, code):
        config.load()
        config.S['language'] = 'en' if code == 'en' else 'zh'
        config.S['ui_language'] = ''
        config.save()
        return True

    def set_ui_language(self, code):
        config.load()
        config.S['ui_language'] = code if code in ('zh', 'en') else ''
        config.save()
        return True

    def check_key(self, name, value):
        value = (value or '').strip()
        if not value:
            return {'ok': False, 'error': 'empty'}
        try:
            if name == 'telegram':
                result = {'ok': True, 'bot': core.check_telegram(value)}
            elif name == 'deepseek':
                result = {'ok': True, 'models': core.check_deepseek(value)}
            elif name == 'tavily':
                core.check_tavily(value)
                result = {'ok': True}
            else:
                return {'ok': False, 'error': 'unknown'}
        except core.ApiError as exc:
            return {'ok': False, 'error': str(exc)}
        self._typed[name] = value
        secrets.remember_for_this_run(name, value)
        return result

    def save_keys(self, persist, model):
        config.load()
        if model:
            config.S['model'] = model
            config.save()
        if persist and secrets.available():
            for name, value in self._typed.items():
                secrets.set(name, value)
        self._typed.clear()
        return True

    def finish_setup(self):
        config.load()
        config.S['setup_done'] = True
        config.save()
        return True

    # ---------- engine ----------

    def start(self):
        if self._thread and self._thread.is_alive():
            return True
        config.load()
        self._engine = core.Engine(log=self._log)
        self._engine.status.update(starting=True, stopping=False)

        def run():
            try:
                self._engine.run()
            except Exception as exc:          # shown on the home screen
                self._engine.status.update(running=False, starting=False, error=str(exc))
                self._log('Error: ' + str(exc))
            self._update_tray()
        self._thread = threading.Thread(target=run, name='engine', daemon=True)
        self._thread.start()
        self._update_tray()
        return True

    def stop(self):
        if self._engine and self._thread and self._thread.is_alive():
            self._engine.status['stopping'] = True
            self._engine.stop()
        self._update_tray()
        return True

    def set_toggle(self, section, value):
        """Home-screen switches write straight to settings.json; the engine reads them live."""
        if section not in ('proactive', 'explore'):
            return False
        config.load()
        config.S[section]['enabled'] = bool(value)
        config.save()
        return True

    def pause_both(self):
        """Tray: pause until resumed, or resume. Same state as /pause and /resume in Telegram."""
        config.load()
        if pause.active():
            pause.clear()
        else:
            pause.set_for(None)
        self._update_tray()
        return pause.active()

    def resume(self):
        config.load()
        pause.clear()
        self._update_tray()
        return True

    def _pause_info(self):
        end = pause.until()
        return {'active': end is not None, 'until': end if end in (None, 'forever') else core.memory.iso(end)}

    def _balance(self):
        info = balance.get(secrets.load('deepseek'))
        if info and info['low']:
            day = core.memory.now().strftime('%Y-%m-%d')
            if self._warned != day and self._tray:
                self._warned = day
                zh = (config.S['ui_language'] or config.S['language']) == 'zh'
                try:
                    self._tray.notify(('DeepSeek 余额只剩 ¥%.2f，用完后她就回不了消息了。' if zh else
                                       'DeepSeek balance is down to ¥%.2f. When it runs out she cannot reply.') % info['total'],
                                      'Dafeiyu')
                except Exception:
                    pass
        return info

    # ---------- persona page ----------

    def get_persona(self):
        config.load()
        pack = lang.PACKS[config.S['language']]
        data = persona.load()
        data.update(name=config.S['name'] or pack.NAME, self_call=config.S['self_call'] or pack.SELF_CALL,
                    language=config.S['language'])
        return data

    def save_persona(self, data, name, self_call):
        config.load()
        pack = lang.PACKS[config.S['language']]
        old_name, old_self = config.S['name'] or pack.NAME, config.S['self_call'] or pack.SELF_CALL
        name, self_call = (name or '').strip()[:30] or old_name, (self_call or '').strip()[:20] or old_self
        level = data.get('emoji')
        persona.rename(data, old_name, name, old_self, self_call)
        if level in ('few', 'normal', 'many') and level != persona.emoji_level(data['sections']):
            persona.set_emoji(data, level)
        persona.save(data)
        config.S['name'] = '' if name == pack.NAME else name
        config.S['self_call'] = '' if self_call == pack.SELF_CALL else self_call
        config.save()
        return self.get_persona()

    def try_persona(self, data, message):
        """One reply from the unsaved persona. Not stored anywhere, not added to memory."""
        config.load()
        key = secrets.load('deepseek')
        if not key:
            return {'ok': False, 'error': 'no_key'}
        pack = lang.PACKS[config.S['language']]
        level = data.get('emoji')
        if level in ('few', 'normal', 'many'):
            persona.set_emoji(data, level)
        rules = persona.build(data).partition(pack.EXAMPLE_MARK)[0].strip()
        msgs = [{'role': 'system', 'content': rules + '\n\n' + pack.CAPABILITIES}]
        turns = []
        for t in data.get('examples', []):
            role = 'user' if t.get('role') == 'user' else 'assistant'
            if turns and turns[-1]['role'] == role:
                turns[-1]['content'] += '\n' + t['text']
            else:
                turns.append({'role': role, 'content': t['text']})
        if turns:
            msgs += [{'role': 'system', 'content': pack.EXAMPLES_START}] + turns + \
                    [{'role': 'system', 'content': pack.EXAMPLES_END}]
        if style.kaomoji_off('', level if level in style.CHANCE else 'normal'):
            msgs.append({'role': 'system', 'content': pack.KAOMOJI_SKIP})   # same odds as the real chat
        msgs.append({'role': 'user', 'content': str(message)[:1000]})
        try:
            model = config.S['model'] or core.default_model(core.check_deepseek(key))
            result = core.request('https://api.deepseek.com/chat/completions',
                                  {'model': model, 'messages': msgs, 'max_tokens': 400}, key)
            text = result['choices'][0]['message'].get('content') or ''
        except (core.ApiError, KeyError, IndexError) as exc:
            return {'ok': False, 'error': str(exc)}
        return {'ok': True, 'bubbles': core.bubbles(text, 8)}

    def reset_persona(self):
        config.load()
        config.persona_path().write_text(config.default_persona(config.S['language']), encoding='utf-8')
        config.S['name'] = ''
        config.S['self_call'] = ''
        config.save()
        return self.get_persona()

    def _dialog(self, kind, **kw):
        names = {'save': ('SAVE_DIALOG', 'SAVE'), 'open': ('OPEN_DIALOG', 'OPEN'),
                 'folder': ('FOLDER_DIALOG', 'FOLDER')}[kind]
        const = getattr(webview, names[0], None)
        if const is None and hasattr(webview, 'FileDialog'):
            const = getattr(webview.FileDialog, names[1])
        result = self._window.create_file_dialog(const, **kw)
        if not result:
            return None
        return result if isinstance(result, str) else result[0]

    def export_persona(self):
        data = self.get_persona()
        path = self._dialog('save', save_filename=data['name'] + '.md')
        if not path:
            return False
        Path(path).write_text(persona.export_text(data['name'], data['self_call']), encoding='utf-8')
        return True

    def import_persona(self):
        path = self._dialog('open', file_types=('Persona (*.md;*.txt)', 'All files (*.*)'))
        if not path:
            return {'ok': False, 'error': 'cancel'}
        try:
            text, meta = persona.import_text(Path(path).read_text(encoding='utf-8'))
        except (ValueError, OSError, UnicodeDecodeError) as exc:
            return {'ok': False, 'error': str(exc)}
        config.load()
        config.persona_path().write_text(text, encoding='utf-8')
        if meta.get('name'):
            config.S['name'] = str(meta['name'])[:30]
        if meta.get('self_call'):
            config.S['self_call'] = str(meta['self_call'])[:20]
        config.save()
        return {'ok': True, 'persona': self.get_persona(),
                'other_language': bool(meta.get('language')) and meta.get('language') != config.S['language']}

    # ---------- settings page ----------

    def set_setting(self, path, value):
        config.load()
        section, key = path.split('.')
        default = config.DEFAULTS[section][key]
        if isinstance(default, bool):
            value = bool(value)
        elif isinstance(default, int):
            try:
                value = int(value)
            except (TypeError, ValueError):
                return {'settings': config.S, 'warnings': ['not_a_number']}
        config.S[section][key] = value
        warnings = config.validate(config.S)
        config.save()
        if section == 'qq':
            if self._thread and self._thread.is_alive():
                self._restart()        # she reads where she lives when she wakes up
            elif self._can_start():
                self.start()
        return {'settings': config.S, 'warnings': warnings}

    def set_clinginess(self, level):
        presets = {'calm': (3, 180), 'normal': (8, 90), 'clingy': (12, 60)}
        if level not in presets:
            return False
        config.load()
        config.S['proactive']['daily_max'], config.S['proactive']['min_gap_minutes'] = presets[level]
        config.save()
        return config.S

    def reset_settings(self):
        config.load()
        keep = {k: config.S[k] for k in ('language', 'name', 'self_call', 'ui_language', 'model', 'setup_done')}
        fresh = json.loads(json.dumps(config.DEFAULTS))
        fresh.update(keep)
        config.save(fresh)
        return config.S

    def get_models(self):
        key = secrets.load('deepseek')
        if not key:
            return []
        try:
            return core.check_deepseek(key)
        except core.ApiError:
            return []

    def set_model(self, model):
        config.load()
        config.S['model'] = str(model)
        config.save()
        self._restart()
        return True

    def change_key(self, name, value):
        result = self.check_key(name, value)
        if result.get('ok'):
            if secrets.available():
                secrets.set(name, value.strip())
            self._typed.pop(name, None)
            self._restart()
        return result

    def delete_keys(self):
        self.stop()
        for name in secrets.NAMES:
            secrets.delete(name)
        config.load()
        config.S['setup_done'] = False
        config.save()
        return True

    def _can_start(self):
        config.load()
        return bool(config.S['setup_done'] and secrets.load('deepseek')
                    and (config.get('qq', 'enabled') or secrets.load('telegram')))

    # ---------- QQ (her account in the QQ app on this computer) ----------

    def qq_state(self):
        """Everything the QQ page shows, polled every few seconds while it is open."""
        config.load()
        contact = str(config.get('qq', 'contact') or '')
        status = self._engine.status if self._engine else {}
        link = status.get('qq', '') if status.get('running') else ''
        if contact and link in ('ok', 'no_chat', 'no_qq'):
            # Connected: she already watches QQ. Reading QQ's whole window every few seconds here
            # would cost QQ memory, so report her view instead.
            return {'installed': True, 'running': link != 'no_qq', 'logged_in': link == 'ok',
                    'nick': str(config.get('qq', 'nick') or ''), 'sessions': [],
                    'chat': 'window' if link == 'ok' else '', 'error': '',
                    'enabled': bool(config.get('qq', 'enabled')), 'contact': contact, 'awake': True, 'link': link}
        out = qqwin.scan(contact)
        if out.get('nick') and out['nick'] != config.get('qq', 'nick'):
            config.S['qq']['nick'] = out['nick']         # remembered for when the main window is in the tray
            config.save()
        elif out.get('logged_in') and not out.get('nick'):
            out['nick'] = str(config.get('qq', 'nick') or '')
        out.update(enabled=bool(config.get('qq', 'enabled')), contact=contact,
                   awake=bool(status.get('running')), link=link)
        return out

    def _qqlog(self, *parts):
        """Log from the QQ helpers: on the Log page and in the log file, like the engine's own lines."""
        line = ' '.join(str(p) for p in parts)
        stamp = core.memory.now()
        try:
            folder = config.data_dir() / 'logs'
            folder.mkdir(parents=True, exist_ok=True)
            with open(folder / (stamp.strftime('%Y-%m-%d') + '.log'), 'a', encoding='utf-8') as f:
                f.write(stamp.strftime('%H:%M:%S ') + line + '\n')
        except OSError:
            pass
        self._log(line)

    def qq_launch(self):
        return qqwin.launch()

    def qq_bind(self, name):
        """The player picked their chat: open it in its own window, remember it, wake her up on it."""
        name = str(name or '').strip()
        if not name:
            return {'ok': False}
        try:
            how = qqwin.open_chat(name, self._qqlog)
        except Exception as exc:                     # noqa: BLE001 - show it instead of failing silently
            import traceback
            self._qqlog('QQ: opening the chat failed:', type(exc).__name__, str(exc)[:200])
            self._qqlog(traceback.format_exc()[-600:])
            return {'ok': False, 'error': type(exc).__name__ + ': ' + str(exc)[:120]}
        if not how:
            return {'ok': False}
        config.load()
        config.S['qq']['contact'] = name
        config.save()
        self._qqlog('QQ: chat picked:', name, '(' + how + ').')
        if self._thread and self._thread.is_alive():
            self._restart()
        elif self._can_start():
            self.start()
        return {'ok': True, 'how': how}

    def qq_unbind(self):
        config.load()
        config.S['qq']['contact'] = ''
        config.save()
        if self._thread and self._thread.is_alive():
            self._restart()
        return True

    def qq_reopen(self):
        config.load()
        contact = str(config.get('qq', 'contact') or '')
        try:
            return bool(contact and qqwin.open_chat(contact, self._qqlog))
        except Exception as exc:                     # noqa: BLE001
            self._qqlog('QQ: reopening the chat failed:', type(exc).__name__, str(exc)[:200])
            return False

    def _restart(self):
        if not (self._thread and self._thread.is_alive()):
            return

        def again():
            self.stop()
            self._thread.join(timeout=45)
            self.start()
        threading.Thread(target=again, daemon=True).start()

    def get_autostart(self):
        if os.name != 'nt':
            return False
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
                winreg.QueryValueEx(k, 'Dafeiyu')
                return True
        except OSError:
            return False

    def set_autostart(self, on):
        if os.name != 'nt':
            return False
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            if on:
                if getattr(sys, 'frozen', False):
                    cmd = '"' + sys.executable + '"'
                else:
                    pyw = Path(sys.executable).with_name('pythonw.exe')
                    cmd = '"' + str(pyw if pyw.exists() else sys.executable) + '" "' + str(Path(__file__).resolve()) + '"'
                winreg.SetValueEx(k, 'Dafeiyu', 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(k, 'Dafeiyu')
                except OSError:
                    pass
        return self.get_autostart()

    # ---------- memory page ----------

    def memory_overview(self):
        return memview.overview()

    def memory_list(self, tab, kind='', query=''):
        return memview.list_memories(tab, kind, query)

    # ---------- misc ----------

    def tidy_now(self):
        if not (self._engine and self._thread and self._thread.is_alive() and self._engine.status.get('running')):
            return {'ok': False, 'error': 'not_running'}
        self._engine.tidy_request = True
        self._engine.status['tidy'] = {'state': 'queued'}
        return {'ok': True}

    def memory_restore(self, mid):
        """Bring an archived memory (or an archived chat summary, id 's<n>') back into use."""
        db = sqlite3.connect(str(config.db_path()), timeout=15)
        try:
            if str(mid).startswith('s'):
                cur = db.execute("UPDATE summaries SET status='active', kind='kept', updated_at=? WHERE id=? "
                                 "AND status='archived'", (core.memory.iso(core.memory.now()), int(str(mid)[1:])))
                db.commit()
                return cur.rowcount == 1
            # Restored browsing notes count as kept on purpose, so the next tidy won't fold them away again.
            cur = db.execute("UPDATE memories SET status='active', updated_at=?, shared=CASE WHEN source_type IN "
                             "('tool','digest') THEN 1 ELSE shared END WHERE id=? AND status='archived'",
                             (core.memory.iso(core.memory.now()), int(mid)))
            db.commit()
            return cur.rowcount == 1
        finally:
            db.close()

    def memory_archive(self, mid):
        """Put a memory (or a chat summary, id 's<n>') away by hand, e.g. one that got something wrong.
        It goes to Archived and can be restored until it expires."""
        db = sqlite3.connect(str(config.db_path()), timeout=15)
        try:
            now = core.memory.iso(core.memory.now())
            if str(mid).startswith('s'):
                cols = {r[1] for r in db.execute('PRAGMA table_info(summaries)')}
                if 'status' not in cols:
                    return False
                cur = db.execute("UPDATE summaries SET status='archived', updated_at=? WHERE id=? "
                                 "AND COALESCE(status,'active')='active'", (now, int(str(mid)[1:])))
            else:
                cur = db.execute("UPDATE memories SET status='archived', updated_at=? WHERE id=? AND status='active'",
                                 (now, int(mid)))
            db.commit()
            return cur.rowcount == 1
        finally:
            db.close()

    def open_url(self, url):
        allowed = ('https://platform.deepseek.com/', 'https://app.tavily.com', 'https://t.me/',
                   'https://github.com/diwer/ai-biaoqingbao', 'https://im.qq.com/', update.RELEASES)
        if isinstance(url, str) and url.startswith(allowed):
            webbrowser.open(url)
            return True
        return False

    def open_data_folder(self):
        path = str(config.data_dir())
        if os.name == 'nt':
            os.startfile(path)                   # noqa: S606 - opens Explorer on the player's own folder
        else:
            subprocess.Popen(['xdg-open', path])
        return True

    # ---------- stickers ----------

    def sticker_info(self):
        config.load()
        p = stickers.pack()
        code = (config.S['ui_language'] or config.S['language'])
        code = 'en' if code == 'en' else 'zh'
        return {'done': stickers.downloaded(), 'total': p['count'], 'downloading': stickers.status['downloading'],
                'error': stickers.status['error'], 'name': p['name'], 'repo': p['repo'],
                'credits': p['credits'][code], 'license': p['license'],
                'moods': [{'name': m[code], 'n': len(m['ids'])} for m in p['moods'].values()]}

    def sticker_download(self):
        threading.Thread(target=stickers.download, args=(self._log,), name='stickers', daemon=True).start()
        return True

    def open_sticker_folder(self):
        path = str(stickers.folder())
        if os.name == 'nt':
            os.startfile(path)                   # noqa: S606 - opens Explorer on the player's own folder
        else:
            subprocess.Popen(['xdg-open', path])
        return True

    # ---------- backup ----------

    def backup_info(self):
        config.load()
        try:
            listed = backup.items()
            where = str(backup.folder())
        except OSError as exc:
            return {'ok': False, 'error': str(exc), 'folder': config.S['backup']['folder'], 'items': [], 'count': 0}
        return {'ok': True, 'folder': where, 'items': listed[:8], 'count': len(listed)}

    def backup_now(self):
        config.load()
        try:
            backup.make('manual')
        except (OSError, sqlite3.Error) as exc:
            self._log('Backup failed: ' + str(exc))
            return {'ok': False, 'error': str(exc)}
        self._log('Backup saved.')
        return dict(self.backup_info(), ok=True)

    def restore_backup(self):
        config.load()
        try:
            start_dir = str(backup.folder())
        except OSError:
            start_dir = str(config.data_dir())
        path = self._dialog('open', directory=start_dir,
                            file_types=('Dafeiyu backup (*.zip)', 'All files (*.*)'))
        if not path:
            return {'ok': False, 'error': 'cancel'}
        try:
            meta = backup.check(path)
        except ValueError as exc:
            return {'ok': False, 'error': str(exc)}
        return {'ok': True, 'path': path, 'created_at': meta.get('created_at', '')}

    def confirm_restore(self, path):
        was_running = bool(self._thread and self._thread.is_alive())
        self.stop()
        if self._thread:
            self._thread.join(timeout=45)
            if self._thread.is_alive():
                return {'ok': False, 'error': 'still_running'}
        try:
            backup.restore(path)
        except (ValueError, OSError, sqlite3.Error) as exc:
            if was_running:
                self.start()
            return {'ok': False, 'error': str(exc)}
        self._log('Restored from backup: ' + Path(path).name)
        if was_running:
            self.start()
        return {'ok': True}

    def choose_backup_folder(self):
        config.load()
        path = self._dialog('folder')
        if not path:
            return {'ok': False, 'error': 'cancel'}
        config.S['backup']['folder'] = str(path)
        config.save()
        return self.backup_info()

    def reset_backup_folder(self):
        config.load()
        config.S['backup']['folder'] = ''
        config.save()
        return self.backup_info()

    def open_backup_folder(self):
        config.load()
        path = str(backup.folder())
        if os.name == 'nt':
            os.startfile(path)                   # noqa: S606 - opens Explorer on the player's own folder
        else:
            subprocess.Popen(['xdg-open', path])
        return True

    def _auto_backup_loop(self):
        """Once a day, quietly back her up (first check a minute after launch)."""
        import time
        time.sleep(60)
        while not self._quitting:
            try:
                config.load()
                if backup.auto_due():
                    backup.make('auto')
                    self._log('Daily backup saved.')
            except Exception as exc:              # never let a backup problem touch the app
                self._log('Daily backup failed: ' + str(exc))
            for _ in range(30 * 60):
                if self._quitting:
                    return
                time.sleep(1)

    def hide(self):
        if self._window:
            self._window.hide()

    def _log(self, line):
        self._logs.append({'t': core.memory.now().strftime('%H:%M'), 'line': line})

    def _update_tray(self):
        if self._tray:
            try:
                self._tray.update_menu()
            except Exception:
                pass

    # ---------- window / tray ----------

    def show_window(self, *_):
        if self._window:
            self._window.show()
            self._window.restore()

    def quit(self, *_):
        self._quitting = True
        self.stop()
        if self._thread:
            self._thread.join(timeout=40)
        if self._tray:
            self._tray.stop()
        if self._window:
            self._window.destroy()


def tray_image():
    """The app icon for the tray (ui/icon-64.png); drawn in code if that file is missing."""
    from PIL import Image, ImageDraw
    try:
        return Image.open(HERE / 'ui' / 'icon-64.png').convert('RGBA')
    except OSError:
        pass
    img = Image.new('RGBA', (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((2, 2, 62, 62), fill=(47, 123, 224, 255))
    d.polygon([(12, 38), (22, 26), (40, 24), (50, 30), (58, 22), (58, 44), (50, 38), (36, 46), (20, 46)],
              fill=(232, 243, 255, 255))
    d.ellipse((24, 31, 28, 35), fill=(15, 42, 74, 255))
    return img


def start_tray(api):
    try:
        import pystray
    except ImportError:
        return None

    def zh():
        config.load()
        return (config.S['ui_language'] or config.S['language']) == 'zh'

    def label(zh_text, en_text):
        return lambda _item: zh_text if zh() else en_text

    def running():
        return bool(api._thread and api._thread.is_alive())

    def toggle_run(*_):
        api.stop() if running() else api.start()

    def tray_backup():
        result = api.backup_now()
        try:
            if result.get('ok'):
                api._tray.notify('备份好了，存在备份文件夹里' if zh() else 'Backup saved to the backup folder',
                                 '大肥鱼' if zh() else 'Dafeiyu')
            else:
                api._tray.notify(('备份失败：' if zh() else 'Backup failed: ') + str(result.get('error', '')),
                                 '大肥鱼' if zh() else 'Dafeiyu')
        except Exception:
            pass

    def paused_label(_item):
        config.load()
        paused = pause.active()
        if zh():
            return '恢复主动和逛网页' if paused else '暂停主动和逛网页'
        return 'Resume messaging & browsing' if paused else 'Pause messaging & browsing'

    menu = pystray.Menu(
        pystray.MenuItem(label('打开大肥鱼', 'Open'), api.show_window, default=True),
        pystray.MenuItem(paused_label, lambda *_: api.pause_both()),
        pystray.MenuItem(label('立即备份', 'Back up now'), lambda *_: tray_backup()),
        pystray.MenuItem(lambda _i: ('让她睡觉（停止）' if running() else '叫醒她（启动）') if zh()
                         else ('Stop' if running() else 'Start'), toggle_run),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem(label('退出', 'Quit'), api.quit),
    )
    icon = pystray.Icon('dafeiyu', tray_image(), 'Dafeiyu', menu)
    icon.run_detached()
    return icon


def remove_old_qq_component():
    """Earlier test builds downloaded LLBot into <data>/qq. QQ now works through the QQ app itself."""
    folder = config.data_dir() / 'qq'
    if not (folder / 'LuckyLillia.exe').exists():
        return
    if os.name == 'nt':
        subprocess.run(['taskkill', '/IM', 'LuckyLillia.exe', '/T', '/F'], capture_output=True,
                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    import shutil
    shutil.rmtree(folder, ignore_errors=True)
    shutil.rmtree(config.data_dir() / 'qq.new', ignore_errors=True)


def memtrace():
    """DAFEIYU_MEMTRACE=1 (tools/start_with_memtrace.bat): every 30 minutes, write which lines of code
    hold more Python memory than at start to <data>/logs/memtrace.txt. Off normally (it costs memory)."""
    import time
    import tracemalloc
    tracemalloc.start(8)
    time.sleep(120)                         # let start-up settle before taking the baseline
    base = tracemalloc.take_snapshot()
    path = config.data_dir() / 'logs' / 'memtrace.txt'
    while True:
        time.sleep(1800)
        snap = tracemalloc.take_snapshot()
        current, peak = tracemalloc.get_traced_memory()
        diff = [d for d in snap.compare_to(base, 'lineno') if d.size_diff > 0][:15]
        with open(path, 'a', encoding='utf-8') as f:
            f.write('\n=== ' + core.memory.now().strftime('%Y-%m-%d %H:%M') + ' Python memory %.1f MB (peak %.1f)\n'
                    % (current / 1048576, peak / 1048576))
            for d in diff:
                f.write('%+8.1f KB  %6d blocks  %s\n' % (d.size_diff / 1024, d.count_diff, d.traceback[0]))


def keys_missing():
    """Setup is marked done but a required key is gone (deleted in Windows Credential Manager, or a
    new computer): show the setup again instead of a home page she cannot wake from."""
    if not config.S.get('setup_done') or not secrets.available():
        return False
    return not secrets.load('deepseek') or (not config.get('qq', 'enabled') and not secrets.load('telegram'))


def main():
    config.load()
    if keys_missing():
        config.S['setup_done'] = False
        config.save()
    if os.environ.get('DAFEIYU_MEMTRACE'):
        threading.Thread(target=memtrace, daemon=True).start()
    api = Api()
    if not instance.acquire(on_show=api.show_window):
        instance.poke()                         # already running: bring that window forward instead
        return
    threading.Thread(target=remove_old_qq_component, daemon=True).start()
    threading.Thread(target=api._update_watch, daemon=True).start()
    window = webview.create_window('Dafeiyu', str(HERE / 'ui' / 'index.html'), js_api=api,
                                   width=980, height=680, min_size=(900, 620), background_color='#f3f8fc')
    api._window = window
    api._tray = start_tray(api)
    told = {'tray': False}

    def on_closing():
        if api._quitting:
            return True
        if not api._tray:                       # no tray available: closing means quitting
            api._quitting = True
            api.stop()
            return True
        window.hide()                           # keep running in the tray
        if not told['tray']:
            told['tray'] = True
            try:
                zh = (config.S['ui_language'] or config.S['language']) == 'zh'
                api._tray.notify('窗口关了也会继续陪你，点托盘里的小鲸鱼就能重新打开' if zh else
                                 'Still running in the background. Click the whale in the tray to reopen.',
                                 '大肥鱼还在后台运行' if zh else 'Dafeiyu is still running')
            except Exception:
                pass
        return False

    window.events.closing += on_closing
    threading.Thread(target=api._auto_backup_loop, name='auto-backup', daemon=True).start()

    def autostart():
        # Returning players go straight to running; first-timers see the wizard.
        if api._can_start():
            api.start()
    # private_mode: no on-disk browser cache, so a changed ui/index.html always shows after a restart.
    # (The page keeps nothing in browser storage; settings live in settings.json.)
    webview.start(autostart, private_mode=True)


if __name__ == '__main__':
    main()

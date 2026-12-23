"""Dafeiyu without a window: for a server (Linux or Windows) that has no screen.

She chats on Telegram only (QQ needs the QQ desktop app). Keys come from environment variables:
  DAFEIYU_DEEPSEEK_KEY   DAFEIYU_TELEGRAM_TOKEN   DAFEIYU_TAVILY_KEY (optional)
Her data lives in DAFEIYU_HOME (default ~/.dafeiyu); copy a data folder from the Windows launcher
(%APPDATA%\\Dafeiyu) there to take her memories, persona, settings and Telegram binding along.

    python headless.py                      run until stopped (Ctrl+C or SIGTERM)
    python headless.py --lang zh --name 大肥鱼   first run on an empty data folder
"""
import argparse
import signal
import sys
import threading
import time

from engine import config, core, instance, memory


def log_line(*parts):
    stamp = memory.now().strftime('%H:%M:%S ')
    line = stamp + ' '.join(str(p) for p in parts)
    print(line, flush=True)
    try:
        with open(config.data_dir() / 'logs' / (memory.now().strftime('%Y-%m-%d') + '.log'), 'a', encoding='utf-8') as f:
            f.write(line + '\n')
    except OSError:
        pass


def main():
    ap = argparse.ArgumentParser(description='Run Dafeiyu without a window.')
    ap.add_argument('--lang', choices=['zh', 'en'], help='her language (only when set here)')
    ap.add_argument('--name', help='her name (only when set here)')
    args = ap.parse_args()

    config.load()
    changed = False
    if args.lang and config.S['language'] != args.lang:
        config.S['language'] = args.lang
        changed = True
    if args.name and config.S['name'] != args.name:
        config.S['name'] = args.name
        changed = True
    if config.get('qq', 'enabled'):                 # this mode has no QQ window to drive
        config.S['qq']['enabled'] = False
        changed = True
    if not config.S.get('setup_done'):
        config.S['setup_done'] = True
        changed = True
    if changed:
        config.save()

    if not instance.acquire():
        log_line('Another Dafeiyu is already using this data folder:', config.data_dir())
        return 1

    stop = threading.Event()
    engine = {'e': None}

    def on_signal(*_):
        stop.set()
        if engine['e']:
            engine['e'].stop()
    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)

    log_line('Dafeiyu headless. Data folder:', config.data_dir())
    log_line('Local time:', memory.now().strftime('%Y-%m-%d %H:%M %Z (UTC%z)'), '- quiet hours follow this clock')
    wait = 10
    while not stop.is_set():
        started = time.time()
        eng = engine['e'] = core.Engine(log=lambda line: print(memory.now().strftime('%H:%M:%S ') + line, flush=True))  # the engine writes its own log file
        try:
            eng.run()
            if stop.is_set():
                break
            log_line('Engine ended; starting again.')
        except core.ApiError as exc:                # a missing or wrong key: waiting will not fix it
            log_line('Cannot start:', exc)
            if 'key is required' in str(exc) or 'keys are required' in str(exc):
                return 2
        except Exception as exc:
            log_line('Error:', repr(exc))
        # Back off when it fails right away, so a bad network does not spin.
        wait = 10 if time.time() - started > 300 else min(300, wait * 2)
        stop.wait(wait)
    log_line('Bye.')
    return 0


if __name__ == '__main__':
    sys.exit(main())

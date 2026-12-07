"""QQ self-test (one click, ~2 minutes). Uses the real QQ chat window and the real reading code.
1. Does the free signal notice a new message? (sends one "[自测]" message to the chat)
2. Fast-forward 100 minutes of quiet watching (a fake clock, 6000 checks) and measure QQ's memory.
Writes tools/qq_selftest_out.txt."""
import sys
import time as real_time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from engine import config, qqwin as q  # noqa: E402

OUT = Path(__file__).with_name('qq_selftest_out.txt')
lines = []


def log(*a):
    line = ' '.join(str(x) for x in a)
    print(line)
    lines.append(line)


class FakeClock:
    """qqwin's view of time: real sleeps, but a clock we move forward ourselves."""
    def __init__(self):
        self.now = real_time.time()

    def time(self):
        return self.now

    def sleep(self, s):
        real_time.sleep(s)


def qq_mb():
    return round(sum(q._procs(lambda p: int(p.PrivateMemorySize64))) / 1048576, 1)


def main():
    config.load()
    contact = str(config.get('qq', 'contact') or '')
    ch = q.QQWin(contact, 0, lambda m: None, lambda *a: None)
    if not ch.chat():
        log('FAIL: chat window with', contact or '(nobody)', 'not found. Open it (minimized is fine) and run again.')
        return
    c = ch.chat()
    ch.read_new()                                            # first look: notes where the list is
    results = []

    # 1. the free signal
    log('--- 1. Does the free signal see a new message?')
    log('scroll box found:', c.get('scroll') is not None, '| signal now:', ch._signature(c))
    before = ch._signature(c)
    ch.send(contact, '[自测] 测试消息，不用回')
    seen = False
    for _ in range(30):
        real_time.sleep(0.2)
        if ch._signature(c) != before:
            seen = True
            break
    log('signal after sending:', ch._signature(c))
    results.append(('free signal notices new messages', seen))
    if not seen:
        log('   -> without it, quiet-time checks fall back to every 5 s (still fine, a little slower).')

    # 2. fast-forward quiet watching
    log('--- 2. 100 minutes of quiet watching, fast-forwarded')
    clock = FakeClock()
    q.time = clock
    ch._active = 0
    real_time.sleep(3)
    m0 = qq_mb()
    t = real_time.time()
    for _ in range(6000):
        clock.now += 1.0
        ch.read_new()
    q.time = real_time
    real_time.sleep(3)
    m1 = qq_mb()
    per_day = (m1 - m0) * 24 * 60 / 100
    log(f'QQ {m0} -> {m1} MB in 100 simulated minutes ({real_time.time() - t:.0f} s real) '
        f'= about {per_day:+.0f} MB a day when nobody is chatting')
    log('   (before the fix this was about +240 MB a day)')
    results.append(('QQ memory grows less than 30 MB a day', per_day < 30))

    log('')
    log('=== RESULT ===')
    for name, ok in results:
        log(('PASS  ' if ok else 'FAIL  ') + name)


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:          # noqa: BLE001
        import traceback
        log('CRASH', type(exc).__name__, exc)
        log(traceback.format_exc())
    OUT.write_text('\n'.join(lines), encoding='utf-8')
    print('\nSaved:', OUT)

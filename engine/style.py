"""Small style decisions the program makes instead of leaving them to the model.

Kaomoji: the model tends to put one in almost every reply whatever the persona says, so the program decides
per reply whether one is allowed. The rate follows the persona's kaomoji level (few / normal / many on the
Persona page). The two numbers per level are the chance of a kaomoji after a reply that had one / had none,
which keeps them from clustering; long-run averages are about 25 %, 50 % and 75 %.
"""
import random
import re

KAOMOJI_RE = re.compile(r'[(（][^()（）\n]{1,16}[)）][^\s(（]{0,3}')
CHANCE = {'few': (0.10, 0.30), 'normal': (0.35, 0.65), 'many': (0.70, 0.90)}
level = 'normal'                       # set from the persona whenever it is (re)loaded
SHORT_MESSAGE = 6                      # a message this short (characters) is a quick remark
ONE_BUBBLE_CHANCE = 0.5
NO_CLOCK_CHANCE = 0.8


def has_kaomoji(text):
    return any(not re.search(r'[一-鿿]|[A-Za-z]{3}', k) for k in KAOMOJI_RE.findall(text or ''))


def one_bubble(user_text):
    """For a quick remark, about half the time she answers with a single message."""
    return len((user_text or '').strip()) <= SHORT_MESSAGE and random.random() < ONE_BUBBLE_CHANCE


def merge_bubbles(text):
    """Hold her to one message: join the lines (a sticker line is handled before this)."""
    lines = [l.strip() for l in (text or '').splitlines() if l.strip()]
    return ' '.join(lines)


def opening(choices):
    """A random way to open a message she starts, and whether to avoid the 'it is ten o'clock' habit."""
    return random.choice(choices), random.random() < NO_CLOCK_CHANCE


def kaomoji_off(last_reply, lvl=None):
    after_one, after_none = CHANCE.get(lvl or level, CHANCE['normal'])
    return random.random() >= (after_one if has_kaomoji(last_reply) else after_none)

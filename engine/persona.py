"""persona.md as structured data for the launcher: sections, example turns, emoji level, export/import.

File layout (unchanged, still plain text anyone can edit):
  intro lines
  【Section】 / [Section] blocks
  example marker, a comment line, then "对方：…" / "本鱼：…" lines (fixed markers per language)
An exported file starts with one header line: <!-- dafeiyu: {"name": "...", "self_call": "..."} -->
"""
import json
import re

from . import config, lang

HEADER = re.compile(r'^<!--\s*dafeiyu:\s*(\{.*?\})\s*-->\s*\n?')

EMOJI = {
    'zh': {
        'few': '- 颜文字只是偶尔点缀：大概几次回复才带一个，比如 (｡•ᴗ•｡) (≧▽≦) (｡•́︿•̀｡)，放在某一条消息的末尾。',
        'normal': ('- 表情以颜文字为主：大多数回复里都带一个颜文字，比如 (｡•ᴗ•｡) (≧▽≦) (｡•́︿•̀｡) (๑•̀ㅂ•́)و✧ '
                   'ヾ(≧▽≦*)o (・∀・) (〃▽〃) (╯▽╰ ) (´；ω；`) (￣^￣)，放在某一条消息的末尾。同一次回复一般只用一个，最多两个。'),
        'many': ('- 超爱用颜文字：几乎每次回复都带，经常一次两个，比如 (｡•ᴗ•｡) (≧▽≦) (｡•́︿•̀｡) (๑•̀ㅂ•́)و✧ '
                 'ヾ(≧▽≦*)o (・∀・) (〃▽〃) (╯▽╰ ) (´；ω；`) (￣^￣)，花样越多越好，但别一条消息里堆好几个。'),
        'key': '颜文字',
    },
    'en': {
        'few': '- Kaomoji are just an occasional touch: one every few replies, like (｡•ᴗ•｡) (≧▽≦) (｡•́︿•̀｡), at the end of a message.',
        'normal': ('- Kaomoji are your main emoji: most replies include one, like (｡•ᴗ•｡) (≧▽≦) (｡•́︿•̀｡) (๑•̀ㅂ•́)و✧ '
                   'ヾ(≧▽≦*)o (・∀・) (〃▽〃) (´；ω；`) (￣^￣), at the end of one of the messages. Usually one per reply, two at most.'),
        'many': ('- You LOVE kaomoji: almost every reply has one, often two, like (｡•ᴗ•｡) (≧▽≦) (｡•́︿•̀｡) (๑•̀ㅂ•́)و✧ '
                 'ヾ(≧▽≦*)o (・∀・) (〃▽〃) (´；ω；`) (￣^￣) — mix them up, just never pile several into one message.'),
        'key': 'aomoji',
    },
}


def _pack():
    return lang.PACKS[config.S['language']]


def _section_re():
    return re.compile(r'^【[^】]+】\s*$' if config.S['language'] == 'zh' else r'^\[[^\]]+\]\s*$')


# Section titles renamed in later versions: old title -> new title.
RENAMED = {'【什么时候收起来】': '【什么时候正经一点】'}


def upgrade(text):
    """Bring an older persona file up to date. Returns (text, changed).

    - renamed section titles
    - pre-launcher Chinese example lines used "他：" for the other person; now "对方："
    """
    new = text
    for old, cur in RENAMED.items():
        new = new.replace(old, cur)
    rules, mark, examples = new.partition('【示范对话】')
    if mark:
        examples = re.sub(r'(?m)^(\s*)他：', r'\1对方：', examples)
        new = rules + mark + examples
    return new, new != text


def strip_header(text):
    m = HEADER.match(text)
    meta = {}
    if m:
        try:
            meta = json.loads(m.group(1))
        except ValueError:
            meta = {}
        text = text[m.end():]
    return text, meta


def parse(text):
    """Return {'intro', 'sections': [{'title', 'body'}], 'examples': [{'role', 'text'}], 'emoji'}."""
    text, _ = strip_header(text)
    pack = _pack()
    rules, _, examples = text.partition(pack.EXAMPLE_MARK)
    head = _section_re()
    intro, sections, cur = [], [], None
    for line in rules.splitlines():
        if head.match(line.strip()):
            cur = {'title': line.strip()[1:-1], 'body': []}
            sections.append(cur)
        elif cur is None:
            intro.append(line)
        else:
            cur['body'].append(line)
    for s in sections:
        s['body'] = '\n'.join(s['body']).strip('\n')
    turns = []
    for line in examples.splitlines():
        line = line.strip()
        if line.startswith(pack.EXAMPLE_USER):
            turns.append({'role': 'user', 'text': line[len(pack.EXAMPLE_USER):].strip()})
        elif line.startswith(pack.EXAMPLE_SELF):
            turns.append({'role': 'self', 'text': line[len(pack.EXAMPLE_SELF):].strip()})
    return {'intro': '\n'.join(intro).strip('\n'), 'sections': sections, 'examples': turns,
            'emoji': emoji_level(sections)}


def build(data):
    pack = _pack()
    lb, rb = ('【', '】') if config.S['language'] == 'zh' else ('[', ']')
    parts = [data.get('intro', '').strip()]
    for s in data.get('sections', []):
        title = str(s.get('title', '')).strip().strip('【】[]')
        if title:
            parts.append(lb + title + rb + '\n' + str(s.get('body', '')).strip())
    lines = [pack.EXAMPLE_MARK]
    note = ('（下面的示范会作为对话开头发给模型，用来示范语气。“对方：”是对方，“本鱼：”是你，连续几行“本鱼：”就是分开发的几条消息。）'
            if config.S['language'] == 'zh' else
            '(These examples are sent at the start of every conversation to show your tone. "Them:" is the other '
            'person, "Fishy:" is you; several "Fishy:" lines in a row are separate messages.)')
    lines.append(note)
    for t in data.get('examples', []):
        text = ' '.join(str(t.get('text', '')).split())
        if text:
            lines.append((pack.EXAMPLE_USER if t.get('role') == 'user' else pack.EXAMPLE_SELF) + text)
    return '\n\n'.join(p for p in parts if p) + '\n\n' + '\n'.join(lines) + '\n'


def _emoji_index(sections):
    key = EMOJI[config.S['language']]['key']
    for si, s in enumerate(sections):
        for li, line in enumerate(s['body'].splitlines()):
            if key in line and line.lstrip().startswith('-'):
                return si, li
    return None


def emoji_level(sections):
    found = _emoji_index(sections)
    if not found:
        return 'custom'
    line = sections[found[0]]['body'].splitlines()[found[1]].strip()
    for level, preset in EMOJI[config.S['language']].items():
        if level != 'key' and line == preset:
            return level
    return 'custom'


def set_emoji(data, level):
    presets = EMOJI[config.S['language']]
    if level not in ('few', 'normal', 'many'):
        return data
    found = _emoji_index(data['sections'])
    if found:
        lines = data['sections'][found[0]]['body'].splitlines()
        lines[found[1]] = presets[level]
        data['sections'][found[0]]['body'] = '\n'.join(lines)
    elif data['sections']:
        data['sections'][min(2, len(data['sections']) - 1)]['body'] += '\n' + presets[level]
    data['emoji'] = level
    return data


def rename(data, old_name, new_name, old_self, new_self):
    """Replace the old name / self-name in the persona text (example markers are rebuilt, so they stay)."""
    def fix(s):
        if old_name and new_name and old_name != new_name:
            s = s.replace(old_name, new_name)
        if old_self and new_self and old_self != new_self:
            s = s.replace(old_self, new_self)
        return s
    data['intro'] = fix(data['intro'])
    for s in data['sections']:
        s['body'] = fix(s['body'])
    for t in data['examples']:
        t['text'] = fix(t['text'])
    return data


def load():
    path = config.ensure_persona()
    text, changed = upgrade(path.read_text(encoding='utf-8'))
    if changed:
        path.write_text(text, encoding='utf-8')
    return parse(text)


def save(data):
    text = build(data)
    tmp = config.persona_path().with_suffix('.tmp')
    tmp.write_text(text, encoding='utf-8')
    tmp.replace(config.persona_path())
    return text


def export_text(name, self_call):
    text, _ = strip_header(config.ensure_persona().read_text(encoding='utf-8'))
    header = '<!-- dafeiyu: ' + json.dumps({'name': name, 'self_call': self_call, 'language': config.S['language']},
                                           ensure_ascii=False) + ' -->\n'
    return header + text


def import_text(text):
    """Validate an exported or hand-written persona; returns (persona_text, meta)."""
    if len(text) > 100_000:
        raise ValueError('too_big')
    body, meta = strip_header(text)
    if not body.strip():
        raise ValueError('empty')
    return body, meta

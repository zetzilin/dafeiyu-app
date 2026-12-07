"""Language packs. Call use('zh' | 'en') once at start; modules read texts through T."""
from . import en, zh

PACKS = {'zh': zh, 'en': en}
T = zh
_name = zh.NAME


def use(code, name=None):
    global T, _name
    T = PACKS.get(code, zh)
    _name = name or T.NAME


def name():
    return _name


def fill(_template, **values):
    """Replace {key} placeholders without touching other braces (prompts contain json examples)."""
    values.setdefault('name', _name)
    for key, value in values.items():
        _template = _template.replace('{' + key + '}', str(value))
    return _template

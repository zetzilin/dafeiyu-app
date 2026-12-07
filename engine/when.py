"""Find the days a message asks about ("yesterday", "上周三", "12月3号"), so she can look up what happened then.

Pure program logic: no model call. Returns (first_day, last_day) as dates, or None.
"""
import re
from datetime import date, timedelta

CN = {'零': 0, '一': 1, '二': 2, '两': 2, '三': 3, '四': 4, '五': 5, '六': 6, '七': 7, '八': 8, '九': 9}
CN_DAY = {'一': 0, '二': 1, '三': 2, '四': 3, '五': 4, '六': 5, '日': 6, '天': 6, '末': 5}
EN_DAY = ('monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday')
EN_MONTH = ('jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec')
WEEK = r'(?:周|星期|礼拜)'
MAX_DAYS_BACK = 400


def _num(s):
    s = s.strip()
    if s.isdigit():
        return int(s)
    if s == '十':
        return 10
    if s.startswith('十'):
        return 10 + CN.get(s[1:], 0)
    if '十' in s:
        a, _, b = s.partition('十')
        return CN.get(a, 0) * 10 + (CN.get(b, 0) if b else 0)
    return CN.get(s)


def _monday(d):
    return d - timedelta(days=d.weekday())


def _past(d, today, step):
    """A date said without a year/month is the latest one not after today."""
    return d if d <= today else step(d)


def _on_weekday(today, wd, last_week):
    mon = _monday(today) - timedelta(days=7 if last_week else 0)
    d = mon + timedelta(days=wd)
    return d if last_week or d <= today else d - timedelta(days=7)


def _weekend(today, last_week):
    sat = _monday(today) - timedelta(days=7 if last_week else 0) + timedelta(days=5)
    if not last_week and sat > today:
        sat -= timedelta(days=7)
    return sat, sat + timedelta(days=1)


def _prev_month(d):
    first = d.replace(day=1)
    return first - timedelta(days=1)


def _month_day(today, m, d, year=None):
    try:
        out = date(year or today.year, m, d)
    except ValueError:
        return None
    if year is None and out > today:
        try:
            out = date(today.year - 1, m, d)
        except ValueError:
            return None
    return out


def _zh(text, today):
    t = text
    if '大前天' in t:
        d = today - timedelta(days=3); return d, d
    if '前天' in t or '前晚' in t:
        d = today - timedelta(days=2); return d, d
    if re.search('昨天|昨晚|昨日|昨儿|昨夜', t):
        d = today - timedelta(days=1); return d, d
    m = re.search(r'([0-9]+|[一二两三四五六七八九十]+)\s*(?:天|日)(?:之)?前', t)
    if m and _num(m.group(1)):
        d = today - timedelta(days=_num(m.group(1))); return d, d
    m = re.search(r'([0-9]+|[一二两三四五六七八九十]+)\s*(?:个)?(?:星期|礼拜|周)(?:之)?前', t)
    if m and _num(m.group(1)):
        s = _monday(today) - timedelta(days=7 * _num(m.group(1))); return s, s + timedelta(days=6)
    m = re.search(r'([0-9]{1,2}|[一二三四五六七八九十]{1,3})\s*月\s*([0-9]{1,2}|[一二三四五六七八九十]{1,3})\s*[号日]', t)
    if m and _num(m.group(1)) and _num(m.group(2)):
        d = _month_day(today, _num(m.group(1)), _num(m.group(2)))
        if d:
            return d, d
    m = re.search(r'上上' + WEEK + '([一二三四五六日天])', t)
    if m:
        d = _on_weekday(today, CN_DAY[m.group(1)], True) - timedelta(days=7); return d, d
    m = re.search(r'上(?:个)?' + WEEK + '([一二三四五六日天])', t)
    if m:
        d = _on_weekday(today, CN_DAY[m.group(1)], True); return d, d
    if re.search(r'上(?:个)?' + WEEK + '末', t):
        return _weekend(today, True)
    if re.search(r'上上(?:个)?' + WEEK, t):
        s = _monday(today) - timedelta(days=14); return s, s + timedelta(days=6)
    if re.search(r'上(?:个)?' + WEEK, t):
        s = _monday(today) - timedelta(days=7); return s, s + timedelta(days=6)
    if re.search(r'(?:这|本)(?:个)?' + WEEK + '末|' + WEEK + '末', t):
        return _weekend(today, False)
    m = re.search(r'(?:这|本)?(?:个)?' + WEEK + '([一二三四五六日天])', t)
    if m:
        d = _on_weekday(today, CN_DAY[m.group(1)], False); return d, d
    if re.search(r'(?:这|本)(?:个)?' + WEEK, t):
        return _monday(today), today
    if re.search(r'上(?:个)?月', t):
        end = _prev_month(today); return end.replace(day=1), end
    m = re.search(r'(?<![月期拜周])([0-9]{1,2}|[一二三四五六七八九十]{1,3})\s*号', t)
    if m and _num(m.group(1)):
        n = _num(m.group(1))
        try:
            d = today.replace(day=n)
        except ValueError:
            d = None
        if d and d > today:
            p = _prev_month(today)
            try:
                d = p.replace(day=n)
            except ValueError:
                d = None
        if d:
            return d, d
    if re.search('今天|今早|今晚|今日|今儿|早上|上午|中午|下午|傍晚', t) and re.search('聊|说|讲|干|做|发生|记得', t):
        return today, today
    return None


def _en(text, today):
    t = ' ' + text.lower() + ' '
    if 'day before yesterday' in t:
        d = today - timedelta(days=2); return d, d
    if re.search(r'\byesterday\b|\blast night\b', t):
        d = today - timedelta(days=1); return d, d
    m = re.search(r'\b(\d+|two|three|four|five|six)\s+days?\s+ago\b', t)
    words = {'two': 2, 'three': 3, 'four': 4, 'five': 5, 'six': 6}
    if m:
        n = int(m.group(1)) if m.group(1).isdigit() else words[m.group(1)]
        d = today - timedelta(days=n); return d, d
    m = re.search(r'\b(\d+|two|three)\s+weeks?\s+ago\b', t)
    if m:
        n = int(m.group(1)) if m.group(1).isdigit() else words[m.group(1)]
        s = _monday(today) - timedelta(days=7 * n); return s, s + timedelta(days=6)
    mon = '(' + '|'.join(EN_MONTH) + r')[a-z]*\.?'
    m = re.search(r'\b' + mon + r'\s+(\d{1,2})(?:st|nd|rd|th)?\b', t) or re.search(r'\b(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?' + mon, t)
    if m:
        a, b = m.groups()
        month, day = (a, b) if not a.isdigit() else (b, a)
        d = _month_day(today, EN_MONTH.index(month[:3]) + 1, int(day))
        if d:
            return d, d
    m = re.search(r'\blast (' + '|'.join(EN_DAY) + r')\b', t)
    if m:
        d = _on_weekday(today, EN_DAY.index(m.group(1)), False)
        if d == today:
            d -= timedelta(days=7)
        return d, d
    if re.search(r'\blast weekend\b', t):
        return _weekend(today, True)
    if re.search(r'\blast week\b', t):
        s = _monday(today) - timedelta(days=7); return s, s + timedelta(days=6)
    if re.search(r'\bthis weekend\b|\bon the weekend\b', t):
        return _weekend(today, False)
    if re.search(r'\bthis week\b', t):
        return _monday(today), today
    if re.search(r'\blast month\b', t):
        end = _prev_month(today); return end.replace(day=1), end
    m = re.search(r'\bon (' + '|'.join(EN_DAY) + r')\b', t)
    if m:
        d = _on_weekday(today, EN_DAY.index(m.group(1)), False); return d, d
    if re.search(r'\b(this morning|earlier today|today)\b', t) and re.search(r'\b(talk|said|say|told|did|happen|remember)', t):
        return today, today
    return None


def span(text, today):
    """(first_day, last_day) the message asks about, or None."""
    if not text:
        return None
    out = _zh(text, today) or _en(text, today)
    if not out:
        return None
    a, b = out
    if a > today or (today - a).days > MAX_DAYS_BACK:
        return None
    return a, min(b, today)


def label(first, last):
    return first.isoformat() if first == last else first.isoformat() + ' ~ ' + last.isoformat()

"""Finds problems in a table and fixes them, but only the way a person decided.

    issues = find_issues(raw)              what is wrong, with examples and a suggestion for each
    result = clean(raw, issues, choices)   the clean table and a list of every changed cell

"sure" issues have one sensible fix. Everything else is a question for a person.
Missing values are never filled in, and unusual values are never changed. They are only reported.
"""
import difflib
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache

import pandas as pd

MISSING = {"", "-", "--", "n/a", "na", "nan", "null", "none", "nil", "k.a.", "k. a.", "keine angabe", "unbekannt",
           "unknown", "#n/a", "#wert!", "#value!", "#ref!", "?"}
SHARE = 0.8                       # a column is a number or date column if this share of its values looks like one


@dataclass
class Issue:
    id: str
    column: str
    title: str
    detail: str
    count: int
    sure: bool
    options: dict                  # key -> what the person reads
    choice: str                    # suggested option
    examples: list = field(default_factory=list)      # (before, after)
    data: dict = field(default_factory=dict)


@dataclass
class Result:
    table: pd.DataFrame            # clean, with real numbers and dates; the index is the row number in the file
    log: pd.DataFrame              # row, column, before, after, rule
    notes: list                    # things a person should look at; nothing was changed
    infos: list = field(default_factory=list)      # what a decision means for the next steps


# ------------------------------------------------------------------------------------------------ numbers
CURRENCY = {"€": "EUR", "eur": "EUR", "euro": "EUR", "$": "USD", "usd": "USD", "£": "GBP", "gbp": "GBP", "chf": "CHF"}
_NUMBER = re.compile(r"[+-]?(\d{1,3}([.,'\u2019 ])\d{3}(\2\d{3})*([.,]\d+)?|\d+([.,]\d+)?)$")


@lru_cache(200_000)
def _bare(v):
    """'1.234,50 €' -> ('1.234,50', 'EUR')"""
    s = v.replace("\u00a0", " ").replace("\u202f", " ").replace("\u2212", "-").strip()
    unit = None
    m = re.match(r"^(€|\$|£|eur|euro|usd|gbp|chf)\s*(?=[\d+-])|(?<=[\d-])\s*(€|\$|£|eur|euro|usd|gbp|chf|%)$", s, re.I) or \
        re.search(r"(?<=[\d-])\s*(€|\$|£|eur|euro|usd|gbp|chf|%)$", s, re.I)
    if m:
        unit = CURRENCY.get(m.group(0).strip().lower(), "%")
        s = (s[:m.start()] + s[m.end():]).strip()
    s = re.sub(r"[.,]-+$", "", s)                                        # '15,-'
    if re.fullmatch(r"\(.+\)", s):
        s = "-" + s[1:-1]
    return s, unit


@lru_cache(200_000)
def _style(s):
    """Which sign marks the decimals? 'comma', 'dot', None (no doubt either way) or 'unclear' as in 1.234"""
    if "," in s and "." in s:
        return "comma" if s.rfind(",") > s.rfind(".") else "dot"
    for sign, style, other in ((",", "comma", "dot"), (".", "dot", "comma")):
        if sign in s:
            if s.count(sign) > 1:
                return other
            before, after = s.lstrip("+-").split(sign)
            return "unclear" if len(after) == 3 and 1 <= len(before) <= 3 and before != "0" else style
    return None


def to_number(v, style):
    s, _ = _bare(v)
    own = _style(s)
    style = own if own in ("comma", "dot") else style
    s = re.sub(r"['\u2019 ]", "", s)
    s = s.replace(".", "").replace(",", ".") if style == "comma" else s.replace(",", "")
    return float(s)


# ------------------------------------------------------------------------------------------------ dates
MONTHS = {m: i % 12 + 1 for i, m in enumerate(
    "jan feb mar apr may jun jul aug sep oct nov dec jan feb mär apr mai jun jul aug sep okt nov dez".split())}
_DATE = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})(?:[T ](\d{1,2}):(\d{2})(?::(\d{2})(?:\.\d+)?)?)?$|"
                   r"(\d{1,2})([./-])(\d{1,2})\8(\d{4}|\d{2})(?:,? (\d{1,2}):(\d{2})(?::(\d{2}))?)?$|"
                   r"(\d{1,2})\.? ([^\W\d_]{3,9})\.?,? (\d{4})$")


@lru_cache(200_000)
def _date_parts(v):
    """(order, a, b, year, time): order is 'ymd', 'dmy' (German dots, month names) or 'slash' (unclear order)"""
    m = _DATE.match(v.strip())
    if not m:
        return None
    if m[1]:
        return "ymd", int(m[3]), int(m[2]), int(m[1]), (int(m[4] or 0), int(m[5] or 0), int(m[6] or 0))
    if m[7]:
        y = int(m[10])
        y += 0 if y > 99 else 2000 if y <= datetime.now().year % 100 + 1 else 1900
        return "dmy" if m[8] == "." else "slash", int(m[7]), int(m[9]), y, (int(m[11] or 0), int(m[12] or 0), int(m[13] or 0))
    month = MONTHS.get(m[15][:3].lower())
    return ("dmy", int(m[14]), month, int(m[16]), (0, 0, 0)) if month else None


def to_date(v, order):
    kind, a, b, y, clock = _date_parts(v)
    if kind == "slash" and (b > 12 or (order == "mdy" and a <= 12)):
        a, b = b, a
    try:
        return datetime(y, b, a, *clock)
    except ValueError:
        return None                                                      # 31.02.2026


# ------------------------------------------------------------------------------------------------ text
@lru_cache(200_000)
def _tidy(v):
    return re.sub(r"[\s\u00a0\u200b\ufeff]+", " ", v).strip()


@lru_cache(200_000)
def _key(v):
    """Same key = same word, apart from capitals, spaces, punctuation and umlaut spelling."""
    s = v.casefold()
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        s = s.replace(a, b)
    s = unicodedata.normalize("NFKD", s)
    return "".join(c for c in s if c.isalnum() or c in "+#")


def _is_id_name(name):
    return bool(re.search(r"(^|[\s_\-.])(id|nr|no|number|nummer|code|key)\.?$|(id|nr|nummer|number)$", name.lower())) \
        and not re.search(r"(paid|bid|grid)$", name.lower())


def _filled(col):
    return col[col.notna()]


# ------------------------------------------------------------------------------------------------ rows that are no records
_TOTAL = re.compile(r"(grand |sub|sub-|overall )?(total|totals|sum|summe|gesamt\w*|insgesamt|zwischensumme|endsumme|average|durchschnitt|mittelwert)"
                    r"\b\s*:?(?P<rest>.{0,40})$", re.I)


def _numbers_of(col):
    """Column -> floats, empty where a cell is no number. None if it is not a number column."""
    v = _filled(col)
    good = v.map(lambda x: bool(_NUMBER.match(_bare(x)[0])))
    if v.empty or good.mean() < SHARE:
        return None
    styles = Counter(_style(_bare(x)[0]) for x in v[good])
    style = "comma" if styles["comma"] > styles["dot"] else "dot"
    return v[good].map(lambda x: to_number(x, style)).reindex(col.index)


def _total_rows(t):
    """Rows such as 'Total' at the end. Returns {row: True if the sum was checked, else False}"""
    used = t[t.notna().any(axis=1)]
    if len(used) < 4 or t.shape[1] < 2:
        return {}
    named = {}
    for c in t:                                                          # the label is the first filled cell of the row
        v = _filled(used[c])
        for r in v.index[v.map(lambda x: bool(_TOTAL.match(x)))]:
            if used.loc[r].first_valid_index() == c:
                named[r] = c
    last = used.index[-1]
    if last not in named and not used.loc[last].dropna().map(lambda x: not _NUMBER.match(_bare(x)[0])).any() and used.loc[last].isna().any():
        named[last] = None                                               # only numbers, no label
    if not named or len(named) > 0.34 * len(used):
        return {}
    numbers = {c: n for c in t if (n := _numbers_of(used[c])) is not None and not _is_id_name(c)}
    texts = [c for c in t if c not in numbers and used[c].notna().mean() >= 0.7]
    named = dict(sorted(named.items(), key=lambda x: used.index.get_loc(x[0])))
    out, rest = {}, used.index.difference(list(named))
    for r, label in named.items():
        above = [x for x in rest if used.index.get_loc(x) < used.index.get_loc(r)]
        checked = False
        before = [x for x in named if used.index.get_loc(x) < used.index.get_loc(r)]
        since = [x for x in above if not before or used.index.get_loc(x) > used.index.get_loc(before[-1])]      # the part since the last total
        for c, n in numbers.items():
            for part in (above, since):
                if pd.notna(n.get(r)) and n[part].notna().sum() >= 2:
                    sums = n[part].sum()
                    checked |= abs(sums) > 0 and abs(n[r] - sums) <= 0.005 * abs(sums)
        others = [c for c in texts if c != label]
        bare = bool(others) and used.loc[r, others].isna().all()
        if label is None and not (checked and bare):
            continue
        exact = label is not None and not _TOTAL.match(used.at[r, label])["rest"].strip()
        if checked or bare or (not others and exact and r in used.index[-3:]):
            out[r] = checked
    return out


def _footer_rows(t):
    """Remarks below the table: 'Source: ...', 'Stand: 31.12.2026'"""
    filled = t.notna().sum(axis=1)
    if t.shape[1] < 3 or filled[filled > 0].median() < 3:
        return []
    out = []
    for r in reversed(filled[filled > 0].index):
        cell = t.loc[r].dropna()
        if len(cell) != 1 or not re.search(r"[A-Za-zÄÖÜäöü]", cell.iloc[0]) or not re.search(r"[\s:*]", cell.iloc[0]) or _TOTAL.match(cell.iloc[0]):
            break
        out.append(r)
    return out[::-1] if len(out) <= 15 else []


# ------------------------------------------------------------------------------------------------ one column per month
_MONTH_WORDS = {w: i for i, ws in enumerate((
    "jan january januar", "feb february februar", "mar march mär märz maerz mrz", "apr april", "may mai", "jun june juni", "jul july juli",
    "aug august", "sep sept september", "oct october okt oktober", "nov november", "dec december dez dezember"), 1) for w in ws.split()}
_MONTH_SHORT = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


def _time_name(name):
    """'Jan 2026' -> ('month', Timestamp); 'Q1' -> ('quarter', 'Q1'); '2024' -> ('year', '2024')"""
    n = name.strip().casefold().replace("_", " ")
    year = lambda y: int(y) + (2000 if len(y) == 2 else 0)
    if re.fullmatch(r"(19|20)\d\d", n):
        return "year", n
    if m := re.fullmatch(r"(?:((?:19|20)\d\d)[ -]?)?q([1-4])(?:[ /-]?((?:19|20)\d\d))?", n):
        y = m[1] or m[3]
        return "quarter", f"{y} Q{m[2]}" if y else f"Q{m[2]}"
    if m := re.fullmatch(r"((?:19|20)\d\d)-(\d\d)(?:-01)?", n) or re.fullmatch(r"()(\d{1,2})[./]((?:19|20)\d\d)", n):
        y, mo = (m[1], m[2]) if m[1] else (m[3], m[2])
        return ("month", pd.Timestamp(int(y), int(mo), 1)) if 1 <= int(mo) <= 12 else None
    if m := re.fullmatch(r"(?:((?:19|20)\d\d)[ -])?([a-zä]+)\.?(?:[ '\-]*((?:19|20)\d\d|\d\d))?", n):
        if m[2] in _MONTH_WORDS:
            i, y = _MONTH_WORDS[m[2]], m[1] or m[3]
            return "month", pd.Timestamp(year(y), i, 1) if y else f"{i:02d} {_MONTH_SHORT[i - 1]}"
    return None


def _time_columns(t):
    found = {c: k for c in t if (k := _time_name(c))}
    sort = Counter((k[0], type(k[1])) for k in found.values())
    if not sort:
        return None, {}
    best, n = sort.most_common(1)[0]
    cols = {c: k[1] for c, k in found.items() if (k[0], type(k[1])) == best}
    ok = n >= 3 and len(set(cols.values())) == n and sum(_numbers_of(t[c]) is not None or t[c].isna().all() for c in cols) >= 0.8 * n
    return (best[0], cols) if ok else (None, {})


def _to_long(t, kind, cols):
    """Wide -> one row per month. A total over the months is left out, because it would be counted once per month."""
    cols = {c: v for c, v in cols.items() if c in t}
    infos, number = [], all(pd.api.types.is_numeric_dtype(t[c]) for c in cols)
    keep = [c for c in t if c not in cols]
    if number:
        across = t[list(cols)].sum(axis=1)
        for c in list(keep):
            if pd.api.types.is_numeric_dtype(t[c]) and t[c].notna().any() and (abs(t[c] - across) <= 0.005 * abs(across) + 0.01)[t[c].notna()].mean() > 0.9:
                keep.remove(c)
                infos.append(f"{c} was left out, because it is the sum of the {kind} columns.")
    name, value = kind.capitalize(), "Value"
    while name in keep:
        name += " (from the columns)"
    while value in keep:
        value += " (from the columns)"
    long = pd.concat([t[keep].assign(**{name: v, value: t[c]}) for c, v in cols.items()]).sort_index(kind="stable")
    infos.insert(0, f"{len(t):,} rows with {len(cols)} {kind} columns became {len(long):,} rows with the columns {name} and {value}. No value was changed.")
    return long, infos


# ------------------------------------------------------------------------------------------------ finding problems
def _basics(raw):
    """Spaces and missing markers. Everything else works on this version."""
    t = raw.map(_tidy)
    return t.where(~t.map(lambda v: v.casefold() in MISSING), None)


def _examples(before, after, n=3):
    out = []
    for b, a in zip(before, after):
        if str(b) != str(a) and (b, a) not in out:
            out.append((b, "(empty)" if a is None else a))
        if len(out) == n:
            break
    return out


def find_issues(raw):
    issues = []

    def add(id, column, title, detail, count, sure, options, choice, examples=(), **data):
        issues.append(Issue(id, column, title, detail, int(count), sure, options, choice, list(examples), data))

    fix = {"fix": "Yes, fix it", "leave": "No, leave it"}
    spaces = raw.map(_tidy)
    changed = (spaces != raw).sum()
    if changed.sum():
        cols = [c for c in raw if changed[c]]
        c = cols[0]
        add("spaces", ", ".join(cols), "Extra spaces", "Spaces before, after or doubled inside the text.", changed.sum(), True, fix,
            "fix", [(repr(b), repr(a)) for b, a in _examples(raw[c], spaces[c])])
    t = _basics(raw)
    marks = (t.isna() & (spaces != "")).sum()
    if marks.sum():
        cols = [c for c in raw if marks[c]]
        found = sorted({v for c in cols for v in spaces[c][t[c].isna()] if v})
        add("missing", ", ".join(cols), "Words that mean \"no value\"", "They become empty cells. Found: " + "  ".join(found[:8]),
            marks.sum(), True, fix, "fix")
    blank = t.isna().all(axis=1)
    if blank.any():
        add("blank_rows", "all", "Completely empty rows", "Rows without a single value.", blank.sum(), True,
            {"fix": "Yes, remove them", "leave": "No, keep them"}, "fix")
    totals, footer = _total_rows(t), _footer_rows(t)
    if footer:
        add("footer", "all", "Remarks below the table", "Not a record: " + " / ".join(t.loc[r].dropna().iloc[0] for r in footer)[:160], len(footer), True,
            {"fix": "Yes, remove them", "leave": "No, keep them"}, "fix", rows=footer)
    if totals:
        r, checked = next(iter(totals)), all(totals.values())
        shown = "  ".join(t.loc[r].dropna()[:3])
        add("totals", "all", "Lines with a total", f"Row{'s' * (len(totals) > 1)} {', '.join(map(str, list(totals)[:8]))} look{'s' * (len(totals) == 1)} like a total and not like a record: {shown}. " +
            ("The sum was checked. " if checked else "The number is not exactly the sum of the rows above. ") + "If a total stays in the table, its numbers are counted twice.",
            len(totals), checked, {"fix": "It is a total: remove the line", "leave": "It is a real record: keep it"}, "fix", rows=list(totals))
    t = t.drop(index=[*totals, *footer])
    kind, months = _time_columns(t)
    if months:
        names = list(months)
        add("wide", "all", f"One column for each {kind}", f"{names[0]}, {names[1]}, … {names[-1]} hold the same thing at different times. "
            "With one row per " + kind + ", the dashboard can show the development. No value is changed.", len(months), False,
            {"long": f"Turn them into rows: one row per {kind}", "leave": "Leave the table as it is"}, "long", kind=kind, months=months)
    for c in t:
        v = _filled(t[c])
        if v.empty:
            add(f"empty|{c}", c, "Column without any value", "Every cell is empty.", len(t), True,
                {"fix": "Yes, remove the column", "leave": "No, keep it"}, "fix")
            continue
        if _find_numbers(c, v, add) or _find_dates(c, v, add):
            continue
        _find_spelling(c, v, add)
    _find_duplicates(raw, issues, add)
    return issues


def _find_numbers(c, v, add):
    bare = v.map(_bare)
    good = bare.map(lambda b: bool(_NUMBER.match(b[0])))
    if good.mean() < SHARE:
        return False
    texts = bare[good].map(lambda b: b[0])
    if texts.map(lambda s: bool(re.match(r"0\d+$", s))).any() or (_is_id_name(c) and texts.map(str.isdigit).all()):
        return True                                                      # 01067, 0049..., ids: digits, but not a quantity
    units = Counter(b[1] for b in bare[good] if b[1])
    styles = Counter(texts.map(_style))
    unclear, comma, dot = styles["unclear"], styles["comma"], styles["dot"]
    style = "comma" if comma > dot else "dot"
    if len(units) > 1:
        top, rest = units.most_common(1)[0][0], sum(units.values()) - units.most_common(1)[0][1]
        add(f"units|{c}", c, "Different currencies or units in one column",
            "Found: " + ", ".join(f"{u} ({n}x)" for u, n in units.most_common()) + ". Adding them up would be wrong. "
            f"{(~good).sum() + sum(1 for b in bare[good] if not b[1])} cells have no sign.", sum(units.values()), False,
            {"leave": "Keep the column as text. It can't be added up then",
             "main": f"Count only {top}: make the {rest} other cell{'s' * (rest > 1)} empty and list them. Cells without a sign are {top}",
             "split": "Put the currency or unit into a column of its own, so you can filter by it",
             "ignore": "They are all the same unit, ignore the signs"}, "leave", style=style, top=top)
    text_keep = {"text": "I don't know: keep the column as text"}
    if unclear and bool(comma) == bool(dot):
        ex = texts[texts.map(_style) == "unclear"].iloc[0]
        a, b = (f"{to_number(ex, s):,.10g}".replace(",", " ") for s in ("comma", "dot"))
        add(f"number|{c}", c, "Numbers that can be read in two ways",
            f"{unclear} values look like {ex}. " + ("The column mixes both styles, so it doesn't tell which one is right."
                                                   if comma else "No other value in the column shows which style is used."),
            unclear, False, {"comma": f"German style: {ex} means {a}", "dot": f"English style: {ex} means {b}", **text_keep}, "text",
            style=style)
    else:
        plain = texts.map(lambda s: bool(re.fullmatch(r"-?\d+(\.\d+)?", s))) & (v[good] == texts)
        n = int((~plain).sum() + (0 if style == "dot" else 0))
        if n and len(units) < 2:
            ex = v[good][~plain]
            add(f"number|{c}", c, "Numbers written as text", "Currency signs, thousands separators or decimal commas.", n, True,
                {style: "Yes, turn them into numbers", "text": "No, keep them as text"}, style,
                _examples(ex, ex.map(lambda s: f"{to_number(s, style):.10g}")), style=style)
    bad = v[~good]
    if len(bad):
        add(f"notnumber|{c}", c, "Text in a number column", "These cells are not numbers: " + ", ".join(sorted(set(bad))[:6]),
            len(bad), False, {"empty": "Make these cells empty and list them", "text": "Keep the whole column as text"}, "empty",
            [(b, "(empty)") for b in sorted(set(bad))[:3]], rows=list(bad.index))
    return True


def _find_dates(c, v, add):
    parts = v.map(_date_parts)
    good = parts.notna()
    if good.mean() < SHARE:
        return False
    p = parts[good]
    slash = [(a, b) for kind, a, b, *_ in p if kind == "slash"]
    dmy, mdy = sum(a > 12 for a, _ in slash), sum(b > 12 for _, b in slash)
    open_ = sum(a <= 12 and b <= 12 and a != b for a, b in slash)
    order = "mdy" if mdy > dmy else "dmy"
    if open_ and bool(dmy) == bool(mdy):
        ex = next(s for s, x in zip(v[good], p) if x[0] == "slash" and x[1] <= 12 and x[2] <= 12 and x[1] != x[2])
        read = {o: to_date(ex, o).strftime("%d %B %Y").lstrip("0") for o in ("dmy", "mdy")}
        add(f"date|{c}", c, "Dates that can be read in two ways", f"{open_} values look like {ex}. Is the day or the month first?",
            open_, False, {"dmy": f"Day first: {ex} is {read['dmy']}", "mdy": f"Month first: {ex} is {read['mdy']}",
                           "text": "I don't know: keep the column as text"}, "text")
    else:
        kinds = Counter(x[0] for x in p)
        odd = [s for s, x in zip(v[good], p) if x[0] != "ymd"]
        if odd:
            detail = "Different ways of writing a date in one column." if len(kinds) > 1 else "Written as text, so they can't be sorted by time."
            add(f"date|{c}", c, "Dates written as text", detail, len(odd), True,
                {order: "Yes, turn them into dates", "text": "No, keep them as text"}, order,
                _examples(odd, [d.strftime("%Y-%m-%d") if (d := to_date(s, order)) else None for s in odd]))
    wrong = v[good][[to_date(s, order) is None for s in v[good]]]
    bad = pd.concat([v[~good], wrong])
    if len(bad):
        add(f"notdate|{c}", c, "Impossible or unreadable dates", "These cells are no real dates: " + ", ".join(sorted(set(bad))[:6]),
            len(bad), False, {"empty": "Make these cells empty and list them", "text": "Keep the whole column as text"}, "empty",
            [(b, "(empty)") for b in sorted(set(bad))[:3]], rows=list(bad.index))
    return True


def _one_slip(a, b):
    """One wrong, missing or extra letter (long words), or two neighbours swapped"""
    if len(a) == len(b):
        d = [i for i in range(len(a)) if a[i] != b[i]]
        if len(d) == 2 and d[1] == d[0] + 1 and a[d[0]] == b[d[1]] and a[d[1]] == b[d[0]]:
            return True
        return len(d) == 1 and len(a) >= 6
    long, short = (a, b) if len(a) > len(b) else (b, a)
    return len(long) - len(short) == 1 and len(short) >= 5 and any(long[:i] + long[i + 1:] == short for i in range(len(long)))


def _find_spelling(c, v, add):
    counts = Counter(v)
    if len(counts) < 2 or len(counts) > 200 or len(counts) > 0.5 * len(v):
        return                                                           # names, comments and ids are not categories
    groups = {}
    for word in counts:
        if _key(word):
            groups.setdefault(_key(word), []).append(word)
    best = {k: max(ws, key=lambda w: (counts[w], not w.isupper(), not w.islower())) for k, ws in groups.items()}
    change = {w: best[k] for k, ws in groups.items() for w in ws if w != best[k]}
    if change:
        add(f"spelling|{c}", c, "Same word, written differently", "Only capitals, spaces, punctuation or umlauts differ.",
            sum(counts[w] for w in change), True, {"fix": "Yes, use the most common spelling", "leave": "No, leave them"}, "fix",
            list(change.items())[:4], change=change)
    total = {k: sum(counts[w] for w in ws) for k, ws in groups.items()}
    for k in sorted(total, key=total.get):
        if len(k) < 4:
            continue
        near = [o for o in total if o != k and total[k] <= 0.1 * total[o] and re.sub(r"\D", "", o) == re.sub(r"\D", "", k)
                and (_one_slip(k, o) or len(k) >= 5 and difflib.SequenceMatcher(None, k, o).ratio() >= 0.84)]
        if near:
            o = max(near, key=lambda o: difflib.SequenceMatcher(None, k, o).ratio())
            add(f"typo|{c}|{k}", c, "Possible typing mistake", f"\"{best[k]}\" ({total[k]}x) looks like \"{best[o]}\" ({total[o]}x).",
                total[k], False, {"fix": f"Typing mistake: change it to \"{best[o]}\"", "leave": "It is a different thing: leave it"},
                "leave", [(best[k], best[o])], change={w: best[o] for w in groups[k]})


def _find_duplicates(raw, issues, add):
    t = _apply(raw, issues, {i.id: i.choice for i in issues})[0]
    same = t.duplicated(keep="first") & t.notna().any(axis=1)
    if same.any():
        ids = [c for c in t if _is_id_name(c) and t.loc[~same, c].dropna().is_unique and t[c].notna().mean() > 0.9]
        remove = {"fix": "Remove the copies, keep the first one", "leave": "Keep them: they are separate events"}
        rows = ", ".join(str(r) for r in t.index[same][:8])
        add("duplicates", "all", "Identical rows",
            f"Rows {rows}{' …' if same.sum() > 8 else ''} repeat an earlier row" +
            (f", including the {ids[0]}." if ids else ". There is no unique number, so they could be real repeats."),
            same.sum(), bool(ids), remove, "fix" if ids else "leave")


# ------------------------------------------------------------------------------------------------ applying decisions
def _apply(raw, issues, choices):
    """Returns the table and, for every cell, the rule that changed it."""
    pick = lambda id: choices.get(id)
    by = {i.id: i for i in issues}
    t, rules = raw.copy(), []

    def put(c, new, rule):
        old = t[c]
        rows = [r for r, b, a in zip(t.index, old, new) if b is not a and not (b == a)]
        rules.extend((r, c, old[r], new[r], rule) for r in rows)
        t[c] = pd.Series(list(new), index=t.index, dtype=object)

    if pick("spaces") == "fix":
        for c in t:
            put(c, t[c].map(_tidy), "Extra spaces")
    none = {"", *(MISSING if pick("missing") == "fix" else ())}
    for c in t:
        old = t[c]
        new = pd.Series([None if _tidy(v).casefold() in none else v for v in old], index=t.index, dtype=object)
        rules.extend((r, c, old[r], None, "Words that mean \"no value\"") for r in t.index if new[r] is None and _tidy(old[r]))
        t[c] = new
    gone = {}
    if pick("blank_rows") == "fix":
        gone |= {r: "Completely empty rows" for r in t.index[t.isna().all(axis=1)]}
    for id, rule in (("totals", "Lines with a total"), ("footer", "Remarks below the table")):
        if pick(id) == "fix":
            gone |= {r: rule for r in by[id].data["rows"]}
    t = t.drop(index=list(gone))
    infos = []
    t = t[[c for c in t if pick(f"empty|{c}") != "fix"]].copy()

    for c in list(t):
        v = _filled(t[c])
        if v.empty:
            continue
        bare = v.map(_bare)
        good = bare.map(lambda b: bool(_NUMBER.match(b[0])))
        issue = by.get(f"number|{c}")
        is_number = good.mean() >= SHARE and not bare[good].map(lambda b: bool(re.match(r"0\d+$", b[0]))).any() \
            and not (_is_id_name(c) and bare[good].map(lambda b: b[0].isdigit()).all())
        if is_number:
            units = by.get(f"units|{c}")
            unit = pick(f"units|{c}")
            if pick(f"number|{c}") == "text" or pick(f"notnumber|{c}") == "text" or unit == "leave":
                infos.append(f"{c} stays text because of your decision. It can't be added up or shown as an amount.")
            else:
                style = pick(f"number|{c}") or (issue or units).data["style"] if issue or units else "dot"
                ok = set(v.index[good])
                if unit == "main":
                    other = {r for r in ok if bare[r][1] not in (None, units.data["top"])}
                    rules.extend((r, c, v[r], None, "Other currency or unit") for r in other)
                    ok -= other
                    v = v.drop(list(other))
                if unit == "split":
                    name = f"{c} unit"
                    while name in t:
                        name += " (new)"
                    t.insert(list(t).index(c) + 1, name, pd.Series({r: bare[r][1] or "no sign" for r in v.index}, dtype=object).reindex(t.index))
                    infos.append(f"{c} holds different currencies or units. A total over all of them is wrong. Filter by {name}.")
                new = {r: (to_number(x, style) if r in ok else None) for r, x in v.items()}
                for r, x in v.items():
                    if new[r] is None:
                        rules.append((r, c, x, None, "Text in a number column"))
                    elif not re.fullmatch(r"-?\d+(\.\d+)?", x):
                        rules.append((r, c, x, new[r], "Numbers written as text"))
                t[c] = pd.to_numeric(pd.Series([new.get(r) for r in t.index], index=t.index, dtype=object))
            continue
        parts = v.map(_date_parts)
        if parts.notna().mean() >= SHARE:
            if pick(f"date|{c}") == "text" or pick(f"notdate|{c}") == "text":
                infos.append(f"{c} stays text because of your decision. It can't be used for a chart over time.")
                continue
            order = pick(f"date|{c}") or "dmy"
            new = {r: (to_date(x, order) if parts[r] else None) for r, x in v.items()}
            for r, x in v.items():
                if new[r] is None:
                    rules.append((r, c, x, None, "Impossible or unreadable dates"))
                elif parts[r][0] != "ymd":
                    rules.append((r, c, x, new[r].strftime("%Y-%m-%d"), "Dates written as text"))
            t[c] = pd.to_datetime(pd.Series([new.get(r) for r in t.index], index=t.index))
            continue
        change = {}
        for i in issues:
            if i.column == c and i.id.startswith("typo|") and pick(i.id) == "fix":
                change.update(i.data["change"])
        spelling = by.get(f"spelling|{c}")
        if spelling and pick(spelling.id) == "fix":
            for w, b in spelling.data["change"].items():
                change[w] = change.get(b, b)
            for w in list(change):
                change[w] = spelling.data["change"].get(change[w], change[w])
        if change:
            put(c, t[c].map(lambda x: change.get(x, x)), "Spelling")
    return t, rules, gone, infos


def clean(raw, issues, choices=None):
    """choices: issue id -> option key. Anything not decided uses the suggestion."""
    choices = {i.id: (choices or {}).get(i.id, i.choice) for i in issues}
    t, rules, out, infos = _apply(raw, issues, choices)
    rules = [x for x in rules if x[0] not in out]
    gone = [(r, "all", "row", "removed", rule) for r, rule in out.items()]
    if choices.get("duplicates") == "fix":
        same = t.duplicated(keep="first") & t.notna().any(axis=1)
        gone += [(r, "all", "row", "removed", "Identical rows") for r in t.index[same]]
        t = t[~same]
    log = pd.DataFrame(rules + gone, columns=["row", "column", "before", "after", "rule"])
    log["after"] = pd.Series(["(empty)" if pd.isna(r[3]) else r[3] for r in rules + gone], dtype=object)
    notes = _notes(t)
    wide = next((i for i in issues if i.id == "wide"), None)
    if wide and choices["wide"] == "long":
        t, more = _to_long(t, wide.data["kind"], wide.data["months"])
        infos += more
    return Result(t, log.sort_values("row", kind="stable").reset_index(drop=True), notes, infos)


def _percent(x):
    return "less than 1%" if x < 0.01 else f"{x:.0%}"


def _notes(t):
    """Things worth a look. The tool can't know whether they are wrong, so it changes nothing."""
    notes = []
    for c in t:
        gaps = int(t[c].isna().sum())
        if gaps:
            notes.append(dict(column=c, kind="Missing values", count=gaps, rows=list(t.index[t[c].isna()][:8]),
                              text=f"{gaps} of {len(t)} cells are empty ({_percent(gaps / len(t))}). They were not filled in."))
        v = t[c].dropna()
        if pd.api.types.is_numeric_dtype(t[c]) and len(v) >= 20:
            mid = v.median()
            spread = (v - mid).abs().median() or v.std() or 1
            far = v[(v - mid).abs() > 15 * spread]
            if 0 < len(far) <= max(3, 0.02 * len(v)):
                notes.append(dict(column=c, kind="Unusual values", count=len(far), rows=list(far.index[:8]),
                                  text=f"Far away from the rest: {', '.join(f'{x:,.10g}' for x in far[:4])}. Typical is about {mid:,.4g}."))
            neg = v[v < 0]
            if 0 < len(neg) <= 0.05 * len(v):
                notes.append(dict(column=c, kind="Negative values", count=len(neg), rows=list(neg.index[:8]),
                                  text="Almost all values are positive. These could be returns or mistakes."))
        if pd.api.types.is_datetime64_any_dtype(t[c]):
            late = v[v > pd.Timestamp.now()]
            if len(late):
                notes.append(dict(column=c, kind="Dates in the future", count=len(late), rows=list(late.index[:8]),
                                  text=f"The latest is {late.max():%d %B %Y}."))
        if _is_id_name(c) and v.is_unique is False and v.nunique() > 0.9 * len(v):
            twice = v[v.duplicated(keep=False)]
            notes.append(dict(column=c, kind="Same number, different content", count=len(twice), rows=list(twice.index[:8]),
                              text="These numbers appear more than once, but the rows are not identical."))
    days = [c for c in t if pd.api.types.is_datetime64_any_dtype(t[c])]
    for a, b in ((a, b) for i, a in enumerate(days) for b in days[i + 1:]):
        both = t[[a, b]].dropna()
        for x, y in ((a, b), (b, a)):
            late = both[both[x] > both[y]]
            if len(both) >= 20 and 0 < len(late) <= 0.05 * len(both) and (both[x] < both[y]).mean() > 0.5:
                notes.append(dict(column=f"{x} and {y}", kind="Dates in the wrong order", count=len(late), rows=list(late.index[:8]),
                                  text=f"{x} is normally before {y}, but not here."))
    return notes

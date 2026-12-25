"""Finds problems in a table and fixes them, but only the way a person decided.

    issues = find_issues(raw)              what is wrong, with examples and a suggestion for each
    result = clean(raw, issues, choices)   the clean table and a list of every changed cell

"sure" issues have one sensible fix. Everything else is a question for a person.
Missing values are never filled in, and unusual values are never changed. They are only reported.
"""
import csv
import difflib
import io
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime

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


# ------------------------------------------------------------------------------------------------ reading
def read_file(data: bytes, name: str) -> pd.DataFrame:
    """Every cell stays text, so nothing is converted silently. The index is the row number in the file."""
    if name.lower().endswith((".xlsx", ".xlsm")):
        t = pd.read_excel(io.BytesIO(data), dtype=object, keep_default_na=False)
        t = t.map(lambda v: "" if v is None or v is pd.NaT else str(v))
    else:
        for code in ("utf-8-sig", "cp1252"):
            try:
                text = data.decode(code)
                break
            except UnicodeDecodeError:
                continue
        first = [line for line in text.splitlines()[:20] if line.strip()]
        if not first:
            raise ValueError("The file is empty.")
        mark = max(";,\t|", key=lambda m: min(len(next(csv.reader([line], delimiter=m))) for line in first))
        t = pd.read_csv(io.StringIO(text), sep=mark, dtype=str, keep_default_na=False, skip_blank_lines=False)
    names, seen = [], Counter()
    for i, c in enumerate(t.columns):
        c = re.sub(r"\s+", " ", str(c)).strip()
        c = f"column {i + 1}" if not c or c.startswith("Unnamed:") else c
        seen[c] += 1
        names.append(c if seen[c] == 1 else f"{c} ({seen[c]})")
    t.columns = names
    t.index = range(2, len(t) + 2)
    if t.empty:
        raise ValueError("The file has a header but no rows.")
    return t.astype(object)


# ------------------------------------------------------------------------------------------------ numbers
CURRENCY = {"€": "EUR", "eur": "EUR", "euro": "EUR", "$": "USD", "usd": "USD", "£": "GBP", "gbp": "GBP", "chf": "CHF"}
_NUMBER = re.compile(r"[+-]?(\d{1,3}([.,'\u2019 ])\d{3}(\2\d{3})*([.,]\d+)?|\d+([.,]\d+)?)$")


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
def _tidy(v):
    return re.sub(r"[\s\u00a0\u200b\ufeff]+", " ", v).strip()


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
    if len(units) > 1:
        add(f"units|{c}", c, "Different currencies or units in one column",
            "Found: " + ", ".join(f"{u} ({n}x)" for u, n in units.most_common()) + ". Adding them up would be wrong. "
            "Cells without a sign may be any of them.", sum(units.values()), False,
            {"leave": "Keep the column as text (safe)", "ignore": "They are all the same unit, ignore the signs"}, "leave")
    styles = Counter(texts.map(_style))
    unclear, comma, dot = styles["unclear"], styles["comma"], styles["dot"]
    style = "comma" if comma > dot else "dot"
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
        if n:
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
        if len(k) < 5:
            continue
        near = [o for o in total if o != k and total[k] <= 0.1 * total[o] and re.sub(r"\D", "", o) == re.sub(r"\D", "", k)
                and difflib.SequenceMatcher(None, k, o).ratio() >= 0.84]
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
    if pick("blank_rows") == "fix":
        t = t[t.notna().any(axis=1)]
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
            keep_text = pick(f"number|{c}") == "text" or pick(f"notnumber|{c}") == "text" or \
                (f"units|{c}" in by and pick(f"units|{c}") != "ignore")
            if not keep_text:
                style = pick(f"number|{c}") or (issue.data["style"] if issue else "dot")
                ok = set(v.index[good])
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
    return t, rules


def clean(raw, issues, choices=None):
    """choices: issue id -> option key. Anything not decided uses the suggestion."""
    choices = {i.id: (choices or {}).get(i.id, i.choice) for i in issues}
    t, rules = _apply(raw, issues, choices)
    gone = [(r, "all", "row", "removed", "Completely empty rows") for r in raw.index.difference(t.index)]
    if choices.get("duplicates") == "fix":
        same = t.duplicated(keep="first") & t.notna().any(axis=1)
        gone += [(r, "all", "row", "removed", "Identical rows") for r in t.index[same]]
        t = t[~same]
    log = pd.DataFrame(rules + gone, columns=["row", "column", "before", "after", "rule"])
    log["after"] = pd.Series(["(empty)" if pd.isna(r[3]) else r[3] for r in rules + gone], dtype=object)
    return Result(t, log.sort_values("row", kind="stable").reset_index(drop=True), _notes(t))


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
    return notes

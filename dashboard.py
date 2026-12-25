"""Chooses sensible numbers and charts for a table it has never seen. No AI in here: simple rules, and SQL for every number."""
import re
from dataclasses import dataclass

import duckdb
import pandas as pd
import plotly.graph_objects as go

from clean import _NUMBER, _bare, _is_id_name

BLUE, INK, SOFT, GRID = "#257de0", "#191919", "#666666", "#e7e7e7"
SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600"]             # fixed order, at most four lines in one chart
AVERAGE = re.compile(r"price|preis|rate|quote|score|percent|prozent|%|age$|alter|temp|avg|average|durchschnitt|bewertung|rating|delay|"
                     r"versp|duration|dauer|lat|lon|discount|rabatt|year|jahr", re.I)
MONEY = re.compile(r"revenue|umsatz|sales|amount|betrag|total|summe|turnover|erl[oö]s|profit|gewinn|cost|kosten", re.I)


STEPS = re.compile(r"\d\d (Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)|(\d{4} )?Q[1-4]|(19|20)\d\d")      # text that has a natural order
STOP = ("the and for with this that was were are not but you your have has had from they them their there what when will would very just also our out all can its "
        "about more than then been too one get got after which other some because only into over again could did does "
        "der die das und ist ich nicht mit ein eine einen einem einer war auf für den dem des von sehr aber auch sie wir ihr mir mich man wie zum zur bei nach "
        "noch nur wird sind hat habe haben hatte wurde werden dass aus als oder wenn kann schon mehr alles immer uns unser war es im in zu").split()


def q(name):
    return '"' + str(name).replace('"', '""') + '"'


@dataclass
class Chart:
    title: str
    kind: str                       # line, bar, histogram, number, table
    sql: str
    x: str = None
    y: str = None
    note: str = ""


def connect(table):
    """The clean table as `data`. The connection can't read files, reach the internet or change its own settings."""
    con = duckdb.connect(config={"enable_external_access": "false"})
    con.register("frame", table)
    con.execute("CREATE TABLE data AS SELECT * FROM frame")
    con.unregister("frame")
    con.execute("SET lock_configuration = true")
    return con


def columns(table):
    """What is each column good for?"""
    out = dict(numbers=[], dates=[], steps=[], groups=[], texts=[], other=[])
    for c in table:
        v = table[c].dropna()
        if v.empty:
            out["other"].append(c)
        elif pd.api.types.is_datetime64_any_dtype(table[c]):
            out["dates"].append(c)
        elif pd.api.types.is_numeric_dtype(table[c]):
            out["other" if _is_id_name(c) else "numbers"].append(c)
        elif v.nunique() >= 2 and v.map(lambda x: bool(STEPS.fullmatch(str(x)))).all():
            out["steps"].append(c)
        elif len(v) >= 10 and v.map(lambda x: str(x).count(" ")).mean() >= 3 and v.nunique() > 0.5 * len(v):
            out["texts"].append(c)
        elif v.map(lambda x: bool(_NUMBER.match(_bare(str(x))[0])) and not str(x).isalnum()).mean() > 0.5:
            out["other"].append(c)                                       # amounts that stayed text are no categories
        elif 2 <= v.nunique() <= 60 and v.nunique() <= 0.5 * len(v):
            out["groups"].append(c)
        else:
            out["other"].append(c)
    out["numbers"].sort(key=lambda c: (not MONEY.search(c), list(table).index(c)))
    return out


def default_way(measure):
    return "avg" if measure and AVERAGE.search(measure) and not MONEY.search(measure) else "sum"


def _value(measure, way):
    return "count(*)" if not measure else f"{way}({q(measure)})"


def _label(measure, way):
    if not measure:
        return "Number of rows"
    return measure if way == "sum" and re.match(r"total|sum", measure, re.I) else f"{'Average' if way == 'avg' else 'Total'} {measure}"


def _span(con, day):
    """Step for the time axis and the usual range. One date such as 2062 would squeeze everything else into one point."""
    lo, hi, a, b, n = con.execute(f"SELECT min({q(day)}), max({q(day)}), quantile_disc({q(day)}, 0.02), quantile_disc({q(day)}, 0.98), count({q(day)}) FROM data").fetchone()
    limits = None
    if n >= 50 and b > a:
        first, last = a - 1.0 * (b - a), b + 1.0 * (b - a)
        if lo < first or hi > last:
            limits = (first.date(), last.date())
            lo, hi = max(lo, a), min(hi, b)
    days = (hi - lo).days if lo else 0
    return ("day" if days <= 45 else "week" if days <= 200 else "month" if days <= 366 * 6 else "year"), limits


def make(con, table, measure=None, way="sum", where=""):
    """The four headline numbers and up to five charts. `where` is a ready SQL condition from the filters."""
    kinds = columns(table)
    w = f" WHERE {where}" if where else ""
    val, name = _value(measure, way), _label(measure, way)
    heads = [("Rows", con.execute(f"SELECT count(*) FROM data{w}").fetchone()[0])]
    if measure:
        total, mean, mid = con.execute(f"SELECT sum({q(measure)}), avg({q(measure)}), median({q(measure)}) FROM data{w}").fetchone()
        heads += ([(_label(measure, "sum"), total)] if way == "sum" else []) + [(f"Average {measure}", mean), (f"Middle value of {measure}", mid)]
    charts = []
    if kinds["dates"]:
        d = kinds["dates"][0]
        step, limits = _span(con, d)
        more = f"{w}{' AND' if w else ' WHERE'} {q(d)} IS NOT NULL" + (f" AND {q(d)} BETWEEN '{limits[0]}' AND '{limits[1]}'" if limits else "")
        charts.append(Chart(f"{name} per {step}", "line",
                            f"SELECT date_trunc('{step}', {q(d)}) AS {step}, {val} AS value\nFROM data{more}\nGROUP BY 1 ORDER BY 1", step, "value"))
        end = con.execute(f"SELECT max({q(d)}), last_day(max({q(d)})) FROM data{w}").fetchone()
        if limits:
            far = con.execute(f"SELECT count(*) FROM data{w}{' AND' if w else ' WHERE'} {q(d)} NOT BETWEEN '{limits[0]}' AND '{limits[1]}'").fetchone()[0]
            if far:
                charts[-1].note = f"{far} row{'s' * (far > 1)} with a date far away from all others {'are' if far > 1 else 'is'} not in this chart."
        elif step == "month" and end[0] and end[0].date() < end[1]:
            charts[-1].note = f"The last month ends on {end[0]:%d %B}, so it is not complete."
    elif kinds["steps"]:
        s = kinds["steps"][0]
        charts.append(Chart(f"{name} by {s}", "line", f"SELECT {q(s)}, {val} AS value\nFROM data{w}{' AND' if w else ' WHERE'} {q(s)} IS NOT NULL\n"
                            f"GROUP BY 1 ORDER BY 1", s, "value"))
    for g in (kinds["groups"] + (kinds["steps"] if kinds["dates"] else kinds["steps"][1:]))[:4]:
        charts.append(Chart(f"{name} by {g}", "bar",
                            f"SELECT coalesce({q(g)}, '(empty)') AS {q(g)}, {val} AS value\nFROM data{w}\nGROUP BY 1 ORDER BY value DESC NULLS LAST\nLIMIT 12",
                            g, "value", "Only the 12 largest are shown." if table[g].nunique() > 12 else ""))
    for c in kinds["texts"][:2]:
        stop = ", ".join(f"'{x}'" for x in STOP)
        charts.append(Chart(f"Most common words in {c}", "bar",
                            f"SELECT word, count(*) AS value\nFROM (SELECT DISTINCT rowid, unnest(string_split_regex(lower({q(c)}), '[^\\p{{L}}]+')) AS word\n"
                            f"      FROM data{w})\nWHERE length(word) > 2 AND word NOT IN ({stop})\nGROUP BY 1 ORDER BY value DESC, word\nLIMIT 12",
                            "word", "value", "Number of rows with this word. A word alone doesn't tell whether the text is positive or negative."))
    if measure:
        charts.append(Chart(f"How {measure} is spread", "histogram", f"SELECT {q(measure)} AS value\nFROM data{w}{' AND' if w else ' WHERE'} {q(measure)} IS NOT NULL", "value"))
    return heads, charts


def gaps(con, measure, where=""):
    """Rows without a value are missing in every total. The person has to know that."""
    if not measure:
        return ""
    n, all_ = con.execute(f"SELECT count(*) FILTER ({q(measure)} IS NULL), count(*) FROM data{' WHERE ' + where if where else ''}").fetchone()
    return f"{n:,} of {all_:,} rows have no {measure}. They are not in the totals, so the real total may be different." if n else ""


def short(x):
    if x is None or pd.isna(x):
        return "–"
    if isinstance(x, (int,)) or float(x).is_integer() and abs(x) < 1e6:
        return f"{int(x):,}"
    return f"{x / 1e6:,.2f} million" if abs(x) >= 1e6 else f"{x:,.0f}" if abs(x) >= 1000 else f"{x:,.2f}"


def figure(chart, rows):
    """Draws a chart from the rows its SQL returned."""
    f = go.Figure()
    if chart.kind == "line":
        cols = [c for c in rows if c != chart.x and pd.api.types.is_numeric_dtype(rows[c])][:4]
        for i, c in enumerate(cols):
            f.add_scatter(x=rows[chart.x], y=rows[c], mode="lines+markers", name=c, line=dict(color=SERIES[i], width=2), marker=dict(size=7),
                          hovertemplate="%{x}<br><b>%{y:,.2f}</b><extra>" + (c if len(cols) > 1 else "") + "</extra>")
        f.update_layout(showlegend=len(cols) > 1)
        f.update_yaxes(rangemode="tozero")
        if not pd.api.types.is_datetime64_any_dtype(rows[chart.x]) and not pd.api.types.is_numeric_dtype(rows[chart.x]):
            f.update_xaxes(type="category")
    elif chart.kind == "bar":
        r = rows.iloc[::-1]
        f.add_bar(x=r[chart.y], y=r[chart.x].astype(str), orientation="h", marker=dict(color=BLUE, cornerradius=4), width=0.62,
                  text=[short(v) for v in r[chart.y]], textposition="outside", cliponaxis=False, textfont=dict(color=INK, size=14),
                  hovertemplate="%{y}<br><b>%{x:,.2f}</b><extra></extra>")
        f.update_xaxes(visible=False)
        f.update_yaxes(type="category", showgrid=False)
    elif chart.kind == "histogram":
        f.add_histogram(x=rows[chart.x], marker=dict(color=BLUE, line=dict(color="#ffffff", width=2)), nbinsx=30,
                        hovertemplate="%{x}<br><b>%{y} rows</b><extra></extra>")
        f.update_yaxes(title="Rows")
    f.update_layout(height=46 * len(rows) + 30 if chart.kind == "bar" else 320, margin=dict(l=8, r=70 if chart.kind == "bar" else 16, t=8, b=8),
                    paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)", font=dict(size=14, color=SOFT, family="Source Sans Pro, Arial, sans-serif"),
                    legend=dict(orientation="h", y=1.12), hoverlabel=dict(bgcolor="#ffffff", font_color=INK), bargap=0.05)
    f.update_yaxes(gridcolor=GRID, zerolinecolor="#c2c2c2", automargin=True)
    f.update_xaxes(showgrid=False, linecolor="#c2c2c2", automargin=True)
    return f

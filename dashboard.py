"""Chooses sensible numbers and charts for a table it has never seen. No AI in here: simple rules, and SQL for every number."""
import re
from dataclasses import dataclass

import duckdb
import pandas as pd
import plotly.graph_objects as go

from clean import _is_id_name

BLUE, INK, SOFT, GRID = "#257de0", "#191919", "#666666", "#e7e7e7"
SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600"]             # fixed order, at most four lines in one chart
AVERAGE = re.compile(r"price|preis|rate|quote|score|percent|prozent|%|age$|alter|temp|avg|average|durchschnitt|bewertung|rating|delay|"
                     r"versp|duration|dauer|lat|lon|discount|rabatt|year|jahr", re.I)
MONEY = re.compile(r"revenue|umsatz|sales|amount|betrag|total|summe|turnover|erl[oö]s|profit|gewinn|cost|kosten", re.I)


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
    out = dict(numbers=[], dates=[], groups=[], other=[])
    for c in table:
        v = table[c].dropna()
        if v.empty:
            out["other"].append(c)
        elif pd.api.types.is_datetime64_any_dtype(table[c]):
            out["dates"].append(c)
        elif pd.api.types.is_numeric_dtype(table[c]):
            out["other" if _is_id_name(c) else "numbers"].append(c)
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
    return "Number of rows" if not measure else f"{'Average' if way == 'avg' else 'Total'} {measure}"


def _step(con, day):
    lo, hi = con.execute(f"SELECT min({q(day)}), max({q(day)}) FROM data").fetchone()
    days = (hi - lo).days if lo else 0
    return "day" if days <= 45 else "week" if days <= 200 else "month" if days <= 366 * 6 else "year"


def make(con, table, measure=None, way="sum", where=""):
    """The four headline numbers and up to five charts. `where` is a ready SQL condition from the filters."""
    kinds = columns(table)
    w = f" WHERE {where}" if where else ""
    val, name = _value(measure, way), _label(measure, way)
    heads = [("Rows", con.execute(f"SELECT count(*) FROM data{w}").fetchone()[0])]
    if measure:
        total, mean, mid = con.execute(f"SELECT sum({q(measure)}), avg({q(measure)}), median({q(measure)}) FROM data{w}").fetchone()
        heads += ([(f"Total {measure}", total)] if way == "sum" else []) + [(f"Average {measure}", mean), (f"Middle value of {measure}", mid)]
    charts = []
    if kinds["dates"]:
        d = kinds["dates"][0]
        step = _step(con, d)
        more = f"{w}{' AND' if w else ' WHERE'} {q(d)} IS NOT NULL"
        charts.append(Chart(f"{name} per {step}", "line",
                            f"SELECT date_trunc('{step}', {q(d)}) AS {step}, {val} AS value\nFROM data{more}\nGROUP BY 1 ORDER BY 1", step, "value"))
        end = con.execute(f"SELECT max({q(d)}), last_day(max({q(d)})) FROM data{w}").fetchone()
        if step == "month" and end[0] and end[0].date() < end[1]:
            charts[-1].note = f"The last month ends on {end[0]:%d %B}, so it is not complete."
    for g in kinds["groups"][:3]:
        charts.append(Chart(f"{name} by {g}", "bar",
                            f"SELECT coalesce({q(g)}, '(empty)') AS {q(g)}, {val} AS value\nFROM data{w}\nGROUP BY 1 ORDER BY value DESC NULLS LAST\nLIMIT 12",
                            g, "value", "Only the 12 largest are shown." if table[g].nunique() > 12 else ""))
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

"""One HTML file with the person's own conclusion, the charts, and an honest record of what was changed in the data."""
import html
from datetime import date

from dashboard import figure, short

e = lambda v: html.escape(str(v))
STYLE = """body{max-width:860px;margin:40px auto;padding:0 20px;font:17px/1.55 'Source Sans 3',Arial,sans-serif;color:#191919}
h1{font-size:36px;line-height:1.1;margin:0 0 6px}h2{font-size:25px;margin:44px 0 10px}h3{font-size:19px;margin:28px 0 4px}
.soft{color:#666}.heads{display:flex;flex-wrap:wrap;gap:12px 44px;margin:26px 0}.heads b{display:block;font-size:30px;line-height:1.15}
table{border-collapse:collapse;width:100%;font-size:16px}td,th{text-align:left;padding:7px 10px 7px 0;border-bottom:1px solid #ddd;vertical-align:top}
.own{background:#eaf3fe;padding:18px 22px;white-space:pre-wrap}details{margin:6px 0 0}pre{white-space:pre-wrap;background:#f4f4f4;padding:12px;font-size:14px}
@media print{details{display:none}h3{break-after:avoid}}"""


def build(name, own, heads, charts, result, issues, choices, raw_rows, gap="", read=()):
    """own: dict(finding, reason, advice) written by the person. charts: list of (Chart, rows)."""
    titles = (("finding", "What I found"), ("reason", "Why it happens"), ("advice", "What I recommend"))
    written = "".join(f"<h3>{t}</h3><div class=own>{e(own[k].strip())}</div>" for k, t in titles if own.get(k, "").strip())
    if not written:
        written = "<p><strong>The conclusion is still missing.</strong> The charts show what happened. A person has to add why, and what to do.</p>"
    parts, first = [], True
    for chart, rows in charts:
        if chart.kind in ("line", "bar", "histogram"):
            body = figure(chart, rows).to_html(full_html=False, include_plotlyjs=first, config={"displayModeBar": False})
            first = False
        elif chart.kind == "number":
            body = f"<p style='font-size:32px'><strong>{e(short(rows.iat[0, 0]) if isinstance(rows.iat[0, 0], (int, float)) else rows.iat[0, 0])}</strong></p>"
        else:
            body = rows.head(30).to_html(index=False, border=0, escape=True)
        parts.append(f"<h3>{e(chart.title)}</h3>{body}" + (f"<p class=soft>{e(chart.note)}</p>" if chart.note else "") +
                     f"<details><summary>How this was calculated</summary><pre>{e(chart.sql)}</pre></details>")
    changed = result.log.groupby("rule").size().sort_values(ascending=False)
    rules = "".join(f"<tr><td>{e(k)}</td><td>{v:,}</td></tr>" for k, v in changed.items()) or "<tr><td>Nothing was changed</td><td>0</td></tr>"
    asked = "".join(f"<tr><td>{e(i.column)}</td><td>{e(i.title)}: {e(i.detail)}</td><td>{e(i.options[choices.get(i.id, i.choice)])}</td></tr>"
                    for i in issues if not i.sure)
    look = "".join(f"<tr><td>{e(n['column'])}</td><td>{e(n['kind'])}</td><td>{e(n['text'])} Rows in the file: {', '.join(map(str, n['rows']))}"
                   f"{' …' if n['count'] > len(n['rows']) else ''}</td></tr>" for n in result.notes)
    infos = "".join(f"<li>{e(x)}</li>" for x in [*read, *result.infos])
    infos = f"<h3>Good to know</h3><ul>{infos}</ul>" if infos else ""
    return f"""<!DOCTYPE html><html lang=en><head><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Report: {e(name)}</title><style>{STYLE}</style></head><body>
<h1>Report: {e(name)}</h1><p class=soft>{date.today():%d %B %Y} · {len(result.table):,} rows after cleaning, {raw_rows:,} in the file</p>
<h2>Conclusion</h2>{written}
<div class=heads>{''.join(f'<div><b>{e(short(v))}</b>{e(k)}</div>' for k, v in heads)}</div>{f'<p class=soft>{e(gap)}</p>' if gap else ''}
<h2>Charts</h2>{''.join(parts)}
<h2>What was changed in the data</h2><table><tr><th>Change</th><th>Cells or rows</th></tr>{rules}</table>
{f'<h3>Decisions made by a person</h3><table><tr><th>Column</th><th>Question</th><th>Decision</th></tr>{asked}</table>' if asked else ''}
{infos}
<h2>What this data can't tell you</h2>{f'<table><tr><th>Column</th><th>Point</th><th>Detail</th></tr>{look}</table>' if look else '<p>No missing or unusual values were found.</p>'}
</body></html>"""

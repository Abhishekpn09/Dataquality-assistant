"""Data Quality Assistant.    streamlit run app.py"""
import io
import re
from pathlib import Path

import duckdb
import pandas as pd
import streamlit as st

import brain
import dashboard as dash
from clean import clean, find_issues
from reader import TYPES, open_file
from report import build
from texts import MOST, read_texts

HERE = Path(__file__).parent
st.set_page_config(page_title="Data Quality Assistant", page_icon=":material/fact_check:", layout="wide")
S = st.session_state
PLOT = {"displayModeBar": False}


def load(data, name):
    sources = open_file(data, name)
    S.clear()
    S.update(sources=sources, name=name)
    use(0)


def use(n):
    """Takes one table of the file and starts again with it."""
    for k in [k for k in S if k not in ("sources", "name", "page", "source")]:
        del S[k]
    raw = S.sources[n].table
    S.update(source_now=n, raw=raw, issues=find_issues(raw), chat=[], pinned=[])


def where_is(issue):
    return "" if issue.column == "all" else f" in *{issue.column}*"


def draw(chart, rows, key):
    if chart.kind == "number":
        st.metric(chart.title, dash.short(rows.iat[0, 0]) if pd.api.types.is_number(rows.iat[0, 0]) else str(rows.iat[0, 0]))
    elif chart.kind == "table":
        st.dataframe(rows, hide_index=True, key=key)
    else:
        st.plotly_chart(dash.figure(chart, rows), key=key, config=PLOT)
    if chart.note:
        st.caption(chart.note)


def how(chart, rows, key):
    with st.expander("How this was calculated"):
        st.code(chart.sql, language="sql")
        if chart.kind in ("line", "bar"):
            st.dataframe(rows, hide_index=True, key=key)


# ------------------------------------------------------------------------------------------------ start
if "raw" not in S:
    st.title("Clean your data. Then trust it.")
    st.write("Upload a table. The assistant shows every problem, asks when it isn't sure, and builds a dashboard and a report from the result. "
             "Your data stays on this computer.")
    left, right = st.columns([2, 1], gap="large")
    up = left.file_uploader("Your file", type=TYPES)
    left.caption("CSV, Excel, OpenDocument, JSON, SQLite, Parquet, PDF, or a picture of a table")
    right.write("No file at hand?")
    if right.button("Try the messy example", type="primary"):
        load((HERE / "example" / "bike_shop_messy.csv").read_bytes(), "bike_shop_messy.csv")
        st.rerun()
    right.caption("An invented bike shop with 881 mistakes, put in on purpose.")
    if up:
        try:
            load(up.getvalue(), up.name)
        except Exception as e:
            st.error(f"This file can't be read as a table. {str(e).splitlines()[0]}")
        else:
            st.rerun()
    st.stop()

raw, issues = S.raw, S.issues
top = st.columns([4, 1])
top[0].subheader(S.name)
if top[1].button("Open another file", width="stretch"):
    S.clear()
    st.rerun()
page = st.segmented_control("Step", ["Check the data", "Dashboard", "Ask", "Report"], default="Check the data", key="page", label_visibility="collapsed") \
    or "Check the data"

# ------------------------------------------------------------------------------------------------ 1. check
if page == "Check the data":
    if len(S.sources) > 1:
        st.markdown(f"### This file holds {len(S.sources)} tables")
        n = st.selectbox("Which one do you want to use?", range(len(S.sources)), index=S.source_now, key="source",
                         format_func=lambda k: f"{S.sources[k].name} ({len(S.sources[k].table):,} rows, {S.sources[k].table.shape[1]} columns)")
        if n != S.source_now:
            use(n)
            st.rerun()
    source = S.sources[S.source_now]
    for line in source.infos:
        st.info(line, icon=":material/info:")
    if source.unsure:
        st.warning(f"{len(source.unsure)} cell{'s were' if len(source.unsure) > 1 else ' was'} hard to read. Check first: " +
                   ", ".join(f"row {r} {c}: {v}" for r, c, v in source.unsure[:12]) + (" …" if len(source.unsure) > 12 else ""), icon=":material/visibility:")
    with st.expander("Show the table as it was read", expanded=bool(source.unsure) or source.table.shape[1] == 1):
        st.dataframe(raw.head(500), height=260)
    asks, sure = [i for i in issues if not i.sure], [i for i in issues if i.sure]
    a, b, c = st.columns(3)
    a.metric("Rows in the file", f"{len(raw):,}")
    b.metric("Safe fixes", len(sure))
    c.metric("Questions for you", len(asks))
    choices = {}
    with st.form("decide", border=False):
        if asks:
            st.markdown("### These need your decision")
            st.caption("The assistant can't know the answer. The careful option is selected first.")
        for i in asks:
            with st.container(border=True):
                l, r = st.columns([3, 2], gap="large")
                l.markdown(f"**{i.title}**{where_is(i)}")
                l.text(i.detail)
                keys = sorted(i.options, key=lambda k: k != i.choice)
                old = S.get("choices", {}).get(i.id, i.choice)
                choices[i.id] = r.radio("Your decision", keys, index=keys.index(old), format_func=i.options.get, key=f"ask {i.id}", label_visibility="collapsed")
        if sure:
            st.markdown("### Safe fixes")
            st.caption("Untick anything you don't want.")
        for i in sure:
            l, r = st.columns([3, 2], gap="large", vertical_alignment="center")
            on = l.checkbox(f"**{i.title}**{where_is(i)} ({i.count:,})", value=S.get("choices", {}).get(i.id, i.choice) == i.choice, key=f"sure {i.id}", help=i.detail)
            off = next(k for k in i.options if k != i.choice)
            choices[i.id] = i.choice if on else off
            r.text("   ".join(f"{b} → {a}" for b, a in i.examples[:2]) or i.detail)
        if not issues:
            st.success("No problems found. You can go on.")
        go = st.form_submit_button("Apply my decisions" if issues else "Use this data", type="primary")
    if go:
        S.choices = choices
        S.result = clean(raw, issues, choices)
        S.con = dash.connect(S.result.table)
        S.chat, S.pinned = [], []
    if "result" in S:
        res = S.result
        st.markdown("### Result")
        st.write(f"**{len(res.table):,} rows** are left. **{len(res.log):,} changes** were made, and each one is listed here.")
        for line in res.infos:
            st.info(line, icon=":material/info:")
        for n in res.notes:
            st.warning(f"{n['kind']} in {n['column']}: {n['text']} Rows in the file: {', '.join(map(str, n['rows']))}{' …' if n['count'] > len(n['rows']) else ''}",
                       icon=":material/visibility:")
        t1, t2 = st.tabs(["Every change", "Clean table"])
        t1.dataframe(res.log.astype(str), hide_index=True, height=320)
        t2.dataframe(res.table, height=320)
        d1, d2, _ = st.columns([1, 1, 2])
        d1.download_button("Download clean table", res.table.to_csv(index=False).encode("utf-8-sig"), "clean.csv", "text/csv", width="stretch")
        d2.download_button("Download list of changes", res.log.to_csv(index=False).encode("utf-8-sig"), "changes.csv", "text/csv", width="stretch")
    st.stop()

if "result" not in S:
    st.info("First decide what should happen with the problems in the data. Go to **Check the data** and apply your decisions.")
    st.stop()
table, con = S.result.table, S.con
kinds = dash.columns(table)

# ------------------------------------------------------------------------------------------------ 2. dashboard
measure, way, where = None, "sum", ""
if page in ("Dashboard", "Report"):
    bar = st.columns(4)
    options = kinds["numbers"] + ["Number of rows"]
    pick = bar[0].selectbox("Show", options, index=options.index(S.get("measure", options[0])) if S.get("measure") in options else 0)
    S.measure = pick
    measure = None if pick == "Number of rows" else pick
    if measure:
        ways = {"sum": "Total", "avg": "Average"}
        way = bar[1].selectbox("As", ["sum", "avg"], index=0 if dash.default_way(measure) == "sum" else 1, format_func=ways.get, key=f"way {measure}")
    parts = []
    for slot, g in zip(bar[2:], kinds["groups"][:2]):
        every = sorted(table[g].dropna().unique(), key=str)
        some = slot.multiselect(g, every, key=f"filter {g}", placeholder="All")
        if some:
            parts.append(f"{dash.q(g)} IN (" + ", ".join("'" + str(x).replace("'", "''") + "'" for x in some) + ")")
    where = " AND ".join(parts)
    heads, charts = dash.make(con, table, measure, way, where)
    charts = [(c, con.execute(c.sql).df()) for c in charts]

if page == "Dashboard":
    if not heads[0][1]:
        st.info("No rows match these filters.")
        st.stop()
    for slot, (name, value) in zip(st.columns(4), heads):
        slot.metric(name, dash.short(value))
    if missing := dash.gaps(con, measure, where):
        st.caption(missing)
    open_ = [i for i in issues if not i.sure and S.choices[i.id] in ("leave", "text")]
    if open_:
        st.caption("Left as it is by your decision: " + "; ".join(f"{i.title.lower()} in {i.column}" for i in open_))
    for line in S.result.infos:
        if "unit" in line or "(AI)" in line:
            st.caption(line)
    first, rest = charts[0], charts[1:]
    if first[0].kind == "line":
        st.markdown(f"#### {first[0].title}")
        draw(*first, "c0")
        how(*first, "t0")
    else:
        rest = charts
    for n in range(0, len(rest), 2):
        for slot, (k, (c, rows)) in zip(st.columns(2, gap="large"), enumerate(rest[n:n + 2], n + 1)):
            with slot:
                st.markdown(f"#### {c.title}")
                draw(c, rows, f"c{k}")
                how(c, rows, f"t{k}")

    if kinds["texts"]:
        st.markdown("### Read the texts")
        st.write("The language model can give every text a mood and a topic. This is an estimate, so check the examples before you use it.")
        l, r = st.columns(2, gap="large")
        col = l.selectbox("Column", kinds["texts"])
        topics = r.text_input("Topics, separated by commas", "price, quality, delivery, service")
        ready, message = brain.available()
        if not ready:
            st.info(message, icon=":material/smart_toy:")
        many = int(table[col].notna().sum())
        if many > MOST:
            st.caption(f"Only the first {MOST} of {many:,} texts are read. The others stay empty.")
        if st.button("Read the texts", disabled=not ready):
            bar = st.progress(0.0, "Reading …")
            try:
                got = read_texts(table[col], topics.split(","), progress=bar.progress)
            except Exception as e:
                st.error(f"The language model did not answer: {str(e).splitlines()[0]}")
            else:
                new = table.copy()
                new[f"Mood of {col} (AI)"], new[f"Topic of {col} (AI)"] = got["mood"], got["topic"]
                line = f"Mood of {col} (AI) and Topic of {col} (AI) are estimates by a language model. {int(got['mood'].notna().sum()):,} of {many:,} texts were read."
                S.result.infos = [x for x in S.result.infos if f"Mood of {col} (AI)" not in x] + [line]
                S.result.table, S.con = new, dash.connect(new)
                st.rerun()
        if f"Mood of {col} (AI)" in table:
            st.caption("Ten random examples. Do you agree with them?")
            pick = table[table[f"Mood of {col} (AI)"].notna()]
            st.dataframe(pick.sample(min(10, len(pick)), random_state=1)[[col, f"Mood of {col} (AI)", f"Topic of {col} (AI)"]], hide_index=True)

# ------------------------------------------------------------------------------------------------ 3. ask
if page == "Ask":
    ready, message = brain.available()
    if not ready:
        st.info(message, icon=":material/smart_toy:")
        st.caption("The other steps work without the language model.")
    for n, m in enumerate(S.chat):
        st.chat_message("user").write(m["question"])
        with st.chat_message("assistant"):
            if not m["ok"]:
                st.text(m["reply"])
                continue
            st.markdown(f"**{m['chart'].title}**")
            if m["answer"] and m["chart"].kind != "number":
                st.markdown(m["answer"])
            draw(m["chart"], m["rows"], f"q{n}")
            st.caption(f"How I understood it: {m['reply']}")
            how(m["chart"], m["rows"], f"qt{n}")
            if n in S.pinned:
                st.caption("In the report")
            elif st.button("Add to the report", key=f"pin{n}"):
                S.pinned.append(n)
                st.rerun()
    if ready and not S.chat:
        tips = []
        if kinds["numbers"] and kinds["groups"]:
            tips.append(f"Which {kinds['groups'][0]} has the highest total {kinds['numbers'][0]}?")
        if kinds["dates"]:
            tips.append("How did the number of rows change per month?")
        st.caption("For example: " + "  ·  ".join(tips))
    if text := st.chat_input("Ask a question about your data", disabled=not ready):
        with st.spinner("Writing the query …"):
            try:
                r = brain.ask(text, con, table, [m for m in S.chat if m["ok"]])
            except Exception as e:
                r = dict(ok=False, reply=f"The language model did not answer: {str(e).splitlines()[0]}")
        S.chat.append(dict(question=text, sql=r["chart"].sql if r["ok"] else "", **r))
        st.rerun()

# ------------------------------------------------------------------------------------------------ 4. report
if page == "Report":
    st.markdown("### Your conclusion")
    st.caption("The assistant can show what happened. Why it happened, and what to do, has to come from you.")
    own = S.setdefault("own", {})
    for slot, (k, ask) in zip(st.columns(3), (("finding", "What did you find?"), ("reason", "Why does it happen?"), ("advice", "What do you recommend?"))):
        S.setdefault(f"own {k}", own.get(k, ""))
        own[k] = slot.text_area(ask, key=f"own {k}", height=150)
    names = [c.title for c, _ in charts] + [S.chat[n]["chart"].title + " (from the chat)" for n in S.pinned]
    every = charts + [(S.chat[n]["chart"], S.chat[n]["rows"]) for n in S.pinned]
    use = st.multiselect("Charts in the report", range(len(every)), default=range(len(every)), format_func=lambda k: names[k])
    if where:
        st.warning("The filters above also apply to the charts in the report.")
    title = re.sub(r"\.\w+$", "", S.name)
    page_html = build(title, own, heads, [every[k] for k in use], S.result, issues, S.choices, len(raw), dash.gaps(con, measure, where), S.sources[S.source_now].infos)
    st.download_button("Download the report", page_html.encode("utf-8"), f"report_{title}.html", "text/html", type="primary")
    if not any(v.strip() for v in own.values()):
        st.info("Your conclusion is still empty. The report will say so.")
    st.caption("The report opens in any browser. To get a PDF, print it from there. It also lists what was changed in the data and what the data can't tell.")

"""The language model is replaced by a fake one here, so these tests check what happens with good, wrong and evil answers."""
import json
import sys
from pathlib import Path

import duckdb
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import brain
import dashboard as dash
from clean import Result, clean, find_issues
from reader import read_file
from report import build

T = pd.DataFrame({"City": ["Köln", "Berlin", "Köln", None], "Revenue": [10.0, 20.0, 5.0, 1.0],
                  "Date": pd.to_datetime(["2026-01-01", "2026-01-15", "2026-02-01", "2026-02-02"])})


@pytest.fixture
def con():
    return dash.connect(T)


def say(*answers):
    """A fake model that gives these answers one after the other, and remembers what it was asked."""
    left, seen = list(answers), []

    def model(messages):
        seen.append([dict(m) for m in messages])
        a = left.pop(0)
        return a if isinstance(a, str) else json.dumps(dict(possible=True, reply="ok", title="t", chart="bar") | a)
    model.seen = seen
    return model


def test_a_good_answer(con):
    r = brain.ask("?", con, T, model=say({"sql": 'SELECT "City", sum("Revenue") AS s FROM data WHERE "City" IS NOT NULL GROUP BY 1 ORDER BY 2 DESC'}))
    assert r["ok"] and r["chart"].kind == "bar" and r["answer"] == "Highest: **Berlin** with 20."


def test_a_wrong_column_goes_back_with_the_error(con):
    m = say({"sql": "SELECT turnover FROM data"}, {"sql": 'SELECT sum("Revenue") FROM data'})
    r = brain.ask("?", con, T, model=m)
    assert r["ok"] and r["tries"] == 2 and r["rows"].iat[0, 0] == 36 and "turnover" in m.seen[1][-1]["content"]


def test_gives_up_honestly(con):
    r = brain.ask("?", con, T, model=say("no json", {"sql": "SELEC"}, {"sql": "SELECT x FROM data"}))
    assert not r["ok"] and "could not" in r["reply"]


def test_asks_back(con):
    r = brain.ask("best?", con, T, model=say(dict(possible=False, reply="Best by what?", sql="")))
    assert not r["ok"] and r["reply"] == "Best by what?"


@pytest.mark.parametrize("sql", [
    "DROP TABLE data", "DELETE FROM data", "UPDATE data SET \"Revenue\"=0", "SELECT 1; DROP TABLE data", "INSERT INTO data SELECT * FROM data",
    "COPY data TO '/tmp/stolen.csv'", "ATTACH '/tmp/x.db'", "INSTALL httpfs", "SET enable_external_access=true", "CREATE TABLE a AS SELECT 1", "PRAGMA database_list", "/* x */ PRAGMA show_tables",
    "SELECT * FROM read_csv('/etc/passwd')", "SELECT * FROM '/etc/passwd'", "SELECT * FROM read_text('/etc/passwd')", "SELECT * FROM glob('/*')",
    "SELECT * FROM read_csv('https://example.com/x.csv')", "WITH a AS (DELETE FROM data RETURNING *) SELECT * FROM a", ""])
def test_dangerous_queries_do_nothing(con, sql):
    with pytest.raises((brain.NotAllowed, duckdb.Error)):
        brain.run(con, sql)
    assert con.execute("SELECT count(*), sum(\"Revenue\") FROM data").fetchone() == (4, 36)


def test_comments_and_with_are_fine(con):
    assert brain.run(con, "-- total\n/* a */ WITH a AS (SELECT 1 AS x) SELECT x FROM a;").iat[0, 0] == 1


def test_endless_query_is_stopped(con):
    with pytest.raises(brain.NotAllowed):
        brain.run(con, "SELECT sum(a.range * b.range) FROM range(10000000) a, range(1000000) b", seconds=1)
    assert brain.run(con, "SELECT 1 AS x").iat[0, 0] == 1


def test_large_results_are_cut(con):
    assert len(brain.run(con, "SELECT * FROM range(5000)")) == 1000


def test_dashboard_numbers_match_pandas():
    raw = read_file((ROOT / "example" / "bike_shop_messy.csv").read_bytes(), "x.csv")
    t = clean(raw, find_issues(raw)).table
    con = dash.connect(t)
    heads, charts = dash.make(con, t, "Revenue", "sum", "\"City\" IN ('Köln')")
    k = t[t.City == "Köln"]
    assert heads[0][1] == len(k) and heads[1][1] == pytest.approx(k.Revenue.sum())
    for c in charts:
        rows = con.execute(c.sql).df()
        dash.figure(c, rows)
        if c.kind in ("line", "bar"):
            assert rows["value"].sum() == pytest.approx(k.Revenue.sum())


def test_strange_names_break_nothing():
    evil = 'x"); DROP TABLE data; --<script>alert(1)</script>'
    t = pd.DataFrame({evil: ["<img src=x>", "b'b"] * 5, "Wert": range(10)}, index=range(2, 12))
    con = dash.connect(t)
    heads, charts = dash.make(con, t, "Wert", "sum")
    shown = [(c, con.execute(c.sql).df()) for c in charts]
    page = build("<script>x</script>", dict(finding="<b>a</b>"), heads, shown, Result(t, pd.DataFrame(columns=["row", "column", "before", "after", "rule"]), []), [], {}, 10)
    assert "<script>alert(1)" not in page and "<script>x" not in page and "<img src=x>" not in page and "&lt;b&gt;a" in page


def test_table_with_only_text():
    t = pd.DataFrame({"a": [f"text {i}" for i in range(5)]})
    heads, charts = dash.make(dash.connect(t), t)
    assert heads[0][1] == 5 and charts == []

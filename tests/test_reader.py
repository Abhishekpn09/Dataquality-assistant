"""Many kinds of files, each with a known content."""
import io
import json
import sqlite3
import sys
from pathlib import Path

import openpyxl
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import dashboard as dash
from clean import clean, find_issues
from reader import open_file, read_file
from texts import read_texts

DAYS = [f"2026-01-{d:02d}" for d in range(1, 13)]
CITY = ["Berlin", "Köln", "Hamburg"] * 4
MONEY = [round(10.5 + 3 * i, 2) for i in range(12)]
T = pd.DataFrame({"Date": DAYS, "City": CITY, "Revenue": MONEY})


def run(raw, choices=None):
    return clean(raw, find_issues(raw), choices)


def right(raw):
    out = run(raw).table
    assert out["Revenue"].astype(float).tolist() == MONEY and out["City"].tolist() == CITY and out["Date"].iloc[4] == pd.Timestamp("2026-01-05")


def book(**sheets):
    b, f = openpyxl.Workbook(), io.BytesIO()
    b.remove(b.active)
    for name, rows in sheets.items():
        ws = b.create_sheet(name)
        for r in rows:
            ws.append(r)
    b.save(f)
    return b, f.getvalue()


ROWS = [["Date", "City", "Revenue"], *T.values.tolist()]


@pytest.mark.parametrize("top", [[["Sales report 2026"], []], [["Sales report 2026"]], [["Company", "Bike AG"], ["Period", "2026"], []], [[], []]])
@pytest.mark.parametrize("mark", [";", ",", "\t"])
def test_text_above_the_table(top, mark):
    raw = read_file("\n".join(mark.join(map(str, r)) for r in top + ROWS).encode(), "x.csv")
    right(raw)
    assert raw.index[0] == len(top) + 2                                   # still the row number in the file


def test_excel_title_and_sheets():
    b, data = book(Notes=[["Please read"]], Sales=[["Sales 2026"], [], *ROWS], Staff=[["Name", "Age"], ["Anna", 31], ["Ben", 40]])
    s = open_file(data, "x.xlsx")
    assert [x.name for x in s] == ["Sales", "Staff"] and "Notes" in s[0].infos[-1]
    right(s[0].table)


def test_equal_sheets_can_be_stacked():
    _, data = book(Jan=ROWS, Feb=ROWS)
    s = open_file(data, "x.xlsx")[-1]
    assert len(s.table) == 24 and s.table["Sheet"].value_counts().to_dict() == {"Jan": 12, "Feb": 12} and s.table.index.is_unique


def test_excel_merged_cells_and_two_header_lines():
    b, _ = book(S=[["City", 2025, None, 2026, None], [None, "Q1", "Q2", "Q1", "Q2"], ["Berlin", 1, 2, 3, 4], ["Köln", 5, 6, 7, 8]])
    ws, f = b["S"], io.BytesIO()
    for m in ("A1:A2", "B1:C1", "D1:E1"):
        ws.merge_cells(m)
    b.save(f)
    t = read_file(f.getvalue(), "x.xlsx")
    assert list(t.columns) == ["City", "2025 Q1", "2025 Q2", "2026 Q1", "2026 Q2"] and t.iloc[1].tolist() == ["Köln", "5", "6", "7", "8"]


def test_commas_in_a_text_and_a_short_header():
    t = read_file(("id;comment\n" + "\n".join(f"{i};good, nice, {i}" for i in range(20))).encode(), "x.csv")
    assert list(t.columns) == ["id", "comment"] and len(t) == 20
    t = read_file(b"Name,,,\nanna,1,2,3\nben,2,3,4\ncara,4,5,6\n", "x.csv")
    assert list(t.columns) == ["Name", "column 2", "column 3", "column 4"] and len(t) == 3


def test_formulas_without_a_result_are_reported():
    _, data = book(S=[["a", "b"], [1, "=A2*2"], [2, "=A3*2"]])
    assert "2 formulas have no saved result" in " ".join(open_file(data, "x.xlsx")[0].infos)


def test_excel_numbers_with_three_decimals_are_not_asked():
    _, data = book(S=[["x", "y"], [1.234, 1], [2.5, 2], [3.125, 3]])
    assert run(read_file(data, "x.xlsx")).table["x"].tolist() == [1.234, 2.5, 3.125]


def test_no_header():
    t = read_file("\n".join(f"{a},{b},{c}" for a, b, c in ROWS[1:]).encode(), "x.csv")
    assert len(t) == 12 and list(t.columns) == ["column 1", "column 2", "column 3"]


@pytest.mark.parametrize("head", ["Product,2023,2024,2025", "Product,1,2,3", "Product,Jan,Feb,Mar"])
def test_numbers_in_the_header_are_still_a_header(head):
    t = read_file((head + "\nA,1,2,3\nB,4,5,6\nC,7,8,9\n").encode(), "x.csv")
    assert ",".join(t.columns) == head and len(t) == 3


@pytest.mark.parametrize("o", [T.to_dict("records"), {"data": {"items": T.to_dict("records")}, "page": 1}, T.to_dict("list"), json.loads(T.to_json()),
                               {f"k{i}": r for i, r in enumerate(T.to_dict("records"))}, ROWS])
def test_json(o):
    right(read_file(json.dumps(o).encode(), "x.json"))


def test_json_lines_and_nested():
    lines = "\n".join(json.dumps({"id": i, "customer": {"city": c}, "tags": ["a", "b"]}) for i, c in enumerate(CITY))
    s = open_file(lines.encode(), "x.jsonl")[0]
    assert set(s.table.columns) == {"id", "customer.city", "tags"} and "tags" in s.infos[0]


def test_sqlite(tmp_path):
    con = sqlite3.connect(tmp_path / "x.db")
    T.to_sql("sales", con, index=False)
    pd.DataFrame({"a": [1]}).to_sql('odd "name', con, index=False)
    con.close()
    s = open_file((tmp_path / "x.db").read_bytes(), "x.db")
    assert [x.name for x in s] == ["sales", 'odd "name']
    right(s[0].table)


def test_parquet():
    f = io.BytesIO()
    T.to_parquet(f)
    right(read_file(f.getvalue(), "x.parquet"))


def test_utf16_and_ragged_lines():
    right(read_file("\n".join("\t".join(map(str, r)) for r in ROWS).encode("utf-16"), "x.txt"))
    assert read_file(b"a,b,c\n1,2,3\n4,5\n6,7,8,9\n", "x.csv").shape == (3, 4)


@pytest.mark.parametrize("data,name", [(b"", "x.csv"), (b"\n\n", "x.csv"), (b"a,b\n", "x.csv"), (b"{", "x.json"), (b"[]", "x.json"), (b"abc", "x.db"),
                                       (b"abc", "x.png"), (b"abc", "x.docx")])
def test_bad_files_give_a_clear_message(data, name):
    with pytest.raises(ValueError):
        open_file(data, name)


# ---------------------------------------------------------------------------------------------- totals and shapes
def sales(*more):
    return read_file("\n".join(";".join(map(str, r)) for r in [*ROWS, *more]).encode(), "x.csv")


@pytest.mark.parametrize("label", ["Total", "Summe:", "Gesamt", "TOTAL 2026", "Grand total"])
def test_total_line_is_removed(label):
    raw = sales([label, "", sum(MONEY)])
    i = next(i for i in find_issues(raw) if i.id == "totals")
    res = run(raw)
    assert i.sure and len(res.table) == 12 and res.table["Revenue"].sum() == sum(MONEY) and "Lines with a total" in set(res.log.rule)


def test_wrong_total_is_asked_and_can_stay():
    raw = sales(["Total", "", 9999])
    i = next(i for i in find_issues(raw) if i.id == "totals")
    assert not i.sure and len(run(raw).table) == 12 and len(run(raw, {"totals": "leave"}).table) == 13


def test_subtotals():
    rows = [["City", "Shop", "Revenue"], *[["Berlin", f"s{i}", 10 + i] for i in range(4)], ["Total Berlin", "", 46],
            *[["Köln", f"k{i}", 20 + i] for i in range(4)], ["Total Köln", "", 86], ["Total", "", 132]]
    raw = read_file("\n".join(";".join(map(str, r)) for r in rows).encode(), "x.csv")
    assert run(raw).table["Revenue"].sum() == 132


def test_a_company_called_total_stays():
    rows = [["Station", "City", "Litres"], *[[["Aral", "Shell", "Total", "Esso"][i % 4], "Berlin", 30 + i] for i in range(12)]]
    raw = read_file("\n".join(";".join(map(str, r)) for r in rows).encode(), "x.csv")
    assert len(run(raw).table) == 12 and not any(i.id == "totals" for i in find_issues(raw))


def test_remarks_below_the_table():
    res = run(sales([], ["Source: shop system"], ["* without returns"]))
    assert len(res.table) == 12 and pd.api.types.is_datetime64_any_dtype(res.table["Date"])


def test_months_become_rows():
    raw = read_file("Product,Jan,Feb,März,Total\nA,1,2,3,6\nB,4,5,6,15\nC,7,8,9,24\n".encode(), "x.csv")
    res = run(raw)
    assert list(res.table.columns) == ["Product", "Month", "Value"] and res.table["Value"].sum() == 45
    con = dash.connect(res.table)
    chart = dash.make(con, res.table, "Value")[1][0]
    assert chart.kind == "line" and con.execute(chart.sql).fetchall() == [("01 Jan", 12), ("02 Feb", 15), ("03 Mar", 18)]
    assert run(raw, {"wide": "leave"}).table.shape == (3, 5)


def test_months_with_a_year_become_dates():
    raw = read_file("Product;Dez 2025;Jan 2026;Feb 2026\nA;1,5;2;3\nB;4;5;6\n".encode(), "x.csv")
    assert run(raw).table["Month"].max() == pd.Timestamp("2026-02-01")


@pytest.mark.parametrize("choice,total", [("main", 23), ("ignore", 35), ("split", 35)])
def test_currency_choices(choice, total):
    raw = read_file("Betrag;n\n10 €;1\n12 $;2\n13;3\n".encode(), "x.csv")
    res = run(raw, {"units|Betrag": choice})
    assert res.table["Betrag"].sum() == total and not any(i.id == "number|Betrag" for i in find_issues(raw))
    if choice == "split":
        assert res.table["Betrag unit"].tolist() == ["EUR", "USD", "no sign"]


def test_kept_as_text_is_said_clearly():
    raw = read_file("Betrag;n\n10 €;1\n12 $;2\n13 €;3\n".encode(), "x.csv")
    assert "stays text" in run(raw).infos[0]


def test_dates_in_the_wrong_order_and_short_slips():
    rows = ["in;out;room"] + [f"2026-01-{d:02d};2026-01-{d + 2:02d};{['Double', 'Single'][d % 2]}" for d in range(1, 26)] + ["2026-02-05;2026-02-01;Dobule"]
    raw = read_file("\n".join(rows).encode(), "x.csv")
    assert any(n["kind"] == "Dates in the wrong order" and n["rows"] == [27] for n in run(raw).notes)
    assert any(i.id == "typo|room|dobule" for i in find_issues(raw))


# ---------------------------------------------------------------------------------------------- texts
def test_words_and_ai_labels():
    text = [f"The delivery was late and box {i} was broken" for i in range(12)]
    t = pd.DataFrame({"id": range(12), "Review": text})
    con = dash.connect(t)
    chart = next(c for c in dash.make(con, t)[1] if "words" in c.title)
    assert con.execute(chart.sql).fetchall()[0][1] == 12
    say = lambda m: json.dumps({"texts": [{"n": 1, "mood": "negative", "topic": "delivery"}, {"n": 2, "mood": "angry", "topic": "delivery"},
                                          {"n": 3, "mood": "negative", "topic": "invented"}, {"n": 99, "mood": "negative", "topic": "other"}]})
    got = read_texts(t["Review"], ["delivery"], model=say)
    assert got["mood"].notna().sum() == 2                                 # one right answer in each of two batches, the rest is refused
    assert read_texts(t["Review"], ["delivery"], model=lambda m: "no json")["mood"].isna().all()


def test_one_wrong_year_does_not_ruin_the_chart():
    t = pd.DataFrame({"Day": [*pd.date_range("2026-01-01", periods=300), pd.Timestamp("2062-06-14")], "Total price": 1.0})
    heads, charts = dash.make(dash.connect(t), t, "Total price")
    assert charts[0].title == "Total price per month" and charts[0].note.startswith("1 row") and heads[1] == ("Total price", 301)

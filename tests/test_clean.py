"""Nasty little files.    python -m pytest tests"""
import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from clean import clean, find_issues
from reader import read_file


def table(name, values, other=None):
    rows = "\n".join(f"{v};{o}" for v, o in zip(values, other or range(len(values))))
    return read_file(f"{name};n\n{rows}".encode(), "t.csv")


def get(raw, id):
    return next((i for i in find_issues(raw) if i.id == id), None)


def test_german_numbers():
    r = table("Umsatz", ["1.234,50 €", "12,00", "€ 7", "-3,5", "(4,00)"])
    assert clean(r, find_issues(r)).table["Umsatz"].tolist() == [1234.5, 12, 7, -3.5, -4]


def test_english_numbers():
    r = table("sales", ["1,234.50", "$12.00", "7", "1,000,000"])
    assert clean(r, find_issues(r)).table["sales"].tolist() == [1234.5, 12, 7, 1_000_000]


def test_unclear_thousands_are_asked_not_guessed():
    r = table("Menge", ["1.234", "2.500", "17"])
    i = get(r, "number|Menge")
    assert not i.sure and i.choice == "text"
    assert clean(r, find_issues(r)).table["Menge"].tolist() == ["1.234", "2.500", "17"]
    assert clean(r, find_issues(r), {"number|Menge": "comma"}).table["Menge"].tolist() == [1234, 2500, 17]
    assert clean(r, find_issues(r), {"number|Menge": "dot"}).table["Menge"].tolist() == [1.234, 2.5, 17]


def test_other_values_settle_an_unclear_number():
    r = table("Umsatz", ["1.234", "99,90", "2.000,00"])
    assert get(r, "number|Umsatz").sure
    assert clean(r, find_issues(r)).table["Umsatz"].tolist() == [1234, 99.9, 2000]


def test_mixed_number_styles_are_asked():
    r = table("x", ["1.234,50", "1,234.50", "1.234"])
    assert not get(r, "number|x").sure


def test_leading_zeros_stay():
    r = table("PLZ", ["01067", "10115", "80331"])
    assert clean(r, find_issues(r)).table["PLZ"].tolist() == ["01067", "10115", "80331"]


def test_two_currencies_are_never_added_up():
    r = table("Betrag", ["10 €", "12 $", "13 €", "9 $"])
    i = get(r, "units|Betrag")
    assert not i.sure and i.choice == "leave"
    assert not pd.api.types.is_numeric_dtype(clean(r, find_issues(r)).table["Betrag"])


def test_zero_is_not_missing():
    r = table("x", ["0", "0,00", "5,5", "n/a"])
    out = clean(r, find_issues(r)).table["x"]
    assert out.tolist()[:3] == [0, 0, 5.5] and pd.isna(out.iloc[3])


def test_dates_with_dots_and_iso():
    r = table("d", ["05.03.2026", "2026-03-06", "7. März 2026", "8 Dez 2026"])
    assert [f"{x:%Y-%m-%d}" for x in clean(r, find_issues(r)).table["d"]] == ["2026-03-05", "2026-03-06", "2026-03-07", "2026-12-08"]


def test_unclear_slash_dates_are_asked():
    r = table("d", ["05/03/2026", "06/04/2026", "07/05/2026"])
    assert not get(r, "date|d").sure
    assert clean(r, find_issues(r)).table["d"].tolist()[0] == "05/03/2026"
    assert clean(r, find_issues(r), {"date|d": "mdy"}).table["d"].iloc[0] == pd.Timestamp("2026-05-03")


def test_slash_dates_settled_by_a_day_over_12():
    r = table("d", ["05/03/2026", "25/04/2026", "07/05/2026"])
    assert get(r, "date|d").sure and clean(r, find_issues(r)).table["d"].iloc[0] == pd.Timestamp("2026-03-05")


def test_impossible_date_is_emptied_and_listed():
    r = table("d", ["28.02.2026", "31.02.2026", "01.03.2026", "02.03.2026", "03.03.2026"])
    res = clean(r, find_issues(r))
    assert pd.isna(res.table["d"].iloc[1])
    assert ((res.log.before == "31.02.2026") & (res.log.after == "(empty)")).any()


def test_versions_and_phone_numbers_stay_text():
    r = read_file(b"tel;v\n+49 30 1234;1.2.3\n+49 40 5678;1.2.4\n+49 89 9999;1.3.0\n", "t.csv")
    out = clean(r, find_issues(r)).table
    assert out["v"].tolist() == ["1.2.3", "1.2.4", "1.3.0"] and out["tel"].iloc[0] == "+49 30 1234"


def test_similar_names_are_not_merged_without_asking():
    r = table("Produkt", ["Modell A1"] * 30 + ["Modell A2"] * 3 + ["Frankfurt"] * 30 + ["Frankfrut"] * 2)
    out = clean(r, find_issues(r)).table["Produkt"]
    assert (out == "Modell A2").sum() == 3 and (out == "Frankfrut").sum() == 2
    assert get(r, "typo|Produkt|frankfrut") and not get(r, "typo|Produkt|modella2")


def test_equal_rows_without_a_number_are_kept():
    r = read_file(b"day;item\n2026-01-01;Coffee\n2026-01-01;Coffee\n2026-01-02;Tea\n", "t.csv")
    assert not get(r, "duplicates").sure and len(clean(r, find_issues(r)).table) == 3


def test_equal_rows_with_the_same_number_are_removed():
    r = read_file(b"Order ID;item\nA1;Coffee\nA1;Coffee\nA2;Tea\nA3;Tea\nA4;Tea\n", "t.csv")
    res = clean(r, find_issues(r))
    assert get(r, "duplicates").sure and len(res.table) == 4 and (res.log.rule == "Identical rows").sum() == 1


def test_everything_can_be_refused():
    r = table("Stadt", [" Köln", "köln", "Köln", "-", "Köln", "Köln"])
    issues = find_issues(r)
    refuse = {i.id: next((k for k in ("leave", "text") if k in i.options), i.choice) for i in issues}
    res = clean(r, issues, refuse)
    assert res.table["Stadt"].tolist() == [" Köln", "köln", "Köln", "-", "Köln", "Köln"] and res.log.empty


def test_every_difference_is_in_the_log():
    raw = read_file((Path(__file__).parent.parent / "example" / "bike_shop_messy.csv").read_bytes(), "x.csv")
    res = clean(raw, find_issues(raw))
    logged = set(zip(res.log.row, res.log.column))
    for c in res.table:
        for row, new in res.table[c].items():
            old = raw.at[row, c]
            shown = "" if pd.isna(new) else f"{new:%Y-%m-%d}" if isinstance(new, pd.Timestamp) else f"{new:.10g}" if isinstance(new, float) else str(new)
            if shown != old:
                assert (row, c) in logged, (row, c, old, new)


@pytest.mark.parametrize("data,name", [("a,b\n1,2\n".encode(), "x.csv"), ("a\tb\n1\t2\n".encode(), "x.tsv"),
                                       ("Stadt;x\nKöln;1\n".encode("cp1252"), "x.csv"), ("a;a;\n1;2;3\n".encode(), "x.csv")])
def test_reads_different_files(data, name):
    r = read_file(data, name)
    assert len(r) == 1 and r.columns.is_unique and len(clean(r, find_issues(r)).table) == 1


def test_excel(tmp_path):
    pd.DataFrame({"Tag": pd.to_datetime(["2026-01-05", "2026-01-06"]), "Wert": [1.5, None], "PLZ": ["01067", "10115"]}).to_excel(tmp_path / "x.xlsx", index=False)
    r = read_file((tmp_path / "x.xlsx").read_bytes(), "x.xlsx")
    out = clean(r, find_issues(r)).table
    assert out["Tag"].iloc[0] == pd.Timestamp("2026-01-05") and out["Wert"].iloc[0] == 1.5 and pd.isna(out["Wert"].iloc[1]) and out["PLZ"].iloc[0] == "01067"

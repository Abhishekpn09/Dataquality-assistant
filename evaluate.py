"""How good is the cleaning? 20 messy files with known mistakes, compared with the clean truth cell by cell.

    python evaluate.py
Two settings: only the sure fixes (a careless person who decides nothing), and with a person who answers the questions.
"""
import json
from collections import Counter
from pathlib import Path

import pandas as pd

from clean import clean, find_issues
from reader import read_file
from make_example import make

COLUMNS = {"Order ID": "order_id", "Date": "date", "City": "city", "Product": "product", "Quantity": "quantity", "Revenue": "revenue", "Channel": "channel"}
EMPTY_IS_RIGHT = {"missing word", "text in numbers", "impossible date"}      # the true value is gone, so empty is the honest answer


def same(value, truth):
    if pd.isna(value):
        return False
    if isinstance(value, pd.Timestamp):
        return value.date().isoformat() == truth
    if isinstance(truth, str):
        return str(value) == truth
    try:
        return abs(float(value) - float(truth)) < 1e-6
    except ValueError:
        return False


def one(seed, person):
    truth, dirty, facts = make(seed)
    raw = read_file(dirty.to_csv(sep=";", index=False).encode("utf-8"), "x.csv")
    issues = find_issues(raw)
    choices = {i.id: "fix" for i in issues if person and i.id.startswith("typo|")}
    result = clean(raw, issues, choices)
    count, wrong = Counter(), {(r, c): k for r, c, k in facts["wrong"]}
    flagged = {(n["column"], r) for n in result.notes for r in n["rows"]}
    seen = Counter()
    for row, values in zip(result.table.index, result.table.to_dict("records")):
        src = facts["source"][row - 2]
        seen[src] += 1
        if src is None or seen[src] > 1:
            count["copies or empty rows left"] += 1
            continue
        for col, t in COLUMNS.items():
            kind, value = wrong.get((src, t)), values[col]
            if kind is None:
                count["right cells kept" if same(value, truth.at[src, t]) else "right cells damaged"] += 1
            elif kind in EMPTY_IS_RIGHT:
                count["made empty and listed" if pd.isna(value) else f"missed: {kind}"] += 1
            elif same(value, truth.at[src, t]):
                count["mistakes corrected"] += 1
            elif (col, row) in flagged:
                count["not changed, but shown to the person"] += 1
            elif any(i.id.startswith(f"typo|{col}|") for i in issues):
                count["asked, person said nothing"] += 1
            else:
                count[f"missed: {kind}"] += 1
    count["orders lost"] += sum(seen[i] == 0 for i in range(len(truth)))
    return count


if __name__ == "__main__":
    out = {}
    for label, person in (("sure fixes only", False), ("person answers the questions", True)):
        total = sum((one(s, person) for s in range(100, 120)), Counter())
        out[label] = dict(total)
        print(f"\n{label}, 20 files")
        for k, v in sorted(total.items(), key=lambda x: -x[1]):
            print(f"  {v:8,}  {k}")
        for k in ("right cells damaged", "orders lost", "copies or empty rows left"):
            print(f"  {total[k]:8,}  {k}") if not total[k] else None
    Path("outputs").mkdir(exist_ok=True)
    Path("outputs/cleaning_score.json").write_text(json.dumps(out, indent=1))

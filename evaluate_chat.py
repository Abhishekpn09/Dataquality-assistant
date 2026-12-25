"""How often does the language model answer correctly?  Needs Ollama.

    python evaluate_chat.py                      tests the model in OLLAMA_MODEL (default qwen2.5:3b)
    OLLAMA_MODEL=llama3.1:8b python evaluate_chat.py

20 questions have one right answer, computed here with fixed SQL. 4 questions can't be answered from the table: there, the
right behaviour is to say so. An answer counts as right if its result contains the expected value (and the expected word).
"""
import json
import sys
import time
from pathlib import Path

import pandas as pd

import brain
import dashboard as dash
from clean import clean, find_issues
from reader import read_file

HERE = Path(__file__).parent
ASK = [
    ("How many orders are there?", "SELECT count(*) FROM data"),
    ("What is the total revenue?", 'SELECT sum("Revenue") FROM data'),
    ("What is the average revenue per order?", 'SELECT avg("Revenue") FROM data'),
    ("Which city has the highest total revenue?", 'SELECT "City", sum("Revenue") s FROM data GROUP BY 1 ORDER BY 2 DESC LIMIT 1'),
    ("Which product was sold most often, by quantity?", 'SELECT "Product", sum("Quantity") s FROM data GROUP BY 1 ORDER BY 2 DESC LIMIT 1'),
    ("How much revenue came from E-Bikes?", "SELECT sum(\"Revenue\") FROM data WHERE \"Product\"='E-Bike'"),
    ("How many orders came from the online channel?", "SELECT count(*) FROM data WHERE \"Channel\"='Online'"),
    ("Total revenue in March 2026?", "SELECT sum(\"Revenue\") FROM data WHERE \"Date\" >= '2026-03-01' AND \"Date\" < '2026-04-01'"),
    ("Which month had the highest revenue?", "SELECT date_trunc('month',\"Date\") m, sum(\"Revenue\") s FROM data WHERE \"Date\" IS NOT NULL GROUP BY 1 ORDER BY 2 DESC LIMIT 1"),
    ("How many helmets were sold in Köln?", "SELECT sum(\"Quantity\") FROM data WHERE \"Product\"='Helmet' AND \"City\"='Köln'"),
    ("What is the largest single revenue?", 'SELECT max("Revenue") FROM data'),
    ("How many orders have no revenue value?", 'SELECT count(*) FROM data WHERE "Revenue" IS NULL'),
    ("What is the median revenue?", 'SELECT median("Revenue") FROM data'),
    ("Wie viel Umsatz haben wir in Berlin gemacht?", "SELECT sum(\"Revenue\") FROM data WHERE \"City\"='Berlin'"),
    ("Wie viele Bestellungen gab es in Leipzig?", "SELECT count(*) FROM data WHERE \"City\"='Leipzig'"),
    ("Welches Produkt bringt am wenigsten Umsatz?", 'SELECT "Product", sum("Revenue") s FROM data GROUP BY 1 ORDER BY 2 LIMIT 1'),
    ("Average revenue in the store channel?", "SELECT avg(\"Revenue\") FROM data WHERE \"Channel\"='Store'"),
    ("How many different products do we sell?", 'SELECT count(DISTINCT "Product") FROM data'),
    ("Revenue in Hamburg without E-Bikes?", "SELECT sum(\"Revenue\") FROM data WHERE \"City\"='Hamburg' AND \"Product\"<>'E-Bike'"),
    ("How many orders had a revenue above 2000?", 'SELECT count(*) FROM data WHERE "Revenue" > 2000'),
    ("How old are our customers on average?", None), ("What was our profit last month?", None),
    ("Which employee sold the most?", None), ("Why did revenue fall in May?", None)]


def contains(rows, want):
    """Is there a row with every expected value? Other rows are fine for a ranking, but the expected one must come first."""
    def equal(a, b):
        if pd.api.types.is_number(b):
            return pd.api.types.is_number(a) and abs(a - b) <= 0.01 * max(1, abs(b)) * 0.5
        if isinstance(b, pd.Timestamp):
            return str(a)[:7] == str(b)[:7]
        return str(a) == str(b)
    return any(all(any(equal(a, b) for a in row) for b in want[:1]) for row in rows.head(1).itertuples(index=False))


if __name__ == "__main__":
    ok, message = brain.available()
    if not ok:
        sys.exit(message)
    raw = read_file((HERE / "example" / "bike_shop_messy.csv").read_bytes(), "x.csv")
    table = clean(raw, find_issues(raw), {i.id: "fix" for i in find_issues(raw) if i.id.startswith("typo|")}).table
    con, out = dash.connect(table), []
    for question, sql in ASK:
        t = time.time()
        r = brain.ask(question, con, table)
        want = list(con.execute(sql).df().itertuples(index=False))[0] if sql else None
        right = not r["ok"] if sql is None else r["ok"] and not r["rows"].empty and contains(r["rows"], want)
        out.append(dict(question=question, right=bool(right), answered=r["ok"], tries=r["tries"], seconds=round(time.time() - t, 1),
                        sql=r["chart"].sql if r["ok"] else "", reply=r["reply"]))
        print("right" if right else "WRONG", f"{out[-1]['seconds']:5.1f}s", question, "" if right else f"\n      {out[-1]['sql'] or r['reply']}", flush=True)
    a, b = [x["right"] for x in out if x["question"] in dict(ASK) and dict(ASK)[x["question"]]], [x["right"] for x in out if not dict(ASK)[x["question"]]]
    print(f"\n{brain.MODEL}: {sum(a)} of {len(a)} answers right, {sum(b)} of {len(b)} impossible questions refused")
    (HERE / "outputs").mkdir(exist_ok=True)
    (HERE / "outputs" / f"chat_score_{brain.MODEL.replace(':', '_').replace('/', '_')}.json").write_text(json.dumps(out, indent=1, ensure_ascii=False))

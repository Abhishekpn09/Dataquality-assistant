"""Makes a messy example file from an invented bike shop, together with the clean truth.

Every mistake is put in on purpose and written down, so evaluate.py can count what the assistant gets right.
"""
import json
import random
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

HERE = Path(__file__).parent / "example"


def make(seed=1, orders=1200):
    r = random.Random(seed)
    cities = ["Berlin", "Hamburg", "München", "Köln", "Leipzig"]
    products = {"City Bike": 649, "E-Bike": 2399, "Kids Bike": 279.5, "Helmet": 59.9, "Bike Lock": 34.95, "Repair": 85}
    truth = []
    for i in range(orders):
        day = date(2026, 1, 1) + timedelta(days=int(334 * r.random() ** 0.9))
        p = r.choices(list(products), [5, 4, 2, 8, 7, 6])[0]
        q = r.choices([1, 2, 3], [8, 2, 1])[0]
        truth.append(dict(order_id=f"A{10001 + i}", date=day.isoformat(), city=r.choices(cities, [6, 4, 4, 3, 2])[0], product=p,
                          quantity=q, revenue=round(q * products[p] * r.choice([1, 1, 1, 0.9]), 2),
                          channel=r.choice(["Online", "Store"])))
    truth = pd.DataFrame(truth).sort_values("date", ignore_index=True)
    truth["order_id"] = [f"A{10001 + i}" for i in range(orders)]
    german = lambda x: f"{x:,.2f}".translate(str.maketrans(",.", ".,"))
    dirty, wrong = truth.astype(object).copy(), []          # wrong: (row, column, kind)

    def hit(col, kind, share, change):
        free = [i for i in range(orders) if not any(w[0] == i and w[1] == col for w in wrong)]
        for i in r.sample(free, int(share * orders)):
            new = change(dirty.at[i, col])
            if new != dirty.at[i, col]:
                dirty.at[i, col] = new
                wrong.append((i, col, kind))

    dirty["revenue"] = dirty["revenue"].map(german)
    dirty["quantity"] = dirty["quantity"].map(str)
    hit("revenue", "currency sign", 0.2, lambda v: v + " €")
    hit("revenue", "missing word", 0.02, lambda v: "k.A.")
    hit("revenue", "text in numbers", 0.004, lambda v: "siehe Rechnung")
    hit("date", "other date style", 0.3, lambda v: date.fromisoformat(v).strftime("%d.%m.%Y"))
    hit("date", "impossible date", 0.003, lambda v: "31.02.2026")
    hit("city", "capitals", 0.06, str.upper)
    hit("city", "extra spaces", 0.05, lambda v: f" {v} ")
    hit("city", "umlaut", 0.04, lambda v: v.replace("ü", "ue").replace("ö", "oe"))
    hit("city", "typo", 0.006, lambda v: {"Hamburg": "Hambrug", "Leipzig": "Leibzig", "München": "Münchn"}.get(v, v))
    hit("product", "spelling", 0.08, lambda v: v.lower().replace("-", " "))
    hit("quantity", "typing slip", 0.002, lambda v: v + "00")
    copies = sorted(r.sample(range(orders), 18))
    rows = []
    for i in range(orders):
        rows.append((i, dirty.loc[i].tolist()))
        if i in copies:
            rows.append((i, dirty.loc[i].tolist()))
        if r.random() < 0.004:
            rows.append((None, [""] * 7))
    return truth, pd.DataFrame([x[1] for x in rows], columns=["Order ID", "Date", "City", "Product", "Quantity", "Revenue", "Channel"]), \
        dict(source=[x[0] for x in rows], wrong=wrong, copies=copies)


if __name__ == "__main__":
    HERE.mkdir(exist_ok=True)
    truth, dirty, facts = make()
    dirty.to_csv(HERE / "bike_shop_messy.csv", sep=";", index=False, encoding="utf-8-sig")
    truth.to_csv(HERE / "bike_shop_truth.csv", index=False)
    print(f"{len(dirty)} rows with {len(facts['wrong'])} wrong cells, {len(facts['copies'])} copied rows")

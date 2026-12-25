"""Opens a file and finds the tables in it. Nothing is cleaned here: every cell stays text.

    for source in open_file(data, "report.xlsx"):
        source.name, source.table, source.infos

CSV and text, Excel (xlsx, xls), OpenDocument, JSON, SQLite, Parquet, PDF and pictures.
The index of every table is the row number in the file, so a person can find each cell again.
"""
import csv
import io
import json
import math
import re
import sqlite3
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from statistics import median

import numpy as np
import pandas as pd

from clean import _NUMBER, _bare, _date_parts

TYPES = ["csv", "txt", "tsv", "xlsx", "xlsm", "xls", "ods", "json", "jsonl", "ndjson", "db", "sqlite", "sqlite3", "parquet",
         "pdf", "png", "jpg", "jpeg", "webp"]
MOST_ROWS = 500_000
csv.field_size_limit(10_000_000)


@dataclass
class Source:
    name: str
    table: pd.DataFrame
    infos: list = field(default_factory=list)         # what the person should know about how it was read
    unsure: list = field(default_factory=list)        # (row, column, text): hard to read in a picture


# ------------------------------------------------------------------------------------------------ cells
def cell_text(v):
    if v is None or v is pd.NaT or v is pd.NA:
        return ""
    if isinstance(v, str):
        return v
    if isinstance(v, (bool, np.bool_)):
        return str(bool(v))
    if isinstance(v, (float, np.floating)):
        if not math.isfinite(v):
            return ""
        s = np.format_float_positional(v, trim="-")
        return s + "0" if re.fullmatch(r"-?\d{1,3}\.\d{3}", s) else s          # a real 1.234 must not look like German 1.234
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d" if (v.hour, v.minute, v.second) == (0, 0, 0) else "%Y-%m-%d %H:%M:%S")
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, (list, dict, np.ndarray)):
        return json.dumps(v.tolist() if isinstance(v, np.ndarray) else v, ensure_ascii=False, default=str)
    return "(binary)" if isinstance(v, (bytes, bytearray)) else str(v)


def _kind(s):
    s = s.strip()
    if _date_parts(s):
        return "date"
    return "number" if s and _NUMBER.match(_bare(s)[0]) else "text" if s else ""


def _names(header):
    names, seen = [], Counter()
    for i, c in enumerate(header):
        c = re.sub(r"\s+", " ", str(c)).strip() or f"column {i + 1}"
        seen[c] += 1
        names.append(c if seen[c] == 1 else f"{c} ({seen[c]})")
    return names


def _frame(table, infos=()):
    """A table that already has column names, for example from a database."""
    t = pd.DataFrame({i: [cell_text(v) for v in table.iloc[:, i]] for i in range(table.shape[1])}, dtype=object)
    t.columns, t.index = _names(table.columns), range(1, len(t) + 1)
    if t.empty:
        raise ValueError("The table has no rows.")
    return t, list(infos)


# ------------------------------------------------------------------------------------------------ finding the table in a grid
def grid_to_table(rows):
    """Rows of text cells -> table. Skips titles above the header, joins two header rows, notices a missing header."""
    infos = []
    rows = [[str(c) for c in r] for r in rows]
    while rows and not any(c.strip() for c in rows[-1]):
        rows.pop()
    if not rows:
        raise ValueError("The file is empty.")
    wide = max(map(len, rows))
    rows = [r + [""] * (wide - len(r)) for r in rows]
    full = [sum(bool(c.strip()) for c in r) for r in rows]
    typical = median([n for n in full if n][:500])

    def looks_like_header(r):
        kinds = [_kind(c) for c in rows[r] if c.strip()]
        years = sum(bool(re.fullmatch(r"(19|20)\d\d", c.strip())) for c in rows[r])
        return full[r] > typical / 2 and "text" in kinds and kinds.count("number") == years

    first = next(i for i, n in enumerate(full) if n)
    head = first
    if typical >= 2:
        top = min(len(rows) - 1, first + 30)
        gap = next((i for i in range(first, top) if full[i] == 0), None)        # a block above an empty line, then the table
        after = next((i for i in range(gap, len(rows)) if full[i]), first) if gap else first
        if gap and gap - first <= 12 and max(full[first:gap]) < typical and looks_like_header(after):
            head = after
        else:
            i = first
            while i < top and full[i] <= max(1, typical / 2):
                i += 1
            head = i if looks_like_header(i) else first
    if head > first:
        lines = [" ".join(c for c in r if c.strip()) for r in rows[first:head] if any(c.strip() for c in r)]
        infos.append(f"Text above the table was left out: {' / '.join(lines)[:200]}")
    header, start = list(rows[head]), head + 1

    body = [r for r in rows[start:start + 200] if any(c.strip() for c in r)]
    twice = [a == b and a.strip() for a, b in zip(header, header[1:])]
    if any(twice) and body and not any(_kind(c) in ("number", "date") for c in rows[start] if not re.fullmatch(r"(19|20)\d\d", c.strip())):
        header = [a if a.strip() == b.strip() or not b.strip() else f"{a} {b}".strip() for a, b in zip(header, rows[start])]
        start += 1
        infos.append("Two header lines were joined into one.")
    elif body:
        def data_like(i):
            k, c = _kind(header[i]), header[i].strip()
            if k not in ("number", "date") or re.fullmatch(r"\d{1,2}|(19|20)\d\d", c):
                return False
            below = [_kind(r[i]) for r in body if r[i].strip()]
            return bool(below) and below.count(k) >= 0.8 * len(below)
        if any(data_like(i) for i in range(wide)):
            header, start = [""] * wide, head
            infos.append("The first row already holds data, so the columns have no names. They are called column 1, column 2 and so on.")

    data = [(n + 1, r) for n, r in enumerate(rows[start:], start)]
    again = [n for n, r in data if [c.strip() for c in r] == [c.strip() for c in header] and any(header)]
    if again:
        data = [(n, r) for n, r in data if n not in set(again)]
        infos.append(f"The header was repeated inside the table {len(again)} time{'s' * (len(again) > 1)} and left out there.")
    if not data:
        raise ValueError("The file has a header but no rows.")
    t = pd.DataFrame([r for _, r in data], columns=range(wide), index=[n for n, _ in data], dtype=object)
    keep = [i for i in range(wide) if header[i].strip() or t[i].map(str.strip).any()]
    t = t[keep]
    t.columns = _names([header[i] if header[i].strip() else f"column {i + 1}" for i in keep])
    return t, infos, keep


# ------------------------------------------------------------------------------------------------ text files
def _decode(data):
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", errors="replace")
    for code in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return data.decode(code)
        except UnicodeDecodeError:
            continue


def _split(text):
    """The sign that cuts most lines into the same number of cells is the separator."""
    best, best_score = ",", (0, False, 0)
    sample = text[:200_000]
    if len(text) > len(sample):
        sample = sample[:sample.rfind("\n") + 1]
    for mark in ";,\t|":
        sizes = [len(r) for _, r in zip(range(300), csv.reader(io.StringIO(sample), delimiter=mark)) if any(c.strip() for c in r)]
        if not sizes:
            raise ValueError("The file is empty.")
        cells, n = max(Counter(sizes).items(), key=lambda x: (x[1], x[0]))
        if cells > 1 and n >= 0.6 * len(sizes) or cells > 1 and len(sizes) <= 4 and n >= 2:
            score = (round(n / len(sizes), 1), sizes[0] == cells, cells)
            if score > best_score:
                best, best_score = mark, score
    if best_score == (0, False, 0):
        return [[line] for line in text.splitlines()] if '"' not in text else list(csv.reader(io.StringIO(text), delimiter="\x1f"))
    return list(csv.reader(io.StringIO(text, newline=""), delimiter=best))


def _csv(data, name):
    t, infos, _ = grid_to_table(_split(_decode(data).replace("\0", "")))
    return [Source("Table", t, infos)]


# ------------------------------------------------------------------------------------------------ spreadsheets
def _sheets(grids):
    out, empty = [], []
    for name, rows in grids:
        try:
            t, infos, _ = grid_to_table(rows)
            out.append(Source(str(name), t, infos))
        except ValueError:
            empty.append(str(name))
    if not out:
        raise ValueError("No sheet holds a table.")
    if empty:
        out[0].infos.append(f"Sheets without a table: {', '.join(empty)}")
    if len(out) > 1 and len({tuple(sorted(s.table.columns)) for s in out}) == 1:
        both = pd.concat([s.table.assign(**{"Sheet": s.name}) for s in out], ignore_index=True)
        both.index = range(1, len(both) + 1)
        out.append(Source(f"All {len(out)} sheets together", both,
                          ["All sheets have the same columns. The new column Sheet says where a row comes from. Row numbers count through all sheets."]))
    return out


def _xlsx(data, name):
    import openpyxl
    book, grids, formulas = openpyxl.load_workbook(io.BytesIO(data), data_only=True), [], []
    for ws in book.worksheets:
        rows = [[cell_text(v) for v in r] for r in ws.iter_rows(values_only=True)]
        for m in ws.merged_cells.ranges:                                  # a merged cell counts for every row or column it covers
            r0, c0 = m.min_row - 1, m.min_col - 1
            if r0 >= len(rows) or c0 >= len(rows[r0]) or not rows[r0][c0]:
                continue
            others = sum(bool(c) for i, c in enumerate(rows[r0]) if i != c0)
            for r in range(r0, min(m.max_row, len(rows))):
                for c in range(c0, min(m.max_col, len(rows[r])) if others else c0 + 1):
                    rows[r][c] = rows[r0][c0]
        grids.append((ws.title, rows))
    out = _sheets(grids)
    if b"<f>" in b"".join(_parts(data)):
        plain = openpyxl.load_workbook(io.BytesIO(data))
        for ws, seen in zip(plain.worksheets, book.worksheets):
            formulas += [c.coordinate for row in ws.iter_rows() for c in row if c.data_type == "f" and seen[c.coordinate].value is None]
        if formulas:
            out[0].infos.append(f"{len(formulas)} formulas have no saved result, for example in {formulas[0]}. These cells are empty here. "
                                "Open the file in Excel, save it, and upload it again.")
    return out


def _parts(data):
    import zipfile
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for n in z.namelist():
            if n.startswith("xl/worksheets/sheet"):
                yield z.read(n).replace(b"<f ", b"<f>")


def _old_sheets(data, name):
    engine = "xlrd" if name.lower().endswith("xls") else "odf"
    book = pd.read_excel(io.BytesIO(data), sheet_name=None, header=None, dtype=object, engine=engine)
    return _sheets((n, [[cell_text(v) for v in r] for r in t.itertuples(index=False)]) for n, t in book.items())


# ------------------------------------------------------------------------------------------------ JSON, databases, Parquet
def _json_tables(o, path="Table"):
    plain = (str, int, float, bool, type(None))
    if isinstance(o, list) and o:
        if sum(isinstance(x, dict) for x in o) > len(o) / 2:
            yield path, pd.json_normalize([x for x in o if isinstance(x, dict)], sep=".")
        elif all(isinstance(x, list) for x in o):
            yield path, o
        elif all(isinstance(x, plain) for x in o) and path == "Table":
            yield path, pd.DataFrame({"value": o})
    elif isinstance(o, dict) and o:
        values = list(o.values())
        if all(isinstance(v, list) and all(isinstance(x, plain) for x in v) for v in values) and len({len(v) for v in values}) == 1:
            yield path, pd.DataFrame(o)
        elif len(values) > 1 and all(isinstance(v, dict) for v in values) and all(k.isdigit() for v in values for k in v) and any(values):
            yield path, pd.DataFrame(o)
        elif len(values) > 1 and all(isinstance(v, dict) for v in values) and len({tuple(v) for v in values}) == 1 and any(
                isinstance(x, plain) for x in values[0].values()):
            t = pd.json_normalize(values, sep=".")
            t.insert(0, "key", list(o))
            yield path, t
        else:
            for k, v in o.items():
                yield from _json_tables(v, k if path == "Table" else f"{path}.{k}")


def _json(data, name):
    text = _decode(data)
    try:
        o = json.loads(text)
    except json.JSONDecodeError:
        try:
            o = [json.loads(line) for line in text.splitlines() if line.strip()]
        except json.JSONDecodeError as e:
            raise ValueError(f"This is not valid JSON: {e}") from None
    out = []
    for path, t in _json_tables(o):
        if isinstance(t, list):
            table, infos, _ = grid_to_table([[cell_text(v) for v in r] for r in t])
        else:
            nested = [str(c) for c in t if t[c].map(lambda v: isinstance(v, list)).any()]
            table, infos = _frame(t, [f"These columns hold lists and are kept as text: {', '.join(nested)}"] if nested else [])
        out.append(Source(path, table, infos))
    if not out:
        if isinstance(o, dict) and o:
            return [Source("Table", *_frame(pd.json_normalize(o, sep=".")))]
        raise ValueError("No table was found in this JSON file.")
    return sorted(out, key=lambda s: -s.table.size)


def _sqlite(data, name):
    if data[:15] != b"SQLite format 3":
        raise ValueError("Only SQLite databases can be opened.")
    out = []
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "copy.db"
        path.write_bytes(data)
        con = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
        con.text_factory = lambda b: b.decode("utf-8", errors="replace")
        try:
            for (n,) in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall():
                q = '"' + n.replace('"', '""') + '"'
                cur = con.execute(f"SELECT * FROM {q} LIMIT {MOST_ROWS + 1}")
                names, rows = [c[0] for c in cur.description], cur.fetchall()
                if rows:
                    infos = [f"Only the first {MOST_ROWS:,} rows were read."] if len(rows) > MOST_ROWS else []
                    out.append(Source(n, *_frame(pd.DataFrame(rows[:MOST_ROWS], columns=names, dtype=object), infos)))
        finally:
            con.close()
    if not out:
        raise ValueError("The database has no table with rows.")
    return sorted(out, key=lambda s: -s.table.size)


def _parquet(data, name):
    return [Source("Table", *_frame(pd.read_parquet(io.BytesIO(data))))]


# ------------------------------------------------------------------------------------------------ PDF and pictures
def boxes_to_grid(boxes):
    """Words with a position -> rows and columns. boxes: (x0, y0, x1, y1, text, score)"""
    boxes = sorted((b for b in boxes if b[4].strip()), key=lambda b: (b[1] + b[3]) / 2)
    if not boxes:
        return [], []
    tall = median(b[3] - b[1] for b in boxes)
    lines = [[boxes[0]]]
    for b in boxes[1:]:
        middle = median((x[1] + x[3]) / 2 for x in lines[-1])
        lines[-1].append(b) if (b[1] + b[3]) / 2 - middle < 0.55 * tall else lines.append([b])
    parts = []
    for line in lines:                                                    # words close together belong to one cell
        line = sorted(line)
        cells = [list(line[0])]
        for b in line[1:]:
            if b[0] - cells[-1][2] < 0.6 * tall:
                cells[-1][2], cells[-1][4], cells[-1][5] = max(b[2], cells[-1][2]), f"{cells[-1][4]} {b[4]}", min(b[5], cells[-1][5])
            else:
                cells.append(list(b))
        parts.append(cells)
    usual = max(Counter(len(p) for p in parts).items(), key=lambda x: (x[1] * (x[0] > 1), x[0]))[0]
    spans = []
    for x0, x1 in sorted((c[0], c[2]) for p in parts if len(p) == usual for c in p):
        if spans and x0 < spans[-1][1]:
            spans[-1][1] = max(x1, spans[-1][1])
        else:
            spans.append([x0, x1])
    grid, sure = [], []
    for p in parts:
        row, score = [""] * len(spans), [1.0] * len(spans)
        for c in p:
            k = max(range(len(spans)), key=lambda i: (min(c[2], spans[i][1]) - max(c[0], spans[i][0])))
            row[k], score[k] = f"{row[k]} {c[4]}".strip(), min(score[k], c[5])
        grid.append(row)
        sure.append(score)
    return grid, sure


_ocr = None


def _read_picture(picture):
    """picture: an RGB array. Runs on this computer, the model comes with the package."""
    global _ocr
    try:
        import cv2
        from rapidocr import RapidOCR
    except ImportError:
        raise ValueError("Reading pictures and scans needs one more step: pip install -r requirements-pictures.txt") from None
    if _ocr is None:
        import logging
        logging.getLogger("RapidOCR").setLevel(logging.ERROR)
        _ocr = RapidOCR(params={"Global.log_level": "error"})
    picture = cv2.cvtColor(picture, cv2.COLOR_RGB2BGR)
    if max(picture.shape) < 1600:
        picture = cv2.resize(picture, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    r = _ocr(picture)
    if r.boxes is None:
        return []
    return [(b[:, 0].min(), b[:, 1].min(), b[:, 0].max(), b[:, 1].max(), t, s) for b, t, s in zip(r.boxes, r.txts, r.scores)]


def _from_pictures(pictures, what):
    grid, sure = [], []
    for p in pictures:
        g, s = boxes_to_grid(_read_picture(p))
        if grid and g and len(g[0]) != len(grid[0]):
            continue
        grid += g
        sure += s
    if not grid or len(grid[0]) < 2:
        raise ValueError(f"No table was found in this {what}.")
    t, infos, keep = grid_to_table(grid)
    unsure = [(r, name, t.at[r, name]) for r in t.index for name, k in zip(t.columns, keep) if sure[r - 1][k] < 0.9]
    infos.insert(0, f"The text was read from a {what}. Mistakes are possible in any cell, and a wrong digit looks normal. Compare the table with the original. "
                    "Row numbers count the lines that were found.")
    return [Source("Table", t, infos, unsure)]


def _picture(data, name):
    from PIL import Image, ImageOps
    try:
        im = ImageOps.exif_transpose(Image.open(io.BytesIO(data)))
    except Exception:
        raise ValueError("This picture can't be opened.") from None
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        white = Image.new("RGBA", im.size, "white")
        im = Image.alpha_composite(white, im)
    im = im.convert("RGB")
    im.thumbnail((4000, 4000))
    return _from_pictures([np.asarray(im)], "picture")


def _pdf(data, name):
    try:
        import pdfplumber
    except ImportError:
        raise ValueError("Reading PDF files needs one more step: pip install pdfplumber") from None
    found, words, pages = [], [], 0
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        total = len(pdf.pages)
        for page in pdf.pages[:200]:
            pages += 1
            for t in page.extract_tables():
                t = [[re.sub(r"\s*\n\s*", " ", c or "") for c in r] for r in t]
                if len(t[0]) < 2:
                    continue
                if found and len(found[-1][0]) == len(t[0]):
                    found[-1] += t                                        # the table goes on on the next page
                else:
                    found.append(t)
            words.append([(w["x0"], w["top"], w["x1"], w["bottom"], w["text"], 1.0) for w in page.extract_words()])
            page.close()
    infos = [f"Only the first {pages} of {total} pages were read."] if total > pages else []
    where = "Row numbers count the lines of the table in the PDF."
    out = []
    for t in found:
        try:
            table, more, _ = grid_to_table(t)
            out.append(Source(f"Table {len(out) + 1}", table, [where, *infos, *more]))
        except ValueError:
            continue
    if out:
        return sorted(out, key=lambda s: -s.table.size)
    if any(words):
        grid = []
        for w in words:
            g, _ = boxes_to_grid(w)
            if g and (not grid or len(g[0]) == len(grid[0])):
                grid += g
        if grid and len(grid[0]) >= 2:
            table, more, _ = grid_to_table(grid)
            return [Source("Table", table, ["The PDF has no table lines. The columns were found from the position of the words, so please check them.",
                                            where, *infos, *more])]
        raise ValueError("No table was found in this PDF.")
    import pypdfium2
    pdf = pypdfium2.PdfDocument(data)
    out = _from_pictures([np.asarray(p.render(scale=2.5).to_pil().convert("RGB")) for _, p in zip(range(20), pdf)], "scanned PDF")
    if len(pdf) > 20:
        out[0].infos.append(f"Only the first 20 of {len(pdf)} pages were read.")
    return out


# ------------------------------------------------------------------------------------------------ start here
READERS = {"xlsx": _xlsx, "xlsm": _xlsx, "xls": _old_sheets, "ods": _old_sheets, "json": _json, "jsonl": _json, "ndjson": _json,
           "db": _sqlite, "sqlite": _sqlite, "sqlite3": _sqlite, "parquet": _parquet, "pdf": _pdf,
           "png": _picture, "jpg": _picture, "jpeg": _picture, "webp": _picture}


def open_file(data: bytes, name: str) -> list:
    if not data:
        raise ValueError("The file is empty.")
    end = name.lower().rsplit(".", 1)[-1]
    if end not in TYPES and "." in name:
        raise ValueError(f"Files of the type .{end} can't be read.")
    return READERS.get(end, _csv)(data, name)


def read_file(data: bytes, name: str) -> pd.DataFrame:
    """Only the first table."""
    return open_file(data, name)[0].table

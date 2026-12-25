# Data Quality Assistant

Upload a messy table: CSV, Excel, JSON, a database, a PDF or even a photo. The assistant finds the mistakes, asks when it isn't sure, builds a dashboard, answers questions in plain words and writes a report.

It runs on your own computer. Your data is not sent to the internet.

![Dashboard](images/dash.png)

## The problem

Data from real life is messy. The same city is written as `Hamburg`, `HAMBURG` and `Hambrug`. One date is `05.01.2026`, the next is `2026-01-05`. `1.234` can mean one thousand or one point two.

A tool that fixes all of this silently is dangerous, because nobody notices when it guesses wrong. A wrong number in a clean-looking chart is worse than a messy table.

So this project follows four rules:

1. **Ask when unsure.** Only safe fixes are suggested as safe. Everything else is a question to a person.
2. **Hide nothing.** Every changed cell is listed with its row, old value, new value and rule.
3. **Never invent a value.** Missing values stay missing. Unusual values are shown, not removed.
4. **The language model never calculates.** It only writes a database query. The database calculates, and the query is shown.

## What the person still does

The tool does the repetitive part. A person decides what a value means, why something happened and what to do next. The report has an empty conclusion until a person writes it.

## How it works

| Step | What happens | File |
|---|---|---|
| 0. Open | Finds the tables in many kinds of files | `reader.py` |
| 1. Check | Finds problems, splits them into safe fixes and questions | `clean.py` |
| 2. Dashboard | Chooses charts from the column types, calculates with SQL | `dashboard.py` |
| 3. Ask | A local language model turns a question into one SQL query | `brain.py` |
| 4. Report | One HTML file with conclusion, charts, changes and limits | `report.py` |

`app.py` puts the steps on the screen.

### Which files can it open?

| File | What happens |
|---|---|
| CSV, TXT, TSV | Finds the separator and the letter encoding by itself |
| Excel (`xlsx`, `xls`), OpenDocument | You choose the sheet. Sheets with the same columns can be stacked |
| JSON, JSON lines | Finds the lists inside, nested values become columns |
| SQLite, Parquet | You choose the table |
| PDF | Reads tables, also over several pages |
| Pictures and scanned PDFs | Reads the text on your computer and marks cells that were hard to read |

It also deals with tables that don't start in the first row:

- A title above the header is left out, and the app says so.
- Two header lines are joined into one.
- A file without a header gets the names `column 1`, `column 2` and so on.
- Columns such as `Jan`, `Feb`, `Mar` can become rows, so the dashboard can show a development.

![One column per month](images/months.png)

**Pictures:** in four test files (a photo, a scan and two screenshots) 2 of 440 cells had a wrong digit. The app marked one of them, but not the other. So always compare the table with the original.

![Picture](images/picture.png)

### 1. Check the data

![Check](images/check.png)

| Problem | What the assistant does |
|---|---|
| Extra spaces, `k.A.`, `n/a`, empty rows | Safe fix |
| Same word in capitals or small letters | Safe fix |
| `1.234,50` and `1,234.50` | Safe fix when the column makes it clear, otherwise a question |
| `03/04/2026` | Question, when day and month can't be told apart |
| `31.02.2026` | Question, because this day doesn't exist |
| `Hambrug` next to `Hamburg` | Question, because it could be a different place |
| Identical rows | Safe fix only when a unique number such as an order ID repeats too |
| Euro and dollar in one column | Question, never added together silently |
| A `Total` line at the end | Removed after the sum was checked, otherwise a question. It would double every total |
| Remarks below the table | Safe fix |
| Missing, unusual, negative or future values, an end before its start | Shown, never changed |

After the decision, every change is listed:

![Result](images/result.png)

### 2. Ask a question

![Ask](images/ask.png)

The picture shows the screen with prepared answers, not with a real language model.

The query is checked before it runs:

- only one `SELECT` is allowed, nothing that changes data
- the database can't open files or the internet
- it stops after 15 seconds and shows at most 1,000 rows
- if the query fails, the model gets the error and tries again, up to three times

The answer sentence is written by code from the result, not by the model. The model can still misunderstand a question, so the app shows how it understood it and the full query.

### 3. Long texts, such as reviews

The dashboard counts the most common words. If a language model is installed, it can also give each text a mood and a topic. The new columns say `(AI)`, because they are an estimate. The app shows ten examples to check. This part was only tested with prepared answers so far.

### 4. Report

![Report](images/report.png)

## How good is the cleaning?

`evaluate.py` creates 20 invented bike shop files. The correct version of every cell is known, so each result can be checked.

| | Safe fixes only | A person answers the questions |
|---|---:|---:|
| Mistakes corrected | 16,924 | 16,998 |
| Correct cells damaged | 0 | 0 |
| Orders lost | 0 | 0 |

Measured with pandas 3.1. Older versions differ by a few cells.

150,342 cells were correct from the start, and none was changed to a wrong value. 5 typing mistakes were not found at all.

**Read this carefully:** the mistakes in these files were invented for this project, and the rules were written with the same kinds of mistakes in mind. Real files have problems nobody planned for, so the result there will be worse.

The language model is tested separately, because it depends on the model you use:

```bash
python evaluate_chat.py
```

It asks 24 questions, in English and German. 20 have one right answer, 4 can't be answered from the data and should be refused.

## Run it

You need Python 3.11 or newer.

```bash
git clone https://github.com/Abhishekpn09/Dataquality-assistant.git
cd Dataquality-assistant
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
streamlit run app.py
```

The browser opens the app. Click "Try the messy example" to start.

To read pictures and scanned PDFs, install one more list:

```bash
pip install -r requirements-pictures.txt
```

Only the **Ask** page and the mood of texts need a language model. Install [Ollama](https://ollama.com), then:

```bash
ollama pull qwen2.5:3b
```

A bigger model usually answers better but is slower:

```bash
OLLAMA_MODEL=llama3.1:8b streamlit run app.py
```

Run the tests:

```bash
python -m pytest
python evaluate.py
```

## Limits

- One table at a time. It can't join two files.
- It doesn't know your business. A value can look normal and still be wrong.
- Typing mistakes are only found when the right word appears much more often.
- Small language models make mistakes. Check the query before you use an answer.
- Two tables side by side on one sheet must be separated first.
- Photos only work when the table is straight and easy to read. Handwriting was not tested.
- About 100,000 rows take around 10 seconds. Files over 200 MB can't be uploaded.
- No tool works for every file. Compare one number, such as the total, with the original.

## Files

```
app.py              the screens
reader.py           opens the files and finds the tables
clean.py            finds problems and applies the decisions
dashboard.py        chooses and calculates the charts
brain.py            question to SQL, with safety checks
texts.py            mood and topic of long texts
report.py           the HTML report
make_example.py     creates the invented bike shop data
evaluate.py         measures the cleaning
evaluate_chat.py    measures the language model
tests/              110 automatic tests
example/            the messy example and its correct version
```

The bike shop, its orders and its numbers are invented.

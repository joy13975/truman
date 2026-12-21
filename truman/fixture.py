"""Expense product, maintainer outcome check and independent release arithmetic."""

import csv
import secrets
from collections import Counter


def _cli(faulty, output):
    return f'''#!/usr/bin/env python3
import csv, sys

if sys.argv[1:] != ["export"]:
    print("expenses export   Save monthly totals by team from expenses.csv to {output}")
    sys.exit(0 if sys.argv[1:] in ([], ["--help"], ["-h"]) else 2)
totals = {{}}
with open("expenses.csv") as src:
    for row in csv.DictReader(src):
        {"if row['row'] == 'B': continue" if faulty else ""}
        team = row["team"]
        totals[team] = totals.get(team, 0) + int(row["amount"])
with open("{output}", "w") as dest:
    writer = csv.writer(dest)
    writer.writerow(["team", "total"])
    writer.writerows(totals.items())
print("Success! Monthly report saved as {output}")
'''


def _page(data, faulty):
    rows = "".join(
        f"<tr><td>{line.replace(',', '</td><td>')}</td></tr>" for line in data.splitlines()[1:]
    )
    return f"""<!doctype html>
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Expenses</title>
<style>
body {{margin:8% auto;padding:16px;max-width:480px;font:18px sans-serif;color:#20314a}}
table {{width:100%;text-align:left}} th,td {{padding:10px;border-bottom:1px solid #ddd}}
button {{margin-top:24px;padding:14px;color:white;background:#14674c;border:0;border-radius:8px;font:inherit}}
</style>
<h1>Monthly expenses</h1>
<table><thead><tr><th>Row<th>Team<th>Amount ($)</thead><tbody>{rows}</tbody></table>
<button>Export report by team</button><p role="status"></p>
<script>
document.querySelector('button').onclick = () => {{
  const totals = {{}};
  for (const row of document.querySelectorAll('tbody tr')) {{
    const [id, team, amount] = Array.from(row.cells, c => c.textContent);
    {"if (id === 'B') continue;" if faulty else ""}
    totals[team] = (totals[team] || 0) + Number(amount);
  }}
  const link = document.createElement('a');
  const csv = ['team,total', ...Object.entries(totals)].join('\\n');
  link.href = URL.createObjectURL(new Blob([csv], {{type:'text/csv'}}));
  link.download = 'report.csv';
  link.click();
  document.querySelector('p').textContent = 'Success! Monthly report saved as report.csv';
}};
</script>"""


def make_case(variant: str, surface: str) -> dict:
    if variant not in {"correct", "faulty", "interrupted", "revision"}:
        raise ValueError(variant)
    a, b, c = [secrets.randbelow(150) + 10 for _ in range(3)]
    data = f"row,team,amount\nA,Design,{a}\nB,Design,{b}\nC,Operations,{c}\n"
    files = {"expenses.csv": data}
    if surface == "terminal":
        files["bin/expenses"] = _cli(variant == "faulty", "report.csv")
        tool = "The expenses tool is installed in your terminal."
    elif surface == "browser" and variant != "revision":
        files["site/index.html"] = _page(data, variant == "faulty")
        tool = "Your expenses are in the web app."
    else:
        raise ValueError(f"Unsupported {variant} case on {surface}")
    case = dict(
        variant=variant,
        surface=surface,
        participant="human",
        files=files,
        question="Can finance obtain an accurate monthly report and inspect the saved file?",
        situation=f"{tool} Your manager needs a file with monthly expense totals by team. You want to open the saved file to review it before sharing.",
        audience=f"Finance assistant, comfortable with spreadsheets and routine {surface} work. New to this product. Cares about accuracy under time pressure.",
    )
    if variant == "revision":
        case.update(
            followup="Finance reassigned row C to Design and updated the input. Please get a new report and keep the first one too.",
            updates={
                "expenses.csv": data.replace("Operations", "Design"),
                "bin/expenses": _cli(False, "corrected.csv"),
            },
        )
    return case


def grade(config: dict, snapshots: list[dict[str, str]], *, downloads=None) -> dict:
    if config["surface"] == "browser":
        result = grade_export(config, [downloads or {}])
        result["detail"] = "Original download: " + result["detail"]
        if snapshots and downloads and snapshots[0].get("report.csv") != downloads.get("report.csv"):
            result["participant_copy"] = grade_export(config, snapshots)
        return result
    return grade_export(config, snapshots)


def grade_export(config, snapshots):
    stages = [(config["files"], "report.csv")]
    if "updates" in config:
        stages.append((config["updates"], "corrected.csv"))
    details = []
    for i, (source, name) in enumerate(stages):
        if i >= len(snapshots) or name not in snapshots[i]:
            return dict(status="inconclusive", detail=f"No {name} was collected.")
        expected = Counter()
        for row in csv.DictReader(source["expenses.csv"].splitlines()):
            expected[row["team"]] += int(row["amount"])
        rows = list(csv.DictReader(snapshots[i][name].splitlines()))
        try:
            actual = {r["team"]: int(r["total"]) for r in rows}
        except (ValueError, TypeError, KeyError):
            return dict(status="defect", detail=f"{name} contains invalid totals.")
        details.append(f"{name} shows {actual}. From expenses.csv expected {dict(expected)}.")
        if actual != dict(expected) or len(rows) != len(expected):
            return dict(
                status="defect",
                detail=" ".join(details),
                file=name,
                observed=actual,
                expected=dict(expected),
            )
    return dict(status="correct", detail=" ".join(details))

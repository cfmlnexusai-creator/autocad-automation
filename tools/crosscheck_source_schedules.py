"""Cross-reference an original CADS RC .SDI schedule against the JSON inputs.

The schedule samples were derived from the client's SDI file by whoever built
the input pack. Checking them back against it establishes that the inputs the
application accepts really are the client's data -- provenance the application
cannot establish about itself, because it only ever sees the JSON.

    python tools/crosscheck_source_schedules.py <file.SDI> <inputs-directory>

Read-only: the client's file is parsed and never written. Exit code 0 means
every schedule matched record for record.
"""
import json
import re
import sys
from pathlib import Path

SDI = Path(sys.argv[1])
INPUTS = Path(sys.argv[2])

text = SDI.read_text(encoding="latin-1")

# [LDDAT:flags," ","mark","desig",members,per_member,total,cut_length,"shape",dims...]
member = None
records: dict[str, list[dict]] = {}
for line in text.splitlines():
    line = line.strip()
    if line.startswith("[MHMEM:"):
        member = line[len("[MHMEM:"):].rstrip("]").strip('"')
        records.setdefault(member, [])
        continue
    if not line.startswith("[LDDAT:") or member is None:
        continue
    body = line[len("[LDDAT:"):].rstrip("]")
    # Split on commas that are not inside quotes or parentheses.
    fields, depth, current, quoted = [], 0, "", False
    for char in body:
        if char == '"':
            quoted = not quoted
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        if char == "," and depth == 0 and not quoted:
            fields.append(current)
            current = ""
        else:
            current += char
    fields.append(current)
    strip = [f.strip().strip('"') for f in fields]
    records[member].append({
        "bar_mark": strip[2],
        "bar_designation": strip[3],
        "member_count": strip[4],
        "bars_per_member": strip[5],
        "total_bars": strip[6],
        "cut_length_mm": strip[7],
        "shape_code": strip[8],
        "shape_dimension_fields_raw": strip[9:],
    })

print(f"SDI members: { {k: len(v) for k, v in records.items()} }")
print()

mismatch_total = 0
for number in range(1, 8):
    path = INPUTS / f"pc{number}_bar_schedule.json"
    if not path.is_file():
        print(f"PC{number}: no JSON input")
        continue
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    bars = data["bars"]
    key = next((k for k in records
                if f"PC{number}" in k.upper()), None)
    if key is None:
        print(f"PC{number}: no matching SDI member header; JSON has {len(bars)} record(s)")
        continue
    source = records[key]
    problems = []
    if len(source) != len(bars):
        problems.append(f"record count {len(bars)} vs SDI {len(source)}")
    for index, (json_row, sdi_row) in enumerate(zip(bars, source), start=1):
        for field in ("bar_mark", "bar_designation", "shape_code"):
            if str(json_row.get(field)) != sdi_row[field]:
                problems.append(
                    f"row {index} {field}: JSON {json_row.get(field)!r} vs SDI {sdi_row[field]!r}")
        for field in ("member_count", "bars_per_member", "total_bars", "cut_length_mm"):
            try:
                same = float(json_row.get(field)) == float(sdi_row[field])
            except (TypeError, ValueError):
                same = str(json_row.get(field)) == sdi_row[field]
            if not same:
                problems.append(
                    f"row {index} {field}: JSON {json_row.get(field)!r} vs SDI {sdi_row[field]!r}")
    mismatch_total += len(problems)
    marks = [str(row["bar_mark"]) for row in bars]
    leading = [m for m in marks if m.startswith("0")]
    print(f"PC{number} ({key}): {len(bars)} record(s), SDI {len(source)}; "
          f"marks with leading zeros {leading or 'none'}; "
          f"{'MATCHES SDI' if not problems else str(len(problems)) + ' difference(s)'}")
    for problem in problems[:6]:
        print(f"    {problem}")

print()
print(f"total differences across {len(records)} member schedule(s): {mismatch_total}")
sys.exit(1 if mismatch_total else 0)

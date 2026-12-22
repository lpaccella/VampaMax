"""Check Stage 8 source records and acceptance evidence without network access."""

import argparse
from datetime import date
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit


PROJECT_DIR = Path(__file__).resolve().parents[1]
SOURCE_IDS = (
    "google", "github", "gitlab", "postman", "shodan", "grayhatwarfare", "urlscan", "wayback",
)
CASES = ("A01", "A02", "A03", "A07", "A18", "A21", "A14", "A15")
CHECKS = ("browser", "restart", "application", "processor")
ACCEPTANCE_COLUMNS = ("ID", "Status", "UTC", "Command", "Exit", "Omissions", "Evidence")
HELP = """All paths below start in docs/etapa-8. Dates are YYYY-MM-DD in UTC.
Copy fuentes/plantilla.json to fuentes/ID.json. Set source_id and reviewed_on.
Use only sanitized metadata and account aliases. Never include credentials.
Status is pending, real or exception. Null limits mean unknown, never unlimited.
Capabilities are strings. Each references entry has kind, date, target, summary.
Use documentary (local or public HTTPS), simulated or historical (local only).
These references provide context only. Remote URLs are never opened.
Local targets are relative Markdown paths with an optional heading fragment.
Use literal lowercase heading anchors. Keep receipts outside code fences.
Example context entry (inside references):
  {"kind":"documentary","date":"2026-12-21",
   "target":"https://docs.example.invalid/terms","summary":"Fictional terms"}

For a real read, supply account_alias, operation, capabilities, all limits
(positive integer max_calls and duration_seconds, nonnegative numeric max_cost,
three-letter currency), authorization, trial and cost_acceptance.
coverage.expected and coverage.observed map sample IDs to exact redacted
identifiers. Every expected identifier must match. A successful response alone
is insufficient. The trial object has date, access (boolean), calls (including
failures), duration_seconds, cost (number or null if unmeasured) and evidence.
Example trial shape (fictional only):
  {"date":"2026-12-21","access":true,"calls":1,"duration_seconds":3,
   "cost":0,"evidence":"decisiones.md#demo-read"}
An exception instead needs exception = {"scope":"...", "responsible":"...",
"decision":"decisiones.md#..."}. Leave unavailable trial data empty.

Use Stage 8 file.md#anchor receipts. Under a unique "### anchor" put one
metadata line, then a nonempty explanation of the scope and outcome.
Authorization, cost acceptance and exceptions belong in decisiones.md.
Use these exact metadata lines, replacing placeholders:
  Stage 8 · DATE · ID · owner-authorized · ALIAS · OPERATION
  Stage 8 · DATE · ID · real · ALIAS · OPERATION
  Stage 8 · DATE · ID · owner-accepted-cost · ALIAS · OPERATION
  Stage 8 · DATE · ID · owner-approved-exception
  Stage 8 · DATE · ID · passed
Use the real line for trial.evidence and passed for acceptance results.
In the owner authorization describe the approved sample, limits and unit.
In the trial note the observed identifiers, attempts and cost or uncertainty.
Review these details against the card manually. They are free text.
Dates must match the trial or acceptance row. Owner decisions must be
dated by the review date and authorization must precede or coincide with use.

matriz.md needs one Markdown table starting with | ID | Ficha | (extra
columns allowed), one row per source, e.g. | github | [GitHub](fuentes/github.json) |.
For --close include this separate results table in aceptacion.md:
| ID | Status | UTC | Command | Exit | Omissions | Evidence |
|---|---|---|---|---|---|---|
| A01 | passed | 2026-12-21 | fictional-test | 0 | none | [result](aceptacion.md#a01-result) |
Provide one row per required ID. A case exception uses status exception,
a dash for Command and Exit, scope in Omissions and a linked owner-approved
exception for that case ID. Browser, restart and suites must pass.
Required IDs: """ + ", ".join(CASES + CHECKS) + """
Exit 0 = requested check passed, 1 = blocked, 2 = invalid arguments.
Local traceability only. Verify authenticity and scope manually.
No check grants permission to run a trial or spend money."""


def require(condition, message):
    if not condition:
        raise ValueError(message)


def fields(value, names, label):
    require(isinstance(value, dict), f"{label}: expected an object")
    for name in names.split():
        require(name in value, f"{label}.{name}: missing field")
    require(len(value) == len(names.split()), f"{label}: unexpected field")


def text(value, label):
    require(isinstance(value, str) and value.strip() and value.strip() != "-",
            f"{label}: expected nonempty text")


def utc_date(value, label):
    text(value, label)
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"{label}: invalid UTC date") from None
    require(parsed.isoformat() == value, f"{label}: expected YYYY-MM-DD")
    return parsed


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate JSON key")
        result[key] = value
    return result


def invalid_number(_):
    raise ValueError("invalid JSON number")


def local_file(root, path):
    resolved = path.resolve()
    require(resolved.is_relative_to(root.resolve()) and resolved.is_file(),
            "missing file or path outside the project")
    return resolved.read_text(encoding="utf-8")


def markdown(root, path):
    """Keep example tables and example receipts out of the evidence."""
    lines = []
    fence = None
    for line in local_file(root, path).splitlines():
        if fence:
            if re.fullmatch(rf" {{0,3}}{fence[0]}{{{len(fence)},}}[ \t]*", line):
                fence = None
            continue
        opening = re.match(r" {0,3}(`{3,}|~{3,})", line)
        if opening:
            fence = opening[1]
            lines.append("")
        else:
            lines.append(line)
    return "\n".join(lines)


def reference(stage, target, label, *, documentary=False, receipt=False, owner=False):
    """Do not treat an arbitrary existing page as a receipt."""
    text(target, label)
    try:
        url = urlsplit(target)
    except ValueError:
        raise ValueError(f"{label}: malformed link") from None
    if documentary and url.scheme == "https":
        require(url.hostname and not url.username and not url.password, f"{label}: invalid public URL")
        return
    require(not (url.scheme or url.netloc or url.query or url.path.startswith("/"))
            and url.path.endswith(".md"), f"{label}: expected a local Markdown link")
    path = stage / url.path
    if receipt:
        require(path.resolve().is_relative_to(stage.resolve()) and url.fragment,
                f"{label}: expected a Stage 8 receipt with an anchor")
    if owner:
        require(url.path == "decisiones.md", f"{label}: expected a Stage 8 owner decision")
    try:
        content = markdown(stage.parents[1], path)
    except (OSError, ValueError):
        raise ValueError(f"{label}: broken local file link") from None
    if not url.fragment:
        require(content.strip(), f"{label}: empty evidence file")
        return
    headings = list(re.finditer(r"^(#{1,6}) (.+)$", content, re.MULTILINE))
    matches = [
        heading for heading in headings
        if re.sub(r"[^\w -]", "", heading[2].strip().lower()).replace(" ", "-") == url.fragment
    ]
    require(len(matches) == 1, f"{label}: broken or ambiguous heading link")
    if receipt:
        heading = matches[0]
        require(heading[1] == "###" and heading[2] == url.fragment,
                f"{label}: expected a unique ### receipt")
        body = re.split(r"^#{1,3} ", content[heading.end():], maxsplit=1, flags=re.MULTILINE)[0]
        metadata, _, description = body.strip().partition("\n")
        text(description, f"{label} explanation")
        return metadata.split(" · ")


def check_receipt(stage, target, subject, kind, *scope):
    parts = reference(stage, target, kind, receipt=True, owner=kind.startswith("owner-"))
    require(parts[:1] == ["Stage 8"] and parts[2:] == [subject, kind, *scope],
            f"{kind}: receipt does not match stage, ID, evidence type or scope")
    return utc_date(parts[1], kind)


def check_references(stage, items, reviewed):
    require(isinstance(items, list), "references: expected a list")
    for index, item in enumerate(items):
        label = f"references[{index}]"
        fields(item, "kind date target summary", label)
        require(item["kind"] in ("documentary", "simulated", "historical"),
                f"{label}: real evidence belongs in trial")
        require(utc_date(item["date"], label) <= reviewed, f"{label}: dated after review")
        text(item["summary"], label)
        reference(stage, item["target"], label, documentary=item["kind"] == "documentary")


def check_currency(value, label):
    require(isinstance(value, str) and re.fullmatch("[A-Z]{3}", value),
            f"{label}: expected a three-letter currency")


def check_limit(value, name):
    if name == "currency":
        check_currency(value, name)
    elif name == "max_cost":
        require(type(value) in (int, Decimal) and value >= 0, "expected nonnegative cost")
    else:
        require(type(value) is int and value > 0, f"{name}: expected a positive integer")


def check_trial(stage, record, reviewed):
    source = record["source_id"]
    limits = record["limits"]
    trial = record["trial"]
    coverage = record["coverage"]
    scope = record["account_alias"], record["operation"]
    for name in ("account_alias", "operation"):
        text(record[name], name)
    for name, value in limits.items():
        check_limit(value, name)
    require(coverage["expected"], "missing expected samples")
    authorized = check_receipt(stage, record["authorization"], source, "owner-authorized", *scope)
    require(authorized <= reviewed, "authorization dated after review")
    if trial is None:
        return
    fields(trial, "date access calls duration_seconds cost evidence", "trial")
    day = utc_date(trial["date"], "trial")
    require(authorized <= day <= reviewed, "trial outside authorization/review dates")
    require(type(trial["access"]) is bool, "trial.access: expected a boolean")
    for name, cap in (("calls", "max_calls"), ("duration_seconds", "duration_seconds")):
        check_limit(trial[name], name)
        require(trial[name] <= limits[cap], f"trial.{name}: exceeds authorization")
    if trial["cost"] is not None:
        check_limit(trial["cost"], "max_cost")
        require(trial["cost"] <= limits["max_cost"], "trial cost exceeds authorization")
    observed = check_receipt(stage, trial["evidence"], source, "real", *scope)
    require(observed == day, "real receipt date differs from trial")


def check_source(stage, source):
    content = local_file(stage.parents[1], stage / "fuentes" / f"{source}.json")
    record = json.loads(content, object_pairs_hook=unique_object, parse_float=Decimal,
                        parse_constant=invalid_number)
    fields(record, "source_id reviewed_on status reason account_alias plan capabilities conditions "
           "pagination quotas pricing references coverage operation limits authorization trial "
           "cost_acceptance exception", "source")
    require(record["source_id"] == source, "source_id must match filename")
    reviewed = utc_date(record["reviewed_on"], "reviewed_on")
    status = record["status"]
    require(status in ("pending", "real", "exception"), "invalid source status")
    for name in ("reason", "plan", "conditions", "pagination", "quotas"):
        text(record[name], name)
    for name in ("account_alias", "operation"):
        if record[name] is not None:
            text(record[name], name)
    require(isinstance(record["capabilities"], list), "capabilities: expected a list")
    for capability in record["capabilities"]:
        text(capability, "capability")
    pricing = record["pricing"]
    fields(pricing, "rate currency taxes unit", "pricing")
    for name in ("rate", "taxes", "unit"):
        text(pricing[name], f"pricing.{name}")
    if pricing["currency"] is not None:
        check_currency(pricing["currency"], "pricing.currency")
    fields(record["limits"], "max_calls duration_seconds max_cost currency", "limits")
    for name, value in record["limits"].items():
        if value is not None:
            check_limit(value, name)
    check_references(stage, record["references"], reviewed)
    coverage = record["coverage"]
    fields(coverage, "scope expected observed", "coverage")
    text(coverage["scope"], "coverage.scope")
    for name in ("expected", "observed"):
        require(isinstance(coverage[name], dict), f"coverage.{name}: expected a sample map")
        for sample, identifier in coverage[name].items():
            text(sample, "sample ID")
            text(identifier, "sample identifier")
    require(coverage["observed"].keys() <= coverage["expected"].keys(), "unexpected sample ID")
    if record["authorization"] is not None or record["trial"] is not None:
        check_trial(stage, record, reviewed)
    if coverage["observed"]:
        require(record["trial"] and record["trial"]["access"], "observed samples require real access")
    if record["cost_acceptance"] is not None:
        accepted = check_receipt(stage, record["cost_acceptance"], source, "owner-accepted-cost",
                                 record["account_alias"], record["operation"])
        require(accepted <= reviewed, "cost acceptance dated after review")
    if status == "real":
        require(record["trial"] and record["trial"]["access"], "missing real access")
        require(coverage["expected"] == coverage["observed"], "missing or mismatched real sample")
        require(record["cost_acceptance"], "missing owner cost acceptance")
        require(record["capabilities"], "missing demonstrated capabilities")
    if status == "exception":
        exception = record["exception"]
        fields(exception, "scope responsible decision", "exception")
        text(exception["scope"], "exception.scope")
        text(exception["responsible"], "exception.responsible")
        approved = check_receipt(stage, exception["decision"], source, "owner-approved-exception")
        require(approved <= reviewed, "exception dated after review")
    else:
        require(record["exception"] is None, "unexpected exception for this status")
    kinds = sorted({item["kind"] for item in record["references"]})
    if record["trial"]:
        kinds.append("real trial")
    return status, kinds


def table(stage, filename, columns, *, extra_columns=False):
    lines = markdown(stage.parents[1], stage / filename).splitlines()

    def cells(line):
        return tuple(cell.strip() for cell in line.strip()[1:-1].split("|"))

    starts = [
        i for i, line in enumerate(lines)
        if line.strip().startswith("|") and cells(line)[:len(columns)] == columns
    ]
    require(len(starts) == 1, f"expected one table starting with {' | '.join(columns)}")
    start = starts[0]
    header = cells(lines[start])
    require(extra_columns or header == columns, "unexpected columns")
    require(start + 1 < len(lines), "missing table separator")
    separator = cells(lines[start + 1])
    require(len(separator) == len(header) and all(re.fullmatch(":?-{3,}:?", c) for c in separator),
            "invalid table separator")
    rows = {}
    for line in lines[start + 2:]:
        if not line.strip().startswith("|"):
            break
        row = cells(line)
        require(line.strip().endswith("|") and len(row) == len(header), "invalid table row")
        require(row[0] not in rows, "duplicate table ID")
        rows[row[0]] = row[1:]
    return rows


def link(cell, label):
    match = re.fullmatch(r"\[[^\]]+\]\(([^()\s]+)\)", cell)
    require(match, f"{label}: expected a Markdown link")
    return match[1]


def check_matrix(stage):
    allowed = {f"{key}.json" for key in SOURCE_IDS} | {"plantilla.json"}
    require(all(path.name in allowed for path in (stage / "fuentes").glob("*.json")),
            "unexpected source file: only canonical IDs and plantilla.json are allowed")
    rows = table(stage, "matriz.md", ("ID", "Ficha"), extra_columns=True)
    require(set(rows) == set(SOURCE_IDS), "expected exactly eight distinct known source IDs")
    for source, (card, *_) in rows.items():
        require(link(card, source) == f"fuentes/{source}.json", f"{source}: wrong source link")


def check_acceptance(stage):
    rows = table(stage, "aceptacion.md", ACCEPTANCE_COLUMNS)
    required = CASES + CHECKS
    missing = [key for key in required if key not in rows]
    require(not missing, "missing acceptance results for " + ", ".join(missing))
    require(len(rows) == len(required), "unknown acceptance ID")
    for key in required:
        status, day, command, code, omissions, evidence = rows[key]
        day = utc_date(day, key)
        text(omissions, f"{key} omissions or scope")
        target = link(evidence, key)
        if status == "exception":
            require(key in CASES and command == code == "-", f"{key}: invalid exception")
            approved = check_receipt(stage, target, key, "owner-approved-exception")
            require(approved <= day, f"{key}: exception dated after acceptance")
        else:
            require(status == "passed" and code == "0", f"{key}: missing passing result")
            text(command, f"{key} command")
            require(check_receipt(stage, target, key, "passed") == day, f"{key}: date mismatch")
        print(f"{key}: {status}")


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Validate local Stage 8 evidence. Source IDs: " + ", ".join(SOURCE_IDS),
        epilog=HELP, formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False,
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--review", choices=SOURCE_IDS, metavar="ID", help="validate even a pending record")
    mode.add_argument("--matrix", action="store_true", help="check the matrix and all eight records")
    mode.add_argument("--source", choices=SOURCE_IDS, metavar="ID", help="require real proof or an exception")
    mode.add_argument("--connectors", action="store_true", help="require all eight source resolutions")
    mode.add_argument("--close", action="store_true", help="require matrix, connectors and acceptance results")
    args = parser.parse_args(argv)
    stage = PROJECT_DIR / "docs" / "etapa-8"
    source = args.review or args.source
    blocked = False

    def report(label, check, *params):
        nonlocal blocked
        try:
            return check(stage, *params)
        except (OSError, UnicodeError, RecursionError, InvalidOperation):
            message = "cannot read local evidence"
        except ValueError as error:
            message = str(error)
        print(f"{label}: {message}", file=sys.stderr)
        blocked = True

    if args.matrix or args.close:
        report("matriz.md", check_matrix)
    sources = (source,) if source else SOURCE_IDS
    for key in sources:
        result = report(f"fuentes/{key}.json", check_source, key)
        if result:
            status, kinds = result
            details = f" ({', '.join(kinds)})" if kinds else ""
            print(f"{key}: {status}{details}")
            if status == "pending" and not (args.review or args.matrix):
                blocked = True
    if args.close:
        report("aceptacion.md", check_acceptance)
    print("Stage 8 check blocked." if blocked else "Requested Stage 8 check passed.")
    return int(blocked)


if __name__ == "__main__":
    sys.exit(main())

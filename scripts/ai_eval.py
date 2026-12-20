#!/usr/bin/env python3
"""Measure the AI enquiry triage (workflow 08) against the 20 labelled enquiries in ai/enquiries.json.

For each enquiry we know the right answer (what a careful person would read from it). The script
sends every enquiry to the running workflow, waits for the result in Postgres and reports:

  * how often the AI's raw answer was right, field by field (intent, products, postcode, ...)
  * of the answers where the AI was wrong, how many the checks caught (sent to review)
    and how many slipped through as an automatic quote
  * how many correct, simple enquiries were sent to review for no good reason
  * whether each enquiry ended where it should (auto quote / review / support)

Works the same against the local mock (default) or the real Claude API (scripts/use-real-ai.sh).
With the mock the AI's answers are fixed, so the numbers measure the checks; with the real API
they measure the model and the checks together.

    python3 scripts/ai_eval.py                      # writes analysis/ai_eval_report.md
    python3 scripts/ai_eval.py --report -           # print the report instead
"""
import argparse
import json
import pathlib
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
FIELDS = ["intent", "items", "postcode", "power_supply", "heater_kw", "sauna_people"]


def post(url, body, key):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "X-Kivi-Webshop-Key": key})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def psql(query):
    out = subprocess.run(["docker", "compose", "exec", "-T", "postgres", "psql", "-U", "kivi", "-d", "kivi_ops",
                          "-At", "-c", query], cwd=ROOT, capture_output=True, text=True, check=True)
    return out.stdout.strip()


def result_for(ref):
    row = psql(f"""
        SELECT json_build_object('status', e.status, 'reasons', e.review_reasons, 'extracted', r.extracted,
                                 'ai_errors', r.ai_errors, 'business_flags', r.business_flags, 'model', r.model,
                                 'latency_ms', r.latency_ms, 'input_tokens', r.input_tokens,
                                 'output_tokens', r.output_tokens, 'quote', q.quote_number, 'total', q.total)
        FROM enquiries e
        JOIN LATERAL (SELECT * FROM ai_runs WHERE enquiry_id = e.id ORDER BY id DESC LIMIT 1) r ON true
        LEFT JOIN quotes q ON q.enquiry_id = e.id
        WHERE e.enquiry_ref = '{ref}'""")
    return json.loads(row) if row else None


def same(field, got, want):
    if field == "items":
        norm = lambda items: sorted((i.get("sku"), i.get("qty")) for i in (items or []))
        return norm(got) == norm(want)
    if field in ("heater_kw", "sauna_people"):
        return (got is None and want is None) or (got is not None and want is not None and float(got) == float(want))
    return (got or None) == (want or None)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:5678/webhook/enquiries")
    ap.add_argument("--key", default="local-webshop-key")
    ap.add_argument("--fixtures", default=str(ROOT / "ai" / "enquiries.json"))
    ap.add_argument("--report", default=str(ROOT / "analysis" / "ai_eval_report.md"), help="'-' prints it")
    ap.add_argument("--timeout", type=int, default=240, help="seconds to wait for all results")
    args = ap.parse_args()

    cases = json.load(open(args.fixtures))["enquiries"]
    run = time.strftime("%Y%m%d%H%M%S")
    for c in cases:
        status, body = post(args.url, {"enquiry_id": f"{c['id']}-{run}", "email": c["from_email"], "name": c["from_name"],
                                       "subject": c["subject"], "message": c["message"]}, args.key)
        if status != 202:
            sys.exit(f"{c['id']}: the workflow answered {status} {body}")

    results, end = {}, time.time() + args.timeout
    while len(results) < len(cases) and time.time() < end:
        for c in cases:
            if c["id"] not in results:
                r = result_for(f"{c['id']}-{run}")
                if r and r["status"] != "new":
                    results[c["id"]] = r
        time.sleep(1)
    missing = [c["id"] for c in cases if c["id"] not in results]
    if missing:
        sys.exit(f"no result after {args.timeout}s for: {', '.join(missing)}")

    rows, field_ok = [], {f: 0 for f in FIELDS}
    wrong_caught, wrong_missed, needless_review, outcome_ok = [], [], [], 0
    for c in cases:
        r, exp = results[c["id"]], c["expected"]
        x = r["extracted"] or {}
        wrong = [f for f in FIELDS if not same(f, x.get(f), exp.get(f))]
        for f in FIELDS:
            field_ok[f] += f not in wrong
        if exp.get("ai_mistake") and exp["ai_mistake"] not in wrong:
            wrong.append(exp["ai_mistake"])   # a mistake outside these fields (email, quoted words)
        if wrong:
            (wrong_caught if r["status"] != "auto_quoted" else wrong_missed).append((c["id"], wrong))
        elif exp["outcome"] == "auto_quoted" and r["status"] != "auto_quoted":
            needless_review.append(c["id"])
        outcome_ok += r["status"] == exp["outcome"]
        rows.append((c["id"], c["subject"], exp["outcome"], r["status"], ", ".join(wrong) or "-",
                     "; ".join(r["reasons"] or [])[:140] or (f"{r['quote']} ${r['total']}" if r["quote"] else "-")))

    n = len(cases)
    model = results[cases[0]["id"]]["model"]
    tokens_in = sum(results[c["id"]]["input_tokens"] or 0 for c in cases)
    tokens_out = sum(results[c["id"]]["output_tokens"] or 0 for c in cases)
    latency = sorted(results[c["id"]]["latency_ms"] or 0 for c in cases)
    mistakes = len(wrong_caught) + len(wrong_missed)
    lines = [
        "# AI enquiry triage: evaluation",
        "",
        f"Run `{run}` against model `{model}` with {n} labelled enquiries (`ai/enquiries.json`).",
        "With the local mock the AI's answers are fixed, so this measures the checks; with the real API",
        "it measures the model and the checks together. Re-run with `python3 scripts/ai_eval.py`.",
        "",
        "## Summary",
        "",
        f"- **Ended in the right place** (auto quote, review or support): {outcome_ok} of {n}",
        f"- **AI answers with at least one wrong field:** {mistakes} of {n}",
        f"- **Wrong answers caught by the checks** (sent to a person): {len(wrong_caught)} of {mistakes}",
        f"- **Wrong answers that became a draft quote:** {len(wrong_missed)}"
        + (f" ({', '.join(i + ': ' + '/'.join(w) for i, w in wrong_missed)})" if wrong_missed else ""),
        f"- **Correct, simple enquiries sent to review anyway:** {len(needless_review)}"
        + (f" ({', '.join(needless_review)})" if needless_review else ""),
        f"- **Tokens:** {tokens_in} in, {tokens_out} out; latency median {latency[n // 2]} ms, slowest {latency[-1]} ms",
        "",
        "## AI accuracy by field",
        "",
        "| Field | Right |",
        "|---|---|",
        *[f"| {f} | {field_ok[f]} of {n} |" for f in FIELDS],
        "",
        "## Each enquiry",
        "",
        "| Enquiry | Subject | Expected | Got | AI fields wrong | Reasons / quote |",
        "|---|---|---|---|---|---|",
        *[f"| {a} | {b} | {c} | {d} | {e} | {f.replace('|', '/')} |" for a, b, c, d, e, f in rows],
        "",
    ]
    report = "\n".join(lines)
    if args.report == "-":
        print(report)
    else:
        pathlib.Path(args.report).parent.mkdir(parents=True, exist_ok=True)
        pathlib.Path(args.report).write_text(report)
        print(f"wrote {args.report}")
        print("\n".join(lines[6:15]))
    return {"outcome_ok": outcome_ok, "n": n, "caught": len(wrong_caught), "missed": wrong_missed,
            "needless_review": needless_review, "results": results, "run": run}


if __name__ == "__main__":
    main()

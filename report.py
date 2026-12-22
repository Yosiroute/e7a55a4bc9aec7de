#!/usr/bin/env python3
"""report.py — correlate fire-log.jsonl with listener runs to render the matrix."""
from __future__ import annotations

import argparse, collections, json, pathlib, subprocess, sys
from datetime import datetime, timedelta, timezone


def load_logs(paths):
    rows = []
    for p in paths:
        with open(p) as f:
            for line in f:
                line = line.strip()
                if not line: continue
                try: rows.append(json.loads(line))
                except json.JSONDecodeError: pass
    return rows


def gh(*args):
    return json.loads(subprocess.check_output(["gh"] + list(args)))


def list_runs(repo, since_iso):
    runs = gh("api", "--paginate",
              f"/repos/{repo}/actions/runs?per_page=100&created=>={since_iso}",
              "-q", ".workflow_runs")
    return runs if isinstance(runs, list) else runs.get("workflow_runs", [])


CARVE_OUTS = {"workflow_dispatch", "repository_dispatch"}


def cell_verdict(fire_row, matching_runs):
    status = fire_row.get("http_status")
    if status and not (200 <= status < 300):
        return "-+-", f"api rejected ({status})"
    if matching_runs:
        return "W+R", f"{len(matching_runs)} listener run(s)"
    return "W+-", "no listener run (suppressed or unroutable)"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--fire-log", nargs="+", required=True)
    ap.add_argument("--window-seconds", type=int, default=120)
    args = ap.parse_args()

    rows = load_logs(args.fire_log)
    ts_all = [r.get("ts") for r in rows if r.get("ts")]
    if not ts_all:
        sys.stderr.write("no ts in fire log\n"); return 2
    earliest = min(ts_all)
    since = (datetime.fromisoformat(earliest.replace("Z", "+00:00"))
             - timedelta(seconds=args.window_seconds))
    since_iso = since.strftime("%Y-%m-%dT%H:%M:%SZ")

    sys.stderr.write(f"loading runs since {since_iso}...\n")
    runs = list_runs(args.repo, since_iso)
    sys.stderr.write(f"got {len(runs)} runs\n")

    by_slug = collections.defaultdict(list)
    for r in runs:
        name = r.get("name", "")
        if name.startswith("l-"):
            by_slug[name[2:]].append(r)

    matrix = {}
    for row in rows:
        if row.get("event_id", "").startswith("_"): continue
        key = (row.get("token_id"), row.get("event_id"))
        candidates = by_slug.get(row.get("event_id"), [])
        if "ts" not in row: continue
        fire_ts = datetime.fromisoformat(row["ts"].replace("Z", "+00:00"))
        matched = [c for c in candidates
                   if abs((datetime.fromisoformat(c["created_at"].replace("Z", "+00:00"))
                           - fire_ts).total_seconds()) <= args.window_seconds]
        verdict, note = cell_verdict(row, matched)
        matrix[key] = {
            "verdict": verdict, "note": note,
            "fire_sender_login": row.get("response_sender_login"),
            "fire_sender_id": row.get("response_sender_id"),
            "run_actors": [c.get("actor", {}).get("login") for c in matched],
            "run_ids": [c.get("id") for c in matched],
            "http_status": row.get("http_status"),
            "nonce": row.get("nonce"),
        }

    token_ids = sorted({k[0] for k in matrix})
    event_ids = sorted({k[1] for k in matrix})
    w = max(len(e) for e in event_ids) + 2
    print()
    print(" " * w + "  " + "  ".join(f"{t:>22}" for t in token_ids))
    for ev in event_ids:
        cells = []
        for tok in token_ids:
            c = matrix.get((tok, ev), {})
            v = c.get("verdict", "·")
            if tok.startswith("gh-token") and v == "W+R" and ev not in CARVE_OUTS:
                v += " !!"
            cells.append(f"{v:>22}")
        print(f"{ev:<{w}}  " + "  ".join(cells))
    print()
    print("Legend: W+R=fired  W+-=suppressed  -+-=api failed  !!=BUG CANDIDATE")

    print("\n--- anomalies ---")
    any_anom = False
    for (tok, ev), c in matrix.items():
        if tok.startswith("gh-token") and c["verdict"] == "W+R" and ev not in CARVE_OUTS:
            any_anom = True
            print(json.dumps({"token": tok, "event": ev, **c}, indent=2))
    if not any_anom:
        print("(none)")

    pathlib.Path("matrix.json").write_text(
        json.dumps({f"{t}|{e}": v for (t, e), v in matrix.items()}, indent=2))
    sys.stderr.write("wrote matrix.json\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

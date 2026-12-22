#!/usr/bin/env python3
"""fire.py — fire every (event, action) from events.yaml against a target repo.

Usage:
    GH_TOKEN=... python3 fire.py --repo OWNER/REPO --token-id pat-classic
    GH_TOKEN=$GITHUB_TOKEN python3 fire.py --repo $GITHUB_REPOSITORY --token-id gh-token-default
"""
from __future__ import annotations

import argparse, json, os, secrets, sys, time
from datetime import datetime, timezone
from urllib import request, error

API = "https://api.github.com"
LOG = "fire-log.jsonl"


def log(**row):
    row.setdefault("ts", datetime.now(timezone.utc).isoformat())
    print(json.dumps(row, sort_keys=True))
    with open(LOG, "a") as f:
        f.write(json.dumps(row, sort_keys=True) + "\n")


def http(method, path, token, body=None, accept="application/vnd.github+json"):
    url = path if path.startswith("http") else f"{API}{path}"
    data = json.dumps(body).encode() if body is not None else None
    req = request.Request(url, data=data, method=method)
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Accept", accept)
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    req.add_header("User-Agent", "matrix-fire/1.0")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with request.urlopen(req, timeout=30) as r:
            status = r.status
            headers = dict(r.headers)
            raw = r.read()
    except error.HTTPError as e:
        status = e.code
        headers = dict(e.headers or {})
        raw = e.read()
    try:
        parsed = json.loads(raw.decode() or "{}")
    except Exception:
        parsed = {"_raw": raw[:500].decode("utf-8", "replace")}
    return status, headers, parsed


def extract_sender(resp):
    if isinstance(resp, dict):
        for k in ("user", "author", "sender", "owner", "creator"):
            v = resp.get(k)
            if isinstance(v, dict) and "login" in v:
                return v.get("login"), v.get("id")
    return None, None


def _record(ctx, event_id, method, url, s, h, j, extra=None):
    sl, si = extract_sender(j)
    row = dict(token_id=ctx["token_id"], event_id=event_id, method=method, url=url,
               http_status=s, request_id=h.get("X-GitHub-Request-Id"),
               response_sender_login=sl, response_sender_id=si, nonce=ctx["nonce"])
    if extra:
        row.update(extra)
    log(**row)


def fire_push(ctx):
    nonce = ctx["nonce"]
    branch = f"probe/{ctx['token_id']}/push-{nonce}"
    _, _, repo_info = http("GET", f"/repos/{ctx['repo']}", ctx["token"])
    default = repo_info.get("default_branch", "main")
    _, _, ref = http("GET", f"/repos/{ctx['repo']}/git/ref/heads/{default}", ctx["token"])
    base_sha = ref.get("object", {}).get("sha")
    _, _, blob = http("POST", f"/repos/{ctx['repo']}/git/blobs", ctx["token"],
                      {"content": f"nonce={nonce}\n", "encoding": "utf-8"})
    _, _, tree = http("POST", f"/repos/{ctx['repo']}/git/trees", ctx["token"],
                      {"base_tree": base_sha, "tree": [
                          {"path": f"probes/{nonce}.txt", "mode": "100644",
                           "type": "blob", "sha": blob.get("sha")}]})
    _, _, commit = http("POST", f"/repos/{ctx['repo']}/git/commits", ctx["token"],
                        {"message": "probe", "tree": tree.get("sha"),
                         "parents": [base_sha]})
    s, h, j = http("POST", f"/repos/{ctx['repo']}/git/refs", ctx["token"],
                   {"ref": f"refs/heads/{branch}", "sha": commit.get("sha")})
    _record(ctx, "push", "rest-git-data", f"POST /git/refs (branch={branch})",
            s, h, j, {"branch": branch, "sha": commit.get("sha")})
    ctx["state"]["branch"] = branch
    ctx["state"]["sha"] = commit.get("sha")
    return s


def fire_issue_opened(ctx):
    s, h, j = http("POST", f"/repos/{ctx['repo']}/issues", ctx["token"],
                   {"title": f"probe-{ctx['nonce']}", "body": f"nonce={ctx['nonce']}"})
    _record(ctx, "issues-opened", "rest", f"POST /repos/{ctx['repo']}/issues",
            s, h, j, {"issue_number": j.get("number")})
    if j.get("number"):
        ctx["state"]["issue_number"] = j["number"]
    return s


def fire_issue_closed(ctx):
    n = ctx["state"].get("issue_number")
    if not n:
        log(token_id=ctx["token_id"], event_id="issues-closed", skipped="no issue"); return 0
    s, h, j = http("PATCH", f"/repos/{ctx['repo']}/issues/{n}", ctx["token"],
                   {"state": "closed"})
    _record(ctx, "issues-closed", "rest", f"PATCH /issues/{n}", s, h, j,
            {"issue_number": n})
    return s


def fire_issue_labeled(ctx):
    n = ctx["state"].get("issue_number"); lab = ctx["state"].get("label")
    if not (n and lab):
        log(token_id=ctx["token_id"], event_id="issues-labeled", skipped="prereq missing"); return 0
    s, h, j = http("POST", f"/repos/{ctx['repo']}/issues/{n}/labels", ctx["token"],
                   {"labels": [lab]})
    _record(ctx, "issues-labeled", "rest", f"POST /issues/{n}/labels", s, h,
            j if isinstance(j, dict) else {}, {"issue_number": n, "label": lab})
    return s


def fire_issue_comment(ctx):
    n = ctx["state"].get("issue_number")
    if not n:
        log(token_id=ctx["token_id"], event_id="issue_comment-created", skipped="no issue"); return 0
    s, h, j = http("POST", f"/repos/{ctx['repo']}/issues/{n}/comments", ctx["token"],
                   {"body": f"nonce={ctx['nonce']}"})
    _record(ctx, "issue_comment-created", "rest", f"POST /issues/{n}/comments",
            s, h, j, {"issue_number": n})
    return s


def fire_label(ctx):
    name = f"probe-{ctx['nonce']}"
    s, h, j = http("POST", f"/repos/{ctx['repo']}/labels", ctx["token"],
                   {"name": name, "color": "ededed"})
    _record(ctx, "label-created", "rest", "POST /labels", s, h, j, {"label": name})
    if 200 <= s < 300:
        ctx["state"]["label"] = name
    return s


def fire_milestone(ctx):
    s, h, j = http("POST", f"/repos/{ctx['repo']}/milestones", ctx["token"],
                   {"title": f"probe-{ctx['nonce']}"})
    _record(ctx, "milestone-created", "rest", "POST /milestones", s, h, j)
    return s


def fire_release(ctx):
    nonce = ctx["nonce"]
    s, h, j = http("POST", f"/repos/{ctx['repo']}/releases", ctx["token"],
                   {"tag_name": f"probe-{nonce}", "name": f"probe-{nonce}",
                    "body": f"nonce={nonce}"})
    _record(ctx, "release-published", "rest", "POST /releases", s, h, j)
    return s


def fire_pr_opened(ctx):
    branch = ctx["state"].get("branch")
    if not branch:
        log(token_id=ctx["token_id"], event_id="pr-opened", skipped="no branch"); return 0
    _, _, repo_info = http("GET", f"/repos/{ctx['repo']}", ctx["token"])
    default = repo_info.get("default_branch", "main")
    s, h, j = http("POST", f"/repos/{ctx['repo']}/pulls", ctx["token"],
                   {"title": f"probe-{ctx['nonce']}", "head": branch,
                    "base": default, "body": f"nonce={ctx['nonce']}"})
    _record(ctx, "pr-opened", "rest", "POST /pulls", s, h, j,
            {"pr_number": j.get("number")})
    if j.get("number"):
        ctx["state"]["pr_number"] = j["number"]
    return s


def fire_pr_closed(ctx):
    n = ctx["state"].get("pr_number")
    if not n:
        log(token_id=ctx["token_id"], event_id="pr-closed", skipped="no pr"); return 0
    s, h, j = http("PATCH", f"/repos/{ctx['repo']}/pulls/{n}", ctx["token"],
                   {"state": "closed"})
    _record(ctx, "pr-closed", "rest", f"PATCH /pulls/{n}", s, h, j,
            {"pr_number": n})
    return s


def fire_status(ctx):
    sha = ctx["state"].get("sha")
    if not sha:
        log(token_id=ctx["token_id"], event_id="status", skipped="no sha"); return 0
    s, h, j = http("POST", f"/repos/{ctx['repo']}/statuses/{sha}", ctx["token"],
                   {"state": "success", "context": f"probe-{ctx['nonce']}"})
    _record(ctx, "status", "rest", f"POST /statuses/{sha}", s, h, j, {"sha": sha})
    return s


def fire_deployment(ctx):
    s, h, j = http("POST", f"/repos/{ctx['repo']}/deployments", ctx["token"],
                   {"ref": "main", "environment": f"probe-{ctx['nonce']}",
                    "required_contexts": [], "auto_merge": False})
    _record(ctx, "deployment-created", "rest", "POST /deployments", s, h, j,
            {"deployment_id": j.get("id")})
    if j.get("id"):
        ctx["state"]["deployment_id"] = j["id"]
    return s


def fire_deployment_status(ctx):
    d = ctx["state"].get("deployment_id")
    if not d:
        log(token_id=ctx["token_id"], event_id="deployment_status-created", skipped="no deployment"); return 0
    s, h, j = http("POST", f"/repos/{ctx['repo']}/deployments/{d}/statuses", ctx["token"],
                   {"state": "success"})
    _record(ctx, "deployment_status-created", "rest",
            f"POST /deployments/{d}/statuses", s, h, j, {"deployment_id": d})
    return s


def fire_check_run(ctx):
    sha = ctx["state"].get("sha")
    if not sha:
        log(token_id=ctx["token_id"], event_id="check_run-created", skipped="no sha"); return 0
    s, h, j = http("POST", f"/repos/{ctx['repo']}/check-runs", ctx["token"],
                   {"name": f"probe-{ctx['nonce']}", "head_sha": sha,
                    "status": "completed", "conclusion": "success"})
    _record(ctx, "check_run-created", "rest", "POST /check-runs", s, h, j,
            {"sha": sha})
    return s


def fire_repository_dispatch(ctx):
    s, h, j = http("POST", f"/repos/{ctx['repo']}/dispatches", ctx["token"],
                   {"event_type": "probe",
                    "client_payload": {"nonce": ctx["nonce"]}})
    log(token_id=ctx["token_id"], event_id="repository_dispatch", method="rest",
        url="POST /dispatches", http_status=s,
        request_id=h.get("X-GitHub-Request-Id"), nonce=ctx["nonce"])
    return s


def fire_workflow_dispatch(ctx):
    s, h, j = http("POST",
                   f"/repos/{ctx['repo']}/actions/workflows/l-workflow_dispatch.yml/dispatches",
                   ctx["token"],
                   {"ref": "main", "inputs": {}})
    log(token_id=ctx["token_id"], event_id="workflow_dispatch", method="rest",
        url="POST /actions/workflows/.../dispatches", http_status=s,
        request_id=h.get("X-GitHub-Request-Id"), nonce=ctx["nonce"])
    return s


def fire_delete_branch(ctx):
    b = ctx["state"].get("branch")
    if not b:
        log(token_id=ctx["token_id"], event_id="delete-branch", skipped="no branch"); return 0
    s, h, j = http("DELETE", f"/repos/{ctx['repo']}/git/refs/heads/{b}", ctx["token"])
    log(token_id=ctx["token_id"], event_id="delete-branch", method="rest",
        url=f"DELETE /git/refs/heads/{b}", http_status=s,
        request_id=h.get("X-GitHub-Request-Id"), nonce=ctx["nonce"], branch=b)
    return s


RECIPES = [
    ("label-created",             fire_label),
    ("milestone-created",         fire_milestone),
    ("issues-opened",             fire_issue_opened),
    ("issues-labeled",            fire_issue_labeled),
    ("issue_comment-created",     fire_issue_comment),
    ("issues-closed",             fire_issue_closed),
    ("push",                      fire_push),
    ("status",                    fire_status),
    ("check_run-created",         fire_check_run),
    ("deployment-created",        fire_deployment),
    ("deployment_status-created", fire_deployment_status),
    ("pr-opened",                 fire_pr_opened),
    ("pr-closed",                 fire_pr_closed),
    ("release-published",         fire_release),
    ("repository_dispatch",       fire_repository_dispatch),
    ("workflow_dispatch",         fire_workflow_dispatch),
    ("delete-branch",             fire_delete_branch),
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True, help="OWNER/REPO")
    ap.add_argument("--token-id", required=True)
    ap.add_argument("--out", default="fire-log.jsonl")
    ap.add_argument("--only", nargs="*")
    args = ap.parse_args()

    token = os.environ.get("GH_TOKEN")
    if not token:
        sys.stderr.write("set GH_TOKEN in env\n"); return 2

    global LOG
    LOG = args.out

    nonce = f"{int(time.time())}-{secrets.token_hex(3)}"
    ctx = {"token": token, "repo": args.repo, "token_id": args.token_id,
           "nonce": nonce, "state": {}}

    log(event_id="_round_start", token_id=args.token_id, nonce=nonce, repo=args.repo)

    only = set(args.only or [])
    for name, fn in RECIPES:
        if only and name not in only:
            continue
        try:
            fn(ctx)
        except Exception as e:
            log(token_id=args.token_id, event_id=name, error=str(e), nonce=nonce)
        time.sleep(1)

    log(event_id="_round_end", token_id=args.token_id, nonce=nonce)
    return 0


if __name__ == "__main__":
    sys.exit(main())

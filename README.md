# probe-matrix

Experiment scaffold.

## Pieces
- `events.yaml` + `gen_listeners.py` → 33 listener workflows `.github/workflows/l-*.yml`
- `fire.py` fires every event; writes `fire-log.jsonl`
- `.github/workflows/fire-gh-token.yml` runs `fire.py` inside a workflow with `$GITHUB_TOKEN`
- `.github/workflows/fire-gh-token-reusable-{caller,callee}.yml` same via `workflow_call`
- `report.py` correlates fire-log with listener runs via `gh api`, prints matrix

## Run
```
GH_TOKEN=$PAT python3 fire.py --repo OWNER/REPO --token-id pat-classic
gh workflow run fire-gh-token.yml -f profile=write-all
gh workflow run fire-gh-token.yml -f profile=default
gh workflow run fire-gh-token-reusable-caller.yml
# wait, then
python3 report.py --repo OWNER/REPO --fire-log fire-log*.jsonl
```

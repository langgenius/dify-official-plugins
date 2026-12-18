"""Git is the release queue. GitHub deployments hold durable per-version receipts."""

import datetime as dt
import json
import os
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path

from plan import git, notes, plugin_path, version

TASK = "plugin-release-v2-" + os.environ.get("RELEASE_MODE", "local")
WAIT = dt.timedelta(minutes=120)
TERMINAL = {"published", "withdrawn"}
CONTROLS = {"pause", "resume", "withdraw", "retry"}


@dataclass(frozen=True)
class Candidate:
    plugin: str
    number: str
    sha: str

    @property
    def key(self):
        return f"{self.plugin}/{self.number}"


def catalog(target=None):
    """Read each note at its introducing first-parent commit, including missed pushes."""
    history = git(
        "log",
        "--first-parent",
        "--reverse",
        "--no-renames",
        "--diff-filter=A",
        "--format=commit %H",
        "--name-only",
        "--",
        f"releases/{target}/" if target else "releases/",
    )
    sha = None
    for line in history.splitlines():
        if line.startswith("commit "):
            sha = line.split()[1]
        elif line:
            p = Path(line)
            plugin = str(plugin_path(str(p.parent.relative_to("releases"))))
            version(p.stem)
            if not sha or p != notes(plugin, p.stem):
                raise ValueError(f"Invalid note {line}")
            yield Candidate(plugin, p.stem, sha)


def pending(candidates, records):
    """A pause blocks later versions of this plugin only."""
    heads = {}
    for item in candidates:
        event = records.get(item.key, {})
        if event and item.sha != event["sha"]:
            raise ValueError(f"Release history changed for {item.key}")
        if event.get("state") not in TERMINAL:
            heads.setdefault(item.plugin, item)
    return heads


def api(path, data=None):
    args = ["gh", "api", f"repos/{os.environ['GITHUB_REPOSITORY']}/{path}"]
    if data is not None:
        args += ["--method", "POST", "--input", "-"]
    out = subprocess.run(
        args,
        text=True,
        input=json.dumps(data) if data is not None else None,
        stdout=subprocess.PIPE,
        check=True,
        timeout=60,
    ).stdout
    return json.loads(out) if out.strip() else None


def task(plugin):
    return f"{TASK}-{plugin.replace('/', '-')}"


def records(target=None):
    # Only the scanner needs other plugins' receipts. Ask GitHub to filter
    # worker requests before pagination, including manual controls.
    scope = "environment=plugin-release-log"
    if target:
        scope += f"&task={task(target)}"
    result = {}
    page = 1
    while True:
        batch = api(f"deployments?{scope}&per_page=100&page={page}")
        for row in batch:
            if not row["task"].startswith(TASK + "-"):
                continue
            payload = row["payload"]
            if isinstance(payload, str):
                payload = json.loads(payload)
            if row["task"] != task(payload["plugin"]):
                raise ValueError("Deployment task and plugin disagree")
            key = payload["plugin"] + "/" + payload["number"]
            if row["id"] > result.get(key, {}).get("id", 0):
                result[key] = {**payload, "id": row["id"], "time": row["created_at"]}
        if len(batch) < 100:
            return result
        page += 1


def save(item, previous, state, **fields):
    event = {k: v for k, v in previous.items() if k not in ("id", "time", "reason")}
    event.update(asdict(item), state=state, actor=os.environ["GITHUB_ACTOR"], **fields)
    deployment = api(
        "deployments",
        {
            "ref": item.sha,
            "auto_merge": False,
            "required_contexts": [],
            "task": task(item.plugin),
            "environment": "plugin-release-log",
            "production_environment": False,
            "transient_environment": True,
            "description": f"{item.key} {state}"[:140],
            "payload": event,
        },
    )
    api(
        f"deployments/{deployment['id']}/statuses",
        {
            "state": "success"
            if state == "published"
            else "inactive"
            if state == "withdrawn"
            else "pending",
            "auto_inactive": False,
            "description": f"{item.key} {state}"[:140],
            "log_url": f"{os.environ['GITHUB_SERVER_URL']}/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{os.environ['GITHUB_RUN_ID']}",
        },
    )
    line = f"**{item.key}** · {state} · commit {item.sha[:12]}"
    if state == "observing":
        line += f" · earliest production {(dt.datetime.fromisoformat(deployment['created_at']) + WAIT).isoformat()}"
    summary(line)


def summary(text):
    print(text)
    if "GITHUB_STEP_SUMMARY" in os.environ:
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            print(text + "\n", file=f)


def transition(event, op, reason):
    state = event.get("state")
    if state in TERMINAL or (event.get("production") and op != "retry"):
        raise ValueError("A completed or acknowledged upload cannot be withdrawn")
    if op in ("pause", "withdraw") and not reason.strip():
        raise ValueError("Provide a reason for a pause or withdrawal")
    if op == "pause":
        return "paused"
    if op == "withdraw":
        if state != "paused":
            raise ValueError("Pause this version before withdrawing it")
        return "withdrawn"
    if op == "resume" and state == "paused":
        return "ready"
    if op == "retry" and state == "blocked":
        return "ready"
    raise ValueError(f"Cannot {op} from {state}")


def active(event, state, run_id, now=None):
    if event.get("state") != state or event.get("run") != run_id:
        raise ValueError("No longer the active release attempt")
    if state == "observing":
        elapsed = (now or dt.datetime.now(dt.UTC)) - dt.datetime.fromisoformat(
            event["time"]
        )
        if elapsed < WAIT:
            raise ValueError("Staging must be healthy for at least 120 minutes")


def dispatch(item):
    api(
        "actions/workflows/plugin-release.yaml/dispatches",
        {
            "ref": "main",
            "inputs": {
                "operation": "deliver",
                "plugin": item.plugin,
                "number": item.number,
            },
        },
    )


def output(**values):
    with open(os.environ["GITHUB_OUTPUT"], "a") as f:
        for key, value in values.items():
            print(f"{key}={value}", file=f)


def eligible(event):
    if not event or event["state"] == "ready":
        return True
    if event["state"] in {"paused", "blocked"}:
        return False
    # Recover cancellation and lost workers. A real failure needs an explicit retry.
    run = api(f"actions/runs/{event['run']}")
    return run["conclusion"] in {"cancelled", "timed_out", "stale"}


def handle(command):
    if os.environ["GITHUB_REF"] != "refs/heads/main" or os.environ[
        "RELEASE_MODE"
    ] not in {"live", "rehearsal"}:
        raise ValueError("Release controls run on main only")
    operation = os.environ.get("OPERATION") or "scan"
    scan_all = command == "scan" and operation == "scan"
    target = None if scan_all else str(plugin_path(os.environ["PLUGIN"]))
    events = records(target)
    heads = pending(catalog(target), events)
    if scan_all:
        failed = []
        for item in heads.values():
            try:
                if eligible(events.get(item.key)):
                    dispatch(item)
                else:
                    summary(f"{item.key} · {events[item.key]['state']}")
            except (subprocess.SubprocessError, KeyError, ValueError) as exc:
                failed.append(item.key)
                summary(f"{item.key} · scan failed ({type(exc).__name__})")
        if failed:
            raise RuntimeError(f"Could not reconcile {', '.join(failed)}")
        return
    item = heads.get(os.environ["PLUGIN"])
    if not item or item.number != os.environ["NUMBER"]:
        raise ValueError("Only the oldest pending version is eligible")
    event = events.get(item.key, {})
    run_id = os.environ["GITHUB_RUN_ID"]
    if command == "scan":
        if operation not in CONTROLS:
            raise ValueError("Unsupported control")
        reason = os.environ["REASON"].strip()
        # A worker that failed while recording its own failure can leave an
        # intermediate receipt. Recover only after GitHub confirms it stopped.
        if (
            operation == "retry"
            and event.get("run")
            and event["state"] not in {"blocked", "paused", "ready"}
            and api(f"actions/runs/{event['run']}")["conclusion"] == "failure"
        ):
            event = dict(event, state="blocked")
        state = transition(event, operation, reason)
        save(item, event, state, reason=reason)
        if state == "ready":
            dispatch(item)
    elif command == "claim":
        if not eligible(event):
            summary(f"{item.key} already handled or paused")
            return
        if event.get("production"):
            # The upload was acknowledged. Never send it again, even after a timeout.
            from market import confirm, endpoint

            remote = confirm(endpoint(True), event, event["production"])
            save(item, event, "published", production_id=remote["unique_identifier"])
            return
        source = event.get("artifact_run", "")
        if (
            source
            and (
                dt.datetime.now(dt.UTC) - dt.datetime.fromisoformat(event["built_at"])
            ).days
            >= 89
        ):
            source = ""
        save(item, event, "building", run=run_id)
        output(sha=item.sha, source=source)
    elif command == "observe":
        active(event, "staged", run_id)
        save(item, event, "observing")
    elif command == "guard":
        active(event, "observing", run_id)
    elif command == "block":
        if event.get("run") == run_id and event["state"] not in TERMINAL | {
            "ready",
            "paused",
        }:
            save(item, event, "blocked")
    else:
        from market import upload

        is_prod = command == "production"
        active(event, "observing" if is_prod else "building", run_id)
        upload(item, event, is_prod)

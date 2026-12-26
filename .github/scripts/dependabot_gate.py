"""Trusted workflow_run policy. Fail closed; no checkout of PR code or artifacts."""
import json
import os
import re
import urllib.error
import urllib.request

BOT = "dependabot[bot]"
BOT_ID = 49699333
ACTIONS_APP = 15368
JOBS = {"dependency-verify"}
SAFE = {"version-update:semver-patch", "version-update:semver-minor"}
WORKFLOW = ".github/workflows/dependency-ci.yml"
FILES = {"package-lock.json"}
BOT_EMAIL = "49699333+dependabot[bot]@users.noreply.github.com"
WEB_FLOW_ID = 19864447
WEB_FLOW_EMAIL = "noreply@github.com"
DEPENDABOT_SIGNOFF = "Signed-off-by: dependabot[bot] <support@github.com>"
RELEASE_VERSION = re.compile(r"^(0|[1-9][0-9]{0,9})\.(0|[1-9][0-9]{0,9})\.(0|[1-9][0-9]{0,9})$")
SHA = re.compile(r"^[0-9a-f]{40}$")

class ManualReview(Exception):
    pass


def require(condition, reason):
    if not condition:
        raise ManualReview(reason)


def bot(user):
    return user and user.get("login") == BOT and user.get("id") == BOT_ID


def sha(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{40}", value)


def oid(value):
    require(isinstance(value, str) and SHA.fullmatch(value), "Missing or malformed SHA")
    return value


def metadata(message):
    # The bot signs the full commit message. Parse only its canonical, flat
    # updated-dependencies block, not PR titles, body, labels or arbitrary YAML.
    require(len(message) <= 65536, "Oversized signed metadata")
    parts = message.rstrip("\n").split("\n---\n")
    require(len(parts) == 2, "No unambiguous signed metadata block")
    block, separator, trailer = parts[1].partition("\n...")
    require(separator and trailer in ("", "\n\n" + DEPENDABOT_SIGNOFF), "Unknown metadata trailer")
    lines = block.splitlines()
    require(lines and lines[0] == "updated-dependencies:", "Unknown metadata schema")
    deps = []
    current = None
    for line in lines[1:]:
        if not line.strip():
            continue
        m = re.fullmatch(r"- dependency-name: ([A-Za-z0-9@._/-]+)", line)
        if m:
            current = {"dependency-name": m.group(1)}
            deps.append(current)
            continue
        m = re.fullmatch(r"  ([a-z-]+): ([A-Za-z0-9@._/:+-]+)", line)
        require(m and current is not None, "Unsupported grouped metadata")
        key, value = m.groups()
        require(key in {"dependency-type", "update-type", "dependency-group", "dependency-group-name", "dependency-version"} and key not in current, "Ambiguous signed metadata field")
        if key == "dependency-version":
            require(RELEASE_VERSION.fullmatch(value), "Unsupported dependency version")
        current[key] = value
    require(deps and all(dep.get("update-type") in SAFE for dep in deps), "Major, missing or unsupported signed bump")
    require(len({dep["dependency-name"] for dep in deps}) == len(deps), "Duplicate dependency metadata")
    return deps


def verified_commit(entry):
    require(bot(entry.get("author")), "Non-Dependabot commit")
    committer = entry.get("committer") or {}
    require(committer.get("login") == "web-flow" and committer.get("id") == WEB_FLOW_ID, "Untrusted commit signer")
    commit = entry.get("commit", {})
    v = commit.get("verification", {})
    require(v.get("verified") is True and v.get("reason") == "valid", "Unsigned or unverified commit")
    payload = v.get("payload")
    msg = commit.get("message")
    require(isinstance(payload, str) and isinstance(msg, str) and "\n\n" in payload, "Missing signed message")
    headers, signed = payload.split("\n\n", 1)
    require(signed.rstrip("\n") == msg.rstrip("\n"), "Signed message mismatch")
    require(any(line.startswith("author ") and f"<{BOT_EMAIL}>" in line for line in headers.splitlines()), "Signed non-Dependabot identity")
    require(commit.get("author", {}).get("email") == BOT_EMAIL, "Metadata author mismatch")
    require(commit.get("committer", {}).get("email") == WEB_FLOW_EMAIL
            and any(re.fullmatch(r"committer GitHub <noreply@github\.com> [0-9]+ [+-][0-9]{4}", line)
                    for line in headers.splitlines()), "Signed GitHub committer mismatch")
    oid(entry.get("sha"))
    return metadata(msg)



def verify_files(files, expected):
    require(len(files) == expected and 0 < expected <= 100, "incomplete file list")
    for f in files:
        name = f.get("filename")
        require(name in FILES
                and f.get("status") == "modified" and not f.get("previous_filename"),
                "critical, native, uncovered, or non-dependency file")


def verify_protection(protection):
    status = protection.get("required_status_checks") or {}
    checks = status.get("checks") or []
    verified_names = {c.get("context") for c in checks if c.get("app_id") == ACTIONS_APP}
    # Enforced, up-to-date base checks are necessary because REST merge's
    # expected SHA guards only the PR head, not a concurrent target branch move.
    require(status.get("strict") is True and
            all(job in verified_names or "Dependency CI / " + job in verified_names
                for job in JOBS) and
            protection.get("enforce_admins", {}).get("enabled") is True,
            "strict GitHub Actions checks are not enforced on base")


def validate(api, repo, event):
    run = event["workflow_run"]
    require(event.get("action") == "completed", "not completed event")
    require(run.get("event") == "pull_request" and run.get("status") == "completed"
            and run.get("conclusion") == "success" and bot(run.get("actor"))
            and bot(run.get("triggering_actor")), "not successful Dependabot PR run")
    workflow = api("/actions/workflows/dependency-ci.yml")
    require(run.get("workflow_id") == workflow.get("id") and workflow.get("path") == WORKFLOW
            and workflow.get("name") == "Dependency CI"
            and workflow.get("state") == "active", "unexpected/disabled workflow")
    live_run = api(f"/actions/runs/{run['id']}")
    for field in ("id", "run_attempt", "workflow_id", "event", "status", "conclusion",
                  "head_sha", "head_branch", "pull_requests"):
        require(live_run.get(field) == run.get(field), "run changed")
    refs = run.get("pull_requests") or []
    require(len(refs) == 1, "ambiguous or missing PR association")
    ref = refs[0]
    number = ref["number"]
    require(isinstance(number, int) and number > 0, "invalid pull number")
    head, base = ref["head"]["sha"], ref["base"]["sha"]
    require(sha(head) and sha(base) and run["head_sha"] == head, "no exact head snapshot")
    pr = api(f"/pulls/{number}")
    require(bot(pr.get("user")) and pr.get("state") == "open" and pr.get("draft") is False
            and pr.get("merged") is False and pr.get("mergeable") is True
            and pr.get("mergeable_state") == "clean", "PR not eligible/clean")
    main = api("")
    default = main.get("default_branch")
    require(default == "main" and pr["base"]["ref"] == default
            and ref["base"]["ref"] == default
            and pr["head"]["ref"] == run["head_branch"] == ref["head"]["ref"]
            and pr["head"]["ref"].startswith("dependabot/npm_and_yarn/")
            and pr["head"]["repo"]["full_name"] == repo and pr["base"]["repo"]["full_name"] == repo
            and pr["head"]["sha"] == head and pr["base"]["sha"] == base,
            "PR head/base/source changed or unsupported ecosystem")
    require(ref["base"]["repo"]["id"] == main["id"] == ref["head"]["repo"]["id"],
            "snapshot repository mismatch")
    branch = api("/branches/main")
    require(branch.get("protected") is True and branch["commit"]["sha"] == base,
            "base moved or unprotected")
    verify_protection(api("/branches/main/protection"))
    jobs = api(f"/actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs?per_page=100")
    rows = jobs["jobs"]
    require(jobs.get("total_count") == len(rows) == len(JOBS)
            and {j.get("name") for j in rows} == JOBS, "missing/ambiguous required jobs")
    require(all(j.get("status") == "completed" and j.get("conclusion") == "success"
                and j.get("head_sha") == head and j.get("run_id") == run["id"]
                and j.get("run_attempt") == run["run_attempt"] for j in rows),
            "required jobs did not pass on exact run")
    commits = api(f"/pulls/{number}/commits?per_page=100")
    require(0 < len(commits) == pr.get("commits") <= 100 and commits[-1].get("sha") == head,
            "incomplete signed commit list")
    # Only a single linear series from tested base, no hidden merge parents.
    parent = base
    for commit in commits:
        require(sha(commit.get("sha")) and [p.get("sha") for p in commit.get("parents", [])] == [parent],
                "commit not on exact tested base")
        verified_commit(commit)
        parent = commit["sha"]
    verify_files(api(f"/pulls/{number}/files?per_page=100"), pr["changed_files"])
    merge_sha = pr.get("merge_commit_sha")
    require(sha(merge_sha), "no synthetic merge commit")
    merge = api(f"/git/commits/{merge_sha}")
    require([p.get("sha") for p in merge.get("parents", [])] == [base, head],
            "synthetic merge parents differ")
    # Last checks. Protection's strict required checks enforce base movement at merge time.
    current = api(f"/pulls/{number}")
    require(current["head"]["sha"] == head and current["base"]["sha"] == base
            and current.get("state") == "open" and current.get("mergeable_state") == "clean"
            and current.get("draft") is False and bot(current.get("user")), "PR changed")
    require(api("/branches/main")["commit"]["sha"] == base, "base moved")
    verify_protection(api("/branches/main/protection"))
    return number, head


def api_stage(path, method):
    """Fixed safe names only. Never render URL paths, request or response data."""
    exact = {
        ("GET", ""): "repository",
        ("GET", "/actions/workflows/dependency-ci.yml"): "workflow",
        ("GET", "/branches/main"): "base",
        ("GET", "/branches/main/protection"): "base-protection",
    }
    if (method, path) in exact:
        return exact[method, path]
    patterns = (
        ("GET", r"/actions/runs/[0-9]+", "run"),
        ("GET", r"/actions/runs/[0-9]+/attempts/[0-9]+/jobs\?per_page=100", "jobs"),
        ("GET", r"/pulls/[0-9]+", "pull-request"),
        ("GET", r"/pulls/[0-9]+/commits\?per_page=100", "commits"),
        ("GET", r"/pulls/[0-9]+/files\?per_page=100", "files"),
        ("GET", r"/git/commits/[0-9a-f]{40}", "merge-snapshot"),
        ("POST", r"/pulls/[0-9]+/reviews", "review"),
        ("PUT", r"/pulls/[0-9]+/merge", "merge"),
    )
    for verb, pattern, stage in patterns:
        if method == verb and re.fullmatch(pattern, path):
            return stage
    return "unknown"


def github_api(repo, token, path, method="GET", data=None):
    stage = api_stage(path, method)
    try:
        request = urllib.request.Request("https://api.github.com/repos/" + repo + path,
            data=None if data is None else json.dumps(data).encode(), method=method,
            headers={"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "engineer-maxxing-dependabot-ci-gate"})
        with urllib.request.urlopen(request, timeout=25) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        # Do not print URL, headers, API payload, token or untrusted error text.
        status = error.code if type(error.code) is int and 100 <= error.code <= 599 else "unknown"
        print(f"GitHub API failure: {stage}; HTTP {status}")
        error.close()
        raise
    except Exception:
        print(f"GitHub API failure: {stage}; unavailable or malformed")
        raise


def main():
    require(os.environ.get("GITHUB_REPOSITORY") == "Monzingo89/engineer-maxxing", "unexpected repository")
    repo = os.environ["GITHUB_REPOSITORY"]
    token = os.environ["GH_TOKEN"]
    def api(path, method="GET", data=None):
        return github_api(repo, token, path, method, data)
    with open(os.environ["GITHUB_EVENT_PATH"]) as stream:
        event = json.load(stream)
    number, head = validate(api, repo, event)
    review = api(f"/pulls/{number}/reviews", "POST", {"commit_id": head, "event": "APPROVE", "body": "Verified signed patch/minor dependency-only update; required CI passed for this exact revision."})
    require(review.get("state") == "APPROVED" and review.get("commit_id") == head, "approval was not recorded")
    require(validate(api, repo, event) == (number, head), "PR changed after review")
    result = api(f"/pulls/{number}/merge", "PUT", {"sha": head, "merge_method": "squash"})
    require(result.get("merged") is True, "GitHub declined atomic merge")
    print("Safe dependency update merged after exact CI")


if __name__ == "__main__":
    try:
        main()
    except ManualReview as error:
        print("Manual review required:", error)
    except Exception:
        # Fail closed on API failures, malformed or missing metadata; never print
        # exception payloads that may contain untrusted PR data.
        print("Manual review required: verification unavailable or malformed")
        raise SystemExit(1)

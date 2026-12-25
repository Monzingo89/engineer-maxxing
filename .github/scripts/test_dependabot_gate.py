import copy
import unittest
from dependabot_gate import validate, ManualReview

HEAD = "1" * 40
BASE = "2" * 40
MERGE = "3" * 40
REPO = "Monzingo89/engineer-maxxing"
BOT = {"id":49699333,"login":"dependabot[bot]"}
NAME = "dependabot/npm_and_yarn/apps/pixels/deps"
META = """Bump dependencies

---
updated-dependencies:
- dependency-name: vite
  dependency-type: direct:production
  update-type: version-update:semver-minor
  dependency-group: routine-minor-patch
- dependency-name: typescript
  dependency-type: direct:development
  update-type: version-update:semver-patch
...
"""


def fixtures():
    r = {"id": 1, "full_name":REPO}
    ref = {"number":42,"head":{"sha":HEAD,"ref":NAME,"repo":r},"base":{"sha":BASE,"ref":"main","repo":r}}
    run = {"id":100,"run_attempt":1,"workflow_id":101,"event":"pull_request","status":"completed",
           "conclusion":"success","actor":BOT,"triggering_actor":BOT,"head_sha":HEAD,
           "head_branch":NAME,"pull_requests":[ref]}
    pr = {"head":ref["head"],"base":ref["base"],"user":BOT,"state":"open","draft":False,
          "merged":False,"mergeable":True,"mergeable_state":"clean","commits":1,
          "changed_files":1,"merge_commit_sha":MERGE}
    jobs = [{"name":name,"status":"completed","conclusion":"success","head_sha":HEAD,
             "run_id":100,"run_attempt":1} for name in ("dependency-verify",)]
    commit = {"sha":HEAD,"author":BOT,"committer":{"login":"web-flow","id":19864447},"parents":[{"sha":BASE}],
              "commit":{"message":META,"author":{"email":"49699333+dependabot[bot]@users.noreply.github.com"},"committer":{"email":"noreply@github.com"},"verification":{"verified":True,"reason":"valid","payload":"author dependabot[bot] <49699333+dependabot[bot]@users.noreply.github.com> 1234567890 +0000\ncommitter GitHub <noreply@github.com> 1234567890 +0000\n\n"+META}}}
    checks = [{"context":name,"app_id":15368} for name in ("dependency-verify",)]
    data = {"":{**r,"default_branch":"main"},
            "/actions/workflows/dependency-ci.yml":{"id":101,"name":"Dependency CI",
                "state":"active","path":".github/workflows/dependency-ci.yml"},
            "/actions/runs/100":run,
            "/pulls/42":pr,
            "/branches/main":{"protected":True,"commit":{"sha":BASE}},
            "/branches/main/protection":{"required_status_checks":{"strict":True,"checks":checks},
                                           "enforce_admins":{"enabled":True}},
            "/actions/runs/100/attempts/1/jobs?per_page=100":{"jobs":jobs,"total_count":1},
            "/pulls/42/commits?per_page=100":[commit],
            "/pulls/42/files?per_page=100":[{"filename":"package-lock.json","status":"modified"}],
            f"/git/commits/{MERGE}":{"parents":[{"sha":BASE},{"sha":HEAD}]}}
    return copy.deepcopy(data), {"action":"completed","workflow_run":copy.deepcopy(run)}


class PolicyTests(unittest.TestCase):
    def test_exact_run_and_group(self):
        data,event=fixtures()
        self.assertEqual(validate(data.__getitem__, REPO,event),(42,HEAD))
    def denied(self, mutate):
        data,event=fixtures()
        mutate(data,event)
        with self.assertRaises(ManualReview):
            validate(data.__getitem__,REPO,event)
    def test_wrong_event_and_missing_run_association(self):
        self.denied(lambda d,e:e["workflow_run"].update(event="workflow_dispatch"))
        self.denied(lambda d,e:e["workflow_run"].update(pull_requests=[]))
    def test_failed_skipped_stale_or_mismatched_jobs(self):
        for field,value in [("conclusion","skipped"),("conclusion","failure"),("head_sha",BASE),("run_attempt",2)]:
            self.denied(lambda d,e:d["/actions/runs/100/attempts/1/jobs?per_page=100"]["jobs"][0].update({field:value}))
    def test_unprotected_weak_protection_or_moved_base(self):
        self.denied(lambda d,e:d["/branches/main"].update(protected=False))
        self.denied(lambda d,e:d["/branches/main"]["commit"].update(sha=HEAD))
        self.denied(lambda d,e:d["/branches/main/protection"]["required_status_checks"].update(strict=False))
        self.denied(lambda d,e:d["/branches/main/protection"]["required_status_checks"]["checks"][0].update(app_id=1))
    def test_unverified_and_major_group(self):
        key="/pulls/42/commits?per_page=100"
        self.denied(lambda d,e:d[key][0]["commit"]["verification"].update(verified=False))
        self.denied(lambda d,e:d[key][0]["commit"].update(message=META.replace("semver-patch","semver-major")))
        self.denied(lambda d,e:d[key][0]["commit"].update(message=META.replace("  update-type: version-update:semver-patch\n","")))
        self.denied(lambda d,e:d[key][0].update(author={"id":1,"login":"test"}))
    def test_critical_unknown_and_non_dependency_paths(self):
        for path in ("package.json","apps/vcv/api/package.json","src/uv.lock",
                     ".github/workflows/test.yml","apps/ai-storytime/apps/mobile/ios/App/Podfile.lock",
                     "frontend/package.json","apps/pixels/src/main.ts"):
            self.denied(lambda d,e:d["/pulls/42/files?per_page=100"][0].update(filename=path))
    def test_base_changed_after_first_check(self):
        data,event=fixtures()
        calls=0
        def api(key):
            nonlocal calls
            if key == "/branches/main":
                calls+=1
                if calls == 2:
                    return {"protected":True,"commit":{"sha":HEAD}}
            return data[key]
        with self.assertRaises(ManualReview):
            validate(api,REPO,event)


if __name__=="__main__":
    unittest.main()

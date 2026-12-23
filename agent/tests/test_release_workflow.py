import os
import re

import pytest

yaml = pytest.importorskip("yaml")

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PATH = os.path.join(ROOT, ".github", "workflows", "release-agent.yml")
TEXT = open(PATH, encoding="utf-8").read()
WF = yaml.safe_load(TEXT)
TRIGGERS = WF.get(True, WF.get("on"))  # PyYAML parses a bare `on` key as boolean True


def test_triggers_are_tag_push_and_plain_dispatch():
    assert set(TRIGGERS) == {"push", "workflow_dispatch"}
    assert TRIGGERS["push"] == {"tags": ["v*"]}
    assert not (TRIGGERS["workflow_dispatch"] or {}).get("inputs")


def test_every_job_guards_the_ref():
    for name, job in WF["jobs"].items():
        guarded = "startswith(github.ref, 'refs/tags/v')" in str(job.get("if", "")).lower().replace(" ", " ")
        first = job["steps"][0]
        step_guard = "refs/tags/v*" in first.get("run", "")
        assert step_guard, "%s: first step must be the ref guard" % name
        if name != "build":
            assert guarded, "%s: needs a job-level if on the ref" % name


def test_secret_only_as_step_env_on_the_sign_step():
    hits = [m.start() for m in re.finditer(r"secrets\.PFH_UPDATE_SIGNING_KEY", TEXT)]
    assert len(hits) == 1
    for name, job in WF["jobs"].items():
        assert "PFH_UPDATE_SIGNING_KEY" not in (job.get("env") or {})
        for st in job["steps"]:
            if "PFH_UPDATE_SIGNING_KEY" in (st.get("env") or {}):
                assert name == "sign" and "sign-wheel.py" in st["run"]
    assert "PFH_UPDATE_SIGNING_KEY" not in str(WF.get("env"))


def test_only_upload_job_can_write_and_sign_installs_before_secret():
    for name, job in WF["jobs"].items():
        w = (job.get("permissions") or {}).get("contents")
        assert (w == "write") == (name == "upload"), name
    steps = WF["jobs"]["sign"]["steps"]
    idx = [i for i, st in enumerate(steps) if "PFH_UPDATE_SIGNING_KEY" in (st.get("env") or {})]
    assert len(idx) == 1
    for st in steps[idx[0]:]:
        assert "pip install" not in st.get("run", "")
    assert WF["jobs"]["sign"]["environment"] == "release"


def test_actions_pinned_to_sha():
    for m in re.finditer(r"uses:\s*(\S+)@(\S+)", TEXT):
        assert re.fullmatch(r"[0-9a-f]{40}", m.group(2)), m.group(0)

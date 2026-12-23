#!/usr/bin/env python3
"""
Behavioural tests for the three ROSA deletion wait loops.

WHY THIS EXISTS
---------------
These loops are shell embedded in YAML, so the usual gates see almost nothing:
yamllint checks the YAML, ansible-lint checks task style, and
`ansible-playbook --syntax-check` does not even load an include_tasks file.
Nothing executed the shell, so a loop could be syntactically perfect and still
never terminate, never detect a stuck resource, or ignore its timeout.

These tests extract each loop's shell body and actually run it against a stub
`oc` on PATH, asserting the three behaviours that matter:

    resource already gone  -> exit 0 immediately
    resource stuck         -> exit 1 early, with #AGENT_CONTEXT
    resource still working -> exit 1 at the configured TIMEOUT, not before

The third is the regression guard for a real defect: an earlier revision
derived its retry count as `timeout / 10`, which assumed a constant 10s sleep.
When exponential backoff (1s..30s) was added, that count stopped corresponding
to elapsed time — a 300s timeout expired after 40s and a 3600s one ran 8420s.
The loops are deadline-based so TIMEOUT means wall-clock seconds.
"""

import os
import shutil
import subprocess
import tempfile
import textwrap
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

BASE_DIR = Path(__file__).parent.parent
DELETION_TASKS = BASE_DIR / "tasks" / "delete_rosa_hcp_resources.yml"

# (task name prefix, resource kind, name env var)
LOOPS = [
    ("Wait for ROSAControlPlane", "rosacontrolplane", "CLUSTER_NAME"),
    ("Wait for ROSANetwork", "rosanetwork", "NETWORK_NAME"),
    ("Wait for ROSARoleConfig", "rosaroleconfig", "ROLE_CONFIG_NAME"),
]

# Skip when jq is absent on a developer machine, but never in CI: a CI image
# without jq would otherwise skip these tests while the loops silently lose stuck
# detection, which is exactly what the tests exist to catch.
needs_jq = pytest.mark.skipif(
    shutil.which("jq") is None and not os.environ.get("CI"),
    reason="jq is required by the wait loops",
)

# Tools the wait loops call besides oc/aws (stubbed) and jq. Used to build a PATH
# that has everything except jq.
TOOLS_WITHOUT_JQ = ("date", "sleep", "tee", "grep", "python3", "cat")


def _loop_body(name_prefix):
    for task in yaml.safe_load(DELETION_TASKS.read_text(encoding="utf-8")) or []:
        if isinstance(task, dict) and task.get("name", "").startswith(name_prefix):
            shell = task.get("ansible.builtin.shell")
            return shell["cmd"] if isinstance(shell, dict) else shell
    raise AssertionError(f"no task found starting with {name_prefix!r}")


def _run(body, stub_oc, env_extra, timeout_s=90, shell="sh", no_jq=False):
    """Run a loop body with a stubbed `oc` on PATH. Returns (rc, output, secs).

    no_jq=True replaces PATH with only the stubs plus symlinks to the other tools
    the loops need, so `jq` is genuinely absent whatever the host has installed.
    """
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        bindir = tmp / "bin"
        bindir.mkdir()
        oc = bindir / "oc"
        oc.write_text(textwrap.dedent(stub_oc))
        oc.chmod(0o755)
        # `aws` is only reached on the ROSANetwork CF-recovery path; stub it so a
        # machine without the AWS CLI behaves the same as one with it.
        aws = bindir / "aws"
        aws.write_text('#!/bin/sh\n[ -n "$AWS_CALLS_FILE" ] && echo "$@" >> "$AWS_CALLS_FILE"\necho GONE\nexit 0\n')
        aws.chmod(0o755)

        script = tmp / "loop.sh"
        script.write_text(body)

        env = dict(os.environ)
        if no_jq:
            shell = shutil.which(shell)  # resolve before PATH is replaced
            for tool in TOOLS_WITHOUT_JQ:
                found = shutil.which(tool)
                if found:
                    (bindir / tool).symlink_to(found)
            env["PATH"] = str(bindir)
        else:
            env["PATH"] = f"{bindir}:{env['PATH']}"
        env.update(
            {
                "LOGFILE": str(tmp / "log.txt"),
                "CLUSTER_NAME": "c1",
                "NETWORK_NAME": "n1",
                "ROLE_CONFIG_NAME": "r1",
                "NAMESPACE": "ns",
                "STACK_NAME": "stack",
                "REGION": "us-west-2",
                "STUCK_AFTER": "1200",
                "CF_CHECK_INTERVAL": "30",
            }
        )
        env.update(env_extra)

        start = datetime.now()
        proc = subprocess.run(
            [shell, str(script)],
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
        secs = (datetime.now() - start).total_seconds()
        return proc.returncode, proc.stdout + proc.stderr, secs


@pytest.mark.parametrize("prefix,kind,_name", LOOPS)
def test_exits_zero_when_resource_already_gone(prefix, kind, _name):
    rc, out, secs = _run(
        _loop_body(prefix),
        f"""\
        #!/bin/sh
        echo 'Error from server (NotFound): {kind} "x" not found' >&2
        exit 1
        """,
        {"TIMEOUT": "30"},
    )
    assert rc == 0, f"expected success when the resource is gone, got {rc}\n{out}"
    assert secs < 10, f"should exit immediately, took {secs:.1f}s"
    assert "deleted successfully" in out
    assert "jq not found" not in out, "warned about jq although it is installed"


@pytest.mark.parametrize("prefix,kind,_name", LOOPS)
def test_warns_when_jq_is_missing_so_stuck_detection_is_not_skipped_silently(
    prefix, kind, _name
):
    """Without jq the deletionTimestamp is never read and stuck detection is off.
    That must be visible in the log, not a silent fall-back to the full timeout."""
    rc, out, secs = _run(
        _loop_body(prefix),
        f"""\
        #!/bin/sh
        echo 'Error from server (NotFound): {kind} "x" not found' >&2
        exit 1
        """,
        {"TIMEOUT": "30"},
        no_jq=True,
    )
    assert rc == 0, f"expected the loop to still work without jq, got {rc}\n{out}"
    assert "jq not found" in out, f"no warning that stuck detection is disabled\n{out}"
    assert "stuck-resource detection is disabled" in out


@needs_jq
@pytest.mark.parametrize("prefix,kind,_name", LOOPS)
def test_detects_a_stuck_resource_and_exits_early(prefix, kind, _name):
    """An old deletionTimestamp must trip stuck detection well before TIMEOUT."""
    rc, out, secs = _run(
        _loop_body(prefix),
        """\
        #!/bin/sh
        echo '{"metadata":{"name":"x","deletionTimestamp":"2020-01-01T00:00:00Z","finalizers":["x"]}}'
        exit 0
        """,
        {"TIMEOUT": "60", "CF_CHECK_INTERVAL": "9999"},
    )
    assert rc == 1, f"expected failure for a stuck resource, got {rc}\n{out}"
    assert secs < 30, f"should exit early, not run the full 60s (took {secs:.1f}s)"
    assert "status=stuck_deleting" in out, f"missing agent context:\n{out}"


@needs_jq
@pytest.mark.parametrize("prefix,kind,_name", LOOPS)
def test_honours_the_configured_timeout(prefix, kind, _name):
    """
    A resource that is deleting normally (recent timestamp, with its finalizer) must
    run until TIMEOUT — not stop early because a retry count ran out.
    """
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    budget = 6
    rc, out, secs = _run(
        _loop_body(prefix),
        f"""\
        #!/bin/sh
        echo '{{"metadata":{{"name":"x","deletionTimestamp":"{now}","finalizers":["x"]}}}}'
        exit 0
        """,
        {"TIMEOUT": str(budget), "CF_CHECK_INTERVAL": "9999"},
    )
    assert rc == 1, f"expected timeout failure, got {rc}\n{out}"
    assert budget - 1 <= secs <= budget + 4, (
        f"expected to run ~{budget}s (the configured TIMEOUT), ran {secs:.1f}s.\n"
        "A large undershoot means the loop is bounded by an iteration count "
        "rather than a wall-clock deadline.\n" + out
    )
    assert "Timed out" in out


@needs_jq
@pytest.mark.parametrize("prefix,kind,_name", LOOPS)
def test_a_normal_deletion_with_a_finalizer_is_not_called_stuck(prefix, kind, _name):
    """
    Regression guard. An object with a deletionTimestamp exists only because a
    finalizer is still on it, so "has a finalizer and has been deleting for N
    minutes" is true of every healthy deletion. An earlier revision aborted any
    deletion older than 5 minutes on that basis. A deletion well past 5 minutes
    but under STUCK_AFTER must keep waiting until TIMEOUT.
    """
    ten_minutes_ago = datetime.fromtimestamp(
        datetime.now(timezone.utc).timestamp() - 600, timezone.utc
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    rc, out, secs = _run(
        _loop_body(prefix),
        f"""\
        #!/bin/sh
        echo '{{"metadata":{{"name":"x","deletionTimestamp":"{ten_minutes_ago}","finalizers":["x"]}}}}'
        exit 0
        """,
        {"TIMEOUT": "4", "STUCK_AFTER": "1200", "CF_CHECK_INTERVAL": "9999"},
    )
    assert "stuck" not in out, f"a healthy deletion was called stuck:\n{out}"
    assert "Timed out" in out, f"expected to run to the timeout:\n{out}"
    assert secs >= 3, f"exited after {secs:.1f}s, well before the 4s TIMEOUT\n{out}"


@pytest.mark.parametrize("prefix,kind,_name", LOOPS)
def test_retry_line_matches_the_agent_known_issue_patterns(prefix, kind, _name):
    """The monitoring agent finds stuck deletions by matching known_issues.json
    against `FAILED - RETRYING ... <kind> ... delet...`; keep emitting that."""
    import json
    import re

    patterns = [
        p["pattern"]
        for p in json.loads(
            (BASE_DIR / "agents" / "knowledge_base" / "known_issues.json").read_text()
        )["patterns"]
        if kind in p["pattern"].lower()
    ]
    assert patterns, f"no known_issues pattern mentions {kind}"
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    _, out, _ = _run(
        _loop_body(prefix),
        f"""\
        #!/bin/sh
        echo '{{"metadata":{{"name":"x","deletionTimestamp":"{now}","finalizers":["x"]}}}}'
        exit 0
        """,
        {"TIMEOUT": "3", "CF_CHECK_INTERVAL": "9999"},
    )
    assert any(
        re.search(p, out, re.IGNORECASE) for p in patterns
    ), f"no known_issues pattern for {kind} matches the loop's output:\n{out}"


def test_cloudformation_probe_waits_for_the_first_interval():
    """The probe is paced by CF_CHECK_INTERVAL from the start of the wait. It must
    not fire on the first iteration, before the controller has begun the teardown."""
    with tempfile.TemporaryDirectory() as tmp:
        calls = Path(tmp) / "aws_calls"
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        _run(
            _loop_body("Wait for ROSANetwork"),
            f"""\
            #!/bin/sh
            echo '{{"metadata":{{"name":"x","deletionTimestamp":"{now}","finalizers":["x"]}}}}'
            exit 0
            """,
            {"TIMEOUT": "4", "CF_CHECK_INTERVAL": "30", "AWS_CALLS_FILE": str(calls)},
        )
        assert not calls.exists(), (
            "aws was called within the first CF_CHECK_INTERVAL:\n" + calls.read_text()
        )


@needs_jq
@pytest.mark.skipif(shutil.which("dash") is None, reason="dash is required")
@pytest.mark.parametrize("prefix,kind,_name", LOOPS)
def test_stuck_detection_survives_backslashes_under_dash(prefix, kind, _name):
    """Ansible runs these under /bin/sh, which is dash on Debian/Ubuntu. dash's
    echo turns a literal \\n in a condition message into a newline, which breaks
    the JSON and silently disables stuck detection, so the loops must use printf."""
    rc, out, secs = _run(
        _loop_body(prefix),
        """\
        #!/bin/sh
        printf '%s\\n' '{"metadata":{"name":"x","deletionTimestamp":"2020-01-01T00:00:00Z","finalizers":["x"]},"status":{"message":"line one\\nline two"}}'
        exit 0
        """,
        {"TIMEOUT": "60", "CF_CHECK_INTERVAL": "9999"},
        shell="dash",
    )
    assert rc == 1 and "status=stuck_deleting" in out, (
        f"stuck detection did not fire under dash (rc={rc}):\n{out}"
    )

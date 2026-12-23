#!/usr/bin/env python3
"""
Tests that deletion timeout variables are wired up in both directions.

WHY THIS EXISTS
---------------
tasks/delete_rosa_hcp_resources.yml computed its retry counts from
per-resource timeouts:

    RETRIES: "{{ (rosanetwork_timeout | default(deletion_timeout) | int / 10) | int }}"

...but nothing in the repo ever *set* rosanetwork_timeout, so the
`| default(deletion_timeout)` fallback always won and every resource waited the
full 60-minute global timeout — including ROSANetwork, which normally finishes
in 2-5 minutes. The feature was present as plumbing with no values in it, and
nothing failed, so it went unnoticed.

These tests enforce symmetry in both directions:

  read  -> set    every timeout a task reads must be defined (no inert plumbing)
  set   -> read   every timeout the playbook defines must be read (no dead vars)

The second direction matters too: `rosacontrolplane_final_check_retries` was
proposed alongside these values, but nothing consumes it (the final-check task
hardcodes `seq 1 18`), so defining it would have created dead state.
"""

import re
from pathlib import Path

import yaml

BASE_DIR = Path(__file__).parent.parent
DELETION_TASKS = BASE_DIR / "tasks" / "delete_rosa_hcp_resources.yml"
DELETION_PLAYBOOK = BASE_DIR / "playbooks" / "delete_rosa_hcp_cluster.yml"

GLOBAL_FALLBACK = "deletion_timeout"


def _playbook_vars():
    with open(DELETION_PLAYBOOK, encoding="utf-8") as handle:
        plays = yaml.safe_load(handle)
    assert plays, "deletion playbook did not parse"
    return plays[0].get("vars", {}) or {}


def _timeouts_read_by_tasks():
    """Timeout variable names referenced in the deletion tasks file."""
    text = DELETION_TASKS.read_text(encoding="utf-8")
    return set(re.findall(r"\b([a-z][a-z0-9_]*_timeout)\b", text))


def _timeouts_defined_in_playbook():
    return {k for k in _playbook_vars() if k.endswith("_timeout")}


def test_every_timeout_read_by_tasks_is_defined():
    """No inert plumbing: a timeout the tasks read must have a value."""
    read = _timeouts_read_by_tasks()
    defined = _timeouts_defined_in_playbook()
    missing = sorted(read - defined)
    assert not missing, (
        "these timeouts are read by tasks/delete_rosa_hcp_resources.yml but never "
        f"defined, so they silently fall back to {GLOBAL_FALLBACK}: {missing}"
    )


def test_every_timeout_defined_is_actually_read():
    """No dead vars: a timeout defined in the playbook must be consumed."""
    read = _timeouts_read_by_tasks()
    defined = _timeouts_defined_in_playbook()
    unused = sorted(defined - read)
    assert not unused, (
        "these timeouts are defined in the playbook but never read by "
        f"tasks/delete_rosa_hcp_resources.yml — dead state: {unused}"
    )


def test_per_resource_timeouts_are_positive_ints():
    for name, value in _playbook_vars().items():
        if name.endswith("_timeout"):
            assert isinstance(value, int), f"{name} should be an int, got {value!r}"
            assert value > 0, f"{name} must be positive, got {value}"


def test_per_resource_timeouts_do_not_exceed_the_global_timeout():
    """
    A per-resource timeout longer than the global one is almost certainly a
    mistake: the point of these values is to fail faster than the 60-minute
    fallback, not slower.
    """
    variables = _playbook_vars()
    global_timeout = variables.get(GLOBAL_FALLBACK)
    assert global_timeout, f"{GLOBAL_FALLBACK} is not defined in the playbook"

    for name, value in variables.items():
        if name.endswith("_timeout") and name != GLOBAL_FALLBACK:
            assert value <= global_timeout, (
                f"{name}={value} exceeds {GLOBAL_FALLBACK}={global_timeout}, so it "
                "can never take effect"
            )


def test_each_wait_loop_gets_its_own_timeout():
    """
    Each wait loop must receive its own timeout, otherwise changing the value
    has no effect.
    """
    text = DELETION_TASKS.read_text(encoding="utf-8")
    for resource in ("rosacontrolplane", "rosanetwork", "rosaroleconfig"):
        pattern = rf"TIMEOUT:.*{resource}_timeout"
        assert re.search(pattern, text), (
            f"no TIMEOUT expression derives from {resource}_timeout — the wait "
            "loop is probably using a hardcoded budget"
        )


def test_wait_loops_are_deadline_based_not_iteration_based():
    """
    The wait loops must bound themselves by wall-clock deadline, not by a retry
    count derived as timeout/10.

    That derivation assumed a fixed 10s sleep. Once exponential backoff was
    added (1s..30s) the retry count no longer corresponded to elapsed time: a
    300s timeout expired after 40s, and a 3600s one ran for 8420s. Deriving a
    count from a timeout is only safe if the sleep interval is constant, so the
    loops take a TIMEOUT and compute a DEADLINE instead.
    """
    tasks = yaml.safe_load(DELETION_TASKS.read_text(encoding="utf-8"))
    checked = 0
    for task in tasks or []:
        name = task.get("name", "") if isinstance(task, dict) else ""
        if not name.startswith("Wait for ROSA"):
            continue
        checked += 1
        shell = task.get("ansible.builtin.shell")
        body = shell["cmd"] if isinstance(shell, dict) else shell

        assert "DEADLINE=" in body, f"{name}: no DEADLINE — loop is not time-bounded"
        assert re.search(r"while\s+\[", body), f"{name}: expected a while loop"
        assert not re.search(r"for\s+i\s+in\s+\$\(seq\s+1\s+\$RETRIES\)", body), (
            f"{name}: still iterates a RETRIES count derived from the timeout"
        )

    assert checked == 3, f"expected 3 ROSA wait loops, found {checked}"


def test_backoff_uses_posix_arithmetic():
    """
    `**` is a bash extension. These run under /bin/sh, which is dash on most
    CI images, where `$((2 ** n))` is a syntax error. Use `$((1 << n))`.
    """
    text = DELETION_TASKS.read_text(encoding="utf-8")
    # Match `**` only inside an arithmetic expansion, so prose mentioning it
    # (including the comment that warns against it) does not trip the test.
    offenders = re.findall(r"\$\(\([^)]*\*\*[^)]*\)\)", text)
    assert not offenders, (
        f"found `**` exponentiation in arithmetic: {offenders} — not valid "
        "POSIX sh, use `1 << n` instead"
    )


# ---------------------------------------------------------------------------
# stuck_after must stay reachable and consistent
# ---------------------------------------------------------------------------

def test_stuck_after_is_below_the_timeout_and_matches_the_task_defaults():
    """
    The stuck rule only fires while the wait loop is still running, so each
    *_stuck_after has to be below its *_timeout, or it can never trigger. The
    playbook values and the `| default(...)` fallbacks in the task file must
    agree, so running the tasks standalone behaves the same as via the playbook.
    """
    root = Path(__file__).parent.parent
    play = yaml.safe_load((root / "playbooks" / "delete_rosa_hcp_cluster.yml").read_text())
    play_vars = play[0]["vars"]
    tasks = (root / "tasks" / "delete_rosa_hcp_resources.yml").read_text()

    for resource in ("rosacontrolplane", "rosanetwork", "rosaroleconfig"):
        timeout = play_vars[f"{resource}_timeout"]
        stuck = play_vars[f"{resource}_stuck_after"]
        assert stuck < timeout, (
            f"{resource}_stuck_after ({stuck}s) must be below {resource}_timeout "
            f"({timeout}s) or stuck detection can never fire"
        )
        match = re.search(rf"{resource}_stuck_after \| default\((\d+)\)", tasks)
        assert match, f"no default for {resource}_stuck_after in the task file"
        assert int(match.group(1)) == stuck, (
            f"{resource}_stuck_after default in the task file ({match.group(1)}) "
            f"differs from the playbook ({stuck})"
        )

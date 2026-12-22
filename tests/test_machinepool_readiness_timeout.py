#!/usr/bin/env python3
"""
Tests for the ROSAMachinePool readiness timeout wiring.

WHY THIS EXISTS
---------------
The readiness wait used to hardcode `retries: 60` / `delay: 30`, so the only
way to wait longer than 30 minutes was to edit the playbook. It now derives
both from machine_pool_readiness_timeout_minutes and
machine_pool_readiness_poll_interval, overridable with -e.

The risk in a derived retries/delay pair is that it silently stops matching the
stated budget — the same failure mode the deletion wait loops hit, where a
retry count derived as timeout/10 stopped tracking wall-clock once the sleep
interval changed. Here the sleep is constant (`delay`), so a count is safe, but
only if it is actually computed from the two variables rather than drifting
back to a literal.

These tests pin: the variables exist, the wait derives from them, the default
budget is unchanged, and the failure message tells the operator how to extend
it.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

BASE_DIR = Path(__file__).parent.parent
PLAYBOOK = BASE_DIR / "playbooks" / "add_rosa_machine_pool.yml"

TIMEOUT_VAR = "machine_pool_readiness_timeout_minutes"
INTERVAL_VAR = "machine_pool_readiness_poll_interval"


def _play():
    plays = yaml.safe_load(PLAYBOOK.read_text(encoding="utf-8"))
    assert plays, "add_rosa_machine_pool.yml did not parse"
    return plays[0]


def _vars():
    return _play().get("vars", {}) or {}


READINESS_TASK_NAME = "Wait for ROSAMachinePool to become ready"


def _task(name):
    for task in _play().get("tasks", []) or []:
        if isinstance(task, dict) and task.get("name") == name:
            return task
    raise AssertionError(f"no task named {name!r} in add_rosa_machine_pool.yml")


def _readiness_task():
    """The task that waits for the pool to report ready."""
    task = _task(READINESS_TASK_NAME)
    assert "until" in task, f"{READINESS_TASK_NAME!r} no longer has an `until:` loop"
    return task


@pytest.mark.parametrize("name", [TIMEOUT_VAR, INTERVAL_VAR])
def test_readiness_vars_are_defined(name):
    assert name in _vars(), f"{name} is not defined in the playbook vars"


@pytest.mark.parametrize("name", [TIMEOUT_VAR, INTERVAL_VAR])
def test_readiness_vars_are_positive_ints(name):
    value = _vars().get(name)
    assert type(value) is int, f"{name} should be an int, got {value!r}"
    assert value > 0, f"{name} must be positive, got {value}"


def test_poll_interval_does_not_exceed_the_total_budget():
    """The validation task allows interval <= budget (one retry); the defaults
    must satisfy the same rule."""
    variables = _vars()
    total_seconds = variables[TIMEOUT_VAR] * 60
    assert variables[INTERVAL_VAR] <= total_seconds, (
        f"{INTERVAL_VAR}={variables[INTERVAL_VAR]}s exceeds the "
        f"{total_seconds}s budget from {TIMEOUT_VAR}"
    )


def test_wait_derives_retries_and_delay_from_the_vars():
    """Both must be templated, or changing the variables has no effect."""
    task = _readiness_task()
    retries, delay = str(task.get("retries", "")), str(task.get("delay", ""))

    assert TIMEOUT_VAR in retries and INTERVAL_VAR in retries, (
        f"`retries` does not derive from {TIMEOUT_VAR}/{INTERVAL_VAR}: {retries!r}"
    )
    assert INTERVAL_VAR in delay, (
        f"`delay` does not derive from {INTERVAL_VAR}: {delay!r}"
    )
    for field, value in (("retries", retries), ("delay", delay)):
        assert not re.fullmatch(r"\s*\d+\s*", value), (
            f"`{field}` is a hardcoded literal ({value!r}); it should be derived"
        )


def test_default_budget_is_unchanged_at_thirty_minutes():
    """
    The derivation must reproduce the previous hardcoded 60 retries x 30s, so
    introducing the variables did not quietly change behaviour for anyone who
    does not override them.
    """
    variables = _vars()
    expected_retries = (variables[TIMEOUT_VAR] * 60) // variables[INTERVAL_VAR]
    assert expected_retries == 60, (
        f"default works out to {expected_retries} retries, expected 60 "
        "(30 minutes at a 30s poll interval)"
    )
    assert variables[INTERVAL_VAR] == 30


def test_failure_message_reports_the_configured_budget_and_the_override():
    """
    The old message said "within 30 minutes" as a literal, which would lie once
    the value became configurable.
    """
    text = PLAYBOOK.read_text(encoding="utf-8")
    assert "did not become ready within" in text, "readiness failure message is missing"
    assert re.search(r"did not become ready within \{\{\s*" + TIMEOUT_VAR, text), (
        "failure message does not interpolate the configured timeout — it will "
        "report a stale literal if the value is overridden"
    )
    assert f"-e {TIMEOUT_VAR}=" in text, (
        "failure message should name the override flag so the operator knows "
        "how to extend the wait"
    )


def _render(field, **overrides):
    """Render the task's `retries` or `delay` the way Ansible would."""
    from jinja2 import Environment

    values = {**_vars(), **overrides}
    expr = str(_readiness_task()[field])
    return int(Environment().from_string(expr).render(**values))


def test_defaults_render_to_sixty_retries_every_thirty_seconds():
    assert _render("retries") == 60
    assert _render("delay") == 30


@pytest.mark.parametrize("bad_interval", [0, -5])
def test_a_zero_or_negative_interval_does_not_break_the_wait(bad_interval):
    """An interval of 0 used to raise a division-by-zero while templating."""
    assert _render("delay", **{INTERVAL_VAR: bad_interval}) == 1
    assert _render("retries", **{INTERVAL_VAR: bad_interval}) >= 1


def test_an_interval_longer_than_the_budget_still_retries_once():
    """A 1-minute budget with a 120s interval would otherwise round to 0 retries."""
    assert _render("retries", **{TIMEOUT_VAR: 1, INTERVAL_VAR: 120}) >= 1


def test_string_overrides_render_like_ints():
    """`-e name=60` reaches the playbook as the string "60"."""
    assert _render("retries", **{TIMEOUT_VAR: "60"}) == 120
    assert _render("delay", **{INTERVAL_VAR: "15"}) == 15


def _validation_passes(**overrides):
    """Evaluate the validation task's `that:` conditions the way Ansible would."""
    import re as _re

    from jinja2 import Environment

    env = Environment()
    env.tests["match"] = lambda value, pattern: _re.match(pattern, value) is not None
    values = {**_vars(), **overrides}
    conditions = _task("Validate the machine pool readiness settings")[
        "ansible.builtin.assert"
    ]["that"]
    return all(
        env.compile_expression(condition)(**values) is True for condition in conditions
    )


def test_validation_accepts_the_defaults_and_sensible_overrides():
    assert _validation_passes()
    assert _validation_passes(**{TIMEOUT_VAR: "60"})
    assert _validation_passes(**{TIMEOUT_VAR: 10, INTERVAL_VAR: 15})


@pytest.mark.parametrize("bad", ["60m", "abc", "0", 0, "-5", -5, "", "1.5"])
def test_validation_rejects_a_bad_timeout(bad):
    assert not _validation_passes(**{TIMEOUT_VAR: bad}), f"{bad!r} was accepted"


@pytest.mark.parametrize("bad", ["30s", "abc", "0", 0, "-5", -5, ""])
def test_validation_rejects_a_bad_interval(bad):
    assert not _validation_passes(**{INTERVAL_VAR: bad}), f"{bad!r} was accepted"


def test_validation_rejects_an_interval_longer_than_the_budget():
    assert not _validation_passes(**{TIMEOUT_VAR: 1, INTERVAL_VAR: 120})


def test_validation_runs_after_user_variables_are_loaded():
    """include_vars outranks play vars, so a value set in user_vars.yml would
    skip a check that ran before it. The check must come after the load."""
    names = [
        task.get("name")
        for task in _play().get("tasks", [])
        if isinstance(task, dict)
    ]
    validate = names.index("Validate the machine pool readiness settings")
    load = names.index("Load user variables")
    wait = names.index(READINESS_TASK_NAME)
    assert load < validate < wait, (
        f"expected load ({load}) < validate ({validate}) < wait ({wait})"
    )


@pytest.mark.skipif(shutil.which("ansible-playbook") is None, reason="needs ansible")
@pytest.mark.parametrize(
    "extra,accepted",
    [
        ({}, True),
        ({TIMEOUT_VAR: "60"}, True),
        ({TIMEOUT_VAR: "60m"}, False),
        ({TIMEOUT_VAR: "0"}, False),
        ({TIMEOUT_VAR: "-5"}, False),
        ({TIMEOUT_VAR: "60\n"}, False),
        ({INTERVAL_VAR: "0"}, False),
        ({INTERVAL_VAR: "30s"}, False),
        ({TIMEOUT_VAR: "1", INTERVAL_VAR: "120"}, False),
    ],
)
def test_the_real_assert_in_ansible_accepts_and_rejects_as_expected(
    tmp_path, extra, accepted
):
    """Run the actual validation task in Ansible, not a Jinja stand-in, so the
    real `match` test and string-typed `-e` values are exercised."""
    task = _task("Validate the machine pool readiness settings")
    play = [
        {
            "hosts": "localhost",
            "gather_facts": False,
            "connection": "local",
            "vars": _vars(),
            "tasks": [task],
        }
    ]
    playbook = tmp_path / "validate.yml"
    playbook.write_text(yaml.safe_dump(play))
    cmd = ["ansible-playbook", str(playbook)]
    for key, value in extra.items():
        cmd += ["-e", json.dumps({key: value})]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    assert (proc.returncode == 0) is accepted, (
        f"{extra!r}: expected {'accepted' if accepted else 'rejected'}\n{proc.stdout}"
    )

#!/usr/bin/env python3
"""Tests for the readiness-failure diagnostics in
``playbooks/upgrade_rosa_machine_pool.yml``.

The upgrade precheck used to report a failed machine pool as ``ready=False``
and nothing else. By the time anyone reads the report the suite's cleanup
stage has deleted the cluster, so the ROSAMachinePool object cannot be
inspected any more: whatever the failure is going to say has to be taken from
the object the precheck itself read.

The diagnostics are therefore held to three properties, all exercised below
against synthetic ROSAMachinePool payloads:

* they tell ``status.ready`` absent (never provisioned) from ``null`` and from
  an explicit ``false``, without touching the precheck predicate;
* they report only allowlisted, schema-defined fields -- condition
  type/status/reason/lastTransitionTime and the bounded ``status.replicas`` --
  and anything that fails validation is reported as suppressed rather than
  echoed. The ROSAMachinePool CRD's ``status.id`` (the ROSA-side identifier),
  ``status.failureMessage`` and a condition's free-form ``message`` are not in
  the allowlist;
* a malformed status can only shrink the summary. It can never abort the play
  ahead of the failure, nor change the failure the operator came for.

The payloads reach the play the way a real one does: written to a file, read
by a command task and parsed with ``from_json``, so they are untrusted
template data here exactly as ``oc get -o json`` output is in production.

Every payload is synthetic. Fields that a real object would fill from the
CAPA producer carry its contract values (``RosaMachinePoolReady``,
``WaitingForNodePool``, ``upgraded``); fields that exist only to prove they
are never reported carry an obvious marker rather than a realistic-looking
identifier, so no fixture here can be mistaken for captured run data.
"""

import functools
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

BASE_DIR = Path(__file__).parent.parent
PLAYBOOK = BASE_DIR / "playbooks" / "upgrade_rosa_machine_pool.yml"

ANSIBLE_PLAYBOOK = shutil.which("ansible-playbook")

requires_ansible = pytest.mark.skipif(
    ANSIBLE_PLAYBOOK is None,
    reason="ansible-playbook is required to evaluate Ansible templates",
)

# The tasks the probe plays reuse verbatim, in play order.
PARSE_TASK = "Parse ROSAMachinePool details"
READY_FACT_TASK = "Get current version"
DIAGNOSTIC_BLOCK = "Summarise why the machine pool is not ready"
CONDITION_LOOP_TASK = "Summarise the allowlisted condition fields"
FAIL_TASK = "Validate pool is ready"

DIAGNOSTIC_TASKS = [
    "Classify the observed readiness field",
    "Record the observed replica count",
    "Start the condition summary",
    CONDITION_LOOP_TASK,
]

# The precheck predicate. The diagnostics must not change what fails, only
# what the failure says, so both the fact and the condition are pinned here.
READY_FACT = "{{ rmp_data.status.ready | default(false) }}"
READY_CONDITION = "not pool_ready | bool"

# Lines the failure carried before the diagnostics were added.
ORIGINAL_FAILURE_LINES = [
    "is not in ready state",
    "Current status: ready=",
    "The machine pool must be fully provisioned before upgrading.",
]

# Status fields that must never be read: a backend identifier and two
# free-form strings.
FORBIDDEN_FIELDS = ["id", "failureMessage", "message"]

# Where the diagnostics start inside the failure message.
DIAGNOSTIC_HEADING = "Diagnostics from the object read above"

MAX_CONDITIONS = 8
MAX_REPLICAS = 10000

SUPPRESSED = "suppressed"
ABSENT = "absent"

# Value of a diagnostic fact that no task has set during a scenario.
UNSET = "UNSET"

MISSING = object()  # "this key is not in the payload at all"


@functools.lru_cache(maxsize=1)
def _play():
    return yaml.safe_load(PLAYBOOK.read_text(encoding="utf-8"))[0]


def _tasks():
    return _play()["tasks"]


def _task_by_name(name, tasks=None):
    for task in tasks if tasks is not None else _tasks():
        if task.get("name") == name:
            return task
    raise AssertionError(f"Task not found in {PLAYBOOK.name}: {name}")


def _block_tasks():
    return _task_by_name(DIAGNOSTIC_BLOCK)["block"]


def _module_args(task, module):
    """A task's module arguments, whether or not it uses the FQCN."""
    for key in (f"ansible.builtin.{module}", module):
        if key in task:
            return task[key]
    raise AssertionError(f"Not a {module} task: {task.get('name')}")


def _when_items(task):
    when = task.get("when")
    if when is None:
        return []
    return when if isinstance(when, list) else [when]


def _failure_message():
    return _module_args(_task_by_name(FAIL_TASK), "fail")["msg"]


def _rmp_payload(status=MISSING):
    payload = {
        "metadata": {"name": "test-pool"},
        "spec": {"version": "4.20.13"},
    }
    if status is not MISSING:
        payload["status"] = status
    return payload


def _condition(**overrides):
    condition = {
        "type": "RosaMachinePoolReady",
        "status": "False",
        "reason": "WaitingForNodePool",
        "lastTransitionTime": "2026-12-03T10:00:00Z",
        "message": "free-form text that must not be reported",
    }
    condition.update(overrides)
    return {key: value for key, value in condition.items() if value is not MISSING}


def _base_vars():
    return {"pool_name": "test-pool", "rosa_hcp_namespace": "ns-rosa-hcp"}


def _play_wrapper(name, tasks):
    return [
        {
            "name": name,
            "hosts": "localhost",
            "connection": "local",
            "gather_facts": False,
            # any_errors_fatal mirrors the real play: an unrescued failure in
            # the diagnostics would end the run before the precheck fails.
            "any_errors_fatal": True,
            # No play vars: the allowlist travels with the block, so a probe
            # that forgot to carry it would fail rather than quietly relax it.
            "tasks": tasks,
        }
    ]


def _read_payload_tasks(payload_file):
    """Reproduce how the play obtains the object it diagnoses.

    ``oc get -o json`` output is untrusted template data; extra vars are not.
    Reading the payload from a file through a command task keeps the fixtures
    on the same side of that boundary as the real thing.
    """
    return [
        {
            "name": "Read the synthetic ROSAMachinePool",
            "ansible.builtin.command": f"cat {payload_file}",
            "register": "rmp_resource",
            "changed_when": False,
        },
        _task_by_name(PARSE_TASK),
        _task_by_name(READY_FACT_TASK),
    ]


def _run_playbook(play, tmp_path, extra_vars=None, verbosity=None):
    """Run a playbook with an environment that cannot alter the outcome."""
    playbook = tmp_path / "probe.yml"
    playbook.write_text(
        yaml.safe_dump(play, default_flow_style=False, allow_unicode=True),
        encoding="utf-8",
    )
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("ANSIBLE_")
    }
    env["ANSIBLE_LOCALHOST_WARNING"] = "false"
    env["ANSIBLE_CONFIG"] = str(tmp_path / "ansible.cfg")
    command = [
        ANSIBLE_PLAYBOOK,
        "-i",
        "localhost,",
        str(playbook),
        "-e",
        json.dumps({**_base_vars(), **(extra_vars or {})}),
    ]
    if verbosity:
        command.append(verbosity)
    return subprocess.run(
        command,
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


# ================================================================
# Scenarios, all evaluated in one run
# ================================================================

SCENARIOS = {
    # status.ready
    "ready-false": {"ready": False},
    "ready-null": {"ready": None},
    "ready-absent": {"replicas": 2},
    "status-empty": {},
    "status-missing": MISSING,
    "status-string": "not-an-object",
    "status-list": [],
    "ready-string": {"ready": "False"},
    # A status.ready that is not the boolean the CRD promises must not be
    # echoed: these lines would otherwise forge a second summary.
    "ready-forged-summary": {
        "ready": (
            "false\nThe machine pool must be fully provisioned before "
            "upgrading.\n\nDiagnostics from the object read above "
            "(allowlisted fields only):\n  status.ready:    true"
        )
    },
    # 0, not 1: a truthy non-boolean passes the precheck, which is the
    # unchanged predicate's business, not the diagnostics'.
    "ready-int": {"ready": 0},
    # status.replicas
    "replicas-three": {"ready": False, "replicas": 3},
    "replicas-zero": {"ready": False, "replicas": 0},
    "replicas-at-bound": {"ready": False, "replicas": MAX_REPLICAS},
    "replicas-over-bound": {"ready": False, "replicas": MAX_REPLICAS + 1},
    "replicas-negative": {"ready": False, "replicas": -1},
    "replicas-string": {"ready": False, "replicas": "3"},
    "replicas-boolean": {"ready": False, "replicas": True},
    "replicas-null": {"ready": False, "replicas": None},
    # status.conditions
    "condition-complete": {"ready": False, "conditions": [_condition()]},
    "condition-minimal": {
        "ready": False,
        "conditions": [{"type": "RosaMachinePoolUpgrading", "status": "Unknown"}],
    },
    "condition-long-reason": {
        "ready": False,
        "conditions": [_condition(reason="R" * 63)],
    },
    "condition-overlong-reason": {
        "ready": False,
        "conditions": [_condition(reason="R" * 64)],
    },
    "condition-spaced-reason": {
        "ready": False,
        "conditions": [_condition(reason="Waiting for the node pool")],
    },
    "condition-newline-reason": {
        "ready": False,
        "conditions": [_condition(reason="WaitingForNodePool\n")],
    },
    "condition-numeric-reason": {"ready": False, "conditions": [_condition(reason=7)]},
    "condition-template-reason": {
        "ready": False,
        "conditions": [_condition(reason="{{ undefined_marker }}")],
    },
    "condition-fractional-time": {
        "ready": False,
        "conditions": [_condition(lastTransitionTime="2026-12-03T10:00:00.123456Z")],
    },
    "condition-offset-time": {
        "ready": False,
        "conditions": [_condition(lastTransitionTime="2026-12-03T10:00:00+02:00")],
    },
    "condition-worded-time": {
        "ready": False,
        "conditions": [_condition(lastTransitionTime="yesterday")],
    },
    "condition-newline-time": {
        "ready": False,
        "conditions": [_condition(lastTransitionTime="2026-12-03T10:00:00Z\n")],
    },
    "condition-numeric-time": {
        "ready": False,
        "conditions": [_condition(lastTransitionTime=0)],
    },
    "condition-mixed": {
        "ready": False,
        "conditions": [
            _condition(),
            _condition(type="Not A Type"),
            _condition(status="Maybe"),
            _condition(type=None),
            "not-a-mapping",
        ],
    },
    "condition-overflow": {
        "ready": False,
        "conditions": [_condition(type=f"Condition{index}") for index in range(20)],
    },
    "conditions-string": {"ready": False, "conditions": "none"},
    "conditions-mapping": {"ready": False, "conditions": {"type": "Ready"}},
    "conditions-junk-entries": {"ready": False, "conditions": [[], {}, None]},
    # whole-object shapes
    "forbidden-fields": {
        "ready": False,
        "id": "EXAMPLE-POOL-ID-NOT-FOR-OUTPUT",
        "failureMessage": "EXAMPLE-FAILURE-MESSAGE-NOT-FOR-OUTPUT",
        "conditions": [_condition()],
    },
    "wrong-types": {
        "ready": {"nested": True},
        "replicas": "many",
        "conditions": "none",
    },
    "template-injection": {
        "ready": False,
        "replicas": "{{ 1 / 0 }}",
        "conditions": [_condition(reason="{{ 1 / 0 }}")],
    },
    # the unchanged, passing path
    "pool-ready": {"ready": True, "replicas": 3},
}

RESULT_KEYS = ("ready", "replicas", "conditions", "total", "rendered")


def _scenario_tasks(name, payload_file):
    """Reset, load one payload, run the real diagnostics, record the result."""
    return [
        {
            "name": f"Reset diagnostics for {name}",
            "ansible.builtin.set_fact": {
                "pool_ready_observed": UNSET,
                "pool_replicas_observed": UNSET,
                "pool_conditions_observed": UNSET,
                "pool_conditions_total": UNSET,
                "rendered": UNSET,
            },
        },
        *_read_payload_tasks(payload_file),
        _task_by_name(DIAGNOSTIC_BLOCK),
        {
            "name": f"Render the failure message for {name}",
            "ansible.builtin.set_fact": {"rendered": _failure_message()},
            "when": _task_by_name(FAIL_TASK)["when"],
        },
        {
            "name": f"Record {name}",
            "ansible.builtin.set_fact": {
                "probe_results": (
                    "{{ probe_results | default({}) | combine({'%s': {"
                    "'ready': pool_ready_observed,"
                    "'replicas': pool_replicas_observed,"
                    "'conditions': pool_conditions_observed,"
                    "'total': pool_conditions_total | string,"
                    "'rendered': rendered}}) }}" % name
                )
            },
        },
    ]


@pytest.fixture(scope="session", name="results")
def results_fixture(tmp_path_factory):
    """Evaluate every scenario in a single ansible-playbook run."""
    if ANSIBLE_PLAYBOOK is None:
        pytest.skip("ansible-playbook is required to evaluate Ansible templates")
    tmp_path = tmp_path_factory.mktemp("diagnostics")
    tasks = []
    for name, status in SCENARIOS.items():
        payload_file = tmp_path / f"{name}.json"
        payload_file.write_text(json.dumps(_rmp_payload(status)), encoding="utf-8")
        tasks.extend(_scenario_tasks(name, payload_file))
    results_file = tmp_path / "results.json"
    tasks.append(
        {
            "name": "Write probe results",
            "ansible.builtin.copy": {
                "dest": str(results_file),
                "content": "{{ probe_results | to_json }}",
                "mode": "0644",
            },
        }
    )
    proc = _run_playbook(
        _play_wrapper("Evaluate readiness diagnostics", tasks), tmp_path
    )
    assert (
        proc.returncode == 0
    ), f"the diagnostics must not abort the play:\n{proc.stdout}\n{proc.stderr}"
    evaluated = json.loads(results_file.read_text(encoding="utf-8"))
    assert sorted(evaluated) == sorted(SCENARIOS), "every scenario must be recorded"
    return evaluated


# ================================================================
# The precheck itself must be untouched
# ================================================================


def test_readiness_predicate_is_unchanged():
    """The diagnostics describe the failure; they must not decide it."""
    current = _module_args(_task_by_name(READY_FACT_TASK), "set_fact")
    assert current["pool_ready"] == READY_FACT
    assert _when_items(_task_by_name(FAIL_TASK)) == [READY_CONDITION]


def test_failure_keeps_its_original_wording():
    message = _failure_message()
    for line in ORIGINAL_FAILURE_LINES:
        assert line in message, f"the failure no longer says {line!r}"


def test_the_diagnostics_are_one_block_before_the_failure():
    """Nothing may be added between the precheck's inputs and the precheck.

    Pinning the shape here is what makes the guardrails below exhaustive: a
    fifth diagnostic task can only arrive inside the reviewed block.
    """
    names = [task.get("name") for task in _tasks()]
    start = names.index(READY_FACT_TASK)
    end = names.index(FAIL_TASK)
    assert names[start + 1 : end] == [DIAGNOSTIC_BLOCK]
    assert [task.get("name") for task in _block_tasks()] == DIAGNOSTIC_TASKS


def test_diagnostics_only_run_on_the_failing_path():
    block = _task_by_name(DIAGNOSTIC_BLOCK)
    assert _when_items(block) == [READY_CONDITION]
    for task in _block_tasks():
        assert READY_CONDITION not in _when_items(
            task
        ), "the block already carries the gate; repeating it hides drift"


def test_a_template_error_cannot_reach_the_play():
    """A rescue, not failed_when, is what keeps the failure reachable.

    Argument templating happens before ``failed_when`` is applied, so a
    status shape no guard anticipated would abort the play under
    any_errors_fatal and the operator would never see the precheck failure.
    """
    block = _task_by_name(DIAGNOSTIC_BLOCK)
    assert block.get("rescue"), "the diagnostics block must have a rescue"
    for task in block["rescue"]:
        assert "ansible_failed" not in str(task), (
            "the rescue must not quote the error: it can carry the status "
            "that the allowlist refused"
        )


def test_diagnostics_read_nothing_new():
    """No diagnostic task may reach out to the cluster, wait or retry."""
    modules = {
        "shell",
        "ansible.builtin.shell",
        "command",
        "ansible.builtin.command",
        "uri",
        "ansible.builtin.uri",
        "k8s",
        "k8s_info",
    }
    for task in _block_tasks() + _task_by_name(DIAGNOSTIC_BLOCK)["rescue"]:
        assert (
            not set(task) & modules
        ), f"{task.get('name')!r} must not run a command or query the cluster"
        for key in ("until", "retries", "delay", "wait_for", "become"):
            assert key not in task, f"{task.get('name')!r} must not use {key}"


def test_condition_loop_does_not_echo_raw_items():
    """From -v upwards Ansible prints each loop item, message included."""
    task = _task_by_name(CONDITION_LOOP_TASK, _block_tasks())
    assert task.get("no_log") is True
    label = task.get("loop_control", {}).get("label", "")
    assert "item" not in str(
        label
    ), "the loop label must not render unvalidated condition data"


def test_allowlisted_fields_only():
    """Nothing outside the allowlist is read by the diagnostics."""
    texts = [str(task) for task in _block_tasks()]
    texts.append(_failure_message())
    for field in FORBIDDEN_FIELDS:
        for text in texts:
            assert not re.search(
                rf"\b(status|item)\.{field}\b", text
            ), f"the diagnostics must not read {field}"


# ================================================================
# status.ready: absent, null and false are different findings
# ================================================================


@requires_ansible
@pytest.mark.parametrize(
    "scenario,expected",
    [
        ("ready-false", "false"),
        ("ready-null", "null"),
        ("ready-absent", ABSENT),
        ("status-empty", ABSENT),
        ("status-missing", "unavailable (status is absent)"),
        ("status-string", "unavailable (status is malformed)"),
        ("status-list", "unavailable (status is malformed)"),
        ("ready-string", "non-boolean (str)"),
        ("ready-int", "non-boolean (int)"),
        ("wrong-types", "non-boolean (dict)"),
    ],
)
def test_ready_field_is_classified(scenario, expected, results):
    assert results[scenario]["ready"] == expected
    assert f"status.ready:    {expected}" in results[scenario]["rendered"]


@requires_ansible
def test_the_reported_readiness_is_never_the_raw_field(results):
    """A crafted status.ready must not be able to forge a second summary."""
    rendered = results["ready-forged-summary"]["rendered"]
    assert rendered.count(DIAGNOSTIC_HEADING) == 1
    assert "Current status: ready=non-boolean (str)" in rendered
    assert "status.ready:    true" not in rendered


# ================================================================
# Bounded numerics and validated condition metadata
# ================================================================


@requires_ansible
@pytest.mark.parametrize(
    "scenario,expected",
    [
        ("replicas-three", "3"),
        ("replicas-zero", "0"),
        ("replicas-at-bound", str(MAX_REPLICAS)),
        ("replicas-over-bound", SUPPRESSED),
        ("replicas-negative", SUPPRESSED),
        ("replicas-string", SUPPRESSED),
        ("replicas-boolean", SUPPRESSED),
        ("replicas-null", SUPPRESSED),
        ("ready-false", ABSENT),
    ],
)
def test_replica_count_is_bounded(scenario, expected, results):
    assert results[scenario]["replicas"] == expected
    assert f"status.replicas: {expected}" in results[scenario]["rendered"]


@requires_ansible
def test_condition_metadata_is_reported(results):
    result = results["condition-complete"]
    assert result["conditions"] == [
        {
            "type": "RosaMachinePoolReady",
            "status": "False",
            "reason": "WaitingForNodePool",
            "lastTransitionTime": "2026-12-03T10:00:00Z",
        }
    ]
    assert "RosaMachinePoolReady=False" in result["rendered"]
    assert "reason=WaitingForNodePool since=2026-12-03T10:00:00Z" in result["rendered"]


@requires_ansible
def test_free_form_condition_message_is_never_reported(results):
    result = results["condition-complete"]
    assert "free-form" not in result["rendered"]
    assert all("message" not in condition for condition in result["conditions"])


@requires_ansible
def test_backend_identifier_and_failure_message_are_never_reported(results):
    rendered = results["forbidden-fields"]["rendered"]
    assert "EXAMPLE-POOL-ID-NOT-FOR-OUTPUT" not in rendered
    assert "EXAMPLE-FAILURE-MESSAGE-NOT-FOR-OUTPUT" not in rendered


@requires_ansible
@pytest.mark.parametrize(
    "scenario,field,expected",
    [
        ("condition-long-reason", "reason", "R" * 63),
        ("condition-overlong-reason", "reason", SUPPRESSED),
        ("condition-spaced-reason", "reason", SUPPRESSED),
        ("condition-newline-reason", "reason", SUPPRESSED),
        ("condition-numeric-reason", "reason", SUPPRESSED),
        ("condition-template-reason", "reason", SUPPRESSED),
        ("condition-minimal", "reason", ABSENT),
        (
            "condition-fractional-time",
            "lastTransitionTime",
            "2026-12-03T10:00:00.123456Z",
        ),
        ("condition-offset-time", "lastTransitionTime", "2026-12-03T10:00:00+02:00"),
        ("condition-worded-time", "lastTransitionTime", SUPPRESSED),
        ("condition-newline-time", "lastTransitionTime", SUPPRESSED),
        ("condition-numeric-time", "lastTransitionTime", SUPPRESSED),
        ("condition-minimal", "lastTransitionTime", ABSENT),
    ],
)
def test_condition_fields_are_validated(scenario, field, expected, results):
    assert results[scenario]["conditions"][0][field] == expected


@requires_ansible
@pytest.mark.parametrize(
    "scenario,unsafe",
    [
        ("condition-spaced-reason", "Waiting for the node pool"),
        ("condition-template-reason", "undefined_marker"),
        ("condition-worded-time", "yesterday"),
        ("template-injection", "1 / 0"),
    ],
)
def test_unsafe_values_never_reach_the_failure(scenario, unsafe, results):
    assert unsafe not in results[scenario]["rendered"]


@requires_ansible
def test_a_value_cannot_break_the_summary_across_lines(results):
    """A trailing newline would pass a ``$``-anchored pattern."""
    rendered = results["condition-newline-reason"]["rendered"]
    assert "reason=suppressed since=2026-12-03T10:00:00Z" in rendered


@requires_ansible
def test_conditions_failing_validation_are_dropped_and_counted(results):
    result = results["condition-mixed"]
    assert [c["type"] for c in result["conditions"]] == ["RosaMachinePoolReady"]
    assert result["total"] == "5"
    assert "status.conditions: 1 of 5 summarised" in result["rendered"]


@requires_ansible
def test_condition_list_is_capped(results):
    result = results["condition-overflow"]
    assert len(result["conditions"]) == MAX_CONDITIONS
    assert f"status.conditions: {MAX_CONDITIONS} of 20 summarised" in result["rendered"]


@requires_ansible
@pytest.mark.parametrize(
    "scenario",
    ["conditions-string", "conditions-mapping", "conditions-junk-entries"],
)
def test_unwalkable_conditions_report_nothing(scenario, results):
    assert results[scenario]["conditions"] == []
    assert "status.conditions: 0 of" in results[scenario]["rendered"]


# ================================================================
# Malformed input shrinks the summary; it never masks the failure
# ================================================================


@requires_ansible
@pytest.mark.parametrize(
    "scenario",
    [
        "status-missing",
        "status-string",
        "status-list",
        "wrong-types",
        "conditions-junk-entries",
        "conditions-mapping",
        "template-injection",
    ],
)
def test_malformed_status_still_renders_the_original_failure(scenario, results):
    rendered = results[scenario]["rendered"]
    for line in ORIGINAL_FAILURE_LINES:
        assert line in rendered


@requires_ansible
def test_malformed_status_reports_what_it_could_not_read(results):
    result = results["wrong-types"]
    assert result["ready"] == "non-boolean (dict)"
    assert result["replicas"] == SUPPRESSED
    summary = result["rendered"][result["rendered"].index(DIAGNOSTIC_HEADING) :]
    assert "status.conditions: 0 of 0 summarised" in summary
    # The unreadable values are named, never echoed. (The precheck's own
    # "ready=" line, which predates the diagnostics, is left as it was.)
    assert "nested" not in summary
    assert "many" not in summary


@requires_ansible
def test_malformed_status_still_fails_the_play(tmp_path):
    """The real failure task, not a rendering of it, with junk for a status."""
    payload_file = tmp_path / "payload.json"
    payload_file.write_text(
        json.dumps(_rmp_payload(SCENARIOS["wrong-types"])), encoding="utf-8"
    )
    tasks = [
        *_read_payload_tasks(payload_file),
        _task_by_name(DIAGNOSTIC_BLOCK),
        _task_by_name(FAIL_TASK),
    ]
    proc = _run_playbook(_play_wrapper("Fail with a malformed status", tasks), tmp_path)
    assert proc.returncode != 0, "the precheck must still fail"
    assert "is not in ready state" in proc.stdout


@requires_ansible
def test_a_rescued_block_still_reaches_the_failure(tmp_path):
    """The real rescue, exercised by a task that cannot be templated.

    Without the rescue this play ends on the set_fact: proof that
    ``failed_when: false`` would not have been enough.
    """
    sabotage = {
        "name": "Sabotage the diagnostics",
        "ansible.builtin.set_fact": {"broken": "{{ undefined_result.missing.deep }}"},
        "failed_when": False,
    }
    rescued = {
        "name": "Rescued diagnostics",
        "block": [sabotage],
        "rescue": _task_by_name(DIAGNOSTIC_BLOCK)["rescue"],
    }
    fail_task = dict(_task_by_name(FAIL_TASK))
    fail_task.pop("when")
    proc = _run_playbook(
        _play_wrapper("Rescued diagnostics", [rescued, fail_task]),
        tmp_path,
        extra_vars={"pool_ready": False},
    )
    assert proc.returncode != 0
    assert (
        "is not in ready state" in proc.stdout
    ), "the rescue must let the play reach the precheck failure"

    unrescued = _run_playbook(
        _play_wrapper("Unrescued diagnostics", [sabotage, fail_task]),
        tmp_path,
        extra_vars={"pool_ready": False},
    )
    assert unrescued.returncode != 0
    assert "is not in ready state" not in unrescued.stdout, (
        "failed_when: false does not absorb a template error; if it now does, "
        "the rescue above is no longer the thing keeping the failure reachable"
    )


@requires_ansible
def test_the_failure_message_is_clean_at_high_verbosity(tmp_path):
    """-vvv is what run-test-suite.py uses, and it echoes task results.

    The object itself is echoed by the unchanged tasks that read it; what the
    diagnostics add to the report is the failure message, and that is the part
    held to the allowlist.
    """
    payload_file = tmp_path / "payload.json"
    payload_file.write_text(
        json.dumps(_rmp_payload(SCENARIOS["forbidden-fields"])), encoding="utf-8"
    )
    tasks = [
        *_read_payload_tasks(payload_file),
        _task_by_name(DIAGNOSTIC_BLOCK),
        _task_by_name(FAIL_TASK),
    ]
    proc = _run_playbook(
        _play_wrapper("Fail verbosely", tasks), tmp_path, verbosity="-vvv"
    )
    assert proc.returncode != 0
    failure = proc.stdout[proc.stdout.index(f"TASK [{FAIL_TASK}]") :]
    assert "free-form text that must not be reported" not in failure
    assert "EXAMPLE-POOL-ID-NOT-FOR-OUTPUT" not in failure
    assert "EXAMPLE-FAILURE-MESSAGE-NOT-FOR-OUTPUT" not in failure


# ================================================================
# A ready pool is unaffected
# ================================================================


@requires_ansible
def test_ready_pool_collects_no_diagnostics(results):
    result = results["pool-ready"]
    assert result == {key: UNSET for key in RESULT_KEYS}


@requires_ansible
def test_ready_pool_does_not_fail(tmp_path):
    payload_file = tmp_path / "payload.json"
    payload_file.write_text(
        json.dumps(_rmp_payload(SCENARIOS["pool-ready"])), encoding="utf-8"
    )
    tasks = [
        *_read_payload_tasks(payload_file),
        _task_by_name(DIAGNOSTIC_BLOCK),
        _task_by_name(FAIL_TASK),
    ]
    proc = _run_playbook(_play_wrapper("Ready pool", tasks), tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "is not in ready state" not in proc.stdout

"""Feature verification status model: explicit passes, unverified fails."""

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest
import yaml

BASE_DIR = Path(__file__).resolve().parent.parent
FEATURES_DIR = BASE_DIR / "tasks/features"
COLLECT_TASKS = FEATURES_DIR / "collect_feature_results.yml"
RECORD_TASKS = FEATURES_DIR / "record_feature_result.yml"
REPORT_TASKS = FEATURES_DIR / "report_feature_verification.yml"

needs_ansible = pytest.mark.skipif(
    shutil.which("ansible-playbook") is None, reason="ansible-playbook not installed"
)


def _collect(requested, statuses, details=None):
    """Run the real collect task and return its status lists."""
    details = details or {}
    with tempfile.TemporaryDirectory(prefix=".status-", dir=BASE_DIR) as tmp:
        out = Path(tmp) / "results.json"
        playbook = Path(tmp) / "collect.yml"
        playbook.write_text(
            "- hosts: localhost\n"
            "  connection: local\n"
            "  gather_facts: false\n"
            "  vars:\n"
            f"    requested_features_list: {requested}\n"
            f"    feature_statuses: {statuses}\n"
            f"    feature_details: {details}\n"
            "  tasks:\n"
            f"    - include_tasks: {COLLECT_TASKS}\n"
            "    - copy:\n"
            "        content: >-\n"
            "          {{ {'passed': results_passed, 'failed': results_failed,\n"
            "              'warned': results_warned, 'unverified': results_unverified}\n"
            "           | to_json }}\n"
            f"        dest: {out}\n"
        )
        result = subprocess.run(
            ["ansible-playbook", "-i", "localhost,", str(playbook)],
            cwd=BASE_DIR,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        return json.loads(out.read_text())


@needs_ansible
def test_missing_status_becomes_unverified():
    """A requested feature the checks never recorded is not a pass."""
    results = _collect(
        ["domain_prefix", "availability_zones", "no_cni"],
        {"domain_prefix": "passed", "no_cni": "warned"},
    )
    assert results["passed"] == ["domain_prefix"]
    assert results["warned"] == ["no_cni"]
    assert results["unverified"] == ["availability_zones"]
    assert results["failed"] == []


@needs_ansible
def test_recorded_failures_are_kept():
    results = _collect(
        ["fips", "etcd_kms", "byon"],
        {"fips": "failed", "etcd_kms": "warned", "byon": "passed"},
    )
    assert results["failed"] == ["fips"]
    assert results["warned"] == ["etcd_kms"]
    assert results["passed"] == ["byon"]
    assert results["unverified"] == []


@needs_ansible
@pytest.mark.parametrize("status", ["degraded", "skipped", "PASSED", ""])
def test_unknown_status_is_rejected(status):
    """A status the report cannot show must fail, not vanish from the summary."""
    with tempfile.TemporaryDirectory(prefix=".status-", dir=BASE_DIR) as tmp:
        playbook = Path(tmp) / "record.yml"
        playbook.write_text(
            "- hosts: localhost\n"
            "  connection: local\n"
            "  gather_facts: false\n"
            "  vars:\n"
            "    feature_statuses: {}\n"
            "    feature_details: {}\n"
            "  tasks:\n"
            f"    - include_tasks: {RECORD_TASKS}\n"
            "      vars:\n"
            "        feature_id: fips\n"
            f"        status: '{status}'\n"
        )
        result = subprocess.run(
            ["ansible-playbook", "-i", "localhost,", str(playbook)],
            cwd=BASE_DIR,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
    assert result.returncode != 0
    assert "Unknown feature status" in result.stdout


@needs_ansible
def test_collect_preserves_the_requested_order():
    results = _collect(
        ["no_cni", "byon", "fips"],
        {"no_cni": "passed", "byon": "passed", "fips": "passed"},
    )
    assert results["passed"] == ["no_cni", "byon", "fips"]


def test_every_feature_check_records_its_result():
    """A check that only logs its outcome cannot feed the status model."""
    missing = [
        path.name
        for path in sorted(FEATURES_DIR.glob("verify_*.yml"))
        if "record_feature_result.yml" not in path.read_text()
    ]
    assert missing == []


def test_feature_checks_do_not_use_unused_counters():
    for path in sorted(FEATURES_DIR.glob("verify_*.yml")):
        text = path.read_text()
        assert "features_passed" not in text, path.name
        assert "features_failed" not in text, path.name
        assert "features_warned" not in text, path.name


def test_report_uses_recorded_statuses_not_subtraction():
    text = REPORT_TASKS.read_text()
    assert "collect_feature_results.yml" in text
    assert "difference(results_warned" not in text
    assert "difference(results_failed" not in text
    assert "results_unverified | length > 0" in text


# ----------------------------------------------------------------------------
# Every check must assert something on every path, or say it could not.
#
# Each check records `passed` at the end of its block, so the block must not be
# able to reach that point without running an assertion. A check qualifies in
# one of the shapes the add-feature-test skill prescribes:
#   1. an assertion with no `when:` on it or any enclosing block (the
#      ROSAMachinePool shape: the CRD assertion is unconditional);
#   2. an explicit `unverified` record for the path with no data source;
#   3. the ROSAControlPlane pair: an assertion guarded by exactly
#      `when: ocm_available` and a CRD fallback guarded by exactly
#      `when: not ocm_available`.
# ----------------------------------------------------------------------------

ASSERT_MODULES = ("assert", "ansible.builtin.assert")

# Checks that do not yet have one of those shapes, with the reason and the fix.
# Each is a ROSAMachinePool feature, where the skill requires an unconditional
# CRD assertion. They are listed rather than changed here because
# parallel_upgrade is also an input/template/check mismatch, and asserting its
# CRD value on every path before the inputs are aligned would surface that as
# failures. Keep this list short: a new entry needs a reason someone can act on.
KNOWN_SHAPE_GAPS = {
    "verify_parallel_upgrade": (
        "OCM assertion and CRD fallback have compound complementary guards; "
        "PR 6 makes the CRD updateConfig assertion unconditional"
    ),
    "verify_security_groups": (
        "the match and exists assertions are guarded by expected_sgs length; "
        "PR 6 makes the exists assertion unconditional"
    ),
}


def _tasks_with_conditions(tasks, conditions=()):
    """Yield (task, enclosing-and-own `when:` list) for every leaf task."""
    for task in tasks or []:
        if not isinstance(task, dict):
            continue
        when = task.get("when")
        here = list(conditions) + (
            (when if isinstance(when, list) else [when]) if when else []
        )
        if any(k in task for k in ("block", "rescue", "always")):
            # Assertions in rescue/always do not prove the feature is present.
            yield from _tasks_with_conditions(task.get("block"), here)
        else:
            yield task, here


def _has_safe_shape(stem):
    path = FEATURES_DIR / f"{stem}.yml"
    tasks = list(_tasks_with_conditions(yaml.safe_load(path.read_text())))
    guards = [
        [str(c).strip() for c in conds]
        for task, conds in tasks
        if any(m in task for m in ASSERT_MODULES)
    ]
    unconditional = [] in guards
    records_unverified = any(
        "record_feature_result.yml"
        in str(task.get("ansible.builtin.include_tasks", ""))
        and (task.get("vars") or {}).get("status") == "unverified"
        for task, _ in tasks
    )
    ocm_pair = ["ocm_available"] in guards and ["not ocm_available"] in guards
    return unconditional or records_unverified or ocm_pair


CHECKS = sorted(p.stem for p in FEATURES_DIR.glob("verify_*.yml"))


@pytest.mark.parametrize("stem", CHECKS)
def test_every_check_asserts_on_every_path(stem):
    if stem in KNOWN_SHAPE_GAPS:
        pytest.skip(KNOWN_SHAPE_GAPS[stem])
    assert _has_safe_shape(stem), (
        f"{stem}.yml can record passed without running an assertion: keep one "
        "assertion unconditional, record `unverified` for the path with no data "
        "source, or use the `when: ocm_available` / `when: not ocm_available` pair"
    )


@pytest.mark.parametrize("stem", sorted(KNOWN_SHAPE_GAPS))
def test_known_shape_gaps_are_still_gaps(stem):
    """A fixed check must leave the list, or the list stops meaning anything."""
    assert stem in CHECKS, f"{stem} is not a feature check"
    assert not _has_safe_shape(
        stem
    ), f"{stem} is fixed; remove it from KNOWN_SHAPE_GAPS"


# ----------------------------------------------------------------------------
# Degraded: the environment kept the run from verifying what it was asked to
# ----------------------------------------------------------------------------


def _degraded_reasons(ocm_available, aws_unverified, warned):
    task = next(
        t
        for t in yaml.safe_load(REPORT_TASKS.read_text())
        if t.get("name") == "Decide whether the run is degraded"
    )
    with tempfile.TemporaryDirectory(prefix=".degraded-", dir=BASE_DIR) as tmp:
        out = Path(tmp) / "reasons.json"
        play = [
            {
                "hosts": "localhost",
                "connection": "local",
                "gather_facts": False,
                "vars": {
                    "ocm_available": ocm_available,
                    "aws_unverified_features": aws_unverified,
                    "results_warned": warned,
                },
                "tasks": [
                    task,
                    {
                        "ansible.builtin.copy": {
                            "content": "{{ degraded_reasons | to_json }}",
                            "dest": str(out),
                        }
                    },
                ],
            }
        ]
        playbook = Path(tmp) / "degraded.yml"
        playbook.write_text(yaml.safe_dump(play, sort_keys=False))
        result = subprocess.run(
            ["ansible-playbook", "-i", "localhost,", str(playbook)],
            cwd=BASE_DIR,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        return json.loads(out.read_text())


@needs_ansible
def test_fully_verified_run_is_not_degraded():
    assert _degraded_reasons(True, [], []) == []


@needs_ansible
def test_warned_feature_degrades_the_run():
    """Requested but not expressible: nothing was verified, so not a clean pass."""
    reasons = _degraded_reasons(True, [], ["spot_market_options"])
    assert reasons == [
        "requested but not expressible by the installed CRD, so not verified: "
        "spot_market_options"
    ]


@needs_ansible
def test_every_degraded_cause_is_reported():
    reasons = _degraded_reasons(False, ["fips"], ["spot_market_options"])
    assert len(reasons) == 3
    assert reasons[0].startswith("OCM API unreachable")
    assert reasons[1].endswith("for: fips")
    assert reasons[2].endswith("not verified: spot_market_options")


def test_artifact_degraded_flag_comes_from_the_reasons():
    text = REPORT_TASKS.read_text()
    assert 'degraded: "{{ degraded_reasons | length > 0 }}"' in text
    assert 'warned_features: "{{ results_warned }}"' in text


@needs_ansible
def test_requested_features_are_unique_in_request_order():
    """A feature requested twice must be checked, counted and reported once."""
    setup = BASE_DIR / "tasks/features/setup_feature_verification.yml"
    task = next(
        t
        for t in yaml.safe_load(setup.read_text())
        if t.get("name") == "Parse requested features list"
    )
    with tempfile.TemporaryDirectory(prefix=".parse-", dir=BASE_DIR) as tmp:
        out = Path(tmp) / "list.json"
        play = [
            {
                "hosts": "localhost",
                "connection": "local",
                "gather_facts": False,
                "vars": {
                    "requested_features": "private_network,no_cni,private_network,,fips"
                },
                "tasks": [
                    task,
                    {
                        "ansible.builtin.copy": {
                            "content": "{{ requested_features_list | to_json }}",
                            "dest": str(out),
                        }
                    },
                ],
            }
        ]
        playbook = Path(tmp) / "parse.yml"
        playbook.write_text(yaml.safe_dump(play, sort_keys=False))
        result = subprocess.run(
            ["ansible-playbook", "-i", "localhost,", str(playbook)],
            cwd=BASE_DIR,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert json.loads(out.read_text()) == ["private_network", "no_cni", "fips"]


def test_unverified_failure_names_each_reason():
    """'availability_zones' has to say why it could not be verified, not just its id."""
    task = next(
        t
        for t in yaml.safe_load(REPORT_TASKS.read_text())
        if t.get("name") == "Fail if any requested feature could not be verified"
    )
    msg = str(task["ansible.builtin.fail"]["msg"])
    assert "could not be verified" in msg
    assert "feature_details[f]" in msg

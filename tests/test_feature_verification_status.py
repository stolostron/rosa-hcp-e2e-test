"""Feature verification status model: explicit passes, unverified fails."""

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

BASE_DIR = Path(__file__).resolve().parent.parent
FEATURES_DIR = BASE_DIR / "tasks/features"
COLLECT_TASKS = FEATURES_DIR / "collect_feature_results.yml"
REPORT_TASKS = FEATURES_DIR / "report_feature_verification.yml"

pytestmark = pytest.mark.skipif(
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
            "              'warned': results_warned, 'unverified': results_unverified,\n"
            "              'degraded': results_degraded} | to_json }}\n"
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


def test_recorded_failures_and_degraded_are_kept():
    results = _collect(
        ["fips", "etcd_kms", "byon"],
        {"fips": "failed", "etcd_kms": "degraded", "byon": "passed"},
    )
    assert results["failed"] == ["fips"]
    assert results["degraded"] == ["etcd_kms"]
    assert results["passed"] == ["byon"]
    assert results["unverified"] == []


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

"""Rescue classification: real error messages, nested CRD fields, AWS failures.

Each test runs the real tasks/verify_feature_rescue.yml from the rescue of a
deliberately failing task, with a stub `oc` on PATH serving a fixture CRD.
"""

import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest
import yaml

BASE_DIR = Path(__file__).resolve().parent.parent
RESCUE_TASKS = BASE_DIR / "tasks/verify_feature_rescue.yml"
FEATURES_DIR = BASE_DIR / "tasks/features"

needs_ansible = pytest.mark.skipif(
    shutil.which("ansible-playbook") is None or shutil.which("jq") is None,
    reason="ansible-playbook and jq are required",
)

CRD = "rosacontrolplanes.controlplane.cluster.x-k8s.io"

# spec.network.networkType exists; spec.network.podCIDR does not;
# spec.subnetGroups is an array whose items have a `name` field.
FIXTURE_CRD = {
    "spec": {
        "versions": [
            {"name": "v1beta1", "served": False, "schema": {}},
            {
                "name": "v1beta2",
                "served": True,
                "schema": {
                    "openAPIV3Schema": {
                        "properties": {
                            "spec": {
                                "properties": {
                                    "domainPrefix": {"type": "string"},
                                    "network": {
                                        "type": "object",
                                        "properties": {
                                            "networkType": {"type": "string"}
                                        },
                                    },
                                    "subnetGroups": {
                                        "type": "array",
                                        "items": {
                                            "type": "object",
                                            "properties": {"name": {"type": "string"}},
                                        },
                                    },
                                }
                            }
                        }
                    }
                },
            },
        ]
    }
}

FAILING_ASSERT = {
    "name": "Assert value via CRD",
    "ansible.builtin.assert": {"that": ["false"], "fail_msg": "FAIL: got 'x'"},
}


def _rescue(failing_task, field, oc_fails=False, mapped=True):
    """Run the rescue for feature `feat` and return (status, detail)."""
    with tempfile.TemporaryDirectory(prefix=".rescue-", dir=BASE_DIR) as tmp:
        tmp = Path(tmp)
        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        (tmp / "crd.json").write_text(json.dumps(FIXTURE_CRD))
        oc = bin_dir / "oc"
        oc.write_text(
            "#!/bin/sh\necho 'error: the server is unreachable' >&2; exit 1\n"
            if oc_fails
            else f"#!/bin/sh\ncat '{tmp / 'crd.json'}'\n"
        )
        oc.chmod(0o755)

        out = tmp / "result.json"
        crd_field_map = {"feat": {"crd": CRD, "field": field}} if mapped else {}
        # playbook_dir must sit next to tasks/, as playbooks/ does.
        playbook = [
            {
                "hosts": "localhost",
                "connection": "local",
                "gather_facts": False,
                "vars": {
                    "requested_features_list": ["feat"],
                    "feature_statuses": {},
                    "feature_details": {},
                    "crd_field_map": crd_field_map,
                },
                "tasks": [
                    {
                        "block": [failing_task],
                        "rescue": [
                            {
                                "ansible.builtin.include_tasks": str(RESCUE_TASKS),
                                "vars": {
                                    "feature_id": "feat",
                                    "fail_detail": "value does not match",
                                },
                            }
                        ],
                    },
                    {
                        "ansible.builtin.copy": {
                            "content": "{{ {'status': feature_statuses.feat,"
                            " 'detail': feature_details.feat} | to_json }}",
                            "dest": str(out),
                        }
                    },
                ],
            }
        ]
        (tmp / "rescue.yml").write_text(yaml.safe_dump(playbook, sort_keys=False))
        env = dict(os.environ, PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
        result = subprocess.run(
            ["ansible-playbook", "-i", "localhost,", str(tmp / "rescue.yml")],
            cwd=BASE_DIR,
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        data = json.loads(out.read_text())
        return data["status"], " ".join(data["detail"].split())


@needs_ansible
def test_failure_records_the_real_assertion_message():
    status, detail = _rescue(FAILING_ASSERT, "domainPrefix")
    assert status == "failed"
    assert detail.startswith("value does not match")
    assert "Assert value via CRD: FAIL: got 'x'" in detail


@needs_ansible
def test_nested_field_present_in_crd_fails():
    status, _ = _rescue(FAILING_ASSERT, "network.networkType")
    assert status == "failed"


@needs_ansible
def test_nested_field_missing_from_crd_warns():
    # The parent `network` exists; only the leaf is missing. Checking the
    # first path segment alone would wrongly call this a FAIL.
    status, detail = _rescue(FAILING_ASSERT, "network.podCIDR")
    assert status == "warned"
    assert f"CRD {CRD} has no field spec.network.podCIDR" in detail
    assert "FAIL: got 'x'" in detail


@needs_ansible
def test_top_level_field_missing_from_crd_warns():
    status, _ = _rescue(FAILING_ASSERT, "etcdEncryptionKMSARN")
    assert status == "warned"


@needs_ansible
def test_field_under_array_items_is_found():
    status, _ = _rescue(FAILING_ASSERT, "subnetGroups.name")
    assert status == "failed"


@needs_ansible
def test_aws_failure_is_not_downgraded_when_crd_lacks_field():
    task = dict(FAILING_ASSERT, name="Assert KMS key is enabled", tags=["verify_aws"])
    task["ansible.builtin.assert"] = {"that": ["false"], "fail_msg": "KMS key Disabled"}
    status, detail = _rescue(task, "etcdEncryptionKMSARN")
    assert status == "failed"
    assert "AWS check failed: Assert KMS key is enabled: KMS key Disabled" in detail


@needs_ansible
def test_crd_lookup_error_fails_instead_of_warning():
    status, detail = _rescue(FAILING_ASSERT, "etcdEncryptionKMSARN", oc_fails=True)
    assert status == "failed"
    assert "CRD schema lookup failed" in detail


@needs_ansible
def test_unmapped_feature_fails():
    status, detail = _rescue(FAILING_ASSERT, "domainPrefix", mapped=False)
    assert status == "failed"
    assert "FAIL: got 'x'" in detail


@needs_ansible
def test_command_failure_reports_last_stderr_line():
    task = {
        "name": "Query OCM",
        "ansible.builtin.command": {
            "argv": ["sh", "-c", "echo first >&2; echo 'HTTP 503 from OCM' >&2; exit 3"]
        },
    }
    status, detail = _rescue(task, "domainPrefix")
    assert status == "failed"
    assert "Query OCM: HTTP 503 from OCM" in detail
    assert "non-zero return code" not in detail


@needs_ansible
def test_no_log_failure_does_not_leak_output():
    task = {
        "name": "Describe KMS key (boto3)",
        "ansible.builtin.command": {
            "argv": ["sh", "-c", "echo SECRET-TOKEN >&2; exit 1"]
        },
        "no_log": True,
        "tags": ["verify_aws"],
    }
    status, detail = _rescue(task, "etcdEncryptionKMSARN")
    assert status == "failed"
    assert "SECRET-TOKEN" not in detail
    assert (
        "AWS check failed: Describe KMS key (boto3): output hidden (no_log)" in detail
    )


@needs_ansible
def test_no_log_assert_message_is_not_recorded():
    task = dict(FAILING_ASSERT, no_log=True)
    task["ansible.builtin.assert"] = {"that": ["false"], "fail_msg": "token=SECRET"}
    _, detail = _rescue(task, "domainPrefix")
    assert "SECRET" not in detail


@needs_ansible
def test_long_messages_are_truncated():
    task = dict(FAILING_ASSERT)
    task["ansible.builtin.assert"] = {"that": ["false"], "fail_msg": "x" * 2000}
    _, detail = _rescue(task, "domainPrefix")
    assert len(detail) < 400


# ----------------------------------------------------------------------------
# Static: every AWS-side task carries the verify_aws tag the rescue relies on.
# ----------------------------------------------------------------------------

# Set in setup_feature_verification.yml; only used in `when:` guards.
BOTO3_PROBE = "boto3_check"


def _leaf_tasks(tasks):
    for task in tasks or []:
        if not isinstance(task, dict):
            continue
        nested = [task[k] for k in ("block", "rescue", "always") if k in task]
        if nested:
            for section in nested:
                yield from _leaf_tasks(section)
        else:
            yield task


def _body(task):
    """The task without its name and guards: what it actually reads and does."""
    return json.dumps({k: v for k, v in task.items() if k not in ("name", "when")})


def _references(text, names):
    return any(re.search(rf"\b{re.escape(n)}\b", text) for n in names)


def _aws_tasks(tasks):
    """Tasks that run boto3 or read data derived from a boto3 result."""
    tasks = list(_leaf_tasks(tasks))
    aws_vars, aws = set(), []
    changed = True
    while changed:
        changed = False
        for task in tasks:
            if any(task is t for t in aws):
                continue
            body = _body(task)
            if "import boto3" in body or _references(body, aws_vars - {BOTO3_PROBE}):
                aws.append(task)
                produced = set(task.get("ansible.builtin.set_fact", {}) or {})
                if task.get("register"):
                    produced.add(task["register"])
                aws_vars |= produced
                changed = True
    return aws


@pytest.mark.parametrize(
    "path", sorted(FEATURES_DIR.glob("verify_*.yml")), ids=lambda p: p.stem
)
def test_aws_side_tasks_are_tagged_verify_aws(path):
    untagged = [
        t.get("name", "?")
        for t in _aws_tasks(yaml.safe_load(path.read_text()))
        if "verify_aws" not in (t.get("tags") or [])
    ]
    assert not untagged, (
        f"{path.name}: tag these with verify_aws so the rescue never "
        f"downgrades their failure to WARN: {untagged}"
    )


def test_aws_tag_detection_finds_the_known_aws_checks():
    found = {
        p.stem
        for p in FEATURES_DIR.glob("verify_*.yml")
        if _aws_tasks(yaml.safe_load(p.read_text()))
    }
    assert {
        "verify_audit_logging",
        "verify_byon",
        "verify_etcd_kms",
        "verify_fips",
        "verify_private_network",
    } <= found

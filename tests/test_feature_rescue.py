"""CRD support is decided before checks run; a failed check is always FAIL.

tasks/features/crd_support.yml records features the installed CRD cannot
express as WARN up front, and the playbook skips their checks. The rescue
(tasks/verify_feature_rescue.yml) therefore records every failure as FAIL,
with the failed task's real message.

The runtime tests run the real task files under ansible-playbook, with a stub
`oc` on PATH serving fixture CRDs.
"""

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest
import yaml

BASE_DIR = Path(__file__).resolve().parent.parent
RESCUE_TASKS = BASE_DIR / "tasks/verify_feature_rescue.yml"
SUPPORT_TASKS = BASE_DIR / "tasks/features/crd_support.yml"
PLAYBOOK = BASE_DIR / "playbooks/verify_feature_flags.yml"

needs_ansible = pytest.mark.skipif(
    shutil.which("ansible-playbook") is None or shutil.which("jq") is None,
    reason="ansible-playbook and jq are required",
)

RCP = "rosacontrolplanes.controlplane.cluster.x-k8s.io"
RMP = "rosamachinepools.infrastructure.cluster.x-k8s.io"


def _crd(spec_properties, unserved_properties=None):
    """A CRD whose served version has these spec properties."""
    versions = [
        {
            "name": "v1beta2",
            "served": True,
            "schema": {
                "openAPIV3Schema": {
                    "properties": {"spec": {"properties": spec_properties}}
                }
            },
        }
    ]
    if unserved_properties:
        versions.insert(
            0,
            {
                "name": "v1beta1",
                "served": False,
                "schema": {
                    "openAPIV3Schema": {
                        "properties": {"spec": {"properties": unserved_properties}}
                    }
                },
            },
        )
    return {"spec": {"versions": versions}}


RCP_CRD = _crd(
    {
        "domainPrefix": {"type": "string"},
        "network": {
            "type": "object",
            "properties": {"networkType": {"type": "string"}},
        },
        "subnetGroups": {
            "type": "array",
            "items": {"type": "object", "properties": {"name": {"type": "string"}}},
        },
    },
    # Only an unserved version has fips: the API server would drop it.
    unserved_properties={"fips": {"type": "string"}},
)
RMP_CRD = _crd({"volumeSize": {"type": "integer"}, "fips": {"type": "string"}})


def _play(tmp, variables, tasks, outputs, crds):
    """Run tasks with a stub oc serving `crds` (None = oc fails for that CRD)."""
    bin_dir = tmp / "bin"
    bin_dir.mkdir()
    calls = tmp / "oc-calls.log"
    for name, body in crds.items():
        if body is not None:
            (tmp / f"{name}.json").write_text(json.dumps(body))
    oc = bin_dir / "oc"
    # `oc get crd <name> -o json`: serve <name>.json, fail if it is missing.
    oc.write_text(
        "#!/bin/sh\n"
        f"echo \"$3\" >> '{calls}'\n"
        f"f='{tmp}'/\"$3\".json\n"
        '[ -f "$f" ] || { echo "error: crd $3 not found" >&2; exit 1; }\n'
        'cat "$f"\n'
    )
    oc.chmod(0o755)
    out = tmp / "out.json"
    collect = (
        "{{ {"
        + ", ".join(f"'{o}': {o} | default(None)" for o in outputs)
        + "} | to_json }}"
    )
    play = [
        {
            "hosts": "localhost",
            "connection": "local",
            "gather_facts": False,
            "vars": variables,
            "tasks": tasks
            + [{"ansible.builtin.copy": {"content": collect, "dest": str(out)}}],
        }
    ]
    # playbook_dir must sit next to tasks/, as playbooks/ does.
    (tmp / "play.yml").write_text(yaml.safe_dump(play, sort_keys=False))
    env = dict(os.environ, PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    result = subprocess.run(
        ["ansible-playbook", "-i", "localhost,", str(tmp / "play.yml")],
        cwd=BASE_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    data = json.loads(out.read_text())
    data["oc_calls"] = calls.read_text().split() if calls.exists() else []
    return data


# ----------------------------------------------------------------------------
# CRD support, decided before any check runs
# ----------------------------------------------------------------------------


def _support(requested, field_map, crds):
    with tempfile.TemporaryDirectory(prefix=".crd-support-", dir=BASE_DIR) as tmp:
        return _play(
            Path(tmp),
            {
                "requested_features_list": requested,
                "crd_field_map": {
                    fid: {"crd": crd, "field": field}
                    for fid, (crd, field) in field_map.items()
                },
                "feature_statuses": {},
                "feature_details": {},
            },
            [{"ansible.builtin.include_tasks": str(SUPPORT_TASKS)}],
            ["crd_unsupported_features", "feature_statuses", "feature_details"],
            crds,
        )


@needs_ansible
def test_supported_fields_are_checked_and_unsupported_warn_up_front():
    data = _support(
        ["domain_prefix", "no_cni", "pod_cidr", "kms"],
        {
            "domain_prefix": (RCP, "domainPrefix"),
            "no_cni": (RCP, "network.networkType"),
            # The parent exists, the leaf does not: still unsupported.
            "pod_cidr": (RCP, "network.podCIDR"),
            "kms": (RCP, "etcdEncryptionKMSARN"),
        },
        {RCP: RCP_CRD},
    )
    assert data["crd_unsupported_features"] == ["pod_cidr", "kms"]
    assert data["feature_statuses"] == {"pod_cidr": "warned", "kms": "warned"}
    detail = " ".join(data["feature_details"]["pod_cidr"].split())
    assert f"CRD {RCP} has no field spec.network.podCIDR" in detail
    assert "check not run" in detail


@needs_ansible
def test_field_matching_is_exact_not_by_prefix():
    """`network` exists even though `network.podCIDR`, which starts with it, does not."""
    data = _support(
        ["net", "pod_cidr"],
        {"net": (RCP, "network"), "pod_cidr": (RCP, "network.podCIDR")},
        {RCP: RCP_CRD},
    )
    assert data["crd_unsupported_features"] == ["pod_cidr"]


@needs_ansible
def test_field_under_array_items_is_supported():
    data = _support(["groups"], {"groups": (RCP, "subnetGroups.name")}, {RCP: RCP_CRD})
    assert data["crd_unsupported_features"] == []


@needs_ansible
def test_field_only_in_an_unserved_version_is_unsupported():
    data = _support(["fips"], {"fips": (RCP, "fips")}, {RCP: RCP_CRD})
    assert data["crd_unsupported_features"] == ["fips"]


@needs_ansible
def test_missing_field_in_one_crd_does_not_mark_another_crds_feature():
    """fips is missing from the ROSAControlPlane CRD but present on the pool CRD."""
    data = _support(
        ["cp_fips", "pool_fips"],
        {"cp_fips": (RCP, "fips"), "pool_fips": (RMP, "fips")},
        {RCP: RCP_CRD, RMP: RMP_CRD},
    )
    assert data["crd_unsupported_features"] == ["cp_fips"]


@needs_ansible
def test_unreadable_crd_leaves_its_features_checked():
    """Support is unknown, so the check runs and a failure there is a FAIL."""
    data = _support(
        ["domain_prefix", "disk_size"],
        {"domain_prefix": (RCP, "domainPrefix"), "disk_size": (RMP, "volumeSize")},
        {RCP: None, RMP: RMP_CRD},
    )
    assert data["crd_unsupported_features"] == []
    assert data["feature_statuses"] == {}


@needs_ansible
def test_each_crd_is_read_once():
    data = _support(
        ["a", "b", "c", "d"],
        {
            "a": (RCP, "domainPrefix"),
            "b": (RCP, "network.networkType"),
            "c": (RCP, "etcdEncryptionKMSARN"),
            "d": (RMP, "volumeSize"),
        },
        {RCP: RCP_CRD, RMP: RMP_CRD},
    )
    assert sorted(data["oc_calls"]) == sorted([RCP, RMP])


@needs_ansible
def test_unrequested_and_unmapped_features_are_ignored():
    data = _support(
        ["long_cluster_name", "domain_prefix"],
        {"domain_prefix": (RCP, "domainPrefix"), "kms": (RCP, "etcdEncryptionKMSARN")},
        {RCP: RCP_CRD},
    )
    assert data["crd_unsupported_features"] == []
    assert data["oc_calls"] == [RCP]


@needs_ansible
def test_no_mapped_feature_requested_reads_no_crd():
    data = _support(["long_cluster_name"], {"kms": (RCP, "etcdEncryptionKMSARN")}, {})
    assert data["crd_unsupported_features"] == []
    assert data["oc_calls"] == []


def test_every_mapped_check_is_skipped_when_unsupported():
    """Both guards on each CHECK include: requested, and supported by the CRD."""
    play = yaml.safe_load(PLAYBOOK.read_text())[0]
    field_map = play["vars"]["crd_field_map"]
    tasks = play["tasks"]
    names = [t.get("name", "") for t in tasks]
    support = names.index("Decide which requested features the installed CRDs support")
    first_check = next(i for i, n in enumerate(names) if n.startswith("CHECK:"))
    assert support < first_check, "CRD support must be decided before any check runs"
    for fid in field_map:
        include = next(
            t
            for t in tasks
            if str(t.get("ansible.builtin.include_tasks", "")).endswith(
                f"verify_{fid}.yml"
            )
        )
        when = include.get("when")
        conditions = when if isinstance(when, list) else [when]
        assert f"'{fid}' in requested_features_list" in conditions, fid
        assert f"'{fid}' not in crd_unsupported_features" in conditions, fid


# ----------------------------------------------------------------------------
# Rescue: every failure is a FAIL, with the real message
# ----------------------------------------------------------------------------

FAILING_ASSERT = {
    "name": "Assert value via CRD",
    "ansible.builtin.assert": {"that": ["false"], "fail_msg": "FAIL: got 'x'"},
}


def _rescue(failing_task):
    with tempfile.TemporaryDirectory(prefix=".rescue-", dir=BASE_DIR) as tmp:
        data = _play(
            Path(tmp),
            {
                "requested_features_list": ["feat"],
                "feature_statuses": {},
                "feature_details": {},
            },
            [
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
                }
            ],
            ["feature_statuses", "feature_details"],
            {},
        )
        assert data["oc_calls"] == [], "the rescue must not query the CRD"
        return (
            data["feature_statuses"]["feat"],
            " ".join(data["feature_details"]["feat"].split()),
        )


@needs_ansible
def test_failure_records_the_real_assertion_message():
    status, detail = _rescue(FAILING_ASSERT)
    assert status == "failed"
    assert detail == "value does not match — Assert value via CRD: FAIL: got 'x'"


@needs_ansible
def test_command_failure_reports_last_stderr_line():
    task = {
        "name": "Query OCM",
        "ansible.builtin.command": {
            "argv": ["sh", "-c", "echo first >&2; echo 'HTTP 503 from OCM' >&2; exit 3"]
        },
    }
    status, detail = _rescue(task)
    assert status == "failed"
    assert "Query OCM: HTTP 503 from OCM" in detail
    assert "non-zero return code" not in detail


@needs_ansible
def test_command_failure_without_stderr_falls_back_to_msg():
    task = {"name": "Exit quietly", "ansible.builtin.command": {"argv": ["false"]}}
    _, detail = _rescue(task)
    assert "Exit quietly:" in detail
    # The wording differs between ansible-core releases; don't pin it.
    assert "non-zero return code" in detail


@needs_ansible
def test_no_log_command_output_is_not_recorded():
    task = {
        "name": "Describe KMS key (boto3)",
        "ansible.builtin.command": {
            "argv": ["sh", "-c", "echo SECRET-TOKEN >&2; exit 1"]
        },
        "no_log": True,
    }
    status, detail = _rescue(task)
    assert status == "failed"
    assert "SECRET-TOKEN" not in detail
    assert "Describe KMS key (boto3): output hidden (no_log)" in detail


@needs_ansible
def test_no_log_assert_message_is_not_recorded():
    task = dict(FAILING_ASSERT, no_log=True)
    task["ansible.builtin.assert"] = {"that": ["false"], "fail_msg": "token=SECRET"}
    _, detail = _rescue(task)
    assert "SECRET" not in detail


@needs_ansible
def test_long_messages_are_truncated():
    task = dict(FAILING_ASSERT)
    task["ansible.builtin.assert"] = {"that": ["false"], "fail_msg": "x" * 2000}
    _, detail = _rescue(task)
    assert len(detail) < 400


def test_field_map_names_exactly_the_registry_field():
    """A parent path would call a CRD without the field "supported".

    crd_support.yml treats a feature as supported when its mapped path exists.
    Mapping defaultMachinePoolSpec for defaultMachinePoolSpec.autoscaling would
    pass on a CRD without autoscaling, run the check, and report a platform
    limitation as a FAIL.
    """
    registry = yaml.safe_load(
        (BASE_DIR / "templates/schemas/feature-registry.yml").read_text()
    )
    k8s_fields = {
        f["id"]: f.get("k8s_field", "").removeprefix(".spec.")
        for suite in registry.get("suites", [])
        for f in suite.get("features", [])
    }
    field_map = yaml.safe_load(PLAYBOOK.read_text())[0]["vars"]["crd_field_map"]
    mismatched = {
        fid: (m["field"], k8s_fields[fid])
        for fid, m in field_map.items()
        if k8s_fields.get(fid) and m["field"] != k8s_fields[fid]
    }
    assert not mismatched, f"crd_field_map field != registry k8s_field: {mismatched}"

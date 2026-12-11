"""Checks target the right pool, region and kubeconfig file.

Setup queries the OCM node pools once and selects the cluster's own pool by its
OCM id (rmp.spec.nodePoolName) and the default pools by exact name; the checks
read those facts, never a pool by position. The region comes from the cluster.

The runtime tests run the real tasks under ansible-playbook with the OCM data
supplied as inputs, so no network or cluster is needed.
"""

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest
import yaml

BASE_DIR = Path(__file__).resolve().parent.parent
FEATURES_DIR = BASE_DIR / "tasks/features"
SETUP_TASKS = FEATURES_DIR / "setup_feature_verification.yml"

needs_ansible = pytest.mark.skipif(
    shutil.which("ansible-playbook") is None, reason="ansible-playbook not installed"
)

POOL_NAME = "ci-np"


def _pool(pool_id, size=300, surge=1, unavailable=0, autoscaling=None):
    pool = {
        "id": pool_id,
        "aws_node_pool": {"root_volume": {"size": size}},
        "management_upgrade": {
            "max_surge": str(surge),
            "max_unavailable": str(unavailable),
        },
    }
    if autoscaling:
        pool["autoscaling"] = {
            "min_replica": autoscaling[0],
            "max_replica": autoscaling[1],
        }
    return pool


def _run(tasks, variables, outputs):
    with tempfile.TemporaryDirectory(prefix=".targeting-", dir=BASE_DIR) as tmp:
        out = Path(tmp) / "out.json"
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
        playbook = Path(tmp) / "play.yml"
        playbook.write_text(yaml.safe_dump(play, sort_keys=False))
        result = subprocess.run(
            ["ansible-playbook", "-i", "localhost,", str(playbook)],
            cwd=BASE_DIR,
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        return json.loads(out.read_text())


def _setup_tasks(*names):
    tasks = [
        t for t in yaml.safe_load(SETUP_TASKS.read_text()) if t.get("name") in names
    ]
    assert len(tasks) == len(names), f"setup is missing one of {names}"
    return tasks


# ----------------------------------------------------------------------------
# Setup facts
# ----------------------------------------------------------------------------


def _pool_facts(pools, status=200, ocm_available=True):
    return _run(
        _setup_tasks("Set OCM node pool facts"),
        {
            "ocm_available": ocm_available,
            "ocm_node_pools_query": {"status": status, "json": {"items": pools}},
            "rmp": {"metadata": {"name": "c1"}, "spec": {"nodePoolName": POOL_NAME}},
        },
        [
            "ocm_node_pools_status",
            "ocm_rmp_pool_name",
            "ocm_rmp_pools",
            "ocm_default_pools",
        ],
    )


@needs_ansible
def test_own_pool_and_default_pools_are_selected_by_name():
    pools = [
        _pool("workers-0"),
        _pool("workers-extra"),
        _pool(POOL_NAME),
        _pool("workers-1"),
    ]
    data = _pool_facts(pools)
    assert data["ocm_node_pools_status"] == 200
    assert data["ocm_rmp_pool_name"] == POOL_NAME
    assert [p["id"] for p in data["ocm_rmp_pools"]] == [POOL_NAME]
    # workers-extra starts with "workers-" but is not a default pool.
    assert [p["id"] for p in data["ocm_default_pools"]] == ["workers-0", "workers-1"]


@needs_ansible
def test_single_default_pool_named_workers_is_a_default_pool():
    data = _pool_facts([_pool("workers"), _pool("workers2")])
    assert [p["id"] for p in data["ocm_default_pools"]] == ["workers"]


@needs_ansible
def test_failed_query_yields_no_pools_and_keeps_the_status():
    data = _pool_facts([_pool(POOL_NAME)], status=503)
    assert data["ocm_node_pools_status"] == 503
    assert data["ocm_rmp_pools"] == []
    assert data["ocm_default_pools"] == []


@needs_ansible
def test_pool_status_is_zero_without_ocm():
    data = _pool_facts([], status=200, ocm_available=False)
    assert data["ocm_node_pools_status"] == 0


@needs_ansible
@pytest.mark.parametrize(
    "rcp_region, aws_region, expected",
    [
        ("eu-west-1", "us-west-2", "eu-west-1"),
        ("", "us-east-2", "us-east-2"),
        (None, None, "us-west-2"),
    ],
)
def test_region_comes_from_the_cluster(rcp_region, aws_region, expected):
    spec = {} if rcp_region is None else {"region": rcp_region}
    variables = {"rcp": {"spec": spec}}
    if aws_region is not None:
        variables["aws_region"] = aws_region
    data = _run(
        _setup_tasks("Set the cluster region for AWS-side checks"),
        variables,
        ["cluster_region"],
    )
    assert data["cluster_region"] == expected


# ----------------------------------------------------------------------------
# The checks, run for real against those facts
# ----------------------------------------------------------------------------


def _check(
    feature, pools, status=200, ocm_available=True, rmp_spec=None, rcp_spec=None
):
    """Run verify_<feature>.yml; return (status, detail) it recorded."""
    pools_by_id = {p["id"]: p for p in pools}
    data = _run(
        [
            {
                "ansible.builtin.include_tasks": str(
                    FEATURES_DIR / f"verify_{feature}.yml"
                )
            }
        ],
        {
            "requested_features_list": [feature],
            "feature_statuses": {},
            "feature_details": {},
            "ocm_available": ocm_available,
            "ocm_cluster": {},
            "ocm_node_pools_status": status if ocm_available else 0,
            "ocm_rmp_pool_name": POOL_NAME,
            "ocm_rmp_pools": (
                [pools_by_id[POOL_NAME]]
                if POOL_NAME in pools_by_id and status == 200
                else []
            ),
            # The same exact-name rule setup applies.
            "ocm_default_pools": (
                [p for p in pools if re.fullmatch(r"workers(-[0-9]+)?", p["id"])]
                if status == 200
                else []
            ),
            "rmp": {"metadata": {"name": "c1"}, "spec": rmp_spec or {}},
            "rcp": {"spec": rcp_spec or {}},
        },
        ["feature_statuses", "feature_details"],
    )
    return data["feature_statuses"][feature], " ".join(
        data["feature_details"][feature].split()
    )


@needs_ansible
def test_disk_size_passes_when_ocm_matches_the_crd():
    status, _ = _check(
        "disk_size",
        [_pool("workers-0", size=500), _pool(POOL_NAME, size=300)],
        rmp_spec={"volumeSize": 300},
    )
    assert status == "passed"


@needs_ansible
def test_disk_size_fails_when_ocm_disagrees_with_the_crd():
    """The cross-check used to read the wrong field with failed_when: false."""
    status, detail = _check(
        "disk_size", [_pool(POOL_NAME, size=150)], rmp_spec={"volumeSize": 300}
    )
    assert status == "failed"
    assert f"OCM node pool '{POOL_NAME}' root volume is 150 GiB" in detail


@needs_ansible
def test_disk_size_fails_when_the_node_pool_query_failed():
    status, detail = _check(
        "disk_size", [_pool(POOL_NAME)], status=503, rmp_spec={"volumeSize": 300}
    )
    assert status == "failed"
    assert "HTTP 503" in detail


@needs_ansible
def test_disk_size_without_ocm_checks_the_crd_only():
    status, _ = _check(
        "disk_size", [], ocm_available=False, rmp_spec={"volumeSize": 300}
    )
    assert status == "passed"


@needs_ansible
def test_parallel_upgrade_reads_the_clusters_own_pool():
    """A default pool listed first must not be read instead of this cluster's pool."""
    pools = [_pool("workers-0", surge=5), _pool(POOL_NAME, surge=1, unavailable=0)]
    status, _ = _check("parallel_upgrade", pools)
    assert status == "passed"
    status, detail = _check(
        "parallel_upgrade", [_pool("workers-0", surge=1), _pool(POOL_NAME, surge=5)]
    )
    assert status == "failed"
    assert f"OCM node pool '{POOL_NAME}' upgrade config" in detail


@needs_ansible
def test_parallel_upgrade_without_ocm_falls_back_to_the_crd():
    status, _ = _check(
        "parallel_upgrade",
        [],
        ocm_available=False,
        rmp_spec={
            "updateConfig": {"rollingUpdate": {"maxSurge": 1, "maxUnavailable": 0}}
        },
    )
    assert status == "passed"


@needs_ansible
def test_default_autoscaling_ignores_extra_pools():
    pools = [
        _pool("workers-0", autoscaling=(1, 2)),
        _pool("workers-1", autoscaling=(1, 2)),
        # An extra autoscaling pool would push the sum to min=4, max=6.
        _pool("workers-extra", autoscaling=(2, 2)),
    ]
    rcp_spec = {
        "defaultMachinePoolSpec": {"autoscaling": {"minReplicas": 2, "maxReplicas": 4}}
    }
    data_vars = {
        "ocm_cluster": {
            "nodes": {"autoscale_compute": {"min_replicas": 2, "max_replicas": 4}}
        }
    }
    status, detail = _check_with(
        "default_autoscaling",
        pools,
        rcp_spec,
        data_vars,
        {"mp_min_replicas": 2, "mp_max_replicas": 4},
    )
    assert status == "passed", detail


def _check_with(feature, pools, rcp_spec, extra_vars, inputs):
    """Like _check, with extra variables (OCM cluster object, inputs)."""
    data = _run(
        [
            {
                "ansible.builtin.include_tasks": str(
                    FEATURES_DIR / f"verify_{feature}.yml"
                )
            }
        ],
        {
            "requested_features_list": [feature],
            "feature_statuses": {},
            "feature_details": {},
            "ocm_available": True,
            "ocm_node_pools_status": 200,
            "ocm_rmp_pool_name": POOL_NAME,
            "ocm_rmp_pools": [],
            "ocm_default_pools": [
                p for p in pools if p["id"] in ("workers-0", "workers-1")
            ],
            "rmp": {"metadata": {"name": "c1"}, "spec": {}},
            "rcp": {"spec": rcp_spec},
            **extra_vars,
            **inputs,
        },
        ["feature_statuses", "feature_details"],
    )
    return data["feature_statuses"][feature], " ".join(
        data["feature_details"][feature].split()
    )


# ----------------------------------------------------------------------------
# Static guards
# ----------------------------------------------------------------------------


def test_no_check_queries_node_pools_itself():
    """Setup queries once; a check reading its own copy could pick a pool by position."""
    offenders = [
        p.name
        for p in FEATURES_DIR.glob("verify_*.yml")
        if "/node_pools" in p.read_text()
    ]
    assert offenders == []


def test_no_check_indexes_a_pool_by_position():
    offenders = [
        p.name
        for p in FEATURES_DIR.glob("verify_*.yml")
        if "['items'][0]" in p.read_text() or ".items[0]" in p.read_text()
    ]
    assert offenders == []


def test_aws_checks_use_the_cluster_region():
    for path in FEATURES_DIR.glob("verify_*.yml"):
        text = path.read_text()
        if "verify_region:" in text:
            assert 'verify_region: "{{ cluster_region }}"' in text, path.name


def test_checks_write_no_fixed_tmp_files():
    offenders = [
        p.name for p in FEATURES_DIR.glob("verify_*.yml") if "/tmp/" in p.read_text()
    ]
    assert offenders == []

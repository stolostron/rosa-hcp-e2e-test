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
import sys
import tempfile
from pathlib import Path

import pytest
import yaml

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR / "scripts"))
import resolve_template  # noqa: E402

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


def _check_with(feature, pools, rcp_spec, extra_vars, inputs, ocm_available=True):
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
            "ocm_available": ocm_available,
            "ocm_node_pools_status": 200 if ocm_available else 0,
            "ocm_rmp_pool_name": POOL_NAME,
            "ocm_rmp_pools": [p for p in pools if p["id"] == POOL_NAME],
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


# ----------------------------------------------------------------------------
# Input -> template -> check agree
# ----------------------------------------------------------------------------

PAIR_TEMPLATES = [
    Path(resolve_template.resolve(version, "rosa-controlplane", "features")["path"])
    for version in ("4.21", "4.22", "5.0")
]


def test_parallel_upgrade_input_drives_max_surge():
    """`parallel_node_upgrade: 2` must render maxSurge 2, not the hardcoded 1."""
    for path in PAIR_TEMPLATES:
        assert (
            "maxSurge: {{ max_surge | default(parallel_node_upgrade) }}"
            in path.read_text()
        ), path


def test_volume_size_is_emitted_explicitly():
    """The CRD has no server default, so an unset input must still render 300."""
    for path in PAIR_TEMPLATES:
        assert (
            "volumeSize: {{ root_volume_size | default(300) }}" in path.read_text()
        ), path


@needs_ansible
def test_parallel_upgrade_expects_the_requested_parallelism():
    pools = [_pool(POOL_NAME, surge=2)]
    status, _ = _check_with(
        "parallel_upgrade", pools, {}, {}, {"parallel_node_upgrade": 2}
    )
    assert status == "passed"
    status, detail = _check_with(
        "parallel_upgrade",
        [_pool(POOL_NAME, surge=1)],
        {},
        {},
        {"parallel_node_upgrade": 2},
    )
    assert status == "failed"
    assert "maxSurge=2" in detail


@needs_ansible
def test_parallel_upgrade_max_surge_override_wins():
    status, _ = _check_with(
        "parallel_upgrade",
        [_pool(POOL_NAME, surge=3)],
        {},
        {},
        {"parallel_node_upgrade": 2, "max_surge": 3},
    )
    assert status == "passed"


@needs_ansible
@pytest.mark.parametrize(
    "inputs, expected",
    [
        # Same precedence as create_rosa_hcp_cluster.yml: domain_prefix, then
        # name_prefix, then a <prefix>-rosa-hcp cluster name (suite 21's
        # convention when it only receives cluster_name).
        ({"domain_prefix": "dom1", "name_prefix": "np1"}, "dom1"),
        ({"name_prefix": "np1"}, "np1"),
        ({"cluster_name": "cl1-rosa-hcp"}, "cl1"),
    ],
)
def test_domain_prefix_mirrors_the_provisioning_derivation(inputs, expected):
    status, _ = _check_with(
        "domain_prefix", [], {}, {"ocm_cluster": {"domain_prefix": expected}}, inputs
    )
    assert status == "passed", expected


@needs_ansible
def test_domain_prefix_fails_on_a_different_value():
    status, _ = _check_with(
        "domain_prefix",
        [],
        {},
        {"ocm_cluster": {"domain_prefix": "other"}},
        {"name_prefix": "np1"},
    )
    assert status == "failed"


@needs_ansible
def test_domain_prefix_without_a_requested_value_checks_shape_only():
    """Provisioning generates test-<random> when neither input is supplied.

    Suite 21 cannot know that value, so a valid one passes without an
    equality check, but an invalid shape still fails.
    """
    status, _ = _check_with(
        "domain_prefix",
        [],
        {},
        {"ocm_cluster": {"domain_prefix": "test-98765"}},
        {"cluster_name": "test-rosa-hcp-123456"},
    )
    assert status == "passed"

    status, _ = _check_with(
        "domain_prefix", [], {}, {"ocm_cluster": {"domain_prefix": "x" * 16}}, {}
    )
    assert status == "failed"


@needs_ansible
def test_domain_prefix_checks_the_crd_when_ocm_is_unavailable():
    status, _ = _check_with(
        "domain_prefix",
        [],
        {"domainPrefix": "np1"},
        {},
        {"name_prefix": "np1"},
        ocm_available=False,
    )
    assert status == "passed"

    status, _ = _check_with(
        "domain_prefix",
        [],
        {"domainPrefix": "other"},
        {},
        {"name_prefix": "np1"},
        ocm_available=False,
    )
    assert status == "failed"


@needs_ansible
def test_image_registry_checks_the_input_that_fills_each_list():
    rcp_spec = {
        "clusterRegistryConfig": {
            "allowedRegistriesForImport": [{"domainName": "import.example.com"}],
            "registrySources": {"allowedRegistries": ["allowed.example.com"]},
        }
    }
    inputs = {
        "registry_domain": "import.example.com",
        "allowed_registry": "allowed.example.com",
    }
    status, _ = _check_with(
        "image_registry", [], rcp_spec, {}, inputs, ocm_available=False
    )
    assert status == "passed"
    # The old check compared registry_domain against allowedRegistries.
    status, detail = _check_with(
        "image_registry",
        [],
        rcp_spec,
        {},
        {
            "registry_domain": "import.example.com",
            "allowed_registry": "other.example.com",
        },
        ocm_available=False,
    )
    assert status == "failed"
    # The message names the inputs each list is checked against.
    assert "other.example.com (allowed registries)" in detail


@needs_ansible
def test_additional_tags_cross_checks_custom_tags_in_ocm():
    rcp_spec = {
        "additionalTags": {
            "env": "test",
            "purpose": "p",
            "automated": "true",
            "Team": "PICS",
        }
    }
    tags = {"env": "test", "automated": "true", "Team": "PICS"}
    status, _ = _check_with(
        "additional_tags",
        [],
        rcp_spec,
        {"ocm_cluster": {"aws": {"tags": tags}}},
        {"additional_tags": {"Team": "PICS"}},
    )
    assert status == "passed"
    del tags["Team"]
    status, detail = _check_with(
        "additional_tags",
        [],
        rcp_spec,
        {"ocm_cluster": {"aws": {"tags": tags}}},
        {"additional_tags": {"Team": "PICS"}},
    )
    assert status == "failed"
    # A looped assert reports the task; the rescue records its name.
    assert "Cross-check custom tags via OCM API" in detail


@needs_ansible
def test_etcd_kms_checks_ocm_uses_the_key():
    arn = "arn:aws:kms:us-east-1:123456789012:key/abc"
    inputs = {"etcd_encryption_kms_arn": arn, "boto3_check": {"rc": 1}}
    status, _ = _check_with(
        "etcd_kms",
        [],
        {},
        {"ocm_cluster": {"aws": {"etcd_encryption": {"kms_key_arn": arn}}}},
        inputs,
    )
    assert status == "passed"
    status, detail = _check_with(
        "etcd_kms",
        [],
        {},
        {
            "ocm_cluster": {
                "aws": {
                    "etcd_encryption": {
                        "kms_key_arn": "arn:aws:kms:us-east-1:1:key/other"
                    }
                }
            }
        },
        inputs,
    )
    assert status == "failed"
    assert "not using the requested key" in detail


def test_etcd_kms_boto3_failure_is_reported_not_raised():
    text = (FEATURES_DIR / "verify_etcd_kms.yml").read_text()
    assert "failed_when: false" in text
    assert "KMS describe-key failed" in text

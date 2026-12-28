"""Characterization tests for the versioned templates.

Render every template the resolver can select and parse the result. Explicit
version-specific expectations keep a template move from silently dropping a
resource or field.
"""

import re
import sys
from pathlib import Path

import pytest
import yaml
from jinja2 import Environment, FileSystemLoader, Undefined

BASE_DIR = Path(__file__).resolve().parent.parent
VERSIONS_DIR = BASE_DIR / "templates" / "versions"
sys.path.insert(0, str(BASE_DIR / "scripts"))
import resolve_template  # noqa: E402

CONTROL_PLANE_VERSIONS = ("4.20", "4.21", "4.22", "5.0")
CONTROL_PLANE_TEMPLATES = (
    "rosa-controlplane-only.yaml.j2",
    "rosa-combined-automation.yaml.j2",
)
NETWORK_VERSIONS = ("4.19", "4.20", "4.21", "4.22", "5.0")
ROLE_VERSIONS = ("4.18", "4.19", "4.20", "4.21", "4.22", "5.0")
CLUSTER_CONFIG_VERSIONS = ("4.18", "4.19", "4.20")

# Files the resolver can select. Keeping this inventory explicit makes a newly
# orphaned template fail CI.
EXPECTED_VERSION_FILES = {
    "4.18/cluster-configs/rosa-control-plane.yaml.j2",
    "4.18/features/rosa-role-config.yaml.j2",
    "4.19/cluster-configs/rosa-control-plane.yaml.j2",
    "4.19/features/rosa-network-config.yaml.j2",
    "4.19/features/rosa-role-config.yaml.j2",
    "4.20/cluster-configs/rosa-control-plane.yaml.j2",
    "4.20/features/rosa-combined-automation.yaml.j2",
    "4.20/features/rosa-controlplane-only.yaml.j2",
    "4.20/features/rosa-network-config.yaml.j2",
    "4.20/features/rosa-role-config.yaml.j2",
    "4.21/features/rosa-combined-automation.yaml.j2",
    "4.21/features/rosa-controlplane-only.yaml.j2",
    "4.21/features/rosa-network-config.yaml.j2",
    "4.21/features/rosa-role-config.yaml.j2",
    "4.22/features/rosa-combined-automation.yaml.j2",
    "4.22/features/rosa-controlplane-only.yaml.j2",
    "4.22/features/rosa-network-config.yaml.j2",
    "4.22/features/rosa-role-config.yaml.j2",
    "5.0/features/rosa-combined-automation.yaml.j2",
    "5.0/features/rosa-controlplane-only.yaml.j2",
    "5.0/features/rosa-network-config.yaml.j2",
    "5.0/features/rosa-no-cni-cluster.yaml.j2",
    "5.0/features/rosa-private-cluster.yaml.j2",
    "5.0/features/rosa-role-config.yaml.j2",
}

BASE_VARS = {
    "cluster_name": "test-cluster",
    "rosa_hcp_namespace": "test-ns",
    "aws_region": "us-west-2",
    "aws_account_id": "111122223333",
    "deployment_mode": "mce",
    "domain_prefix": "test",
    "rosa_role_prefix": "test",
    "rosa_creds_secret": "rosa-creds-secret",
    "capa_namespace": "capa-system",
    "channel_group": "stable",
    "machine_pool": {
        "instance_type": "m5.xlarge",
        "min_replicas": 2,
        "max_replicas": 2,
        "replicas": 2,
    },
    "cluster_network": {
        "machine_cidr": "10.0.0.0/16",
        "pod_cidr": "10.128.0.0/14",
        "service_cidr": "172.30.0.0/16",
    },
    "rosa_network_config": {
        "identity_name": "default",
        "cidr_block": "10.0.0.0/16",
        "availability_zones": ["us-west-2a", "us-west-2b"],
        "tags": {"Environment": "test"},
    },
    "rosa_role_config": {
        "identity_name": "default",
        "prefix": "test",
        "version": "4.22.0",
        "enabled": True,
    },
    "availability_zones_list": ["us-west-2a", "us-west-2b"],
    "ansible_date_time": {"iso8601": "2026-01-01T00:00:00Z"},
}


def _render(path, version, extra_vars=None):
    env = Environment(
        loader=FileSystemLoader(str(path.parent)),
        undefined=Undefined,
    )
    env.filters["regex_replace"] = lambda value, pattern, repl="": re.sub(
        pattern, repl, str(value)
    )
    env.filters["bool"] = lambda value: str(value).lower() in (
        "true",
        "yes",
        "on",
        "1",
    )
    env.filters["quote"] = lambda value: f'"{value}"'
    env.globals["lookup"] = lambda _kind, *args: "2026-01-01T00:00:00Z"

    variables = dict(BASE_VARS)
    variables.update(
        {
            "openshift_version": f"{version}.0",
            "rcp_version": f"{version}.0",
            "capi_core_api_version": "v1beta1",
        }
    )
    if extra_vars:
        variables.update(extra_vars)
    rendered = env.get_template(path.name).render(**variables)
    return [doc for doc in yaml.safe_load_all(rendered) if doc]


def _by_kind(documents):
    return {document["kind"]: document for document in documents}


def _version_template(version, name, category="features"):
    resolved = resolve_template.resolve(
        version, name.removesuffix(".yaml.j2"), category
    )
    return Path(resolved["path"])


def test_version_template_inventory_has_no_orphans():
    actual = {
        path.relative_to(VERSIONS_DIR).as_posix()
        for path in VERSIONS_DIR.rglob("*")
        if path.is_file()
    }
    assert actual == EXPECTED_VERSION_FILES


@pytest.mark.parametrize("version", CONTROL_PLANE_VERSIONS)
@pytest.mark.parametrize("template_name", CONTROL_PLANE_TEMPLATES)
@pytest.mark.parametrize("capi_api", ["v1beta1", "v1beta2"])
def test_control_plane_contract(version, template_name, capi_api):
    path = _version_template(version, template_name)
    documents = _by_kind(_render(path, version, {"capi_core_api_version": capi_api}))

    assert {
        "ManagedCluster",
        "Cluster",
        "ROSACluster",
        "ROSAControlPlane",
        "MachinePool",
        "ROSAMachinePool",
    } <= documents.keys()

    control_plane = documents["ROSAControlPlane"]
    assert control_plane["apiVersion"] == "controlplane.cluster.x-k8s.io/v1beta2"
    assert control_plane["spec"]["version"] == f"{version}.0"
    assert control_plane["spec"]["rosaRoleConfigRef"]["name"] == "test-cluster-roles"
    assert documents["ROSAMachinePool"]["spec"]["version"] == f"{version}.0"

    # 4.20 and 4.21 use v1beta1 for core CAPI resources. Later versions use
    # the value detected on the hub.
    expected_capi = "v1beta1" if version in {"4.20", "4.21"} else capi_api
    assert documents["Cluster"]["apiVersion"] == f"cluster.x-k8s.io/{expected_capi}"


@pytest.mark.parametrize("version", CONTROL_PLANE_VERSIONS)
def test_combined_automation_resource_contract(version):
    path = _version_template(version, "rosa-combined-automation.yaml.j2")
    documents = _by_kind(_render(path, version))

    # 4.20/4.21 create automation resources inline. 4.22/5.0 reference the
    # resources created by the provisioning tasks.
    inline = version in {"4.20", "4.21"}
    assert ("ROSANetwork" in documents) is inline
    assert ("ROSARoleConfig" in documents) is inline


@pytest.mark.parametrize(
    "template_name,extra_vars,expected",
    [
        (
            "rosa-private-cluster.yaml.j2",
            {
                "private": True,
                "cluster_private_subnets": ["subnet-1234abcd"],
                "rosa_network_subnets": [
                    {
                        "availabilityZone": "us-west-2a",
                        "privateSubnet": "subnet-1234abcd",
                    }
                ],
            },
            ("endpointAccess", "Private"),
        ),
        (
            "rosa-no-cni-cluster.yaml.j2",
            {"no_cni": True},
            ("network", "networkType", "Other"),
        ),
    ],
)
def test_dedicated_50_template_contract(template_name, extra_vars, expected):
    path = _version_template("5.0", template_name)
    documents = _by_kind(_render(path, "5.0", extra_vars))

    assert {"ROSANetwork", "ROSARoleConfig", "ROSAControlPlane"} <= documents.keys()
    control_plane = documents["ROSAControlPlane"]["spec"]
    if len(expected) == 2:
        field, value = expected
        assert control_plane[field] == value
        assert control_plane["subnets"] == ["subnet-1234abcd"]
        assert control_plane["availabilityZones"] == ["us-west-2a"]
    else:
        field, subfield, value = expected
        assert control_plane[field][subfield] == value


@pytest.mark.parametrize("version", NETWORK_VERSIONS)
def test_network_contract(version):
    path = _version_template(version, "rosa-network-config.yaml.j2")
    documents = _by_kind(_render(path, version))

    network = documents["ROSANetwork"]
    assert network["apiVersion"] == "infrastructure.cluster.x-k8s.io/v1beta2"
    assert network["spec"]["region"] == "us-west-2"
    assert network["spec"]["availabilityZones"] == ["us-west-2a", "us-west-2b"]

    # 4.19/4.20 use tags; 4.21+ uses stackTags.
    expected_key = "tags" if version in {"4.19", "4.20"} else "stackTags"
    assert expected_key in network["spec"]


@pytest.mark.parametrize("version", ROLE_VERSIONS)
def test_role_config_contract(version):
    path = _version_template(version, "rosa-role-config.yaml.j2")
    documents = _by_kind(_render(path, version))

    role = documents["ROSARoleConfig"]
    if version == "4.18":
        assert role["apiVersion"] == "infrastructure.cluster.x-k8s.io/v1beta1"
        assert role["spec"]["awsAccountId"] == "111122223333"
    else:
        assert role["apiVersion"] == "infrastructure.cluster.x-k8s.io/v1beta2"
        assert role["spec"]["accountRoleConfig"]["version"] == f"{version}.0"

    assert ("credentialsSecretRef" in role["spec"]) is (version in {"4.19", "4.20"})


@pytest.mark.parametrize("version", CLUSTER_CONFIG_VERSIONS)
def test_cluster_config_contract(version):
    path = _version_template(version, "rosa-control-plane.yaml.j2", "cluster-configs")
    documents = _by_kind(_render(path, version, {"availability_zones": ["a", "b"]}))

    control_plane = documents["ROSAControlPlane"]
    assert control_plane["apiVersion"] == "controlplane.cluster.x-k8s.io/v1beta2"
    assert control_plane["spec"]["version"] == f"{version}.0"
    assert control_plane["spec"]["endpointAccess"] in {"Public", "Private"}


COMMON_DIR = BASE_DIR / "templates" / "common"


def test_shared_base_inventory():
    assert {path.name for path in COMMON_DIR.iterdir() if path.is_file()} == {
        "rosa-controlplane.yaml.j2",
        "rosa-network-config.yaml.j2",
        "rosa-ocm-role.yaml.j2",
        "rosa-role-config.yaml.j2",
    }


@pytest.mark.parametrize("capi_api", ["v1beta1", "v1beta2"])
def test_controlplane_base_contract(capi_api):
    documents = _by_kind(
        _render(
            COMMON_DIR / "rosa-controlplane.yaml.j2",
            "4.22",
            {"capi_core_api_version": capi_api},
        )
    )

    assert {
        "ManagedCluster",
        "Cluster",
        "ROSACluster",
        "ROSAControlPlane",
        "MachinePool",
        "ROSAMachinePool",
    } == documents.keys()
    assert "ROSANetwork" not in documents
    assert "ROSARoleConfig" not in documents

    control_plane = documents["ROSAControlPlane"]
    assert (
        control_plane["metadata"]["labels"]["automation.acm.redhat.com/test-case"]
        == "ACM-21174-ControlPlane"
    )
    assert control_plane["spec"]["version"] == "4.22.0"
    assert control_plane["spec"]["endpointAccess"] == "Public"
    assert control_plane["spec"]["additionalTags"]["purpose"] == (
        "rosa-hcp-automation-testing"
    )
    assert documents["Cluster"]["apiVersion"] == f"cluster.x-k8s.io/{capi_api}"
    assert documents["ROSAMachinePool"]["spec"]["version"] == "4.22.0"


def test_controlplane_base_private_contract():
    documents = _by_kind(
        _render(
            COMMON_DIR / "rosa-controlplane.yaml.j2",
            "5.0",
            {
                "private": True,
                "template_test_case": "ACM-21174-Private",
                "template_test_case_tag": True,
                "purpose_tag": "acm21174-combined-testing",
                "cluster_private_subnets": ["subnet-1234abcd"],
                "rosa_network_subnets": [
                    {
                        "availabilityZone": "us-west-2a",
                        "privateSubnet": "subnet-1234abcd",
                    }
                ],
            },
        )
    )

    control_plane = documents["ROSAControlPlane"]
    assert (
        control_plane["metadata"]["labels"]["automation.acm.redhat.com/test-case"]
        == "ACM-21174-Private"
    )
    assert control_plane["spec"]["endpointAccess"] == "Private"
    assert control_plane["spec"]["subnets"] == ["subnet-1234abcd"]
    assert control_plane["spec"]["availabilityZones"] == ["us-west-2a"]
    assert control_plane["spec"]["additionalTags"]["TestCase"] == ("ACM-21174-Private")
    assert control_plane["spec"]["additionalTags"]["purpose"] == (
        "acm21174-combined-testing"
    )
    assert "rosaNetworkRef" not in control_plane["spec"]


def test_controlplane_base_no_cni_contract():
    documents = _by_kind(
        _render(
            COMMON_DIR / "rosa-controlplane.yaml.j2",
            "5.0",
            {
                "no_cni": True,
                "template_test_case": "ACM-21174-NoCNI",
                "template_test_case_tag": True,
                "purpose_tag": "acm21174-combined-testing",
            },
        )
    )

    control_plane = documents["ROSAControlPlane"]
    assert (
        control_plane["metadata"]["labels"]["automation.acm.redhat.com/test-case"]
        == "ACM-21174-NoCNI"
    )
    assert control_plane["spec"]["network"]["networkType"] == "Other"
    assert control_plane["spec"]["additionalTags"]["TestCase"] == "ACM-21174-NoCNI"
    assert control_plane["spec"]["additionalTags"]["purpose"] == (
        "acm21174-combined-testing"
    )
    assert control_plane["spec"]["rosaNetworkRef"]["name"] == "test-cluster-network"


def test_controlplane_base_combined_contract():
    documents = _by_kind(
        _render(
            COMMON_DIR / "rosa-controlplane.yaml.j2",
            "4.22",
            {
                "template_test_case": "ACM-21174-Combined",
                "purpose_tag": "acm21174-combined-testing",
                "role_automation": False,
                "machine_pool_default_replicas": 3,
                "channel": "fast",
                "channel_group": "candidate",
                "machine_pool": {},
            },
        )
    )

    control_plane = documents["ROSAControlPlane"]
    assert (
        control_plane["metadata"]["labels"]["automation.acm.redhat.com/test-case"]
        == "ACM-21174-Combined"
    )
    for document in documents.values():
        assert (
            document["metadata"]["labels"]["automation.acm.redhat.com/role-automation"]
            == "false"
        )
    assert control_plane["spec"]["channel"] == "fast"
    assert control_plane["spec"]["channelGroup"] == "candidate"
    assert control_plane["spec"]["additionalTags"]["purpose"] == (
        "acm21174-combined-testing"
    )
    assert documents["MachinePool"]["spec"]["replicas"] == 3


def test_controlplane_base_feature_contract():
    documents = _by_kind(
        _render(
            COMMON_DIR / "rosa-controlplane.yaml.j2",
            "4.22",
            {
                "fips": True,
                "external_oidc": True,
                "oidc_issuer_url": "https://issuer.example.com",
                "oidc_client_id": "client-id",
                "etcd_encryption_kms_arn": (
                    "arn:aws:kms:us-west-2:111122223333:key/test"
                ),
                "image_registry_config": True,
                "log_forward_enabled": True,
                "log_forward_s3_bucket": "test-bucket",
                "default_autoscaling": True,
                "additional_security_groups": ["sg-0123456789abcdef0"],
                "spot_max_price": "0.50",
                "additional_tags": {"Team": "PICS"},
                "parallel_node_upgrade": 2,
            },
        )
    )

    control_plane = documents["ROSAControlPlane"]["spec"]
    assert control_plane["fips"] == "Enabled"
    assert control_plane["enableExternalAuthProviders"] is True
    assert control_plane["externalAuthProviders"][0]["issuer"]["issuerURL"] == (
        "https://issuer.example.com"
    )
    assert control_plane["etcdEncryptionKMSARN"] == (
        "arn:aws:kms:us-west-2:111122223333:key/test"
    )
    assert control_plane["clusterRegistryConfig"]["registrySources"] == {
        "allowedRegistries": ["quay.io"]
    }
    assert control_plane["s3LogForwarder"]["s3ConfigBucketName"] == "test-bucket"
    assert control_plane["defaultMachinePoolSpec"]["autoscaling"] == {
        "minReplicas": 2,
        "maxReplicas": 4,
    }
    assert control_plane["additionalTags"]["Team"] == "PICS"

    machine_pool = documents["ROSAMachinePool"]["spec"]
    assert machine_pool["additionalSecurityGroups"] == ["sg-0123456789abcdef0"]
    assert machine_pool["spotMarketOptions"] == {"maxPrice": "0.50"}
    assert machine_pool["updateConfig"]["rollingUpdate"] == {
        "maxSurge": 2,
        "maxUnavailable": 0,
    }


def test_network_base_contract():
    documents = _by_kind(_render(COMMON_DIR / "rosa-network-config.yaml.j2", "4.22"))

    network = documents["ROSANetwork"]
    assert network["apiVersion"] == "infrastructure.cluster.x-k8s.io/v1beta2"
    assert network["spec"]["stackTags"] == {"Environment": "test"}
    assert "tags" not in network["spec"]


def test_role_base_contract():
    documents = _by_kind(_render(COMMON_DIR / "rosa-role-config.yaml.j2", "4.22"))

    role = documents["ROSARoleConfig"]
    assert role["apiVersion"] == "infrastructure.cluster.x-k8s.io/v1beta2"
    assert role["spec"]["accountRoleConfig"]["version"] == "4.22.0"
    assert role["spec"]["accountRoleConfig"]["prefix"] == "test"
    assert role["spec"]["operatorRoleConfig"]["prefix"] == "test"
    assert role["spec"]["oidcProviderType"] == "Managed"
    assert "credentialsSecretRef" not in role["spec"]

#!/usr/bin/env python3
"""
Tests for the shared Jinja2 template defaults and API versions.

Validates the common control-plane, network and role-config bases:
    - defaultMachinePoolSpec min <= max and both > 0
    - MachinePool replicas > 0
    - Cluster/MachinePool use the detected core CAPI API version
    - ROSAMachinePool/ROSAControlPlane/ROSACluster use v1beta2

Templates are Jinja2 and not valid YAML, so we use regex for extraction.
"""

import re
import sys
from pathlib import Path

import pytest

BASE_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(BASE_DIR / "scripts"))
import resolve_template  # noqa: E402

TEMPLATE_VERSIONS = ["4.20", "4.21", "4.22", "5.0"]
LIVE_TEMPLATES = {
    "controlplane": "rosa-controlplane",
    "network": "rosa-network-config",
    "role": "rosa-role-config",
}


def _resolved_template(name):
    return Path(resolve_template.resolve("4.22", name, "features")["path"])


ALL_J2_TEMPLATES = [_resolved_template(name) for name in LIVE_TEMPLATES.values()]


def _template_id(path):
    """Return a short ID like 'rosa-controlplane.yaml.j2'."""
    return path.name


def _extract_default_values(text, key):
    """Extract all default(N) values for a given key from template text.

    Matches patterns like:
        key: {{ expr | default(N) }}
        key: {{ expr | default('N') }}
    """
    pattern = rf"{key}:\s*\{{\{{[^}}]*\|\s*default\((\d+)\)\s*\}}\}}"
    return [int(m) for m in re.findall(pattern, text)]


def _extract_replicas_defaults(text):
    """Extract replicas default values from template text.

    Matches patterns like:
        replicas: {{ expr | default(2) }}
    """
    pattern = r"replicas:\s*\{\{[^}]*\|\s*default\((\d+)\)\s*\}\}"
    return [int(m) for m in re.findall(pattern, text)]


def test_template_collection_is_not_empty():
    assert ALL_J2_TEMPLATES, "no live templates were resolved"


def test_every_version_resolves_the_shared_bases():
    for version in TEMPLATE_VERSIONS:
        for name in LIVE_TEMPLATES.values():
            resolved = resolve_template.resolve(version, name, "features")
            assert resolved["source"] == "common"
            assert Path(resolved["path"]).parent == BASE_DIR / "templates" / "common"


# ================================================================
# defaultMachinePoolSpec Constraints
# ================================================================


@pytest.mark.parametrize("template", ALL_J2_TEMPLATES, ids=_template_id)
def test_min_replicas_greater_than_zero(template):
    text = template.read_text()
    mins = _extract_default_values(text, "minReplicas")
    for val in mins:
        assert val > 0, f"{template.name}: minReplicas default({val}) must be > 0"


@pytest.mark.parametrize("template", ALL_J2_TEMPLATES, ids=_template_id)
def test_max_replicas_greater_than_zero(template):
    text = template.read_text()
    maxes = _extract_default_values(text, "maxReplicas")
    for val in maxes:
        assert val > 0, f"{template.name}: maxReplicas default({val}) must be > 0"


@pytest.mark.parametrize("template", ALL_J2_TEMPLATES, ids=_template_id)
def test_min_replicas_lte_max_replicas(template):
    text = template.read_text()
    mins = _extract_default_values(text, "minReplicas")
    maxes = _extract_default_values(text, "maxReplicas")
    if mins and maxes:
        # In a given template, min and max appear in pairs (per defaultMachinePoolSpec)
        # Check that every min is <= every max found in the same template
        for min_val in mins:
            for max_val in maxes:
                assert min_val <= max_val, (
                    f"{template.name}: minReplicas default({min_val}) > "
                    f"maxReplicas default({max_val})"
                )


# ================================================================
# MachinePool Replicas
# ================================================================


@pytest.mark.parametrize("template", ALL_J2_TEMPLATES, ids=_template_id)
def test_machinepool_replicas_greater_than_zero(template):
    text = template.read_text()
    replicas = _extract_replicas_defaults(text)
    for val in replicas:
        assert val > 0, f"{template.name}: replicas default({val}) must be > 0"


# ================================================================
# API Version: MachinePool uses the detected core CAPI version
# ================================================================


@pytest.mark.parametrize("template", ALL_J2_TEMPLATES, ids=_template_id)
def test_machinepool_uses_detected_api_version(template):
    text = template.read_text()
    if "kind: MachinePool" not in text and "kind:  MachinePool" not in text:
        return
    assert (
        "apiVersion: cluster.x-k8s.io/{{ _capi_version }}" in text
    ), f"{template.name}: MachinePool apiVersion should use _capi_version"


# ================================================================
# API Version: ROSAMachinePool uses v1beta2
# ================================================================


@pytest.mark.parametrize("template", ALL_J2_TEMPLATES, ids=_template_id)
def test_rosamachinepool_uses_v1beta2(template):
    text = template.read_text()
    pattern = r"apiVersion:\s*(infrastructure\.cluster\.x-k8s\.io/v\w+)\s*\nkind:\s*ROSAMachinePool"
    matches = re.findall(pattern, text)
    for api_version in matches:
        assert (
            api_version == "infrastructure.cluster.x-k8s.io/v1beta2"
        ), f"{template.name}: ROSAMachinePool should use v1beta2, got {api_version}"


@pytest.mark.parametrize("template", ALL_J2_TEMPLATES, ids=_template_id)
def test_rosacontrolplane_uses_v1beta2(template):
    text = template.read_text()
    pattern = r"apiVersion:\s*(controlplane\.cluster\.x-k8s\.io/v\w+)\s*\nkind:\s*ROSAControlPlane"
    matches = re.findall(pattern, text)
    for api_version in matches:
        assert (
            api_version == "controlplane.cluster.x-k8s.io/v1beta2"
        ), f"{template.name}: ROSAControlPlane should use v1beta2, got {api_version}"


@pytest.mark.parametrize("template", ALL_J2_TEMPLATES, ids=_template_id)
def test_rosacluster_uses_v1beta2(template):
    text = template.read_text()
    pattern = r"apiVersion:\s*(infrastructure\.cluster\.x-k8s\.io/v\w+)\s*\nkind:\s*ROSACluster\b"
    matches = re.findall(pattern, text)
    for api_version in matches:
        assert (
            api_version == "infrastructure.cluster.x-k8s.io/v1beta2"
        ), f"{template.name}: ROSACluster should use v1beta2, got {api_version}"

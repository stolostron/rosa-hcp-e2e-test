#!/usr/bin/env python3
"""The default_autoscaling feature must be observable in the rendered template.

Regression guard. The disabled branch previously derived maxReplicas from the AZ
count (length * 2), which at the default 2 AZs produced exactly the same 2/4 as
the enabled branch — so enabling the feature changed nothing, verification
asserted values that occur either way, and the test could not fail. It also
disagreed with verify_feature_flags.yml, which expects max == 2 when disabled.
"""

import re
import sys
from pathlib import Path

import pytest
import yaml
from jinja2 import Environment

BASE_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(BASE_DIR / "scripts"))
import resolve_template  # noqa: E402

# 4.18 and 4.19 have no control-plane base. Every version that resolves the
# shared base is in scope, including 4.20.
UNCOVERED_VERSIONS = {"4.18", "4.19"}

COVERED_VERSIONS = sorted(
    v
    for v in (
        yaml.safe_load(
            (
                BASE_DIR / "templates" / "schemas" / "version-compatibility.yml"
            ).read_text()
        )["supported_versions"]
    )
    if v not in UNCOVERED_VERSIONS
)

RESOLVED_TEMPLATES = {
    version: Path(
        resolve_template.resolve(version, "rosa-controlplane", "features")["path"]
    )
    for version in COVERED_VERSIONS
}
TEMPLATES = list(RESOLVED_TEMPLATES.items())


def _render(path, enabled, azs=2):
    block = re.search(
        r"^  defaultMachinePoolSpec:.*?^\{% endif %\}", path.read_text(), re.S | re.M
    )
    assert block, f"{path}: defaultMachinePoolSpec block not found"
    env = Environment()
    env.filters["bool"] = lambda v: str(v).lower() in ("true", "1", "yes")
    out = env.from_string(block.group(0)).render(
        machine_pool={},
        availability_zones_list=[f"us-west-2{c}" for c in "abcdef"[:azs]],
        default_autoscaling=enabled,
    )
    v = dict(re.findall(r"(minReplicas|maxReplicas): (\d+)", out))
    return int(v["minReplicas"]), int(v["maxReplicas"])


def test_every_in_scope_version_resolves_the_base():
    """Every supported version resolves the same shared control-plane base."""
    assert set(RESOLVED_TEMPLATES) == set(COVERED_VERSIONS)
    assert len(set(RESOLVED_TEMPLATES.values())) == 1


@pytest.mark.parametrize("version,path", TEMPLATES, ids=lambda item: str(item))
def test_enabled_and_disabled_differ(version, path):
    """The whole point: the two branches must be distinguishable."""
    assert _render(path, True) != _render(path, False), (
        f"{version}: enabling default_autoscaling changes nothing, so the feature "
        f"cannot be verified"
    )


@pytest.mark.parametrize("version,path", TEMPLATES, ids=lambda item: str(item))
def test_enabled_autoscales(version, path):
    mn, mx = _render(path, True)
    assert mx > mn, f"{version}: enabled branch must have headroom, got {mn}/{mx}"


@pytest.mark.parametrize("version,path", TEMPLATES, ids=lambda item: str(item))
def test_disabled_is_fixed_size(version, path):
    """No replicas field exists, so 'not autoscaling' means min == max."""
    mn, mx = _render(path, False)
    assert mn == mx, f"{version}: disabled branch must be fixed size, got {mn}/{mx}"


@pytest.mark.parametrize("version,path", TEMPLATES, ids=lambda item: str(item))
def test_matches_what_verification_expects(version, path):
    """verify_feature_flags.yml: expected_min=2, expected_max = 4 if on else 2."""
    assert _render(path, True) == (2, 4)
    assert _render(path, False) == (2, 2)

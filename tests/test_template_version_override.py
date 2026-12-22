#!/usr/bin/env python3
"""A feature that exists in only one version, from the override to the manifest.

4.23 and 5.1 have no template files of their own; they inherit 4.22's and 5.0's. The
way a version DIFFERS is an override: a copy of the file in that version's directory
with the change in it. This builds that situation for real, in a temporary copy of
the repo's templates, with a made-up conditional, and follows it all the way to the
rendered ROSAControlPlane:

  * it renders on the version that has the override;
  * it does not render on the version the override was copied from, nor on the
    versions of the other line (4.x versus 5.x are separate chains);
  * a version that inherits from the overriding version gets it too (copy-on-write);
  * the file is accepted by the identical-copy guard because it differs, and the same
    file with the change removed is flagged.

No real feature is involved: when one is gated at 4.23 or 5.1, its render test follows
the same shape.
"""

import re
import shutil
import sys
from pathlib import Path

import pytest
import yaml
from jinja2 import Environment, FileSystemLoader, Undefined

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR / "scripts"))

import resolve_template as rt  # noqa: E402

FLAG = "future_feature"
KEY = "futureFeature"
BLOCK = (
    "{% if " + FLAG + " is defined and " + FLAG + " | bool %}\n"
    "  " + KEY + ": enabled\n"
    "{% endif %}\n\n"
)
# Top-level spec fields of the ROSAControlPlane; the first match is in that document.
ANCHOR = re.compile(r"^\{% if log_forward_enabled is defined", re.M)

TEMPLATES = ["rosa-controlplane-only", "rosa-combined-automation"]

# (the version that gets the override, the version it is copied from)
OVERRIDES = [("4.23", "4.22"), ("5.1", "5.0")]
ALL = ["4.22", "4.23", "5.0", "5.1"]


@pytest.fixture
def tree(tmp_path):
    """A temporary copy of the real templates and the real inheritance map."""
    shutil.copytree(BASE_DIR / "templates" / "versions", tmp_path / "templates" / "versions")
    (tmp_path / "templates" / "schemas").mkdir(parents=True)
    shutil.copy(BASE_DIR / rt.COMPAT, tmp_path / rt.COMPAT)
    return tmp_path


def _override(tree, version, name):
    """Copy what `version` uses for `name` into its own directory, with the new block."""
    source = Path(rt.resolve(version, name, "features", base=tree)["path"])
    text = source.read_text()
    match = ANCHOR.search(text)
    assert match, f"{source}: anchor for the ROSAControlPlane spec not found"
    assert text.index("kind: ROSAControlPlane") < match.start() < text.index(
        "kind: MachinePool"
    ), f"{source}: anchor is not inside the ROSAControlPlane document"
    target = tree / "templates" / "versions" / version / "features" / f"{name}.yaml.j2"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text[: match.start()] + BLOCK + text[match.start():])
    return target


def _spec(tree, version, name, inherits=None, **extra):
    """Render the file `version` resolves for `name`; return the ROSAControlPlane spec."""
    resolved = rt.resolve(version, name, "features", base=tree, inherits=inherits)
    path = Path(resolved["path"])
    env = Environment(loader=FileSystemLoader(str(path.parent)), undefined=Undefined)
    env.filters["regex_replace"] = lambda v, p, r="": re.sub(p, r, str(v))
    env.filters["bool"] = lambda v: str(v).lower() in ("true", "yes", "on", "1")
    variables = {
        "cluster_name": "test-cluster",
        "rosa_hcp_namespace": "test-ns",
        "aws_region": "us-west-2",
        "rcp_version": f"{version}.0",
        "openshift_version": f"{version}.0",
        "rosa_role_prefix": "test",
        "domain_prefix": "test",
        "machine_pool": {"instance_type": "m5.xlarge", "min_replicas": 2, "max_replicas": 2, "replicas": 2},
        "cluster_network": {"machine_cidr": "10.0.0.0/16", "pod_cidr": "10.128.0.0/14", "service_cidr": "172.30.0.0/16"},
        "rosa_network_config": {"identity_name": "default", "cidr_block": "10.0.0.0/16", "availability_zones": ["us-west-2a", "us-west-2b"]},
        "rosa_role_config": {"identity_name": "default", "prefix": "test", "version": f"{version}.0", "enabled": True},
        **extra,
    }
    rendered = env.get_template(path.name).render(**variables)
    docs = [d for d in yaml.safe_load_all(rendered) if d]
    return next(d for d in docs if d.get("kind") == "ROSAControlPlane")["spec"]


@pytest.mark.parametrize("name", TEMPLATES)
@pytest.mark.parametrize("version,parent", OVERRIDES, ids=lambda v: str(v))
def test_override_reaches_the_manifest_on_its_own_version_only(tree, version, parent, name):
    _override(tree, version, name)

    assert _spec(tree, version, name, **{FLAG: True})[KEY] == "enabled"

    # Not on the version it was copied from, nor anywhere else.
    for other in (v for v in ALL if v != version):
        assert KEY not in _spec(tree, other, name, **{FLAG: True}), (
            f"{version}'s override leaked into {other}"
        )


@pytest.mark.parametrize("version,parent", OVERRIDES, ids=lambda v: str(v))
def test_override_renders_nothing_when_not_requested(tree, version, parent):
    """Same rule as every feature: unrequested renders no key at all, not an empty one."""
    _override(tree, version, "rosa-controlplane-only")
    assert KEY not in _spec(tree, version, "rosa-controlplane-only")
    assert KEY not in _spec(tree, version, "rosa-controlplane-only", **{FLAG: False})


@pytest.mark.parametrize("version,parent", OVERRIDES, ids=lambda v: str(v))
def test_resolution_points_at_the_override_and_leaves_the_rest_inherited(tree, version, parent):
    _override(tree, version, "rosa-controlplane-only")

    own = rt.resolve(version, "rosa-controlplane-only", "features", base=tree)
    assert own["version"] == version
    assert Path(own["path"]).parent.parent.name == version

    # The parent still uses its own file, and the other templates are still inherited.
    assert rt.resolve(parent, "rosa-controlplane-only", "features", base=tree)["version"] == parent
    other = rt.resolve(version, "rosa-role-config", "features", base=tree)
    assert other["version"] == parent


@pytest.mark.parametrize(
    "version,later",
    [("4.23", "4.24"), ("5.1", "5.2")],
    ids=lambda v: str(v),
)
def test_a_later_version_inherits_the_override(tree, version, later):
    """Copy-on-write: the edited copy becomes what the next version inherits."""
    _override(tree, version, "rosa-controlplane-only")
    inherits = {**rt.load_inherits(tree), later: version}

    assert _spec(tree, later, "rosa-controlplane-only", inherits=inherits, **{FLAG: True})[KEY] == "enabled"
    assert rt.resolve(later, "rosa-controlplane-only", "features", base=tree, inherits=inherits)["version"] == version


@pytest.mark.parametrize("version,parent", OVERRIDES, ids=lambda v: str(v))
def test_guard_accepts_an_override_that_differs_and_flags_one_that_does_not(tree, version, parent):
    target = _override(tree, version, "rosa-controlplane-only")
    assert rt.redundant_copies(version, base=tree) == []

    # Take the change back out: now it is a copy of the parent's file.
    parent_file = Path(
        rt.resolve(parent, "rosa-controlplane-only", "features", base=tree)["path"]
    )
    target.write_bytes(parent_file.read_bytes())
    assert rt.redundant_copies(version, base=tree) == [
        f"{version}/features/rosa-controlplane-only.yaml.j2 == "
        f"{parent}/features/rosa-controlplane-only.yaml.j2"
    ]

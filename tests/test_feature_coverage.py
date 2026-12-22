"""Coverage gates: every feature has a check and a docs page, and defaults agree.

These are the checks the milestone asks for so a new feature cannot land with a
layer missing. They read the registry and the playbook rather than lists of
their own, so adding a feature needs no edit here.
"""

import re
import sys
from pathlib import Path

import pytest
import yaml

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR / "scripts"))
import resolve_template  # noqa: E402
REGISTRY = BASE_DIR / "templates/schemas/feature-registry.yml"
SETUP_TASKS = BASE_DIR / "tasks/features/setup_feature_verification.yml"
FEATURES_DIR = BASE_DIR / "tasks/features"
DOCS_DIR = BASE_DIR / "docs/features"

REGISTRY_DATA = yaml.safe_load(REGISTRY.read_text())
CLI_FEATURES = REGISTRY_DATA["cli_features"]
FEATURE_ENTRIES = {
    f["id"]: f for suite in REGISTRY_DATA["suites"] for f in suite.get("features", [])
}


def _externally_verified():
    """Features suite 21 deliberately does not verify, from the playbook itself."""
    for task in yaml.safe_load(SETUP_TASKS.read_text()):
        value = (task.get("vars") or {}).get("externally_verified_features")
        if value is not None:
            return set(value)
    return set()


EXTERNAL = _externally_verified()


@pytest.mark.parametrize("feature_id", CLI_FEATURES)
def test_every_feature_has_a_suite_21_check(feature_id):
    if feature_id in EXTERNAL:
        pytest.skip("verified by its own playbook, not suite 21")
    path = FEATURES_DIR / f"verify_{feature_id}.yml"
    assert path.exists(), f"{feature_id} is a --feature but {path.name} does not exist"


@pytest.mark.parametrize("feature_id", CLI_FEATURES)
def test_every_feature_has_a_docs_page(feature_id):
    page = DOCS_DIR / (feature_id.replace("_", "-") + ".md")
    assert page.exists(), f"{feature_id} has no {page.relative_to(BASE_DIR)}"


def test_external_features_are_cli_features():
    """The exemption list must not drift from the registry."""
    unknown = sorted(EXTERNAL - set(CLI_FEATURES))
    assert not unknown, f"externally_verified_features names non-features: {unknown}"


# ----------------------------------------------------------------------------
# Defaults: the registry, the templates and the checks state the same value
# ----------------------------------------------------------------------------

TEMPLATES = [
    Path(
        resolve_template.resolve(
            version, name.removesuffix(".yaml.j2"), "features"
        )["path"]
    )
    for version in ("4.21", "4.22", "5.0")
    for name in ("rosa-controlplane-only.yaml.j2", "rosa-combined-automation.yaml.j2")
]
CHECKS = sorted(FEATURES_DIR.glob("verify_*.yml"))

# `var | default('literal')` or `var | default(300)`.
LITERAL_DEFAULT = re.compile(
    r"([A-Za-z_][A-Za-z0-9_]*)\s*\|\s*default\(\s*"
    r"('([^']*)'|\"([^\"]*)\"|([0-9]+))\s*\)"
)


def _literal_defaults(paths):
    """var -> set of non-empty literal defaults, across the given files."""
    defaults = {}
    for path in paths:
        for match in LITERAL_DEFAULT.finditer(path.read_text()):
            var = match.group(1)
            value = next(g for g in match.groups()[2:] if g is not None)
            if value != "":
                defaults.setdefault(var, set()).add(value)
    return defaults


# One variable, two resources with different defaults: the CAPI Cluster's pod
# network (192.168.0.0/16, CAPI's default) and the ROSAControlPlane's podCIDR
# (10.128.0.0/14). 4.21 renders both from cluster_network.pod_cidr with their
# own defaults; that is deliberate, not drift.
MULTI_CONTEXT_DEFAULTS = {"pod_cidr"}


def test_a_template_states_one_default_per_variable():
    """A variable with two literal defaults in one file is usually a copy-paste slip."""
    for path in TEMPLATES:
        multiple = {
            var: sorted(values)
            for var, values in _literal_defaults([path]).items()
            if len(values) > 1 and var not in MULTI_CONTEXT_DEFAULTS
        }
        assert not multiple, f"{path.relative_to(BASE_DIR)}: {multiple}"


def test_versions_agree_on_template_defaults():
    """Versions of one template variant may differ only where the exception says so.

    The two variants (controlplane-only, combined-automation) have their own
    defaults -- purpose_tag, for one -- so they are compared separately.
    """
    for variant in (
        "rosa-controlplane-only.yaml.j2",
        "rosa-combined-automation.yaml.j2",
    ):
        files = [path for path in TEMPLATES if path.name == variant]
        by_file = {path: _literal_defaults([path]) for path in files}
        for var, values in _literal_defaults(files).items():
            if var in MULTI_CONTEXT_DEFAULTS:
                continue
            assert len(values) == 1, (
                f"{variant}: {var} defaults differ across versions: "
                f"{ {str(p.relative_to(BASE_DIR)): sorted(by_file[p].get(var, [])) for p in files if by_file[p].get(var)} }"
            )


def test_template_and_check_defaults_agree():
    """For every variable both sides default literally, the values must match."""
    template_defaults = _literal_defaults(TEMPLATES)
    check_defaults = _literal_defaults(CHECKS)
    mismatched = {
        var: (sorted(template_defaults[var]), sorted(check_defaults[var]))
        for var in set(template_defaults) & set(check_defaults)
        if template_defaults[var] != check_defaults[var]
    }
    assert not mismatched, f"template default != check default: {mismatched}"


def test_registry_defaults_agree_with_the_literals():
    """A scalar registry default must be the value the template and check use."""
    var_map = REGISTRY_DATA["var_map"]
    template_defaults = _literal_defaults(TEMPLATES)
    check_defaults = _literal_defaults(CHECKS)
    mismatched = {}
    for feature_id in CLI_FEATURES:
        entry = FEATURE_ENTRIES.get(feature_id, {})
        default = entry.get("default")
        var = var_map.get(feature_id)
        if not var or not isinstance(default, (str, int)) or default == "":
            continue
        literals = template_defaults.get(var, set()) | check_defaults.get(var, set())
        if literals and str(default) not in literals:
            mismatched[feature_id] = (default, sorted(literals))
    assert not mismatched, f"registry default != template/check literal: {mismatched}"


def test_every_docs_page_is_linked_from_the_readme():
    """A page nobody links to is a page nobody finds."""
    readme = (BASE_DIR / "README.md").read_text()
    missing = sorted(p.name for p in DOCS_DIR.glob("*.md") if p.name not in readme)
    assert not missing, f"not linked from README.md: {missing}"

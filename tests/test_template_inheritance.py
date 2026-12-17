#!/usr/bin/env python3
"""Versions that inherit their templates resolve, and resolve the same everywhere.

A version listed under `template_inherits` in version-compatibility.yml has no copy
of a template that is the same as its parent's; scripts/resolve_template.py walks
to the parent for any file the version's own directory lacks. These tests pin:

  * the rule itself (order, numeric version order, cycles);
  * that versions NOT listed resolve exactly as before, to their own files;
  * that every supported version that inherits can resolve every template it needs;
  * that a version file identical to what it would inherit is rejected;
  * that the Ansible resolver (tasks/template_resolver.yml) and the Python one agree.
"""

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
import yaml

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR / "scripts"))

import resolve_template as rt  # noqa: E402

COMPAT = yaml.safe_load((BASE_DIR / rt.COMPAT).read_text())
SUPPORTED = [str(v) for v in COMPAT["supported_versions"]]
INHERITS = rt.load_inherits(BASE_DIR)
VERSIONS_DIR = BASE_DIR / "templates" / "versions"

needs_ansible = pytest.mark.skipif(
    shutil.which("ansible-playbook") is None, reason="ansible-playbook not installed"
)


def _tree(tmp_path, files):
    """A throwaway templates/ tree: files is {relative path: content}."""
    for rel, content in files.items():
        path = tmp_path / "templates" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    return tmp_path


# ----------------------------------------------------------------------------
# The rule
# ----------------------------------------------------------------------------


def test_versions_sort_numerically_not_as_text():
    assert sorted(["4.9", "4.22", "5.1", "4.18", "5.0"], key=rt.version_key) == [
        "4.9",
        "4.18",
        "4.22",
        "5.0",
        "5.1",
    ]


def test_unlisted_version_looks_only_in_its_own_directory():
    assert rt.chain("4.22", {"5.1": "5.0"}) == ["4.22"]


def test_chain_follows_parents_nearest_first():
    assert rt.chain("5.2", {"5.2": "5.1", "5.1": "5.0"}) == ["5.2", "5.1", "5.0"]


def test_cycle_is_rejected():
    with pytest.raises(ValueError, match="cycle"):
        rt.chain("4.23", {"4.23": "4.22", "4.22": "4.23"})


def test_a_version_cannot_inherit_from_a_newer_one():
    with pytest.raises(ValueError, match="OLDER"):
        rt.chain("4.22", {"4.22": "4.23"})


def test_own_file_beats_the_inherited_one(tmp_path):
    base = _tree(
        tmp_path,
        {
            "versions/5.0/features/t.yaml.j2": "parent",
            "versions/5.1/features/t.yaml.j2": "own",
        },
    )
    got = rt.resolve("5.1", "t", "features", base=base, inherits={"5.1": "5.0"})
    assert Path(got["path"]).read_text() == "own"
    assert got["version"] == "5.1"


def test_missing_file_is_inherited_from_the_parent(tmp_path):
    base = _tree(tmp_path, {"versions/5.0/features/t.yaml.j2": "parent"})
    got = rt.resolve("5.1", "t", "features", base=base, inherits={"5.1": "5.0"})
    assert Path(got["path"]).read_text() == "parent"
    assert got["version"] == "5.0"
    assert got["requested"] == "5.1"


def test_grandparent_is_reached_through_a_directory_less_parent(tmp_path):
    base = _tree(tmp_path, {"versions/4.22/features/t.yaml.j2": "root"})
    got = rt.resolve(
        "4.24", "t", "features", base=base, inherits={"4.24": "4.23", "4.23": "4.22"}
    )
    assert got["version"] == "4.22"


def test_a_version_directory_beats_common_but_common_is_the_last_resort(tmp_path):
    base = _tree(
        tmp_path,
        {
            "common/t.yaml.j2": "common",
            "common/only-common.yaml.j2": "common",
            "versions/5.0/features/t.yaml.j2": "parent",
        },
    )
    inherits = {"5.1": "5.0"}
    assert (
        Path(rt.resolve("5.1", "t", "features", base=base, inherits=inherits)["path"]).read_text()
        == "parent"
    )
    got = rt.resolve("5.1", "only-common", "features", base=base, inherits=inherits)
    assert got["source"] == "common"


def test_category_directory_is_searched_before_features_in_each_version(tmp_path):
    base = _tree(
        tmp_path,
        {
            "versions/5.0/cluster-configs/t.yaml.j2": "category",
            "versions/5.0/features/t.yaml.j2": "features",
        },
    )
    got = rt.resolve("5.0", "t", "cluster-configs", base=base, inherits={})
    assert Path(got["path"]).read_text() == "category"


def test_not_found_lists_every_place_it_looked_once(tmp_path):
    base = _tree(tmp_path, {"versions/5.0/features/other.yaml.j2": "x"})
    with pytest.raises(rt.TemplateNotFound) as err:
        rt.resolve("5.1", "t", "features", base=base, inherits={"5.1": "5.0"})
    lines = [ln for ln in str(err.value).splitlines() if ln.strip().startswith("- ")]
    assert len(lines) == len(set(lines)), "a path is listed twice"
    assert any("versions/5.1/" in ln for ln in lines)
    assert any("versions/5.0/" in ln for ln in lines)
    assert any("common" in ln for ln in lines)


# ----------------------------------------------------------------------------
# The repo's own configuration
# ----------------------------------------------------------------------------


def test_inheriting_versions_are_supported_and_their_parents_too():
    for version, parent in INHERITS.items():
        assert version in SUPPORTED, f"{version} inherits but is not supported"
        assert parent in SUPPORTED, f"{version} inherits from unsupported {parent}"
        rt.chain(version, INHERITS)  # raises on a cycle or a newer parent


def test_4_23_and_5_1_inherit_from_4_22_and_5_0():
    assert INHERITS["4.23"] == "4.22"
    assert INHERITS["5.1"] == "5.0"


@pytest.mark.parametrize(
    "version", [v for v in SUPPORTED if v not in INHERITS], ids=lambda v: f"{v}-unchanged"
)
def test_unlisted_versions_resolve_to_their_own_files(version):
    """Existing versions behave exactly as before: own directory, nothing inherited."""
    vdir = VERSIONS_DIR / version
    if not vdir.is_dir():
        pytest.skip(f"{version} has no directory")
    for path in sorted(p for p in vdir.rglob("*") if p.is_file()):
        rel = path.relative_to(vdir)
        suffix = ".yaml.j2" if path.name.endswith(".yaml.j2") else path.suffix
        got = rt.resolve(
            version, path.name[: -len(suffix)], rel.parts[0], suffix, base=BASE_DIR
        )
        assert Path(got["path"]) == path, f"{version}/{rel} resolved to {got['path']}"
        assert got["version"] == version


@pytest.mark.parametrize("version", sorted(INHERITS), ids=lambda v: f"{v}-inherits")
def test_inheriting_version_can_use_every_template_its_ancestors_have(version):
    ancestor_files = rt.available(INHERITS[version], base=BASE_DIR)
    own_files = rt.available(version, base=BASE_DIR)
    assert ancestor_files, f"{INHERITS[version]} has no templates to inherit"
    assert set(ancestor_files) <= set(own_files), (
        f"{version} lost templates its parent has: "
        f"{sorted(set(ancestor_files) - set(own_files))}"
    )


@pytest.mark.parametrize("version", sorted(INHERITS), ids=lambda v: f"{v}-no-copies")
def test_no_file_is_a_byte_identical_copy_of_what_would_be_inherited(version):
    """A copy that matches the parent is a second place to fix every bug.

    Add a file to an inheriting version only when it DIFFERS. If the files have
    become identical again, delete the copy.
    """
    redundant = rt.redundant_copies(version, base=BASE_DIR)
    assert not redundant, "delete these copies, the version inherits them: " + ", ".join(
        redundant
    )


def test_cli_answers_which_file_5_1_uses():
    out = subprocess.run(
        [
            sys.executable,
            str(BASE_DIR / "scripts" / "resolve_template.py"),
            "5.1",
            "rosa-controlplane-only",
            "--category",
            "features",
            "--json",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    got = json.loads(out.stdout)
    assert got["requested"] == "5.1"
    assert got["version"] == "5.0"
    assert got["path"].endswith("templates/versions/5.0/features/rosa-controlplane-only.yaml.j2")


# ----------------------------------------------------------------------------
# Ansible and Python agree
# ----------------------------------------------------------------------------


def _ansible_resolution(openshift_version, name, category):
    with tempfile.TemporaryDirectory(prefix=".resolver-", dir=BASE_DIR) as tmp:
        out = Path(tmp) / "out.json"
        play = [
            {
                "hosts": "localhost",
                "connection": "local",
                "gather_facts": False,
                "vars": {
                    "openshift_version": openshift_version,
                    "supported_versions": SUPPORTED,
                    "template_name": name,
                    "template_category": category,
                },
                "tasks": [
                    {"ansible.builtin.include_tasks": str(BASE_DIR / "tasks/template_resolver.yml")},
                    {
                        "ansible.builtin.copy": {
                            "content": "{{ {'path': resolved_template_path, 'source': template_source, 'version': template_source_version} | to_json }}",
                            "dest": str(out),
                        }
                    },
                ],
            }
        ]
        # playbook_dir must sit next to scripts/, as playbooks/ does.
        (Path(tmp) / "play.yml").write_text(yaml.safe_dump(play, sort_keys=False))
        result = subprocess.run(
            ["ansible-playbook", "-i", "localhost,", str(Path(tmp) / "play.yml")],
            cwd=BASE_DIR,
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
        return result, (json.loads(out.read_text()) if out.exists() else None)


@needs_ansible
@pytest.mark.parametrize(
    "version,name,category",
    [
        ("4.22.6", "rosa-controlplane-only", "features"),
        ("4.23.0-rc.0", "rosa-controlplane-only", "features"),
        ("5.0.0-rc.0", "rosa-role-config", "features"),
        ("5.1.0-ec.1", "rosa-controlplane-only", "features"),
        ("5.1.0-ec.1", "rosa-private-cluster", "features"),
    ],
)
def test_ansible_resolver_picks_the_same_file_as_python(version, name, category):
    result, got = _ansible_resolution(version, name, category)
    assert result.returncode == 0, result.stdout + result.stderr
    major_minor = ".".join(version.split(".")[:2])
    expected = rt.resolve(major_minor, name, category, base=BASE_DIR)
    assert got["path"] == expected["path"]
    assert got["source"] == expected["source"]
    assert got["version"] == expected["version"]


@needs_ansible
def test_ansible_resolver_fails_with_the_places_it_looked():
    result, _ = _ansible_resolution("5.1.0-ec.1", "no-such-template", "features")
    assert result.returncode != 0
    assert "no-such-template" in result.stdout + result.stderr
    assert "versions/5.0/" in result.stdout + result.stderr

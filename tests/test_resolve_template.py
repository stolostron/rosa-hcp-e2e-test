"""Unit tests for the shared template resolver."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR / "scripts"))

import resolve_template as rt  # noqa: E402


def _tree(tmp_path, files, supported=("4.22", "4.23", "5.0", "5.1")):
    root = tmp_path / "templates"
    for relative, content in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    (root / "schemas").mkdir(parents=True, exist_ok=True)
    (root / "schemas" / "version-compatibility.yml").write_text(
        yaml.safe_dump({"supported_versions": list(supported)})
    )
    return root


def test_versions_sort_numerically_not_as_text():
    assert sorted(["4.9", "4.22", "5.1", "4.18", "5.0"], key=rt.version_key) == [
        "4.9",
        "4.18",
        "4.22",
        "5.0",
        "5.1",
    ]


def test_version_specific_template_wins(tmp_path):
    root = _tree(
        tmp_path,
        {
            "versions/4.22/features/t.yaml.j2": "version",
            "common/t.yaml.j2": "common",
        },
    )
    found = rt.resolve("4.22", "t", "features", templates_root=root)
    assert Path(found["path"]).read_text() == "version"
    assert found["source"] == "version-specific"
    assert found["version"] == "4.22"


def test_feature_directory_is_the_second_choice(tmp_path):
    root = _tree(tmp_path, {"versions/4.22/features/t.yaml.j2": "feature"})
    found = rt.resolve("4.22", "t", "cluster-configs", templates_root=root)
    assert Path(found["path"]).read_text() == "feature"
    assert found["source"] == "feature-specific"


def test_common_is_the_last_resort(tmp_path):
    root = _tree(tmp_path, {"common/t.yaml.j2": "common"})
    found = rt.resolve("4.23", "t", "features", templates_root=root)
    assert Path(found["path"]).read_text() == "common"
    assert found["source"] == "common"
    assert found["version"] is None
    assert found["requested"] == "4.23"


def test_unsupported_version_is_rejected(tmp_path):
    root = _tree(tmp_path, {"common/t.yaml.j2": "common"}, supported=("4.22",))
    with pytest.raises(rt.VersionNotSupported, match="4.23"):
        rt.resolve("4.23", "t", "features", templates_root=root)


def test_missing_template_lists_every_location_once(tmp_path):
    root = _tree(tmp_path, {"versions/4.22/features/other.yaml.j2": "other"})
    with pytest.raises(rt.TemplateNotFound) as error:
        rt.resolve("4.22", "missing", "features", templates_root=root)
    lines = [line for line in str(error.value).splitlines() if line.startswith("  - ")]
    assert len(lines) == len(set(lines))
    assert any("versions/4.22" in line for line in lines)
    assert any("common" in line for line in lines)


def test_available_includes_common_and_version_files(tmp_path):
    root = _tree(
        tmp_path,
        {
            "versions/4.22/features/t.yaml.j2": "version",
            "common/rosa-controlplane.yaml.j2": "base",
        },
    )
    files = rt.available("4.22", templates_root=root)
    assert files["features/t.yaml.j2"] == "4.22"
    assert files["common/rosa-controlplane.yaml.j2"] is None


def test_redundant_copy_guard_compares_to_common(tmp_path):
    root = _tree(
        tmp_path,
        {
            "versions/4.22/features/rosa-role-config.yaml.j2": "same",
            "common/rosa-role-config.yaml.j2": "same",
        },
    )
    assert rt.redundant_copies("4.22", templates_root=root) == [
        "4.22/features/rosa-role-config.yaml.j2 == common/rosa-role-config.yaml.j2"
    ]


def test_cli_json_and_list(tmp_path):
    root = _tree(tmp_path, {"common/rosa-controlplane.yaml.j2": "base"})
    command = [
        sys.executable,
        str(BASE_DIR / "scripts" / "resolve_template.py"),
        "4.23",
        "rosa-controlplane",
        "--category",
        "features",
        "--templates-root",
        str(root),
        "--json",
    ]
    result = subprocess.run(command, capture_output=True, text=True, check=True)
    found = json.loads(result.stdout)
    assert found["source"] == "common"
    assert found["path"].endswith("common/rosa-controlplane.yaml.j2")

    listed = subprocess.run(
        command[:-1] + ["--list"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "common/rosa-controlplane.yaml.j2" in listed.stdout

"""Offline tests for version-aware template resolution."""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
import yaml

BASE_DIR = Path(__file__).resolve().parent.parent
RESOLVER = BASE_DIR / "tasks" / "template_resolver.yml"
sys.path.insert(0, str(BASE_DIR / "scripts"))

import resolve_template as rt  # noqa: E402


def _run_ansible_resolver(variables):
    """Run the Ansible resolver from a temporary playbook directory."""
    playbook_vars = {
        "template_extension": ".yaml.j2",
        "template_debug": False,
        **variables,
    }
    with tempfile.TemporaryDirectory(prefix=".resolver-", dir=BASE_DIR) as tmp:
        tmp_path = Path(tmp)
        output = tmp_path / "resolution.json"
        playbook = tmp_path / "resolver.yml"
        playbook.write_text(
            yaml.safe_dump(
                [
                    {
                        "hosts": "localhost",
                        "connection": "local",
                        "gather_facts": False,
                        "vars": playbook_vars,
                        "tasks": [
                            {
                                "name": "Resolve template",
                                "ansible.builtin.include_tasks": str(RESOLVER),
                            },
                            {
                                "name": "Record resolution",
                                "ansible.builtin.copy": {
                                    "content": (
                                        "{{ {'path': resolved_template_path, "
                                        "'source': template_source, "
                                        "'version': template_source_version} | to_json }}"
                                    ),
                                    "dest": str(output),
                                },
                            },
                        ],
                    }
                ]
            )
        )
        result = subprocess.run(
            ["ansible-playbook", "-i", "localhost,", str(playbook)],
            cwd=tempfile.gettempdir(),
            env=os.environ.copy(),
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        return result, json.loads(output.read_text()) if output.exists() else None


@pytest.mark.parametrize(
    "case,variables,expected_source,expected_suffix",
    [
        (
            "resolved version wins over the requested family",
            {
                "openshift_version": "4.21.0",
                "resolved_openshift_version": "4.22.6",
                "template_name": "rosa-controlplane",
                "template_category": "features",
            },
            "common",
            "/templates/common/rosa-controlplane.yaml.j2",
        ),
        (
            "unresolved version falls back to openshift_version",
            {
                "openshift_version": "4.22.6",
                "template_name": "rosa-controlplane",
                "template_category": "features",
            },
            "common",
            "/templates/common/rosa-controlplane.yaml.j2",
        ),
        (
            "version-specific template is used when present",
            {
                "openshift_version": "4.20.0",
                "template_name": "rosa-control-plane",
                "template_category": "cluster-configs",
            },
            "version-specific",
            "/templates/versions/4.20/cluster-configs/rosa-control-plane.yaml.j2",
        ),
        (
            "common template is the final fallback",
            {
                "openshift_version": "4.22.6",
                "template_name": "rosa-ocm-role",
                "template_category": "features",
            },
            "common",
            "/templates/common/rosa-ocm-role.yaml.j2",
        ),
        (
            "shared base is the final fallback",
            {
                "openshift_version": "4.22.6",
                "template_name": "rosa-controlplane",
                "template_category": "features",
            },
            "common",
            "/templates/common/rosa-controlplane.yaml.j2",
        ),
    ],
)
def test_resolver_paths_and_fallback(case, variables, expected_source, expected_suffix):
    """Resolve from a playbook outside the repo's playbooks/ directory."""
    result, found = _run_ansible_resolver(variables)
    assert result.returncode == 0, f"{case}\n{result.stdout}\n{result.stderr}"
    assert found["source"] == expected_source
    assert found["path"].endswith(expected_suffix)


@pytest.mark.parametrize(
    "version,name,category",
    [
        ("4.22.6", "rosa-controlplane", "features"),
        ("5.0.0-rc.0", "rosa-role-config", "features"),
    ],
)
def test_ansible_and_python_resolvers_agree(version, name, category):
    result, found = _run_ansible_resolver(
        {
            "openshift_version": version,
            "template_name": name,
            "template_category": category,
        }
    )
    assert result.returncode == 0, result.stdout + result.stderr

    major_minor = ".".join(version.split(".")[:2])
    expected = rt.resolve(major_minor, name, category)
    assert Path(found["path"]).resolve() == Path(expected["path"]).resolve()
    assert found["source"] == expected["source"]
    assert (found["version"] or None) == expected["version"]

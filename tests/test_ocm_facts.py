"""OCM facts: lookup by id, cluster-not-in-OCM fails, unavailability is degraded.

The tests load the real tasks out of setup_feature_verification.yml and run
them under ansible-playbook with the lookup results supplied as inputs, so no
network or cluster is needed.
"""

import json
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

CLUSTER_ID = "2abc0123456789defghijklmnopqrstu"


def _tasks(path, names):
    """The tasks with these names, in file order, exactly as written."""
    tasks = [t for t in yaml.safe_load(path.read_text()) if t.get("name") in names]
    assert [t["name"] for t in tasks] == [
        n for n in names if n in {t["name"] for t in tasks}
    ]
    missing = set(names) - {t["name"] for t in tasks}
    assert not missing, f"{path.name} has no task named {sorted(missing)}"
    return tasks


def _run(tasks, variables, outputs):
    """Run tasks with variables; return (returncode, stdout, {output: value})."""
    with tempfile.TemporaryDirectory(prefix=".ocm-", dir=BASE_DIR) as tmp:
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
        data = json.loads(out.read_text()) if out.exists() else {}
        return result.returncode, result.stdout, data


# ----------------------------------------------------------------------------
# Classification of the OCM lookup
# ----------------------------------------------------------------------------

CLASSIFY = [
    "Classify the OCM lookup",
    "Set OCM cluster facts",
    "Fail when the ROSAControlPlane has no OCM cluster id",
    "Fail when OCM does not have the cluster",
]

TOKEN_OK = {"status": 200, "json": {"access_token": "t"}}


def _classify(**overrides):
    variables = {
        "cluster_name": "c1",
        "ocm_api_url": "https://api.stage.openshift.com",
        "ocm_cluster_id": CLUSTER_ID,
        "ocm_client_id": "client",
        "sso_health_check": {"status": 200},
        "ocm_token_result": TOKEN_OK,
        "ocm_cluster_result": {"status": 200, "json": {"id": CLUSTER_ID, "name": "c1"}},
    }
    variables.update(overrides)
    return _run(
        _tasks(SETUP_TASKS, CLASSIFY),
        variables,
        ["ocm_lookup_state", "ocm_available", "ocm_cluster", "ocm_unavailable_reason"],
    )


@needs_ansible
def test_cluster_found_by_id_is_available():
    rc, _, data = _classify()
    assert rc == 0
    assert data["ocm_lookup_state"] == "found"
    assert data["ocm_available"] is True
    assert data["ocm_cluster"]["id"] == CLUSTER_ID
    assert data["ocm_unavailable_reason"] == ""


@needs_ansible
def test_cluster_not_in_ocm_fails():
    rc, out, _ = _classify(
        ocm_cluster_result={"status": 404, "json": {"kind": "Error"}}
    )
    assert rc != 0
    assert f"has no cluster with id {CLUSTER_ID}" in out
    assert "different OCM environment" in out


@needs_ansible
def test_ocm_returning_another_cluster_fails():
    rc, out, _ = _classify(
        ocm_cluster_result={"status": 200, "json": {"id": "someone-else"}}
    )
    assert rc != 0
    assert "has no cluster with id" in out


@needs_ansible
def test_missing_status_id_fails_even_without_ocm():
    rc, out, _ = _classify(ocm_cluster_id="", ocm_client_id="")
    assert rc != 0
    assert "has no status.id" in out


@needs_ansible
@pytest.mark.parametrize(
    "overrides, state, reason",
    [
        ({"ocm_client_id": ""}, "no_credentials", "no OCM credentials"),
        ({"sso_health_check": {"status": 503}}, "sso_unreachable", "HTTP 503"),
        (
            {"ocm_token_result": {"status": 401, "json": {"error": "invalid_client"}}},
            "token_failed",
            "token exchange failed (HTTP 401)",
        ),
        (
            {"ocm_cluster_result": {"status": 500, "json": {"kind": "Error"}}},
            "api_error",
            "OCM API error (HTTP 500)",
        ),
        (
            {"ocm_cluster_result": {"status": 403, "json": {"kind": "Error"}}},
            "api_error",
            "OCM API error (HTTP 403)",
        ),
        # uri reports -1 for a timeout or refused connection, not a missing
        # status; the reason must not read "HTTP -1".
        (
            {"sso_health_check": {"status": -1}},
            "sso_unreachable",
            "SSO unreachable (no response)",
        ),
        (
            {"ocm_token_result": {"status": -1, "json": {}}},
            "token_failed",
            "token exchange failed (no response)",
        ),
        (
            {"ocm_cluster_result": {"status": -1, "msg": "connection refused"}},
            "api_error",
            "OCM API error (no response)",
        ),
        (
            {"ocm_cluster_result": {"msg": "timed out"}},
            "api_error",
            "OCM API error (no response)",
        ),
    ],
)
def test_ocm_unavailable_is_degraded_not_failed(overrides, state, reason):
    rc, _, data = _classify(**overrides)
    assert rc == 0, "an unreachable OCM degrades the run; it is not a cluster failure"
    assert data["ocm_lookup_state"] == state
    assert data["ocm_available"] is False
    assert data["ocm_cluster"] == {}
    assert reason in data["ocm_unavailable_reason"]
    assert "-1" not in data["ocm_unavailable_reason"]


@needs_ansible
def test_error_body_is_never_read_as_the_cluster():
    """A 500 whose body happens to carry an id must not become the cluster."""
    rc, _, data = _classify(
        ocm_cluster_result={"status": 500, "json": {"id": CLUSTER_ID}}
    )
    assert rc == 0
    assert data["ocm_available"] is False
    assert data["ocm_cluster"] == {}


def test_setup_looks_the_cluster_up_by_id_not_name():
    text = SETUP_TASKS.read_text()
    assert "clusters/{{ ocm_cluster_id | urlencode }}" in text
    assert "search=name" not in text

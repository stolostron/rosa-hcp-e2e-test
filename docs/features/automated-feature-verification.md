# 4.22 Feature Testing: Automated Feature Verification

## Overview

The feature verification playbook (`playbooks/verify_feature_flags.yml`) runs
post-provision to confirm that requested ROSA HCP features were correctly applied
to the cluster. It reads the live K8s resources (ROSAControlPlane, ROSAMachinePool,
ROSANetwork) and asserts that each requested feature's field is present with the
expected value.

## How It Works

```bash
./run-test-suite.py 21-verify-feature-flags --feature <feature1> --feature <feature2> \
  -e cluster_name=<name> \
  -e OCP_HUB_API_URL=<hub_api> \
  -e OCP_HUB_CLUSTER_USER=<user> \
  -e OCP_HUB_CLUSTER_PASSWORD=<password>
```

The playbook:
1. Logs into the hub cluster
2. Fetches ROSAControlPlane, ROSAMachinePool, and ROSANetwork JSON specs
3. Runs each feature check against the live spec
4. Records one status per requested feature: PASS, FAIL, WARN, or UNVERIFIED
5. Fails the playbook if any requested feature failed or was never checked

## Verification Results

Each feature check records its own outcome, and the summary reports only those
records.

| Result | Meaning |
|--------|---------|
| **PASS** | At least one assertion ran and all of them passed |
| **FAIL** | The check ran and an assertion failed (CRD, OCM or AWS side) |
| **WARN** | The installed CRD does not define the feature's field, so the feature cannot be applied; the check is not run |
| **UNVERIFIED** | No assertion ran for a requested feature — treated as a failure |

A feature with no recorded status is reported as UNVERIFIED and fails the run.
Checks that can lose all of their data sources must record `unverified`
explicitly (for example, availability zones when neither OCM nor a
ROSANetwork is available).

Features that were not requested are not checked and have no status: they do
not appear in the summary, the artifact, or JUnit. `long_cluster_name` is the
exception: the caller also runs it when the cluster name is longer than 20
characters, even if it was not requested. When it was not requested and the
name is short, it is skipped silently and records nothing.

In JUnit, FAIL and UNVERIFIED are failures and WARN is `<skipped>`.

A run is **degraded** when the environment kept it from verifying everything it
was asked to: OCM was unavailable, the AWS side of a feature could not be
checked, or a requested feature was WARN (the installed CRD cannot express it,
so nothing about it was verified). A degraded run adds a `verification_degraded`
testcase carrying the reasons; in CI (the `CI` environment variable is set, as
it is in Jenkins and Prow) that testcase is a failure and the playbook fails,
otherwise it is `<skipped>`. A warned feature's own testcase stays `<skipped>`:
the gap is a platform limitation, not a failure of the feature.

Before any check runs, `tasks/features/crd_support.yml` decides which requested
features the installed CRDs can express. It reads each CRD in `crd_field_map`
(built from each feature's registry `k8s_field` and `resource`) once via `oc get
crd` and walks each feature's full field path through every served version (for
example `network.networkType` is `spec.properties.network.properties.networkType`,
following `items` for arrays). The API server drops spec fields its CRD does not
define, so a feature whose field is missing can never be applied: it is recorded
as **WARN** and its CHECK is skipped by the `'<id>' not in
crd_unsupported_features` guard. If a CRD cannot be read, its features are checked
as usual.

A check that runs and fails is therefore always **FAIL**.
`tasks/verify_feature_rescue.yml` records it with the failed task's name and
message (the last stderr line for a failed command, collapsed to one line and
truncated to 300 characters). Nothing is recorded from the result of a task with
`no_log: true`, only its name: `no_log` hides output from the log but not from
`ansible_failed_result`.

## OCM lookup and degraded runs

Setup reads the OCM cluster id that CAPA writes to the ROSAControlPlane
(`status.id`) and fetches `GET /api/clusters_mgmt/v1/clusters/{id}`, so the
checks always read the cluster this control plane created, never another
cluster with the same name. The HTTP status is checked before the body is read.

| Outcome | Result |
|---------|--------|
| HTTP 200 with the same id | OCM is available; checks cross-check OCM |
| HTTP 404, a different id, or no `status.id` on the ROSAControlPlane | **The run fails**: the cluster the CRD describes is not in OCM. Usually the credentials in `rosa-creds-secret` point at a different OCM environment (staging vs production) than the one CAPA used |
| No OCM credentials, SSO unreachable, token exchange failed, or any other HTTP status | OCM is unavailable: checks fall back to the CRD and the run is **degraded**, with the reason recorded |

When OCM is available, setup also queries the cluster's node pools once. Checks
that cross-check a pool read the cluster's own pool (`ocm_rmp_pools`, matched by
`rmp.spec.nodePoolName`) or the default pools (`ocm_default_pools`, named exactly
`workers` or `workers-<n>`), never a pool by position, and assert the query's HTTP
status (`ocm_node_pools_status`) first. AWS-side checks use the region the
ROSAControlPlane reports (`cluster_region`, from `rcp.spec.region`).

The artifact records `environment.degraded` and `degraded_reason` (each cause:
OCM, AWS side, warned features) and lists `warned_features`.

## Verified Features

### ROSAControlPlane Features

| Feature | CLI Flag | K8s Field | What is Verified |
|---------|----------|-----------|-----------------|
| `no_cni` | `--feature no-cni` | `.spec.network.networkType` | Value is `Other` |
| `private_network` | `--feature private` | `.spec.endpointAccess` | Value is `Private` |
| `external_oidc` | `--feature external-oidc` | `.spec.enableExternalAuthProviders` | `true`, plus `externalAuthProviders` array with issuerURL, audiences, claimMappings |
| `fips` | `--feature fips` | `.spec.fips` | Value is `Enabled` |
| `etcd_kms` | `--feature etcd-kms` | `.spec.etcdEncryptionKMSARN` | Non-empty, starts with `arn:aws:kms:`, matches the requested ARN if provided; OCM reports the cluster using that key; the key exists and is Enabled in AWS |
| `image_registry` | `--feature image-registry` | `.spec.clusterRegistryConfig` | Structure present; `allowedRegistriesForImport` matches `registry_domain` and `registrySources.allowedRegistries` matches `allowed_registry` (both default `quay.io`) |
| `additional_tags` | `--feature tags` | `.spec.additionalTags` | Default tags (env, purpose, automated) present; custom tags match in the CRD and in OCM `aws.tags` |
| `domain_prefix` | `--feature domain` | `.spec.domainPrefix` | Non-empty, <= 15 chars, matches `domain_prefix`, else `name_prefix`, else `cluster_name` without the `-rosa-hcp` suffix (how `create_rosa_hcp_cluster.yml` derives it) |
| `channel_group` | `--feature channel-group` | `.spec.channelGroup` | Valid value (stable, fast, candidate), matches requested |
| `default_autoscaling` | `--feature autoscaling` | `.spec.defaultMachinePoolSpec.autoscaling` | `minReplicas`/`maxReplicas` match expected (default: 2/4 when enabled, 2/2 otherwise) |
| `audit_logging` | `--feature log-forwarding` | `.spec.cloudWatchlogForwarder` | Structure present, CloudWatch role ARN and/or log group match if provided |

### ROSAMachinePool Features

| Feature | CLI Flag | K8s Field | What is Verified |
|---------|----------|-----------|-----------------|
| `disk_size` | `--feature disk-size` | `.spec.volumeSize` | Matches requested value (CI default: 500, default: 300) |
| `parallel_upgrade` | `--feature parallel-upgrade` | `.spec.updateConfig.rollingUpdate` | `maxSurge` matches `max_surge`, which defaults to `parallel_node_upgrade` (CI default 2); `maxUnavailable` defaults to 0 |
| `security_groups` | `--feature security-groups` | `.spec.additionalSecurityGroups` | Non-empty array always; matches the requested SG IDs when provided |

### ROSANetwork Features

| Feature | CLI Flag | K8s Field | What is Verified |
|---------|----------|-----------|-----------------|
| `availability_zones` | `--feature azs` | `.spec.availabilityZones` | >= 2 AZs, all in expected AWS region |

## Feature Groups

Pre-configured feature groups for common test scenarios:

```bash
./run-test-suite.py 20-rosa-hcp-provision --feature-group day1-basic
```

| Group | Features | Description |
|-------|----------|-------------|
| `day1-basic` | domain_prefix, availability_zones, additional_tags, channel_group, default_autoscaling | Default provisioning features |
| `day1-combo` | image_registry, parallel_upgrade, disk_size | Non-default Day1 features |
| `day1-security` | etcd_kms, fips, security_groups | Security features (requires AWS KMS key) |
| `day1-networking` | external_oidc, audit_logging | Network/auth features (requires OIDC provider) |

## Dependencies

Features with automatic dependency resolution:

| Feature | Dependency | Effect |
|---------|-----------|--------|
| `break_glass_credentials` | `external_oidc` | Using `--feature break-glass` auto-adds `external_oidc` |
| `fips` | `etcd_kms` | Using `--feature fips` auto-adds `etcd_kms` |
| `byon` | `private_network` | Using BYON auto-adds `private_network` |

## Version Compatibility

Features are gated by OpenShift version. The framework rejects features
that require a newer version than the target cluster:

| Min Version | Features |
|-------------|----------|
| 4.18 | additional_tags, availability_zones, channel_group, domain_prefix |
| 4.19 | private_network, no_cni, external_oidc, etcd_kms, security_groups, disk_size, parallel_upgrade, image_registry, break_glass_credentials |
| 4.20 | audit_logging |
| 4.21 | fips |

## Jenkins Integration

Set `CLUSTER_FEATURES` in the Jenkins job parameters. The pipeline:

1. **Validate** (Stage 2) — dry-run validation of feature names, versions, dependencies
2. **Provision** (Stage 3) — provision with `--feature` flags
3. **Verify** (Stage 4) — run `21-verify-feature-flags` to confirm features applied

```
CLUSTER_FEATURES=no-cni,etcd-kms,domain
```

Multiple features are comma-separated. Extra vars for features requiring
input (e.g., KMS ARN) are passed via `EXTRA_FEATURE_VARS` or `ETCD_KMS_ARN`.

## Files

| File | Purpose |
|------|---------|
| `playbooks/verify_feature_flags.yml` | Main verification playbook (18 feature checks) |
| `tasks/features/crd_support.yml` | Records features the installed CRDs cannot express as WARN and skips their checks |
| `tasks/verify_feature_rescue.yml` | Records a failed check as FAIL with the failed task and its message |
| `templates/schemas/feature-registry.yml` | Feature definitions, var mappings, groups, dependencies |
| `templates/schemas/version-compatibility.yml` | Version gating rules |
| `feature_manager.py` | CLI `--feature` flag resolution to Ansible extra vars |
| `run-test-suite.py` | CLI entry point with `--feature`, `--feature-group`, `--validate-only` |
| `tests/test_feature_manager.py` | Unit tests for FeatureManager (aliases, deps, validation, groups) |

## Example Output

```
═══════════════════════════════════════════════════════════════
FEATURE FLAG VERIFICATION SUMMARY
═══════════════════════════════════════════════════════════════

Cluster: my-rosa-hcp
Namespace: ns-rosa-hcp
Cluster Version: 4.22.0
Requested: no_cni, domain_prefix, additional_tags

───────────────────────────────────────────────────────────────
PASSED (3):
  ✓ no_cni
  ✓ domain_prefix
  ✓ additional_tags

SKIPPED: 15 (feature not requested — not an error)
═══════════════════════════════════════════════════════════════
```

## Related PRs

- [PR #65](https://github.com/stolostron/rosa-hcp-e2e-test/pull/65) - feat: feature flag framework
- [PR #67](https://github.com/stolostron/rosa-hcp-e2e-test/pull/67) - feat: security group automation
- [PR #70](https://github.com/stolostron/rosa-hcp-e2e-test/pull/70) - feat: break-glass credential diagnostic

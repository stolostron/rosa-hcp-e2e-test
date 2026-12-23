# 4.22 Feature Testing: External OIDC

| Field | Value |
|-------|-------|
| Feature ID | `external_oidc` |
| CLI Flag | `--feature external-oidc` |
| Category | Security & Authentication |
| Phase | Day1 |
| Type | boolean |
| Mutable | No |
| Requires Input | No |
| CRD Resource | `ROSAControlPlane` |
| K8s Field | `.spec.enableExternalAuthProviders` |
| Min Version | 4.19 |
| Ansible Variable | `external_oidc` |

## Description

Enables external OIDC authentication on the cluster. Sets
`enableExternalAuthProviders: true` on the ROSAControlPlane. When
`oidc_issuer_url` is also provided, configures the `externalAuthProviders`
array with issuer URL, audiences, and claim mappings. Without an issuer URL,
only the boolean flag is set.

Required for break-glass credential operations.

## Usage

### Basic (flag only)

```bash
./run-test-suite.py 20-rosa-hcp-provision --feature external-oidc
```

### With OIDC provider details

```bash
./run-test-suite.py 20-rosa-hcp-provision --feature external-oidc \
  -e oidc_issuer_url=https://login.microsoftonline.com/<tenant>/v2.0 \
  -e oidc_client_id=<client_id>
```

## Template Rendering

When `external_oidc` is `true` with OIDC details provided:

```yaml
spec:
  enableExternalAuthProviders: true
  externalAuthProviders:
    - name: capa-e2e-oidc
      issuer:
        issuerURL: https://login.microsoftonline.com/<tenant>/v2.0
        audiences:
          - <client_id>
      claimMappings:
        username:
          claim: email
          prefixPolicy: ""
      oidcClients:
        - componentName: console
          componentNamespace: openshift-console
          clientID: <client_id>
```

Without OIDC details, only `enableExternalAuthProviders: true` is rendered.

## Verification

Checked by `tasks/features/verify_external_oidc.yml`:

- **External auth enabled:** OCM reports `external_auth_config.enabled` when OCM
  is available; `ROSAControlPlane.spec.enableExternalAuthProviders` is the CRD
  fallback.
- **Status:** the control plane status is populated and carries the
  `ExternalAuthConfigured` condition.
- **Issuer:** when `externalAuthProviders` is configured, the issuer URL is
  present and reachable, and serves a valid OpenID Connect discovery document
  (fetched with Ansible's `uri` module); audiences are configured.
- **Claim mappings:** the username claim mapping is present.

## Test Coverage

| Test | File | Description |
|------|------|-------------|
| `test_external_oidc_renders_enabled` | `tests/test_feature_manager.py` | `enableExternalAuthProviders: true` rendered (3 templates) |
| `test_external_oidc_with_issuer_renders_providers` | `tests/test_feature_manager.py` | Full `externalAuthProviders` block with issuerURL + audiences (3 templates) |
| `test_external_oidc_false_omits_providers` | `tests/test_feature_manager.py` | Absent when `external_oidc: false` (3 templates) |
| `test_default_omits_external_oidc` | `tests/test_feature_manager.py` | Absent by default (3 templates) |
| `test_external_oidc_claim_mappings` | `tests/test_feature_manager.py` | Custom `username.claim` renders correctly (3 templates) |
| `test_external_oidc_flag_only_no_providers` | `tests/test_feature_manager.py` | Flag without issuer URL renders only `enableExternalAuthProviders` (3 templates) |
| `test_external_oidc_oidc_clients_block` | `tests/test_feature_manager.py` | `oidcClients` with clientID + clientSecret (3 templates) |
| `test_external_oidc_oidc_clients_without_secret` | `tests/test_feature_manager.py` | `oidcClients` without `clientSecret` (3 templates) |
| `test_external_oidc_groups_claim` | `tests/test_feature_manager.py` | Groups claim + prefix rendering (3 templates) |
| `test_external_oidc_groups_claim_without_prefix` | `tests/test_feature_manager.py` | Groups claim without prefix (3 templates) |
| `test_external_oidc_no_groups_by_default` | `tests/test_feature_manager.py` | No groups block by default (3 templates) |
| `test_external_oidc_custom_audiences` | `tests/test_feature_manager.py` | Custom audiences list (3 templates) |
| `test_external_oidc_custom_provider_name` | `tests/test_feature_manager.py` | Custom provider name (3 templates) |
| `test_external_oidc_custom_prefix_policy` | `tests/test_feature_manager.py` | Custom `prefixPolicy` value (3 templates) |
| `test_external_oidc_feature_metadata` | `tests/test_feature_manager.py` | Registry resource/k8s_field; compatibility min_version |
| `test_external_oidc_var_mapping` | `tests/test_feature_manager.py` | `external_oidc` in resolved extra vars |
| `test_external_oidc_alias` | `tests/test_feature_manager.py` | CLI alias `external-oidc` resolves to `external_oidc` |
| `test_external_oidc_rejected_on_418` | `tests/test_feature_manager.py` | Version gate rejects 4.18 |
| `test_external_oidc_valid_on_419` | `tests/test_feature_manager.py` | Version gate accepts 4.19+ |

## Live Testing

Verified on 2026-07-08 by provisioning a ROSA HCP 4.22.3 cluster with
`--feature external-oidc` via CAPA.

**Environment:**
- Hub cluster: ACM/MCE on VMware (qe6)
- ROSA HCP version: 4.22.3
- Region: us-west-2
- Provisioned via: `./run-test-suite.py 20-rosa-hcp-provision --feature external-oidc -e openshift_version=4.22.3 -e name_prefix=bg70`

**Results:**
- `enableExternalAuthProviders: true` confirmed in ROSAControlPlane spec
- Cluster reached `ready` state in 15 minutes
- Standard kubeconfig secret absent (expected — no `kubeadmin` on external-auth clusters)
- Bootstrap kubeconfig secret present
- Break-glass credential creation succeeded against the provisioned cluster
  (see [break-glass live testing](break-glass-credentials.md#live-testing))

## Related

- [Automated Feature Verification](automated-feature-verification.md)
- [Break-Glass Credentials](break-glass-credentials.md) (depends on this feature)
- Feature Group: `day1-networking`

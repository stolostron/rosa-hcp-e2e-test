# 4.22 Feature Testing: Domain Prefix

| Field | Value |
|-------|-------|
| Feature ID | `domain_prefix` |
| CLI Flag | `--feature domain` |
| Category | Configuration |
| Phase | Day1 |
| Type | string |
| Mutable | No |
| Requires Input | No |
| CRD Resource | `ROSAControlPlane` |
| K8s Field | `.spec.domainPrefix` |
| Min Version | 4.18 |
| Ansible Variable | `domain_prefix` |

## Description

Sets a custom domain prefix for the cluster API URL. Maximum 15
characters. Defaults to the role prefix or cluster name.

## Usage

```bash
./run-test-suite.py 20-rosa-hcp-provision --feature domain
```

The prefix is derived automatically from the role prefix or cluster name.
To override:

```bash
./run-test-suite.py 20-rosa-hcp-provision --feature domain \
  -e domain_prefix=myprefix
```

## Template Rendering

The domain prefix falls back through: `domain_prefix` → `rosa_role_prefix` → `cluster_name`.

```yaml
spec:
  domainPrefix: {{ domain_prefix | default(rosa_role_prefix) | default(cluster_name) }}
```

The resulting cluster API URL becomes `https://api.<prefix>.<base_domain>:443`.

## Verification

Checked by `tasks/features/verify_domain_prefix.yml`. The expected value mirrors how
`playbooks/create_rosa_hcp_cluster.yml` provisions the cluster:

- `domain_prefix` was requested: it is used as-is.
- Otherwise `name_prefix` was requested: it was used as `domain_prefix`.
- Otherwise, a `cluster_name` of the form `<prefix>-rosa-hcp` is stripped to
  recover `<prefix>` (suite 21 may only receive the cluster name).
- With none of the above, provisioning generated a random `test-<n>` prefix
  that suite 21 cannot know, so only the field's shape is verified.

- **OCM** (when OCM is available): `domain_prefix` is non-empty and at most 15
  characters; when a value was requested, it must equal that value.
- **CRD fallback** (when OCM is unavailable): `ROSAControlPlane.spec.domainPrefix`
  meets the same shape and equality checks.

## Related

- [Automated Feature Verification](automated-feature-verification.md)
- Feature Group: `day1-basic`

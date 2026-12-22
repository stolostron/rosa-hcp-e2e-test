# Long Cluster Name

| Field | Value |
|---|---|
| Feature ID | `long_cluster_name` |
| K8s Field | `.spec.rosaClusterName` on `ROSAControlPlane` |
| Requested with | `-e requested_features=long_cluster_name` (not a `--feature` value) |
| Registry | not a registry feature; suite 21 accepts it in addition to `crd_field_map` keys |

## Description

The cluster name must be longer than 20 characters to exercise ROSA's long-name
handling. The caller (`playbooks/verify_feature_flags.yml`) runs this check only
when the cluster name is longer than 20 characters or `long_cluster_name` was
requested. A short name that was not requested skips the check silently and
records nothing, so it is not a failure unless it was asked for.

## Verification

Checked by `tasks/features/verify_long_cluster_name.yml`:

- `ROSAControlPlane.spec.rosaClusterName` is set, equals the cluster name, and is
  longer than 20 characters.
- When `long_cluster_name` was requested and the name is shorter, the check fails.

## Related

- [Automated Feature Verification](automated-feature-verification.md)

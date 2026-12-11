# 4.22 Feature Testing: Default MachinePool Autoscaling

| Field | Value |
|-------|-------|
| Feature ID | `default_autoscaling` |
| CLI Flag | `--feature autoscaling` |
| Category | Scaling |
| Phase | Day1 |
| Type | boolean |
| Mutable | Yes |
| Requires Input | No |
| CRD Resource | `ROSAControlPlane` |
| K8s Field | `.spec.defaultMachinePoolSpec.autoscaling` |
| Min Version | 4.18 |
| Ansible Variable | `default_autoscaling` |

## Description

Enables autoscaling on the default machine pool. When enabled, the test
defaults the range to min=2, max=4. Without the feature flag, the
template renders a fixed range of min=2, max=2.

CAPA requires `minReplicas` and `maxReplicas` to be equal to or a multiple
of the availability zone count. The 2/4 defaults assume the default 2 AZs;
with 3 AZs use e.g. min=3, max=6.

## Usage

### Default range (2-4)

```bash
./run-test-suite.py 20-rosa-hcp-provision --feature autoscaling
```

### Custom range

```bash
./run-test-suite.py 20-rosa-hcp-provision --feature autoscaling \
  -e mp_min_replicas=3 \
  -e mp_max_replicas=6
```

`mp_min_replicas` and `mp_max_replicas` must be equal to or a multiple of
the availability zone count; the values above assume 3 AZs.

## Template Rendering

When `default_autoscaling` is `true`:

```yaml
spec:
  defaultMachinePoolSpec:
    instanceType: m5.xlarge
    autoscaling:
      minReplicas: 2
      maxReplicas: 4
```

Without the feature flag (fixed size):

```yaml
spec:
  defaultMachinePoolSpec:
    instanceType: m5.xlarge
    autoscaling:
      minReplicas: 2   # machine_pool.min_replicas, default 2
      maxReplicas: 2   # machine_pool.max_replicas, default 2
```

## Verification

Checked by `tasks/features/verify_default_autoscaling.yml`:

- **CRD:** `ROSAControlPlane.spec.defaultMachinePoolSpec.autoscaling` `minReplicas`
  and `maxReplicas` equal the requested values. The test defaults to
  `mp_min_replicas=2` and `mp_max_replicas=4` when autoscaling is enabled
  (2/2 otherwise), which assumes the default 2 AZs; CAPA requires both values
  to be equal to or a multiple of the availability zone count. Always checked.
- **OCM** (when OCM is available): the cluster's `nodes.autoscale_compute` range is
  set and valid, and the autoscaling ranges of the **default** node pools sum to
  the requested min/max. Default pools are the ones CAPA creates from
  `defaultMachinePoolSpec`, named exactly `workers` or `workers-<n>` (one per
  availability zone); extra machine pools such as `workers-extra` do not count.

## Related

- [Automated Feature Verification](automated-feature-verification.md)
- Feature Group: `day1-basic`

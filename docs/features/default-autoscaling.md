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

Enables autoscaling on the default machine pool. When enabled, the
default replicas range is min=2, max=4. Without the autoscaling
feature flag, the range is derived from the AZ count
(min=`len(AZs)`, max=`len(AZs)*2`).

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

Without autoscaling (derived from AZ count):

```yaml
spec:
  defaultMachinePoolSpec:
    instanceType: m5.xlarge
    autoscaling:
      minReplicas: 1   # len(availability_zones_list), default 1
      maxReplicas: 2   # len(availability_zones_list) * 2
```

## Verification

Checked by `tasks/features/verify_default_autoscaling.yml`:

- **CRD:** `ROSAControlPlane.spec.defaultMachinePoolSpec.autoscaling` `minReplicas`
  and `maxReplicas` equal the requested values (`mp_min_replicas`, default 2;
  `mp_max_replicas`, default 4 when autoscaling is enabled, otherwise 2). Always checked.
- **OCM** (when OCM is available): the cluster's `nodes.autoscale_compute` range is
  set and valid, and the autoscaling ranges of the **default** node pools sum to
  the requested min/max. Default pools are the ones CAPA creates from
  `defaultMachinePoolSpec`, named exactly `workers` or `workers-<n>` (one per
  availability zone); extra machine pools such as `workers-extra` do not count.

## Related

- [Automated Feature Verification](automated-feature-verification.md)
- Feature Group: `day1-basic`

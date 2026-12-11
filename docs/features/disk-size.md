# 4.22 Feature Testing: Root Disk Size

| Field | Value |
|-------|-------|
| Feature ID | `disk_size` |
| CLI Flag | `--feature disk-size` |
| Category | Node Configuration |
| Phase | Day1 |
| Type | number |
| Mutable | No |
| Requires Input | No |
| CRD Resource | `ROSAMachinePool` |
| K8s Field | `.spec.volumeSize` |
| Min Version | 4.19 |
| Ansible Variable | `root_volume_size` |

## Description

Sets the root volume size (in GiB) for worker nodes. Default: 300 GiB.
CI default: 500 GiB.

## Usage

### CI default (500 GiB)

```bash
./run-test-suite.py 20-rosa-hcp-provision --feature disk-size
```

### Custom size

```bash
./run-test-suite.py 20-rosa-hcp-provision --feature disk-size \
  -e root_volume_size=1000
```

## Template Rendering

Rendered on **ROSAMachinePool** (not ROSAControlPlane) only when
`root_volume_size` is defined:

```yaml
apiVersion: infrastructure.cluster.x-k8s.io/v1beta2
kind: ROSAMachinePool
spec:
  # Only rendered if root_volume_size is defined
  volumeSize: 500
```

Without `--feature disk-size`, `volumeSize` is omitted entirely and
ROSA uses its default of 300 GiB.

## Verification

Checked by `tasks/features/verify_disk_size.yml`:

- **CRD:** `ROSAMachinePool.spec.volumeSize` equals the requested size
  (`root_volume_size`, default 300; CI uses 500). Always checked.
- **OCM cross-check** (when OCM is available): the cluster's own node pool —
  selected by `spec.nodePoolName`, never by position — reports
  `aws_node_pool.root_volume.size` equal to the CRD `volumeSize`. A failed node
  pool query (non-200) fails the check with the HTTP status.

Setup queries `GET /api/clusters_mgmt/v1/clusters/{id}/node_pools` once for every
check that cross-checks a node pool.

## Related

- [Automated Feature Verification](automated-feature-verification.md)
- Feature Group: `day1-combo`

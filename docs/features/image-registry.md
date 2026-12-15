# 4.22 Feature Testing: Image Registry Config

| Field | Value |
|-------|-------|
| Feature ID | `image_registry` |
| CLI Flag | `--feature image-registry` |
| Category | Storage |
| Phase | Day1 |
| Type | boolean |
| Mutable | Yes |
| Requires Input | No |
| CRD Resource | `ROSAControlPlane` |
| K8s Field | `.spec.clusterRegistryConfig` |
| Min Version | 4.19 |
| Ansible Variable | `image_registry_config` |

## Description

Configures the cluster internal image registry with allowed registries
for import and registry sources. Default registry domain: `quay.io`.

## Usage

### Default registry (quay.io)

```bash
./run-test-suite.py 20-rosa-hcp-provision --feature image-registry
```

### Custom registry domain

```bash
./run-test-suite.py 20-rosa-hcp-provision --feature image-registry \
  -e registry_domain=registry.example.com \
  -e allowed_registry=registry.example.com
```

## Template Rendering

When `image_registry_config` is `true`:

```yaml
spec:
  clusterRegistryConfig:
    allowedRegistriesForImport:
      - domainName: "quay.io"
        insecure: false
    registrySources:
      allowedRegistries:
        - "quay.io"
```

## Verification

Checked by `tasks/features/verify_image_registry.yml`. The template fills two lists
from two inputs: `allowedRegistriesForImport` from `registry_domain` and
`registrySources.allowedRegistries` from `allowed_registry` (each defaulting to
`quay.io`). The check asserts both, per list:

- **OCM** (when OCM is available): `registry_config.allowed_registries_for_import`
  contains `registry_domain`, and `registry_config.registry_sources.allowed_registries`
  contains `allowed_registry`.
- **CRD fallback** (when OCM is unavailable): the same two lists on
  `ROSAControlPlane.spec.clusterRegistryConfig`.

## Related

- [Automated Feature Verification](automated-feature-verification.md)
- Feature Group: `day1-combo`

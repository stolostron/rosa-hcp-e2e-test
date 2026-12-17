# CAPA Cluster Provisioning - OpenShift 4.23 RC

| Field | Value |
|---|---|
| **Suite ID** | `24-rosa-hcp-provision-4-23` |
| **Tags** | `rosa`, `hcp`, `provisioning`, `network-automation`, `role-automation`, `4.23`, `candidate` |
| **Playbooks** | 1 |

## Overview

This test suite provisions a ROSA HCP cluster on OpenShift 4.23.0-rc.0 in the candidate channel. It mirrors suite 20 and pins the 4.23 build. Its `depends_on` matches suite 20, so it runs after `10-configure-mce-environment`.

## Prerequisites

- MCE hub cluster with CAPI/CAPA configured (suite 10)
- AWS credentials (AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY) in vars/user_vars.yml
- OpenShift cluster login credentials configured
- rosa-creds-secret created in multicluster-engine namespace

## Quick start

```bash
./run-test-suite.py 24-rosa-hcp-provision-4-23 -e name_prefix=qe423
```

Using name_prefix automatically sets cluster_name and domain_prefix consistently

## Customization

- **`openshift_version`:** pinned to 4.23.0-rc.0 by the suite
- **`channel_group`:** pinned to candidate by the suite
- **`aws_region`:** AWS region for deployment (default: us-west-2)

## Expected results

- ROSANetwork resource created with CloudFormation stack
- ROSARoleConfig resource created with IAM roles and OIDC
- ROSAControlPlane ready on OpenShift 4.23.0-rc.0

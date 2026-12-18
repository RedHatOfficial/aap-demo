---
type: Guide
title: AAP monitoring addon
description: Install the optional AAP-focused Prometheus and Grafana monitoring addon.
tags: [monitoring, prometheus, grafana, addons, okf]
status: draft
stale_after: 2027-01-28
resource: https://github.com/RedHatOfficial/aap-demo
---

# AAP monitoring addon

The Python command's optional monitoring addon installs Prometheus, Grafana, and a JSON
adapter that reads AAP controller data through the Gateway API. It is designed for local
customer demonstrations, not production monitoring.

## Use it

Enable monitoring after AAP is ready:

```bash
aap-demo enable monitoring
aap-demo status monitoring
```

Enabling provisions everything it needs. The addon uses the local AAP admin password once to
create a read-only `aap-monitoring-reader` user (the `Platform Auditor` role), then mints a
read-scoped Gateway token as that user. The token is stored in the `aap-monitoring-reader`
Secret in the AAP namespace and copied into the addon, which authenticates with Bearer auth.
The reader's password is never stored. The Gateway URL is discovered from the AAP route, and an
existing working token is reused on re-enable. `aap-demo disable monitoring` removes the user
(and so its token) and the Secret.

To monitor a real AAP cluster, supply your own least-privilege credential and HTTPS endpoint.
Provisioning is skipped:

```bash
export AAP_MONITORING_CREDENTIAL_SECRET=aap-monitoring-reader
export AAP_MONITORING_GATEWAY_URL=https://aap.example.test
aap-demo enable monitoring
```

The Secret must contain base64-encoded `username` and `password` keys. The addon never uses the
AAP admin credential for scraping and refuses an HTTP endpoint. A Secret you supply is never
deleted by `disable`.

`enable` prints the Grafana URL, username and password. `status monitoring` shows them again.
While the addon is enabled, `aap-demo status` also lists the Grafana route and username under
Credentials; its password appears there only with `AAP_MONITORING_SHOW_PASSWORD=1`, the same
opt-in `status monitoring` honors. The password is stored in the credential file under the addon
state directory. Prometheus and the adapter are cluster-internal, so neither is shown.

The alias below addresses the same Python addon:

```bash
aap-demo enable prometheus
```

Remove the addon and its namespace-owned resources with:

```bash
aap-demo disable monitoring
```

## What is installed

- Prometheus with 24 hours of local retention and a 2 GiB PVC.
- Grafana with the version-controlled AAP Platform Overview dashboard.
- `json-exporter`, which queries the HTTPS Gateway-proxied controller API using a supplied
  least-privilege credential copied into an addon-owned Secret and exposes internal Prometheus metrics.
- A Grafana OpenShift Route. Prometheus and the adapter stay cluster-internal.

The first implementation uses static Prometheus scraping because the supported MicroShift
cluster does not provide Prometheus Operator CRDs. ServiceMonitor support remains a future
compatibility-gated extension.

## Troubleshooting

Check the addon resources and logs without printing Secret contents:

```bash
kubectl get pods -n aap-monitoring
kubectl get route grafana -n aap-monitoring
kubectl logs deployment/json-exporter -n aap-monitoring
kubectl logs deployment/prometheus -n aap-monitoring
```

If the adapter reports authorization failures, confirm that the supplied read-only credential
and HTTPS Gateway URL are valid, then rerun `aap-demo enable monitoring`. If the
dashboard shows no job data, the AAP controller may not have any jobs yet; the initial
population helper is intentionally deferred until its Gateway write contract is validated.

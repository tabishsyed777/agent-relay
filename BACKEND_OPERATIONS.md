# Agent Relay backend operations

Use one PostgreSQL primary for orders and reservations. Retry an order with the original SKU and quantity. Do not attach a real payment processor to the mock ledger. The dashboard is the only component covered by the operator boundary.

For private operation, set `RELAY_ENV=production` and inject `RELAY_OPERATOR_PASSWORD` from a secret store. Generate a unique random password of at least 32 characters. Use HTTP Basic with username `operator` behind a trusted HTTPS proxy that preserves the host and scheme. Restrict direct access to the upstream and authenticate health probes. Local mode without a password is unauthenticated and must stay on loopback. This is a single-operator control, without per-user roles.

## Release checks

Run the repository test suite on an isolated staging copy. Confirm startup with the intended environment, exercise the changed path and inspect logs for failures. Record the deployed revision and monitor errors, latency and storage usage. Keep the public sample site separate from private data.

## Recovery

Stop new writes, preserve logs and snapshot persistent state. Restore the previous application revision and configuration in staging. Reconcile writes since the snapshot before restoring data or accepting traffic. Verify the original failing case before retrying the release.

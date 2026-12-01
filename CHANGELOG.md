# Changelog

## 0.3.0
  * Fixed discovery 400s from hidden/excluded replication-key fields leaving dangling metadata.[#12](https://github.com/singer-io/tap-zoho-crm/pull/12)
  * Synced `users` schema with Zoho's current API: renamed 3 `$`-prefixed fields, added 7 new fields.
  * Discovery now probes each dynamic module's records endpoint, excluding NOT_SUPPORTED modules.

## 0.2.0
  * 403-inaccessible streams are now excluded from the catalog during discovery instead of failing entirely. [#9](https://github.com/singer-io/tap-zoho-crm/pull/9)
  * Added unit tests for discovery access-check behavior.
  * Bump singer-python to 6.8.0 and requests to 2.34.2 (CVE-2026-25645)

## 0.1.0
  * Upgrade the Python version used by CircleCI. [#11](https://github.com/singer-io/tap-zoho-crm/pull/11)
  * Bump requests to 2.34.2 and singer-python to 6.8.0.
  * Update unit tests

## 0.0.1
  * Initial Commit
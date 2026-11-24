# deps-drift

Committed on 2022-06-01, when packaging 21.3 was current. The code uses
LegacyVersion, removed in packaging 22.0, and nothing is pinned. Installed
today the tests fail; installed with the releases of the commit date they pass.
Expected verdict: FAIL with dependency_drift and unpinned_or_loose_dependency.
The test harness commits a copy at the date in expected.toml.

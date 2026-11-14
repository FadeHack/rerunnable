# deps-unpinned

Depends on packaging with no version and no lock file. The code uses
LegacyVersion, removed in packaging 22.0, so today's install breaks it.
Expected verdict: FAIL with unpinned_or_loose_dependency and tests_fail_as_is.

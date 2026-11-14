# optional-default

Imports tomli_w at module level, but declares it only in the `write`
extra, which the install instructions never mention.
Expected verdict: FAIL with install_needs_unstated_steps and tests_fail_as_is.

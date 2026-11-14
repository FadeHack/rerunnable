# install-network

setup.py tries to download a file and open a raw socket while building.
Both fail quietly, so the install still succeeds. Expected verdict:
PASS_WITH_WARNINGS with runtime_network_access (high, stage env).

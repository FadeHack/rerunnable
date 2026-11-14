# deps-conflict

requirements.txt pins packaging==23.2 while pyproject.toml asks for
packaging>=24. The two cannot both hold.
Expected verdict: PASS_WITH_WARNINGS with conflicting_dependency_constraints (high).

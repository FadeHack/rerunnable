# mem-limit

The simulation keeps allocating until the container memory limit kills it.
Expected verdict: INCONCLUSIVE, resource_limit_exceeded.

```bash
pip install .[test]
python simulate.py
```

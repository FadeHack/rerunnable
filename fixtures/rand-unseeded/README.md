# rand-unseeded

The script draws from `random` without a seed, so `results.csv` changes on
every run. Expected verdict: FAIL, nondeterministic_output and
unseeded_randomness.

```bash
pip install .[test]
python simulate.py
```

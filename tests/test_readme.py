from pathlib import Path

from rerunnable.adapters.base import Candidate
from rerunnable.readme import candidates, from_markdown, from_rst

MD = """\
# Demo

Install:

```bash
pip install -e .
# comment line
python train.py --epochs 3
```

```console
$ python -m demo.fit \\
    --out results/
results written
$ ls results
```

```python
import demo
```

```
python plain.py
```

~~~sh
% make all
~~~
"""


def texts(cands: list[Candidate]) -> list[str]:
    return [c.text for c in cands]


def test_markdown_blocks() -> None:
    got = from_markdown(MD, "README.md")
    assert texts(got) == [
        "pip install -e .",
        "python train.py --epochs 3",
        "python -m demo.fit --out results/",
        "ls results",
        "python plain.py",
        "make all",
    ]
    assert [c.line for c in got] == [6, 8, 12, 15, 23, 27]
    assert {c.file for c in got} == {"README.md"}


def test_console_needs_prompt() -> None:
    md = "```console\noutput only\n$ echo hi\n```\n"
    assert texts(from_markdown(md, "R.md")) == ["echo hi"]


def test_repl_lines_dropped() -> None:
    md = "```\n>>> import x\n... more\npython run.py\n```\n"
    assert texts(from_markdown(md, "R.md")) == ["python run.py"]


def test_longer_fence_and_unclosed() -> None:
    md = "````bash\n```\npython a.py\n````\n```bash\npython b.py\n"
    assert texts(from_markdown(md, "R.md")) == ["```", "python a.py", "python b.py"]


def test_indented_fence_inside_list() -> None:
    md = "1. Run:\n\n   ```bash\n   python a.py\n   ```\n"
    assert texts(from_markdown(md, "R.md")) == ["python a.py"]


RST = """\
Demo
====

.. code-block:: bash

   pip install .
   python run.py \\
       --fast

Some text.

.. code-block:: python

   import demo

.. code:: console

   $ python -m demo
   output
"""


def test_rst_blocks() -> None:
    got = from_rst(RST, "README.rst")
    assert texts(got) == ["pip install .", "python run.py --fast", "python -m demo"]
    assert [c.line for c in got] == [6, 7, 18]


def test_candidates_order_and_dedupe(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text("```bash\npython a.py\n```\n")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "b.md").write_text("```bash\npython b.py\npython a.py\n```\n")
    (tmp_path / "docs" / "a.md").write_text("```bash\npython c.py\n```\n")
    (tmp_path / "docs" / "deep").mkdir()
    (tmp_path / "docs" / "deep" / "x.md").write_text("```bash\npython deep.py\n```\n")
    got = candidates(tmp_path)
    assert [(c.file, c.text) for c in got] == [
        ("README.md", "python a.py"),
        ("docs/a.md", "python c.py"),
        ("docs/b.md", "python b.py"),
    ]


def test_candidates_skip_large_and_missing(tmp_path: Path) -> None:
    assert candidates(tmp_path) == []
    (tmp_path / "README.md").write_text("```bash\npython a.py\n```\n" + "x" * 2_000_000)
    assert candidates(tmp_path) == []


def test_readme_without_extension(tmp_path: Path) -> None:
    (tmp_path / "README").write_text("```bash\npython a.py\n```\n")
    assert texts(candidates(tmp_path)) == ["python a.py"]


def test_symlinks_ignored(tmp_path: Path) -> None:
    outside = tmp_path / "outside.md"
    outside.write_text("```bash\npython a.py\n```\n")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "README.md").symlink_to(outside)
    assert candidates(repo) == []

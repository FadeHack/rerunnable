import pytest

from rerunnable.bench.select import (
    Cand,
    allocate,
    find_tag,
    github,
    main_language,
    osi,
    parse_refs,
    sample,
    track_of,
    version_of,
)

SHA1 = "1" * 40
SHA2 = "2" * 40
SHA3 = "3" * 40


def test_version_of() -> None:
    body = "**Version:** <!--version-->v0.6-0<!--end-version-->\n**Editor:**"
    assert version_of(body) == "v0.6-0"
    assert version_of("**Version:** <!--version--> 1.2 <!--end-version-->") == "1.2"
    assert version_of("**Version:** <!--version--><!--end-version-->") is None
    assert version_of("no marker") is None


def test_track_of() -> None:
    assert track_of(["accepted", "Track: 6 (ESE)", "Python"]) == "ESE"
    assert track_of(["accepted", "Python"]) is None


@pytest.mark.parametrize(
    "url,want",
    [
        ("https://github.com/Org/Repo", "https://github.com/Org/Repo"),
        ("https://github.com/Org/Repo.git", "https://github.com/Org/Repo"),
        ("http://github.com/Org/Repo/", "https://github.com/Org/Repo"),
        ("https://www.github.com/Org/Repo/tree/main", "https://github.com/Org/Repo"),
        ("https://gitlab.com/org/repo", None),
        ("https://github.com/org", None),
    ],
)
def test_github(url: str, want: str | None) -> None:
    assert github(url) == want


def test_main_language() -> None:
    assert main_language({"Python": 900, "C": 100}) == "Python"
    assert main_language({"Jupyter Notebook": 5000, "Python": 900}) == "Jupyter Notebook"
    assert main_language({}) is None


def test_osi() -> None:
    assert osi("MIT") and osi("BSD-3-Clause") and osi("GPL-3.0") and osi("Apache-2.0")
    assert not osi("NOASSERTION")
    assert not osi(None)
    assert not osi("CC-BY-4.0")


def test_parse_refs_prefers_peeled() -> None:
    text = (
        f"{SHA1}\trefs/tags/v1.0\n{SHA2}\trefs/tags/v1.0^{{}}\n{SHA3}\trefs/tags/1.1\n"
        f"{SHA3}\trefs/heads/main\n"
    )
    assert parse_refs(text) == {"v1.0": SHA2, "1.1": SHA3}


def test_find_tag() -> None:
    refs = {"v1.0": SHA1, "1.1": SHA2, "release-2.0": SHA3}
    assert find_tag("v1.0", refs) == ("v1.0", SHA1)
    assert find_tag("1.0", refs) == ("v1.0", SHA1)
    assert find_tag("v1.1", refs) == ("1.1", SHA2)
    assert find_tag("2.0", refs) is None
    assert find_tag(None, refs) is None


def test_allocate_equal_then_by_size() -> None:
    assert allocate({"a": 50, "b": 50, "c": 50}, 9) == {"a": 3, "b": 3, "c": 3}
    assert allocate({"a": 50, "b": 40, "c": 30}, 10) == {"a": 4, "b": 3, "c": 3}
    # A small stratum gives what it has; the rest goes to the others.
    assert allocate({"a": 2, "b": 50, "c": 50}, 12) == {"a": 2, "b": 5, "c": 5}
    assert allocate({"a": 1, "b": 1}, 5) == {"a": 1, "b": 1}


def cands(track: str, n: int) -> list[Cand]:
    return [
        Cand(id=f"joss-{track}{i}", url=f"https://github.com/o/{track}{i}", track=track)
        for i in range(n)
    ]


def test_sample_is_seeded_stratified_and_disjoint() -> None:
    pool = cands("AASS", 20) + cands("ESE", 20) + cands("PE", 3)
    picked, pilot = sample(pool, n=12, pilot_per=1, seed=7)
    again = sample(pool, n=12, pilot_per=1, seed=7)
    assert (picked, pilot) == again
    assert len(pilot) == 3 and {c.track for c in pilot} == {"AASS", "ESE", "PE"}
    assert len(picked) == 12
    assert not {c.id for c in picked} & {c.id for c in pilot}
    by = {t: sum(c.track == t for c in picked) for t in ["AASS", "ESE", "PE"]}
    assert by == {"AASS": 5, "ESE": 5, "PE": 2}
    other, _ = sample(pool, n=12, pilot_per=1, seed=8)
    assert [c.id for c in other] != [c.id for c in picked]


def test_sample_order_of_input_does_not_matter() -> None:
    pool = cands("AASS", 10) + cands("ESE", 10)
    a = sample(pool, n=6, pilot_per=1, seed=1)
    b = sample(list(reversed(pool)), n=6, pilot_per=1, seed=1)
    assert a == b

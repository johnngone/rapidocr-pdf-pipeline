import pytest

from tools.ci_plan import plan


@pytest.mark.parametrize(
    "ref,tags,expected",
    [
        ("refs/heads/main", [], True),
        ("refs/heads/main", ["v1.2.3"], False),
        ("refs/heads/main", ["v1.2.2"], True),
        ("refs/pull/1/merge", ["v1.2.3"], True),
        ("refs/tags/v1.2.3", ["v1.2.3"], True),
    ],
)
def test_release_deduplication_keeps_one_full_check(ref, tags, expected):
    assert plan(ref, "1.2.3", tags) is expected


@pytest.mark.parametrize("ref", ["refs/tags/v1.2.2", "refs/tags/v1.2.3-preview"])
def test_invalid_release_tag_fails_before_build(ref):
    with pytest.raises(ValueError):
        plan(ref, "1.2.3", [])

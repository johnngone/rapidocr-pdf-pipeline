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


@pytest.mark.parametrize("prefix", ["", "release / "])
def test_parallel_gate_accepts_completed_application_checks(prefix):
    from tools.wait_for_checks import check_result

    assert check_result(
        [
            {
                "name": prefix + "Application checks",
                "status": "completed",
                "conclusion": "success",
            },
            {"name": prefix + "container", "status": "in_progress", "conclusion": None},
        ]
    )


@pytest.mark.parametrize(
    "conclusion", ["failure", "cancelled", "timed_out", "skipped", None]
)
def test_parallel_gate_rejects_unsuccessful_checks(conclusion):
    from tools.wait_for_checks import check_result

    with pytest.raises(RuntimeError, match="did not succeed"):
        check_result(
            [
                {
                    "name": "Application checks",
                    "status": "completed",
                    "conclusion": conclusion,
                }
            ]
        )


def test_parallel_gate_waits_for_checks_and_times_out(monkeypatch):
    from tools import wait_for_checks as gate

    assert not gate.check_result([])
    assert not gate.check_result(
        [{"name": "Application checks", "status": "queued", "conclusion": None}]
    )
    times = iter([0, 0, 10])
    monkeypatch.setattr(gate.time, "monotonic", lambda: next(times))
    monkeypatch.setattr(gate.time, "sleep", lambda seconds: None)
    with pytest.raises(TimeoutError):
        gate.wait(lambda: [], timeout=5)


def test_parallel_gate_rejects_ambiguous_checks():
    from tools.wait_for_checks import check_result

    job = {"name": "Application checks", "status": "completed", "conclusion": "success"}
    with pytest.raises(RuntimeError, match="Ambiguous"):
        check_result([job, job])


def test_parallel_gate_queries_current_attempt(monkeypatch):
    import json
    from tools import wait_for_checks as gate

    monkeypatch.setenv("GITHUB_REPOSITORY", "example/project")
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")

    def response(command, timeout):
        assert command == [
            "gh",
            "api",
            "repos/example/project/actions/runs/123/attempts/2/jobs?per_page=100",
        ]
        return json.dumps(
            {
                "jobs": [
                    {
                        "name": "Application checks",
                        "status": "completed",
                        "conclusion": "success",
                    }
                ]
            }
        ).encode()

    monkeypatch.setattr(gate.subprocess, "check_output", response)
    gate.main()

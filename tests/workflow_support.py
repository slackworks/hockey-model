"""Helpers that read one job of a workflow file as text.

A workflow test does not run the workflow. It reads the job text and checks the rules that a
text read can hold.
"""

import re


def assert_actions_pinned(text: str) -> None:
    """Fail when an action is not a 40-hex commit with a version comment beside it."""
    uses = re.findall(r"^\s*- uses: (\S+)(.*)$", text, re.MULTILINE)
    assert uses, "the workflow uses no action"
    for ref, rest in uses:
        assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", ref), ref
        assert re.search(r"# v[0-9]+\.[0-9]+\.[0-9]+", rest), ref


def assert_no_run_interpolation(text: str) -> None:
    """Fail when a run line holds ``${{ }}``, which a shell reads as an injection (``run:``)."""
    for line in text.splitlines():
        if line.lstrip().startswith(("run:", "- run:")):
            assert "${{" not in line, f"a run line interpolates an expression: {line.strip()}"


def job_text(text: str, name: str) -> str:
    """Return the lines of one job, from its heading to the next job heading, minus comments."""
    match = re.search(
        rf"^  {re.escape(name)}:\n(.*?)(?=^  [a-z][a-z0-9_-]*:\n|^[a-z]|\Z)",
        text,
        re.DOTALL | re.MULTILINE,
    )
    assert match is not None, f"the workflow has no job named {name}"
    # A key in a comment is not a setting, so comment lines do not count.
    return "".join(
        line
        for line in match.group(1).splitlines(keepends=True)
        if not line.lstrip().startswith("#")
    )


def job_condition(text: str, name: str) -> str:
    """Return the job-level `if:` condition of a job as one line, without comments."""
    match = re.search(
        r"^    if: (?:>-?\n(?P<folded>(?:      .*\n)+)|(?P<inline>.*)\n)",
        job_text(text, name),
        re.MULTILINE,
    )
    assert match is not None, f"the job {name} has no job-level if"
    body = match.group("folded") or match.group("inline")
    return " ".join(body.split())


def job_env(text: str, name: str) -> str:
    """Return the job-level `env:` block of a job, or an empty string when it has none."""
    match = re.search(r"^    env:\n((?:      .*\n)+)", job_text(text, name), re.MULTILINE)
    return "" if match is None else match.group(1)

"""The repository's own workflows sign in to Docker Hub for a job's pulls
alone. Docker Hub refuses an anonymous pull past a limit the runner's address
shares, so each job that starts a container signs in first. The sign-in
leaves the token in the runner's Docker config, where any process of the job
reads it. So the job pulls every image it starts and signs out before a step
installs a package or runs the repository's code, and skips all three while
the username or the token is unset."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
COMPOSE = "scaffold/acme_root/deployment/local/docker-compose.yml"

SIGNED_IN = "env.DOCKERHUB_SIGN_IN == 'true'"
SIGN_IN_FLAG = "vars.DOCKERHUB_USERNAME != '' && secrets.DOCKERHUB_TOKEN != '' }}"
STARTS_A_CONTAINER = ("make infra-up", "scripts/release_before.sh", "docker compose", "docker run", "docker/build-push-action@")
JOB = re.compile(r"^  ([A-Za-z0-9_-]+):\n((?:(?:    .*)?\n)+)", re.MULTILINE)


def _jobs(text: str) -> dict[str, str]:
    """Each job of a workflow, by its key: the lines indented under it."""
    return dict(JOB.findall(text.split("\njobs:\n", 1)[1]))


def _steps(job: str) -> list[str]:
    """A job's steps, each as its own lines, with the comments above it out.
    A job that calls another workflow has none."""
    _, found, steps = job.partition("    steps:\n")
    body = "\n".join(line for line in steps.splitlines() if not line.lstrip().startswith("#"))
    return re.split(r"^      - ", body, flags=re.MULTILINE)[1:] if found else []


def _docker_jobs() -> list[tuple[str, str]]:
    found = []
    for path in sorted(WORKFLOWS.glob("*.yml")):
        for name, job in _jobs(path.read_text(encoding="utf-8")).items():
            if any(mark in step for step in _steps(job) for mark in STARTS_A_CONTAINER):
                found.append((f"{path.name}:{name}", job))
    return found


def test_a_job_that_starts_a_container_is_signed_in_to_docker_hub_for_the_pull_alone() -> None:
    jobs = _docker_jobs()
    assert [name for name, _ in jobs] == ["ci.yml:scaffold"]
    for name, job in jobs:
        flag = re.findall(r"^      DOCKERHUB_SIGN_IN: \$\{\{ (.*)$", job.split("    steps:\n", 1)[0], flags=re.MULTILINE)
        # Every term of the flag is and-ed, so an unset username or token
        # leaves it false whatever stands before them.
        assert len(flag) == 1 and flag[0].endswith(SIGN_IN_FLAG) and "||" not in flag[0], name
        steps = _steps(job)
        # The three come before every other step but the checkout, so no
        # package the job installs and no code of the repository is there to
        # read the token.
        checkout, sign_in, pull, sign_out = steps[:4]
        assert checkout.startswith("uses: actions/checkout@"), name
        assert f"if: {SIGNED_IN}\n" in sign_in and "uses: docker/login-action@" in sign_in, name
        assert "username: ${{ vars.DOCKERHUB_USERNAME }}\n" in sign_in, name
        assert "password: ${{ secrets.DOCKERHUB_TOKEN }}" in sign_in, name
        assert f"if: {SIGNED_IN}\n" in pull, name
        assert f"run: docker compose -f {COMPOSE} pull --quiet" in pull, name
        assert f"if: always() && {SIGNED_IN}\n" in sign_out and sign_out.rstrip().endswith("run: docker logout"), name
        rest = "".join(steps[4:])
        assert "docker/login-action@" not in rest and "DOCKERHUB" not in rest, name
    assert (ROOT / COMPOSE).is_file()
    text = "".join(path.read_text(encoding="utf-8") for path in sorted(WORKFLOWS.glob("*.yml")))
    assert "secrets.DOCKERHUB_USERNAME" not in text
    assert text.count("secrets.DOCKERHUB_TOKEN") == 2 * len(jobs)


def test_the_pull_names_every_image_the_copys_stack_starts() -> None:
    """The copy is made after the sign-out, so the pull reads the scaffold's
    compose file: `new.py` renames no image, since none carries the
    scaffold's name."""
    images = re.findall(r"^\s+image: (\S+)$", (ROOT / COMPOSE).read_text(encoding="utf-8"), flags=re.MULTILINE)
    assert images and not [image for image in images if "acme" in image]

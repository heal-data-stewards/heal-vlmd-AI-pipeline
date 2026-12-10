"""Tests for mcp_server/Dockerfile: who the server runs as in its image, and what it may write.

Put tests here for properties of the image that a later edit to the Dockerfile could undo
quietly. They read the Dockerfile as text, so they need neither Docker nor a build; what
an image actually does when run is checked by hand (see the Dockerfile's comments).
"""

import re
from pathlib import Path

DOCKERFILE = Path(__file__).resolve().parent.parent / "mcp_server" / "Dockerfile"

# The id vlmd-app's containers that share /data run as, too; change both together.
APP_ID = "10001"


def _instructions() -> list[tuple[str, str]]:
    """(INSTRUCTION, arguments) pairs, with comments dropped and continuation lines joined."""
    lines = DOCKERFILE.read_text(encoding="utf-8").splitlines()
    joined, current = [], ""
    for line in lines:
        if not current and (not line.strip() or line.lstrip().startswith("#")):
            continue
        current += line.rstrip("\\").strip() + " "
        if not line.rstrip().endswith("\\"):
            joined.append(current.strip())
            current = ""
    return [(i.split(None, 1)[0].upper(), i.split(None, 1)[1]) for i in joined]


def _run_commands() -> str:
    return " && ".join(args for instr, args in _instructions() if instr == "RUN")


def test_the_server_runs_as_the_unprivileged_app_user():
    """The last USER is numeric, so Kubernetes' runAsNonRoot can check it without /etc/passwd."""
    users = [args for instr, args in _instructions() if instr == "USER"]
    assert users, "no USER: the server would run as root"
    assert users[-1] == f"{APP_ID}:{APP_ID}"


def test_the_app_user_is_created_with_that_id():
    run = _run_commands()
    assert re.search(rf"groupadd .*--gid {APP_ID}\b", run)
    assert re.search(rf"useradd .*--uid {APP_ID}\b", run)


def test_the_app_user_owns_only_the_data_root():
    """Everything else, the code and prompts included, stays owned by root."""
    owned = re.findall(r"chown (?:-R )?vlmd(?::vlmd)? ([^&]+)", _run_commands())
    assert [path.strip() for path in owned] == ["/data"]


def test_formats_dir_lets_the_app_user_add_files_but_not_remove_the_shipped_ones():
    """Root-owned, group-writable and sticky: the sticky bit doesn't hold against the dir's owner."""
    run = _run_commands()
    assert "chown root:vlmd /app/formats" in run
    assert "chmod 1775 /app/formats" in run

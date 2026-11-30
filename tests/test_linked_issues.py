"""Unit tests for .github/scripts/linked_issues.py: the linked-issue check and board sync.

Put tests here for the script's pure logic (parsing closing keywords out of a pull
request description, choosing a board status for an event, and the forward-only
move rule), called directly on inline strings and hand-made event dicts. Nothing
here calls the GitHub API.
"""

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "linked_issues", ROOT / ".github" / "scripts" / "linked_issues.py"
)
linked_issues = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(linked_issues)

REPO = "heal-data-stewards/heal-vlmd-AI-pipeline"
OWNER, NAME = REPO.split("/")


def refs(body):
    return linked_issues.closing_refs(body, REPO)


# --- Closing keywords in a pull request description ---
# closing_refs() should count what GitHub counts as closing an issue, and nothing else.


@pytest.mark.parametrize(
    "body",
    ["Closes #12", "closes #12", "Fixed #12", "Resolves: #12", "This fixes #12."],
)
def test_keywords_close_an_issue(body):
    assert refs(body) == [(OWNER, NAME, 12)]


def test_issue_in_another_repo():
    assert refs("Closes heal-data-stewards/vlmd-app#45") == [("heal-data-stewards", "vlmd-app", 45)]


def test_several_issues_in_order_without_repeats():
    assert refs("Closes #3, closes #1\n\nFixes #3") == [(OWNER, NAME, 3), (OWNER, NAME, 1)]


def test_a_mention_without_a_keyword_is_not_a_link():
    assert refs("Related to #12; see also #13.") == []


def test_keyword_in_html_comment_does_not_count():
    assert refs("<!-- Closes #12 -->\nCloses #13") == [(OWNER, NAME, 13)]


def test_keyword_in_inline_code_does_not_count():
    assert refs("its `Closes #85` is what counts. Closes #88") == [(OWNER, NAME, 88)]


def test_keyword_in_fenced_code_does_not_count():
    body = "Closes #88\n\n```\nCloses #85\n```\n\n~~~md\nfixes #84\n~~~\n"
    assert refs(body) == [(OWNER, NAME, 88)]


def test_the_pull_request_template_alone_closes_nothing():
    template = (ROOT / ".github" / "pull_request_template.md").read_text(encoding="utf-8")
    assert refs(template) == []


# --- Choosing a board status for an event ---
# target_status() on hand-made event payloads.


def pr_event(action, *, draft=False, merged=False, base="main", author="alice"):
    return {
        "action": action,
        "pull_request": {
            "draft": draft,
            "merged": merged,
            "base": {"ref": base},
            "user": {"login": author},
        },
        "repository": {"default_branch": "main"},
    }


def test_opened_draft_is_in_progress():
    assert linked_issues.target_status("pull_request_target", pr_event("opened", draft=True)) == (
        "In progress",
        False,
    )


def test_ready_for_review_needs_review():
    event = pr_event("ready_for_review")
    assert linked_issues.target_status("pull_request_target", event) == ("Needs review", False)


def test_converted_to_draft_may_move_back():
    event = pr_event("converted_to_draft", draft=True)
    assert linked_issues.target_status("pull_request_target", event) == ("In progress", True)


def test_merged_into_main_is_done():
    event = pr_event("closed", merged=True)
    assert linked_issues.target_status("pull_request_target", event) == ("Done", False)


def test_merged_into_another_branch_is_not_done():
    event = pr_event("closed", merged=True, base="feat/stack")
    assert linked_issues.target_status("pull_request_target", event) is None


def test_closed_without_merging_leaves_the_board_alone():
    assert linked_issues.target_status("pull_request_target", pr_event("closed")) is None


def test_review_by_someone_else_is_in_review():
    event = pr_event("submitted") | {"review": {"user": {"login": "bob"}}}
    assert linked_issues.target_status("pull_request_review", event) == ("In review", False)


def test_author_replying_to_a_review_is_not_a_review():
    event = pr_event("submitted") | {"review": {"user": {"login": "alice"}}}
    assert linked_issues.target_status("pull_request_review", event) is None


# --- Only moving forward ---
# should_move() never moves an issue back unless the event allows it.


@pytest.mark.parametrize(
    ("current", "target", "may_move_back", "expected"),
    [
        (None, "In progress", False, True),
        ("Backlog", "Needs review", False, True),
        ("In review", "Needs review", False, False),
        ("Done", "In review", False, False),
        ("Needs review", "Needs review", False, False),
        ("Needs review", "In progress", True, True),
    ],
)
def test_should_move(current, target, may_move_back, expected):
    assert linked_issues.should_move(current, target, may_move_back) is expected

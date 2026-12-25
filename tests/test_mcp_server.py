"""Tests for mcp_server/server.py: the MCP tools' own behaviour, not the stages they wrap.

Put tests here for what the server adds around the stage functions: which paths a tool
accepts, how it reports a refusal, and how it starts. Tools are plain functions
(`@mcp.tool()` returns them unchanged), so call them directly; no MCP client or running
server is needed. A test of what a stage computes belongs in that stage's test file.
"""

import json
import shutil
from pathlib import Path

import pytest

from mcp_server import server

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def data_root(tmp_path, monkeypatch):
    """A fresh data root, with a sibling directory outside it holding a file to protect.

    The working directory moves into the data root too: if confinement ever breaks, a
    tool resolves relative paths against the working directory, and its writes then land
    in tmp_path rather than in the repo.
    """
    root = tmp_path / "data"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.csv").write_text("name,description\npassword,hunter2\n", encoding="utf-8")
    (root / "link").symlink_to(outside, target_is_directory=True)
    monkeypatch.setattr(server, "DATA_ROOT", root.resolve())
    monkeypatch.chdir(root)
    return root


# --- Paths outside the data root are refused ---
# One row per path argument of every tool. The other arguments get valid paths inside the
# data root, so the refusal can only come from the argument under test.

TOOL_PATH_ARGS = [
    ("get_file_info", {"file_path": "in.csv"}, "file_path"),
    ("detect_format", {"file_path": "in.csv", "llm_fallback": False}, "file_path"),
    ("list_excel_sheets", {"xlsx_path": "in.xlsx"}, "xlsx_path"),
    ("extract_excel_sheet", {"xlsx_path": "in.xlsx", "output_csv": "out.csv"}, "xlsx_path"),
    ("extract_excel_sheet", {"xlsx_path": "in.xlsx", "output_csv": "out.csv"}, "output_csv"),
    ("extract_pdf_table", {"pdf_path": "in.pdf", "output_csv": "out.csv"}, "pdf_path"),
    ("extract_pdf_table", {"pdf_path": "in.pdf", "output_csv": "out.csv"}, "output_csv"),
    ("extract_define_xml", {"xml_path": "in.xml", "output_csv": "out.csv"}, "xml_path"),
    ("extract_define_xml", {"xml_path": "in.xml", "output_csv": "out.csv"}, "output_csv"),
    *[
        (
            "convert_to_vlmd",
            {
                "input_path": "in.csv",
                "format_yaml": "formats/generic-csv.yaml",
                "output_fields": "fields.json",
                "output_lint": "lint.json",
            },
            arg,
        )
        for arg in ("input_path", "output_fields", "output_lint")
    ],
    *[
        ("clean_rows", {"input_path": "in.csv", "output_path": "out.csv"}, arg)
        for arg in ("input_path", "output_path")
    ],
    *[
        ("list_flagged_fields", {"lint_path": "lint.json", "fixes_path": "fixes.json"}, arg)
        for arg in ("lint_path", "fixes_path")
    ],
    *[
        (
            "apply_corrections",
            {
                "converted_path": "fields.json",
                "output_path": "reviewed.json",
                "corrections": [],
                "fixes_path": "fixes.json",
            },
            arg,
        )
        for arg in ("converted_path", "output_path", "fixes_path")
    ],
    *[
        ("validate_vlmd", {"fields_path": "fields.json", "report_path": "report.json"}, arg)
        for arg in ("fields_path", "report_path")
    ],
    *[
        (
            "fixup_flagged_fields",
            {"lint_path": "lint.json", "output_path": "fixes.json", "checkpoint_path": "ck.json"},
            arg,
        )
        for arg in ("lint_path", "output_path", "checkpoint_path")
    ],
    *[
        (
            "merge_vlmd",
            {
                "converted_path": "fields.json",
                "output_dir": "out",
                "hdp_id": "HDP00001",
                "appl_id": "123",
                "title": "T",
                "format_name": "generic-csv",
                "fixes_path": "fixes.json",
            },
            arg,
        )
        for arg in ("converted_path", "output_dir", "fixes_path")
    ],
]


def _escapes(tmp_path):
    """Three ways to name tmp_path/outside/secret.csv from a data root at tmp_path/data."""
    return {
        "absolute": str(tmp_path / "outside" / "secret.csv"),
        "dotdot": "../outside/secret.csv",
        "symlink": "link/secret.csv",
    }


@pytest.mark.parametrize("escape", ["absolute", "dotdot", "symlink"])
@pytest.mark.parametrize(
    "tool, kwargs, arg", TOOL_PATH_ARGS, ids=[f"{t}-{a}" for t, _, a in TOOL_PATH_ARGS]
)
def test_tool_refuses_a_path_outside_the_data_root(data_root, tmp_path, tool, kwargs, arg, escape):
    bad = _escapes(tmp_path)[escape]
    result = getattr(server, tool)(**{**kwargs, arg: bad})
    assert result["success"] is False
    assert f"{arg}=" in result["error"]
    # Nothing read through to the stage function, and nothing written beside the secret.
    assert sorted(p.name for p in (tmp_path / "outside").iterdir()) == ["secret.csv"]


@pytest.mark.parametrize("bad", ["a\x00b", "~nosuchuser-vlmd/x"], ids=["nul", "unknown-user"])
@pytest.mark.parametrize(
    "tool, kwargs, arg", TOOL_PATH_ARGS, ids=[f"{t}-{a}" for t, _, a in TOOL_PATH_ARGS]
)
def test_tool_refuses_a_path_that_cant_be_resolved(data_root, tool, kwargs, arg, bad):
    """Resolving these raises (ValueError, RuntimeError); the tool must still return success=False."""
    result = getattr(server, tool)(**{**kwargs, arg: bad})
    assert result["success"] is False
    assert f"{arg}=" in result["error"]


FILE_PATH_ARGS = [row for row in TOOL_PATH_ARGS if row[2] != "output_dir"]


@pytest.mark.parametrize("name", ["", ".", "absolute"])
@pytest.mark.parametrize(
    "tool, kwargs, arg", FILE_PATH_ARGS, ids=[f"{t}-{a}" for t, _, a in FILE_PATH_ARGS]
)
def test_file_argument_refuses_the_data_root_itself(data_root, tmp_path, tool, kwargs, arg, name):
    """Stages write siblings of the files they're given, and a sibling of the root is outside it."""
    if (arg, name) == ("fixes_path", ""):
        pytest.skip("an empty fixes_path means no fixes file, so it names no path")
    path = str(data_root) if name == "absolute" else name
    result = getattr(server, tool)(**{**kwargs, arg: path})
    assert result["success"] is False
    assert f"{arg}=" in result["error"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["data", "outside"]


def test_fixup_cannot_write_its_filtered_lint_beside_the_data_root(data_root, tmp_path):
    (data_root / "lint.json").write_text("[]", encoding="utf-8")
    result = server.fixup_flagged_fields(
        lint_path="lint.json", output_path=".", checkpoint_path="ck.json", excluded_columns=["x"]
    )
    assert result["success"] is False
    assert not list(tmp_path.glob("*.lint_filtered.json"))


@pytest.mark.parametrize("name", ["", ".", "absolute"])
def test_merge_output_dir_may_be_the_data_root(data_root, name):
    path = str(data_root) if name == "absolute" else name
    assert server._data_dir(path, "output_dir") == str(data_root)


# Every other argument of every tool, with why it isn't in TOOL_PATH_ARGS.
NOT_DATA_PATH_ARGS = {
    ("convert_to_vlmd", "format_yaml"): "confined to formats/; tested below",
    ("convert_to_vlmd", "column_overrides"): "column names",
    ("apply_corrections", "corrections"): "field names and values",
    ("fixup_flagged_fields", "format_yaml"): "confined to formats/; tested below",
    ("merge_vlmd", "appl_id"): "part of the output file name; tested below",
    ("merge_vlmd", "study_label"): "part of the output file name; tested below",
    ("merge_vlmd", "file_stem"): "part of the output file name; tested below",
    ("save_format_mapping", "applid"): "the formats/ file name; tested below",
    ("detect_format", "llm_fallback"): "a flag",
    ("extract_excel_sheet", "sheet_name"): "a sheet inside the workbook",
    ("fixup_flagged_fields", "excluded_columns"): "column names",
    ("fixup_flagged_fields", "column_overrides"): "column names",
    ("list_flagged_fields", "offset"): "a number",
    ("list_flagged_fields", "limit"): "a number",
    ("validate_vlmd", "title"): "text",
    ("merge_vlmd", "title"): "text",
    ("merge_vlmd", "hdp_id"): "recorded in metadata.yaml",
    ("merge_vlmd", "format_name"): "recorded in metadata.yaml",
    ("merge_vlmd", "input_filename"): "recorded in metadata.yaml, never opened",
    ("save_format_mapping", "mapping"): "the mapping itself",
    ("save_format_mapping", "hdp_id"): "recorded in the saved YAML",
    ("save_format_mapping", "source_file"): "recorded in the saved YAML, never opened",
    ("save_format_mapping", "columns"): "column names",
}


def test_every_tool_argument_is_classified():
    """Each argument of each registered tool is in TOOL_PATH_ARGS or NOT_DATA_PATH_ARGS.

    So a new tool or argument fails here, whatever it is called, until someone decides
    whether it names a file. One that does gets a TOOL_PATH_ARGS row, and with it every
    refusal test above.
    """
    import asyncio

    registered = {
        (tool.name, param)
        for tool in asyncio.run(server.mcp.list_tools())
        for param in tool.input_schema["properties"]
    }
    path_args = {(tool, arg) for tool, _, arg in TOOL_PATH_ARGS}
    assert not path_args & NOT_DATA_PATH_ARGS.keys(), "listed in both tables"
    classified = path_args | NOT_DATA_PATH_ARGS.keys()
    assert not registered - classified, "unclassified: add to TOOL_PATH_ARGS or NOT_DATA_PATH_ARGS"
    assert not classified - registered, "no such tool argument any more"


def test_detect_format_cannot_read_the_repos_env_file(data_root):
    result = server.detect_format(str(REPO_ROOT / ".env"), llm_fallback=False)
    assert result["success"] is False
    assert "is not inside" in result["error"]


# --- format_yaml is confined to formats/ ---


@pytest.mark.parametrize(
    "format_yaml",
    ["fmt.yaml", "formats/../.env", "/etc/passwd"],
    ids=["in-data-root", "dotdot-out-of-formats", "absolute"],
)
def test_format_yaml_outside_formats_is_refused(data_root, format_yaml):
    result = server.convert_to_vlmd(
        input_path="in.csv",
        format_yaml=format_yaml,
        output_fields="fields.json",
        output_lint="lint.json",
    )
    assert result["success"] is False
    assert "format_yaml=" in result["error"]
    assert not (data_root / "fields.json").exists()


def test_fixup_refuses_a_format_yaml_outside_formats(data_root):
    result = server.fixup_flagged_fields(
        lint_path="lint.json",
        output_path="fixes.json",
        checkpoint_path="ck.json",
        format_yaml=str(data_root / "fmt.yaml"),
    )
    assert result["success"] is False
    assert "format_yaml=" in result["error"]


# --- fixup with a lint_path that does not exist ---


@pytest.fixture
def fixup_calls(monkeypatch):
    """Stands in for vlmd_fixup.fixup, so no model is called; records the lint file given."""
    import vlmd_fixup

    calls = []

    def fixup(lint_path, output_path, *args, **kwargs):
        calls.append(lint_path)
        Path(output_path).write_text("[]", encoding="utf-8")
        return 0

    monkeypatch.setattr(vlmd_fixup, "fixup", fixup)
    return calls


def _fixup(lint_path):
    return server.fixup_flagged_fields(
        lint_path=lint_path, output_path="fixes.json", checkpoint_path="ck.json"
    )


def test_fixup_names_a_missing_lint_path(data_root, fixup_calls):
    result = _fixup("job/nothing.json")
    assert result["success"] is False
    assert "job/nothing.json" in result["error"]
    assert fixup_calls == []


def test_fixup_accepts_an_underscore_typed_for_a_slash(data_root, fixup_calls):
    (data_root / "job").mkdir()
    (data_root / "job" / "lint.json").write_text("[]", encoding="utf-8")
    assert _fixup("job_lint.json")["success"] is True
    assert fixup_calls == [str(data_root.resolve() / "job" / "lint.json")]


def test_fixup_passes_the_conversions_column_overrides_on(data_root, monkeypatch):
    import vlmd_fixup

    seen = {}

    def fixup(lint_path, output_path, *args, column_overrides=None, **kwargs):
        seen["column_overrides"] = column_overrides
        Path(output_path).write_text("[]", encoding="utf-8")
        return 0

    monkeypatch.setattr(vlmd_fixup, "fixup", fixup)
    (data_root / "lint.json").write_text("[]", encoding="utf-8")
    result = server.fixup_flagged_fields(
        "lint.json", "fixes.json", "ck.json", column_overrides={"name": "Item"}
    )
    assert result["success"] is True
    assert seen == {"column_overrides": {"name": "Item"}}


def test_fixup_does_not_guess_between_two_near_misses(data_root, fixup_calls):
    for path in ("a/b_c.json", "a_b/c.json"):
        (data_root / path).parent.mkdir()
        (data_root / path).write_text("[]", encoding="utf-8")
    assert _fixup("a_b_c.json")["success"] is False
    assert fixup_calls == []


def test_fixup_near_miss_does_not_follow_a_link_out_of_the_data_root(
    data_root, tmp_path, fixup_calls
):
    (tmp_path / "outside" / "lint.json").write_text("[]", encoding="utf-8")
    (data_root / "job").mkdir()
    (data_root / "job" / "lint.json").symlink_to(tmp_path / "outside" / "lint.json")
    assert _fixup("job_lint.json")["success"] is False
    assert fixup_calls == []


# --- merge_vlmd's output file name stays inside output_dir ---


@pytest.mark.parametrize(
    "names",
    [
        {"file_stem": "../escaped"},
        {"study_label": "../../escaped"},
        {"appl_id": "../escaped"},
        {"file_stem": "escaped\x00"},
    ],
    ids=["file_stem", "study_label", "appl_id", "nul"],
)
def test_merge_refuses_an_output_name_that_leaves_output_dir(data_root, names):
    kwargs = {
        "converted_path": "fields.json",
        "output_dir": "out",
        "hdp_id": "HDP00001",
        "appl_id": "123",
        "title": "T",
        "format_name": "generic-csv",
        **names,
    }
    result = server.merge_vlmd(**kwargs)
    assert result["success"] is False
    assert "plain file name" in result["error"]
    assert not any(data_root.parent.rglob("*escaped*"))


# --- save_format_mapping only writes a plain file name in formats/ ---


@pytest.fixture
def formats_dir(tmp_path, monkeypatch):
    """vlmd_interview's formats/, moved to tmp_path with copies of one built-in and one study format."""
    import vlmd_interview

    d = tmp_path / "formats"
    d.mkdir()
    for name in ("generic-csv.yaml", "10154341.yaml"):
        shutil.copy(REPO_ROOT / "formats" / name, d)
    monkeypatch.setattr(vlmd_interview, "FORMATS_DIR", d)
    return d


def test_save_format_mapping_refuses_an_applid_that_leaves_formats(data_root, formats_dir):
    result = server.save_format_mapping(applid="../escaped", mapping={"name_column": "name"})
    assert result["success"] is False
    assert "can't be used as a file name" in result["error"]
    assert not (formats_dir.parent / "escaped.yaml").exists()


@pytest.mark.parametrize("applid", ["generic-csv", "10154341"], ids=["built-in", "study"])
def test_save_format_mapping_never_replaces_an_existing_format(data_root, formats_dir, applid):
    before = sorted((p.name, p.read_bytes()) for p in formats_dir.iterdir())
    result = server.save_format_mapping(applid=applid, mapping={"name_column": "x"})
    assert result["success"] is False
    assert sorted((p.name, p.read_bytes()) for p in formats_dir.iterdir()) == before


def test_save_format_mapping_saves_a_new_applid(data_root, formats_dir):
    result = server.save_format_mapping(applid="99999999", mapping={"name_column": "name"})
    assert result["success"] is True
    assert result["format_yaml"] == str(formats_dir / "99999999.yaml")


# --- Paths inside the data root still work ---


def test_a_conversion_inside_the_data_root_runs_end_to_end(data_root):
    shutil.copy(REPO_ROOT / "demo" / "demo_dd.csv", data_root / "demo_dd.csv")

    detected = server.detect_format("demo_dd.csv", llm_fallback=False)
    assert detected["success"] is True
    assert detected["format_yaml_path"], detected

    converted = server.convert_to_vlmd(
        input_path="demo_dd.csv",
        format_yaml=detected["format_yaml_path"],
        output_fields="fields.json",
        output_lint="lint.json",
    )
    assert converted["success"] is True, converted
    # Relative output paths land under the data root, and come back resolved.
    assert converted["output_fields"] == str((data_root / "fields.json").resolve())

    validated = server.validate_vlmd(fields_path="fields.json", report_path="val.json")
    assert validated["success"] is True, validated
    assert (data_root / "val.json").exists()


def test_a_relative_format_yaml_resolves_against_the_repo(data_root):
    """extract_pdf_table hands back "formats/generic-csv.yaml"; that must be accepted."""
    assert server._format_path("formats/generic-csv.yaml", "format_yaml") == str(
        (REPO_ROOT / "formats" / "generic-csv.yaml").resolve()
    )


# --- The review tools' replies ---
# What the wrappers add to vlmd_clean and vlmd_review: the shape a client reads, the files
# written beside the output, and errors as success=False.


def test_review_flow_from_cleanup_to_merge(data_root):
    (data_root / "in.csv").write_text("Item,Wording\nage,<b>Age</b> in years\n", encoding="utf-8")
    cleaned = server.clean_rows("in.csv", "clean.csv")
    assert cleaned["success"] is True
    assert cleaned["counts"] == {"html": 1, "encoding": 0, "enum": 0}
    assert cleaned["truncated"] is False
    assert Path(cleaned["changes_path"]) == data_root / "clean.changes.json"
    assert json.loads(Path(cleaned["changes_path"]).read_text("utf-8")) == cleaned["changes"]

    converted = server.convert_to_vlmd(
        "clean.csv",
        "formats/generic-csv.yaml",
        "fields.json",
        "lint.json",
        column_overrides={"name": "Item", "description": "Wording"},
    )
    assert converted["success"] is True
    flagged = server.list_flagged_fields("lint.json")
    assert [(f["name"], f["issues"], f["proposed"]) for f in flagged["fields"]] == [
        ("age", ["missing_type"], {})
    ]

    applied = server.apply_corrections(
        "fields.json",
        "reviewed.json",
        [
            {"name": "age", "action": "edit", "values": {"type": "integer"}},
            {"name": "ghost", "action": "accept"},
        ],
    )
    assert applied["success"] is True
    assert applied["valid"] is True
    assert applied["error_count"] == 0
    assert [a["key"] for a in applied["applied"]] == ["type"]
    assert [r["name"] for r in applied["rejected"]] == ["ghost"]
    assert Path(applied["log_path"]) == data_root / "reviewed.log.json"

    merged = server.merge_vlmd(
        "fields.json", "out", "HDP00001", "123", "T", "generic-csv", fixes_path="reviewed.json"
    )
    assert merged["valid"] is True
    fields = json.loads(Path(merged["json_path"]).read_text("utf-8"))["fields"]
    assert fields[0]["type"] == "integer"
    assert fields[0]["description"] == "Age in years"


def test_clean_rows_shows_a_clipped_sample_and_writes_everything(data_root):
    long = "<p>" + "word " * 200 + "</p>"
    rows = "".join(f"v{i},{long}\n" for i in range(server.CHANGES_SHOWN + 1))
    (data_root / "in.csv").write_text("name,description\n" + rows, encoding="utf-8")
    result = server.clean_rows("in.csv", "clean.csv")
    assert result["truncated"] is True
    assert len(result["changes"]) == server.CHANGES_SHOWN
    assert len(result["changes"][0]["before"]) == server.CHARS_SHOWN + 3
    everything = json.loads(Path(result["changes_path"]).read_text("utf-8"))
    assert len(everything) == server.CHANGES_SHOWN + 1
    assert everything[0]["before"] == long


def _many_flagged(data_root, total):
    lint = [
        {"name": f"v{i}", "issues": ["missing_type"], "vlmd_field_draft": {"name": f"v{i}"}}
        for i in range(total)
    ]
    (data_root / "lint.json").write_text(json.dumps(lint), encoding="utf-8")


def test_list_flagged_fields_returns_every_field_unless_given_a_limit(data_root):
    # vlmd-app builds its review screen from one call with no limit. More fields than the
    # 50 that skill.md tells an agent to ask for, so a default page of that size would fail.
    total = 120
    _many_flagged(data_root, total)
    result = server.list_flagged_fields("lint.json")
    assert (len(result["fields"]), result["total"], result["next_offset"]) == (total, total, None)


def test_list_flagged_fields_pages_with_a_limit(data_root):
    _many_flagged(data_root, 5)
    first = server.list_flagged_fields("lint.json", limit=3)
    assert [f["name"] for f in first["fields"]] == ["v0", "v1", "v2"]
    assert (first["total"], first["next_offset"]) == (5, 3)
    assert first["issue_counts"] == {"missing_type": 5}
    second = server.list_flagged_fields("lint.json", offset=first["next_offset"], limit=3)
    assert [f["name"] for f in second["fields"]] == ["v3", "v4"]
    assert second["next_offset"] is None


@pytest.mark.parametrize("kwargs", [{"offset": -1}, {"limit": 0}, {"limit": -5}])
def test_list_flagged_fields_refuses_a_bad_offset_or_limit(data_root, kwargs):
    _many_flagged(data_root, 3)
    assert server.list_flagged_fields("lint.json", **kwargs)["success"] is False


@pytest.mark.parametrize(
    "tool, kwargs",
    [
        ("clean_rows", {"input_path": "missing.csv", "output_path": "out.csv"}),
        ("list_flagged_fields", {"lint_path": "missing.json"}),
        (
            "apply_corrections",
            {"converted_path": "missing.json", "output_path": "o.json", "corrections": []},
        ),
    ],
)
def test_a_review_tool_reports_a_missing_input_as_a_failure(data_root, tool, kwargs):
    result = getattr(server, tool)(**kwargs)
    assert result["success"] is False
    assert result["error"]


def test_convert_reports_a_bad_column_override(data_root):
    (data_root / "in.csv").write_text("name\nage\n", encoding="utf-8")
    result = server.convert_to_vlmd(
        "in.csv",
        "formats/generic-csv.yaml",
        "fields.json",
        "lint.json",
        column_overrides={"description": "nope"},
    )
    assert result["success"] is False
    assert "isn't a column" in result["error"]


# --- Starting the server ---
# main() with mcp.run replaced, so nothing listens.


@pytest.fixture
def run_calls(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(server.mcp, "run", lambda **kwargs: calls.append(kwargs))
    monkeypatch.setattr(server, "DATA_ROOT", tmp_path / "new-root")
    for var in ("MCP_SERVER_HOST", "MCP_SERVER_PORT"):
        monkeypatch.delenv(var, raising=False)
    return calls


def test_main_listens_on_loopback_by_default(run_calls):
    server.main()
    assert run_calls[0]["host"] == "127.0.0.1"
    assert run_calls[0]["port"] == 8090


def test_main_listens_where_mcp_server_host_says(run_calls, monkeypatch):
    monkeypatch.setenv("MCP_SERVER_HOST", "0.0.0.0")
    server.main()
    assert run_calls[0]["host"] == "0.0.0.0"


def test_main_creates_the_data_root(run_calls):
    server.main()
    assert server.DATA_ROOT.is_dir()


@pytest.mark.parametrize(
    "root", [REPO_ROOT, REPO_ROOT.parent, Path("/")], ids=["repo", "parent", "filesystem-root"]
)
def test_main_refuses_a_data_root_that_contains_the_repo(run_calls, monkeypatch, root):
    monkeypatch.setattr(server, "DATA_ROOT", root)
    with pytest.raises(SystemExit, match="MCP_DATA_ROOT"):
        server.main()
    assert run_calls == []


@pytest.mark.parametrize("sub", ["formats", "prompts", "mcp_server", "tests", "new-dir"])
def test_main_refuses_a_data_root_in_the_repos_code(run_calls, monkeypatch, sub):
    monkeypatch.setattr(server, "DATA_ROOT", REPO_ROOT / sub)
    with pytest.raises(SystemExit, match="not under its work/"):
        server.main()
    assert run_calls == []


@pytest.mark.parametrize("sub", ["work", "work/mcp", "work/other"])
def test_main_accepts_a_data_root_under_the_repos_work_dir(run_calls, monkeypatch, sub):
    """The default, work/mcp, is inside the repo, in its gitignored scratch space."""
    monkeypatch.setattr(server, "DATA_ROOT", REPO_ROOT / sub)
    monkeypatch.setattr(server.Path, "mkdir", lambda *a, **k: None)
    server.main()
    assert len(run_calls) == 1


def test_main_leaves_host_checks_to_the_sdk_without_mcp_allowed_hosts(run_calls, monkeypatch):
    monkeypatch.delenv("MCP_ALLOWED_HOSTS", raising=False)
    server.main()
    assert run_calls[0]["transport_security"] is None


def test_main_warns_when_listening_beyond_loopback_without_host_checks(
    run_calls, monkeypatch, capsys
):
    monkeypatch.delenv("MCP_ALLOWED_HOSTS", raising=False)
    monkeypatch.setenv("MCP_SERVER_HOST", "0.0.0.0")
    server.main()
    assert "MCP_ALLOWED_HOSTS" in capsys.readouterr().err


def test_main_checks_host_headers_from_mcp_allowed_hosts(run_calls, monkeypatch):
    monkeypatch.setenv("MCP_SERVER_HOST", "0.0.0.0")
    monkeypatch.setenv("MCP_ALLOWED_HOSTS", " mcp-server:*, localhost:* ,")
    server.main()
    settings = run_calls[0]["transport_security"]
    assert settings.enable_dns_rebinding_protection is True
    assert settings.allowed_hosts == ["mcp-server:*", "localhost:*"]
    assert settings.allowed_origins == [
        "http://mcp-server:*",
        "https://mcp-server:*",
        "http://localhost:*",
        "https://localhost:*",
    ]


@pytest.mark.parametrize(
    "origin, allowed",
    [
        (None, True),
        ("http://localhost:6274", True),
        ("https://mcp-server:8443", True),
        ("http://evil.example", False),
        ("http://localhost.evil.example:80", False),
    ],
)
def test_mcp_allowed_hosts_lets_pages_on_those_hosts_through(monkeypatch, origin, allowed):
    """MCP Inspector on localhost still works; a page on another site still doesn't."""
    from mcp.server.transport_security import TransportSecurityMiddleware

    monkeypatch.setenv("MCP_ALLOWED_HOSTS", "mcp-server:*,localhost:*")
    middleware = TransportSecurityMiddleware(server._transport_security("0.0.0.0"))
    assert middleware._validate_origin(origin) is allowed


# --- extract_define_xml ---


def test_extract_define_xml_reports_what_it_read_and_what_it_did_not(data_root):
    (data_root / "define.xml").write_text(
        '<?xml version="1.0"?><ODM xmlns="http://www.cdisc.org/ns/odm/v1.3" '
        'xmlns:def="http://www.cdisc.org/ns/def/v2.1"><Study OID="S"><MetaDataVersion OID="M">'
        '<ItemGroupDef OID="IG.DM" Name="DM"><ItemRef ItemOID="IT.A"/></ItemGroupDef>'
        '<def:ValueListDef OID="VL"><ItemRef ItemOID="IT.A"/></def:ValueListDef>'
        '<ItemDef OID="IT.A" Name="A" DataType="text"/>'
        "</MetaDataVersion></Study></ODM>",
        encoding="utf-8",
    )
    result = server.extract_define_xml("define.xml", "out.csv")
    assert result["success"] is True
    assert result["format_yaml"] == "formats/generic-csv.yaml"
    assert result["columns"] == ["name", "description", "section", "type", "choices"]
    assert (result["datasets"], result["variables"], result["value_level_items_not_read"]) == (
        1,
        1,
        1,
    )
    assert (data_root / "out.csv").exists()


def test_extract_define_xml_says_why_a_file_is_not_define_xml(data_root):
    (data_root / "other.xml").write_text("<note>hello</note>", encoding="utf-8")
    result = server.extract_define_xml("other.xml", "out.csv")
    assert result["success"] is False
    assert "isn't CDISC ODM" in result["error"]
    assert not (data_root / "out.csv").exists()

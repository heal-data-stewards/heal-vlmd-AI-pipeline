"""Tests for mcp_server/server.py: the MCP tools' own behaviour, not the stages they wrap.

Put tests here for what the server adds around the stage functions: which paths a tool
accepts, how it reports a refusal, and how it starts. Tools are plain functions
(`@mcp.tool()` returns them unchanged), so call them directly; no MCP client or running
server is needed. The exception is anything a tool does through its `ctx` (such as
progress notifications), which only exists in a real request: test that through an
in-process `mcp.Client`, as the progress group does. A test of what a stage computes
belongs in that stage's test file.
"""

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
    if (tool, arg, name) == ("merge_vlmd", "fixes_path", ""):
        pytest.skip("an empty fixes_path means no fixes file, so it names no path")
    path = str(data_root) if name == "absolute" else name
    result = getattr(server, tool)(**{**kwargs, arg: path})
    assert result["success"] is False
    assert f"{arg}=" in result["error"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["data", "outside"]


@pytest.mark.parametrize("name", ["", ".", "absolute"])
def test_merge_output_dir_may_be_the_data_root(data_root, name):
    path = str(data_root) if name == "absolute" else name
    assert server._data_dir(path, "output_dir") == str(data_root)


# Every other argument of every tool, with why it isn't in TOOL_PATH_ARGS.
NOT_DATA_PATH_ARGS = {
    ("convert_to_vlmd", "format_yaml"): "confined to formats/; tested below",
    ("fixup_flagged_fields", "format_yaml"): "confined to formats/; tested below",
    ("merge_vlmd", "appl_id"): "part of the output file name; tested below",
    ("merge_vlmd", "study_label"): "part of the output file name; tested below",
    ("merge_vlmd", "file_stem"): "part of the output file name; tested below",
    ("save_format_mapping", "applid"): "the formats/ file name; tested below",
    ("detect_format", "llm_fallback"): "a flag",
    ("extract_excel_sheet", "sheet_name"): "a sheet inside the workbook",
    ("fixup_flagged_fields", "excluded_columns"): "column names",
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


# --- fixup_flagged_fields reports progress ---
# Through an in-process MCP client, so the tool gets a real request context and its
# callback really crosses from the worker thread the SDK runs a sync tool in to the event
# loop. Calling the tool directly passes ctx=None and skips all of that. The LLM step is
# faked; what's under test is the path from fixup()'s on_progress to the client.


@pytest.mark.anyio
@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_fixup_progress_reaches_the_client(data_root, monkeypatch, mode):
    import json

    from mcp import Client

    import vlmd_fixup

    def fake_process_chunk(system, base_prompt, chunk, model_key):
        return [{"field": {"name": i["name"]}, "justification": "", "sources": []} for i in chunk]

    monkeypatch.setattr(vlmd_fixup, "process_chunk", fake_process_chunk)
    monkeypatch.setattr(vlmd_fixup, "MAX_ROWS_PER_CHUNK", 10)
    records = [
        {"name": f"f{i}", "issues": ["missing_type"], "source_row": {}, "vlmd_field_draft": {}}
        for i in range(25)
    ]
    (data_root / "lint.json").write_text(json.dumps(records), encoding="utf-8")
    progress = []

    async def on_progress(done, total, message):
        progress.append((done, total, message))

    # "legacy" goes through the initialize handshake and JSON-RPC framing; "auto"
    # dispatches to an in-process server directly. A tool has to work under both.
    async with Client(server.mcp, mode=mode) as client:
        result = await client.call_tool(
            "fixup_flagged_fields",
            {"lint_path": "lint.json", "output_path": "fixes.json", "checkpoint_path": "ck.json"},
            progress_callback=on_progress,
        )

    assert not result.is_error, result
    # The tool returns a plain dict, which reaches the client as JSON text.
    payload = json.loads(result.content[0].text)
    assert payload["success"] is True
    assert payload["fixed_count"] == 25
    assert [(d, t) for d, t, _ in progress] == [(10, 25), (20, 25), (25, 25)]
    assert progress[0][2] == "10 of 25 fields fixed"


# --- fixup_flagged_fields leaves excluded columns out ---
# The tool called directly, with the LLM step faked. An excluded column must not reach the
# model through the draft's custom either, and must still be in the fix written out (#170).


def test_fixup_excluded_column_does_not_reach_the_llm(data_root, monkeypatch):
    import json

    import vlmd_fixup

    sent = []

    def fake_process_chunk(system, base_prompt, chunk, model_key):
        sent.extend(chunk)
        return [{"field": dict(i["vlmd_field_draft"]), "sources": []} for i in chunk]

    monkeypatch.setattr(vlmd_fixup, "process_chunk", fake_process_chunk)
    custom = {"participant_email": "someone@example.org", "units": "years"}
    record = {
        "name": "age",
        "issues": ["missing_type"],
        "source_row": {"variable": "age", **custom},
        "vlmd_field_draft": {"name": "age", "custom": custom},
    }
    (data_root / "lint.json").write_text(json.dumps([record]), encoding="utf-8")

    result = server.fixup_flagged_fields(
        lint_path="lint.json",
        output_path="fixes.json",
        checkpoint_path="ck.json",
        excluded_columns=["participant_email"],
    )

    assert result["success"] is True, result
    assert "someone@example.org" not in json.dumps(sent)
    (fix,) = json.loads((data_root / "fixes.json").read_text(encoding="utf-8"))
    assert fix["custom"] == custom
    assert json.loads((data_root / "lint.json").read_text(encoding="utf-8")) == [record]
    assert result["excluded_but_sent"] == []


def test_fixup_names_an_excluded_column_the_format_maps_to_a_property(data_root, monkeypatch):
    """heal-csv.yaml's columns are VLMD properties, so an excluded `section` is still sent."""
    import json

    import vlmd_fixup

    monkeypatch.setattr(
        vlmd_fixup,
        "process_chunk",
        lambda system, base_prompt, chunk, model_key: [
            {"field": dict(i["vlmd_field_draft"]), "sources": []} for i in chunk
        ],
    )
    record = {
        "name": "age",
        "issues": ["missing_type"],
        "source_row": {"name": "age", "section": "Site 4, Dr Smith"},
        "vlmd_field_draft": {"name": "age", "section": "Site 4, Dr Smith"},
    }
    (data_root / "lint.json").write_text(json.dumps([record]), encoding="utf-8")

    result = server.fixup_flagged_fields(
        lint_path="lint.json",
        output_path="fixes.json",
        checkpoint_path="ck.json",
        format_yaml="formats/heal-csv.yaml",
        excluded_columns=["section"],
    )

    assert result["success"] is True, result
    assert result["excluded_but_sent"] == ["section"]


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

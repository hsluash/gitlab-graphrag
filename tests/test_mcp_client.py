from types import SimpleNamespace

import pytest

from gitlab_graphrag.config import Settings
from gitlab_graphrag.mcp_client import result_text, server_env, summarize_tool


def test_summarize_tool_extracts_required_and_properties():
    tool = SimpleNamespace(
        name="get_file_contents",
        description="Get a file.\nLonger text that is dropped.",
        inputSchema={
            "properties": {"project_id": {}, "file_path": {}, "ref": {}},
            "required": ["project_id", "file_path"],
        },
    )
    info = summarize_tool(tool)
    assert info.name == "get_file_contents"
    assert info.description == "Get a file."
    assert info.required == ("project_id", "file_path")
    assert info.properties == ("file_path", "project_id", "ref")


def test_summarize_tool_supports_mcp2_snake_case_fields():
    tool = SimpleNamespace(
        name="list_projects",
        description="List projects.",
        input_schema={"properties": {"membership": {}}, "required": []},
    )
    info = summarize_tool(tool)
    assert info.properties == ("membership",)


def test_result_text_supports_mcp2_is_error():
    result = SimpleNamespace(is_error=True, content=[SimpleNamespace(type="text", text="bad")])
    with pytest.raises(RuntimeError, match="bad"):
        result_text(result)


def test_summarize_tool_tolerates_missing_schema_and_description():
    info = summarize_tool(SimpleNamespace(name="ping", description=None, inputSchema=None))
    assert info.required == () and info.properties == () and info.description == ""


def test_result_text_joins_text_blocks_and_skips_others():
    result = SimpleNamespace(
        isError=False,
        content=[
            SimpleNamespace(type="text", text="a"),
            SimpleNamespace(type="image", data="x"),
            SimpleNamespace(type="text", text="b"),
        ],
    )
    assert result_text(result) == "a\nb"


def test_result_text_raises_on_server_error():
    result = SimpleNamespace(isError=True, content=[SimpleNamespace(type="text", text="boom")])
    with pytest.raises(RuntimeError, match="boom"):
        result_text(result)


def test_server_env_forces_read_only_and_passes_token():
    s = Settings(_env_file=None, gitlab_personal_access_token="glpat-x")
    env = server_env(s)
    assert env["GITLAB_PERMISSION_MODE"] == "readonly"


def test_server_env_withholds_unrelated_secrets(monkeypatch):
    monkeypatch.setenv("NEO4J_PASSWORD", "hunter2")
    monkeypatch.setenv("GEMINI_API_KEY", "key")
    env = server_env(Settings(_env_file=None, gitlab_personal_access_token="glpat-x"))
    assert "NEO4J_PASSWORD" not in env and "GEMINI_API_KEY" not in env
    assert "PATH" in env
    assert env["GITLAB_PERSONAL_ACCESS_TOKEN"] == "glpat-x"


def test_server_env_is_an_allowlist_not_the_whole_environment(monkeypatch):
    for name, value in {
        "AWS_SECRET_ACCESS_KEY": "a",
        "GITHUB_TOKEN": "b",
        "SOME_SERVICE_API_KEY": "c",
        "NPM_TOKEN": "d",
        "HTTPS_PROXY": "http://proxy:3128",
        "npm_config_registry": "https://registry.example",
        "LC_ALL": "C",
        "NODE_EXTRA_CA_CERTS": "/ca.pem",
    }.items():
        monkeypatch.setenv(name, value)
    env = server_env(Settings(_env_file=None, gitlab_personal_access_token="glpat-x"))
    for secret in ("AWS_SECRET_ACCESS_KEY", "GITHUB_TOKEN", "SOME_SERVICE_API_KEY", "NPM_TOKEN"):
        assert secret not in env
    for needed in ("PATH", "HTTPS_PROXY", "npm_config_registry", "LC_ALL", "NODE_EXTRA_CA_CERTS"):
        assert needed in env


def test_server_env_passthrough_names_extra_variables(monkeypatch):
    monkeypatch.setenv("MY_REGISTRY_TOKEN", "t")
    plain = Settings(_env_file=None, gitlab_personal_access_token="glpat-x")
    assert "MY_REGISTRY_TOKEN" not in server_env(plain)
    named = Settings(
        _env_file=None,
        gitlab_personal_access_token="glpat-x",
        mcp_passthrough_env="my_registry_token",
    )
    assert server_env(named)["MY_REGISTRY_TOKEN"] == "t"

import pytest

from gitlab_graphrag.config import Settings


def make(**kwargs) -> Settings:
    # _env_file=None keeps a developer's real .env out of the tests.
    return Settings(_env_file=None, **kwargs)


def test_mcp_args_are_split_and_trimmed():
    s = make(mcp_args="-y, @zereight/mcp-gitlab ,")
    assert s.mcp_args_list == ["-y", "@zereight/mcp-gitlab"]


def test_missing_token_raises_helpful_error():
    s = make(gitlab_personal_access_token="")
    with pytest.raises(ValueError, match="GITLAB_PERSONAL_ACCESS_TOKEN"):
        s.require_gitlab_token()


def test_token_is_not_leaked_in_repr():
    s = make(gitlab_personal_access_token="glpat-secret")
    assert "glpat-secret" not in repr(s)
    assert s.require_gitlab_token() == "glpat-secret"

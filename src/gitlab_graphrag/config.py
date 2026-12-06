"""Typed settings loaded from environment variables and an optional .env file.

Secrets use SecretStr so they never appear in logs or reprs by accident.
"""

from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # GitLab
    gitlab_personal_access_token: SecretStr = SecretStr("")
    gitlab_api_url: str = "https://gitlab.com/api/v4"

    # MCP server launched over stdio. Args are comma separated to stay env-friendly.
    mcp_command: str = "npx"
    mcp_args: str = "-y,@zereight/mcp-gitlab@3.1.2"
    mcp_startup_timeout_s: float = 60.0
    # Extra environment variable names (comma separated) the MCP process may inherit. By default
    # it gets only what npx needs (PATH, proxy and certificate settings, npm configuration).
    mcp_passthrough_env: str = ""

    # Ingestion
    data_dir: str = "data"
    cache_dir: str = ".cache"
    ingest_max_file_bytes: int = 200_000
    ingest_max_files: int = 200
    ingest_concurrency: int = 6
    # GitLab.com Free allows 100 authenticated API requests per minute per user; stay under it.
    # Raise this on a paid plan (Premium 1,250/min, Ultimate 2,000/min).
    ingest_requests_per_minute: int = 80

    # Neo4j
    neo4j_uri: str = ""
    neo4j_user: str = "neo4j"
    neo4j_password: SecretStr = SecretStr("")
    # Empty means the server's home database, which is right for every AuraDB instance
    # (newer instances name the database after the instance ID, not "neo4j").
    neo4j_database: str = ""

    # Embeddings (local, via fastembed). The vector index dimension must match the model.
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_dim: int = 384

    # LLM (any LiteLLM model string). The key is passed explicitly, not via os.environ.
    llm_model: str = "gemini/gemini-3.5-flash-lite"
    gemini_api_key: SecretStr = SecretStr("")

    # Retrieval
    rerank_enabled: bool = True
    rerank_model: str = "Xenova/ms-marco-MiniLM-L-6-v2"

    @property
    def mcp_args_list(self) -> list[str]:
        return [a.strip() for a in self.mcp_args.split(",") if a.strip()]

    def require_gitlab_token(self) -> str:
        token = self.gitlab_personal_access_token.get_secret_value()
        if not token:
            raise ValueError(
                "GITLAB_PERSONAL_ACCESS_TOKEN is not set. Create a read-only token "
                "(read_api + read_repository) and put it in .env."
            )
        return token


@lru_cache
def get_settings() -> Settings:
    return Settings()

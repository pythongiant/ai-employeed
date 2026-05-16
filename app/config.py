from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "sqlite:///./ai_employees.db"
    merchant_id_default: str = "demo_merchant"

    # Together AI is the default LLM provider.
    # The repo runs without a key — falls back to a deterministic, hallucination-free responder.
    together_api_key: str | None = None
    together_model: str = "meta-llama/Llama-3.3-70B-Instruct-Turbo"

    # Connector sources can be real endpoints or local fixture files.
    shopify_events_url: str | None = None
    shiprocket_events_url: str | None = None
    meta_ads_events_url: str | None = None

    # Default to the bundled demo fixtures. Override with env vars in prod.
    shopify_fixture_path: str | None = "./fixtures/shopify.json"
    shiprocket_fixture_path: str | None = "./fixtures/shiprocket.json"
    meta_ads_fixture_path: str | None = "./fixtures/meta_ads.json"

    request_timeout_s: int = 30
    max_query_rows: int = 250

    # Folder holding all LLM prompt templates. Override with PROMPTS_DIR in .env
    # if you want to A/B alternate prompt sets without editing code.
    prompts_dir: str = "./prompts"

    # Cap on tool-use iterations per chat turn. Together AI bills per token,
    # and an unbounded loop is a denial-of-wallet vector.
    max_tool_iterations: int = 6


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()

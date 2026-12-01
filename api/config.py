from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # The Vonage application: its voice webhooks point at this server (see /api/setup)
    vonage_api_key: str = ""
    vonage_api_secret: str = ""
    vonage_application_id: str = ""
    vonage_private_key_path: str = "./private.key"
    vonage_api_base_url: str = "https://api.nexmo.com"

    # Public URL of this server (cloudflared / ngrok tunnel), used in the webhooks we hand to Vonage
    webhook_base_url: str = ""

    # Client SDK region, matching the application's region (AP, EU or US)
    client_region: str = "AP"

    # Shared password for the console API (agents, rules, tokens). Webhooks stay public: Vonage calls them.
    demo_password: str = ""

    voice_language: str = "en-US"
    # Agents type national numbers ("090…"): the leading 0 is replaced by this country code
    default_country_code: str = "81"
    # Outbound calls (call-through and in-app dialling) only go to these prefixes, against toll fraud
    allowed_destination_prefixes: str = "81"
    # How long an agent's browser rings before the call falls back to the agent's phone
    agent_ring_seconds: int = 20

    data_file: str = "data.json"
    # On Cloud Run the disk doesn't survive restarts: keep data_file in this bucket instead
    data_bucket: str = ""


@lru_cache
def get_settings() -> Settings:
    return Settings()

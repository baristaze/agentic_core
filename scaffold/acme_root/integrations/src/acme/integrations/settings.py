"""The settings the integrations read, mixed into a process's one settings
object; nothing below reads the environment."""

from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from acme.infra.impl.settings import ENV_FILE


class IntegrationsSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ACME_", env_file=ENV_FILE, extra="ignore")

    # Which identity provider signs people in: WorkOS, its twin (local only,
    # refused at boot anywhere else), or none, which refuses every sign-in
    # through a provider and is what a process that signs nobody in holds.
    identity_provider: Literal["workos", "twin", "none"] = "none"
    # The Acme App application's client id. Not a secret: it is in every
    # authorization URL a browser sees. Each environment names its own
    # application in its deployment config.
    workos_client_id: str = ""
    # The Acme App application's API key, never the environment's: the
    # exchange's client secret and the management calls' key. A process
    # credential, injected at start from the secret store in a deployed
    # environment and read from the environment locally. Empty or "off"
    # means not set, and WorkOS is then not configured: the process starts,
    # says so, and every sign-in through it answers 503.
    workos_api_key: SecretStr | None = Field(default=None, repr=False)
    workos_base_url: str = "https://api.workos.com"
    workos_timeout_seconds: float = Field(default=10.0, gt=0)

    # The signing secret of the endpoint the provider delivers its events
    # to (`/webhooks/identity`). A process credential, injected at start;
    # empty or "off" leaves the route refusing every delivery. The twin signs
    # with its own and ignores this one.
    workos_webhook_secret: SecretStr | None = Field(default=None, repr=False)

    # The operators' project: a WorkOS environment of its own, whose users
    # are operators alone (ADR 0109). Its client id is all the device
    # sign-in takes, and it is not a secret. Its API key creates a user, so
    # the grant job alone holds it. Its webhook secret checks the deliveries
    # to `/webhooks/identity/operators`, so the API alone holds it. Each is
    # empty or "off" when not set; with no client id, nobody signs onto the
    # operator plane through a provider.
    workos_operators_client_id: str = ""
    workos_operators_api_key: SecretStr | None = Field(default=None, repr=False)
    workos_operators_webhook_secret: SecretStr | None = Field(default=None, repr=False)

    # Which model providers a process calls: the live adapters, the scripted
    # twin (local only, refused at boot anywhere else), or none, which fails
    # every model call as a missing credential and is what a process that
    # calls no model holds.
    llm_providers: Literal["live", "scripted", "none"] = "none"
    # The scripted twin's script: a JSON file of each provider's turns, read
    # once at boot, so a process the twin serves answers what a suite
    # scripted for it. None leaves every script empty.
    llm_script: Path | None = None
    # The platform's own keys, process credentials injected at start. Empty
    # or "off" leaves the provider with no platform key: a call runs only on
    # a credential of its own, and without one fails as `credential`.
    anthropic_api_key: SecretStr | None = Field(default=None, repr=False)
    anthropic_base_url: str = "https://api.anthropic.com"
    openai_api_key: SecretStr | None = Field(default=None, repr=False)
    openai_base_url: str = "https://api.openai.com"
    # The longest a model call waits on the network at one time: to connect,
    # to send, and between two parts of a streamed answer.
    llm_timeout_seconds: float = Field(default=120.0, gt=0)

    @field_validator(
        "workos_api_key", "workos_operators_api_key", "anthropic_api_key", "openai_api_key"
    )
    @classmethod
    def _key_off_is_none(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None or value.get_secret_value().strip().lower() in ("", "off"):
            return None
        return value

    @field_validator("workos_webhook_secret", "workos_operators_webhook_secret", mode="before")
    @classmethod
    def _secret_off_is_none(cls, value: object) -> object:
        """The cloud secret starts as "off", as the error tracker's DSN does."""
        if isinstance(value, str) and value.strip().lower() in ("", "off"):
            return None
        return value

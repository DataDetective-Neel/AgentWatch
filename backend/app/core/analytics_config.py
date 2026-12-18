import re
from dataclasses import dataclass, field
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

_ACCOUNT = re.compile(r"[A-Z0-9]+(?:-[A-Z0-9]+)+")
_IDENTIFIER = re.compile(r"[A-Z_][A-Z0-9_]{0,254}")


class SnowflakeConfigurationError(ValueError):
    pass


@dataclass(frozen=True)
class SnowflakeConfig:
    account: str
    user: str
    auth_method: str
    warehouse: str
    database: str
    schema: str
    role: str
    token: SecretStr = field(repr=False)

    def __post_init__(self) -> None:
        if len(self.account) > 63 or not _ACCOUNT.fullmatch(self.account):
            raise SnowflakeConfigurationError("SNOWFLAKE_ACCOUNT must be an organization-account identifier")
        for name in ("user", "warehouse", "database", "schema", "role"):
            if not _IDENTIFIER.fullmatch(getattr(self, name)):
                raise SnowflakeConfigurationError(f"SNOWFLAKE_{name.upper()} must be an unquoted identifier")
        if self.auth_method != "pat":
            raise SnowflakeConfigurationError("SNOWFLAKE_AUTH_METHOD must be pat")
        if not re.fullmatch(r"[!-~]+", self.token.get_secret_value()):
            raise SnowflakeConfigurationError("SNOWFLAKE_TOKEN must contain a programmatic access token")


class AnalyticsSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", hide_input_in_errors=True
    )

    mode: Literal["local", "snowflake"] = Field(default="local", validation_alias="ANALYTICS_MODE")
    snowflake_account: str = ""
    snowflake_user: str = ""
    snowflake_auth_method: str = "pat"
    snowflake_warehouse: str = ""
    snowflake_database: str = ""
    snowflake_schema: str = ""
    snowflake_role: str = ""
    snowflake_token: SecretStr = SecretStr("")

    def snowflake_config(self) -> SnowflakeConfig:
        return SnowflakeConfig(
            account=self.snowflake_account.strip().upper(),
            user=self.snowflake_user.strip().upper(),
            auth_method=self.snowflake_auth_method.strip().lower(),
            warehouse=self.snowflake_warehouse.strip().upper(),
            database=self.snowflake_database.strip().upper(),
            schema=self.snowflake_schema.strip().upper(),
            role=self.snowflake_role.strip().upper(),
            token=self.snowflake_token,
        )

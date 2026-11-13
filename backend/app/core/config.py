from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", hide_input_in_errors=True
    )

    database_url: str = Field(repr=False)
    app_env: Literal["development", "production"] = "production"

    @field_validator("database_url")
    @classmethod
    def require_postgresql(cls, value: str) -> str:
        try:
            driver = make_url(value).drivername
        except (ArgumentError, ValueError) as exc:
            raise ValueError("Invalid PostgreSQL connection URL") from exc
        if driver != "postgresql+psycopg":
            raise ValueError("Use the postgresql+psycopg connection URL scheme")
        return value

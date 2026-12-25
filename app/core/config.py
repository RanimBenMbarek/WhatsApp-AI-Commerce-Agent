
from decimal import Decimal
from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):

    app_name: str = "WhatsApp AI Commerce Agent"
    app_version: str = "0.1.0"
    environment: str = "development"

    api_v1_prefix: str = "/api/v1"
    
    supabase_url: str
    supabase_service_role_key: str
    database_url: str
    openai_api_key: str

    whatsapp_access_token: str | None = None
    whatsapp_phone_number_id: str | None = None
    whatsapp_verify_token: str | None = None
    meta_app_secret: str | None = None
    
    seller_name: str | None = None
    seller_address: str | None = None
    seller_contact: str | None = None
    currency: str = "EUR"
    shipping_fee: Decimal | None = None
    orders_enabled: bool = False

    agent_memory: Literal["postgres", "memory"] = "postgres"
    conversation_timeout_hours: int = Field(default=24, gt=0)
    agent_context_messages: int = Field(default=20, gt=0)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @field_validator("shipping_fee")
    @classmethod
    def validate_shipping_fee(cls, value: Decimal | None) -> Decimal | None:
        if value is not None and (
            not value.is_finite()
            or value < 0
            or value != value.quantize(Decimal("0.01"))
        ):
            raise ValueError(
                "SHIPPING_FEE must be a non-negative amount with at most "
                "2 decimals."
            )

        return value


@lru_cache
def get_settings() -> Settings:
    """Return a cached application settings instance."""
    return Settings()

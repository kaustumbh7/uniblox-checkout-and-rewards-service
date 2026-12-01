from pydantic import Field
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    database_url: str
    reward_every_nth_order: int = Field(default=5, ge=1)
    reward_discount_percent: int = Field(default=10, ge=1, le=100)
    lock_timeout_ms: int = Field(default=5000, ge=1)


settings = Settings()

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    PROJECT_NAME: str = "Tomato Live Dispatch & Tracking API"
    ENVIRONMENT: str = "development"
    SECRET_KEY: str = "tomato-live-dev-secret-change-in-prod"
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 1440

    DATABASE_URL: str = "sqlite:///./tomato_live.db"
    REDIS_URL: str | None = None

    ENABLE_EVAL_HOOKS: bool = True
    PAYMENT_WEBHOOK_SECRET: str = "whsec_aiopen_r2_test"
    WEBHOOK_TOLERANCE_SECONDS: int = 300

    RIDER_OFFLINE_SECONDS: int = 60
    DISPATCH_OFFER_TIMEOUT_SECONDS: int = 30
    DISPATCH_SEARCH_RADIUS_KM: float = 10.0
    DISPATCH_WORKER_POLL_SECONDS: float = 0.25
    RIDER_AVG_SPEED_KMH: float = 25.0

    RATE_LIMIT_ENABLED: bool = True

    GEMINI_API_KEY: str | None = None
    GROQ_API_KEY: str | None = None
    MISTRAL_API_KEY: str | None = None
    DEFAULT_AI_PROVIDER: str = "gemini"

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()

import json
from pydantic_settings import BaseSettings
from pydantic import model_validator
from typing import List, Union


class Settings(BaseSettings):
    SERVICE_NAME: str = "ML Service"
    SERVICE_VERSION: str = "1.0.0"

    # Bind all interfaces for container networking.
    ML_SERVICE_HOST: str = "0.0.0.0"  # nosec B104
    ML_SERVICE_PORT: int = 8001
    BACKEND_API_URL: str = "http://localhost:8000"

    # Bind all interfaces for container networking.
    HOST: str = "0.0.0.0"  # nosec B104
    PORT: int = 8001

    ML_MODEL: str = "hog"
    NUM_JITTERS: int = 5
    MIN_FACE_AREA_RATIO: float = 0.04

    # Liveness Detection (Anti-Spoofing)
    ML_LIVENESS_CHECK: bool = True

    CORS_ORIGINS: Union[str, List[str]] = [
        "https://studentcheck.vercel.app",
        "http://localhost:5173",
    ]

    LOG_LEVEL: str = "info"

    # API Key fields - will be validated by model_validator
    ML_API_KEY: str = ""
    API_KEY: str | None = None

    class Config:
        env_file = ".env"
        case_sensitive = True
        hide_input_in_errors = True

    @model_validator(mode="after")
    def validate_api_keys(self) -> "Settings":
        """Require an explicitly configured ML API key."""
        api_key = self.ML_API_KEY or self.API_KEY

        if not api_key or not api_key.strip():
            raise ValueError("ML_API_KEY or legacy API_KEY must be configured.")

        if api_key.strip() == "dev-ml-key":
            raise ValueError("The insecure development API key is not allowed.")

        self.ML_API_KEY = api_key
        self.API_KEY = api_key
        return self

    @property
    def cors_origins_list(self) -> List[str]:
        if isinstance(self.CORS_ORIGINS, str):
            try:
                return json.loads(self.CORS_ORIGINS)
            except json.JSONDecodeError:
                return [
                    origin.strip()
                    for origin in self.CORS_ORIGINS.split(",")
                    if origin.strip()
                ]
        return self.CORS_ORIGINS


settings = Settings()

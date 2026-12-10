"""Application configuration loaded from environment / .env file."""
from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent  # backend/
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)


class Settings(BaseSettings):
    """Runtime settings. Override any of these via env vars or backend/.env."""

    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "CrypTorTracking"
    # SQLite lives in backend/data/cryptor.db by default — zero external infra.
    database_url: str = f"sqlite:///{DATA_DIR / 'cryptor.db'}"

    # Production: serve the built React app from the same origin as the API.
    # In Docker this is /app/frontend/dist; locally it defaults to frontend/dist.
    static_dir: str = str(BASE_DIR.parent / "frontend" / "dist")

    # Optional HTTP Basic Auth. Set both values to protect the whole app,
    # including the SPA and API (except /api/health for container healthchecks).
    basic_auth_user: str = ""
    basic_auth_password: str = ""

    # Reporting / tax
    base_fiat: str = "EUR"
    fifo_method: str = "global"  # "global" (per asset) — only mode implemented for now

    # Pricing providers (no API key required for the free tiers we use)
    defillama_base: str = "https://coins.llama.fi"
    geckoterminal_base: str = "https://api.geckoterminal.com/api/v2"
    # CoinGecko Pro: coins/{id}/history gives EUR at ANY date for listed coins.
    coingecko_api_key: str = ""
    coingecko_pro_base: str = "https://pro-api.coingecko.com/api/v3"
    # Historical USD->EUR FX from the Frankfurter ECB proxy (free, no key).
    fx_base: str = "https://api.frankfurter.dev/v1"
    price_max_concurrency: int = 5
    http_timeout_seconds: float = 30.0

    # Block explorer / RPC keys (optional; set the ones you have).
    etherscan_api_key: str = ""        # Etherscan v2 multichain (ETH, LINEA, ARB, POLYGON...)
    ankr_api_key: str = ""             # Ankr Advanced API (used for BSC; free tier OK)
    hyperevm_explorer_base: str = ""   # HyperEVM (HYPE) explorer API base, if available
    solana_rpc_url: str = "https://api.mainnet-beta.solana.com"
    helius_api_key: str = ""           # optional, richer Solana history
    sui_rpc_url: str = "https://fullnode.mainnet.sui.io"
    hedera_mirror_base: str = "https://mainnet-public.mirrornode.hedera.com"

    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"


settings = Settings()

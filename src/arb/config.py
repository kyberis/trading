"""Central configuration. Values come from env vars (prefix ARB_) or a .env file."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ARB_", env_file=".env", extra="ignore")

    # --- Venues -----------------------------------------------------------------
    # Spot leg (long) and perpetual leg (short) can live on different exchanges.
    # Default: spot on OKX (deep history, liquid) + perp on Hyperliquid (2+ years of
    # public funding history; OKX only serves the last ~3 months of funding).
    spot_exchange: str = "okx"
    perp_exchange: str = "hyperliquid"
    spot_quote: str = "USDT"
    perp_quote: str = "USDC"
    # Candle timeframe used to read the price at each funding bucket boundary.
    spot_timeframe: str = "4h"
    perp_timeframe: str = "8h"
    api_key: str = ""
    api_secret: str = ""
    # Never flip this to False: live order execution is not implemented.
    paper: bool = True

    # Coins the model chooses between.
    coins: list[str] = Field(default_factory=lambda: ["BTC", "ETH", "SOL"])

    # --- Costs (fractions, e.g. 0.001 = 10 bps) ---------------------------------
    fee_spot: float = 0.001  # OKX spot taker, base tier
    fee_perp: float = 0.00045  # Hyperliquid perp taker, base tier
    slippage: float = 0.0003

    # --- Strategy ---------------------------------------------------------------
    # Every dataset row is one funding bucket of this many hours (hourly venues are
    # summed into buckets).
    funding_interval_hours: int = 8
    # Annualized predicted funding needed to open / keep a position (hysteresis).
    entry_apr: float = 0.15
    exit_apr: float = 0.05
    # Prediction horizon in buckets and minimum expected hold. 21 x 8h = 1 week.
    min_hold_periods: int = 21
    # Portfolio: how many coins can be held at once, and how much better (APR) a
    # candidate must look than the worst held coin to rotate into it.
    max_positions: int = 2
    switch_margin_apr: float = 0.15

    # --- Strategy selection -----------------------------------------------------
    # 'carry'    : funding carry only (spot long + perp short, price-neutral)
    # 'trend'    : trend following only (spot long while price > moving average)
    # 'combined' : trend has priority on capital; whatever it doesn't use runs the carry
    strategy: str = "carry"
    trend_sma_days: int = 50
    trend_vol_days: int = 30
    # Each coin is sized to this annualized volatility (capped at an equal 1/N share).
    trend_target_vol: float = 0.40
    # Resize a trend position only when it drifts this much (relative) from its target.
    trend_rebalance_band: float = 0.25
    # Trend takes directional risk: drawdowns of ~30% happened in the 2y backtest.
    trend_max_drawdown: float = 0.45

    # --- Model ------------------------------------------------------------------
    model: str = "ml"  # 'ml' (LightGBM walk-forward) or 'naive'
    min_train: int = 500
    retrain_every: int = 90

    # --- Risk -------------------------------------------------------------------
    capital_usd: float = 10_000.0
    max_notional_per_symbol: float = 0.4  # fraction of equity per coin
    perp_leverage: float = 2.0
    # Smallest hedged notional worth opening (Hyperliquid's minimum order is 10 USD).
    min_notional_usd: float = 10.0
    # Alert/reduce when price moved this fraction of the distance to liquidation.
    liq_buffer: float = 0.5
    max_drawdown: float = 0.05
    kill_switch_file: Path = Path("KILL")

    # --- Storage, web & alerts --------------------------------------------------
    db_path: Path = Path("data/arb.duckdb")
    results_path: Path = Path("data/results.json")
    history_days: int = 730
    # Local server: rerun `arb update` this often (0 = never). On Vercel a cron does it.
    auto_update_minutes: int = 60
    # If set, the server reads the results from this URL (e.g. Vercel Blob) instead of the file.
    results_url: str = ""
    # Protects POST /api/update and the Vercel cron (Authorization: Bearer <token>).
    # Empty: only requests from localhost may trigger an update.
    admin_token: str = ""
    live_poll_minutes: int = 5
    web_host: str = "127.0.0.1"
    web_port: int = 8000
    telegram_token: str = ""
    telegram_chat_id: str = ""

    @property
    def periods_per_year(self) -> float:
        return 365 * 24 / self.funding_interval_hours

    @property
    def round_trip_cost(self) -> float:
        """Cost of opening and closing both legs, as a fraction of notional."""
        per_leg = (self.fee_spot + self.fee_perp) + 2 * self.slippage
        return 2 * per_leg

    @property
    def capital_per_notional(self) -> float:
        """Cash tied up per 1 USD of hedged notional: the spot purchase + perp margin."""
        return 1 + 1 / self.perp_leverage


@lru_cache
def get_settings() -> Settings:
    return Settings()

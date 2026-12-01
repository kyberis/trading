"""DuckDB storage: one local file, fast analytics, zero infrastructure."""

from __future__ import annotations

import threading
from pathlib import Path

import duckdb
import pandas as pd

SCHEMA = """
CREATE TABLE IF NOT EXISTS funding (
    exchange VARCHAR, symbol VARCHAR, ts TIMESTAMP, rate DOUBLE,
    PRIMARY KEY (exchange, symbol, ts)
);
CREATE TABLE IF NOT EXISTS prices (
    exchange VARCHAR, symbol VARCHAR, market VARCHAR, ts TIMESTAMP, close DOUBLE,
    PRIMARY KEY (exchange, symbol, market, ts)
);
"""


def bucket_funding(funding: pd.DataFrame, hours: int) -> pd.DataFrame:
    """Sum raw funding payments into buckets of `hours`, labelled by the bucket END.

    A payment at time p belongs to the bucket (t-hours, t]. A short held from t-hours to t
    receives exactly that bucket's sum. The bucket still in progress is dropped.
    Works for hourly venues (Hyperliquid) and 8h venues (payments land on the label).
    """
    if funding.empty:
        return pd.DataFrame(columns=["ts", "funding"])
    f = funding[["ts", "rate"]].copy()
    f["bucket"] = f["ts"].dt.ceil(f"{hours}h")
    last = f["ts"].max()
    g = f.groupby("bucket", as_index=False)["rate"].sum()
    g = g[g["bucket"] <= last]
    return g.rename(columns={"bucket": "ts", "rate": "funding"}).reset_index(drop=True)


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.con = duckdb.connect(str(path))
        self.con.execute(SCHEMA).fetchall()
        self.lock = threading.RLock()  # the web server reads while the live loop writes

    def upsert(self, table: str, df: pd.DataFrame) -> int:
        if df.empty:
            return 0
        with self.lock:
            self.con.register("_incoming", df)
            cols = ", ".join(df.columns)
            self.con.execute(
                f"INSERT OR REPLACE INTO {table} ({cols}) SELECT {cols} FROM _incoming"
            ).fetchall()
            self.con.unregister("_incoming")
        return len(df)

    def last_ts(self, exchange: str, symbol: str, market: str | None = None) -> pd.Timestamp | None:
        with self.lock:
            if market is None:
                row = self.con.execute(
                    "SELECT max(ts) FROM funding WHERE exchange=? AND symbol=?", [exchange, symbol]
                ).fetchall()[0]
            else:
                row = self.con.execute(
                    "SELECT max(ts) FROM prices WHERE exchange=? AND symbol=? AND market=?",
                    [exchange, symbol, market],
                ).fetchall()[0]
        return pd.Timestamp(row[0]) if row and row[0] is not None else None

    def funding_since(self, exchange: str, symbol: str, after: pd.Timestamp) -> float:
        """Sum of raw funding payments strictly after `after` (accrued, not yet bucketed)."""
        with self.lock:
            row = self.con.execute(
                "SELECT coalesce(sum(rate), 0) FROM funding WHERE exchange=? AND symbol=? "
                "AND ts > ?", [exchange, symbol, after],
            ).fetchall()[0]
        return float(row[0])

    def load_dataset(self, exchange: str, symbol: str, bucket_hours: int = 8) -> pd.DataFrame:
        """One row per funding bucket: ts, funding (bucket sum), spot, perp closes at ts."""
        with self.lock:
            f = self.con.execute(
                "SELECT ts, rate FROM funding WHERE exchange=? AND symbol=? ORDER BY ts",
                [exchange, symbol],
            ).df()
            p = self.con.execute(
                "SELECT ts, market, close FROM prices WHERE exchange=? AND symbol=?",
                [exchange, symbol],
            ).df()
        if f.empty or p.empty:
            return pd.DataFrame(columns=["ts", "funding", "spot", "perp"])
        fb = bucket_funding(f, bucket_hours)
        px = p.pivot_table(index="ts", columns="market", values="close").reset_index()
        if not {"spot", "perp"} <= set(px.columns):
            return pd.DataFrame(columns=["ts", "funding", "spot", "perp"])
        df = fb.merge(px[["ts", "spot", "perp"]], on="ts", how="inner").dropna()
        return df.sort_values("ts").reset_index(drop=True)

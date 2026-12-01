"""Risk checks. These run before every decision and can veto opening or force closing."""

from __future__ import annotations

from dataclasses import dataclass

from arb.config import Settings

MAINTENANCE_MARGIN = 0.005  # typical for BTC/ETH linear perps; check your exchange


@dataclass(frozen=True)
class RiskReport:
    kill: bool  # close everything, stop trading
    block_new: bool  # don't open new positions
    warnings: list[str]


def liquidation_usage(entry_perp: float, perp_now: float, leverage: float) -> float:
    """Share of the distance to liquidation already consumed by an adverse (upward) move.

    0 = no move, 1 = at liquidation. Only upward moves hurt a short.
    """
    move = max(perp_now / entry_perp - 1, 0.0)
    distance = 1 / leverage - MAINTENANCE_MARGIN
    return move / distance


def assess(
    settings: Settings,
    equity: float,
    peak_equity: float,
    positions: dict[str, dict],
) -> RiskReport:
    warnings: list[str] = []
    kill = block = False

    if settings.kill_switch_file.exists():
        return RiskReport(True, True, [f"kill switch file '{settings.kill_switch_file}' present"])

    dd = equity / peak_equity - 1 if peak_equity > 0 else 0.0
    if dd <= -settings.max_drawdown:
        kill = block = True
        warnings.append(f"drawdown {dd:.2%} breached limit {-settings.max_drawdown:.2%}")

    for sym, p in positions.items():
        usage = liquidation_usage(p["entry_perp"], p["last_perp"], settings.perp_leverage)
        if usage >= settings.liq_buffer:
            block = True
            warnings.append(
                f"{sym}: {usage:.0%} of liquidation distance used — add margin to the perp "
                "account (move collateral from spot) or reduce size"
            )
        if usage >= 0.85:
            kill = True
            warnings.append(f"{sym}: near liquidation, closing")

    return RiskReport(kill, block, warnings)

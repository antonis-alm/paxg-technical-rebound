"""Dashboard for the PAXG support-rebound strategy."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

import streamlit as st

from almanak.framework.dashboard import (
    render_cost_stack_section,
    render_pnl_section,
    render_trade_tape_section,
)


def _decimal(value: Any, default: str = "0") -> Decimal:
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal(default)


def _state_value(session_state: dict[str, Any], key: str, default: Any = None) -> Any:
    for state_key in ("strategy_status", "strategy_state", "status"):
        state = session_state.get(state_key, {})
        if isinstance(state, dict) and key in state:
            return state[key]
    return session_state.get(key, default)


def _timestamp(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    except ValueError:
        return None


def _format_usd(value: Decimal) -> str:
    return f"${value:,.2f}"


def _support_band(strategy_config: dict[str, Any]) -> tuple[Decimal, Decimal, Decimal]:
    support = _decimal(strategy_config.get("support_level", "3944.16"))
    proximity = _decimal(strategy_config.get("entry_proximity_pct", "0.02"))
    return support, support * (Decimal("1") - proximity), support * (Decimal("1") + proximity)


def _position_state(
    strategy_config: dict[str, Any], session_state: dict[str, Any], price: Decimal
) -> str:
    holding = bool(_state_value(session_state, "holding_base", session_state.get("has_position", False)))
    if holding:
        return "Position active"
    _, lower_band, upper_band = _support_band(strategy_config)
    if lower_band <= price <= upper_band and price > 0:
        return "Entry eligible"
    return "Waiting for support"


def _render_rebound_metrics(strategy_config: dict[str, Any], session_state: dict[str, Any]) -> None:
    support, lower_band, upper_band = _support_band(strategy_config)
    price = _decimal(_state_value(session_state, "paxg_price", session_state.get("base_price", "0")))
    distance_pct = ((price - support) / support * Decimal("100")) if support > 0 and price > 0 else None
    state = _position_state(strategy_config, session_state, price)

    price_col, band_col, state_col = st.columns(3)
    with price_col:
        st.metric("PAXG Price", _format_usd(price) if price > 0 else "Unavailable")
    with band_col:
        delta = f"{distance_pct:+.2f}% vs support" if distance_pct is not None else None
        st.metric("Support Band", f"{_format_usd(lower_band)} – {_format_usd(upper_band)}", delta=delta)
    with state_col:
        st.metric("Strategy State", state)

    entry_price = _decimal(_state_value(session_state, "entry_price", "0"))
    base_value = _decimal(session_state.get("base_balance_usd", _state_value(session_state, "paxg_value_usd", "0")))
    quote_value = _decimal(session_state.get("quote_balance_usd", session_state.get("usdc_balance_usd", "0")))
    portfolio_value = base_value + quote_value
    exposure_pct = base_value / portfolio_value * Decimal("100") if portfolio_value > 0 else Decimal("0")
    max_exposure = _decimal(strategy_config.get("max_exposure_pct", "0.05")) * Decimal("100")
    stop_loss = _decimal(strategy_config.get("stop_loss_pct", "-0.07"))
    stop_price = entry_price * (Decimal("1") + stop_loss) if entry_price > 0 else Decimal("0")

    exposure_col, stop_col, entry_col = st.columns(3)
    with exposure_col:
        st.metric("PAXG Exposure", _format_usd(base_value), delta=f"{exposure_pct:.2f}% / {max_exposure:.2f}% cap")
    with stop_col:
        st.metric("Stop Level", _format_usd(stop_price) if stop_price > 0 else "Not set")
    with entry_col:
        st.metric("Entry Price", _format_usd(entry_price) if entry_price > 0 else "No active entry")

    entry_time = _timestamp(_state_value(session_state, "entry_time"))
    horizon = timedelta(hours=int(strategy_config.get("max_hold_hours", 72)))
    remaining = horizon - (datetime.now(UTC) - entry_time) if entry_time else None
    horizon_label = "No active horizon"
    if remaining is not None:
        seconds = max(Decimal("0"), Decimal(str(remaining.total_seconds())))
        horizon_label = f"{seconds / Decimal('3600'):.1f} hours remaining"
    st.metric("Time to Horizon", horizon_label, help="Position exits when the configured maximum holding horizon is reached.")


def render_custom_dashboard(
    deployment_id: str,
    strategy_config: dict[str, Any],
    api_client: Any,
    session_state: dict[str, Any],
) -> None:
    st.title("PAXG Technical Rebound")
    render_pnl_section(deployment_id)
    st.caption(
        f"Ethereum · Uniswap V3 · PAXG/USDC · {strategy_config.get('timeframe', '4h')} support-rebound"
    )
    _render_rebound_metrics(strategy_config, session_state)
    render_cost_stack_section(deployment_id)
    render_trade_tape_section(deployment_id)

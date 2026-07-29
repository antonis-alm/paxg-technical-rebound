"""Tests for the PAXG support-rebound dashboard."""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock, patch


if "streamlit" not in sys.modules:
    streamlit = types.ModuleType("streamlit")
    streamlit.title = MagicMock()
    streamlit.caption = MagicMock()
    streamlit.metric = MagicMock()
    streamlit.columns = MagicMock()
    streamlit.cache_data = lambda *args, **kwargs: lambda function: function
    sys.modules["streamlit"] = streamlit

_DASHBOARD_PATH = Path(__file__).parents[1] / "dashboard" / "ui.py"
_SPEC = importlib.util.spec_from_file_location("paxg_dashboard", _DASHBOARD_PATH)
assert _SPEC and _SPEC.loader
ui = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(ui)


def test_support_band_uses_configured_proximity() -> None:
    support, lower, upper = ui._support_band(
        {"support_level": "4000", "entry_proximity_pct": "0.02"}
    )

    assert str(support) == "4000"
    assert str(lower) == "3920.00"
    assert str(upper) == "4080.00"


def test_position_state_identifies_eligible_entry() -> None:
    config = {"support_level": "4000", "entry_proximity_pct": "0.02"}

    assert ui._position_state(config, {}, ui.Decimal("4000")) == "Entry eligible"
    assert ui._position_state(config, {}, ui.Decimal("4200")) == "Waiting for support"
    assert ui._position_state(config, {"holding_base": True}, ui.Decimal("4200")) == "Position active"


def test_rebound_metrics_render_support_exposure_stop_and_horizon() -> None:
    columns = [MagicMock() for _ in range(7)]
    for column in columns:
        column.__enter__.return_value = column
        column.__exit__.return_value = False
    config = {
        "support_level": "4000",
        "entry_proximity_pct": "0.02",
        "max_exposure_pct": "0.05",
        "stop_loss_pct": "-0.07",
        "max_hold_hours": 72,
    }
    state = {
        "paxg_price": "4000",
        "holding_base": True,
        "entry_price": "4000",
        "entry_time": "2026-07-29T00:00:00+00:00",
        "base_balance_usd": "250",
        "quote_balance_usd": "4750",
    }

    with patch.object(ui.st, "columns", side_effect=[columns[:3], columns[3:6]]), patch.object(
        ui.st, "metric"
    ) as metric:
        ui._render_rebound_metrics(config, state)

    labels = [call.args[0] for call in metric.call_args_list]
    assert {"PAXG Price", "Support Band", "Strategy State", "PAXG Exposure", "Stop Level", "Time to Horizon"} <= set(labels)
    stop_call = next(call for call in metric.call_args_list if call.args[0] == "Stop Level")
    assert stop_call.args[1] == "$3,720.00"


def test_render_custom_dashboard_includes_standard_audit_sections() -> None:
    with patch.object(ui.st, "title"), patch.object(ui.st, "caption"), patch.object(
        ui, "_render_rebound_metrics"
    ) as metrics, patch.object(ui, "render_pnl_section") as pnl, patch.object(
        ui, "render_cost_stack_section"
    ) as costs, patch.object(ui, "render_trade_tape_section") as tape:
        ui.render_custom_dashboard("deployment-1", {}, MagicMock(), {})

    metrics.assert_called_once()
    pnl.assert_called_once_with("deployment-1")
    costs.assert_called_once_with("deployment-1")
    tape.assert_called_once_with("deployment-1")

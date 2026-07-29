"""PAXG support-rebound spot strategy for Ethereum Uniswap V3."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from almanak.framework.intents import AnyIntent, Intent
from almanak.framework.market import MarketSnapshot
from almanak.framework.market.errors import MarketSnapshotError
from almanak.framework.strategies import DecideResult, IntentStrategy, almanak_strategy

logger = logging.getLogger(__name__)


@almanak_strategy(
    name="paxg_technical_rebound",
    description="Long-only PAXG support rebound with bounded stop-loss and holding horizon",
    version="1.0.0",
    author="Almanak",
    tags=["technical", "spot", "paxg", "uniswap_v3"],
    supported_chains=["ethereum"],
    supported_protocols=["uniswap_v3"],
    intent_types=["SWAP", "HOLD"],
    default_chain="ethereum",
    quote_asset="USD",
)
class PaxgTechnicalReboundStrategy(IntentStrategy):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)

        def get_config(key: str, default: Any) -> Any:
            if isinstance(self.config, dict):
                return self.config.get(key, default)
            return getattr(self.config, key, default)

        self.protocol = str(get_config("protocol", "uniswap_v3"))
        self.base_token = str(get_config("base_token", "PAXG"))
        self.quote_token = str(get_config("quote_token", "USDC"))
        self.support_level = Decimal(str(get_config("support_level", "3944.16")))
        self.entry_proximity_pct = Decimal(str(get_config("entry_proximity_pct", "0.02")))
        self.timeframe = str(get_config("timeframe", "4h"))
        self.portfolio_pct = Decimal(str(get_config("portfolio_pct", "0.03")))
        self.max_exposure_pct = Decimal(str(get_config("max_exposure_pct", "0.05")))
        self.stop_loss_pct = Decimal(str(get_config("stop_loss_pct", "-0.07")))
        self.max_hold_hours = int(get_config("max_hold_hours", 72))
        self.max_slippage_bps = int(get_config("max_slippage_bps", 50))
        self.holding_dust_usd = Decimal(str(get_config("holding_dust_usd", "1")))
        self.force_action = str(get_config("force_action", "") or "").strip().lower()

        self._holding_base = False
        self._entry_price: Decimal | None = None
        self._entry_time: datetime | None = None
        self._pending_entry_price: Decimal | None = None
        self._pending_entry_time: datetime | None = None
        self._validate_parameters()

    def _validate_parameters(self) -> None:
        if self.protocol != "uniswap_v3":
            raise ValueError("protocol must be uniswap_v3")
        if self.chain != "ethereum":
            raise ValueError("chain must be ethereum")
        if self.base_token != "PAXG" or self.quote_token != "USDC":
            raise ValueError("strategy pair must be PAXG/USDC")
        if self.support_level <= 0:
            raise ValueError("support_level must be positive")
        if not Decimal("0") <= self.entry_proximity_pct < Decimal("1"):
            raise ValueError("entry_proximity_pct must be in [0, 1)")
        if not Decimal("0") < self.portfolio_pct <= self.max_exposure_pct <= Decimal("1"):
            raise ValueError("portfolio_pct must be positive and no greater than max_exposure_pct")
        if not Decimal("-1") < self.stop_loss_pct < Decimal("0"):
            raise ValueError("stop_loss_pct must be in (-1, 0)")
        if self.max_hold_hours <= 0:
            raise ValueError("max_hold_hours must be positive")
        if not 0 <= self.max_slippage_bps <= 1_000:
            raise ValueError("max_slippage_bps must be between 0 and 1000")

    @property
    def _slippage(self) -> Decimal:
        return Decimal(self.max_slippage_bps) / Decimal("10000")

    def _is_material_position(self, balance: Any) -> bool:
        native_balance = Decimal(balance.balance)
        usd_balance = Decimal(balance.balance_usd)
        return native_balance > 0 and (usd_balance > self.holding_dust_usd or usd_balance == 0)

    def _reconcile_position(self, base_balance: Any) -> None:
        self._holding_base = self._is_material_position(base_balance)
        if not self._holding_base:
            self._entry_price = None
            self._entry_time = None

    def _entry_amount_usd(self, quote_balance: Any, base_balance: Any) -> Decimal:
        quote_value = Decimal(quote_balance.balance_usd)
        base_value = Decimal(base_balance.balance_usd)
        portfolio_value = quote_value + base_value
        entry_budget = quote_value * self.portfolio_pct
        exposure_headroom = portfolio_value * self.max_exposure_pct - base_value
        return min(entry_budget, max(exposure_headroom, Decimal("0")))

    def _entry_intent(self, amount_usd: Decimal) -> AnyIntent:
        return Intent.swap(
            from_token=self.quote_token,
            to_token=self.base_token,
            amount_usd=amount_usd,
            max_slippage=self._slippage,
            protocol=self.protocol,
            chain=self.chain,
        )

    def _exit_intent(self, max_slippage: Decimal | None = None) -> AnyIntent:
        return Intent.swap(
            from_token=self.base_token,
            to_token=self.quote_token,
            amount="all",
            max_slippage=max_slippage if max_slippage is not None else self._slippage,
            protocol=self.protocol,
            chain=self.chain,
        )

    def _forced_intent(self, market: MarketSnapshot) -> AnyIntent:
        if self.force_action == "enter":
            quote_balance = market.balance(self.quote_token)
            base_balance = market.balance(self.base_token)
            amount_usd = self._entry_amount_usd(quote_balance, base_balance)
            if amount_usd <= 0:
                raise ValueError("force_action enter requires positive USDC exposure headroom")
            self._pending_entry_price = Decimal(market.price(self.base_token))
            self._pending_entry_time = market.timestamp
            return self._entry_intent(amount_usd)
        if self.force_action == "exit":
            return self._exit_intent()
        raise ValueError(f"Unknown force_action: {self.force_action!r}")

    def decide(self, market: MarketSnapshot) -> DecideResult:
        if self.force_action:
            return self._forced_intent(market)

        try:
            paxg_price = Decimal(market.price(self.base_token))
            quote_balance = market.balance(self.quote_token)
            base_balance = market.balance(self.base_token)
            now = market.timestamp
        except (ValueError, AttributeError, MarketSnapshotError) as exc:
            logger.warning("PAXG market data unavailable: %s", exc)
            return Intent.hold(reason="PAXG market data unavailable")

        if paxg_price <= 0:
            return Intent.hold(reason="PAXG price is invalid")

        self._reconcile_position(base_balance)
        if self._holding_base:
            if self._entry_price is None or self._entry_time is None:
                return Intent.hold(reason="PAXG position lacks entry metadata; awaiting operator teardown")
            stop_price = self._entry_price * (Decimal("1") + self.stop_loss_pct)
            if paxg_price <= stop_price:
                return self._exit_intent()
            if now - self._entry_time >= timedelta(hours=self.max_hold_hours):
                return self._exit_intent()
            return Intent.hold(reason="PAXG position active; no stop or horizon exit")

        lower_bound = self.support_level * (Decimal("1") - self.entry_proximity_pct)
        upper_bound = self.support_level * (Decimal("1") + self.entry_proximity_pct)
        if not lower_bound <= paxg_price <= upper_bound:
            return Intent.hold(reason=f"PAXG outside {self.timeframe} support-entry band")

        amount_usd = self._entry_amount_usd(quote_balance, base_balance)
        if amount_usd <= 0:
            return Intent.hold(reason="Maximum PAXG exposure reached or no USDC available")
        if Decimal(quote_balance.balance_usd) < amount_usd:
            return Intent.hold(reason="Insufficient USDC for PAXG entry")

        self._pending_entry_price = paxg_price
        self._pending_entry_time = now
        return self._entry_intent(amount_usd)

    def on_intent_executed(self, intent: AnyIntent, success: bool, result: Any) -> None:
        if not success or getattr(getattr(intent, "intent_type", None), "value", None) != "SWAP":
            return
        if getattr(intent, "to_token", None) == self.base_token:
            self._holding_base = True
            self._entry_price = self._pending_entry_price
            self._entry_time = self._pending_entry_time
        elif getattr(intent, "from_token", None) == self.base_token:
            self._holding_base = False
            self._entry_price = None
            self._entry_time = None

    def get_persistent_state(self) -> dict[str, Any]:
        return {
            "holding_base": self._holding_base,
            "entry_price": str(self._entry_price) if self._entry_price is not None else None,
            "entry_time": self._entry_time.isoformat() if self._entry_time is not None else None,
        }

    def load_persistent_state(self, state: dict[str, Any] | None) -> None:
        if not state:
            return
        self._holding_base = bool(state.get("holding_base", False))
        entry_price = state.get("entry_price")
        entry_time = state.get("entry_time")
        self._entry_price = Decimal(str(entry_price)) if entry_price is not None else None
        self._entry_time = datetime.fromisoformat(entry_time) if entry_time else None

    def get_status(self) -> dict[str, Any]:
        return {
            "strategy": "paxg_technical_rebound",
            "chain": self.chain,
            "base_token": self.base_token,
            "quote_token": self.quote_token,
            "timeframe": self.timeframe,
            "holding_base": self._holding_base,
            "entry_price": str(self._entry_price) if self._entry_price is not None else None,
            "entry_time": self._entry_time.isoformat() if self._entry_time is not None else None,
        }

    def get_open_positions(self):
        from almanak.framework.teardown import PositionInfo, PositionType, TeardownPositionSummary

        positions = []
        try:
            market = self.create_market_snapshot()
            base_balance = market.balance(self.base_token)
            self._reconcile_position(base_balance)
            value_usd = Decimal(base_balance.balance_usd)
        except (ValueError, AttributeError, MarketSnapshotError) as exc:
            logger.warning("Unable to refresh PAXG balance for teardown: %s", exc)
            value_usd = Decimal("0")

        if self._holding_base:
            positions.append(
                PositionInfo(
                    position_type=PositionType.TOKEN,
                    position_id="paxg_technical_rebound_paxg",
                    chain=self.chain,
                    protocol=self.protocol,
                    value_usd=value_usd,
                    details={"asset": self.base_token, "quote": self.quote_token},
                )
            )
        return TeardownPositionSummary(
            deployment_id=getattr(self, "deployment_id", "paxg_technical_rebound"),
            timestamp=datetime.now(UTC),
            positions=positions,
        )

    def generate_teardown_intents(self, mode=None, market: MarketSnapshot | None = None) -> list[AnyIntent]:
        from almanak.framework.teardown import TeardownMode

        try:
            snapshot = market or self.create_market_snapshot()
            self._reconcile_position(snapshot.balance(self.base_token))
        except (ValueError, AttributeError, MarketSnapshotError) as exc:
            logger.warning("Unable to refresh PAXG balance for teardown: %s", exc)

        if not self._holding_base:
            return []
        max_slippage = Decimal("0.03") if mode == TeardownMode.HARD else self._slippage
        return [self._exit_intent(max_slippage)]

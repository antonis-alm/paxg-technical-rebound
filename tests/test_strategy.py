import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from almanak.framework.market.models import TokenBalance
from almanak.framework.market.testing import seeded
from almanak.framework.teardown import TeardownMode
from strategy import PaxgTechnicalReboundStrategy

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _config(**overrides: object) -> dict:
    config = json.loads((Path(__file__).parent.parent / "config.json").read_text())
    config.update(overrides)
    return config


def _strategy(**overrides: object) -> PaxgTechnicalReboundStrategy:
    config = _config(**overrides)
    return PaxgTechnicalReboundStrategy(
        config=config,
        chain="ethereum",
        wallet_address="0x" + "1" * 40,
    )


def _market(
    *,
    paxg_price: str = "3944.16",
    paxg_balance: str = "0",
    paxg_usd: str = "0",
    usdc_balance: str = "10000",
    usdc_usd: str = "10000",
    timestamp: datetime = T0,
):
    return seeded(
        chain="ethereum",
        wallet_address="0x" + "1" * 40,
        prices={"PAXG": Decimal(paxg_price), "USDC": Decimal("1")},
        balances={
            "PAXG": TokenBalance("PAXG", Decimal(paxg_balance), Decimal(paxg_usd)),
            "USDC": TokenBalance("USDC", Decimal(usdc_balance), Decimal(usdc_usd)),
        },
        timestamp=timestamp,
    )


def _assert_swap(intent, from_token: str, to_token: str) -> None:
    assert intent.intent_type.value == "SWAP"
    assert intent.from_token == from_token
    assert intent.to_token == to_token
    assert intent.protocol == "uniswap_v3"
    assert intent.chain == "ethereum"


def test_enters_at_support_boundary_with_percentage_size() -> None:
    strategy = _strategy()
    market = _market(paxg_price="3865.2768")

    intent = strategy.decide(market)

    _assert_swap(intent, "USDC", "PAXG")
    assert intent.amount_usd == Decimal("300")
    assert intent.max_slippage == Decimal("0.005")


@pytest.mark.parametrize("paxg_price", ["3865.2767", "4023.0433"])
def test_holds_outside_support_entry_band(paxg_price: str) -> None:
    strategy = _strategy()

    intent = strategy.decide(_market(paxg_price=paxg_price))

    assert intent.intent_type.value == "HOLD"


def test_exposure_cap_blocks_entry() -> None:
    strategy = _strategy()
    market = _market(
        paxg_balance="0.1268",
        paxg_usd="500",
        usdc_balance="9500",
        usdc_usd="9500",
    )
    strategy._holding_base = False
    strategy._entry_price = None
    strategy._entry_time = None

    intent = strategy.decide(market)

    assert intent.intent_type.value == "HOLD"


def test_stop_loss_exits_all_paxg() -> None:
    strategy = _strategy()
    strategy.load_persistent_state(
        {"holding_base": True, "entry_price": "4000", "entry_time": T0.isoformat()}
    )

    intent = strategy.decide(
        _market(
            paxg_price="3720",
            paxg_balance="0.1",
            paxg_usd="372",
            timestamp=T0 + timedelta(hours=1),
        )
    )

    _assert_swap(intent, "PAXG", "USDC")
    assert intent.amount == "all"
    assert intent.max_slippage == Decimal("0.005")


def test_horizon_exits_at_exact_threshold() -> None:
    strategy = _strategy()
    strategy.load_persistent_state(
        {"holding_base": True, "entry_price": "4000", "entry_time": T0.isoformat()}
    )
    before_horizon = _market(
        paxg_price="3900",
        paxg_balance="0.1",
        paxg_usd="390",
        timestamp=T0 + timedelta(hours=71, minutes=59),
    )
    at_horizon = _market(
        paxg_price="3900",
        paxg_balance="0.1",
        paxg_usd="390",
        timestamp=T0 + timedelta(hours=72),
    )

    assert strategy.decide(before_horizon).intent_type.value == "HOLD"
    intent = strategy.decide(at_horizon)

    _assert_swap(intent, "PAXG", "USDC")
    assert intent.amount == "all"


def test_confirmed_entry_persists_and_confirmed_exit_clears_state() -> None:
    strategy = _strategy()
    entry_market = _market()
    entry_intent = strategy.decide(entry_market)
    strategy.on_intent_executed(entry_intent, True, SimpleNamespace())

    persisted = strategy.get_persistent_state()
    restored = _strategy()
    restored.load_persistent_state(persisted)

    assert restored._holding_base is True
    assert restored._entry_price == Decimal("3944.16")
    assert restored._entry_time == T0

    exit_intent = restored._exit_intent()
    restored.on_intent_executed(exit_intent, True, SimpleNamespace())
    assert restored.get_persistent_state() == {
        "holding_base": False,
        "entry_price": None,
        "entry_time": None,
    }


def test_teardown_uses_live_paxg_balance_and_hard_slippage() -> None:
    strategy = _strategy()
    strategy.load_persistent_state({"holding_base": False, "entry_price": None, "entry_time": None})

    intents = strategy.generate_teardown_intents(
        mode=TeardownMode.HARD,
        market=_market(paxg_balance="0.1", paxg_usd="394.416"),
    )

    assert len(intents) == 1
    _assert_swap(intents[0], "PAXG", "USDC")
    assert intents[0].amount == "all"
    assert intents[0].max_slippage == Decimal("0.03")

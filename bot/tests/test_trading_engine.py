import pytest
import time

from tracker.trading import TradingEngine, TradingState, TradeAction, Side, TradeRecord
from tracker.strategy import StrategyConfig, OpenPosition, Signal


class DummySignal(Signal):
    pass


def make_engine(cfg: StrategyConfig, live: bool = False):
    # create with minimal initial balance
    return TradingEngine(config=cfg, initial_balance=100.0, live=live)


def test_stop_loss_confirmation_custom_tick(monkeypatch):
    # configure only 1 tick required
    cfg = StrategyConfig(stop_loss_confirmation_ticks=1)
    eng = make_engine(cfg)

    # open position manually
    eng.state.position = OpenPosition(side=Side.UP, entry_price=0.9, shares=10, token_id="tok", slug="slug")
    eng._stop_loss_ticks = 0

    # simulate exit signal STOP_LOSS on first tick
    sig = Signal(action=TradeAction.STOP_LOSS, side=Side.UP, probability=0.5)
    # monkeypatch evaluate_exit to return our signal (direct object)
    import tracker.trading as trmod
    monkeypatch.setattr(trmod, 'evaluate_exit', lambda pos, cp, bid, conf=None: sig)

    # snapshots must have best_bid attribute
    class Snap:
        def __init__(self, bid):
            self.best_bid = bid
    result = eng.tick(
        "slug",
        time_remaining=30,
        market_data={
            "mid_probabilities":[0.4,0.6],
            "snapshots":[Snap(0.75), Snap(0.25)],
            "tokens":["tok0","tok1"],
        }
    )
    assert result.action == TradeAction.STOP_LOSS
    assert eng.state.position is None


def test_chain_wait_seconds(monkeypatch):
    cfg = StrategyConfig(chain_wait_seconds=0)
    eng = make_engine(cfg, live=True)

    # patch place_market_sell from executor so call is intercepted
    from tracker import executor as execmod
    called = []
    def fake_sell(token, size):
        called.append((token, size))
        return type('R', (), {'success': True, 'order_id': 'id', 'filled_size': size})()

    monkeypatch.setattr(execmod, 'place_market_sell', fake_sell)
    # patch time.sleep to detect usage
    slept = []
    monkeypatch.setattr(time, 'sleep', lambda s: slept.append(s))

    # open a dummy position
    eng.state.position = OpenPosition(side=Side.UP, entry_price=0.5, shares=5, token_id="tok", slug="slug")

    # call _close_position directly with sell price
    eng._close_position(0.4, TradeAction.STOP_LOSS, "reason")
    # since chain_wait_seconds=0, no sleep should have happened
    assert slept == []
    assert called, "sell should have been invoked"

    # now set a nonzero wait and ensure sleep called
    eng.chain_wait_seconds = 3
    eng.state.position = OpenPosition(side=Side.UP, entry_price=0.5, shares=5, token_id="tok", slug="slug")
    called.clear(); slept.clear()
    eng._close_position(0.4, TradeAction.STOP_LOSS, "reason2")
    assert slept == [3]
    assert called


def test_engine_exits_on_stop_loss_and_take_profit(monkeypatch):
    cfg = StrategyConfig(stop_loss_confirmation_ticks=1)
    eng = make_engine(cfg)
    # open position
    eng.state.position = OpenPosition(side=Side.UP, entry_price=0.5, shares=5, token_id="tok", slug="slug")
    # patch evaluate_exit to return stop-loss when prob <= stop_loss
    import tracker.trading as trmod
    monkeypatch.setattr(trmod, 'evaluate_exit', lambda pos, cp, bid, c=None: Signal(action=TradeAction.STOP_LOSS if cp <= cfg.stop_loss else TradeAction.TAKE_PROFIT if cp >= cfg.take_profit else TradeAction.HOLD, side=pos.side, probability=cp))

    # monkeypatch _close_position to observe calls
    closed = []
    def fake_close(price, action, reason):
        closed.append((price, action))
        # clear position so tick returns signal action later
        eng.state.position = None
        return TradeRecord(slug="slug", side=Side.UP, action=action, exit_price=price)
    eng._close_position = fake_close

    # first simulate stop loss
    # probability below cfg.stop_loss (0.76) should trigger stop loss
    sig = eng.tick("slug", time_remaining=10, market_data={"mid_probabilities":[0.75,0.25],"snapshots":[type('S',(),{'best_bid':0.75})(),None],"tokens":["tok","tok"]})
    assert sig.action == TradeAction.STOP_LOSS
    assert closed and closed[-1][1] == TradeAction.STOP_LOSS

    # reopen position for take profit
    eng.state.position = OpenPosition(side=Side.UP, entry_price=0.5, shares=5, token_id="tok", slug="slug")
    closed.clear()
    sig = eng.tick("slug", time_remaining=10, market_data={"mid_probabilities":[0.99,0.01],"snapshots":[type('S',(),{'best_bid':0.99})(),None],"tokens":["tok","tok"]})
    assert sig.action == TradeAction.TAKE_PROFIT
    assert closed and closed[-1][1] == TradeAction.TAKE_PROFIT

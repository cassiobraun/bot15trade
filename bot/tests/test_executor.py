import pytest

from tracker import executor


def test_place_limit_buy_partial_fill(monkeypatch):
    class DummyClient:
        def create_order(self, args):
            return args

        def post_order(self, signed, order_type):
            # simulate partial fill returned by the exchange
            return {
                "success": True,
                "orderID": "fake123",
                "status": "filled",
                "filledSize": 5,
            }

    monkeypatch.setattr(executor, "get_client", lambda: DummyClient())

    result = executor.place_limit_buy("tok", 0.42, 10)
    assert result.success
    assert result.filled_size == 5


def test_place_market_sell_adjusts_size(monkeypatch):
    class DummyClient:
        def get_balance_allowance(self, params):
            # simulate API returns raw micro-units and allowances dict
            return {"balance": "2000000", "allowances": {"0xfoo": "3000000"}}

        def create_order(self, args):
            return args

        def post_order(self, signed, order_type):
            return {"success": True, "orderID": "xyz", "status": "filled"}

    # stub probability snapshot so bid exists
    monkeypatch.setattr(executor, "get_client", lambda: DummyClient())
    import tracker.service as svc
    monkeypatch.setattr(
        svc,
        "calculate_probability",
        lambda token: type("S", (), {"best_bid": 0.6, "mid_price_probability": 0.5})(),
    )

    # request size greater than available (~2 shares)
    res = executor.place_market_sell("tok", size=5)
    assert res.success
    # should have clipped to about 2
    assert abs(res.filled_size - 2) < 1e-6

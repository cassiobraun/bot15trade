from __future__ import annotations
from . import executor
import logging
from dataclasses import dataclass, field
from typing import Any
from py_clob_client.clob_types import BalanceAllowanceParams

from tracker.strategy import (
    OpenPosition, Side, Signal, StrategyConfig,
    TradeAction, TradeRecord, calculate_shares,
    evaluate_momentum_entry, evaluate_snipe_entry, evaluate_exit,
)

params = BalanceAllowanceParams(signature_type=1, asset_type="COLLATERAL")
logger = logging.getLogger(__name__)

MIN_SECONDS_TO_SELL = 30


@dataclass
class TradingState:
    balance:      float               = 0.0

    # Cada estratégia tem sua própria posição aberta e histórico de slugs.
    # Isso permite que ambas operem o mesmo slot de forma independente.
    position_momentum: OpenPosition | None = None
    position_snipe:    OpenPosition | None = None

    traded_slugs_momentum: set[str] = field(default_factory=set)
    traded_slugs_snipe:    set[str] = field(default_factory=set)

    trades:    list[TradeRecord] = field(default_factory=list)
    total_pnl: float             = 0.0
    wins:      int               = 0
    losses:    int               = 0

    @property
    def trade_count(self) -> int:
        return self.wins + self.losses

    @property
    def win_rate(self) -> float:
        return self.wins / self.trade_count if self.trade_count else 0.0


class TradingEngine:
    USDC_DECIMALS = 1_000_000
    STOP_LOSS_CONFIRMATION_TICKS = 3

    def __init__(self, config=None, initial_balance=0.0, on_trade=None, live=False):
        self.config  = config or StrategyConfig()
        self.state   = TradingState(balance=initial_balance)
        self._on_trade = on_trade
        self.live    = live

        self._last_prob: dict[str, float] = {}
        # Pico máximo de prob por lado/estratégia no slot atual.
        # Usado na resolução: se peak >= 0.90, considera WIN mesmo que
        # o último tick tenha retornado 0.00 (glitch de feed pós-resolução).
        self._peak_prob: dict[str, float] = {}

        # Ticks de confirmação de stop loss separados por estratégia
        self._sl_ticks: dict[str, int] = {
            "momentum_hold": 0,
            "hiconf_snipe":  0,
        }

    # ── Utilitários ──────────────────────────────────────────────────────────

    def _fetch_live_balance(self) -> float:
        data = executor.get_client().get_balance_allowance(params)
        return float(data.get("balance", 0) or 0) / self.USDC_DECIMALS

    def _record_trade(self, record: TradeRecord) -> None:
        self.state.trades.append(record)
        if self._on_trade:
            self._on_trade(record)

    def _position_for(self, strategy: str) -> OpenPosition | None:
        if strategy == "momentum_hold":
            return self.state.position_momentum
        return self.state.position_snipe

    def _set_position(self, strategy: str, pos: OpenPosition | None) -> None:
        if strategy == "momentum_hold":
            self.state.position_momentum = pos
        else:
            self.state.position_snipe = pos

    def _traded_slugs_for(self, strategy: str) -> set[str]:
        if strategy == "momentum_hold":
            return self.state.traded_slugs_momentum
        return self.state.traded_slugs_snipe

    # ── Abrir posição ────────────────────────────────────────────────────────

    def _open_position(self, signal: Signal, token_id: str, slug: str) -> TradeRecord:
        if signal.best_ask is None or signal.side is None:
            raise ValueError("Signal incompleto")

        strategy  = signal.strategy
        ask_price = signal.best_ask
        balance   = self.state.balance

        if self.live:
            try:
                balance = self._fetch_live_balance()
                self.state.balance = balance
                logger.info("[%s] Saldo COLLATERAL: %.6f", strategy, balance)
            except Exception as exc:
                logger.warning("[%s] Falha ao buscar saldo: %s", strategy, exc)

        shares = calculate_shares(balance, ask_price, self.config, strategy)
        cost   = shares * ask_price
        if cost > balance:
            shares = balance / ask_price
            cost   = balance

        MIN_SHARES = 5.0
        if shares < MIN_SHARES:
            shares = MIN_SHARES
            cost   = shares * ask_price

        if cost > balance:
            logger.warning("[%s] Capital insuficiente: precisa $%.2f, tem $%.2f",
                           strategy, cost, balance)
            self._traded_slugs_for(strategy).add(slug)
            return TradeRecord(
                slug=slug, side=signal.side, action=TradeAction.NO_SIGNAL,
                reason=f"[{strategy}] Capital insuficiente: ${cost:.2f} > saldo ${balance:.2f}",
                strategy=strategy,
            )

        eff_tp = min(self.config.take_profit, ask_price + self.config.take_profit_delta)
        logger.info("[%s] _open_position: %s entry=%.4f shares=%.1f TP=%.4f SL=%.4f token=%s",
                    strategy, signal.side.value, ask_price, shares,
                    eff_tp, self.config.stop_loss, token_id)

        # Marca slug ANTES de tentar a ordem
        self._traded_slugs_for(strategy).add(slug)

        if self.live:
            from tracker.executor import place_limit_buy
            result = place_limit_buy(token_id, ask_price, shares)
            if not result.success:
                logger.error("[%s] BUY rejeitado: %s", strategy, result.error)
                return TradeRecord(
                    slug=slug, side=signal.side, action=TradeAction.NO_SIGNAL,
                    reason=f"[{strategy}] REJEITADA: {result.error}",
                    strategy=strategy,
                )
            logger.info("[%s] BUY ok: %s", strategy, result.order_id)

        self.state.balance -= cost
        self._set_position(strategy, OpenPosition(
            side=signal.side,
            entry_price=ask_price,
            shares=shares,
            token_id=token_id,
            slug=slug,
            strategy=strategy,
        ))
        self._sl_ticks[strategy] = 0

        record = TradeRecord(
            slug=slug, side=signal.side, action=TradeAction.BUY,
            entry_price=ask_price, shares=shares,
            reason=f"{'LIVE ' if self.live else ''}{signal.reason}",
            strategy=strategy,
        )
        self._record_trade(record)
        return record

    # ── Fechar posição ───────────────────────────────────────────────────────

    def _close_position(self, strategy: str, exit_price: float,
                        action: TradeAction, reason: str,
                        time_remaining: int = 999) -> TradeRecord:
        pos = self._position_for(strategy)
        if pos is None:
            raise ValueError(f"Sem posição aberta para {strategy}")

        if self.live:
            from tracker.executor import place_market_sell
            import time

            if time_remaining < MIN_SECONDS_TO_SELL:
                logger.warning("[%s] SELL ignorado: %ds < %ds mínimo. Deixando resolver.",
                               strategy, time_remaining, MIN_SECONDS_TO_SELL)
            else:
                wait = getattr(self.config, "chain_wait_seconds", 8)
                if wait > 0:
                    logger.info("[%s] Aguardando blockchain (%ds)...", strategy, wait)
                    time.sleep(wait)
                logger.info("[%s] Executando SELL (%ds restantes)...", strategy, time_remaining)
                result = place_market_sell(pos.token_id, pos.shares)
                if not result.success:
                    logger.error("[%s] SELL falhou: %s", strategy, result.error)
                    reason = f"{reason} [SELL FALHOU: {result.error}]"
                else:
                    logger.info("[%s] SELL ok: %s", strategy, result.order_id)

        proceeds = pos.shares * exit_price
        pnl      = proceeds - (pos.shares * pos.entry_price)

        self.state.balance   += proceeds
        self.state.total_pnl += pnl
        if pnl >= 0:
            self.state.wins   += 1
        else:
            self.state.losses += 1

        record = TradeRecord(
            slug=pos.slug, side=pos.side, action=action,
            entry_price=pos.entry_price, exit_price=exit_price,
            shares=pos.shares, pnl=pnl,
            reason=f"{'LIVE ' if self.live else ''}{reason}",
            strategy=strategy,
        )
        self._set_position(strategy, None)
        self._record_trade(record)
        return record

    # ── Gerenciar posição aberta ─────────────────────────────────────────────

    def _manage_position(self, strategy: str, slug: str,
                         probs: list[float], snaps: list,
                         time_remaining: int) -> Signal | None:
        pos = self._position_for(strategy)
        if pos is None:
            return None

        # Slot mudou — resolver
        if pos.slug != slug:
            last_prob = self._last_prob.get(f"{strategy}_{pos.side.value}", 0.0)
            peak_prob = self._peak_prob.get(f"{strategy}_{pos.side.value}_peak", last_prob)

            # Usa o pico máximo para decidir WIN/LOSS.
            # Motivo: nos últimos ticks o feed pode retornar 0.00 no lado vencedor
            # (glitch pós-resolução) mesmo que o mercado tenha resolvido a favor.
            # Se em qualquer momento do slot a prob chegou a >= 0.90, é WIN.
            # Fallback: last_prob >= 0.5 como antes.
            # Peak >= snipe_min_prob (0.85+) → mercado estava quase resolvido → WIN
            # Fallback: last_prob >= 0.5 para o Momentum Hold
            snipe_min = self.config.snipe_min_prob  # 0.85 ou 0.92
            is_win = peak_prob >= snipe_min or last_prob >= 0.5
            logger.info("[%s] Resolução: last=%.3f peak=%.3f → %s",
                        strategy, last_prob, peak_prob, "WIN" if is_win else "LOSS")

            # Limpa o pico para o próximo slot
            self._peak_prob.pop(f"{strategy}_{pos.side.value}_peak", None)

            if is_win:
                self._close_position(strategy, 1.0, TradeAction.RESOLVE_WIN,
                                     f"Settlement (peak={peak_prob:.3f} last={last_prob:.3f})",
                                     time_remaining=0)
                return Signal(action=TradeAction.RESOLVE_WIN, side=pos.side,
                              probability=1.0, strategy=strategy)
            else:
                self._close_position(strategy, 0.0, TradeAction.RESOLVE_LOSS,
                                     f"Resolvido contra (peak={peak_prob:.3f} last={last_prob:.3f})",
                                     time_remaining=0)
                return Signal(action=TradeAction.RESOLVE_LOSS, side=pos.side,
                              probability=0.0, strategy=strategy)

        idx          = 0 if pos.side == Side.UP else 1
        current_prob = probs[idx] or 0.0
        current_bid  = snaps[idx].best_bid
        self._last_prob[f"{strategy}_{pos.side.value}"] = current_prob
        # Atualiza o pico — nunca desce
        key_peak = f"{strategy}_{pos.side.value}_peak"
        self._peak_prob[key_peak] = max(self._peak_prob.get(key_peak, 0.0), current_prob)

        exit_signal = evaluate_exit(pos, current_prob, current_bid, self.config)

        if exit_signal.action == TradeAction.STOP_LOSS:
            self._sl_ticks[strategy] += 1
            logger.info("[%s] Stop loss tick %d/%d: %s",
                        strategy, self._sl_ticks[strategy],
                        self.STOP_LOSS_CONFIRMATION_TICKS, exit_signal.reason)
            if self._sl_ticks[strategy] >= self.STOP_LOSS_CONFIRMATION_TICKS:
                self._close_position(strategy, current_bid or current_prob,
                                     TradeAction.STOP_LOSS,
                                     exit_signal.reason, time_remaining)
                self._sl_ticks[strategy] = 0
                return exit_signal
            return Signal(action=TradeAction.HOLD, side=pos.side,
                          probability=current_prob,
                          reason=f"[{strategy}] Stop loss confirmando...",
                          strategy=strategy)

        elif exit_signal.action == TradeAction.TAKE_PROFIT:
            self._sl_ticks[strategy] = 0
            self._close_position(strategy, current_bid or current_prob,
                                 TradeAction.TAKE_PROFIT,
                                 exit_signal.reason, time_remaining)
            return exit_signal

        else:
            if self._sl_ticks[strategy] > 0:
                logger.info("[%s] Stop loss cancelado — preço recuperou.", strategy)
                self._sl_ticks[strategy] = 0

        if time_remaining <= 0:
            if current_prob >= 0.5:
                self._close_position(strategy, 1.0, TradeAction.RESOLVE_WIN,
                                     "Resolvido a favor", 0)
                return Signal(action=TradeAction.RESOLVE_WIN, side=pos.side,
                              probability=1.0, strategy=strategy)
            else:
                self._close_position(strategy, 0.0, TradeAction.RESOLVE_LOSS,
                                     "Resolvido contra", 0)
                return Signal(action=TradeAction.RESOLVE_LOSS, side=pos.side,
                              probability=0.0, strategy=strategy)

        return exit_signal

    # ── Tick principal ───────────────────────────────────────────────────────

    def tick(self, slug: str, time_remaining: int,
             market_data: dict[str, Any]) -> dict[str, Signal]:
        """
        Retorna dict com o sinal de cada estratégia:
        {
            "momentum_hold": Signal(...),
            "hiconf_snipe":  Signal(...),
        }
        """
        probs     = market_data["mid_probabilities"]
        snaps     = market_data["snapshots"]
        token_ids = market_data["tokens"]

        prob_up, prob_down = probs[0] or 0.0, probs[1] or 0.0
        snap_up, snap_down = snaps[0], snaps[1]

        results: dict[str, Signal] = {}

        # ── Gerenciar posições abertas (ambas as estratégias) ────────────────
        for strategy in ("momentum_hold", "hiconf_snipe"):
            managed = self._manage_position(
                strategy, slug, probs, snaps, time_remaining
            )
            if managed is not None:
                results[strategy] = managed

        # ── Avaliar novas entradas ────────────────────────────────────────────

        # Estratégia 1 — Momentum Hold (só tenta se não há posição aberta)
        if self.state.position_momentum is None:
            m_signal = evaluate_momentum_entry(
                prob_up, prob_down,
                snap_up.best_ask, snap_down.best_ask,
                snap_up.spread, snap_down.spread,
                time_remaining, self.config,
                traded_slugs=self.state.traded_slugs_momentum,
                current_slug=slug,
            )
            if m_signal.action == TradeAction.BUY and m_signal.side is not None:
                idx = 0 if m_signal.side == Side.UP else 1
                self._open_position(m_signal, token_ids[idx], slug)
            results["momentum_hold"] = results.get("momentum_hold") or m_signal

        # Estratégia 4 — Hi-Conf Snipe (só tenta se não há posição snipe aberta)
        if self.state.position_snipe is None:
            s_signal = evaluate_snipe_entry(
                prob_up, prob_down,
                snap_up.best_ask, snap_down.best_ask,
                snap_up.spread, snap_down.spread,
                time_remaining, self.config,
                traded_slugs=self.state.traded_slugs_snipe,
                current_slug=slug,
            )
            if s_signal.action == TradeAction.BUY and s_signal.side is not None:
                idx = 0 if s_signal.side == Side.UP else 1
                self._open_position(s_signal, token_ids[idx], slug)
            results["hiconf_snipe"] = results.get("hiconf_snipe") or s_signal

        return results

    # ── Forçar fechamento ────────────────────────────────────────────────────

    def force_close(self, exit_price: float,
                    reason: str = "Fechamento manual") -> list[TradeRecord]:
        closed = []
        for strategy in ("momentum_hold", "hiconf_snipe"):
            if self._position_for(strategy) is not None:
                rec = self._close_position(strategy, exit_price,
                                           TradeAction.STOP_LOSS, reason, 999)
                closed.append(rec)
        return closed

    # ── Resumo ───────────────────────────────────────────────────────────────

    def get_summary(self) -> dict[str, Any]:
        pos_m = self.state.position_momentum
        pos_s = self.state.position_snipe
        return {
            "balance":   round(self.state.balance, 2),
            "total_pnl": round(self.state.total_pnl, 2),
            "trades":    self.state.trade_count,
            "wins":      self.state.wins,
            "losses":    self.state.losses,
            "win_rate":  f"{self.state.win_rate * 100:.1f}%",
            "positions": {
                "momentum_hold": {
                    "open":  pos_m is not None,
                    "side":  pos_m.side.value if pos_m else None,
                    "entry": pos_m.entry_price if pos_m else None,
                    "slug":  pos_m.slug if pos_m else None,
                },
                "hiconf_snipe": {
                    "open":  pos_s is not None,
                    "side":  pos_s.side.value if pos_s else None,
                    "entry": pos_s.entry_price if pos_s else None,
                    "slug":  pos_s.slug if pos_s else None,
                },
            },
            "last_trades": [
                {
                    "slug":     t.slug,
                    "strategy": t.strategy,
                    "side":     t.side.value,
                    "action":   t.action.value,
                    "entry":    t.entry_price,
                    "exit":     t.exit_price,
                    "pnl":      round(t.pnl, 4) if t.pnl else None,
                    "reason":   t.reason,
                }
                for t in self.state.trades[-10:]
            ],
        }
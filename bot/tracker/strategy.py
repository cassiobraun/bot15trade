from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

# Estratégia 1 — Momentum Hold
MIN_ENTRY         = 0.62
MAX_ENTRY         = 0.70
TAKE_PROFIT_DELTA = 0.18
STOP_LOSS         = 0.25
CAPITAL_PCT       = 0.15
ENTRY_WINDOW      = 300   

# Estratégia 4 — Hi-Conf Snipe
SNIPE_MIN_PROB    = 0.88
SNIPE_WINDOW      = 60    
SNIPE_CAPITAL_PCT = 0.30

# ─────────────────────────────────────────────────────────────────────────────


class Side(str, Enum):
    UP   = "UP"
    DOWN = "DOWN"


class TradeAction(str, Enum):
    BUY          = "BUY"
    STOP_LOSS    = "STOP_LOSS"
    TAKE_PROFIT  = "TAKE_PROFIT"
    RESOLVE_WIN  = "RESOLVE_WIN"
    RESOLVE_LOSS = "RESOLVE_LOSS"
    HOLD         = "HOLD"
    NO_SIGNAL    = "NO_SIGNAL"


@dataclass(frozen=True)
class StrategyConfig:
    # Momentum Hold
    entry_min:                    float = MIN_ENTRY
    entry_max:                    float = MAX_ENTRY
    stop_loss:                    float = STOP_LOSS
    take_profit:                  float = 1.00
    take_profit_delta:            float = TAKE_PROFIT_DELTA
    capital_pct:                  float = CAPITAL_PCT
    entry_window_seconds:         int   = ENTRY_WINDOW
    max_spread:                   float = 0.08
    stop_loss_confirmation_ticks: int   = 3
    chain_wait_seconds:           int   = 8

    # Hi-Conf Snipe
    snipe_min_prob:               float = SNIPE_MIN_PROB
    snipe_window_seconds:         int   = SNIPE_WINDOW
    snipe_capital_pct:            float = SNIPE_CAPITAL_PCT

    # Reversal Filter — bloqueia entrada quando prob caiu de um pico recente
    # Se prob_atual < max(historico) - reversal_drop → NO_SIGNAL
    reversal_drop:                float = 0.07  # queda de 7pp bloqueia entrada
    reversal_window:              int   = 5     # ticks para olhar para trás


@dataclass
class Signal:
    action:      TradeAction
    side:        Side | None  = None
    probability: float | None = None
    best_ask:    float | None = None
    reason:      str          = ""
    strategy:    str          = ""  # "momentum_hold" | "hiconf_snipe"


@dataclass
class OpenPosition:
    side:        Side
    entry_price: float
    shares:      float
    token_id:    str
    slug:        str
    strategy:    str = ""


@dataclass
class TradeRecord:
    slug:        str
    side:        Side
    action:      TradeAction
    entry_price: float | None = None
    exit_price:  float | None = None
    shares:      float        = 0.0
    pnl:         float        = 0.0
    reason:      str          = ""
    strategy:    str          = ""


def _find_best(
    prob_up: float,
    prob_down: float,
    ask_up: float | None,
    ask_down: float | None,
    spread_up: float | None,
    spread_down: float | None,
    min_prob: float,
    max_prob: float,
    max_spread: float,
) -> tuple[Side, float, float] | None:
    """Retorna (side, prob, ask) do melhor candidato dentro dos limites dados."""
    best = None
    for side, prob, ask, spread in [
        (Side.UP,   prob_up,   ask_up,   spread_up),
        (Side.DOWN, prob_down, ask_down, spread_down),
    ]:
        if not (min_prob <= prob <= max_prob):
            continue
        if spread is not None and spread > max_spread:
            continue
        if ask is None or ask > max_prob:
            continue
        if best is None or prob > best[1]:
            best = (side, prob, ask)
    return best


def evaluate_momentum_entry(
    prob_up: float,
    prob_down: float,
    ask_up: float | None,
    ask_down: float | None,
    spread_up: float | None,
    spread_down: float | None,
    time_remaining: int,
    config: StrategyConfig | None = None,
    traded_slugs: set[str] | None = None,
    current_slug: str = "",
    prob_history_up: list[float] | None = None,
    prob_history_down: list[float] | None = None,
) -> Signal:
    """
    Estratégia 1 — Momentum Hold.
    traded_slugs deve ser o conjunto exclusivo do Momentum Hold
    (separado do conjunto do Hi-Conf Snipe no TradingEngine).

    prob_history_up / prob_history_down: lista com as últimas N probs
    de cada lado no slot atual (mais antigo primeiro). Usada pelo
    reversal filter para bloquear entradas quando a prob está caindo.
    """
    cfg = config or StrategyConfig()

    if traded_slugs and current_slug in traded_slugs:
        return Signal(action=TradeAction.NO_SIGNAL,
                      reason=f"[Momentum] Slug {current_slug} ja operado",
                      strategy="momentum_hold")

    if time_remaining > cfg.entry_window_seconds:
        return Signal(action=TradeAction.NO_SIGNAL,
                      reason=f"[Momentum] Faltam {time_remaining}s > {cfg.entry_window_seconds}s",
                      strategy="momentum_hold")

    # Não entra nos últimos 60s — deixa essa janela para o Snipe
    if time_remaining < 60:
        return Signal(action=TradeAction.NO_SIGNAL,
                      reason=f"[Momentum] {time_remaining}s restantes — janela do Snipe",
                      strategy="momentum_hold")

    # ── Reversal Filter ───────────────────────────────────────────────────────
    # Se a prob do lado candidato JÁ foi alta e está caindo, é sinal de reversão.
    # Entrar num movimento que está se esgotando é um dos erros mais comuns.
    # Bloqueia se: max(historico) - prob_atual >= reversal_drop
    def _reversal_blocked(history: list[float] | None, prob_atual: float) -> str | None:
        if not history or len(history) < 3:
            return None  # histórico insuficiente — não bloqueia
        peak = max(history)
        drop = peak - prob_atual
        if drop >= cfg.reversal_drop:
            return (f"[Momentum] Reversal filter: prob caiu {drop:.3f} "
                    f"(pico={peak:.3f} atual={prob_atual:.3f} "
                    f"threshold={cfg.reversal_drop})")
        return None

    best = _find_best(
        prob_up, prob_down, ask_up, ask_down, spread_up, spread_down,
        min_prob=cfg.entry_min,
        max_prob=cfg.entry_max,
        max_spread=cfg.max_spread,
    )

    if best is None:
        return Signal(action=TradeAction.NO_SIGNAL,
                      reason=f"[Momentum] Nenhum lado em [{cfg.entry_min}-{cfg.entry_max}] "
                             f"(UP={prob_up:.2f} DOWN={prob_down:.2f})",
                      strategy="momentum_hold")

    side, prob, ask = best

    # Aplica reversal filter no lado candidato
    history = prob_history_up if side.value == "UP" else prob_history_down
    blocked = _reversal_blocked(history, prob)
    if blocked:
        return Signal(action=TradeAction.NO_SIGNAL,
                      reason=blocked,
                      strategy="momentum_hold")

    return Signal(
        action=TradeAction.BUY,
        side=side,
        probability=prob,
        best_ask=ask,
        reason=f"[Momentum] Entrada {side.value} @ {ask:.2f} prob={prob:.2f} "
               f"com {time_remaining}s restantes",
        strategy="momentum_hold",
    )


def evaluate_snipe_entry(
    prob_up: float,
    prob_down: float,
    ask_up: float | None,
    ask_down: float | None,
    spread_up: float | None,
    spread_down: float | None,
    time_remaining: int,
    config: StrategyConfig | None = None,
    traded_slugs: set[str] | None = None,
    current_slug: str = "",
) -> Signal:
    """
    Estratégia 4 — Hi-Conf Snipe.
    traded_slugs deve ser o conjunto exclusivo do Hi-Conf Snipe
    (separado do conjunto do Momentum Hold no TradingEngine).
    """
    cfg = config or StrategyConfig()

    if traded_slugs and current_slug in traded_slugs:
        return Signal(action=TradeAction.NO_SIGNAL,
                      reason=f"[Snipe] Slug {current_slug} ja operado",
                      strategy="hiconf_snipe")

    if time_remaining > cfg.snipe_window_seconds:
        return Signal(action=TradeAction.NO_SIGNAL,
                      reason=f"[Snipe] Faltam {time_remaining}s > {cfg.snipe_window_seconds}s",
                      strategy="hiconf_snipe")

    best = _find_best(
        prob_up, prob_down, ask_up, ask_down, spread_up, spread_down,
        min_prob=cfg.snipe_min_prob,
        max_prob=1.00,
        max_spread=cfg.max_spread * 2,  # aceita spread maior nos últimos segundos
    )

    if best is None:
        return Signal(action=TradeAction.NO_SIGNAL,
                      reason=f"[Snipe] Nenhum lado >= {cfg.snipe_min_prob} "
                             f"(UP={prob_up:.2f} DOWN={prob_down:.2f})",
                      strategy="hiconf_snipe")

    side, prob, ask = best
    return Signal(
        action=TradeAction.BUY,
        side=side,
        probability=prob,
        best_ask=ask,
        reason=f"[Snipe] Entrada {side.value} @ {ask:.2f} prob={prob:.2f} "
               f"com {time_remaining}s restantes",
        strategy="hiconf_snipe",
    )


def evaluate_entry(
    prob_up: float,
    prob_down: float,
    ask_up: float | None,
    ask_down: float | None,
    spread_up: float | None,
    spread_down: float | None,
    time_remaining: int,
    config: StrategyConfig | None = None,
    traded_slugs: set[str] | None = None,
    current_slug: str = "",
) -> Signal:
    """Compatibilidade com código legado — chama apenas Momentum Hold."""
    return evaluate_momentum_entry(
        prob_up, prob_down, ask_up, ask_down, spread_up, spread_down,
        time_remaining, config, traded_slugs, current_slug,
    )


def evaluate_exit(
    position: OpenPosition,
    current_prob: float,
    best_bid: float | None,
    config: StrategyConfig | None = None,
) -> Signal:
    """Saída unificada para ambas as estratégias."""
    cfg        = config or StrategyConfig()
    stop_price = best_bid if best_bid is not None else current_prob
    eff_tp     = min(cfg.take_profit, position.entry_price + cfg.take_profit_delta)

    if stop_price <= cfg.stop_loss:
        return Signal(
            action=TradeAction.STOP_LOSS,
            side=position.side,
            probability=current_prob,
            reason=f"[{position.strategy}] Stop loss: bid={stop_price:.4f} <= {cfg.stop_loss:.4f} "
                   f"(entry={position.entry_price:.4f})",
            strategy=position.strategy,
        )

    if current_prob >= eff_tp:
        return Signal(
            action=TradeAction.TAKE_PROFIT,
            side=position.side,
            probability=current_prob,
            reason=f"[{position.strategy}] Take Profit: prob={current_prob:.4f} >= {eff_tp:.4f}",
            strategy=position.strategy,
        )

    return Signal(
        action=TradeAction.HOLD,
        side=position.side,
        probability=current_prob,
        strategy=position.strategy,
    )


def calculate_shares(balance: float, entry_price: float,
                     config: StrategyConfig | None = None,
                     strategy: str = "momentum_hold") -> float:
    """
    Capital por estratégia:
      momentum_hold → 15% do saldo
      hiconf_snipe  →  8% do saldo
    """
    cfg = config or StrategyConfig()
    if entry_price <= 0:
        return 0.0
    pct = cfg.snipe_capital_pct if strategy == "hiconf_snipe" else cfg.capital_pct
    return (balance * pct) / entry_price
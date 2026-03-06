from __future__ import annotations

import logging
from datetime import datetime, timezone

import streamlit as st

from tracker import executor
from py_clob_client.clob_types import BalanceAllowanceParams

from tracker import PolymarketAPIError, collect_event_probabilities
from tracker.strategy import StrategyConfig, TradeAction, evaluate_entry, evaluate_exit
from tracker.trading import TradingEngine

# ── Parâmetros padrão (espelham strategy.py) ─────────────────────────────────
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

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.FileHandler("bot.log", encoding="utf-8"),
        logging.StreamHandler(),
    ],
)
logger = logging.getLogger(__name__)

st.set_page_config(page_title="Polymarket Real-Time Probability Tracker", layout="centered")

st.markdown(
    """
    <style>
    .main { background-color: #0f1117; color: #f5f5f5; }
    .event-card {
        background: #1a1f2b;
        border: 1px solid #2a3040;
        border-radius: 16px;
        padding: 20px;
        margin-bottom: 16px;
    }
    .muted { color: #9ba3b4; font-size: 0.9rem; }
    .trend-up { color: #2ecc71; font-weight: 700; }
    .trend-down { color: #e74c3c; font-weight: 700; }
    .countdown { color: #e74c3c; font-weight: 600; font-size: 1.1rem; }
    .auto-status {
        background: #1e3a1e;
        border: 1px solid #2ecc71;
        border-radius: 8px;
        padding: 10px;
        margin: 10px 0;
    }
    .trade-buy { color: #2ecc71; font-weight: 600; }
    .trade-stop { color: #e74c3c; font-weight: 600; }
    .trade-win { color: #f1c40f; font-weight: 600; }
    .pnl-positive { color: #2ecc71; font-size: 1.3rem; font-weight: 700; }
    .pnl-negative { color: #e74c3c; font-size: 1.3rem; font-weight: 700; }
    .strategy-momentum {
        background: #1a2a1a;
        border: 1px solid #2ecc71;
        border-radius: 8px;
        padding: 8px 12px;
        margin: 4px 0;
        font-size: 0.85rem;
    }
    .strategy-snipe {
        background: #1a1a2a;
        border: 1px solid #9b59b6;
        border-radius: 8px;
        padding: 8px 12px;
        margin: 4px 0;
        font-size: 0.85rem;
    }
    </style>
    """,
    unsafe_allow_html=True,
)

st.title("🤖 BTC 15min Auto-Trader")


# ========== FUNÇÕES AUXILIARES ==========
def extract_timestamp_from_slug(slug: str) -> int | None:
    try:
        parts = slug.split('-')
        timestamp = int(parts[-1])
        return timestamp
    except (IndexError, ValueError):
        return None


def generate_next_slug(current_slug: str, interval_seconds: int = 900) -> str:
    timestamp = extract_timestamp_from_slug(current_slug)
    if timestamp is None:
        return current_slug
    next_timestamp = timestamp + interval_seconds
    parts = current_slug.split('-')
    parts[-1] = str(next_timestamp)
    return '-'.join(parts)


def get_time_until_next_period(current_timestamp: int, interval_seconds: int = 900) -> int:
    period_end = current_timestamp + interval_seconds
    now = int(datetime.now(timezone.utc).timestamp())
    return max(0, period_end - now)


def should_update_slug(current_slug: str) -> bool:
    timestamp = extract_timestamp_from_slug(current_slug)
    if timestamp is None:
        return False
    return get_time_until_next_period(timestamp) <= 5


def _signal_html(signal, strategy_label: str) -> str:
    """Gera HTML do sinal para uma estratégia."""
    if signal is None:
        return ""

    action    = signal.action
    side_str  = signal.side.value if signal.side else "—"
    prob_str  = f"{signal.probability:.4f}" if signal.probability is not None else "—"
    css_class = "strategy-momentum" if "momentum" in strategy_label.lower() else "strategy-snipe"

    if action == TradeAction.BUY:
        icon, span_class, text = "🟢", "trade-buy",  f"COMPRA: {side_str} @ {prob_str}"
    elif action == TradeAction.STOP_LOSS:
        icon, span_class, text = "🔴", "trade-stop", f"STOP LOSS: {side_str} @ {prob_str}"
    elif action == TradeAction.TAKE_PROFIT:
        icon, span_class, text = "💰", "trade-buy",  f"TAKE PROFIT: {side_str} @ {prob_str}"
    elif action == TradeAction.RESOLVE_WIN:
        icon, span_class, text = "🏆", "trade-win",  "Resolvido a favor"
    elif action == TradeAction.RESOLVE_LOSS:
        icon, span_class, text = "💀", "trade-stop", "Resolvido contra"
    elif action == TradeAction.HOLD:
        icon, span_class, text = "📍", "",           f"Aguardando: {side_str} @ {prob_str}"
    else:
        return ""

    span = f"<span class='{span_class}'>{text}</span>" if span_class else text

    return f"""
    <div class="{css_class}">
        <b>{strategy_label}</b> {icon} {span}
    </div>"""


# ========== INICIALIZAÇÃO ==========
for key, default in [
    ("history",            {}),
    ("auto_mode_enabled",  False),
    ("trading_enabled",    False),
    ("live_trading",       False),
    ("engine",             None),
    ("trade_log",          []),
]:
    if key not in st.session_state:
        st.session_state[key] = default

if "base_slug" not in st.session_state:
    try:
        from tracker.slug_manager import SlugManager as _SM
        st.session_state.base_slug = _SM().get_current_slug()
    except Exception:
        st.session_state.base_slug = "btc-updown-15m-1770999900"

params = BalanceAllowanceParams(signature_type=1, asset_type="COLLATERAL")
client = executor.get_client()
balanceAcc = 0.0
try:
    balance_data = client.get_balance_allowance(params)
    raw_balance  = float(balance_data.get('balance', 0) or 0)
    balanceAcc   = raw_balance / 1_000_000
except Exception as exc:
    logger.warning("Falha ao obter balance_allowance no dashboard: %s", exc)
    try:
        st.warning(f"Falha ao obter saldo via API: {exc}")
    except Exception:
        pass


def _get_engine() -> TradingEngine:
    if st.session_state.engine is None:
        cfg = StrategyConfig(
            entry_min=st.session_state.get("cfg_entry_min",          MIN_ENTRY),
            entry_max=st.session_state.get("cfg_entry_max",          MAX_ENTRY),
            stop_loss=st.session_state.get("cfg_stop_loss",          STOP_LOSS),
            take_profit=1.00,
            take_profit_delta=st.session_state.get("cfg_take_profit_delta", TAKE_PROFIT_DELTA),
            capital_pct=st.session_state.get("cfg_capital_pct",      CAPITAL_PCT),
            entry_window_seconds=st.session_state.get("cfg_entry_window", ENTRY_WINDOW),
            stop_loss_confirmation_ticks=st.session_state.get(
                "cfg_stop_loss_conf_ticks", StrategyConfig().stop_loss_confirmation_ticks),
            chain_wait_seconds=st.session_state.get(
                "cfg_chain_wait", StrategyConfig().chain_wait_seconds),
            # Hi-Conf Snipe
            snipe_min_prob=st.session_state.get("cfg_snipe_min_prob",    SNIPE_MIN_PROB),
            snipe_window_seconds=st.session_state.get("cfg_snipe_window", SNIPE_WINDOW),
            snipe_capital_pct=st.session_state.get("cfg_snipe_capital",  SNIPE_CAPITAL_PCT),
        )

        balance = 0.0 if st.session_state.live_trading else st.session_state.get(
            "cfg_initial_balance", balanceAcc)

        def _on_trade(record):
            st.session_state.trade_log.append({
                "time":     datetime.now(timezone.utc).strftime("%H:%M:%S"),
                "slug":     record.slug,
                "strategy": record.strategy,
                "side":     record.side.value,
                "action":   record.action.value,
                "entry":    record.entry_price,
                "exit":     record.exit_price,
                "shares":   round(record.shares, 4),
                "pnl":      round(record.pnl, 4) if record.pnl else None,
                "reason":   record.reason,
            })

        st.session_state.engine = TradingEngine(
            config=cfg, initial_balance=balance, on_trade=_on_trade,
            live=st.session_state.live_trading,
        )

        if st.session_state.live_trading:
            from tracker.executor import ensure_allowance
            ensure_allowance()

    return st.session_state.engine


# ========== SIDEBAR ==========
with st.sidebar:
    st.subheader("⚙️ Configuração")

    input_slug = st.text_input(
        "Slug inicial (para ligar o bot)",
        value=st.session_state.base_slug,
        help="Cole o slug do mercado ativo atual.",
    )

    col1, col2 = st.columns(2)
    with col1:
        if st.button("🚀 Ligar Bot", type="primary", use_container_width=True):
            st.session_state.auto_mode_enabled = True
            st.session_state.base_slug = input_slug
            st.rerun()
    with col2:
        if st.button("⏸️ Pausar", use_container_width=True):
            st.session_state.auto_mode_enabled = False
            st.rerun()

    st.markdown("---")

    if st.session_state.auto_mode_enabled:
        st.markdown("""
        <div class="auto-status">
            <b>🟢 BOT ATIVO</b><br/>
            <small>Atualizando automaticamente</small>
        </div>
        """, unsafe_allow_html=True)
    else:
        st.info("⚪ Bot pausado. Clique em 'Ligar Bot' para começar.")

    st.markdown("---")
    use_mid = st.toggle("Use mid-price (recommended)", value=True)

    # ── Trading ──────────────────────────────────────────────────────────────
    st.subheader("💰 Trading")

    trading_on = st.toggle("Ativar execução de trades", value=st.session_state.trading_enabled)
    st.session_state.trading_enabled = trading_on

    if trading_on:
        live_on = st.toggle(
            "🔴 EXECUÇÃO REAL (Polymarket)",
            value=st.session_state.live_trading,
            help="Quando ativado, ordens reais serão enviadas à Polymarket via CLOB API.",
        )
        if live_on != st.session_state.live_trading:
            st.session_state.live_trading = live_on
            st.session_state.engine = None

        if live_on:
            st.warning("⚠️ Modo REAL ativo — ordens serão executadas com dinheiro real!")
            from tracker.executor import check_connection, ensure_allowance
            conn = check_connection()
            if conn["ok"]:
                st.success(f"✅ Conectado: `{conn['address']}`")
                ensure_allowance()
            else:
                st.error(f"❌ Falha na conexão: {conn.get('error', 'desconhecido')}")

        with st.expander("Parâmetros da estratégia", expanded=False):

            st.markdown("**📈 Momentum Hold**")
            st.session_state.cfg_entry_min = st.number_input(
                "Entrada mín", value=MIN_ENTRY, step=0.01, format="%.2f")
            st.session_state.cfg_entry_max = st.number_input(
                "Entrada máx", value=MAX_ENTRY, step=0.01, format="%.2f")
            st.session_state.cfg_stop_loss = st.number_input(
                "Stop loss (0 = desativado)", value=STOP_LOSS, step=0.01, format="%.2f")
            st.session_state.cfg_take_profit_delta = st.number_input(
                "Take profit delta", value=TAKE_PROFIT_DELTA, step=0.01, format="%.2f",
                help="TP efetivo = entry + delta")
            st.session_state.cfg_capital_pct = st.number_input(
                "% capital (Momentum)", value=CAPITAL_PCT, step=0.01, format="%.2f")
            st.session_state.cfg_entry_window = st.number_input(
                "Janela de entrada (s)", value=ENTRY_WINDOW, step=5)

            st.markdown("**🎯 Hi-Conf Snipe**")
            st.session_state.cfg_snipe_min_prob = st.number_input(
                "Prob mínima Snipe", value=SNIPE_MIN_PROB, step=0.01, format="%.2f",
                help="Entra apenas quando prob >= este valor")
            st.session_state.cfg_snipe_window = st.number_input(
                "Janela Snipe (s)", value=SNIPE_WINDOW, step=5,
                help="Só ativa nos últimos N segundos do slot")
            st.session_state.cfg_snipe_capital = st.number_input(
                "% capital (Snipe)", value=SNIPE_CAPITAL_PCT, step=0.01, format="%.2f")

            st.markdown("**⚙️ Geral**")
            st.session_state.cfg_stop_loss_conf_ticks = st.number_input(
                "Ticks para confirmar stop loss",
                value=StrategyConfig().stop_loss_confirmation_ticks,
                step=1, min_value=1, format="%d")
            st.session_state.cfg_chain_wait = st.number_input(
                "Aguardar bloco (s) antes do SELL",
                value=StrategyConfig().chain_wait_seconds,
                step=1, min_value=0, format="%d")

            default_balance = balanceAcc
            new_balance = st.number_input(
                "Saldo inicial ($)" + (" ⚠️ USE SEU SALDO REAL" if live_on else ""),
                value=st.session_state.get("cfg_initial_balance", default_balance),
                step=1.0, format="%.2f",
            )
            if new_balance != st.session_state.get("cfg_initial_balance"):
                st.session_state.cfg_initial_balance = new_balance
                st.session_state.engine = None

            # Reset automático se config mudou
            curr_cfg = {
                "entry_min":             st.session_state.cfg_entry_min,
                "entry_max":             st.session_state.cfg_entry_max,
                "stop_loss":             st.session_state.cfg_stop_loss,
                "take_profit_delta":     st.session_state.get("cfg_take_profit_delta"),
                "capital_pct":           st.session_state.cfg_capital_pct,
                "entry_window":          st.session_state.cfg_entry_window,
                "stop_loss_conf_ticks":  st.session_state.cfg_stop_loss_conf_ticks,
                "chain_wait":            st.session_state.cfg_chain_wait,
                "snipe_min_prob":        st.session_state.cfg_snipe_min_prob,
                "snipe_window":          st.session_state.cfg_snipe_window,
                "snipe_capital":         st.session_state.cfg_snipe_capital,
            }
            if curr_cfg != st.session_state.get("last_cfg", {}):
                st.session_state.engine = None
                st.session_state.last_cfg = curr_cfg

            if st.button("♻️ Resetar engine", use_container_width=True):
                st.session_state.engine = None
                st.session_state.trade_log = []
                st.rerun()

    st.markdown("---")

    if st.session_state.auto_mode_enabled:
        st.subheader("📊 Informações")
        current_slug = st.session_state.base_slug
        timestamp    = extract_timestamp_from_slug(current_slug)
        if timestamp:
            time_remaining = get_time_until_next_period(timestamp)
            minutes = time_remaining // 60
            seconds = time_remaining % 60
            st.metric("Tempo restante", f"{minutes}min {seconds}s")
            next_slug = generate_next_slug(current_slug)
            st.caption(f"**Próximo:** `{next_slug}`")


# ========== RENDERIZAÇÃO PRINCIPAL ==========
def render_live_probabilities() -> None:
    if not st.session_state.auto_mode_enabled:
        st.info("⚪ Bot pausado. Configure o slug inicial e clique em 'Ligar Bot'.")
        return

    try:
        from tracker.slug_manager import SlugManager as _SM
        correct_slug = _SM().get_current_slug()
    except Exception:
        correct_slug = generate_next_slug(st.session_state.base_slug)

    if correct_slug != st.session_state.base_slug:
        st.session_state.base_slug = correct_slug
        st.toast("🔄 Novo período! Slug atualizado.", icon="✅")
    slug = correct_slug

    try:
        data = collect_event_probabilities(slug)
    except PolymarketAPIError as exc:
        st.error(f"❌ Erro ao buscar dados: {exc}")
        st.warning("💡 Verifique se o slug está correto e o mercado está ativo.")
        return

    labels = data["labels"]
    probs  = data["mid_probabilities"] if use_mid else data["direct_probabilities"]
    p0     = probs[0] if probs[0] is not None else 0.0
    p1     = probs[1] if probs[1] is not None else 0.0

    timestamp      = extract_timestamp_from_slug(slug)
    time_remaining = 0
    countdown_html = ""
    if timestamp:
        time_remaining = get_time_until_next_period(timestamp)
        minutes = time_remaining // 60
        seconds = time_remaining % 60
        countdown_html = f"""
        <div class="countdown">
            ⏱️ Janela fecha em: {minutes}min {seconds}s
        </div>
        """

    # ── Trading Engine ────────────────────────────────────────────────────────
    trade_signal_html = ""
    if st.session_state.trading_enabled:
        engine = _get_engine()
        try:
            # tick() agora retorna dict: {"momentum_hold": Signal, "hiconf_snipe": Signal}
            signals = engine.tick(slug, time_remaining, data)

            m_signal = signals.get("momentum_hold")
            s_signal = signals.get("hiconf_snipe")

            trade_signal_html = (
                _signal_html(m_signal, "Momentum Hold") +
                _signal_html(s_signal, "Hi-Conf Snipe")
            )
        except PolymarketAPIError:
            trade_signal_html = ""

    st.markdown(
        f"""
        <div class="event-card">
          <h3 style="margin:0;">{data['event_title']}</h3>
          <div class="muted">{data['market_question']}</div>
          <div class="muted">Slug atual: <code>{slug}</code></div>
          {countdown_html}
          {trade_signal_html}
          <div class="muted">Atualizado em {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    prev = st.session_state.history.get(slug)

    col1, col2 = st.columns(2)
    with col1:
        st.subheader(labels[0])
        st.progress(min(max(p0, 0.0), 1.0))
        st.metric("Probabilidade", f"{p0 * 100:.1f}%")
    with col2:
        st.subheader(labels[1])
        st.progress(min(max(p1, 0.0), 1.0))
        st.metric("Probabilidade", f"{p1 * 100:.1f}%")

    if prev:
        d0 = p0 - prev[0]
        arrow = "⬆️" if d0 >= 0 else "⬇️"
        css_class = "trend-up" if d0 >= 0 else "trend-down"
        st.markdown(
            f"<p class='{css_class}'>Tendência (vs atualização anterior): {arrow} {d0 * 100:+.2f} p.p.</p>",
            unsafe_allow_html=True,
        )

    # ── Painel de trading ─────────────────────────────────────────────────────
    if st.session_state.trading_enabled:
        engine  = _get_engine()
        summary = engine.get_summary()

        st.markdown("---")
        st.subheader("💰 Trading")

        tc1, tc2, tc3, tc4 = st.columns(4)
        with tc1:
            st.metric("Saldo", f"${summary['balance']:.2f}")
        with tc2:
            pnl = summary['total_pnl']
            st.metric("PnL Total", f"${pnl:+.2f}")
        with tc3:
            st.metric("Win Rate", summary['win_rate'])
        with tc4:
            st.metric("Trades", str(summary['trades']))

        # Posições abertas das duas estratégias
        positions = summary.get("positions", {})
        pos_m = positions.get("momentum_hold", {})
        pos_s = positions.get("hiconf_snipe", {})

        pcol1, pcol2 = st.columns(2)
        with pcol1:
            if pos_m.get("open"):
                st.markdown(f"""
                <div class="strategy-momentum">
                    <b>📈 Momentum Hold</b><br/>
                    {pos_m['side']} @ {pos_m['entry']:.4f}<br/>
                    <small>{pos_m['slug']}</small>
                </div>""", unsafe_allow_html=True)
            else:
                st.markdown("""
                <div class="strategy-momentum">
                    <b>📈 Momentum Hold</b><br/>
                    <span style="color:#9ba3b4">Sem posição aberta</span>
                </div>""", unsafe_allow_html=True)
        with pcol2:
            if pos_s.get("open"):
                st.markdown(f"""
                <div class="strategy-snipe">
                    <b>🎯 Hi-Conf Snipe</b><br/>
                    {pos_s['side']} @ {pos_s['entry']:.4f}<br/>
                    <small>{pos_s['slug']}</small>
                </div>""", unsafe_allow_html=True)
            else:
                st.markdown("""
                <div class="strategy-snipe">
                    <b>🎯 Hi-Conf Snipe</b><br/>
                    <span style="color:#9ba3b4">Sem posição aberta</span>
                </div>""", unsafe_allow_html=True)

        if st.session_state.trade_log:
            with st.expander("📜 Log de trades", expanded=True):
                for entry in reversed(st.session_state.trade_log[-20:]):
                    action = entry["action"]
                    icon_map = {
                        "BUY":          "🟢",
                        "STOP_LOSS":    "🔴",
                        "TAKE_PROFIT":  "💰",
                        "RESOLVE_WIN":  "🏆",
                        "RESOLVE_LOSS": "💀",
                    }
                    icon     = icon_map.get(action, "⚪")
                    pnl_str  = f" | PnL: ${entry['pnl']:+.4f}" if entry.get("pnl") else ""
                    strat    = entry.get("strategy", "")
                    strat_badge = "📈" if strat == "momentum_hold" else ("🎯" if strat == "hiconf_snipe" else "")
                    price_val = entry.get("entry") or entry.get("exit")
                    price_str = f"@ {price_val:.4f}" if price_val is not None else ""
                    st.markdown(
                        f"`{entry['time']}` {strat_badge} {icon} **{action}** {entry['side']} "
                        f"{price_str}{pnl_str} — {entry['reason']}"
                    )

    with st.expander("Detalhes técnicos"):
        st.json({
            "slug":                slug,
            "timestamp":           timestamp,
            "time_remaining":      time_remaining if timestamp else None,
            "next_slug":           generate_next_slug(slug) if timestamp else None,
            "direct_probabilities": data["direct_probabilities"],
            "mid_probabilities":   data["mid_probabilities"],
            "snapshots":           [snapshot.__dict__ for snapshot in data["snapshots"]],
        })

    st.session_state.history[slug] = (p0, p1)


# ========== AUTO-REFRESH ==========
if hasattr(st, "fragment"):
    @st.fragment(run_every="1s")
    def live_panel() -> None:
        render_live_probabilities()

    live_panel()
else:
    st.warning("Sua versão do Streamlit não suporta atualização parcial automática.")
    render_live_probabilities()

# ========== API LOGS ==========
import os
if os.path.exists("bot.log"):
    with st.expander("📡 Logs da API (bot.log)", expanded=False):
        with open("bot.log", encoding="utf-8") as f:
            lines = f.readlines()
        last_lines = lines[-50:] if len(lines) > 50 else lines
        st.code("".join(last_lines), language="log")
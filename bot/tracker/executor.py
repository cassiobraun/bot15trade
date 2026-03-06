from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any

from dotenv import load_dotenv
from py_clob_client.client import ClobClient
from py_clob_client.clob_types import MarketOrderArgs, OrderArgs, OrderType
from py_clob_client.clob_types import ApiCreds
from py_clob_client.order_builder.constants import BUY, SELL

load_dotenv()

logger = logging.getLogger(__name__)

CLOB_HOST = "https://clob.polymarket.com"
CHAIN_ID = 137

@dataclass
class OrderResult:
    success: bool
    order_id: str | None = None
    filled_price: float | None = None
    filled_size: float | None = None
    raw: dict[str, Any] | None = None
    error: str | None = None


def _build_client() -> ClobClient:
    key = os.getenv("PRIVATE_KEY", "")
    funder = os.getenv("POLYMARKET_FUNDER", "")

    if not key:
        raise RuntimeError("PRIVATE_KEY ausente no .env")

    if funder:
        # Conta Magic Link / Google — funder é o proxy address que detém os fundos
        logger.info("Criando client com signature_type=1 funder=%s", funder)
        client = ClobClient(
            CLOB_HOST,
            key=key,
            chain_id=CHAIN_ID,
            signature_type=1,
            funder=funder,
        )
    else:
        # Conta EOA padrão
        logger.info("Criando client EOA (sem funder)")
        client = ClobClient(
            CLOB_HOST,
            key=key,
            chain_id=CHAIN_ID,
        )

    client.set_api_creds(client.create_or_derive_api_creds())
    logger.info("Client CLOB criado: address=%s funder=%s sig_type=%s",
                client.get_address(),
                getattr(client, 'funder', 'N/A'),
                getattr(client, 'signature_type', 'N/A'))
    return client


_client: ClobClient | None = None


def get_client() -> ClobClient:
    global _client
    if _client is None:
        _client = _build_client()
    return _client


def reset_client() -> None:
    global _client
    _client = None


def check_connection() -> dict[str, Any]:
    try:
        client = get_client()
        ok = client.get_ok()
        addr = client.get_address()
        logger.info("check_connection: ok=%s addr=%s", ok, addr)
        return {"ok": ok, "address": addr}
    except Exception as exc:
        logger.error("check_connection falhou: %s", exc)
        return {"ok": False, "error": str(exc)}


def place_limit_buy(token_id: str, price: float, size: float) -> OrderResult:
    from tracker.service import calculate_probability
    client = get_client()
    logger.info(">>> place_limit_buy token=%s price=%.4f size=%.2f", token_id, price, size)
    try:
        # Busca o ask atual para garantir liquidez — usa o maior entre price e best_ask
        # + slippage de 0.02 para absorver movimento de preço entre fetch e execução.
        # Sem slippage: bot busca ask=0.65, mercado move para 0.66 → status=live → rejeita.
        # Com slippage: bot paga até 0.67 → garante preenchimento.
        # Custo máximo do slippage: $0.02/share — vale para não perder a entrada inteira.
        SLIPPAGE = 0.02
        try:
            snap = calculate_probability(token_id)
            if snap.best_ask is not None:
                ask_com_slippage = round(snap.best_ask + SLIPPAGE, 2)
                if ask_com_slippage > price:
                    logger.info("Ajustando BUY price: %.4f → %.4f (ask=%.4f + slippage=%.2f)",
                                price, ask_com_slippage, snap.best_ask, SLIPPAGE)
                    price = ask_com_slippage
        except Exception as e:
            logger.warning("Falha ao buscar ask real, usando price original: %s", e)

        # Garante que price não ultrapasse 0.99 (teto da Polymarket)
        price = min(price, 0.99)

        # Polymarket: size com 2 decimais, price máx 2 decimais
        import math
        size  = math.floor(size * 100) / 100  # 2 decimais — evita resíduos presos
        price = round(price, 2)
        logger.info("BUY final: price=%.2f size=%.2f", price, size)

        order_args = OrderArgs(
            token_id=token_id,
            price=price,
            size=size,
            side=BUY,
        )
        signed_order = client.create_order(order_args)
        logger.info("Ordem assinada: %s", signed_order)
        # GTC = Good Till Cancelled — aceita preenchimento parcial imediato.
        # FOK rejeitava com 400 quando não havia liquidez suficiente para 100%.
        resp = client.post_order(signed_order, OrderType.GTC)
        logger.info("LIMIT BUY resposta: %s", resp)

        success   = resp.get("success", False) if isinstance(resp, dict) else False
        error_msg = resp.get("errorMsg", "") if isinstance(resp, dict) else ""
        order_id  = resp.get("orderID") or resp.get("id") if isinstance(resp, dict) else None
        status    = resp.get("status", "") if isinstance(resp, dict) else ""

        if error_msg:
            logger.warning("LIMIT BUY errorMsg: %s", error_msg)

        # filled_size = shares realmente recebidas (takingAmount = campo real da API)
        filled_size = 0.0
        if isinstance(resp, dict):
            raw_filled = (resp.get("takingAmount") or resp.get("filledSize")
                          or resp.get("filled_size"))
            if raw_filled is not None:
                try:
                    filled_size = float(raw_filled)
                except (TypeError, ValueError):
                    pass
        logger.info("BUY filled_size real: %.4f (pedido: %.2f)", filled_size, size)

        # status=live com GTC: parcialmente preenchida ou sem liquidez.
        # Cancela o restante e decide pelo filled_size.
        if status == "live":
            logger.info("BUY live — cancelando restante %s...", order_id)
            try:
                client.cancel(order_id)
                logger.info("Restante cancelado: %s", order_id)
            except Exception as ce:
                logger.warning("Falha ao cancelar restante: %s", ce)
            if filled_size <= 0:
                logger.warning("BUY live sem preenchimento — sem liquidez @ %.2f", price)
                return OrderResult(success=False, order_id=order_id,
                                   raw=resp if isinstance(resp, dict) else {"raw": str(resp)},
                                   error="Sem liquidez no preco solicitado.")
            logger.info("BUY parcial aceito: %.4f shares", filled_size)

        return OrderResult(
            success=bool(success) or (filled_size > 0),
            order_id=order_id,
            filled_price=price,
            filled_size=filled_size if filled_size > 0 else float(size),
            raw=resp if isinstance(resp, dict) else {"raw": str(resp)},
            error=error_msg or None,
        )
    except Exception as exc:
        logger.error("LIMIT BUY excecao: %s", exc, exc_info=True)
        return OrderResult(success=False, error=str(exc))


def place_market_sell(token_id: str, size: float) -> OrderResult:
    """
    Vende usando limit order GTC no best_bid atual.
    Market sell (FOK) nao funciona para contas Magic Link/proxy na Polymarket.
    Limit sell no bid e equivalente e funciona corretamente.
    """
    from tracker.service import calculate_probability

    client = get_client()
    logger.info(">>> place_market_sell (via limit) token=%s size=%.2f", token_id, size)
    # if requested size is zero or negative, bail early to avoid API errors
    if size is None or size <= 0:
        logger.warning("place_market_sell chamado com tamanho invalido: %s", size)
        return OrderResult(success=False, error="invalid_size")

    # Garante allowance COLLATERAL (USDC)
    try:
        ensure_allowance()
    except Exception as e:
        logger.warning("Falha ao garantir allowance COLLATERAL: %s", e)

    # Garante allowance CONDITIONAL para o token específico.
    # Sem isso a API retorna "not enough balance / allowance" no SELL.
    try:
        from py_clob_client.clob_types import BalanceAllowanceParams as _BAP
        _p = _BAP(signature_type=1, asset_type="CONDITIONAL", token_id=token_id)
        _r = client.update_balance_allowance(_p)
        logger.info("update_balance_allowance CONDITIONAL token=%s -> %s", token_id, _r)
    except Exception as e:
        logger.warning("update_balance_allowance CONDITIONAL falhou (continua): %s", e)

    # se possível, limita o tamanho ao saldo/allowance real do token para evitar erros
    # "not enough balance / allowance".
    try:
        from py_clob_client.clob_types import BalanceAllowanceParams

        params_tok = BalanceAllowanceParams(
            signature_type=1,
            asset_type="CONDITIONAL",
            token_id=token_id,
        )
        bal_tok = client.get_balance_allowance(params_tok)
        logger.info("conditional balance/allowance for %s -> %s", token_id, bal_tok)

        # update_balance_allowance CONDITIONAL com token_id retorna 400 na Polymarket
        # — não chamar, apenas verifica o saldo via get_balance_allowance acima.

        # API returns raw integer amounts; convert to 'shares' by dividing
        # by the same decimals used for USDC (1e6).  This mirrors
        # TradingEngine.USDC_DECIMALS.
        DECIMALS = 1_000_000
        token_balance = float(bal_tok.get("balance", 0) or 0) / DECIMALS
        # allowances map may contain multiple entries, take max
        allowances = bal_tok.get("allowances", {}) or {}
        # convert allowances to float also scaled
        token_allowance = 0.0
        for v in allowances.values():
            try:
                token_allowance = max(token_allowance, float(v) / DECIMALS)
            except Exception:
                pass
        max_size = min(token_balance, token_allowance) if token_allowance > 0 else token_balance

        if token_balance <= 0:
            logger.warning("token_balance=0 (blockchain delay?) — usando size original: %.4f", size)
        elif max_size < size:
            logger.warning(
                "Saldo/allowance token (%.6f/%.6f) menor que tamanho pedido (%.6f), ajustando",
                token_balance,
                token_allowance,
                size,
            )
            size = max_size

        if size <= 0:
            logger.error("Size zerado após ajuste — SELL abortado.")
            return OrderResult(success=False, error="size_zero_after_allowance_check")
    except Exception as e:
        logger.warning(
            "Falha ao buscar token balance/allowance antes do SELL, usando size original: %s",
            e,
        )

    try:
        # Busca o best_bid atual para usar como preco do limit sell
        try:
            snap = calculate_probability(token_id)
            bid_price = snap.best_bid
            if bid_price is None:
                bid_price = round((snap.mid_price_probability or 0.5) - 0.01, 2)
            logger.info("Best bid atual para sell: %.4f", bid_price)
        except Exception as e:
            logger.warning("Falha ao buscar bid, usando 0.50 como fallback: %s", e)
            bid_price = 0.50

        # Vende 0.02 abaixo do bid para garantir execução imediata
        bid_price = round(bid_price - 0.02, 2)
        bid_price = max(0.01, min(0.99, bid_price))

        # Polymarket: size inteiro, price máx 2 decimais
        import math
        size      = math.floor(size * 100) / 100  # 2 decimais — evita resíduos presos
        bid_price = round(bid_price, 2)
        logger.info("SELL final: price=%.2f size=%d (aggressive)", bid_price, size)

        order_args = OrderArgs(
            token_id=token_id,
            price=bid_price,
            size=size,
            side=SELL,
        )
        signed_order = client.create_order(order_args)
        logger.info("Limit SELL assinada @ %.4f", bid_price)

        resp = client.post_order(signed_order, OrderType.GTC)
        logger.info("LIMIT SELL resposta: %s", resp)

        success = resp.get("success", False) if isinstance(resp, dict) else False
        error_msg = resp.get("errorMsg", "") if isinstance(resp, dict) else ""
        order_id = resp.get("orderID") or resp.get("id") if isinstance(resp, dict) else None
        status = resp.get("status", "") if isinstance(resp, dict) else ""

        if error_msg:
            logger.warning("LIMIT SELL errorMsg: %s", error_msg)

        logger.info("LIMIT SELL status=%s order_id=%s", status, order_id)

        if status == "live":
            logger.warning("LIMIT SELL ficou 'live' (sem comprador). Cancelando %s...", order_id)
            try:
                client.cancel(order_id)
                logger.info("SELL live cancelada: %s", order_id)
            except Exception as ce:
                logger.warning("Falha ao cancelar SELL live: %s", ce)
            return OrderResult(success=False, order_id=order_id,
                               error="SELL nao preenchida (status=live)")

        # tenta inferir preenchimento parcial
        filled_size = size
        if isinstance(resp, dict):
            filled_size = resp.get("filledSize") or resp.get("filled_size") or filled_size

        return OrderResult(
            success=bool(success) or bool(order_id),
            order_id=order_id,
            filled_price=bid_price,
            filled_size=filled_size,
            raw=resp if isinstance(resp, dict) else {"raw": str(resp)},
            error=error_msg or None,
        )
    except Exception as exc:
        logger.error("LIMIT SELL excecao: %s", exc, exc_info=True)
        return OrderResult(success=False, error=str(exc))
def cancel_all_orders() -> dict[str, Any] | None:
    client = get_client()
    try:
        resp = client.cancel_all()
        logger.info("CANCEL ALL -> %s", resp)
        return resp
    except Exception as exc:
        logger.error("CANCEL ALL falhou: %s", exc)
        return None


def ensure_allowance() -> bool:
    from py_clob_client.clob_types import BalanceAllowanceParams
    client = get_client()
    try:
        sig_type = 1  # conta via google/magic link

        # COLLATERAL: permite comprar (gastar USDC)
        params_collateral = BalanceAllowanceParams(
            signature_type=sig_type,
            asset_type="COLLATERAL"
        )
        resp_c = client.update_balance_allowance(params_collateral)
        logger.info("update_balance_allowance COLLATERAL -> %s", resp_c)

        # CONDITIONAL sem token_id especifico nao funciona na Polymarket
        # (requer token_id valido ou deixa passar — nao retorna erro aqui)
        logger.info("update_balance_allowance CONDITIONAL skipped (requires token_id)")

        return True
    except Exception as exc:
        logger.warning("ensure_allowance falhou: %s", exc)
        return False
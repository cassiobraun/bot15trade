"""
debug_sell.py
=============
Inspeciona exatamente o que está sendo enviado na ordem de sell.
Roda com um token_id de uma posição aberta real.

Uso:
    python debug_sell.py <token_id> <shares>

Exemplo:
    python debug_sell.py 53586488695... 12.27
"""

import os
import sys
import json
import logging
from dotenv import load_dotenv
from py_clob_client.client import ClobClient
from py_clob_client.clob_types import OrderArgs, OrderType
from py_clob_client.order_builder.constants import BUY, SELL

load_dotenv()
logging.basicConfig(level=logging.DEBUG)

def main():
    token_id = sys.argv[1] if len(sys.argv) > 1 else input("token_id: ").strip()
    size = float(sys.argv[2]) if len(sys.argv) > 2 else float(input("shares: ").strip())

    key    = os.getenv("PRIVATE_KEY", "")
    funder = os.getenv("POLYMARKET_FUNDER", "")

    print(f"\n=== CONFIG ===")
    print(f"PRIVATE_KEY: {key[:6]}...{key[-4:] if len(key) > 10 else '???'}")
    print(f"FUNDER:      {funder}")
    print(f"token_id:    {token_id[:20]}...")
    print(f"size:        {size}")

    # Cria cliente igual ao bot
    client = ClobClient(
        host="https://clob.polymarket.com",
        chain_id=137,
        key=key,
        signature_type=1,
        funder=funder,
    )
    client.set_api_creds(client.create_or_derive_api_creds())

    print(f"\n=== CLIENT ===")
    print(f"address:        {client.get_address()}")
    print(f"funder:         {getattr(client, 'funder', 'N/A')}")
    print(f"signature_type: {getattr(client, 'signature_type', 'N/A')}")

    # Verifica saldo/allowance dos tokens CONDITIONAL
    print(f"\n=== BALANCE/ALLOWANCE ===")
    try:
        from py_clob_client.clob_types import BalanceAllowanceParams
        
        # COLLATERAL
        p_col = BalanceAllowanceParams(signature_type=1, asset_type="COLLATERAL")
        b_col = client.get_balance_allowance(p_col)
        print(f"COLLATERAL balance:   {b_col}")
        
        # CONDITIONAL sem token_id
        p_cond = BalanceAllowanceParams(signature_type=1, asset_type="CONDITIONAL")
        b_cond = client.get_balance_allowance(p_cond)
        print(f"CONDITIONAL (geral):  {b_cond}")

        # CONDITIONAL com token_id específico
        p_tok = BalanceAllowanceParams(signature_type=1, asset_type="CONDITIONAL", token_id=token_id)
        b_tok = client.get_balance_allowance(p_tok)
        print(f"CONDITIONAL (token):  {b_tok}")

    except Exception as e:
        print(f"Erro ao buscar balance: {e}")

    # Verifica posições abertas via API REST
    print(f"\n=== POSIÇÕES ABERTAS (API) ===")
    try:
        import httpx
        creds = client.get_api_creds() if hasattr(client, 'get_api_creds') else None
        addr = client.get_address()
        resp = httpx.get(
            f"https://data-api.polymarket.com/positions?user={funder or addr}&sizeThreshold=0",
            timeout=10
        )
        positions = resp.json()
        if isinstance(positions, list):
            for p in positions[:5]:
                print(f"  asset={p.get('asset','?')[:20]}... size={p.get('size','?')} outcome={p.get('outcome','?')}")
        else:
            print(f"  {positions}")
    except Exception as e:
        print(f"Erro ao buscar posições: {e}")

    # Tenta criar a ordem de sell sem postar — só inspeciona
    print(f"\n=== ORDEM SELL (inspecção) ===")
    try:
        bid_price = 0.50  # preço genérico para teste

        order_args = OrderArgs(
            token_id=token_id,
            price=bid_price,
            size=size,
            side=SELL,
        )
        signed = client.create_order(order_args)
        
        # Inspeciona o objeto da ordem
        order_obj = signed.order
        print(f"Order type: {type(order_obj)}")
        
        if hasattr(order_obj, '__dict__'):
            for k, v in order_obj.__dict__.items():
                print(f"  {k}: {v}")
        
        print(f"\nSignature: {signed.signature[:20]}...")
        
        # Verifica o maker/taker address
        if hasattr(order_obj, 'maker'):
            print(f"\nMAKER: {order_obj.maker}")
            print(f"FUNDER: {funder}")
            print(f"Match: {order_obj.maker.lower() == funder.lower() if funder else 'N/A'}")

    except Exception as e:
        print(f"Erro ao criar ordem: {e}")
        import traceback
        traceback.print_exc()

    # Tenta postar de verdade com bid baixo (0.01) para testar sem perda
    print(f"\n=== TESTE REAL (price=0.01, não vai preencher) ===")
    confirm = input("Postar ordem de teste com price=0.01? (s/n): ").strip().lower()
    if confirm == 's':
        try:
            order_args = OrderArgs(
                token_id=token_id,
                price=0.01,
                size=size,
                side=SELL,
            )
            signed = client.create_order(order_args)
            resp = client.post_order(signed, OrderType.GTC)
            print(f"Resposta: {resp}")
            
            # Cancela imediatamente
            order_id = resp.get("orderID") or resp.get("id") if isinstance(resp, dict) else None
            if order_id:
                cancel = client.cancel(order_id)
                print(f"Cancelado: {cancel}")
        except Exception as e:
            print(f"ERRO: {e}")


if __name__ == "__main__":
    main()
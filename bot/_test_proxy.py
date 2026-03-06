import logging, os
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
from dotenv import load_dotenv
load_dotenv()

from py_clob_client.client import ClobClient
from py_clob_client.clob_types import OrderArgs, OrderType
from py_clob_client.order_builder.constants import BUY
key = os.getenv("PRIVATE_KEY", "")

eoa = ClobClient("https://clob.polymarket.com", chain_id=137, key=key).get_address()
print(f"EOA: {eoa}")

print("\n=== Teste 1: sig_type=0 (EOA) sem funder ===")
try:
    c0 = ClobClient("https://clob.polymarket.com", chain_id=137, key=key)
    c0.set_api_creds(c0.create_or_derive_api_creds())
    order = c0.create_order(OrderArgs(
        token_id="34716990644446618672362152662660509550646793833643259077454419263784616744443",
        price=0.50,
        size=1.0,
        side=BUY,
    ))
    resp = c0.post_order(order, OrderType.GTC)
    print(f"Resposta: {resp}")
except Exception as e:
    print(f"Erro: {e}")

print("\n=== Teste 2: sig_type=1 (POLY_PROXY) funder=EOA ===")
try:
    c1 = ClobClient("https://clob.polymarket.com", chain_id=137, key=key, signature_type=1, funder=eoa)
    c1.set_api_creds(c1.create_or_derive_api_creds())
    order = c1.create_order(OrderArgs(
        token_id="34716990644446618672362152662660509550646793833643259077454419263784616744443",
        price=0.50,
        size=1.0,
        side=BUY,
    ))
    resp = c1.post_order(order, OrderType.GTC)
    print(f"Resposta: {resp}")
except Exception as e:
    print(f"Erro: {e}")
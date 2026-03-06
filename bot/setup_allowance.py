"""
setup_allowance.py
==================
Roda UMA VEZ para aprovar o CTF Exchange na Polygon.
Depois disso o bot consegue vender tokens sem erros de allowance.

Uso:
    python3 setup_allowance.py

Requer no .env:
    PRIVATE_KEY=0x...
    POLYMARKET_FUNDER=0x...  (endereço da sua carteira proxy/funder)
"""

import os
import time
from dotenv import load_dotenv
from web3 import Web3

load_dotenv()

# ── Contratos na Polygon ──────────────────────────────────────────────────────
# Usaremos vários RPC em fallback
POLYGON_RPCS = [
    "https://polygon-mainnet.public.blastapi.io",
    "https://rpc.ankr.com/polygon",
    "https://rpc.maticvigil.com",
    "https://1rpc.io/matic",
]
CTF_CONTRACT     = "0x4D97DCd97eC945f40cF65F87097ACe5EA0476045"  # Conditional Token Framework
CTF_EXCHANGE     = "0x4bFb41d5B3570DeFd03C39a9A4D8dE6Bd8B8982E"  # Polymarket CLOB Exchange
NEG_RISK_ADAPTER = "0xd91E80cF2E7be2e162c6513ceD06f1dD0dA35296"  # Neg Risk Adapter

# ABI mínimo — só o método que precisamos
APPROVAL_ABI = [
    {
        "inputs": [
            {"name": "operator", "type": "address"},
            {"name": "approved",  "type": "bool"}
        ],
        "name": "setApprovalForAll",
        "outputs": [],
        "stateMutability": "nonpayable",
        "type": "function"
    },
    {
        "inputs": [
            {"name": "account",  "type": "address"},
            {"name": "operator", "type": "address"}
        ],
        "name": "isApprovedForAll",
        "outputs": [{"name": "", "type": "bool"}],
        "stateMutability": "view",
        "type": "function"
    }
]

def approve_operator(w3: Web3, private_key: str, funder: str, operator: str, label: str) -> bool:
    account = w3.eth.account.from_key(private_key)
    signer  = account.address

    ctf = w3.eth.contract(address=Web3.to_checksum_address(CTF_CONTRACT), abi=APPROVAL_ABI)

    # Verifica se já está aprovado
    already = ctf.functions.isApprovedForAll(
        Web3.to_checksum_address(funder),
        Web3.to_checksum_address(operator)
    ).call()

    if already:
        print(f"  ✅ {label} já aprovado — nada a fazer.")
        return True

    print(f"  🔐 Aprovando {label}...")

    nonce = w3.eth.get_transaction_count(signer)
    gas_price = w3.eth.gas_price

    tx = ctf.functions.setApprovalForAll(
        Web3.to_checksum_address(operator), True
    ).build_transaction({
        "from":     signer,
        "nonce":    nonce,
        "gas":      120_000,
        "gasPrice": int(gas_price * 1.2),  # 20% acima para garantir inclusão
        "chainId":  137,
    })

    signed = w3.eth.account.sign_transaction(tx, private_key=private_key)
    tx_hash = w3.eth.send_raw_transaction(signed.raw_transaction)
    print(f"  📤 TX enviada: {tx_hash.hex()}")

    print(f"  ⏳ Aguardando confirmação...")
    receipt = w3.eth.wait_for_transaction_receipt(tx_hash, timeout=120)

    if receipt.status == 1:
        print(f"  ✅ {label} aprovado com sucesso! Bloco: {receipt.blockNumber}")
        return True
    else:
        print(f"  ❌ TX falhou para {label}. Receipt: {receipt}")
        return False


def main():
    private_key = os.getenv("PRIVATE_KEY", "")
    funder      = os.getenv("POLYMARKET_FUNDER", "")

    if not private_key:
        print("❌ PRIVATE_KEY não encontrado no .env")
        return
    if not funder:
        print("❌ POLYMARKET_FUNDER não encontrado no .env")
        return

    # Tenta conectar em múltiplos RPC
    w3 = None
    print(f"\n🔗 Tentando conectar à Polygon...")
    for rpc in POLYGON_RPCS:
        try:
            print(f"  Tentando {rpc}...", end=" ")
            w3_test = Web3(Web3.HTTPProvider(rpc, request_kwargs={'timeout': 5}))
            if w3_test.is_connected():
                print("✅")
                w3 = w3_test
                POLYGON_RPC = rpc
                break
            else:
                print("❌ (não conectou)")
        except Exception as e:
            print(f"❌ ({str(e)[:30]}...)")
    
    if w3 is None or not w3.is_connected():
        print("\n❌ Nenhum RPC disponível. Verifique sua conexão.")
        return

    block = w3.eth.block_number
    print(f"✅ Conectado via {POLYGON_RPC}! Bloco atual: {block}")
    print(f"👛 Funder/Proxy: {funder}\n")

    # Aprova os dois operadores necessários para a Polymarket funcionar
    ok1 = approve_operator(w3, private_key, funder, CTF_EXCHANGE,     "CTF Exchange (CLOB)")
    time.sleep(2)
    ok2 = approve_operator(w3, private_key, funder, NEG_RISK_ADAPTER, "Neg Risk Adapter")

    print()
    if ok1 and ok2:
        print("🎉 Tudo aprovado! O bot agora consegue vender tokens normalmente.")
    else:
        print("⚠️  Algumas aprovações falharam. Verifique os logs acima.")


if __name__ == "__main__":
    main()
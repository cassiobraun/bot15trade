from py_clob_client.client import ClobClient
from py_clob_client.clob_types import BalanceAllowanceParams
import inspect

print("BalanceAllowanceParams fields:")
print(inspect.signature(BalanceAllowanceParams))

from tracker.executor import get_client
client = get_client()

params = BalanceAllowanceParams(
    asset_type=0,
    token_id="",
    signature_type=0,
)
try:
    result = client.get_balance_allowance(params)
    print("RESULT:", result)
except Exception as e:
    print("ERROR:", e)

params2 = BalanceAllowanceParams(
    asset_type=1,
    token_id="",
    signature_type=0,
)
try:
    result2 = client.get_balance_allowance(params2)
    print("RESULT2:", result2)
except Exception as e:
    print("ERROR2:", e)
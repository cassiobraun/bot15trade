import logging
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")

from tracker.executor import check_connection, reset_client
reset_client()
print("=== TESTE CONEXAO ===")
r = check_connection()
print("RESULT:", r)
print("=== FIM ===")
"""Create a Rs 1 PhonePe SANDBOX order (UPI QR) so the /phonepe/webhook test route receives a webhook.

Needs in .env (Developer Settings > API Keys, Test Mode ON): PHONEPE_CLIENT_ID, PHONEPE_CLIENT_SECRET,
PHONEPE_CLIENT_VERSION. Sandbox only: the URLs below are hard-coded on purpose.
Run: python scripts/phonepe_test_order.py [udf1_value]
Then open the printed link, scan the QR with any UPI app, choose "Success"/"Failure" on the page that opens.
"""
import os
import sys
import time

import httpx
from dotenv import load_dotenv

load_dotenv()
SANDBOX = "https://api-preprod.phonepe.com/apis/pg-sandbox"

creds = {k: os.getenv(f"PHONEPE_{k.upper()}") for k in ("client_id", "client_secret", "client_version")}
missing = [f"PHONEPE_{k.upper()}" for k, v in creds.items() if not v]
if missing:
    sys.exit(f"Add to .env first: {', '.join(missing)}")

token = httpx.post(
    f"{SANDBOX}/v1/oauth/token",
    data={**creds, "grant_type": "client_credentials"},
    timeout=30,
)
token.raise_for_status()
access = token.json()["access_token"]

order_id = f"test_{int(time.time())}"
resp = httpx.post(
    f"{SANDBOX}/checkout/v2/pay",
    headers={"Authorization": f"O-Bearer {access}"},
    json={
        "merchantOrderId": order_id,
        "amount": 100,  # paise = Rs 1 (PhonePe minimum)
        "expireAfter": 1200,
        "metaInfo": {"udf1": sys.argv[1] if len(sys.argv) > 1 else "test-lead"},
        "paymentFlow": {
            "type": "PG_CHECKOUT",
            "merchantUrls": {"redirectUrl": "https://www.sensationzperformingarts.com"},
            "paymentModeConfig": {"version": "V2", "enabledPaymentModes": [{"type": "UPI", "flows": ["QR"]}]},
        },
    },
    timeout=30,
)
print(resp.status_code, resp.text)
resp.raise_for_status()
print(f"\nmerchantOrderId: {order_id}\nOpen this link and pay:\n{resp.json()['redirectUrl']}")

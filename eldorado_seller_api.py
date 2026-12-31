import os
from urllib.parse import urlencode
import requests


class EldoradoSellerAPI:
    def __init__(self, bridge_url=None, bridge_secret=None, timeout=20):
        self.bridge_url = (bridge_url or os.getenv("ELDORADO_BRIDGE_URL", "")).rstrip("/")
        self.bridge_secret = (bridge_secret or os.getenv("ELDORADO_BRIDGE_SECRET", "")).strip()
        self.timeout = timeout

    def _headers(self) -> dict:
        if not self.bridge_url or not self.bridge_secret:
            raise RuntimeError("Faltan ELDORADO_BRIDGE_URL o ELDORADO_BRIDGE_SECRET en el entorno.")
        return {
            "X-Bridge-Secret": self.bridge_secret,
            "Accept": "application/json",
        }

    def test_auth(self) -> dict:
        resp = requests.get(
            f"{self.bridge_url}/status",
            headers=self._headers(),
            timeout=self.timeout,
        )
        if not resp.ok:
            raise RuntimeError(f"Worker HTTP {resp.status_code}: {resp.text[:500]}")
        return resp.json()

    def request(self, method: str, path: str, body=None):
        resp = requests.post(
            f"{self.bridge_url}/proxy",
            headers=self._headers(),
            json={
                "method": method.upper(),
                "path": path,
                "body": body,
            },
            timeout=self.timeout,
        )
        if not resp.ok:
            raise RuntimeError(
                f"Worker/Eldorado HTTP {resp.status_code} en {method.upper()} {path}: {resp.text[:500]}"
            )
        if resp.text:
            return resp.json()
        return {}

    def list_orders(self, params: dict | None = None):
        query = f"?{urlencode(params)}" if params else ""
        return self.request("GET", f"/api/v1/orders/me{query}")

    def get_order(self, order_id: str):
        return self.request("GET", f"/api/v1/orders/me/{order_id}")

    def deliver_order(self, order_id: str, payload: dict):
        return self.request("PUT", f"/api/v1/orders/me/{order_id}/deliver", body=payload)

    def list_offers(self, params: dict | None = None):
        query = f"?{urlencode(params)}" if params else ""
        return self.request("GET", f"/api/v1/offers/me{query}")

    def update_offer(self, offer_id: str, payload: dict):
        return self.request("PUT", f"/api/v1/offers/me/{offer_id}", body=payload)
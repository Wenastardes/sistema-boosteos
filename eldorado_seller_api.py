import os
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
        resp = requests.get(f"{self.bridge_url}/status", headers=self._headers(), timeout=self.timeout)
        if not resp.ok:
            raise RuntimeError(f"Worker HTTP {resp.status_code}: {resp.text[:500]}")
        return resp.json()

    def request(self, method: str, path: str, body=None):
        resp = requests.post(
            f"{self.bridge_url}/proxy",
            headers=self._headers(),
            json={"method": method.upper(), "path": path, "body": body},
            timeout=self.timeout,
        )
        resp.raise_for_status()
        if resp.text:
            return resp.json()
        return {}
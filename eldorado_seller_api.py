import os
import time
import requests


class EldoradoSellerAPI:
    def __init__(self, client_id=None, client_secret=None, base_url=None, timeout=20):
        self.client_id = (client_id or os.getenv("ELDORADO_CLIENT_ID", "")).strip()
        self.client_secret = (client_secret or os.getenv("ELDORADO_CLIENT_SECRET", "")).strip()
        self.base_url = (base_url or os.getenv("ELDORADO_BASE_URL", "https://eldorado.gg")).rstrip("/")
        self.timeout = timeout
        self._access_token = None
        self._expires_at = 0.0

    def _is_configured(self) -> bool:
        return bool(self.client_id and self.client_secret)

    def get_access_token(self, force_refresh: bool = False) -> str:
        if not self._is_configured():
            raise RuntimeError("Faltan ELDORADO_CLIENT_ID o ELDORADO_CLIENT_SECRET en el entorno.")

        now = time.time()
        if not force_refresh and self._access_token and now < (self._expires_at - 60):
            return self._access_token

        url = f"{self.base_url}/api/authentication/seller/token"
        payload = {
            "clientId": self.client_id,
            "clientSecret": self.client_secret,
        }
        resp = requests.post(url, json=payload, timeout=self.timeout)
        resp.raise_for_status()
        data = resp.json()

        token = (
            data.get("accessToken")
            or data.get("access_token")
            or data.get("token")
            or (data.get("data") or {}).get("accessToken")
        )
        if not token:
            raise RuntimeError(f"Respuesta inesperada al solicitar token: {data}")

        expires_in = int(data.get("expiresIn") or data.get("expires_in") or 900)
        self._access_token = token
        self._expires_at = time.time() + expires_in
        return self._access_token

    def request(self, method: str, path: str, **kwargs):
        token = self.get_access_token()
        headers = dict(kwargs.pop("headers", {}) or {})
        headers["Authorization"] = f"Bearer {token}"
        headers.setdefault("Accept", "application/json")

        url = path if path.startswith("http") else f"{self.base_url}{path}"
        resp = requests.request(method.upper(), url, headers=headers, timeout=self.timeout, **kwargs)

        if resp.status_code == 401:
            token = self.get_access_token(force_refresh=True)
            headers["Authorization"] = f"Bearer {token}"
            resp = requests.request(method.upper(), url, headers=headers, timeout=self.timeout, **kwargs)

        resp.raise_for_status()
        if resp.text:
            return resp.json()
        return {}

    def test_auth(self) -> dict:
        token = self.get_access_token(force_refresh=True)
        return {
            "ok": True,
            "token_preview": f"{token[:10]}...",
            "expires_in_sec": max(0, int(self._expires_at - time.time())),
        }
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

    # =========================================================================
    # ÓRDENES (Cuentas + Boosting)
    # =========================================================================
    def list_orders(self, params: dict | None = None):
        query = f"?{urlencode(params)}" if params else ""
        return self.request("GET", f"/api/v1/orders/me/seller/orders{query}")

    def get_order(self, order_id: str):
        return self.request("GET", f"/api/v1/orders/me/{order_id}")

    def deliver_order(self, order_id: str, payload: dict):
        return self.request("PUT", f"/api/v1/orders/me/{order_id}/deliver", body=payload)

    def cancel_order(self, order_id: str, payload: dict):
        return self.request("POST", f"/api/v1/orders/me/{order_id}/cancel", body=payload)

    def extend_delivery_time(self, order_id: str, payload: dict):
        return self.request("POST", f"/api/v1/orders/me/{order_id}/extend-delivery-time", body=payload)

    # =========================================================================
    # CUENTAS (AccountOfferPrivateSeller / AccountDetailsPrivate)
    # =========================================================================
    def list_offers(self, params: dict | None = None):
        query = f"?{urlencode(params)}" if params else ""
        return self.request("GET", f"/api/v1/account-management/me/offers{query}")

    def get_offer(self, offer_id: str):
        return self.request("GET", f"/api/v1/account-management/me/offers/{offer_id}")

    def create_offer(self, payload: dict):
        return self.request("POST", "/api/v1/account-management/me/offers", body=payload)

    def update_offer(self, offer_id: str, payload: dict):
        return self.request("PUT", f"/api/v1/account-management/me/offers/{offer_id}", body=payload)

    def delete_offer(self, offer_id: str):
        return self.request("DELETE", f"/api/v1/account-management/me/offers/{offer_id}")

    def update_offer_price(self, offer_id: str, payload: dict):
        return self.request("PUT", f"/api/v1/account-management/me/offers/{offer_id}/price", body=payload)

    def pause_offer(self, offer_id: str):
        return self.request("PUT", f"/api/v1/account-management/me/offers/{offer_id}/pause")

    def resume_offer(self, offer_id: str):
        return self.request("PUT", f"/api/v1/account-management/me/offers/{offer_id}/resume")

    def get_offer_secret_details(self, offer_id: str):
        return self.request("GET", f"/api/v1/account-management/me/offers/{offer_id}/secret-details")

    def add_offer_secret_details(self, offer_id: str, payload: dict):
        return self.request("POST", f"/api/v1/account-management/me/offers/{offer_id}/secret-details", body=payload)

    def update_offer_secret_details(self, offer_id: str, account_details_id: str, payload: dict):
        return self.request(
            "PUT",
            f"/api/v1/account-management/me/offers/{offer_id}/secret-details/{account_details_id}",
            body=payload,
        )

    def delete_offer_secret_details(self, offer_id: str, account_details_id: str):
        return self.request(
            "DELETE",
            f"/api/v1/account-management/me/offers/{offer_id}/secret-details/{account_details_id}",
        )

    # =========================================================================
    # BOOSTING (BoostingOfferSellerPrivate / BoostingOfferPrivate)
    # =========================================================================
    def list_boosting_requests(self, params: dict | None = None):
        query = f"?{urlencode(params)}" if params else ""
        return self.request("GET", f"/api/boostingOffers/me/boostingRequests/received{query}")

    def get_boosting_request(self, request_id: str):
        return self.request("GET", f"/api/boostingOffers/boostingRequests/{request_id}")

    def get_boosting_request_details(self, request_id: str):
        return self.request("GET", f"/api/boostingOffers/boostingRequests/{request_id}/details")

    def create_boosting_offer(self, payload: dict):
        return self.request("POST", "/api/boostingOffers", body=payload)

    def update_boosting_offer(self, offer_id: str, payload: dict):
        return self.request("PUT", f"/api/boostingOffers/{offer_id}/update", body=payload)

    def delete_boosting_offer(self, offer_id: str):
        return self.request("DELETE", f"/api/boostingOffers/{offer_id}/delete")

    def create_boosting_conversation(self, request_id: str, payload: dict | None = None):
        return self.request(
            "POST",
            f"/api/boostingOffers/boostingRequests/{request_id}/createConversationForSeller",
            body=payload,
        )
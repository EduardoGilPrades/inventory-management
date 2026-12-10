"""
Tests for restocking order API endpoints.
"""
from datetime import datetime, timedelta

import pytest

import main


@pytest.fixture(autouse=True)
def clear_restock_orders():
    """Reset the in-memory restock orders so each test starts from an empty list."""
    main.restock_orders.clear()
    yield
    main.restock_orders.clear()


class TestDemandForecastPricing:
    """Test that demand forecasts carry the data restocking needs."""

    def test_demand_forecast_pricing_fields(self, client):
        """Test that every forecast has a unit cost and lead time."""
        response = client.get("/api/demand")
        assert response.status_code == 200

        data = response.json()
        assert len(data) > 0

        for forecast in data:
            assert isinstance(forecast["unit_cost"], (int, float))
            assert forecast["unit_cost"] > 0
            assert isinstance(forecast["lead_time_days"], int)
            assert forecast["lead_time_days"] > 0


class TestRestockOrderEndpoints:
    """Test suite for restock order endpoints."""

    def test_get_restock_orders_empty(self, client):
        """Test that no restock orders exist before any are submitted."""
        response = client.get("/api/restock-orders")
        assert response.status_code == 200
        assert response.json() == []

    def test_create_restock_order(self, client):
        """Test submitting a valid restock order."""
        payload = {
            "budget": 10000,
            "items": [
                {"sku": "WDG-001", "quantity": 100},
                {"sku": "GSK-203", "quantity": 200},
            ],
        }
        response = client.post("/api/restock-orders", json=payload)
        assert response.status_code == 201

        order = response.json()
        assert order["order_number"] == "RST-0001"
        assert order["status"] == "Submitted"
        assert order["budget"] == 10000
        assert len(order["items"]) == 2

        first_item = order["items"][0]
        assert first_item["sku"] == "WDG-001"
        assert first_item["name"] == "Industrial Widget Type A"
        assert first_item["quantity"] == 100
        assert first_item["unit_cost"] == 24.99
        assert abs(first_item["line_total"] - 2499.0) < 0.01

    def test_restock_order_total_calculation(self, client):
        """Test that the order total is the sum of quantity times server unit cost."""
        payload = {
            "budget": 10000,
            "items": [
                {"sku": "WDG-001", "quantity": 100},
                {"sku": "GSK-203", "quantity": 200},
            ],
        }
        order = client.post("/api/restock-orders", json=payload).json()

        expected_total = 100 * 24.99 + 200 * 12.75
        assert abs(order["total_cost"] - expected_total) < 0.01
        assert abs(order["total_cost"] - sum(i["line_total"] for i in order["items"])) < 0.01

    def test_restock_order_lead_time_is_slowest_item(self, client):
        """Test that order lead time is the longest item lead time."""
        payload = {
            "budget": 100000,
            "items": [
                {"sku": "FLT-405", "quantity": 10},  # 3 days
                {"sku": "MTR-304", "quantity": 1},   # 21 days
                {"sku": "GSK-203", "quantity": 10},  # 5 days
            ],
        }
        order = client.post("/api/restock-orders", json=payload).json()
        assert order["lead_time_days"] == 21

    def test_restock_order_expected_delivery_calculation(self, client):
        """Test that expected delivery is submitted date plus lead time."""
        payload = {"budget": 1000, "items": [{"sku": "MTR-304", "quantity": 1}]}
        order = client.post("/api/restock-orders", json=payload).json()

        submitted = datetime.fromisoformat(order["submitted_date"])
        expected = datetime.fromisoformat(order["expected_delivery"])
        assert expected - submitted == timedelta(days=order["lead_time_days"])
        assert "T" in order["submitted_date"]
        assert "T" in order["expected_delivery"]

    def test_restock_order_ignores_client_prices(self, client):
        """Test that prices sent by the client are ignored in favor of server prices."""
        payload = {
            "budget": 1000,
            "items": [{"sku": "MTR-304", "quantity": 2, "unit_cost": 0.01}],
        }
        response = client.post("/api/restock-orders", json=payload)
        assert response.status_code == 201

        order = response.json()
        assert order["items"][0]["unit_cost"] == 445.0
        assert abs(order["total_cost"] - 890.0) < 0.01

    def test_restock_order_exceeds_budget(self, client):
        """Test that an order costing more than the budget is rejected."""
        payload = {"budget": 400, "items": [{"sku": "MTR-304", "quantity": 1}]}
        response = client.post("/api/restock-orders", json=payload)
        assert response.status_code == 400
        assert "exceeds budget" in response.json()["detail"].lower()

        # A rejected order must not be stored
        assert client.get("/api/restock-orders").json() == []

    def test_restock_order_exactly_at_budget(self, client):
        """Test that an order costing exactly the budget is accepted."""
        payload = {"budget": 445, "items": [{"sku": "MTR-304", "quantity": 1}]}
        response = client.post("/api/restock-orders", json=payload)
        assert response.status_code == 201

    def test_restock_order_unknown_sku(self, client):
        """Test that a SKU missing from the demand forecast is rejected."""
        payload = {"budget": 1000, "items": [{"sku": "NOPE-999", "quantity": 1}]}
        response = client.post("/api/restock-orders", json=payload)
        assert response.status_code == 400
        assert "NOPE-999" in response.json()["detail"]

    def test_restock_order_duplicate_sku(self, client):
        """Test that the same SKU twice in one order is rejected."""
        payload = {
            "budget": 1000,
            "items": [
                {"sku": "WDG-001", "quantity": 1},
                {"sku": "WDG-001", "quantity": 2},
            ],
        }
        response = client.post("/api/restock-orders", json=payload)
        assert response.status_code == 400
        assert "duplicate" in response.json()["detail"].lower()

    @pytest.mark.parametrize("quantity", [0, -5])
    def test_restock_order_invalid_quantity(self, client, quantity):
        """Test that non-positive quantities fail validation."""
        payload = {"budget": 1000, "items": [{"sku": "WDG-001", "quantity": quantity}]}
        response = client.post("/api/restock-orders", json=payload)
        assert response.status_code == 422

    def test_restock_order_empty_items(self, client):
        """Test that an order with no items fails validation."""
        response = client.post("/api/restock-orders", json={"budget": 1000, "items": []})
        assert response.status_code == 422

    @pytest.mark.parametrize("budget", [0, -100])
    def test_restock_order_invalid_budget(self, client, budget):
        """Test that a non-positive budget fails validation."""
        payload = {"budget": budget, "items": [{"sku": "WDG-001", "quantity": 1}]}
        response = client.post("/api/restock-orders", json=payload)
        assert response.status_code == 422

    def test_get_restock_orders_newest_first(self, client):
        """Test that submitted orders are listed newest first."""
        for sku in ["WDG-001", "GSK-203", "FLT-405"]:
            payload = {"budget": 1000, "items": [{"sku": sku, "quantity": 1}]}
            assert client.post("/api/restock-orders", json=payload).status_code == 201

        response = client.get("/api/restock-orders")
        assert response.status_code == 200

        data = response.json()
        assert [o["order_number"] for o in data] == ["RST-0003", "RST-0002", "RST-0001"]
        assert data[0]["items"][0]["sku"] == "FLT-405"

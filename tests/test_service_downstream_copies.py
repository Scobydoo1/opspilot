"""gateway and orders each ship their own package, so the downstream client that
works around the httpcore pool leak exists twice; the copies must not drift."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_gateway_and_orders_share_the_same_downstream_client():
    gateway = (ROOT / "services/gateway/gateway_svc/downstream.py").read_bytes()
    orders = (ROOT / "services/orders/orders_svc/downstream.py").read_bytes()
    assert gateway == orders


def test_both_services_call_downstream_through_it():
    for main in ("services/gateway/gateway_svc/main.py", "services/orders/orders_svc/main.py"):
        text = (ROOT / main).read_text(encoding="utf-8")
        assert "app.state.client = Downstream(" in text and "httpx.AsyncClient(" not in text, main

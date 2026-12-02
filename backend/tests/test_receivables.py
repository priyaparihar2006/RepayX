from __future__ import annotations

from fastapi.testclient import TestClient

from api.main import create_app
from automation.config import AutomationConfig
from automation.service import AutomationService


def _client(tmp_path):
    cfg = AutomationConfig(db_path=tmp_path / "receivables.sqlite3", api_keys={
        "business-a-key-000000000000000000000": ("business-a", "admin"),
        "business-b-key-000000000000000000000": ("business-b", "admin"),
    })
    automation = AutomationService(config=cfg)
    return TestClient(create_app(automation=automation))


def _auth(name="business-a"):
    return {"Authorization": f"Bearer {name}-key-000000000000000000000"}


def _row(**changes):
    value = {"row_number": 2, "customer_name": "Sharma Retail", "customer_phone": "9999999999",
             "customer_email": "accounts@example.com", "invoice_number": "INV-1001",
             "invoice_date": "2026-11-01", "due_date": "2026-11-30",
             "invoice_amount": "25000.00", "amount_paid": "5000.00", "notes": "November stock order"}
    value.update(changes)
    return value


def test_receivable_import_payments_idempotency_and_isolation(tmp_path):
    with _client(tmp_path) as client:
        headers = _auth()
        first = client.post("/api/receivables/import", headers=headers, json={"rows": [_row()]})
        assert first.status_code == 200
        assert first.json()["imported"] == 1
        listed = client.get("/api/receivables", headers=headers).json()
        invoice = listed["invoices"][0]
        assert invoice["outstanding_paise"] == 2_000_000
        duplicate = client.post("/api/receivables/import", headers=headers, json={"rows": [_row()]})
        assert duplicate.json()["imported"] == 0 and duplicate.json()["unchanged"] == 1
        conflict = client.post("/api/receivables/import", headers=headers, json={"rows": [_row(invoice_amount="26000")]})
        assert "different details" in conflict.json()["rejected"][0]["reason"]

        client.post(f"/api/receivables/{invoice['id']}/reminder", headers=headers, json={"channel": "preview"})
        client.post(f"/api/receivables/{invoice['id']}/payments", headers=headers, json={"amount": "7000", "payment_date": "2026-12-01"})
        after_partial = client.get("/api/receivables", headers=headers).json()["invoices"][0]
        assert after_partial["outstanding_paise"] == 1_300_000
        client.post(f"/api/receivables/{invoice['id']}/payments", headers=headers, json={"amount": "13000", "payment_date": "2026-12-02"})
        paid = client.get("/api/receivables", headers=headers).json()["invoices"][0]
        assert paid["payment_status"] == "Paid" and paid["outstanding_paise"] == 0
        assert client.post(f"/api/receivables/{invoice['id']}/reminder", headers=headers, json={}).status_code == 409

        other = client.get("/api/receivables", headers=_auth("business-b")).json()
        assert other["invoices"] == []


def test_receivables_multiple_invoices_opening_amount_and_reply_review(tmp_path):
    with _client(tmp_path) as client:
        headers = _auth()
        rows = [_row(), _row(row_number=3, invoice_number="INV-1002", invoice_amount="1000", amount_paid="", due_date="2026-12-30")]
        result = client.post("/api/receivables/import", headers=headers, json={"rows": rows}).json()
        assert result["imported"] == 2
        invoices = client.get("/api/receivables", headers=headers).json()["invoices"]
        assert len(invoices) == 2 and len({x["customer_id"] for x in invoices}) == 1
        one = next(x for x in invoices if x["reference"] == "INV-1001")
        claimed = client.post(f"/api/receivables/{one['id']}/reply", headers=headers, json={"message": "I already paid"}).json()
        assert claimed["intent"] == "payment_claim" and claimed["status"] == "review"
        ambiguous = client.post("/api/receivables/import", headers=headers, json={"rows": [_row(row_number=4, invoice_number="INV-1003", due_date="01/02/2026")]})
        # API requires ISO dates even when a client preview is bypassed.
        assert ambiguous.json()["rejected"]


def test_receivables_edit_send_and_automation_scoped(tmp_path):
    with _client(tmp_path) as client:
        headers_a = _auth("business-a")
        headers_b = _auth("business-b")
        client.post("/api/receivables/import", headers=headers_a, json={"rows": [_row()]})
        inv = client.get("/api/receivables", headers=headers_a).json()["invoices"][0]

        # Edit invoice details and enforce paid floor
        too_low = client.patch(f"/api/receivables/{inv['id']}", headers=headers_a, json={"invoice_amount": "1000.00"})
        assert too_low.status_code == 422
        updated = client.patch(
            f"/api/receivables/{inv['id']}",
            headers=headers_a,
            json={"customer_name": "Sharma Retail Pvt Ltd", "due_date": "2026-12-01", "invoice_amount": "30000.00"},
        )
        assert updated.status_code == 200
        assert updated.json()["invoice"]["customer_name"] == "Sharma Retail Pvt Ltd"
        assert updated.json()["invoice"]["outstanding_paise"] == 2_500_000

        # Business-b cannot edit or send business-a's invoice
        assert client.patch(f"/api/receivables/{inv['id']}", headers=headers_b, json={"notes": "hack"}).status_code == 404
        assert client.post(f"/api/receivables/{inv['id']}/send", headers=headers_b, json={"channel": "email"}).status_code == 404

        # Single send & bulk send (sandbox mode in test config simulates delivery)
        sent = client.post(f"/api/receivables/{inv['id']}/send", headers=headers_a, json={"channel": "email", "language": "hinglish"})
        assert sent.status_code == 200
        assert sent.json()["sent_count"] == 1

        bulk = client.post("/api/receivables/send-all", headers=headers_a, json={"channel": "email", "scope": "all_unpaid"})
        assert bulk.status_code == 200
        assert bulk.json()["processed"] == 1 and bulk.json()["sent_count"] == 1

        # Automation config + run
        auto_put = client.put(
            "/api/receivables/automation",
            headers=headers_a,
            json={"enabled": True, "channels": ["email"], "pre_due_days": 2, "on_due_date": True, "overdue_repeat_days": 3, "send_time": "10:00", "language": "english"},
        )
        assert auto_put.status_code == 200 and auto_put.json()["settings"]["enabled"] is True
        auto_get_b = client.get("/api/receivables/automation", headers=headers_b)
        assert auto_get_b.json()["settings"]["enabled"] is False

        auto_run = client.post("/api/receivables/automation/run", headers=headers_a)
        assert auto_run.status_code == 200
        assert auto_run.json()["settings"]["last_run_at"] is not None

import asyncio
from datetime import date

import pytest
from claimsense import dashboard


class DashboardPool:
    async def fetchrow(self, query, *_args):
        if query == dashboard._KPI_QUERY:
            return {"total_claims": 8, "covered": 3, "needs_info": 2, "siu_referrals": 1, "not_covered": 2}
        if query == dashboard._APPROVAL_QUERY:
            return {"approved": 2, "pending_approval": 1, "rejected": 0, "awaiting_information": 2}
        if query == dashboard._CURRENT_APPROVAL_QUERY:
            return {"pending_approval": 3}
        if query == dashboard._LEAKAGE_QUERY:
            return {"completed_results": 1, "potential_overpayment": 0, "potential_overpayment_amount": 0.0,
                    "potential_underpayment": 1, "potential_underpayment_amount": 250.0, "other": 0}
        raise AssertionError("Unexpected dashboard query")

    async def fetchval(self, query, *_args):
        if query == dashboard._WEEKLY_RECEIVED_QUERY:
            return 4
        raise AssertionError("Unexpected dashboard query")

    async def fetch(self, query, *_args):
        if query == dashboard._SETTLEMENT_QUERY:
            return [{"product": "MOTOR", "claimed_amount": 1000.0, "approved_settlement_amount": 750.0}]
        if query == dashboard._DAILY_QUERY:
            return [{"day": date.today(), "received": 2, "completed": 1}]
        if query == dashboard._FRAUD_QUERY:
            return [{"code": "a", "total": 1}]
        if query == dashboard._PRODUCT_COUNT_QUERY:
            return [{"product": "MOTOR", "total": 5}]
        if query == dashboard._SIU_DAILY_QUERY:
            return [{"day": date.today(), "total": 1}]
        raise AssertionError("Unexpected dashboard query")


def test_dashboard_returns_real_aggregates_and_unconfirmed_leakage(monkeypatch):
    async def fake_get_pool():
        return DashboardPool()

    monkeypatch.setattr(dashboard, "get_pool", fake_get_pool)
    result = asyncio.run(dashboard.get_dashboard_data(7, "Asia/Kolkata"))

    assert result["kpis"]["total_claims"] == 8
    assert result["received_this_week"] == 4
    assert result["approval_status"]["current_pending_approval"] == 3
    assert result["settlement_by_product"][0]["approved_settlement_amount"] == 750
    assert result["daily_trend"][0]["completed"] == 1
    assert sum(item["siu_referrals"] for item in result["daily_trend"]) == 1
    assert result["claim_count_by_product"]["MOTOR"] == 5
    assert result["fraud_siu"]["indicators"]["a"] == 1
    assert result["leakage"]["available"] is True
    assert result["leakage"]["potential_underpayment_amount"] == 250.0
    assert result["leakage"]["confirmed"] is None
    assert result["leakage"]["confirmation_tracking_available"] is False


def test_dashboard_rejects_unsupported_range_and_timezone():
    with pytest.raises(ValueError, match="range"):
        asyncio.run(dashboard.get_dashboard_data(10, "Asia/Kolkata"))
    with pytest.raises(ValueError, match="timezone"):
        asyncio.run(dashboard.get_dashboard_data(7, "Not/A-Timezone"))

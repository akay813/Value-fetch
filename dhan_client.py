import requests
from auth import get_valid_token

BASE_URL = "https://api.dhan.co/v2"


class DhanClient:
    def __init__(self):
        self.session = requests.Session()

    def _get(self, endpoint: str, params: dict | None = None):
        for attempt in range(2):
            token = get_valid_token(force_refresh=(attempt == 1))
            headers = {
                "access-token": token,
                "Accept": "application/json",
                "Content-Type": "application/json",
            }
            resp = self.session.get(
                f"{BASE_URL}{endpoint}",
                headers=headers,
                params=params,
                timeout=10,
            )
            if resp.status_code == 401 and attempt == 0:
                continue
            resp.raise_for_status()
            return resp.json()
        return None

    def get_account_snapshot(self) -> dict:
        holdings = self._get("/holdings") or []
        positions = self._get("/positions") or []
        funds = self._get("/fundlimit") or {}

        holdings_val = sum(
            float(h.get("totalQty", 0))
            * float(h.get("lastTradedPrice") or h.get("avgCostPrice", 0))
            for h in holdings
        )
        pos_pnl = sum(float(p.get("unrealizedProfit", 0)) for p in positions)
        cash_val = float(funds.get("availabelBalance", 0))

        return {
            "holdings_val": holdings_val,
            "pos_pnl": pos_pnl,
            "cash_val": cash_val,
            "total_val": holdings_val + pos_pnl + cash_val,
        }

    def get_auto_opening_value(self, start_date: str) -> dict:
        """
        Automatically estimates the opening account value on start_date:
        - Cash opening balance from /v2/ledger on/before start_date
        - Holdings cost basis of shares held as of start_date
        """
        ledger = self._get(
            "/ledger",
            params={"from-date": "2026-11-01", "to-date": start_date},
        ) or []
        opening_cash = 0.0
        for entry in ledger:
            tx_date = str(entry.get("voucherdate", ""))[:10]
            if tx_date < start_date and "runbal" in entry:
                opening_cash = float(entry["runbal"])

        holdings = self._get("/holdings") or []
        holdings_basis = sum(
            float(h.get("totalQty", 0)) * float(h.get("avgCostPrice", 0))
            for h in holdings
        )

        if opening_cash == 0.0:
            funds = self._get("/fundlimit") or {}
            opening_cash = float(funds.get("sodLimit", funds.get("availabelBalance", 0)))

        return {
            "opening_cash": opening_cash,
            "holdings_basis": holdings_basis,
            "total_opening": opening_cash + holdings_basis,
        }

    def get_ledger_cash_flows(self, from_date: str, to_date: str) -> list[dict]:
        ledger = self._get(
            "/ledger",
            params={"from-date": from_date, "to-date": to_date},
        ) or []
        flows = []
        payin_keys = ("PAY IN", "PAYIN", "FUND ADD", "DEPOSIT", "UPI", "NEFT", "RTGS", "IMPS")
        payout_keys = ("PAY OUT", "PAYOUT", "WITHDRAW")

        for entry in ledger:
            narration = str(entry.get("narration", "")).upper()
            credit = float(entry.get("credit", 0))
            debit = float(entry.get("debit", 0))
            tx_date = str(entry.get("voucherdate", ""))[:10]

            if credit > 0 and any(k in narration for k in payin_keys):
                flows.append({
                    "date": tx_date,
                    "amount": -credit,
                    "type": "Top-up",
                    "note": narration,
                })
            elif debit > 0 and any(k in narration for k in payout_keys):
                flows.append({
                    "date": tx_date,
                    "amount": debit,
                    "type": "Withdrawal",
                    "note": narration,
                })
        return flows

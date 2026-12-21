import requests
from auth import get_valid_token

BASE_URL = "https://api.dhan.co/v2"


class DhanClient:
    def __init__(self):
        self.session = requests.Session()

    def _headers(self, token: str) -> dict:
        return {
            "access-token": token,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    def _request(self, method: str, endpoint: str, params=None, json_body=None):
        for attempt in range(2):
            token = get_valid_token(force_refresh=(attempt == 1))
            resp = self.session.request(
                method,
                f"{BASE_URL}{endpoint}",
                headers=self._headers(token),
                params=params,
                json=json_body,
                timeout=10,
            )
            if resp.status_code == 401 and attempt == 0:
                continue
            resp.raise_for_status()
            return resp.json()
        return None

    def _get(self, endpoint: str, params: dict | None = None):
        return self._request("GET", endpoint, params=params)

    def _get_live_ltps(self, holdings: list[dict]) -> dict[str, float]:
        """Fetches live LTP for NSE_EQ/BSE_EQ holdings via /v2/marketfeed/ltp."""
        ltp_map = {}
        payload: dict[str, list[int]] = {}
        for h in holdings:
            sec_id = h.get("securityId")
            exch = h.get("exchange", "NSE")
            if not sec_id:
                continue
            seg = "BSE_EQ" if "BSE" in str(exch).upper() else "NSE_EQ"
            payload.setdefault(seg, []).append(int(sec_id))

        if not payload:
            return ltp_map

        try:
            data = self._request("POST", "/marketfeed/ltp", json_body=payload) or {}
            nested = data.get("data", {})
            for seg, quotes in nested.items():
                for sec_id, q in quotes.items():
                    if "last_price" in q:
                        ltp_map[str(sec_id)] = float(q["last_price"])
        except Exception:
            pass  # Falls back to fields on /holdings if Data API isn't enabled
        return ltp_map

    def get_account_snapshot(self) -> dict:
        holdings = self._get("/holdings") or []
        positions = self._get("/positions") or []
        funds = self._get("/fundlimit") or {}

        ltp_map = self._get_live_ltps(holdings)

        holdings_val = 0.0
        for h in holdings:
            qty = float(h.get("totalQty", 0))
            sec_id = str(h.get("securityId", ""))
            price = (
                ltp_map.get(sec_id)
                or float(h.get("lastTradedPrice") or 0)
                or float(h.get("closePrice") or 0)
                or float(h.get("avgCostPrice") or 0)
            )
            holdings_val += qty * price

        pos_pnl = sum(
            float(p.get("unrealizedProfit", 0)) + float(p.get("realizedProfit", 0))
            for p in positions
        )

        # Free cash balance (Dhan spells it 'availabelBalance')
        cash_val = float(funds.get("availabelBalance", 0))

        return {
            "holdings_val": holdings_val,
            "pos_pnl": pos_pnl,
            "cash_val": cash_val,
            "total_val": holdings_val + pos_pnl + cash_val,
            "raw_holdings_sample": holdings[:2],
            "raw_funds": funds,
            "used_live_ltp": bool(ltp_map),
        }

    def get_auto_opening_value(self, start_date: str) -> dict:
        ledger = self._get(
            "/ledger",
            params={"from-date": "2026-11-01", "to-date": start_date},
        ) or []

        opening_cash = None
        for entry in ledger:
            tx_date = str(entry.get("voucherdate", ""))[:10]
            if tx_date < start_date:
                bal = entry.get("runbal")
                if bal is not None:
                    opening_cash = float(bal)

        if opening_cash is None:
            opening_cash = 0.0

        holdings = self._get("/holdings") or []
        holdings_basis = sum(
            float(h.get("totalQty", 0)) * float(h.get("avgCostPrice", 0))
            for h in holdings
        )

        return {
            "opening_cash": opening_cash,
            "holdings_basis": holdings_basis,
            "total_opening": opening_cash + holdings_basis,
            "raw_ledger_tail": ledger[-3:],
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

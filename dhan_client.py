from datetime import date, timedelta
import pandas as pd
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
                timeout=15,
            )
            if resp.status_code == 401 and attempt == 0:
                continue
            resp.raise_for_status()
            return resp.json()
        return None

    def _get(self, endpoint: str, params: dict | None = None):
        return self._request("GET", endpoint, params=params)

    def _parse_date(self, val) -> str:
        try:
            return pd.to_datetime(str(val), dayfirst=True).strftime("%Y-%m-%d")
        except Exception:
            return str(val)[:10]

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
            try:
                payload.setdefault(seg, []).append(int(sec_id))
            except ValueError:
                continue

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
            pass
        return ltp_map

    def _get_historical_price(self, sec_id: str, exch_seg: str, instrument: str, target_date: str) -> float:
        """
        Fetches the historical daily open price on target_date (or closest prior close)
        using POST /v2/charts/historical.
        """
        if not sec_id:
            return 0.0
        d_target = pd.to_datetime(target_date).date()
        d_from = (d_target - timedelta(days=7)).isoformat()
        d_to = (d_target + timedelta(days=1)).isoformat()

        body = {
            "securityId": str(sec_id),
            "exchangeSegment": exch_seg or "NSE_EQ",
            "instrument": instrument or "EQUITY",
            "expiryCode": 0,
            "oi": False,
            "fromDate": d_from,
            "toDate": d_to,
        }
        try:
            data = self._request("POST", "/charts/historical", json_body=body) or {}
            opens = data.get("open") or []
            closes = data.get("close") or []
            timestamps = data.get("timestamp") or []
            if not timestamps:
                return 0.0
            for i, ts in enumerate(timestamps):
                ts_date = pd.to_datetime(ts, unit="s").strftime("%Y-%m-%d")
                if ts_date == target_date and i < len(opens) and opens[i]:
                    return float(opens[i])
            # Fallback to last available close on or before target_date
            for i in range(len(timestamps) - 1, -1, -1):
                ts_date = pd.to_datetime(timestamps[i], unit="s").strftime("%Y-%m-%d")
                if ts_date <= target_date and i < len(closes) and closes[i]:
                    return float(closes[i])
        except Exception:
            pass
        return 0.0

    def get_account_snapshot(self) -> dict:
        holdings = self._get("/holdings") or []
        positions = self._get("/positions") or []
        funds = self._get("/fundlimit") or {}

        ltp_map = self._get_live_ltps(holdings)

        holdings_val = 0.0
        holdings_cost = 0.0
        for h in holdings:
            qty = float(h.get("totalQty", 0))
            sec_id = str(h.get("securityId", ""))
            avg_cost = float(h.get("avgCostPrice") or 0)
            price = (
                ltp_map.get(sec_id)
                or float(h.get("lastTradedPrice") or 0)
                or float(h.get("closePrice") or 0)
                or avg_cost
            )
            holdings_val += qty * price
            holdings_cost += qty * avg_cost

        pos_realized = 0.0
        pos_unrealized = 0.0
        pos_rows = []
        for p in positions:
            r_pnl = float(p.get("realizedProfit", 0) or 0)
            u_pnl = float(p.get("unrealizedProfit", 0) or 0)
            pos_realized += r_pnl
            pos_unrealized += u_pnl
            pos_rows.append({
                "Symbol": p.get("tradingSymbol", ""),
                "Segment": p.get("exchangeSegment", ""),
                "Product": p.get("productType", ""),
                "Type": p.get("positionType", ""),
                "Net Qty": int(p.get("netQty", 0) or 0),
                "Buy Avg": float(p.get("buyAvg", 0) or 0),
                "Sell Avg": float(p.get("sellAvg", 0) or 0),
                "Realized P&L (₹)": r_pnl,
                "Unrealized P&L (₹)": u_pnl,
                "Total P&L (₹)": r_pnl + u_pnl,
            })

        avail_bal = float(funds.get("availabelBalance", 0) or 0)
        sod_limit = float(funds.get("sodLimit", 0) or 0)
        utilized = float(funds.get("utilizedAmount", 0) or 0)
        collateral = float(funds.get("collateralAmount", 0) or 0)
        receivable = float(funds.get("receiveableAmount", 0) or 0)
        blocked_payout = float(funds.get("blockedPayoutAmount", 0) or 0)

        total_cash_equity = avail_bal + utilized + blocked_payout

        return {
            "holdings_raw": holdings,
            "holdings_val": holdings_val,
            "holdings_cost": holdings_cost,
            "holdings_pnl": holdings_val - holdings_cost,
            "pos_realized": pos_realized,
            "pos_unrealized": pos_unrealized,
            "pos_total_pnl": pos_realized + pos_unrealized,
            "positions_table": pos_rows,
            "avail_bal": avail_bal,
            "sod_limit": sod_limit,
            "utilized": utilized,
            "collateral": collateral,
            "receivable": receivable,
            "blocked_payout": blocked_payout,
            "total_cash_equity": total_cash_equity,
            "total_val": holdings_val + total_cash_equity + pos_unrealized,
            "used_live_ltp": bool(ltp_map),
            "raw_funds": funds,
            "raw_holdings_sample": holdings[:2],
        }

    def get_trade_history(self, from_date: str, to_date: str, max_pages: int = 15) -> list[dict]:
        """Pulls paginated trade history from /v2/trades/{from-date}/{to-date}/{page-number}."""
        all_trades = []
        for page in range(max_pages):
            try:
                batch = self._get(f"/trades/{from_date}/{to_date}/{page}") or []
            except Exception:
                break
            if not batch or not isinstance(batch, list):
                break
            all_trades.extend(batch)
            if len(batch) < 50:
                break
        return all_trades

    def get_ledger_data(self, from_date: str, to_date: str) -> dict:
        ledger = self._get(
            "/ledger",
            params={"from-date": "2026-10-01", "to-date": to_date},
        ) or []

        opening_cash = None
        flows = []
        payin_keys = ("PAY IN", "PAYIN", "FUND ADD", "DEPOSIT", "UPI", "NEFT", "RTGS", "IMPS", "BANK")
        payout_keys = ("PAY OUT", "PAYOUT", "WITHDRAW")

        for entry in ledger:
            tx_date = self._parse_date(entry.get("voucherdate", ""))
            narration = str(entry.get("narration", "")).upper()
            credit = float(entry.get("credit", 0) or 0)
            debit = float(entry.get("debit", 0) or 0)

            bal_raw = entry.get("runbal")
            if bal_raw is None:
                bal_raw = entry.get("running_balance")

            if tx_date < from_date:
                if bal_raw is not None:
                    try:
                        opening_cash = float(str(bal_raw).replace(",", ""))
                    except ValueError:
                        pass
            elif from_date <= tx_date <= to_date:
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

        return {
            "opening_cash": opening_cash if opening_cash is not None else 0.0,
            "opening_cash_found": opening_cash is not None,
            "flows": flows,
            "raw_ledger_tail": ledger[-5:],
        }

    def reconstruct_opening_value(self, start_date: str, end_date: str, snap: dict, ledger_info: dict, trades: list[dict]) -> dict:
        """
        Reconstructs the actual account value on start_date morning with ZERO hardcoded numbers:
        1. Starts from current holdings quantities.
        2. Walks backward through trades between start_date and today (subtract BUY, add SELL).
        3. Prices each security at its historical open/close on start_date via /v2/charts/historical.
        4. Adds opening cash from /v2/ledger (prior to start_date).
        """
        qty_map: dict[str, dict] = {}
        for h in snap["holdings_raw"]:
            sec_id = str(h.get("securityId", ""))
            if not sec_id:
                continue
            exch = str(h.get("exchange", "NSE")).upper()
            seg = "BSE_EQ" if "BSE" in exch else "NSE_EQ"
            qty_map[sec_id] = {
                "qty": float(h.get("totalQty", 0) or 0),
                "segment": seg,
                "instrument": "EQUITY",
                "avg_cost": float(h.get("avgCostPrice", 0) or 0),
                "symbol": h.get("tradingSymbol", sec_id),
            }

        # Reverse trades executed on/after start_date for CNC/MTF delivery holdings
        for t in trades:
            prod = str(t.get("productType", "")).upper()
            if prod not in ("CNC", "MTF", ""):
                continue
            sec_id = str(t.get("securityId", ""))
            if not sec_id:
                continue
            t_qty = float(t.get("tradedQuantity", 0) or 0)
            side = str(t.get("transactionType", "")).upper()
            if sec_id not in qty_map:
                qty_map[sec_id] = {
                    "qty": 0.0,
                    "segment": t.get("exchangeSegment", "NSE_EQ"),
                    "instrument": t.get("instrumentType", "EQUITY"),
                    "avg_cost": float(t.get("tradedPrice", 0) or 0),
                    "symbol": t.get("customSymbol", sec_id),
                }
            if side == "BUY":
                qty_map[sec_id]["qty"] -= t_qty
            elif side == "SELL":
                qty_map[sec_id]["qty"] += t_qty

        holdings_opening_val = 0.0
        priced_count = 0
        details = []
        for sec_id, info in qty_map.items():
            q = info["qty"]
            if q <= 0:
                continue
            hist_px = self._get_historical_price(sec_id, info["segment"], info["instrument"], start_date)
            px = hist_px if hist_px > 0 else info["avg_cost"]
            if hist_px > 0:
                priced_count += 1
            val = q * px
            holdings_opening_val += val
            details.append({
                "Symbol": info["symbol"],
                "Qty (Start)": int(q),
                "Start Price (₹)": px,
                "Source": "Historical" if hist_px > 0 else "AvgCost fallback",
                "Value (₹)": val,
            })

        total_opening = ledger_info["opening_cash"] + holdings_opening_val
        return {
            "opening_cash": ledger_info["opening_cash"],
            "holdings_opening_val": holdings_opening_val,
            "total_opening": total_opening,
            "priced_with_history": priced_count,
            "details": details,
        }

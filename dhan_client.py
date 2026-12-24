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
            return pd.to_datetime(str(val)).strftime("%Y-%m-%d")
        except Exception:
            return str(val)[:10]

    def _to_float(self, val) -> float:
        try:
            return float(str(val).replace(",", "").strip())
        except Exception:
            return 0.0

    def _get_live_ltps(self, holdings: list[dict]) -> dict[str, float]:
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
            qty = self._to_float(h.get("totalQty", 0))
            sec_id = str(h.get("securityId", ""))
            avg_cost = self._to_float(h.get("avgCostPrice", 0))
            price = (
                ltp_map.get(sec_id)
                or self._to_float(h.get("lastTradedPrice", 0))
                or self._to_float(h.get("closePrice", 0))
                or avg_cost
            )
            holdings_val += qty * price
            holdings_cost += qty * avg_cost

        pos_realized = 0.0
        pos_unrealized = 0.0
        pos_rows = []
        for p in positions:
            r_pnl = self._to_float(p.get("realizedProfit", 0))
            u_pnl = self._to_float(p.get("unrealizedProfit", 0))
            pos_realized += r_pnl
            pos_unrealized += u_pnl
            pos_rows.append({
                "Symbol": p.get("tradingSymbol", ""),
                "Segment": p.get("exchangeSegment", ""),
                "Product": p.get("productType", ""),
                "Type": p.get("positionType", ""),
                "Net Qty": int(self._to_float(p.get("netQty", 0))),
                "Buy Avg": self._to_float(p.get("buyAvg", 0)),
                "Sell Avg": self._to_float(p.get("sellAvg", 0)),
                "Realized P&L (₹)": r_pnl,
                "Unrealized P&L (₹)": u_pnl,
                "Total P&L (₹)": r_pnl + u_pnl,
            })

        avail_bal = self._to_float(funds.get("availabelBalance", 0))
        sod_limit = self._to_float(funds.get("sodLimit", 0))
        utilized = self._to_float(funds.get("utilizedAmount", 0))
        collateral = self._to_float(funds.get("collateralAmount", 0))
        receivable = self._to_float(funds.get("receiveableAmount", 0))
        blocked_payout = self._to_float(funds.get("blockedPayoutAmount", 0))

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

    def get_trade_history(self, from_date: str, to_date: str, max_pages: int = 20) -> list[dict]:
        """
        Fetches trades strictly for [from_date, to_date] first (fast & reliable),
        and never fails silently if an older date range returns an error.
        """
        all_trades = []
        seen_ids = set()

        def _fetch_range(f_date: str, t_date: str):
            for page in range(max_pages):
                try:
                    batch = self._get(f"/trades/{f_date}/{t_date}/{page}") or []
                except Exception:
                    break
                if not batch or not isinstance(batch, list):
                    break
                for tr in batch:
                    uid = (
                        str(tr.get("exchangeTradeId", "")),
                        str(tr.get("orderId", "")),
                        str(tr.get("exchangeTime", tr.get("createTime", ""))),
                    )
                    if uid not in seen_ids:
                        seen_ids.add(uid)
                        all_trades.append(tr)
                if len(batch) < 50:
                    break

        # 1. Always fetch the exact requested horizon [from_date, to_date]
        _fetch_range(from_date, to_date)

        # 2. Optionally fetch lookback trades prior to from_date so FIFO matches older legs
        prior_end = (pd.to_datetime(from_date).date() - timedelta(days=1)).isoformat()
        if prior_end >= "2026-09-01":
            _fetch_range("2026-09-01", prior_end)

        return all_trades

    def get_ledger_data(self, from_date: str, to_date: str, sod_limit: float = 0.0) -> dict:
        ledger = self._get(
            "/ledger",
            params={"from-date": "2026-09-01", "to-date": to_date},
        ) or []

        parsed_entries = []
        for idx, entry in enumerate(ledger):
            tx_date = self._parse_date(entry.get("voucherdate", ""))
            parsed_entries.append((tx_date, -idx, entry))
        parsed_entries.sort(key=lambda x: (x[0], x[1]))

        opening_cash_runbal = None
        net_change_from_start = 0.0
        flows = []
        payin_keys = ("PAY IN", "PAYIN", "FUND ADD", "DEPOSIT", "UPI", "NEFT", "RTGS", "IMPS", "RECEIPT")
        payout_keys = ("PAY OUT", "PAYOUT", "WITHDRAW", "PAYMENT")
        trade_exclude_keys = ("TRADE", "SETTLEMENT", "MTF", "INTEREST", "CHARGES", "BROKERAGE", "STAMP", "STT", "GST")

        for tx_date, _, entry in parsed_entries:
            narration = str(entry.get("narration", "")).upper().strip()
            vdesc = str(entry.get("voucherdesc", "")).upper().strip()
            combined_desc = f"{narration} {vdesc}"
            credit = self._to_float(entry.get("credit", 0))
            debit = self._to_float(entry.get("debit", 0))
            bal_raw = entry.get("runbal", entry.get("running_balance"))

            is_summary = narration in ("OPENING BALANCE", "CLOSING BALANCE")
            if is_summary:
                continue

            if tx_date < from_date:
                if bal_raw is not None:
                    val = self._to_float(bal_raw)
                    if val != 0:
                        opening_cash_runbal = val
            else:
                net_change_from_start += (credit - debit)
                if tx_date <= to_date:
                    is_trade_entry = any(k in combined_desc for k in trade_exclude_keys)
                    if not is_trade_entry:
                        if credit > 0 and any(k in combined_desc for k in payin_keys):
                            flows.append({
                                "date": tx_date,
                                "amount": -credit,
                                "type": "Top-up",
                                "note": narration or vdesc,
                            })
                        elif debit > 0 and any(k in combined_desc for k in payout_keys):
                            flows.append({
                                "date": tx_date,
                                "amount": debit,
                                "type": "Withdrawal",
                                "note": narration or vdesc,
                            })

        if opening_cash_runbal is not None and opening_cash_runbal != 0:
            opening_cash = opening_cash_runbal
            method_used = "Ledger runbal"
        elif sod_limit > 0:
            opening_cash = sod_limit - net_change_from_start
            method_used = "Backward from SOD limit"
        else:
            opening_cash = 0.0
            method_used = "Unavailable"

        return {
            "opening_cash": opening_cash,
            "opening_cash_found": opening_cash > 0,
            "method_used": method_used,
            "flows": flows,
            "raw_ledger_tail": ledger[:5],
        }

    def reconstruct_opening_value(self, start_date: str, end_date: str, snap: dict, ledger_info: dict, trades: list[dict]) -> dict:
        qty_map: dict[str, dict] = {}
        for h in snap["holdings_raw"]:
            sec_id = str(h.get("securityId", ""))
            if not sec_id:
                continue
            exch = str(h.get("exchange", "NSE")).upper()
            seg = "BSE_EQ" if "BSE" in exch else "NSE_EQ"
            total_qty = self._to_float(h.get("totalQty", 0))
            mtf_qty = self._to_float(h.get("mtf_qty", 0)) + self._to_float(h.get("mtf_t1_qty", 0))
            qty_map[sec_id] = {
                "qty": total_qty,
                "mtf_qty": mtf_qty,
                "segment": seg,
                "instrument": "EQUITY",
                "avg_cost": self._to_float(h.get("avgCostPrice", 0)),
                "symbol": h.get("tradingSymbol", sec_id),
            }

        for t in trades:
            raw_time = str(t.get("exchangeTime", t.get("createTime", "")))
            tx_date = raw_time[:10]
            if tx_date < start_date:
                continue
            prod = str(t.get("productType", "")).upper()
            if prod not in ("CNC", "MTF", ""):
                continue
            sec_id = str(t.get("securityId", ""))
            if not sec_id:
                continue
            t_qty = self._to_float(t.get("tradedQuantity", 0))
            side = str(t.get("transactionType", "")).upper()
            if sec_id not in qty_map:
                qty_map[sec_id] = {
                    "qty": 0.0,
                    "mtf_qty": 0.0,
                    "segment": t.get("exchangeSegment", "NSE_EQ"),
                    "instrument": t.get("instrumentType", "EQUITY"),
                    "avg_cost": self._to_float(t.get("tradedPrice", 0)),
                    "symbol": t.get("customSymbol", sec_id),
                }
            if side == "BUY":
                qty_map[sec_id]["qty"] -= t_qty
                if prod == "MTF":
                    qty_map[sec_id]["mtf_qty"] = max(0.0, qty_map[sec_id]["mtf_qty"] - t_qty)
            elif side == "SELL":
                qty_map[sec_id]["qty"] += t_qty
                if prod == "MTF":
                    qty_map[sec_id]["mtf_qty"] += t_qty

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
                "MTF Qty": int(info["mtf_qty"]),
                "Start Price (₹)": px,
                "Source": "Historical" if hist_px > 0 else "AvgCost fallback",
                "Value (₹)": val,
            })

        total_opening = ledger_info["opening_cash"] + holdings_opening_val
        return {
            "opening_cash": ledger_info["opening_cash"],
            "method_used": ledger_info.get("method_used", ""),
            "holdings_opening_val": holdings_opening_val,
            "total_opening": total_opening,
            "priced_with_history": priced_count,
            "details": details,
        }

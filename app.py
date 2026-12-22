from datetime import date, datetime, timedelta, timezone
import pandas as pd
import streamlit as st
from pyxirr import xirr
from dhan_client import DhanClient

IST = timezone(timedelta(hours=5, minutes=30))
DEFAULT_START = date(2026, 12, 9)
REFRESH_SEC = int(st.secrets.get("REFRESH_INTERVAL_SEC", "30"))

st.set_page_config(page_title="Dhan Live IRR & Reconciliation Portal", layout="wide")
st.title("Dhan Live Return, XIRR & Trade Reconciliation")

today = datetime.now(IST).date()
start_date, end_date = st.slider(
    "Select Horizon (Start Date → End Date)",
    min_value=DEFAULT_START,
    max_value=today,
    value=(DEFAULT_START, today),
    format="DD MMM YYYY",
)

with st.sidebar:
    st.header("Display Options")
    include_utilized = st.checkbox(
        "Include Utilized Margin in Total Cash (F&O / Intraday / MTF)",
        value=True,
    )
    include_unrealized = st.checkbox(
        "Include Open Position Unrealized P&L",
        value=True,
    )

client = DhanClient()


@st.cache_data(ttl=1800)
def fetch_reconstructed_opening(s_str: str, e_str: str, sod_limit: float):
    snap = client.get_account_snapshot()
    ledger_info = client.get_ledger_data(s_str, e_str, sod_limit=sod_limit)
    trades = client.get_trade_history(s_str, e_str)
    opening = client.reconstruct_opening_value(s_str, e_str, snap, ledger_info, trades)
    return opening, ledger_info, trades


@st.fragment(run_every=f"{REFRESH_SEC}s")
def live_dashboard():
    s_str = start_date.isoformat()
    e_str = end_date.isoformat()

    try:
        snap = client.get_account_snapshot()
        opening, ledger_info, trades = fetch_reconstructed_opening(s_str, e_str, snap["sod_limit"])
    except Exception as e:
        st.error(f"Error fetching data from Dhan: {e}")
        return

    cash_component = (
        snap["avail_bal"] + snap["blocked_payout"] + (snap["utilized"] if include_utilized else 0.0)
    )
    ending_val = (
        snap["holdings_val"]
        + cash_component
        + (snap["pos_unrealized"] if include_unrealized else 0.0)
    )

    inception_val = opening["total_opening"]

    cf_dates = [start_date]
    cf_amounts = [-inception_val]
    rows = [{
        "Date": s_str,
        "Type": "Reconstructed Opening Value",
        "Cash Flow (₹)": -inception_val,
        "Note": f"{opening['method_used']}: Cash ₹{opening['opening_cash']:,.0f} + Holdings ₹{opening['holdings_opening_val']:,.0f}",
    }]

    total_topups = 0.0
    total_withdrawals = 0.0

    for f in ledger_info["flows"]:
        d_obj = pd.to_datetime(f["date"]).date()
        if start_date <= d_obj <= end_date:
            cf_dates.append(d_obj)
            cf_amounts.append(f["amount"])
            rows.append({
                "Date": f["date"],
                "Type": f["type"],
                "Cash Flow (₹)": f["amount"],
                "Note": f["note"],
            })
            if f["amount"] < 0:
                total_topups += abs(f["amount"])
            else:
                total_withdrawals += f["amount"]

    cf_dates.append(end_date)
    cf_amounts.append(ending_val)
    rows.append({
        "Date": e_str,
        "Type": "Ending Value (Live)",
        "Cash Flow (₹)": ending_val,
        "Note": "Total Account Equity",
    })

    net_invested = inception_val + total_topups - total_withdrawals
    account_pnl = ending_val - net_invested
    abs_ret = (account_pnl / net_invested * 100) if net_invested > 0 else 0.0

    irr_display = "N/A"
    if inception_val > 0 and net_invested > 0:
        try:
            raw_irr = xirr(cf_dates, cf_amounts)
            if raw_irr is not None and abs(raw_irr) < 100:
                irr_display = f"{raw_irr * 100:.2f}%"
            else:
                irr_display = "N/A (check opening)"
        except Exception:
            irr_display = "N/A"

    now_ist = datetime.now(IST).strftime("%H:%M:%S IST")
    st.caption(
        f"Horizon: **{start_date.strftime('%d %b %Y')} → {end_date.strftime('%d %b %Y')}** | "
        f"Last refreshed: **{now_ist}** | "
        f"Auto-refresh: **{REFRESH_SEC}s**"
    )

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Total Account Value", f"₹{ending_val:,.2f}", f"₹{account_pnl:,.2f}")
    c2.metric("Net Invested (Auto)", f"₹{net_invested:,.2f}", f"Top-ups: ₹{total_topups:,.0f}")
    c3.metric("Absolute Return", f"{abs_ret:.2f}%")
    c4.metric("Annualized IRR (XIRR)", irr_display)

    st.markdown("---")
    st.subheader("Account Equity Breakdown")
    b1, b2, b3, b4 = st.columns(4)
    b1.metric("Holdings (Market Val)", f"₹{snap['holdings_val']:,.2f}", f"P&L: ₹{snap['holdings_pnl']:,.2f}")
    b2.metric("Usable Cash", f"₹{snap['avail_bal']:,.2f}", f"SOD: ₹{snap['sod_limit']:,.2f}")
    b3.metric("Utilized Margin (F&O/MTF)", f"₹{snap['utilized']:,.2f}", f"Collateral: ₹{snap['collateral']:,.2f}")
    b4.metric("Today's Positions P&L", f"₹{snap['pos_total_pnl']:,.2f}", f"Unrealized: ₹{snap['pos_unrealized']:,.2f}")

    st.markdown("---")
    st.subheader("P&L Reconciliation (Account vs. Positions vs. Trade History)")

    total_charges = 0.0
    trade_rows = []
    for t in trades:
        chg = sum(
            float(t.get(k, 0) or 0)
            for k in ("sebiTax", "stt", "brokerageCharges", "serviceTax", "exchangeTransactionCharges", "stampDuty")
        )
        total_charges += chg
        qty = float(t.get("tradedQuantity", 0) or 0)
        price = float(t.get("tradedPrice", 0) or 0)
        trade_rows.append({
            "Time": t.get("exchangeTime", t.get("createTime", "")),
            "Symbol": t.get("customSymbol", t.get("securityId", "")),
            "Product": t.get("productType", ""),
            "Segment": t.get("exchangeSegment", ""),
            "Side": t.get("transactionType", ""),
            "Qty": int(qty),
            "Price (₹)": price,
            "Turnover (₹)": qty * price,
            "Charges (₹)": chg,
        })

    combined_reported_pnl = snap["holdings_pnl"] + snap["pos_total_pnl"]
    variance = account_pnl - combined_reported_pnl

    rec_df = pd.DataFrame([
        {"Metric": "Account-Level P&L (Ending − Net Invested)", "Amount (₹)": account_pnl},
        {"Metric": "Holdings Unrealized P&L", "Amount (₹)": snap["holdings_pnl"]},
        {"Metric": "Open/Closed Positions P&L (Realized + Unrealized)", "Amount (₹)": snap["pos_total_pnl"]},
        {"Metric": "Total Charges in Horizon (from Trade History)", "Amount (₹)": -total_charges},
        {"Metric": "Variance (Account P&L − Reported Positions/Holdings)", "Amount (₹)": variance},
    ])
    st.dataframe(rec_df, use_container_width=True, hide_index=True)

    tab1, tab2, tab3, tab4 = st.tabs([
        "Cash Flows (XIRR)",
        "Opening Reconstruction",
        "Positions (F&O / Intraday / MTF)",
        "Trade History",
    ])
    with tab1:
        st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)
    with tab2:
        if opening["details"]:
            st.dataframe(pd.DataFrame(opening["details"]), use_container_width=True, hide_index=True)
        else:
            st.info("No delivery holdings reconstructed for start date.")
    with tab3:
        if snap["positions_table"]:
            st.dataframe(pd.DataFrame(snap["positions_table"]), use_container_width=True, hide_index=True)
        else:
            st.info("No open or intraday/F&O positions reported today.")
    with tab4:
        if trade_rows:
            st.dataframe(pd.DataFrame(trade_rows), use_container_width=True, hide_index=True)
        else:
            st.info("No trades returned by /v2/trades for this horizon.")

    with st.expander("Debug Raw Dhan Data"):
        st.write(
            "Opening Method:", opening["method_used"],
            "| Live LTP active:", snap["used_live_ltp"],
            "| Historical prices fetched:", opening["priced_with_history"],
        )
        st.json({
            "funds": snap["raw_funds"],
            "sample_holding": snap["raw_holdings_sample"],
            "ledger_tail": ledger_info["raw_ledger_tail"],
        })


live_dashboard()

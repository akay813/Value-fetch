from datetime import date, datetime
import pandas as pd
import streamlit as st
from pyxirr import xirr
from dhan_client import DhanClient

DEFAULT_START = date(2026, 12, 9)
REFRESH_SEC = int(st.secrets.get("REFRESH_INTERVAL_SEC", "30"))

st.set_page_config(page_title="Dhan Live IRR Portal", layout="wide")
st.title("Dhan Live Return & XIRR Portal")

# ---------- INTERACTIVE HORIZON SLIDER ----------
today = date.today()
start_date, end_date = st.slider(
    "Select Horizon (Start Date → End Date)",
    min_value=DEFAULT_START,
    max_value=today,
    value=(DEFAULT_START, today),
    format="DD MMM YYYY",
)

client = DhanClient()

@st.cache_data(ttl=3600)
def fetch_cached_opening(s_date: str):
    return client.get_auto_opening_value(s_date)

@st.fragment(run_every=f"{REFRESH_SEC}s")
def live_dashboard():
    s_str = start_date.isoformat()
    e_str = end_date.isoformat()

    try:
        opening = fetch_cached_opening(s_str)
        snap = client.get_account_snapshot()
        flows = client.get_ledger_cash_flows(s_str, e_str)
    except Exception as e:
        st.error(f"Error fetching data from Dhan: {e}")
        return

    inception_val = opening["total_opening"]

    cf_dates = [start_date]
    cf_amounts = [-inception_val]
    rows = [{
        "Date": s_str,
        "Type": "Auto Opening Value",
        "Cash Flow (₹)": -inception_val,
        "Note": f"Cash ₹{opening['opening_cash']:,.0f} + Holdings ₹{opening['holdings_basis']:,.0f}",
    }]

    total_topups = 0.0
    total_withdrawals = 0.0

    for f in flows:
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
    cf_amounts.append(snap["total_val"])
    rows.append({
        "Date": e_str,
        "Type": "Ending Value (Live)",
        "Cash Flow (₹)": snap["total_val"],
        "Note": "Mark-to-market live balance",
    })

    net_invested = inception_val + total_topups - total_withdrawals
    net_pnl = snap["total_val"] - net_invested
    abs_ret = (net_pnl / net_invested * 100) if net_invested > 0 else 0.0

    try:
        irr_pct = (xirr(cf_dates, cf_amounts) or 0.0) * 100
    except Exception:
        irr_pct = 0.0

    st.caption(
        f"Horizon: **{start_date.strftime('%d %b %Y')} → {end_date.strftime('%d %b %Y')}** | "
        f"Last refreshed: **{datetime.now().strftime('%H:%M:%S IST')}** | "
        f"Auto-refresh: **{REFRESH_SEC}s**"
    )

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Ending Value", f"₹{snap['total_val']:,.2f}", f"₹{net_pnl:,.2f}")
    c2.metric("Net Invested", f"₹{net_invested:,.2f}", f"Top-ups: ₹{total_topups:,.0f}")
    c3.metric("Absolute Return", f"{abs_ret:.2f}%")
    c4.metric("Annualized IRR (XIRR)", f"{irr_pct:.2f}%")

    st.markdown("---")
    st.subheader("Live Breakdown")
    st.write(
        f"**Holdings:** ₹{snap['holdings_val']:,.2f} | "
        f"**Cash:** ₹{snap['cash_val']:,.2f} | "
        f"**Open Positions P&L:** ₹{snap['pos_pnl']:,.2f}"
    )

    st.subheader("Cash Flow Schedule (XIRR Inputs)")
    st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)

    with st.expander("Debug Raw Dhan Data"):
        st.write("Live LTP active:", snap["used_live_ltp"])
        st.json({
            "funds": snap["raw_funds"],
            "sample_holding": snap["raw_holdings_sample"],
            "ledger_tail": opening["raw_ledger_tail"],
        })

live_dashboard()

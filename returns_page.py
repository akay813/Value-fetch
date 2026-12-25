from datetime import date, datetime

import pandas as pd
import streamlit as st

import engine
import perf
import scanner
import ui

engine.start_all(st.secrets["DHAN_CLIENT_ID"], st.secrets["DHAN_ACCESS_TOKEN"], engine.RUN_MAIN)

ui.hero("Returns", "Absolute return and IRR from your own numbers, checked against Dhan's live MTM", "💹")

today = datetime.now(scanner.IST).date()
qp = st.query_params


def _qf(name, default):
    try:
        return float(qp.get(name, default))
    except (TypeError, ValueError):
        return float(default)


def _qd(name, default):
    try:
        return date.fromisoformat(str(qp.get(name, "")))
    except ValueError:
        return default


def _parse_flows(txt):
    out = []
    for part in str(txt or "").split(","):
        if ":" in part:
            d, a = part.split(":", 1)
            try:
                out.append((date.fromisoformat(d.strip()), float(a)))
            except ValueError:
                pass
    return out


# ---------------- inputs ----------------
st.markdown("### Your numbers")
c1, c2, c3 = st.columns(3)
start_date = c1.date_input("Start date", value=_qd("sd", date(2026, 12, 9)), key="rt_start")
start_value = c2.number_input("Total account value at the start (₹)", min_value=0.0,
                              value=_qf("sv", 0.0), step=1000.0, format="%.0f", key="rt_sv",
                              help="Fixed starting point: your total account value at the opening of the start date.")
as_on = c3.date_input("As on", value=today, max_value=today, key="rt_ason")

c4, c5, c6 = st.columns(3)
realised = c4.number_input("Realised P&L since the start (₹)", value=_qf("rp", 0.0), step=500.0, format="%.0f",
                           key="rt_realised",
                           help="From Dhan's P&L report for the same period. Use the NET P&L (after charges): "
                                "that is what changes your account value.")
live_unreal = scanner.POS_STATE.get("dhan_unrealized")
mode = c5.radio("Live MTM (open P&L)", ["Live from Dhan", "I will type it"], horizontal=True,
                index=0 if qp.get("mm", "live") == "live" else 1, key="rt_mode")
typed = c6.number_input("MTM I type (₹)", value=_qf("mt", 0.0), step=500.0, format="%.0f", key="rt_mtm",
                        disabled=(mode == "Live from Dhan"))
mtm = (float(live_unreal) if (mode == "Live from Dhan" and live_unreal is not None) else float(typed))

st.markdown("### Top-ups and withdrawals")
init = _parse_flows(qp.get("fl", ""))
df0 = pd.DataFrame({"date": [d for d, _ in init], "amount": [a for _, a in init]}) if init else \
    pd.DataFrame({"date": pd.Series(dtype="object"), "amount": pd.Series(dtype="float")})
ed = st.data_editor(
    df0, num_rows="dynamic", hide_index=True, use_container_width=True, key="rt_flows",
    column_config={"date": st.column_config.DateColumn("Date"),
                   "amount": st.column_config.NumberColumn("Amount ₹  (+ top-up, - withdrawal)", format="%d")})
flows = []
for _, r in ed.iterrows():
    try:
        d = pd.to_datetime(r["date"]).date()
        a = float(r["amount"])
        if a == a and a != 0:
            flows.append((d, a))
    except (TypeError, ValueError):
        pass

# ---------------- result ----------------
if start_value <= 0:
    st.info("Enter your total account value at the start to see your return and IRR.")
elif as_on < start_date:
    st.warning("'As on' is before the start date.")
else:
    res = perf.compute(start_value, start_date, flows, realised, mtm, as_on)
    tone = "good" if res["pnl"] >= 0 else "bad"
    sg = lambda x, f: ("+" if x >= 0 else "-") + f(abs(x))
    st.markdown("### Result")
    ui.kpi_row([
        ("Absolute return", sg(res["abs_pct"], lambda v: f"{v:.2f}%"), sg(res["pnl"], ui.inr), tone, "big"),
        ("IRR (annualised)", sg(res["irr_pct"], lambda v: f"{v:.1f}%") if ui.ok(res["irr_pct"]) else "-",
         f"from {res['days']} day(s): treat with caution" if res["days"] < 90 else "money-weighted (XIRR)", tone, "big"),
        ("Account value now", ui.inr(res["value"]), "start + top-ups + realised + MTM", "", ""),
        ("Return on capital", sg(res["on_invested_pct"], lambda v: f"{v:.2f}%") if ui.ok(res["on_invested_pct"]) else "-",
         f"on start + top-ups ({ui.inr(res['invested'])})", "", ""),
    ])
    ui.kpi_row([
        ("Starting value", ui.inr(start_value), f"fixed, {start_date.strftime('%d %b %Y')}", ""),
        ("Net top-ups", ui.inr(res["net_flows"]), f"{len(res['flows'])} entr{'y' if len(res['flows']) == 1 else 'ies'}", ""),
        ("Realised P&L", ui.inr(res["realised"]), "typed by you", "good" if res["realised"] > 0 else ("bad" if res["realised"] < 0 else "")),
        ("MTM (open P&L)", ui.inr(res["mtm"]), "live from Dhan" if mode == "Live from Dhan" else "typed by you",
         "good" if res["mtm"] > 0 else ("bad" if res["mtm"] < 0 else "")),
    ])
    with st.expander("Cash flows used for the IRR"):
        rows = [dict(date=start_date, what="Starting value", amount=-start_value)]
        rows += [dict(date=d, what="Top-up" if a > 0 else "Withdrawal", amount=-a) for d, a in res["flows"]]
        rows += [dict(date=as_on, what="Value now (start + top-ups + realised + MTM)", amount=res["value"])]
        st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True)
        st.caption("Money you put in is negative, money you could take out is positive.")

# ---------------- check against Dhan ----------------
st.markdown("### Check against the Dhan app")
upd = scanner.POS_STATE.get("dhan_pos_updated")
if live_unreal is None:
    st.info("Waiting for Dhan's live positions" + (f" ({scanner.POS_STATE['error']})" if scanner.POS_STATE.get("error") else "") + ".")
else:
    ui.kpi_row([
        ("Dhan live MTM (unrealised)", ui.inr(live_unreal), "sum of open positions, as in the Dhan app", ""),
        ("Dhan realised today", ui.inr(scanner.POS_STATE.get("dhan_realized_today", 0)),
         "booked today on positions; may not be in the P&L report yet", ""),
        ("Updated", upd.strftime("%H:%M:%S") if upd else "-", "refreshes every minute", ""),
    ])
    if mode != "Live from Dhan" and abs(typed - live_unreal) > 1:
        st.caption(f"Your typed MTM differs from Dhan's live figure by {ui.inr(typed - live_unreal)}.")
st.caption("Tip: these numbers are saved in this page's link. Add the page to your Home Screen after filling them in "
           "and they will be there every time.")

# ---------------- remember the inputs in the page link ----------------
try:
    qp["sd"] = start_date.isoformat()
    qp["sv"] = f"{start_value:.0f}"
    qp["rp"] = f"{realised:.0f}"
    qp["mm"] = "live" if mode == "Live from Dhan" else "typed"
    qp["mt"] = f"{typed:.0f}"
    qp["fl"] = ",".join(f"{d.isoformat()}:{a:.0f}" for d, a in flows)
except Exception:
    pass

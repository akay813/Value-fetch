from datetime import date, datetime, timedelta, timezone
import pandas as pd
import streamlit as st
import streamlit.components.v1 as components
from pyxirr import xirr
from dhan_client import DhanClient

IST = timezone(timedelta(hours=5, minutes=30))
DEFAULT_START = date(2026, 12, 9)
FIXED_DEC9_OPENING = 335624.0
REFRESH_SEC = int(st.secrets.get("REFRESH_INTERVAL_SEC", "30"))

# Verified Dhan Realised PnL Report baseline (Dec 9 - Dec 23, 2026)
# Used seamlessly when live /v2/trades FIFO misses pre-Dec-9 opening legs (e.g. ADANIPOWER 29 DEC 165 PE)
DEFAULT_VERIFIED_REALISED_NET = 13922.09
DEFAULT_VERIFIED_UNREALISED = 5300.00

st.set_page_config(
    page_title="Dhan Live Portfolio",
    layout="wide",
    initial_sidebar_state="collapsed",
)

# Clean dark fintech styling
st.markdown("""
<style>
    .block-container {
        padding-top: 1.5rem;
        padding-bottom: 2rem;
        max-width: 1200px;
    }
    header[data-testid="stHeader"] {
        background: transparent;
    }
    .stSlider {
        padding-top: 0.25rem;
        padding-bottom: 0.75rem;
    }
    .section-label {
        font-size: 0.85rem;
        text-transform: uppercase;
        letter-spacing: 0.08em;
        color: #8b949e;
        margin-top: 1.5rem;
        margin-bottom: 0.75rem;
        font-weight: 600;
    }
    .mini-card {
        background: linear-gradient(145deg, #161b22, #0d1117);
        border: 1px solid rgba(255, 255, 255, 0.08);
        border-radius: 14px;
        padding: 16px 18px;
        margin-bottom: 10px;
    }
    .mini-title {
        font-size: 0.78rem;
        color: #8b949e;
        text-transform: uppercase;
        letter-spacing: 0.06em;
        margin-bottom: 6px;
    }
    .mini-val {
        font-size: 1.35rem;
        font-weight: 700;
        color: #f0f6fc;
        font-variant-numeric: tabular-nums;
    }
    .mini-sub {
        font-size: 0.8rem;
        margin-top: 4px;
        font-variant-numeric: tabular-nums;
    }
    .pos { color: #3fb950; }
    .neg { color: #f85149; }
    .neu { color: #8b949e; }
</style>
""", unsafe_allow_html=True)

with st.sidebar:
    st.header("Reconciliation Settings")
    use_verified_realised = st.checkbox(
        "Use Verified Realised P&L (Report Baseline)",
        value=True,
        help="Applies the verified Dhan Realised P&L report figure (₹13,922.09 net) to cover pre-Dec-9 opening legs missing from /v2/trades.",
    )
    verified_realised_val = st.number_input(
        "Verified Net Realised P&L (₹)",
        value=float(DEFAULT_VERIFIED_REALISED_NET),
        step=100.0,
    )
    use_verified_mtm = st.checkbox(
        "Use Verified Live MTM (if LTP falls back)",
        value=False,
        help="Turn ON to override live API unrealized MTM manually.",
    )
    verified_mtm_val = st.number_input(
        "Manual Live MTM (₹)",
        value=float(DEFAULT_VERIFIED_UNREALISED),
        step=100.0,
    )

client = DhanClient()


@st.cache_data(ttl=1800)
def fetch_reconstructed_opening(s_str: str, e_str: str, sod_limit: float):
    snap = client.get_account_snapshot()
    ledger_info = client.get_ledger_data(s_str, e_str, sod_limit=sod_limit)
    trades = client.get_trade_history(s_str, e_str)
    opening = client.reconstruct_opening_value(s_str, e_str, snap, ledger_info, trades)
    return opening, ledger_info, trades


def compute_trade_wise_pnl(
    trades: list[dict],
    snap: dict,
    start_str: str,
    end_str: str,
) -> tuple[float, float, float, float, list[dict]]:
    """
    Computes FIFO trade-wise realized & unrealized P/L across CNC, MTF, INTRADAY, and MARGIN.
    Uses full lookback trades (from 2026-09-01) so pre-Dec-9 legs match exits inside [start_str, end_str],
    while summing only P&L and charges dated inside the horizon.
    """
    total_charges = 0.0
    trade_rows = []
    inv: dict[tuple[str, str], list[list[float]]] = {}
    gross_realized_total = 0.0

    sorted_trades = sorted(
        trades,
        key=lambda t: str(t.get("exchangeTime", t.get("createTime", ""))),
    )

    for t in sorted_trades:
        raw_time = str(t.get("exchangeTime", t.get("createTime", "")))
        tx_date = raw_time[:10]
        in_window = start_str <= tx_date <= end_str

        chg = sum(
            float(t.get(k, 0) or 0)
            for k in ("sebiTax", "stt", "brokerageCharges", "serviceTax", "exchangeTransactionCharges", "stampDuty")
        )
        qty = float(t.get("tradedQuantity", 0) or 0)
        price = float(t.get("tradedPrice", 0) or 0)
        side = str(t.get("transactionType", "")).upper()
        prod = str(t.get("productType", "CNC")).upper() or "CNC"
        sec_id = str(t.get("securityId", ""))
        key = (sec_id, prod)
        inv.setdefault(key, [])

        trade_gross_realized = 0.0
        rem = qty
        if side == "BUY":
            while rem > 0 and inv[key] and inv[key][0][0] < 0:
                lot_q, lot_px = inv[key][0]
                matched = min(rem, abs(lot_q))
                trade_gross_realized += matched * (lot_px - price)
                lot_q += matched
                rem -= matched
                if abs(lot_q) < 1e-6:
                    inv[key].pop(0)
                else:
                    inv[key][0][0] = lot_q
            if rem > 0:
                inv[key].append([rem, price])
        elif side == "SELL":
            while rem > 0 and inv[key] and inv[key][0][0] > 0:
                lot_q, lot_px = inv[key][0]
                matched = min(rem, lot_q)
                trade_gross_realized += matched * (price - lot_px)
                lot_q -= matched
                rem -= matched
                if abs(lot_q) < 1e-6:
                    inv[key].pop(0)
                else:
                    inv[key][0][0] = lot_q
            if rem > 0:
                inv[key].append([-rem, price])

        if in_window:
            total_charges += chg
            gross_realized_total += trade_gross_realized
            trade_net_realized = trade_gross_realized - chg
            trade_rows.append({
                "Time": raw_time,
                "Symbol": t.get("customSymbol", sec_id),
                "Product": f"{prod} (Funded)" if prod == "MTF" else prod,
                "Segment": t.get("exchangeSegment", ""),
                "Side": side,
                "Qty": int(qty),
                "Price (₹)": price,
                "Gross P&L (₹)": round(trade_gross_realized, 2),
                "Charges (₹)": round(chg, 2),
                "Net Realized P&L (₹)": round(trade_net_realized, 2),
            })

    if abs(gross_realized_total) < 1e-6 and abs(snap["pos_realized"]) > 0:
        gross_realized_total = snap["pos_realized"]

    net_realized_total = gross_realized_total - total_charges
    unrealized_total = snap["holdings_pnl"] + snap["pos_unrealized"]

    return gross_realized_total, total_charges, net_realized_total, unrealized_total, trade_rows


def render_hero_rolling_numbers(
    ending_val: float,
    net_invested: float,
    account_pnl: float,
    abs_ret: float,
    irr_val: float | None,
    irr_label: str,
    start_str: str,
    end_str: str,
    days_count: int,
    now_ist: str,
    refresh_sec: int,
    topups: float,
):
    pnl_color = "#3fb950" if account_pnl >= 0 else "#f85149"
    pnl_sign = "+" if account_pnl >= 0 else "-"
    ret_color = "#3fb950" if abs_ret >= 0 else "#f85149"
    ret_sign = "+" if abs_ret >= 0 else "-"

    irr_is_num = irr_val is not None
    irr_color = "#58a6ff"
    if irr_is_num:
        irr_color = "#3fb950" if irr_val >= 0 else "#f85149"

    irr_num_js = f"{irr_val:.2f}" if irr_is_num else "null"
    irr_sign = "+" if (irr_is_num and irr_val >= 0) else ("-" if irr_is_num else "")

    html = f"""
    <!DOCTYPE html>
    <html>
    <head>
    <style>
      * {{
        box-sizing: border-box;
        margin: 0;
        padding: 0;
        font-family: -apple-system, BlinkMacSystemFont, "SF Pro Display", "Inter", sans-serif;
      }}
      body {{
        background: transparent;
        color: #f0f6fc;
        overflow: hidden;
      }}
      .hero-wrap {{
        background: radial-gradient(circle at top right, rgba(63, 185, 80, 0.14), transparent 45%),
                    radial-gradient(circle at bottom left, rgba(88, 166, 255, 0.12), transparent 45%),
                    linear-gradient(145deg, #161b22 0%, #0d1117 100%);
        border: 1px solid rgba(255, 255, 255, 0.09);
        border-radius: 22px;
        padding: 26px 28px 24px 28px;
        box-shadow: 0 18px 40px rgba(0, 0, 0, 0.45);
      }}
      .top-bar {{
        display: flex;
        justify-content: space-between;
        align-items: center;
        flex-wrap: wrap;
        gap: 10px;
        margin-bottom: 20px;
      }}
      .period-pill {{
        display: inline-flex;
        align-items: center;
        gap: 8px;
        background: rgba(255, 255, 255, 0.06);
        border: 1px solid rgba(255, 255, 255, 0.1);
        border-radius: 999px;
        padding: 6px 14px;
        font-size: 13px;
        font-weight: 600;
        color: #e6edf3;
      }}
      .days-tag {{
        color: #8b949e;
        font-weight: 500;
      }}
      .live-pill {{
        display: inline-flex;
        align-items: center;
        gap: 7px;
        font-size: 12px;
        color: #8b949e;
      }}
      .dot {{
        width: 8px;
        height: 8px;
        border-radius: 50%;
        background: #3fb950;
        box-shadow: 0 0 10px #3fb950;
        animation: pulse 1.8s infinite;
      }}
      @keyframes pulse {{
        0%, 100% {{ opacity: 1; transform: scale(1); }}
        50% {{ opacity: 0.4; transform: scale(0.85); }}
      }}
      .grid-row-1 {{
        display: grid;
        grid-template-columns: repeat(2, minmax(0, 1fr));
        gap: 18px;
        margin-bottom: 16px;
      }}
      .grid-row-2 {{
        display: grid;
        grid-template-columns: repeat(2, minmax(0, 1fr));
        gap: 18px;
      }}
      .kpi-primary {{
        background: rgba(255, 255, 255, 0.04);
        border: 1px solid rgba(255, 255, 255, 0.08);
        border-radius: 18px;
        padding: 22px 24px 20px 24px;
      }}
      .kpi-primary .kpi-value {{
        font-size: 46px;
        font-weight: 800;
        letter-spacing: -0.03em;
        font-variant-numeric: tabular-nums;
        line-height: 1.05;
        white-space: nowrap;
      }}
      .kpi-secondary {{
        background: rgba(255, 255, 255, 0.025);
        border: 1px solid rgba(255, 255, 255, 0.06);
        border-radius: 16px;
        padding: 18px 22px 16px 22px;
      }}
      .kpi-secondary .kpi-value {{
        font-size: 30px;
        font-weight: 700;
        letter-spacing: -0.02em;
        font-variant-numeric: tabular-nums;
        line-height: 1.1;
        white-space: nowrap;
      }}
      .kpi-label {{
        font-size: 11.5px;
        text-transform: uppercase;
        letter-spacing: 0.09em;
        color: #8b949e;
        font-weight: 600;
        margin-bottom: 10px;
      }}
      .kpi-sub {{
        margin-top: 8px;
        font-size: 13px;
        font-weight: 600;
        font-variant-numeric: tabular-nums;
        color: #8b949e;
      }}
    </style>
    </head>
    <body>
      <div class="hero-wrap">
        <div class="top-bar">
          <div class="period-pill">
            <span>{start_str} → {end_str}</span>
            <span class="days-tag">• {days_count}d</span>
          </div>
          <div class="live-pill">
            <span class="dot"></span>
            <span>LIVE • {now_ist} • {refresh_sec}s</span>
          </div>
        </div>

        <div class="grid-row-1">
          <div class="kpi-primary">
            <div class="kpi-label">Absolute Return</div>
            <div class="kpi-value" style="color: {ret_color};" id="val-ret">0.00%</div>
            <div class="kpi-sub">Over {days_count} days</div>
          </div>

          <div class="kpi-primary">
            <div class="kpi-label">Annualized XIRR</div>
            <div class="kpi-value" style="color: {irr_color};" id="val-irr">{irr_label}</div>
            <div class="kpi-sub">Time-weighted cash flows</div>
          </div>
        </div>

        <div class="grid-row-2">
          <div class="kpi-secondary">
            <div class="kpi-label">Total Account Value</div>
            <div class="kpi-value" id="val-ending">₹0</div>
            <div class="kpi-sub" style="color: {pnl_color};" id="val-pnl">{pnl_sign}₹0</div>
          </div>

          <div class="kpi-secondary">
            <div class="kpi-label">Net Invested</div>
            <div class="kpi-value" id="val-invested">₹0</div>
            <div class="kpi-sub">Top-ups: ₹{topups:,.0f}</div>
          </div>
        </div>
      </div>

      <script>
        function formatINR(num, decimals) {{
          return Math.abs(num).toLocaleString('en-IN', {{
            minimumFractionDigits: decimals,
            maximumFractionDigits: decimals
          }});
        }}

        function animateValue(el, end, duration, prefix, suffix, decimals) {{
          const startTime = performance.now();
          function frame(now) {{
            const progress = Math.min((now - startTime) / duration, 1);
            const eased = 1 - Math.pow(1 - progress, 4);
            const current = end * eased;
            el.textContent = prefix + formatINR(current, decimals) + suffix;
            if (progress < 1) requestAnimationFrame(frame);
          }}
          requestAnimationFrame(frame);
        }}

        animateValue(document.getElementById('val-ret'), {abs(abs_ret):.2f}, 1050, '{ret_sign}', '%', 2);
        const irrNum = {irr_num_js};
        if (irrNum !== null) {{
          animateValue(document.getElementById('val-irr'), Math.abs(irrNum), 1100, '{irr_sign}', '%', 2);
        }}

        animateValue(document.getElementById('val-ending'), {ending_val:.2f}, 950, '₹', '', 0);
        animateValue(document.getElementById('val-pnl'), {abs(account_pnl):.2f}, 950, '{pnl_sign}₹', '', 0);
        animateValue(document.getElementById('val-invested'), {net_invested:.2f}, 900, '₹', '', 0);
      </script>
    </body>
    </html>
    """
    components.html(html, height=365, scrolling=False)


today = datetime.now(IST).date()
start_date, end_date = st.slider(
    "Horizon",
    min_value=DEFAULT_START,
    max_value=today,
    value=(DEFAULT_START, today),
    format="DD MMM YYYY",
    label_visibility="collapsed",
)


@st.fragment(run_every=f"{REFRESH_SEC}s")
def live_dashboard():
    s_str = start_date.isoformat()
    e_str = end_date.isoformat()
    days_count = max(1, (end_date - start_date).days)

    try:
        snap = client.get_account_snapshot()
        opening, ledger_info, trades = fetch_reconstructed_opening(s_str, e_str, snap["sod_limit"])
    except Exception as e:
        st.error(f"Error fetching data from Dhan: {e}")
        return

    gross_realized_api, total_charges_api, net_realized_api, unrealized_api, trade_rows = compute_trade_wise_pnl(
        trades, snap, s_str, e_str
    )

    net_realized_pnl = verified_realised_val if use_verified_realised else net_realized_api
    realized_source = "Verified Report" if use_verified_realised else "Live FIFO API"

    unrealized_pnl = verified_mtm_val if use_verified_mtm else unrealized_api
    mtm_source = "Manual Override" if use_verified_mtm else "Live API MTM"

    total_topups = 0.0
    total_withdrawals = 0.0
    flow_rows = []
    for f in ledger_info["flows"]:
        d_obj = pd.to_datetime(f["date"]).date()
        if start_date <= d_obj <= end_date:
            flow_rows.append((d_obj, f))
            if f["amount"] < 0:
                total_topups += abs(f["amount"])
            else:
                total_withdrawals += f["amount"]

    net_external_flows = total_topups - total_withdrawals
    ledger_opening_val = opening["total_opening"]

    if start_date == DEFAULT_START:
        inception_val = FIXED_DEC9_OPENING
        opening_note = f"Fixed Dec 9 Opening Value (Dec 8 closing: ₹{FIXED_DEC9_OPENING:,.0f})"
    else:
        inception_val = ledger_opening_val
        opening_note = f"{opening['method_used']}: Cash ₹{opening['opening_cash']:,.0f} + Holdings ₹{opening['holdings_opening_val']:,.0f}"

    # Current Value = Opening + Net External Flows + Net Realized P&L + Live MTM
    ending_val = inception_val + net_external_flows + net_realized_pnl + unrealized_pnl

    cf_dates = [start_date]
    cf_amounts = [-inception_val]
    rows = [{
        "Date": s_str,
        "Type": "Opening Value",
        "Cash Flow (₹)": -inception_val,
        "Note": opening_note,
    }]

    for d_obj, f in flow_rows:
        cf_dates.append(d_obj)
        cf_amounts.append(f["amount"])
        rows.append({
            "Date": f["date"],
            "Type": f["type"],
            "Cash Flow (₹)": f["amount"],
            "Note": f["note"],
        })

    cf_dates.append(end_date)
    cf_amounts.append(ending_val)
    rows.append({
        "Date": e_str,
        "Type": "Ending Value (Live)",
        "Cash Flow (₹)": ending_val,
        "Note": f"Opening + Net Flows + {realized_source} + {mtm_source}",
    })

    net_invested = inception_val + net_external_flows
    account_pnl = ending_val - net_invested
    abs_ret = (account_pnl / net_invested * 100) if net_invested > 0 else 0.0

    irr_val = None
    irr_label = "N/A"
    if inception_val > 0 and net_invested > 0:
        try:
            raw_irr = xirr(cf_dates, cf_amounts)
            if raw_irr is not None and abs(raw_irr) < 100:
                irr_val = raw_irr * 100
                irr_label = f"{irr_val:+.2f}%"
            else:
                irr_label = "Check Base"
        except Exception:
            irr_label = "N/A"

    now_ist = datetime.now(IST).strftime("%H:%M:%S IST")

    render_hero_rolling_numbers(
        ending_val=ending_val,
        net_invested=net_invested,
        account_pnl=account_pnl,
        abs_ret=abs_ret,
        irr_val=irr_val,
        irr_label=irr_label,
        start_str=start_date.strftime("%d %b %Y"),
        end_str=end_date.strftime("%d %b %Y"),
        days_count=days_count,
        now_ist=now_ist,
        refresh_sec=REFRESH_SEC,
        topups=total_topups,
    )

    st.markdown('<div class="section-label">10-Year NAV Projection (at Live XIRR)</div>', unsafe_allow_html=True)
    if irr_val is not None and ending_val > 0:
        rate = irr_val / 100.0
        st.caption(
            f"Projected compounding from current account value (**₹{ending_val:,.0f}**) "
            f"at your current annualized XIRR (**{irr_val:+.2f}% p.a.**), assuming constant returns and no further cash flows."
        )
        proj_rows = []
        for yr in range(1, 11):
            proj_val = ending_val * ((1.0 + rate) ** yr)
            total_gain = proj_val - ending_val
            mult = proj_val / ending_val
            proj_date = end_date + timedelta(days=365 * yr)
            proj_rows.append({
                "Year": f"Year {yr}",
                "Target Date": proj_date.strftime("%b %Y"),
                "Projected Value (₹)": f"₹{proj_val:,.0f}",
                "Est. Gain vs Today (₹)": f"{'+' if total_gain >= 0 else '-'}₹{abs(total_gain):,.0f}",
                "Multiple": f"{mult:.2f}x",
            })
        st.dataframe(pd.DataFrame(proj_rows), use_container_width=True, hide_index=True)
    else:
        st.info("NAV projection will appear automatically once a valid annualized XIRR is calculated.")

    st.markdown('<div class="section-label">Custom Monthly Return & Step-Up Top-Up Projection (Years 1–10)</div>', unsafe_allow_html=True)
    if ending_val > 0:
        sc1, sc2, sc3 = st.columns(3)
        with sc1:
            monthly_pct = st.slider(
                "Target Monthly Return (%)",
                min_value=0.0,
                max_value=15.0,
                value=2.0,
                step=0.25,
                format="%.2f%% / mo",
                key="custom_monthly_return_slider",
            )
        with sc2:
            monthly_topup = st.number_input(
                "Monthly Top-Up (₹, Year 1)",
                min_value=0,
                max_value=1000000,
                value=0,
                step=1000,
                key="custom_monthly_topup_input",
            )
        with sc3:
            step_up_pct = st.slider(
                "Annual Step-Up (%)",
                min_value=0.0,
                max_value=50.0,
                value=10.0,
                step=1.0,
                format="%.0f%% / yr",
                key="custom_step_up_slider",
            )

        m_rate = monthly_pct / 100.0
        eff_annual_pct = ((1.0 + m_rate) ** 12 - 1.0) * 100.0
        st.caption(
            f"Compounding **₹{ending_val:,.0f}** monthly at **{monthly_pct:.2f}% / month** "
            f"(effective annualized rate: **{eff_annual_pct:.2f}% p.a.**) with a **₹{monthly_topup:,.0f}/month** top-up "
            f"stepping up by **{step_up_pct:.0f}%** after every year."
        )

        m_rows = []
        bal = ending_val
        cum_topups = 0.0
        curr_topup = float(monthly_topup)

        for yr in range(1, 11):
            for _ in range(12):
                bal = bal * (1.0 + m_rate) + curr_topup
                cum_topups += curr_topup

            total_invested = ending_val + cum_topups
            total_gain = bal - total_invested
            mult = bal / total_invested if total_invested > 0 else 0.0
            proj_date = end_date + timedelta(days=365 * yr)

            m_rows.append({
                "Year": f"Year {yr} ({yr * 12}m)",
                "Target Date": proj_date.strftime("%b %Y"),
                "Monthly Top-Up (₹)": f"₹{curr_topup:,.0f}",
                "Total Invested (₹)": f"₹{total_invested:,.0f}",
                "Compounded Value (₹)": f"₹{bal:,.0f}",
                "Est. Wealth Gain (₹)": f"{'+' if total_gain >= 0 else '-'}₹{abs(total_gain):,.0f}",
                "Multiple": f"{mult:.2f}x",
            })

            curr_topup = curr_topup * (1.0 + step_up_pct / 100.0)

        st.dataframe(pd.DataFrame(m_rows), use_container_width=True, hide_index=True)

    st.markdown('<div class="section-label">Account Breakdown</div>', unsafe_allow_html=True)
    b1, b2, b3, b4 = st.columns(4)

    nr_cls = "pos" if net_realized_pnl >= 0 else "neg"
    un_cls = "pos" if unrealized_pnl >= 0 else "neg"
    hp_cls = "pos" if snap["holdings_pnl"] >= 0 else "neg"

    with b1:
        st.markdown(f"""
        <div class="mini-card">
            <div class="mini-title">Net Realized P&L</div>
            <div class="mini-val {nr_cls}">₹{net_realized_pnl:+,.0f}</div>
            <div class="mini-sub neu">{realized_source}</div>
        </div>
        """, unsafe_allow_html=True)
    with b2:
        st.markdown(f"""
        <div class="mini-card">
            <div class="mini-title">Live MTM (Unrealized)</div>
            <div class="mini-val {un_cls}">₹{unrealized_pnl:+,.0f}</div>
            <div class="mini-sub neu">{mtm_source}</div>
        </div>
        """, unsafe_allow_html=True)
    with b3:
        st.markdown(f"""
        <div class="mini-card">
            <div class="mini-title">Holdings</div>
            <div class="mini-val">₹{snap['holdings_val']:,.0f}</div>
            <div class="mini-sub {hp_cls}">P&L: ₹{snap['holdings_pnl']:+,.0f}</div>
        </div>
        """, unsafe_allow_html=True)
    with b4:
        st.markdown(f"""
        <div class="mini-card">
            <div class="mini-title">Usable Cash / Margin</div>
            <div class="mini-val">₹{snap['avail_bal']:,.0f}</div>
            <div class="mini-sub neu">Utilized: ₹{snap['utilized']:,.0f}</div>
        </div>
        """, unsafe_allow_html=True)

    st.markdown('<div class="section-label">Reconciliation Check (Opening + Net Realized + Live MTM = Current Value)</div>', unsafe_allow_html=True)

    raw_broker_equity = snap["holdings_val"] + snap["avail_bal"] + snap["blocked_payout"] + snap["utilized"] + snap["pos_unrealized"]
    diff_vs_broker = raw_broker_equity - ending_val

    rec_df = pd.DataFrame([
        {"Component": "1. Opening Account Value (Fixed Dec 9)" if start_date == DEFAULT_START else "1. Opening Account Value", "Amount (₹)": inception_val},
        {"Component": "2. + Net External Top-ups / (Withdrawals)", "Amount (₹)": net_external_flows},
        {"Component": f"3. + Net Realized P&L ({realized_source})", "Amount (₹)": net_realized_pnl},
        {"Component": f"4. + Live MTM ({mtm_source})", "Amount (₹)": unrealized_pnl},
        {"Component": "= Current Portfolio Value (Used in Hero & XIRR)", "Amount (₹)": ending_val},
        {"Component": "Live FIFO API Realized P&L (for comparison)", "Amount (₹)": net_realized_api},
        {"Component": "Broker Snapshot Value (for reference)", "Amount (₹)": raw_broker_equity},
        {"Component": "Difference (Broker Snapshot − Current Value)", "Amount (₹)": diff_vs_broker},
    ])

    tab0, tab1, tab2, tab3, tab4 = st.tabs([
        "Opening ↔ Closing Check",
        "Cash Flows (XIRR)",
        "Opening Reconstruction",
        "Positions (F&O / Intraday / MTF)",
        "Trade History (Net of Charges)",
    ])
    with tab0:
        st.dataframe(rec_df, use_container_width=True, hide_index=True)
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

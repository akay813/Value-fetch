from datetime import date, datetime, timedelta, timezone
import pandas as pd
import streamlit as st
import streamlit.components.v1 as components
from pyxirr import xirr
from dhan_client import DhanClient

IST = timezone(timedelta(hours=5, minutes=30))
DEFAULT_START = date(2026, 12, 9)
REFRESH_SEC = int(st.secrets.get("REFRESH_INTERVAL_SEC", "30"))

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


def compute_trade_wise_pnl(trades: list[dict], snap: dict) -> tuple[float, float, float, list[dict]]:
    """
    Computes FIFO trade-wise realized & unrealized P/L across CNC, MTF, INTRADAY, and MARGIN.
    Separates MTF purchases clearly and returns:
      (total_realized_pnl, total_unrealized_pnl, total_charges, trade_rows)
    """
    total_charges = 0.0
    trade_rows = []
    # Map live prices from holdings + positions for quick lookup
    ltp_lookup = {}
    for h in snap.get("holdings_raw", []):
        sid = str(h.get("securityId", ""))
        px = float(h.get("lastTradedPrice") or h.get("closePrice") or h.get("avgCostPrice") or 0)
        if sid and px > 0:
            ltp_lookup[sid] = px

    # FIFO inventory per (securityId, productType)
    inv: dict[tuple[str, str], list[list[float]]] = {}
    realized_total = 0.0

    # Sort trades chronologically
    sorted_trades = sorted(
        trades,
        key=lambda t: str(t.get("exchangeTime", t.get("createTime", ""))),
    )

    for t in sorted_trades:
        chg = sum(
            float(t.get(k, 0) or 0)
            for k in ("sebiTax", "stt", "brokerageCharges", "serviceTax", "exchangeTransactionCharges", "stampDuty")
        )
        total_charges += chg
        qty = float(t.get("tradedQuantity", 0) or 0)
        price = float(t.get("tradedPrice", 0) or 0)
        side = str(t.get("transactionType", "")).upper()
        prod = str(t.get("productType", "CNC")).upper() or "CNC"
        sec_id = str(t.get("securityId", ""))
        key = (sec_id, prod)
        inv.setdefault(key, [])

        trade_realized = 0.0
        rem = qty
        if side == "BUY":
            # Close any short lots first
            while rem > 0 and inv[key] and inv[key][0][0] < 0:
                lot_q, lot_px = inv[key][0]
                matched = min(rem, abs(lot_q))
                trade_realized += matched * (lot_px - price)
                lot_q += matched
                rem -= matched
                if abs(lot_q) < 1e-6:
                    inv[key].pop(0)
                else:
                    inv[key][0][0] = lot_q
            if rem > 0:
                inv[key].append([rem, price])
        elif side == "SELL":
            # Close any long lots first
            while rem > 0 and inv[key] and inv[key][0][0] > 0:
                lot_q, lot_px = inv[key][0]
                matched = min(rem, lot_q)
                trade_realized += matched * (price - lot_px)
                lot_q -= matched
                rem -= matched
                if abs(lot_q) < 1e-6:
                    inv[key].pop(0)
                else:
                    inv[key][0][0] = lot_q
            if rem > 0:
                inv[key].append([-rem, price])

        realized_total += trade_realized

        trade_rows.append({
            "Time": t.get("exchangeTime", t.get("createTime", "")),
            "Symbol": t.get("customSymbol", sec_id),
            "Product": f"{prod} (Funded)" if prod == "MTF" else prod,
            "Segment": t.get("exchangeSegment", ""),
            "Side": side,
            "Qty": int(qty),
            "Price (₹)": price,
            "Realized P&L (₹)": round(trade_realized, 2),
            "Charges (₹)": round(chg, 2),
        })

    # Unrealized P&L on holdings + open positions
    unrealized_total = snap["holdings_pnl"] + snap["pos_unrealized"]
    # Also include today's realized positions P&L if not already in trades
    if abs(realized_total) < 1e-6 and abs(snap["pos_realized"]) > 0:
        realized_total = snap["pos_realized"]

    return realized_total, unrealized_total, total_charges, trade_rows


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

        <!-- LINE 1: ONLY RETURN % AND IRR -->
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

        <!-- LINE 2: TOTAL ACCOUNT VALUE AND INVESTED AMOUNT -->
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


# Compact horizon selector at the very top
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

    # 1. TWO-ROW HERO ROLLING NUMBERS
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

    # 2. NAV PROJECTION TABLE (1 TO 10 YEARS AT LIVE XIRR)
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

    # 3. CUSTOM MONTHLY RETURN % COMPACTOR (SLIDER + 1 TO 10 YEAR TABLE)
    st.markdown('<div class="section-label">Custom Monthly Return Projection (Years 1–10)</div>', unsafe_allow_html=True)
    if ending_val > 0:
        monthly_pct = st.slider(
            "Target Monthly Return (%)",
            min_value=0.0,
            max_value=15.0,
            value=2.0,
            step=0.25,
            format="%.2f%% / month",
            key="custom_monthly_return_slider",
        )
        m_rate = monthly_pct / 100.0
        eff_annual_pct = ((1.0 + m_rate) ** 12 - 1.0) * 100.0
        st.caption(
            f"Compounding **₹{ending_val:,.0f}** monthly at **{monthly_pct:.2f}% / month** "
            f"(effective annualized rate: **{eff_annual_pct:.2f}% p.a.**) with no additional cash flows."
        )
        m_rows = []
        for yr in range(1, 11):
            months = yr * 12
            proj_val = ending_val * ((1.0 + m_rate) ** months)
            total_gain = proj_val - ending_val
            mult = proj_val / ending_val
            proj_date = end_date + timedelta(days=365 * yr)
            m_rows.append({
                "Year": f"Year {yr} ({months}m)",
                "Target Date": proj_date.strftime("%b %Y"),
                "Compounded Value (₹)": f"₹{proj_val:,.0f}",
                "Est. Gain vs Today (₹)": f"{'+' if total_gain >= 0 else '-'}₹{abs(total_gain):,.0f}",
                "Multiple": f"{mult:.2f}x",
            })
        st.dataframe(pd.DataFrame(m_rows), use_container_width=True, hide_index=True)

    # 4. CLEAN ACCOUNT BREAKDOWN (BOTTOM)
    st.markdown('<div class="section-label">Account Breakdown</div>', unsafe_allow_html=True)
    b1, b2, b3, b4 = st.columns(4)

    hp_cls = "pos" if snap["holdings_pnl"] >= 0 else "neg"
    pp_cls = "pos" if snap["pos_total_pnl"] >= 0 else "neg"

    with b1:
        st.markdown(f"""
        <div class="mini-card">
            <div class="mini-title">Holdings</div>
            <div class="mini-val">₹{snap['holdings_val']:,.0f}</div>
            <div class="mini-sub {hp_cls}">P&L: ₹{snap['holdings_pnl']:+,.0f}</div>
        </div>
        """, unsafe_allow_html=True)
    with b2:
        st.markdown(f"""
        <div class="mini-card">
            <div class="mini-title">Usable Cash</div>
            <div class="mini-val">₹{snap['avail_bal']:,.0f}</div>
            <div class="mini-sub neu">SOD: ₹{snap['sod_limit']:,.0f}</div>
        </div>
        """, unsafe_allow_html=True)
    with b3:
        st.markdown(f"""
        <div class="mini-card">
            <div class="mini-title">Utilized Margin</div>
            <div class="mini-val">₹{snap['utilized']:,.0f}</div>
            <div class="mini-sub neu">Collateral: ₹{snap['collateral']:,.0f}</div>
        </div>
        """, unsafe_allow_html=True)
    with b4:
        st.markdown(f"""
        <div class="mini-card">
            <div class="mini-title">Today's Positions P&L</div>
            <div class="mini-val {pp_cls}">₹{snap['pos_total_pnl']:+,.0f}</div>
            <div class="mini-sub neu">Unrealized: ₹{snap['pos_unrealized']:+,.0f}</div>
        </div>
        """, unsafe_allow_html=True)

    # 5. RECONCILIATION CHECK: OPENING + NET FLOWS + REALIZED + UNREALIZED - CHARGES == CLOSING
    st.markdown('<div class="section-label">Reconciliation Check (Opening + Trade P&L = Closing)</div>', unsafe_allow_html=True)

    realized_pnl, unrealized_pnl, total_charges, trade_rows = compute_trade_wise_pnl(trades, snap)
    expected_closing = (
        inception_val
        + total_topups
        - total_withdrawals
        + realized_pnl
        + unrealized_pnl
        - total_charges
    )
    diff = ending_val - expected_closing
    if abs(diff) <= 500:
        st.success(f"Reconciliation Match: Expected Closing **₹{expected_closing:,.2f}** vs Actual Live Value **₹{ending_val:,.2f}** (Difference: **₹{diff:+,.2f}**)")
    else:
        st.warning(
            f"Reconciliation Gap: Expected Closing **₹{expected_closing:,.2f}** vs Actual Live Value **₹{ending_val:,.2f}** "
            f"(Gap: **₹{diff:+,.2f}**). Gaps typically come from MTF funded value, prior-day closed F&O/MCX P&L, or ledger timing."
        )

    rec_df = pd.DataFrame([
        {"Component": "1. Opening Account Value", "Amount (₹)": inception_val},
        {"Component": "2. + Net External Top-ups / (Withdrawals)", "Amount (₹)": total_topups - total_withdrawals},
        {"Component": "3. + Trade-Wise Realized P&L (incl. MTF/F&O)", "Amount (₹)": realized_pnl},
        {"Component": "4. + Unrealized P&L (Holdings + Open Positions)", "Amount (₹)": unrealized_pnl},
        {"Component": "5. − Trade Charges (STT, Brokerage, Taxes)", "Amount (₹)": -total_charges},
        {"Component": "= Expected Closing Value", "Amount (₹)": expected_closing},
        {"Component": "Actual Live Account Value", "Amount (₹)": ending_val},
        {"Component": "Reconciliation Variance (Actual − Expected)", "Amount (₹)": diff},
    ])

    tab0, tab1, tab2, tab3, tab4 = st.tabs([
        "Opening ↔ Closing Check",
        "Cash Flows (XIRR)",
        "Opening Reconstruction",
        "Positions (F&O / Intraday / MTF)",
        "Trade History (MTF Flagged)",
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

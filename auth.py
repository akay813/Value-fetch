import streamlit as st


def get_valid_token(force_refresh: bool = False) -> str:
    """
    Returns the Dhan access token directly from Streamlit Secrets.
    No TOTP, PIN, or rate-limit cooldowns.
    """
    token = st.secrets.get("DHAN_ACCESS_TOKEN", "").strip()
    if not token:
        raise RuntimeError(
            "DHAN_ACCESS_TOKEN is missing. Add it in Streamlit Cloud → App settings → Secrets."
        )
    if force_refresh:
        raise RuntimeError(
            "Dhan returned 401 (token expired or invalid). "
            "Generate a new token on web.dhan.co and update DHAN_ACCESS_TOKEN in Streamlit Secrets."
        )
    return token

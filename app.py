from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st
import logging
import pydeck as pdk

from src.api import OpenSkyError
from src.config import AIRPORTS, REFRESH_SECONDS
from src.pipeline import get_aircraft
from src.rules import RULES, run_rules
from src import storage
from src.icons import ICON_AIRBORNE, ICON_ALERT, ICON_GROUND

TIMEZONE = ZoneInfo("America/New_York")
COLOR_AIRBORNE = "#30b41f"
COLOR_GROUND = "#868e96"
COLOR_ALERT = "#e03131"

logger = logging.getLogger(__name__)

st.set_page_config(page_title="DMV Airspace Monitor", page_icon="✈️", layout="wide")


@st.cache_data(ttl=REFRESH_SECONDS, show_spinner="Fetching live aircraft...")
def load_data():
    """Fetch, flag and record one snapshot. Cached, so every viewer shares it."""
    df = get_aircraft()
    alerts = run_rules(df)
    if not df.empty:
        try:
            storage.save_snapshot(df, alerts)
        except Exception:  # history is a bonus; it must never break the live view
            logger.exception("Could not save snapshot")
    return df, alerts, datetime.now(TIMEZONE)

def safe_name(row):
    name = row["callsign"] if pd.notna(row["callsign"]) else row["icao24"]
    return "".join(ch for ch in str(name) if ch.isalnum())






#Load data

st.title("DMV Airspace Monitor")
st.caption("Live ADS-B traffic around the DMV airports via the OpenSky Network API.")


#Sidebar

with st.sidebar:
    st.header("Filters")
    selected = st.multiselect("Airports", options=list(AIRPORTS), default=list(AIRPORTS))
    show_ground = st.toggle("Include aircraft on the ground", value=True)
    if st.button("Refresh now"):
        st.cache_data.clear()
        st.rerun()
st.caption(f"Data refreshes at most every {REFRESH_SECONDS} seconds to respect OpenSky's credit limits.")


try:
    df, alerts, fetched_at = load_data()
except OpenSkyError as exc:
    st.error(f"Live data is unavailable right now: {exc}")
    st.stop()

    if df.empty:
        st.info("No aircraft found near the three airports right now.")
        st.stop()

st.caption(f"Last updated {fetched_at:%H:%M:%S %Z}")


#Apply filters

view = df[df["airport"].isin(selected)]
if not show_ground:
    view = view[~view["on_ground"]]
alerts_view = alerts[alerts["Airport"].isin(selected)]

#Alert banner
high = alerts_view[alerts_view["Severity"] == "High"]
for _, alert in high.iterrows():
    st.error(f"HIGH: {safe_name(alert)} near {alert['Airport']}. {alert['Detail']}")
lower = len(alerts_view) - len(high)
if lower:
    st.warning(f"{lower} lower-severity flags. See the alerts tab.")


#Metrics

cols = st.columns(len(AIRPORTS) + 1)
cols[0].metric("Aircraft tracked", len(view))
for col, code in zip(cols[1:], AIRPORTS):
    subset = view[view["airport"] == code]
    col.metric(code, len(subset), help=f"{int((~subset['on_ground']).sum())} airborne")

#Tabs
tab_map, tab_aircraft, tab_alerts, tab_trends = st.tabs(["Live map", "Aircraft", "Alerts", "Trends"])

with tab_map:
    if view.empty:
        st.info("No aircraft match the current filters.")
    else:
        # Build one small table just for the map: position, heading, and
        # which icon each aircraft should use.
        map_df = view[["icao24", "callsign", "latitude", "longitude", "on_ground", "true_track"]].copy()

        # No heading data (true_track is None) -> point the icon north rather
        # than crash or draw nothing.
        map_df["true_track"] = map_df["true_track"].fillna(0) % 360

        alert_icaos = set(alerts_view["icao24"])

        def pick_icon(row):
            if row["icao24"] in alert_icaos:
                return ICON_ALERT
            return ICON_GROUND if row["on_ground"] else ICON_AIRBORNE

        # IconLayer expects one icon spec per row in a single column.
        # anchorY is half the icon's height, so it's centered on the aircraft's
        # actual position rather than hanging below it.
        map_df["icon_data"] = map_df.apply(
    lambda r: {
        "url": pick_icon(r),
        "width": 64,
        "height": 64,
        "anchorY": 32,
        "id": "alert" if r["icao24"] in alert_icaos else ("ground" if r["on_ground"] else "air"),
    },
    axis=1,
        )

        layer = pdk.Layer(
    "IconLayer",
    data=map_df,
    get_icon="icon_data",
    get_position=["longitude", "latitude"],
    get_angle="true_track",
    get_size=20,
    size_units="pixels",
    size_scale=1,
    size_min_pixels=14,
    size_max_pixels=26,
    pickable=True,
    id="aircraft",
    )

        view_state = pdk.ViewState(
            latitude=map_df["latitude"].mean(),
            longitude=map_df["longitude"].mean(),
            zoom=9,
        )

        event = st.pydeck_chart(
            pdk.Deck(layers=[layer], initial_view_state=view_state, map_style="road"),
            on_select="rerun",
            selection_mode="single-object",
            key="aircraft_map",
        )

        st.caption("Blue: airborne. Gray: on the ground. Red: flagged by a rule. Click a plane for details.")

        # event.selection.indices is a dict keyed by layer id, e.g. {"aircraft": [3]}
        clicked = event.selection.get("indices", {}).get("aircraft", [])
        if clicked:
            clicked_icao = map_df.iloc[clicked[0]]["icao24"]
            detail = view[view["icao24"] == clicked_icao].iloc[0]
            is_flagged = clicked_icao in alert_icaos

            st.subheader(safe_name(detail))
            cols = st.columns(4)
            cols[0].metric("Airport", detail["airport"])
            cols[1].metric("Altitude (ft)", "—" if pd.isna(detail["altitude_ft"]) else f"{detail['altitude_ft']:.0f}")
            cols[2].metric("Speed (kts)", f"{detail['velocity_kts']:.0f}")
            cols[3].metric("Squawk", detail["squawk"] if pd.notna(detail["squawk"]) else "—")
            if is_flagged:
                st.error("This aircraft is currently flagged. See the Alerts tab for details.")
        else:
            st.caption("No aircraft selected.")

with tab_aircraft:
    table = view[
        ["callsign", "airport", "altitude_ft", "velocity_kts", "vertical_rate_fpm",
         "squawk", "on_ground", "origin_country", "last_contact_time"]
    ].round({"altitude_ft": 0, "velocity_kts": 0, "vertical_rate_fpm": 0})
    st.dataframe(table.sort_values(["airport", "callsign"]), hide_index=True)

with tab_alerts:
    if alerts_view.empty:
        st.success("No rules triggered right now.")
    else:
        st.dataframe(
            alerts_view[["severity", "rule", "callsign", "airport", "detail"]],
            hide_index=True,
        )
    st.subheader("What each rule means")
    for rule in RULES:
        with st.expander(f"{rule['name']} ({rule['severity']})"):
            st.write(rule["description"])
            st.caption(f"Where it can be wrong: {rule['limitation']}")

with tab_trends:
    counts = storage.load_hourly_counts()
    if counts.empty:
        st.info("History builds up while the dashboard or the collector is running.")
    else:
        st.subheader("Average aircraft per airport, by hour")
        st.line_chart(counts)
        alert_counts = storage.load_alert_counts()
        if not alert_counts.empty:
            st.subheader("Alerts per hour, by rule")
            st.bar_chart(alert_counts)
    recent = storage.load_recent_alerts()
    if not recent.empty:
        st.subheader("Recent alerts")
        st.dataframe(recent, hide_index=True)
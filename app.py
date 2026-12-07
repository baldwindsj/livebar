"""Live Bar Streamlit app.
Phone menu:  https://your-app.streamlit.app
Dashboard:   https://your-app.streamlit.app/?view=dashboard
Bar screen:  https://your-app.streamlit.app/?view=bar
Kitchen:     https://your-app.streamlit.app/?view=kitchen"""
import io
import time
import altair as alt
import pandas as pd
import qrcode
import requests
import streamlit as st

API = st.secrets["API_URL"].rstrip("/")
APP_URL = st.secrets.get("APP_URL", "")
VIEW = st.query_params.get("view", "menu")

st.set_page_config(page_title="Live Bar", page_icon="🍹",
                   layout="wide" if VIEW in ("dashboard", "bar", "kitchen") else "centered")


def money(cents):
    return f"${int(cents) / 100:,.2f}"


def call(method, path, **kw):
    # New AWS accounts can run only 5 Lambdas at once; retry if AWS says "too busy" (429)
    for attempt in range(4):
        r = requests.request(method, API + path, timeout=5, **kw)
        if r.status_code not in (429, 503):
            return r
        time.sleep(0.3 * (attempt + 1))
    return r


@st.cache_data(ttl=2, show_spinner=False)
def fetch_json(path):
    # Shared by ALL visitors: 30 phones refreshing = 1 Lambda call every 2 seconds, not 30
    r = call("GET", path)
    r.raise_for_status()
    return r.json()


def api_get(path):
    try:
        return fetch_json(path)
    except requests.RequestException:
        st.warning("Reconnecting to the bar…")
        return None


# ---------------- phone menu ----------------
def place(item):
    now = time.time()
    if now - st.session_state.get("last_order", 0) < 2:  # stop one person draining the bar
        st.toast("Easy there, one drink at a time! 🍹")
        return
    st.session_state["last_order"] = now
    r = call("POST", "/order", json={
        "customer": st.session_state.get("name") or "Guest",
        "items": {item["item_id"]: 1}})
    if r.status_code == 200:
        st.toast(f"✅ {item['name']} ordered!")
    elif r.status_code == 409:
        st.toast(f"😬 Too slow — {item['name']} just got 86'd!")
    else:
        st.toast("Something went wrong, try again")


@st.fragment(run_every=3)
def live_menu():
    items = api_get("/menu")
    if not items:
        return
    for cat in sorted({i["category"] for i in items}):
        st.subheader(cat)
        for i in [x for x in items if x["category"] == cat]:
            if i["stock"] > 0:
                low = f"  ·  only {i['stock']} left!" if i["stock"] <= 3 else ""
                if st.button(f"{i['name']}  ·  {money(i['price_cents'])}{low}",
                             key=i["item_id"], width="stretch"):
                    place(i)
            else:
                st.button(f"🚫 {i['name']}  ·  86'd", key=i["item_id"],
                          disabled=True, width="stretch")


def menu_page():
    st.title("🍹 Live Bar")
    st.text_input("Your name (shows on the big screen)", max_chars=20, key="name")
    st.caption("Tap a drink to order it. Items disappear when they sell out!")
    live_menu()


# ---------------- dashboard ----------------
@st.fragment(run_every=2)
def live_dashboard():
    d = api_get("/dashboard")
    if not d:
        return
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Revenue", money(d["revenue_cents"]))
    c2.metric("Orders", d["order_count"])
    c3.metric("Orders (last 60s)", d["orders_last_min"])
    c4.metric("Rejected orders", d["rejected"]["count"])

    menu = pd.DataFrame(d["menu"])
    left, right = st.columns([3, 2])
    with left:
        st.subheader("🏆 Top sellers")
        st.altair_chart(alt.Chart(menu).mark_bar().encode(
            x=alt.X("sold:Q", title="Sold"), y=alt.Y("name:N", sort="-x", title=None)),
            width="stretch")
        st.subheader("📈 Orders per minute (last 15 min)")
        st.line_chart(pd.Series(d["per_minute"], index=range(-14, 1), name="orders"))
    with right:
        st.subheader("🚨 Inventory")
        alerts = 0
        for m in sorted(d["menu"], key=lambda m: m["stock"]):
            if m["stock"] == 0:
                st.error(f"86'd: {m['name']}")
                alerts += 1
            elif m["stock"] <= 3:
                st.warning(f"Low: {m['name']} ({m['stock']} left)")
                alerts += 1
        if not alerts:
            st.success("All items stocked")
        st.subheader("🧾 Ticket feed")
        for o in d["recent"]:
            items = ", ".join(f"{l['qty']}× {l['name']}" for l in o["items"])
            tag = " 🤖" if o.get("source") == "sim" else ""
            st.markdown(f"**{o['customer']}**{tag} — {items} · {money(o['total_cents'])}")
        if d["rejected"]["latest"]:
            st.caption("Last rejected: " + " | ".join(d["rejected"]["latest"]))


# ---------------- kitchen / bar screens ----------------
STATION_INFO = {"bar": ("🍸", "Bar"), "kitchen": ("🔥", "Kitchen")}


def ago(sec):
    return f"{sec}s ago" if sec < 60 else f"{sec // 60} min ago"


@st.fragment(run_every=2)
def live_tickets(station):
    d = api_get(f"/tickets?station={station}")
    if d is None:
        return
    bumped = st.session_state.setdefault("bumped", set())
    tix = [t for t in d["open"] if t["order_id"] not in bumped]  # hide instantly after Done
    oldest = tix[0]["age"] if tix else 0
    c1, c2, c3 = st.columns(3)
    c1.metric("Open tickets", len(tix))
    c2.metric("Oldest wait", ago(oldest) if tix else "—")
    c3.metric("Done", d["done"] + len(bumped & {t["order_id"] for t in d["open"]}))
    if not tix:
        st.success("All caught up! 🎉")
        return
    cols = st.columns(3)
    for n, t in enumerate(tix):
        with cols[n % 3].container(border=True):
            late = t["age"] >= 180  # a real kitchen display turns red after a few minutes
            when = f":red[**{ago(t['age'])}**]" if late else ago(t["age"])
            tag = " 🤖" if t["source"] == "sim" else ""
            st.markdown(f"**{t['customer']}**{tag} · {when}")
            for l in t["items"]:
                st.markdown(f"### {l['qty']}× {l['name']}")
            if st.button("✅ Done", key=f"done_{t['order_id']}", width="stretch"):
                r = call("POST", "/bump", json={"order_id": t["order_id"], "station": station})
                if r.ok:
                    bumped.add(t["order_id"])
                    st.rerun(scope="fragment")
                else:
                    st.toast("Couldn't mark it done, try again")


def station_page(station):
    icon, name = STATION_INFO[station]
    st.title(f"{icon} {name} Tickets")
    st.caption("Oldest orders first. Tap ✅ Done when an order is made.")
    live_tickets(station)


def dashboard_page():
    st.title("🍹 Live Bar — Manager Dashboard")
    with st.sidebar:
        if APP_URL:
            buf = io.BytesIO()
            qrcode.make(APP_URL).save(buf)
            st.image(buf.getvalue(), caption="Scan to order!")
        with st.expander("Admin"):
            key = st.text_input("Admin key", type="password")
            if st.button("🔄 Reset bar (restock + clear orders)"):
                r = requests.post(API + "/reset", json={"key": key}, timeout=30)
                st.write("Done!" if r.ok else r.text)
    live_dashboard()


if VIEW == "dashboard":
    dashboard_page()
elif VIEW in STATION_INFO:
    station_page(VIEW)
else:
    menu_page()

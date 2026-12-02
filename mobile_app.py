import base64
import datetime
import hashlib
import hmac
import json
import time
import requests
import streamlit as st

st.set_page_config(
    page_title="네이버 광고 하남 6개 사업장 통합 제어판",
    page_icon="🚜",
    layout="wide",
)

# ▼ PC 제어판처럼 촘촘하고 깔끔하게 보이도록 여백·배지 스타일 적용
st.markdown(
    """
    <style>
    .block-container { padding-top: 1.5rem; padding-bottom: 2rem; max-width: 1500px; }
    .tbl-header {
        background-color: #F0F2F5; color: #333333; font-weight: 700;
        font-size: 13px; text-align: center; padding: 8px 4px; border-radius: 4px;
    }
    .badge-manual { background:#E3F2FD; color:#1565C0; padding:3px 8px; border-radius:4px; font-weight:700; font-size:12px; display:inline-block; }
    .badge-auto   { background:#FFF3E0; color:#E65100; padding:3px 8px; border-radius:4px; font-weight:700; font-size:12px; display:inline-block; }
    .badge-on     { background:#03C75A; color:#FFFFFF; padding:3px 10px; border-radius:4px; font-weight:700; font-size:12px; display:inline-block; }
    .badge-off    { background:#E53935; color:#FFFFFF; padding:3px 10px; border-radius:4px; font-weight:700; font-size:12px; display:inline-block; }
    .cell-text    { font-size: 13px; padding-top: 6px; }
    .cell-center  { font-size: 13px; padding-top: 6px; text-align: center; }
    .cell-blue    { font-size: 13px; padding-top: 6px; text-align: center; color: #1565C0; font-weight: 700; }
    .row-divider  { margin: 4px 0 6px 0; border-bottom: 1px solid #ECEFF1; }
    div[data-testid="stHorizontalBlock"] { align-items: center; }
    </style>
    """,
    unsafe_allow_html=True,
)

BASE_URL = "https://api.searchad.naver.com"
PEAK_BID = 2500
NORMAL_BID = 1000
NIGHT_BID = 50
MAX_BID_LIMIT = 3000
DEFAULT_DAILY_BUDGET = 30000


class NaverAdClient:
    def __init__(self, name, customer_id, api_key, secret_key):
        self.name = name
        self.customer_id = str(customer_id).strip()
        self.api_key = str(api_key).strip()
        self.secret_key = str(secret_key).strip()

    def is_configured(self):
        return bool(self.customer_id and self.api_key and self.secret_key)

    def _headers(self, method, uri):
        timestamp = str(round(time.time() * 1000))
        message = f"{timestamp}.{method}.{uri}"
        signature = base64.b64encode(
            hmac.new(
                self.secret_key.encode("utf-8"),
                message.encode("utf-8"),
                hashlib.sha256,
            ).digest()
        ).decode("ascii")
        return {
            "Content-Type": "application/json; charset=UTF-8",
            "X-Timestamp": timestamp,
            "X-API-KEY": self.api_key.encode("ascii").decode("ascii"),
            "X-Customer": self.customer_id.encode("ascii").decode("ascii"),
            "X-Signature": signature,
        }

    def request(self, method, uri, params=None, body=None):
        res = requests.request(
            method,
            BASE_URL + uri,
            headers=self._headers(method, uri),
            params=params,
            json=body,
            timeout=10,
        )
        if not res.ok:
            raise Exception(f"{res.status_code} | {res.text}")
        return res.json() if res.text else {}

    def get_bizmoney(self):
        return int(self.request("GET", "/billing/bizmoney").get("bizmoney", 0))

    def get_campaigns(self):
        return self.request("GET", "/ncc/campaigns")

    def get_adgroups(self):
        return self.request("GET", "/ncc/adgroups")

    def get_stats_by_ids(self, ids, since, until):
        stats_map = {item_id: (0, 0, 0) for item_id in ids}
        if not ids:
            return stats_map
        params = {
            "ids": ",".join(ids),
            "fields": json.dumps(["impCnt", "clkCnt", "salesAmt"]),
            "timeRange": json.dumps({"since": since, "until": until}),
        }
        data = self.request("GET", "/stats", params=params)
        for r in data.get("data", []):
            item_id = r.get("id")
            if item_id in stats_map:
                stats_map[item_id] = (
                    int(r.get("impCnt", 0)),
                    int(r.get("clkCnt", 0)),
                    int(round(float(r.get("salesAmt", 0)))),
                )
        return stats_map

    def set_all_campaigns_budget(self, daily_budget: int):
        for camp in self.get_campaigns():
            cid = camp["nccCampaignId"]
            camp["dailyBudget"] = int(daily_budget)
            camp["useDailyBudget"] = True
            self.request("PUT", f"/ncc/campaigns/{cid}", params={"fields": "budget"}, body=camp)

    def set_all_campaigns_lock(self, pause: bool):
        for camp in self.get_campaigns():
            cid = camp["nccCampaignId"]
            if camp.get("userLock") != pause:
                camp["userLock"] = pause
                self.request("PUT", f"/ncc/campaigns/{cid}", params={"fields": "userLock"}, body=camp)

    def set_auto_adgroups_lock(self, pause: bool):
        for grp in self.get_adgroups():
            if "자동" in grp.get("name", "") and grp.get("userLock", False) != pause:
                gid = grp["nccAdgroupId"]
                grp["userLock"] = pause
                self.request("PUT", f"/ncc/adgroups/{gid}", params={"fields": "userLock"}, body=grp)

    def set_single_adgroup_lock(self, adgroup_id, pause: bool):
        grp = self.request("GET", f"/ncc/adgroups/{adgroup_id}")
        if grp.get("userLock", False) != pause:
            grp["userLock"] = pause
            self.request("PUT", f"/ncc/adgroups/{adgroup_id}", params={"fields": "userLock"}, body=grp)

    def set_single_adgroup_bid(self, adgroup_id, bid_amount: int):
        target = min(max(int(bid_amount), 50), MAX_BID_LIMIT)
        grp = self.request("GET", f"/ncc/adgroups/{adgroup_id}")
        grp["bidAmt"] = target
        self.request("PUT", f"/ncc/adgroups/{adgroup_id}", params={"fields": "bidAmt"}, body=grp)

    def set_all_adgroups_bid(self, bid_amount: int):
        target = min(max(int(bid_amount), 50), MAX_BID_LIMIT)
        for grp in self.get_adgroups():
            if "자동" in grp.get("name", ""):
                continue
            gid = grp["nccAdgroupId"]
            grp["bidAmt"] = target
            try:
                self.request("PUT", f"/ncc/adgroups/{gid}", params={"fields": "bidAmt"}, body=grp)
            except Exception as e:
                if "AdVoost is ON" not in str(e) and "3755" not in str(e):
                    raise e


def get_date_range(period_label):
    kst = datetime.timezone(datetime.timedelta(hours=9))
    today = datetime.datetime.now(kst).date()
    if period_label == "어제":
        d = today - datetime.timedelta(days=1)
        return d.strftime("%Y-%m-%d"), d.strftime("%Y-%m-%d")
    elif period_label == "최근 7일":
        return (today - datetime.timedelta(days=7)).strftime("%Y-%m-%d"), today.strftime("%Y-%m-%d")
    elif period_label == "이번 달":
        return today.replace(day=1).strftime("%Y-%m-%d"), today.strftime("%Y-%m-%d")
    s = today.strftime("%Y-%m-%d")
    return s, s


# ▼ 비밀번호 잠금 화면
if "authenticated" not in st.session_state:
    st.session_state.authenticated = False

if not st.session_state.authenticated:
    _, mid, _ = st.columns([1, 1.5, 1])
    with mid:
        st.title("🔒 하남 지게차 광고 제어판")
        pw = st.text_input("접속 비밀번호를 입력하세요", type="password")
        if st.button("로그인", use_container_width=True, type="primary"):
            if pw == str(st.secrets.get("APP_PASSWORD", "1234")):
                st.session_state.authenticated = True
                st.rerun()
            else:
                st.error("비밀번호가 일치하지 않습니다.")
    st.stop()


# ▼ 계정 로드
try:
    raw_accounts = st.secrets["ACCOUNTS_JSON"]
    accounts = json.loads(raw_accounts) if isinstance(raw_accounts, str) else raw_accounts
except Exception as e:
    st.error(f"Secrets 설정 오류: {e}")
    st.stop()

clients = {
    acc["name"]: NaverAdClient(acc["name"], acc["customer_id"], acc["api_key"], acc["secret_key"])
    for acc in accounts
}

# ▼ 상단 헤더 (PC 제어판 스타일)
h1, h2, h3 = st.columns([5, 1.5, 1.2])
with h1:
    st.markdown(
        "<h3 style='color:#03C75A; margin:0;'>N &nbsp;네이버 광고 하남 6개 사업장 통합 제어판</h3>",
        unsafe_allow_html=True,
    )
with h2:
    period = st.selectbox("조회 기간", ["오늘", "어제", "최근 7일", "이번 달"], label_visibility="collapsed")
with h3:
    if st.button("🔄 새로고침", use_container_width=True):
        st.rerun()

# ▼ 상단 일괄 제어 툴바
t1, t2, t3, t4, t5, t6, t7, t8 = st.columns([1.2, 1.2, 1.3, 1.3, 1.2, 1.2, 1.1, 1.2])
with t1:
    if st.button("🟢 전체 켜기", use_container_width=True):
        with st.spinner("전체 켜는 중..."):
            for c in clients.values():
                if c.is_configured():
                    c.set_all_campaigns_lock(False)
        st.rerun()
with t2:
    if st.button("🔴 전체 중지", use_container_width=True):
        with st.spinner("전체 중지 중..."):
            for c in clients.values():
                if c.is_configured():
                    c.set_all_campaigns_lock(True)
        st.rerun()
with t3:
    if st.button("▶ 자동입찰 시작", use_container_width=True):
        with st.spinner("자동입찰 시작 중..."):
            for c in clients.values():
                if c.is_configured():
                    c.set_auto_adgroups_lock(False)
        st.rerun()
with t4:
    if st.button("⏸ 자동입찰 중지", use_container_width=True):
        with st.spinner("자동입찰 중지 중..."):
            for c in clients.values():
                if c.is_configured():
                    c.set_auto_adgroups_lock(True)
        st.rerun()
with t5:
    if st.button(f"🔥 집중 {PEAK_BID:,}원", use_container_width=True):
        with st.spinner("집중 입찰가 적용 중..."):
            for c in clients.values():
                if c.is_configured():
                    c.set_all_campaigns_lock(False)
                    c.set_all_adgroups_bid(PEAK_BID)
        st.rerun()
with t6:
    if st.button(f"🌙 야간 {NIGHT_BID}원", use_container_width=True):
        with st.spinner("야간 최저가 적용 중..."):
            for c in clients.values():
                if c.is_configured():
                    c.set_all_campaigns_lock(False)
                    c.set_all_adgroups_bid(NIGHT_BID)
        st.rerun()
with t7:
    daily_budget = st.number_input("일예산", min_value=1000, max_value=500000, value=DEFAULT_DAILY_BUDGET, step=1000, label_visibility="collapsed")
with t8:
    if st.button("일예산 적용", use_container_width=True):
        with st.spinner("하루 예산 적용 중..."):
            for c in clients.values():
                if c.is_configured():
                    c.set_all_campaigns_budget(daily_budget)
        st.toast(f"전체 일예산 {daily_budget:,}원 적용 완료")

st.markdown("<div style='height:8px;'></div>", unsafe_allow_html=True)

# ▼ 데이터 동기화
since, until = get_date_range(period)
rows = []
total_imp = total_clk = total_cost = 0

with st.spinner("6개 사업장 데이터 불러오는 중..."):
    for acc in accounts:
        name = acc["name"]
        client = clients[name]
        if not client.is_configured():
            continue
        try:
            biz = client.get_bizmoney()
            camp_lock = {c["nccCampaignId"]: c.get("userLock", False) for c in client.get_campaigns()}
            adgroups = client.get_adgroups()
            adgroups.sort(key=lambda g: (1 if "자동" in g.get("name", "") else 0, g.get("name", "")))
            stats = client.get_stats_by_ids([g["nccAdgroupId"] for g in adgroups], since, until)

            for idx, g in enumerate(adgroups):
                gid = g["nccAdgroupId"]
                gname = g.get("name", "")
                is_auto = "자동" in gname
                is_active = (not g.get("userLock", True)) and (not camp_lock.get(g.get("nccCampaignId"), False))
                bid = int(g.get("bidAmt", 0))
                imp, clk, cost = stats.get(gid, (0, 0, 0))
                ctr = (clk / imp * 100.0) if imp > 0 else 0.0
                avg_cpc = int(round(cost / clk)) if clk > 0 else 0
                total_imp += imp
                total_clk += clk
                total_cost += cost
                rows.append({
                    "acc_name": name, "is_first": (idx == 0),
                    "gid": gid, "gname": gname, "is_auto": is_auto,
                    "is_active": is_active, "bid": bid,
                    "imp": imp, "clk": clk, "ctr": ctr,
                    "cost": cost, "avg_cpc": avg_cpc, "biz": biz,
                })
        except Exception as e:
            st.error(f"{name} 조회 오류: {e}")

# ▼ 요약 한 줄 표시
kst_now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9))).strftime("%Y-%m-%d %H:%M:%S")
total_ctr = (total_clk / total_imp * 100.0) if total_imp > 0 else 0.0
st.caption(
    f"조회 기준: **{period} ({since} ~ {until})** | 최근 갱신: {kst_now} | "
    f"총 노출 **{total_imp:,}** · 총 클릭 **{total_clk:,}** · 클릭률 **{total_ctr:.2f}%** · 총 광고비 **{total_cost:,}원**"
)

# ▼ 메인 표 헤더 (PC 제어판 10개 컬럼 그대로)
col_widths = [1.2, 2.3, 0.7, 0.7, 1.8, 1.0, 0.8, 1.7, 1.1, 1.3]
headers = ["사업장명", "광고그룹명", "방식", "상태", "입찰가(원)", "노출 / 클릭", "클릭률", "광고비 (평균 CPC)", "비즈머니", "그룹 제어"]
h_cols = st.columns(col_widths)
for col, title in zip(h_cols, headers):
    col.markdown(f"<div class='tbl-header'>{title}</div>", unsafe_allow_html=True)

st.markdown("<div class='row-divider'></div>", unsafe_allow_html=True)

hide_auto = st.checkbox("자동입찰 그룹 숨기기", value=True)

# ▼ 메인 표 데이터 행
for r in rows:
    if hide_auto and r["is_auto"]:
        continue
    cols = st.columns(col_widths)
    acc_name = r["acc_name"]
    gid = r["gid"]

    # 1. 사업장명
    if r["is_first"]:
        cols[0].markdown(f"<div class='cell-text'><b>{acc_name}</b></div>", unsafe_allow_html=True)
    else:
        cols[0].markdown("<div class='cell-text' style='color:#999999; padding-left:14px;'>└</div>", unsafe_allow_html=True)

    # 2. 광고그룹명
    cols[1].markdown(f"<div class='cell-text'>{r['gname']}</div>", unsafe_allow_html=True)

    # 3. 방식
    type_html = "<span class='badge-auto'>자동</span>" if r["is_auto"] else "<span class='badge-manual'>수동</span>"
    cols[2].markdown(f"<div class='cell-center'>{type_html}</div>", unsafe_allow_html=True)

    # 4. 상태
    status_html = "<span class='badge-on'>ON</span>" if r["is_active"] else "<span class='badge-off'>중지</span>"
    cols[3].markdown(f"<div class='cell-center'>{status_html}</div>", unsafe_allow_html=True)

    # 5. 입찰가
    if r["is_auto"]:
        cols[4].markdown("<div class='cell-center' style='color:#E65100; font-weight:700;'>자동입찰</div>", unsafe_allow_html=True)
    else:
        b_in, b_btn = cols[4].columns([1.4, 0.9])
        new_bid = b_in.number_input(
            "입찰가", min_value=50, max_value=MAX_BID_LIMIT,
            value=min(max(r["bid"], 50), MAX_BID_LIMIT),
            step=100, key=f"bid_{gid}", label_visibility="collapsed"
        )
        if b_btn.button("변경", key=f"set_{gid}", use_container_width=True):
            clients[acc_name].set_single_adgroup_bid(gid, new_bid)
            st.toast(f"[{acc_name}] {new_bid:,}원 변경 완료")
            st.rerun()

    # 6. 노출 / 클릭
    cols[5].markdown(f"<div class='cell-center'>{r['imp']:,} / {r['clk']:,}</div>", unsafe_allow_html=True)

    # 7. 클릭률
    cols[6].markdown(f"<div class='cell-center'>{r['ctr']:.2f}%</div>", unsafe_allow_html=True)

    # 8. 광고비 (평균 CPC)
    cpc_txt = f"CPC {r['avg_cpc']:,}원" if r["clk"] > 0 else "클릭없음"
    cols[7].markdown(f"<div class='cell-blue'>{r['cost']:,}원 ({cpc_txt})</div>", unsafe_allow_html=True)

    # 9. 비즈머니
    if r["is_first"]:
        biz_color = "#E53935" if r["biz"] < 30000 else "#222222"
        cols[8].markdown(f"<div class='cell-center' style='color:{biz_color}; font-weight:700;'>{r['biz']:,}원</div>", unsafe_allow_html=True)
    else:
        cols[8].markdown("", unsafe_allow_html=True)

    # 10. 그룹 제어
    c_on, c_off = cols[9].columns([1, 1])
    if c_on.button("ON", key=f"on_{gid}", use_container_width=True):
        clients[acc_name].set_single_adgroup_lock(gid, False)
        st.rerun()
    if c_off.button("중지", key=f"off_{gid}", use_container_width=True):
        clients[acc_name].set_single_adgroup_lock(gid, True)
        st.rerun()

    st.markdown("<div class='row-divider'></div>", unsafe_allow_html=True)

import base64
import datetime
import hashlib
import hmac
import json
import time
import requests
import streamlit as st

st.set_page_config(
    page_title="하남 6개 사업장 광고 제어판",
    page_icon="🚜",
    layout="centered",
)

BASE_URL = "https://api.searchad.naver.com"
PEAK_BID = 2500
NORMAL_BID = 1000
NIGHT_BID = 50
MAX_BID_LIMIT = 3000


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
        headers = {
            "Content-Type": "application/json; charset=UTF-8",
            "X-Timestamp": timestamp,
            "X-API-KEY": self.api_key.encode("ascii").decode("ascii"),
            "X-Customer": self.customer_id.encode("ascii").decode("ascii"),
            "X-Signature": signature,
        }
        return headers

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

    def set_all_campaigns_lock(self, pause: bool):
        for camp in self.get_campaigns():
            cid = camp["nccCampaignId"]
            if camp.get("userLock") != pause:
                camp["userLock"] = pause
                self.request("PUT", f"/ncc/campaigns/{cid}", params={"fields": "userLock"}, body=camp)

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
    s = today.strftime("%Y-%m-%d")
    return s, s


# ▼ 비밀번호 잠금 화면
if "authenticated" not in st.session_state:
    st.session_state.authenticated = False

if not st.session_state.authenticated:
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

# ▼ 상단 헤더 및 기간 선택
st.title("🚜 하남 6개 사업장 광고 제어판")
col_p, col_r = st.columns([2, 1])
with col_p:
    period = st.selectbox("조회 기간", ["오늘", "어제", "최근 7일"], label_visibility="collapsed")
with col_r:
    if st.button("🔄 새로고침", use_container_width=True):
        st.rerun()

# ▼ 전체 일괄 제어 버튼 (모바일 터치 최적화)
st.markdown("##### ⚡ 전체 일괄 제어")
c1, c2 = st.columns(2)
with c1:
    if st.button("🟢 전체 켜기 (ON)", use_container_width=True):
        with st.spinner("전체 켜는 중..."):
            for c in clients.values():
                if c.is_configured():
                    c.set_all_campaigns_lock(False)
        st.success("전체 사업장 ON 완료")
        st.rerun()
with c2:
    if st.button("🔴 전체 중지 (OFF)", use_container_width=True):
        with st.spinner("전체 중지 중..."):
            for c in clients.values():
                if c.is_configured():
                    c.set_all_campaigns_lock(True)
        st.warning("전체 사업장 중지 완료")
        st.rerun()

c3, c4 = st.columns(2)
with c3:
    if st.button(f"🔥 집중가 ({PEAK_BID:,}원)", use_container_width=True):
        with st.spinner("집중 입찰가 적용 중..."):
            for c in clients.values():
                if c.is_configured():
                    c.set_all_campaigns_lock(False)
                    c.set_all_adgroups_bid(PEAK_BID)
        st.success(f"수동 그룹 {PEAK_BID:,}원 적용 완료")
        st.rerun()
with c4:
    if st.button(f"🌙 야간 최저가 ({NIGHT_BID}원)", use_container_width=True):
        with st.spinner("야간 최저가 적용 중..."):
            for c in clients.values():
                if c.is_configured():
                    c.set_all_campaigns_lock(False)
                    c.set_all_adgroups_bid(NIGHT_BID)
        st.success(f"수동 그룹 {NIGHT_BID}원 적용 완료")
        st.rerun()

st.divider()

# ▼ 실시간 데이터 불러오기
since, until = get_date_range(period)
all_data = []
total_imp = total_clk = total_cost = 0

with st.spinner("네이버 광고 데이터 불러오는 중..."):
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

            grp_list = []
            acc_cost = 0
            for g in adgroups:
                gid = g["nccAdgroupId"]
                gname = g.get("name", "")
                is_auto = "자동" in gname
                is_active = (not g.get("userLock", True)) and (not camp_lock.get(g.get("nccCampaignId"), False))
                bid = int(g.get("bidAmt", 0))
                imp, clk, cost = stats.get(gid, (0, 0, 0))
                total_imp += imp
                total_clk += clk
                total_cost += cost
                acc_cost += cost
                grp_list.append({
                    "gid": gid, "gname": gname, "is_auto": is_auto,
                    "is_active": is_active, "bid": bid,
                    "imp": imp, "clk": clk, "cost": cost,
                })
            all_data.append({"name": name, "biz": biz, "acc_cost": acc_cost, "groups": grp_list})
        except Exception as e:
            st.error(f"{name} 조회 오류: {e}")

# ▼ 상단 요약 카드
m1, m2, m3 = st.columns(3)
m1.metric("총 노출", f"{total_imp:,}")
m2.metric("총 클릭", f"{total_clk:,}")
m3.metric("총 광고비", f"{total_cost:,}원")

st.divider()

# ▼ 사업장별 카드 (터치해서 펼치기)
for item in all_data:
    name = item["name"]
    biz = item["biz"]
    acc_cost = item["acc_cost"]
    biz_warn = " ⚠️" if biz < 30000 else ""

    with st.expander(f"**{name}** | 비용 {acc_cost:,}원 | 잔액 {biz:,}원{biz_warn}", expanded=False):
        for g in item["groups"]:
            gid = g["gid"]
            status_badge = "🟢 ON" if g["is_active"] else "🔴 중지"
            type_badge = "자동" if g["is_auto"] else "수동"
            avg_cpc = int(round(g["cost"] / g["clk"])) if g["clk"] > 0 else 0

            st.markdown(f"**{g['gname']}** (`{type_badge}`) — {status_badge}")
            st.caption(f"노출 {g['imp']:,} / 클릭 {g['clk']:,} / 광고비 {g['cost']:,}원 (평균 CPC {avg_cpc:,}원)")

            b1, b2 = st.columns(2)
            with b1:
                if st.button("ON", key=f"on_{gid}", use_container_width=True):
                    clients[name].set_single_adgroup_lock(gid, False)
                    st.rerun()
            with b2:
                if st.button("중지", key=f"off_{gid}", use_container_width=True):
                    clients[name].set_single_adgroup_lock(gid, True)
                    st.rerun()

            if not g["is_auto"]:
                bc1, bc2 = st.columns([2, 1])
                with bc1:
                    new_bid = st.number_input(
                        "입찰가", min_value=50, max_value=MAX_BID_LIMIT,
                        value=min(max(g["bid"], 50), MAX_BID_LIMIT),
                        step=100, key=f"bid_{gid}", label_visibility="collapsed"
                    )
                with bc2:
                    if st.button("변경", key=f"set_{gid}", use_container_width=True):
                        clients[name].set_single_adgroup_bid(gid, new_bid)
                        st.success(f"{new_bid:,}원 변경 완료")
                        st.rerun()
            st.markdown("---")

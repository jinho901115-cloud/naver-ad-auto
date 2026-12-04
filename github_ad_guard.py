import base64
import datetime
import hashlib
import hmac
import json
import os
import time
import requests

BASE_URL = "https://api.searchad.naver.com"
STATE_FILE = "guard_state.json"
KST = datetime.timezone(datetime.timedelta(hours=9))

# ▼ 24시간 입찰가 설정 (스케줄러 사용 안 할 거면 ENABLE_AUTO_BID = False)
ENABLE_AUTO_BID = True
PEAK_BID = 3000                 # 집중 시간대 (05~10시, 15~17시)
NORMAL_BID = 2500               # 일반·야간 기본 단가

# ▼ 부정클릭 방어 기준 (10분 주기 실행 기준 최적화)
FAST_WINDOW_MIN = 15            # 단기 감시 구간 (15분)
BIZ_SINGLE_FAST_DROP = 7000     # 15분 내 단일 사업장 비즈머니 7,000원 이상 급감
CLICK_FAST_THRESHOLD = 3        # 15분 내 단일 그룹 클릭 3회 이상 급증
CROSS_FAST_ACCOUNTS = 3         # 15분 내 3개 이상 사업장 동시 차감

SLOW_WINDOW_MIN = 60            # 느린 공격 감시 구간 (60분)
BIZ_SINGLE_SLOW_DROP = 8000     # 60분 내 단일 사업장 비즈머니 8,000원 이상 차감
CLICK_SLOW_THRESHOLD = 4        # 60분 내 단일 그룹 클릭 4회 이상
CROSS_SLOW_WINDOW_MIN = 30      # 30분 내 교차 클릭 감시
CROSS_SLOW_ACCOUNTS = 3         # 30분 내 3개 이상 사업장 순차 차감

CTR_MIN_IMP = 15                # CTR 차단 최소 노출수
CTR_MAX_RATE = 15.0             # CTR 차단 상한(%)

COOLDOWN_FAST_MIN = 15          # 단기 공격 중지 시간 (15분)
COOLDOWN_SLOW_MIN = 30          # 느린 공격 중지 시간 (30분)


def load_accounts():
    # GitHub Secrets의 ACCOUNTS_JSON 우선 사용, 없으면 로컬 accounts.json 사용
    env_json = os.environ.get("ACCOUNTS_JSON", "").strip()
    if env_json:
        return json.loads(env_json)
    with open("accounts.json", "r", encoding="utf-8") as f:
        return json.load(f)


def load_state(today_str):
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                st = json.load(f)
            if st.get("date") == today_str:
                return st
        except Exception:
            pass
    return {
        "date": today_str,
        "last_mode": None,
        "biz_hist": {},           # acc_name -> [[ts, biz], ...]
        "click_hist": {},         # gid -> [[ts, clk], ...]
        "cooldown_until": {},     # gid -> resume_ts
        "ctr_paused_clk": {},     # gid -> clk
    }


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


class NaverAdClient:
    def __init__(self, acc):
        self.name = acc["name"]
        self.customer_id = str(acc["customer_id"]).strip()
        self.api_key = str(acc["api_key"]).strip()
        self.secret_key = str(acc["secret_key"]).strip()
        self.session = requests.Session()

    def _headers(self, method, uri):
        ts = str(round(time.time() * 1000))
        sig = base64.b64encode(
            hmac.new(
                self.secret_key.encode("utf-8"),
                f"{ts}.{method}.{uri}".encode("utf-8"),
                hashlib.sha256,
            ).digest()
        ).decode("utf-8")
        return {
            "Content-Type": "application/json; charset=UTF-8",
            "X-Timestamp": ts,
            "X-API-KEY": self.api_key,
            "X-Customer": self.customer_id,
            "X-Signature": sig,
        }

    def req(self, method, uri, params=None, body=None):
        res = self.session.request(
            method, BASE_URL + uri, headers=self._headers(method, uri),
            params=params, json=body, timeout=15
        )
        res.raise_for_status()
        return res.json() if res.text else {}

    def get_snapshot(self, today_str):
        biz = int(self.req("GET", "/billing/bizmoney").get("bizmoney", 0))
        camps = {c["nccCampaignId"]: c.get("userLock", False) for c in self.req("GET", "/ncc/campaigns")}
        adgroups = self.req("GET", "/ncc/adgroups")
        ids = [g["nccAdgroupId"] for g in adgroups]
        stats_map = {gid: (0, 0, 0) for gid in ids}
        if ids:
            data = self.req("GET", "/stats", params={
                "ids": ",".join(ids),
                "fields": json.dumps(["impCnt", "clkCnt", "salesAmt"]),
                "timeRange": json.dumps({"since": today_str, "until": today_str}),
            })
            for r in data.get("data", []):
                gid = r.get("id")
                if gid in stats_map:
                    stats_map[gid] = (
                        int(r.get("impCnt", 0)),
                        int(r.get("clkCnt", 0)),
                        int(round(float(r.get("salesAmt", 0)))),
                    )
        return biz, camps, adgroups, stats_map

    def set_group_lock(self, gid, pause: bool):
        grp = self.req("GET", f"/ncc/adgroups/{gid}")
        if grp.get("userLock", False) != pause:
            grp["userLock"] = pause
            self.req("PUT", f"/ncc/adgroups/{gid}", params={"fields": "userLock"}, body=grp)

    def set_manual_bids(self, target_bid: int):
        for grp in self.req("GET", "/ncc/adgroups"):
            if "자동" in grp.get("name", ""):
                continue
            gid = grp["nccAdgroupId"]
            if int(grp.get("bidAmt", 0)) == target_bid:
                continue
            grp["bidAmt"] = target_bid
            try:
                self.req("PUT", f"/ncc/adgroups/{gid}", params={"fields": "bidAmt"}, body=grp)
            except Exception as e:
                if "3755" not in str(e) and "AdVoost" not in str(e):
                    print(f"[입찰오류] {self.name} {gid}: {e}")


def main():
    now_dt = datetime.datetime.now(KST)
    today_str = now_dt.strftime("%Y-%m-%d")
    now_ts = time.time()
    print(f"=== [깃허브 부정클릭 방어 실행] {now_dt.strftime('%Y-%m-%d %H:%M:%S KST')} ===")

    accounts = load_accounts()
    state = load_state(today_str)
    clients = {acc["name"]: NaverAdClient(acc) for acc in accounts}

    # 1. 시간대별 입찰가 전환 (캠페인 ON/OFF는 건드리지 않고 입찰가만 변경)
    if ENABLE_AUTO_BID:
        hour = now_dt.hour
        mode = "PEAK" if ((5 <= hour < 10) or (15 <= hour < 17)) else "NORMAL"
        if mode != state.get("last_mode"):
            target_bid = PEAK_BID if mode == "PEAK" else NORMAL_BID
            print(f"[스케줄러] 모드 전환 -> {mode} ({target_bid:,}원)")
            for name, client in clients.items():
                try:
                    client.set_manual_bids(target_bid)
                except Exception as e:
                    print(f"[스케줄러 오류] {name}: {e}")
            state["last_mode"] = mode

    # 2. 전체 계정 스냅샷 수집
    snapshots = {}
    for name, client in clients.items():
        try:
            snapshots[name] = client.get_snapshot(today_str)
        except Exception as e:
            print(f"[조회 오류] {name}: {e}")

    # 3. 비즈머니 단기(15분) / 느린(30분·60분) 차감 분석
    fast_drop_accs = {}
    slow30_drop_accs = {}
    single_fast_set = set()
    single_slow_map = {}

    for name, (biz, _, _, _) in snapshots.items():
        hist = [[t, b] for t, b in state["biz_hist"].get(name, []) if now_ts - t <= SLOW_WINDOW_MIN * 60]
        if hist and biz > hist[-1][1]:
            hist = [[now_ts, biz]]  # 충전 시 리셋
        else:
            hist.append([now_ts, biz])
        state["biz_hist"][name] = hist

        # 15분 내 차감
        h_fast = [x for x in hist if now_ts - x[0] <= FAST_WINDOW_MIN * 60]
        if len(h_fast) >= 2:
            df = h_fast[0][1] - biz
            if df > 0:
                fast_drop_accs[name] = df
            if df >= BIZ_SINGLE_FAST_DROP:
                single_fast_set.add(name)

        # 30분 내 차감
        h_30 = [x for x in hist if now_ts - x[0] <= CROSS_SLOW_WINDOW_MIN * 60]
        if len(h_30) >= 2 and (h_30[0][1] - biz) > 0:
            slow30_drop_accs[name] = h_30[0][1] - biz

        # 60분 내 차감
        if len(hist) >= 2 and (hist[0][1] - biz) >= BIZ_SINGLE_SLOW_DROP:
            single_slow_map[name] = hist[0][1] - biz

    cross_fast = len(fast_drop_accs) >= CROSS_FAST_ACCOUNTS
    cross_slow = (not cross_fast) and (len(slow30_drop_accs) >= CROSS_SLOW_ACCOUNTS)

    # 4. 그룹별 쿨타임 복구 & 이상 감지 차단
    for name, (biz, camps, adgroups, stats_map) in snapshots.items():
        client = clients[name]
        acc_reasons = []
        is_slow = False

        if name in single_fast_set:
            acc_reasons.append(f"{FAST_WINDOW_MIN}분 비즈머니 -{fast_drop_accs[name]:,}원")
        if cross_fast and name in fast_drop_accs:
            acc_reasons.append(f"단기 교차공격({len(fast_drop_accs)}곳)")
        if name in single_slow_map:
            acc_reasons.append(f"{SLOW_WINDOW_MIN}분 누적 -{single_slow_map[name]:,}원")
            is_slow = True
        if cross_slow and name in slow30_drop_accs:
            acc_reasons.append(f"느린 교차공격({len(slow30_drop_accs)}곳)")
            is_slow = True

        if acc_reasons:
            state["biz_hist"][name] = [[now_ts, biz]]

        for grp in adgroups:
            gid = grp["nccAdgroupId"]
            gname = grp.get("name", "")
            cid = grp.get("nccCampaignId")
            is_active = (not grp.get("userLock", True)) and (not camps.get(cid, False))
            imp, clk, cost = stats_map.get(gid, (0, 0, 0))
            ctr = (clk / imp * 100.0) if imp > 0 else 0.0

            # 쿨타임 종료 시 자동 복구 (캠페인 전체가 수동 중지 상태면 건드리지 않음)
            if gid in state["cooldown_until"]:
                if now_ts >= state["cooldown_until"][gid]:
                    del state["cooldown_until"][gid]
                    state["click_hist"][gid] = [[now_ts, clk]]
                    if not camps.get(cid, False):
                        try:
                            client.set_group_lock(gid, False)
                            is_active = True
                            print(f"[자동 복구] {name} / {gname}")
                        except Exception as e:
                            print(f"[복구 오류] {name} / {gname}: {e}")

            # 클릭 히스토리 갱신
            chist = [[t, c] for t, c in state["click_hist"].get(gid, []) if now_ts - t <= SLOW_WINDOW_MIN * 60]
            chist.append([now_ts, clk])
            state["click_hist"][gid] = chist

            reasons = list(acc_reasons)
            grp_slow = is_slow

            # CTR 급등 (무한 차단 방지)
            if imp >= CTR_MIN_IMP and ctr > CTR_MAX_RATE:
                if clk > state["ctr_paused_clk"].get(gid, -1):
                    reasons.append(f"CTR {ctr:.1f}%")

            # 단기 15분 클릭 급증
            ch_fast = [x for x in chist if now_ts - x[0] <= FAST_WINDOW_MIN * 60]
            if len(ch_fast) >= 2 and (clk - ch_fast[0][1]) >= CLICK_FAST_THRESHOLD:
                reasons.append(f"{FAST_WINDOW_MIN}분 클릭 +{clk - ch_fast[0][1]}회")

            # 느린 60분 클릭 누적
            if len(chist) >= 2 and (clk - chist[0][1]) >= CLICK_SLOW_THRESHOLD:
                reasons.append(f"{SLOW_WINDOW_MIN}분 누적 클릭 +{clk - chist[0][1]}회")
                grp_slow = True

            if reasons and is_active:
                pause_min = COOLDOWN_SLOW_MIN if grp_slow else COOLDOWN_FAST_MIN
                try:
                    client.set_group_lock(gid, True)
                    state["cooldown_until"][gid] = now_ts + (pause_min * 60)
                    state["ctr_paused_clk"][gid] = clk
                    state["click_hist"][gid] = [[now_ts, clk]]
                    print(f"[부정클릭 차단] {name} / {gname} ({', '.join(reasons)}) -> {pause_min}분 중지")
                except Exception as e:
                    print(f"[차단 오류] {name} / {gname}: {e}")

    save_state(state)
    print("=== 점검 완료 ===")


if __name__ == "__main__":
    main()

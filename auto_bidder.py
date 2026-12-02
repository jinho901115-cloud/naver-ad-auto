import base64
import datetime
import hashlib
import hmac
import json
import os
import time
import requests

BASE_URL = "https://api.searchad.naver.com"

# ▼ 단가 핵심 설정 (필요시 여기 숫자만 변경)
PEAK_BID = 2000           # 집중 시간대(07~10시, 15~17시) 입찰가
NORMAL_BID = 1000         # 일반 시간대 입찰가
MAX_BID_LIMIT = 2500      # 최대 입찰가 상한선
ANOMALY_MIN_IMP = 10
ANOMALY_CTR_LIMIT = 25.0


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
        ).decode("utf-8")
        return {
            "Content-Type": "application/json; charset=UTF-8",
            "X-Timestamp": timestamp,
            "X-API-KEY": self.api_key,
            "X-Customer": self.customer_id,
            "X-Signature": signature,
        }

    def request(self, method, uri, params=None, body=None):
        res = requests.request(
            method, BASE_URL + uri, headers=self._headers(method, uri),
            params=params, json=body, timeout=15
        )
        if not res.ok:
            raise Exception(f"{res.status_code} | {res.text}")
        return res.json() if res.text else {}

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
                imp = int(r.get("impCnt", 0))
                clk = int(r.get("clkCnt", 0))
                cost = int(round(float(r.get("salesAmt", 0))))
                stats_map[item_id] = (imp, clk, cost)
        return stats_map

    def set_all_campaigns_lock(self, pause: bool):
        updated = 0
        for camp in self.get_campaigns():
            cid = camp["nccCampaignId"]
            if camp.get("userLock") != pause:
                camp["userLock"] = pause
                self.request("PUT", f"/ncc/campaigns/{cid}", params={"fields": "userLock"}, body=camp)
                updated += 1
        return updated

    def set_single_adgroup_lock(self, adgroup_id, pause: bool):
        grp = self.request("GET", f"/ncc/adgroups/{adgroup_id}")
        if grp.get("userLock", False) != pause:
            grp["userLock"] = pause
            self.request("PUT", f"/ncc/adgroups/{adgroup_id}", params={"fields": "userLock"}, body=grp)
            return True
        return False

    def set_all_adgroups_bid(self, bid_amount: int):
        target_bid = min(int(bid_amount), MAX_BID_LIMIT)
        updated, skipped = 0, 0
        for grp in self.get_adgroups():
            if "자동" in grp.get("name", ""):
                skipped += 1
                continue
            gid = grp["nccAdgroupId"]
            grp["bidAmt"] = target_bid
            try:
                self.request("PUT", f"/ncc/adgroups/{gid}", params={"fields": "bidAmt"}, body=grp)
                updated += 1
            except Exception as e:
                if "AdVoost is ON" in str(e) or "3755" in str(e):
                    skipped += 1
                else:
                    raise e
        return updated, skipped, target_bid

    def check_and_pause_anomalies(self, today_str):
        paused_list = []
        campaigns = self.get_campaigns()
        camp_lock_map = {c["nccCampaignId"]: c.get("userLock", False) for c in campaigns}
        adgroups = self.get_adgroups()
        gids = [g["nccAdgroupId"] for g in adgroups]
        stats_map = self.get_stats_by_ids(gids, today_str, today_str)

        for grp in adgroups:
            gid = grp["nccAdgroupId"]
            gname = grp.get("name", "")
            cid = grp.get("nccCampaignId")
            is_active = (not grp.get("userLock", True)) and (not camp_lock_map.get(cid, False))
            if not is_active:
                continue

            imp, clk, cost = stats_map.get(gid, (0, 0, 0))
            ctr = (clk / imp * 100.0) if imp > 0 else 0.0

            if imp >= ANOMALY_MIN_IMP and ctr > ANOMALY_CTR_LIMIT:
                self.set_single_adgroup_lock(gid, True)
                paused_list.append(f"{gname} (노출 {imp} / 클릭 {clk} / CTR {ctr:.2f}%)")
        return paused_list


def main():
    raw_json = os.environ.get("ACCOUNTS_JSON", "").strip()
    if not raw_json:
        raise RuntimeError("ACCOUNTS_JSON 시크릿이 비어 있습니다.")

    accounts = json.loads(raw_json)

    kst = datetime.timezone(datetime.timedelta(hours=9))
    now = datetime.datetime.now(kst)
    today_str = now.strftime("%Y-%m-%d")
    hour = now.hour

    if hour >= 21 or hour < 6:
        mode = "NIGHT_PAUSE"
    elif (7 <= hour < 10) or (15 <= hour < 17):
        mode = "PEAK"
    else:
        mode = "NORMAL"

    print(f"[{now.strftime('%Y-%m-%d %H:%M:%S')} KST] 자동 입찰 모드: {mode} (집중 {PEAK_BID:,}원 / 일반 {NORMAL_BID:,}원 / 상한 {MAX_BID_LIMIT:,}원)")

    for acc in accounts:
        name = acc["name"]
        client = NaverAdClient(name, acc["customer_id"], acc["api_key"], acc["secret_key"])
        if not client.is_configured():
            continue
        try:
            if mode == "NIGHT_PAUSE":
                cnt = client.set_all_campaigns_lock(True)
                print(f" - {name}: 야간 중지 완료 (캠페인 {cnt}건)")
            elif mode == "PEAK":
                client.set_all_campaigns_lock(False)
                u, s, applied = client.set_all_adgroups_bid(PEAK_BID)
                print(f" - {name}: 집중 입찰 {applied:,}원 적용 (수동 {u}건, 자동 건너뜀 {s}건)")
                paused = client.check_and_pause_anomalies(today_str)
                for p in paused:
                    print(f"   [이상 클릭 자동 중지] {name} - {p}")
            else:
                client.set_all_campaigns_lock(False)
                u, s, applied = client.set_all_adgroups_bid(NORMAL_BID)
                print(f" - {name}: 일반 입찰 {applied:,}원 적용 (수동 {u}건, 자동 건너뜀 {s}건)")
                paused = client.check_and_pause_anomalies(today_str)
                for p in paused:
                    print(f"   [이상 클릭 자동 중지] {name} - {p}")
        except Exception as e:
            print(f" - [오류] {name}: {e}")


if __name__ == "__main__":
    main()

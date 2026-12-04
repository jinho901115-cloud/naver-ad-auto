import base64
import datetime
import hashlib
import hmac
import json
import os
import time
import requests

BASE_URL = "https://api.searchad.naver.com"
PEAK_BID = 3000     # 집중 시간대 (05~10시, 15~17시)
NORMAL_BID = 2500    # 일반 시간대
NIGHT_BID = 2500    # 기존 50 -> 1000으로 변경 (24시간 운영)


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
            hmac.new(self.secret_key.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).digest()
        ).decode("ascii")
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
            params=params, json=body, timeout=10
        )
        if not res.ok:
            raise Exception(f"{res.status_code} | {res.text}")
        return res.json() if res.text else {}

    def get_campaigns(self):
        return self.request("GET", "/ncc/campaigns")

    def get_adgroups(self):
        return self.request("GET", "/ncc/adgroups")

    def get_today_stats(self, ids, today_str):
        stats_map = {item_id: (0, 0, 0) for item_id in ids}
        if not ids:
            return stats_map
        params = {
            "ids": ",".join(ids),
            "fields": json.dumps(["impCnt", "clkCnt", "salesAmt"]),
            "timeRange": json.dumps({"since": today_str, "until": today_str}),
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
        if int(grp.get("bidAmt", 0)) != target:
            grp["bidAmt"] = target
            self.request("PUT", f"/ncc/adgroups/{adgroup_id}", params={"fields": "bidAmt"}, body=grp)


def main():
    kst = datetime.timezone(datetime.timedelta(hours=9))
    now_kst = datetime.datetime.now(kst)
    hour = now_kst.hour
    today_str = now_kst.strftime("%Y-%m-%d")

    if hour >= 21 or hour < 5:
        mode, target_bid = "NIGHT_LOW", NIGHT_BID
    elif (5 <= hour < 10) or (15 <= hour < 17):
        mode, target_bid = "PEAK", PEAK_BID
    else:
        mode, target_bid = "NORMAL", NORMAL_BID

    print(f"[{now_kst.strftime('%Y-%m-%d %H:%M:%S')} KST] 모드: {mode} (목표 입찰가: {target_bid:,}원)")

    raw_accounts = os.environ.get("ACCOUNTS_JSON", "[]")
    accounts = json.loads(raw_accounts)

    for acc in accounts:
        name = acc["name"]
        client = NaverAdClient(name, acc["customer_id"], acc["api_key"], acc["secret_key"])
        if not client.is_configured():
            continue
        try:
            client.set_all_campaigns_lock(False)
            adgroups = client.get_adgroups()
            stats_map = client.get_today_stats([g["nccAdgroupId"] for g in adgroups], today_str)

            for grp in adgroups:
                gid = grp["nccAdgroupId"]
                gname = grp.get("name", "")
                is_auto = "자동" in gname
                imp, clk, cost = stats_map.get(gid, (0, 0, 0))
                ctr = (clk / imp * 100.0) if imp > 0 else 0.0

                # 1. 부정클릭 방어: 노출 10건 이상 & 클릭률 25% 초과 시 즉시 중지
                if imp >= 10 and ctr > 25.0 and not grp.get("userLock", False):
                    client.set_single_adgroup_lock(gid, True)
                    print(f" - [부정클릭 중지] {name} / {gname} (노출 {imp}, 클릭 {clk}, CTR {ctr:.1f}%)")
                    continue

                # 2. 수동 그룹 시간대별 입찰가 조정
                if not is_auto:
                    try:
                        client.set_single_adgroup_bid(gid, target_bid)
                    except Exception as e:
                        if "AdVoost is ON" not in str(e) and "3755" not in str(e):
                            raise e

            print(f" - [완료] {name}: 처리 성공")
        except Exception as e:
            print(f" - [오류] {name}: {e}")


if __name__ == "__main__":
    main()

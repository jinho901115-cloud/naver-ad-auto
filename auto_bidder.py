import base64
import datetime
import hashlib
import hmac
import json
import os
import time
import requests

BASE_URL = "https://api.searchad.naver.com"

# ▼ 단가 및 시간대 설정 (PC 제어판 v3.6.4와 동일)
PEAK_BID = 2500           # 집중 시간대(05~10시, 15~17시) 입찰가
NORMAL_BID = 1000         # 일반 시간대 입찰가
NIGHT_BID = 50            # 야간 시간대(21~05시) 최저 입찰가 (광고 ON 유지)
MAX_BID_LIMIT = 3000      # 최대 입찰가 상한선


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
            method,
            BASE_URL + uri,
            headers=self._headers(method, uri),
            params=params,
            json=body,
            timeout=15,
        )
        if not res.ok:
            raise Exception(f"{res.status_code} | {res.text}")
        return res.json() if res.text else {}

    def get_campaigns(self):
        return self.request("GET", "/ncc/campaigns")

    def get_adgroups(self):
        return self.request("GET", "/ncc/adgroups")

    def set_all_campaigns_lock(self, pause: bool):
        updated = 0
        for camp in self.get_campaigns():
            cid = camp["nccCampaignId"]
            if camp.get("userLock") != pause:
                camp["userLock"] = pause
                self.request(
                    "PUT",
                    f"/ncc/campaigns/{cid}",
                    params={"fields": "userLock"},
                    body=camp,
                )
                updated += 1
        return updated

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
                self.request(
                    "PUT",
                    f"/ncc/adgroups/{gid}",
                    params={"fields": "bidAmt"},
                    body=grp,
                )
                updated += 1
            except Exception as e:
                if "AdVoost is ON" in str(e) or "3755" in str(e):
                    skipped += 1
                else:
                    raise e
        return updated, skipped, target_bid


def load_accounts():
    raw = os.environ.get("ACCOUNTS_JSON", "").strip()
    if raw:
        return json.loads(raw)
    if os.path.exists("accounts.json"):
        with open("accounts.json", "r", encoding="utf-8") as f:
            return json.load(f)
    raise RuntimeError("ACCOUNTS_JSON 시크릿 또는 accounts.json 파일을 찾을 수 없습니다.")


def main():
    kst = datetime.timezone(datetime.timedelta(hours=9))
    now = datetime.datetime.now(kst)
    hour = now.hour

    if hour >= 21 or hour < 5:
        mode = "NIGHT_LOW"
        target_bid = NIGHT_BID
    elif (5 <= hour < 10) or (15 <= hour < 17):
        mode = "PEAK"
        target_bid = PEAK_BID
    else:
        mode = "NORMAL"
        target_bid = NORMAL_BID

    print(f"[{now.strftime('%Y-%m-%d %H:%M:%S')} KST] 실행 모드: {mode} (목표 입찰가: {target_bid:,}원)")

    accounts = load_accounts()
    for acc in accounts:
        name = acc.get("name", "이름없음")
        client = NaverAdClient(
            name,
            acc.get("customer_id", ""),
            acc.get("api_key", ""),
            acc.get("secret_key", ""),
        )
        if not client.is_configured():
            print(f" - {name}: API 키 미설정 (건너뜀)")
            continue
        try:
            client.set_all_campaigns_lock(False)
            updated, skipped, applied = client.set_all_adgroups_bid(target_bid)
            print(f" - {name}: 캠페인 ON 유지 + 입찰가 {applied:,}원 적용 (수동 {updated}건, 자동 건너뜀 {skipped}건)")
        except Exception as e:
            print(f" - [오류] {name}: {e}")


if __name__ == "__main__":
    main()

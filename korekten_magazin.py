#!/usr/bin/env python3
"""
Pazaruvaj "Коректен магазин": изпраща новите поръчки от Shopify към Pazaruvaj,
за да пратят на клиента анкета за оценка (след ~10 дни).

Работи като официалния код на Pazaruvaj (TrustedShop 2.0), но от сървъра:
  1) POST https://www.pazaruvaj.com/t2/TokenRequest.php  -> Token
  2) GET  https://www.pazaruvaj.com/t2/TrustedShop.php?Token=..&WebApiKey=..&C=..

Всяка поръчка се изпраща само веднъж: номерата на изпратените се пазят в
sent_orders.txt (само номера - без имейли и лични данни).

Нужно: Secrets SHOPIFY_STORE, SHOPIFY_ACCESS_TOKEN (или CLIENT_ID/SECRET),
PAZARUVAJ_WEBAPI_KEY. Приложението в Shopify трябва да има право read_orders
и достъп до имейла на клиента (Protected customer data -> Email).
"""

import datetime as dt
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# ---------------------------------------------------------------- Shopify връзка
def _env(name):
    return (os.environ.get(name) or "").strip()


STORE = _env("SHOPIFY_STORE").replace("https://", "").replace("http://", "").strip("/")
if STORE and not STORE.endswith(".myshopify.com"):
    STORE += ".myshopify.com"
API_VERSION = "2025-10"


def get_token():
    token = _env("SHOPIFY_ACCESS_TOKEN")
    if token:
        return token
    cid, secret = _env("SHOPIFY_CLIENT_ID"), _env("SHOPIFY_CLIENT_SECRET")
    if cid and secret:
        body = urllib.parse.urlencode(
            {"grant_type": "client_credentials", "client_id": cid, "client_secret": secret}
        ).encode()
        req = urllib.request.Request(f"https://{STORE}/admin/oauth/access_token", data=body)
        req.add_header("Content-Type", "application/x-www-form-urlencoded")
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode())["access_token"]
    sys.exit("Липсва SHOPIFY_ACCESS_TOKEN или SHOPIFY_CLIENT_ID + SHOPIFY_CLIENT_SECRET")


class Shopify:
    def __init__(self, token):
        self.url = f"https://{STORE}/admin/api/{API_VERSION}/graphql.json"
        self.token = token

    def gql(self, query, variables=None):
        payload = json.dumps({"query": query, "variables": variables or {}}).encode()
        for attempt in range(8):
            req = urllib.request.Request(self.url, data=payload)
            req.add_header("Content-Type", "application/json")
            req.add_header("X-Shopify-Access-Token", self.token)
            try:
                with urllib.request.urlopen(req, timeout=90) as resp:
                    res = json.loads(resp.read().decode())
            except urllib.error.HTTPError as e:
                if e.code in (429, 500, 502, 503, 504) and attempt < 7:
                    time.sleep(2 * (attempt + 1))
                    continue
                if e.code in (401, 403):
                    sys.exit(f"Shopify отказа достъп ({e.code}) - проверете токена и правото read_orders.")
                raise
            errors = res.get("errors")
            if errors and any((x.get("extensions") or {}).get("code") == "THROTTLED" for x in errors):
                time.sleep(2 * (attempt + 1))
                continue
            if errors:
                msg = json.dumps(errors, ensure_ascii=False)
                if "ACCESS_DENIED" in msg or "access" in msg.lower():
                    sys.exit("Shopify отказа достъп до поръчките. Дайте на приложението право "
                             "read_orders (нова версия в Dev Dashboard + одобрение в магазина). "
                             "Подробно: " + msg)
                sys.exit("Грешка от Shopify: " + msg)
            return res["data"]
        sys.exit("Shopify не отговаря - опитайте пак по-късно.")


WEBAPI_KEY = (os.environ.get("PAZARUVAJ_WEBAPI_KEY") or "").strip()
DAYS_BACK = int(os.environ.get("DAYS_BACK") or "3")  # колко дни назад да гледа
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sent_orders.txt")
URL = "https://www.pazaruvaj.com/"

ORDERS_Q = """
query($cursor: String, $q: String) {
  orders(first: 50, after: $cursor, query: $q, sortKey: CREATED_AT) {
    pageInfo { hasNextPage endCursor }
    nodes {
      legacyResourceId
      name
      email
      cancelledAt
      test
      lineItems(first: 30) {
        nodes { title product { legacyResourceId title } }
      }
    }
  }
}"""


def load_sent():
    if not os.path.exists(STATE_FILE):
        return set()
    with open(STATE_FILE, encoding="utf-8") as f:
        return {line.strip() for line in f if line.strip()}


def save_sent(sent):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(sorted(sent, key=lambda x: int(x) if x.isdigit() else 0)) + "\n")


def send_to_pazaruvaj(email, products):
    params = {
        "Version": "2.0/NodeJS",
        "WebApiKey": WEBAPI_KEY,
        "Email": email,
        "Products": json.dumps(products, ensure_ascii=False),
    }
    req = urllib.request.Request(
        URL + "t2/TokenRequest.php", data=urllib.parse.urlencode(params).encode("utf-8")
    )
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        raise RuntimeError(f"Pazaruvaj отказа ({e.code}): {body[:300]}")
    token = data.get("Token")
    if not token:
        raise RuntimeError("Pazaruvaj не върна токен: " + json.dumps(data, ensure_ascii=False)[:300])

    rnd = hashlib.md5((WEBAPI_KEY + str(time.time())).encode()).hexdigest()
    q = urllib.parse.urlencode({"Token": token, "WebApiKey": WEBAPI_KEY, "C": rnd})
    req2 = urllib.request.Request(URL + "t2/TrustedShop.php?" + q)
    req2.add_header("User-Agent", "Mozilla/5.0 (TrustedShop server)")
    with urllib.request.urlopen(req2, timeout=30) as resp:
        resp.read()


def main():
    if not STORE:
        sys.exit("Липсва SHOPIFY_STORE")
    if not WEBAPI_KEY:
        sys.exit("Липсва PAZARUVAJ_WEBAPI_KEY")

    api = Shopify(get_token())
    try:
        scopes = api.gql("{ currentAppInstallation { app { title } accessScopes { handle } } }")
        inst = scopes["currentAppInstallation"]
        handles = sorted(x["handle"] for x in inst["accessScopes"])
        print(f"Приложение: {inst['app']['title']}")
        print("Права, които магазинът е одобрил: " + ", ".join(handles))
        if "read_orders" not in handles and "write_orders" not in handles:
            sys.exit("Магазинът НЕ е одобрил правото read_orders за това приложение. "
                     "Инсталирайте/обновете приложението в магазина от Dev Dashboard.")
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001
        print(f"(не можах да прочета правата: {e})")
    since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=DAYS_BACK)).strftime("%Y-%m-%dT%H:%M:%SZ")
    q = f"created_at:>='{since}'"

    orders, cursor = [], None
    while True:
        d = api.gql(ORDERS_Q, {"cursor": cursor, "q": q})
        page = d["orders"]
        orders += page["nodes"]
        if not page["pageInfo"]["hasNextPage"]:
            break
        cursor = page["pageInfo"]["endCursor"]

    sent = load_sent()
    new_sent, errors = 0, 0
    for o in orders:
        oid = o["legacyResourceId"]
        if oid in sent:
            continue
        if o.get("cancelledAt"):
            continue
        email = (o.get("email") or "").strip()
        if not email:
            print(f"  {o['name']}: няма имейл - пропусната")
            sent.add(oid)
            continue
        products = []
        for li in o["lineItems"]["nodes"]:
            p = li.get("product") or {}
            item = {"Name": p.get("title") or li["title"]}
            if p.get("legacyResourceId"):
                item["Id"] = p["legacyResourceId"]  # същото като Identifier във фийда
            products.append(item)
        try:
            send_to_pazaruvaj(email, products)
            sent.add(oid)
            new_sent += 1
            print(f"  {o['name']}: изпратена към Pazaruvaj ({len(products)} продукта)")
        except Exception as e:  # noqa: BLE001
            errors += 1
            print(f"  {o['name']}: ГРЕШКА - {e}")

    save_sent(sent)
    print(f"\nГотово: {new_sent} нови поръчки изпратени, проверени {len(orders)} за последните {DAYS_BACK} дни.")
    if errors:
        sys.exit(f"{errors} поръчки не бяха изпратени - ще се опита пак при следващото пускане.")


if __name__ == "__main__":
    main()

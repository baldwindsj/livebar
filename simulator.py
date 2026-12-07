"""Sends fake orders to the bar.
Usage:
  python simulator.py URL                 # 1 order per second, forever
  python simulator.py URL --rate 5        # 5 orders per second
  python simulator.py URL --count 20      # stop after 20 orders
  python simulator.py URL --bad           # send broken orders (quality-check demo)"""
import argparse, json, random, time
import requests

p = argparse.ArgumentParser()
p.add_argument("url")
p.add_argument("--rate", type=float, default=1.0, help="orders per second")
p.add_argument("--count", type=int, default=0, help="0 = run forever")
p.add_argument("--bad", action="store_true", help="send broken orders")
args = p.parse_args()
url = args.url.rstrip("/")

NAMES = ["Sam", "Priya", "Marco", "Jess", "Tom", "Aisha", "Leo", "Kim", "Dana", "Raj"]
BAD = [
    "this is not json",                       # garbage
    {"customer": "Hacker", "items": {}},      # empty order
    {"items": {"unicorn_shot": 1}},           # item not on the menu
    {"items": {"marg": -3}},                  # negative quantity
    {"items": {"ipa": "two"}},                # quantity is text
    {"items": {"lager": 500}},                # absurd quantity
]

menu = requests.get(url + "/menu", timeout=10).json()
ids = [m["item_id"] for m in menu]
weights = [len(ids) - i for i in range(len(ids))]  # some items sell faster

sent = 0
while args.count == 0 or sent < args.count:
    if args.bad:
        payload = random.choice(BAD)
    else:
        picks = set(random.choices(ids, weights=weights, k=random.randint(1, 3)))
        payload = {"customer": random.choice(NAMES), "source": "sim",
                   "items": {i: random.randint(1, 2) for i in picks}}
    data = payload if isinstance(payload, str) else json.dumps(payload)
    for attempt in range(4):  # retry if AWS says "too busy" (429)
        r = requests.post(url + "/order", data=data, timeout=10,
                          headers={"Content-Type": "application/json"})
        if r.status_code not in (429, 503):
            break
        time.sleep(0.3 * (attempt + 1))
    print(r.status_code, r.text)
    sent += 1
    time.sleep(1 / args.rate)

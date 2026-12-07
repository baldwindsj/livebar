import json, os, re, time, uuid, base64
from datetime import datetime, timezone
import boto3
from boto3.dynamodb.types import TypeDeserializer
from botocore.exceptions import ClientError

MENU_TABLE = os.environ.get("MENU_TABLE", "livebar_menu")
ORDERS_TABLE = os.environ.get("ORDERS_TABLE", "livebar_orders")
BUCKET = os.environ["BUCKET"]
ADMIN_KEY = os.environ.get("ADMIN_KEY", "changeme")
MAX_QTY = 5

# item_id: (name, category, price in cents, starting stock)
MENU = {
    "marg":   ("Margarita",          "Cocktails", 1100, 15),
    "oldfash":("Old Fashioned",      "Cocktails", 1300, 12),
    "mojito": ("Mojito",             "Cocktails", 1100, 12),
    "ipa":    ("Local IPA",          "Beer",       800, 20),
    "lager":  ("Lager",              "Beer",       700, 20),
    "tacos":  ("Street Tacos",       "Food",      1200, 10),
    "nachos": ("Loaded Nachos",      "Food",      1400,  8),
    "special":("Last Call Special",  "Specials",  1500,  4),
}

# Which screen makes which category: food goes to the kitchen, everything else to the bar
STATIONS = ("bar", "kitchen")
def station_of(category):
    return "kitchen" if category == "Food" else "bar"

ddb = boto3.client("dynamodb")
s3 = boto3.client("s3")
_deser = TypeDeserializer()


def lambda_handler(event, context):
    method = event.get("requestContext", {}).get("http", {}).get("method", "GET")
    path = event.get("rawPath", "/")
    try:
        if method == "GET" and path == "/menu":
            return reply(200, get_menu())
        if method == "GET" and path == "/dashboard":
            return reply(200, dashboard())
        if method == "POST" and path == "/order":
            return place_order(body_of(event))
        if method == "POST" and path == "/reset":
            return reset(body_of(event))
        if method == "GET" and path == "/tickets":
            station = (event.get("queryStringParameters") or {}).get("station")
            return reply(200, tickets(station)) if station in STATIONS else reply(400, {"error": "bad station"})
        if method == "POST" and path == "/bump":
            return bump(body_of(event))
        return reply(404, {"error": "not found"})
    except Exception as e:
        print("ERROR", repr(e))
        return reply(500, {"error": "server error"})


# ---------- helpers ----------
def reply(code, body):
    return {"statusCode": code, "headers": {"Content-Type": "application/json"},
            "body": json.dumps(body, default=int)}


def body_of(event):
    raw = event.get("body") or ""
    if event.get("isBase64Encoded"):
        raw = base64.b64decode(raw).decode("utf-8", "replace")
    return raw


def scan_all(table):
    items, kw = [], {}
    while True:
        r = ddb.scan(TableName=table, **kw)
        items += [{k: _deser.deserialize(v) for k, v in i.items()} for i in r["Items"]]
        if "LastEvaluatedKey" not in r:
            return items
        kw["ExclusiveStartKey"] = r["LastEvaluatedKey"]


def get_menu():
    return sorted(scan_all(MENU_TABLE), key=lambda m: (m["category"], m["name"]))


# ---------- orders ----------
def place_order(raw):
    # 1. Validate. Anything bad goes to quarantine, never into the real data.
    try:
        order = json.loads(raw)
    except ValueError:
        return quarantine(raw, "invalid JSON")
    items = order.get("items") if isinstance(order, dict) else None
    if not isinstance(items, dict) or not items:
        return quarantine(raw, "no items")
    menu = {m["item_id"]: m for m in get_menu()}
    for item_id, qty in items.items():
        if item_id not in menu:
            return quarantine(raw, f"unknown item: {item_id}")
        if not isinstance(qty, int) or isinstance(qty, bool) or not 1 <= qty <= MAX_QTY:
            return quarantine(raw, f"bad quantity for {item_id}")

    # 2. Build the record. Prices come from the database, never from the phone.
    now = datetime.now(timezone.utc)
    lines = [{"item_id": i, "name": menu[i]["name"], "qty": q,
              "price_cents": int(menu[i]["price_cents"])} for i, q in items.items()]
    total = sum(l["qty"] * l["price_cents"] for l in lines)
    oid = uuid.uuid4().hex[:8]
    # Names go on the projector: keep only letters, numbers, spaces and . ' -
    customer = re.sub(r"[^\w .'\-]|_", "", str(order.get("customer") or ""))[:20].strip() or "Guest"
    source = "sim" if order.get("source") == "sim" else "phone"
    record = {"order_id": oid, "ts": now.isoformat(timespec="seconds"),
              "ts_epoch": int(now.timestamp()), "customer": customer, "source": source,
              "total_cents": total, "items": lines}

    # 3. One transaction: subtract stock for every item AND save the order.
    #    If any item is short, nothing changes (all-or-nothing).
    tx = [{"Update": {
        "TableName": MENU_TABLE, "Key": {"item_id": {"S": l["item_id"]}},
        "UpdateExpression": "SET stock = stock - :q, sold = sold + :q",
        "ConditionExpression": "stock >= :q",
        "ExpressionAttributeValues": {":q": {"N": str(l["qty"])}}}} for l in lines]
    tx.append({"Put": {"TableName": ORDERS_TABLE, "Item": {
        "order_id": {"S": oid}, "ts_epoch": {"N": str(record["ts_epoch"])},
        "customer": {"S": customer}, "source": {"S": source},
        "total_cents": {"N": str(total)}, "items_json": {"S": json.dumps(lines)}}}})

    for attempt in range(4):
        try:
            ddb.transact_write_items(TransactItems=tx)
            break
        except ClientError as e:
            if e.response["Error"]["Code"] != "TransactionCanceledException":
                raise
            reasons = [r.get("Code") for r in e.response.get("CancellationReasons", [])]
            if "ConditionalCheckFailed" in reasons:
                return reply(409, {"error": "sold out"})
            time.sleep(0.05 * (attempt + 1))  # two orders collided: wait, retry
    else:
        return reply(503, {"error": "busy, try again"})

    # 4. Land the raw record in the data lake, partitioned by date and hour.
    key = f"orders/dt={now:%Y-%m-%d}/hour={now:%H}/{oid}.json"
    s3.put_object(Bucket=BUCKET, Key=key, Body=json.dumps(record))
    return reply(200, {"order_id": oid, "total_cents": total})


def quarantine(raw, reason):
    now = datetime.now(timezone.utc)
    key = f"quarantine/dt={now:%Y-%m-%d}/{now:%H%M%S}-{uuid.uuid4().hex[:6]}.json"
    s3.put_object(Bucket=BUCKET, Key=key, Body=json.dumps(
        {"ts": now.isoformat(timespec="seconds"), "reason": reason, "raw": raw}))
    print("QUARANTINED:", reason)
    return reply(400, {"error": reason})


# ---------- dashboard ----------
def dashboard():
    orders = scan_all(ORDERS_TABLE)
    for o in orders:
        o["items"] = json.loads(o.pop("items_json"))
    orders.sort(key=lambda o: o["ts_epoch"], reverse=True)
    now = int(time.time())
    per_minute = [0] * 15  # oldest -> newest
    for o in orders:
        age = (now - int(o["ts_epoch"])) // 60
        if age < 15:
            per_minute[14 - age] += 1
    return {
        "menu": get_menu(),
        "revenue_cents": sum(int(o["total_cents"]) for o in orders),
        "order_count": len(orders),
        "orders_last_min": sum(1 for o in orders if now - int(o["ts_epoch"]) < 60),
        "per_minute": per_minute,
        "recent": orders[:10],
        "rejected": rejected_info(),
    }


def rejected_info():
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    r = s3.list_objects_v2(Bucket=BUCKET, Prefix=f"quarantine/dt={today}/")
    objs = sorted(r.get("Contents", []), key=lambda o: o["Key"], reverse=True)
    latest = [json.loads(s3.get_object(Bucket=BUCKET, Key=o["Key"])["Body"].read())["reason"]
              for o in objs[:3]]
    return {"count": r.get("KeyCount", 0), "latest": latest}


# ---------- kitchen / bar screens ----------
def tickets(station):
    # Fan-out: one order stream, each station only sees its own items
    cat = {m["item_id"]: m["category"] for m in get_menu()}
    now = int(time.time())
    open_t, done = [], 0
    for o in scan_all(ORDERS_TABLE):
        lines = [l for l in json.loads(o["items_json"])
                 if station_of(cat.get(l["item_id"])) == station]
        if not lines:
            continue
        if f"done_{station}" in o:
            done += 1
            continue
        open_t.append({"order_id": o["order_id"], "customer": o["customer"],
                       "source": o.get("source", "phone"), "age": now - int(o["ts_epoch"]),
                       "items": [{"qty": l["qty"], "name": l["name"]} for l in lines]})
    open_t.sort(key=lambda t: -t["age"])  # oldest first
    return {"station": station, "open": open_t, "done": done}


def bump(raw):
    try:
        b = json.loads(raw)
        oid, station = str(b["order_id"]), b["station"]
    except (ValueError, KeyError, TypeError):
        return reply(400, {"error": "bad request"})
    if station not in STATIONS:
        return reply(400, {"error": "bad station"})
    try:
        ddb.update_item(TableName=ORDERS_TABLE, Key={"order_id": {"S": oid}},
                        UpdateExpression=f"SET done_{station} = :t",
                        ConditionExpression="attribute_exists(order_id)",
                        ExpressionAttributeValues={":t": {"N": str(int(time.time()))}})
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return reply(404, {"error": "no such order"})
        raise
    return reply(200, {"ok": True})


# ---------- reset ----------
def reset(raw):
    try:
        key = json.loads(raw).get("key")
    except (ValueError, AttributeError):
        key = None
    if key != ADMIN_KEY:
        return reply(403, {"error": "wrong key"})
    for o in scan_all(ORDERS_TABLE):
        ddb.delete_item(TableName=ORDERS_TABLE, Key={"order_id": {"S": o["order_id"]}})
    for item_id, (name, cat, price, stock) in MENU.items():
        ddb.put_item(TableName=MENU_TABLE, Item={
            "item_id": {"S": item_id}, "name": {"S": name}, "category": {"S": cat},
            "price_cents": {"N": str(price)}, "stock": {"N": str(stock)}, "sold": {"N": "0"}})
    return reply(200, {"ok": True, "items": len(MENU)})

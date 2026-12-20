import argparse
import base64
import json
import os
import random
import re
import string
import sys
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography.hazmat.primitives import padding as sym_padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from curl_cffi import requests

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

IST = timezone(timedelta(hours=5, minutes=30))
_IMPERSONATE = "chrome"

SEAT_LAYOUT_KEY = b"kYp3s6v9y$B&E)H+MbQeThWmZq4t7w!z"
BOOKING_TOKEN = "67x1xa33b4x422b361ba"
DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

FIRST_NAMES = [
    "aarav", "aditya", "rohan", "kabir", "vihaan", "harsh", "karan", "rahul",
    "varun", "arjun", "manish", "vikram", "sagar", "anand", "rajesh", "naveen",
    "amit", "deepak", "gaurav", "suresh", "priya", "ananya", "sneha", "kavya",
]
LAST_NAMES = [
    "sharma", "verma", "singh", "kumar", "patel", "gupta", "reddy", "mehta",
    "joshi", "iyer", "nair", "chopra", "malhotra", "bhatia", "roy", "das",
]
EMAIL_DOMAINS = ["gmail.com", "yahoo.com", "outlook.com"]


def generate_random_email() -> str:
    first = random.choice(FIRST_NAMES)
    last = random.choice(LAST_NAMES)
    suffix = "".join(random.choices(string.digits, k=4))
    domain = random.choice(EMAIL_DOMAINS)
    return f"{first}.{last}{suffix}@{domain}"


def generate_random_phone() -> str:
    return random.choice(["6", "7", "8", "9"]) + "".join(random.choices(string.digits, k=9))


def format_proxy_url(raw: str | None) -> str | None:
    if not raw:
        return None
    raw = raw.strip()
    if not raw or raw.startswith("#"):
        return None
    if raw.startswith(("http://", "https://", "socks5://", "socks4://")):
        return raw
    parts = raw.split(":")
    if len(parts) == 4:
        host, port, user, pwd = parts
        return f"http://{urllib.parse.quote(user, safe='')}:{urllib.parse.quote(pwd, safe='')}@{host}:{port}"
    if len(parts) == 2:
        return f"http://{parts[0]}:{parts[1]}"
    return f"http://{raw}"


def extract_initial_state(html: str) -> dict:
    marker = "window.__INITIAL_STATE__"
    idx = html.find(marker)
    if idx == -1:
        return {}
    b0 = html.find("{", idx)
    if b0 == -1:
        return {}
    depth, in_str, esc, i = 0, False, False, b0
    while i < len(html):
        ch = html[i]
        if esc:
            esc = False
        elif ch == "\\" and in_str:
            esc = True
        elif ch == '"':
            in_str = not in_str
        elif not in_str:
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(html[b0: i + 1])
                    except Exception:
                        return {}
        i += 1
    return {}


def decrypt_seat_layout(b64_str: str) -> str:
    ct = base64.b64decode(b64_str)
    cipher = Cipher(algorithms.AES(SEAT_LAYOUT_KEY), modes.CBC(b"\x00" * 16))
    dec = cipher.decryptor()
    padded = dec.update(ct) + dec.finalize()
    unpadder = sym_padding.PKCS7(128).unpadder()
    raw = unpadder.update(padded) + unpadder.finalize()
    return raw.decode("utf-8")


def encode_multipart(fields: dict[str, str]) -> tuple[bytes, str]:
    boundary = "----WebKitFormBoundary" + "".join(
        random.choices(string.ascii_letters + string.digits, k=16)
    )
    parts = []
    for k, v in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n')
    parts.append(f"--{boundary}--\r\n")
    return "".join(parts).encode("utf-8"), f"multipart/form-data; boundary={boundary}"


def _base_headers(referer: str = "https://in.bookmyshow.com/", city: dict | None = None, bms_id: str = "") -> dict:
    h = {
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": referer,
        "User-Agent": DEFAULT_UA,
        "x-app-code": "WEB",
        "x-platform": "WEB",
        "x-platform-code": "WEB",
        "x-location-selection": "manual",
    }
    if bms_id:
        h["x-bms-id"] = bms_id
    if city:
        h["x-region-code"] = str(city.get("RegionCode", ""))
        h["x-region-slug"] = str(city.get("RegionSlug", ""))
        h["x-latitude"] = str(city.get("Lat", ""))
        h["x-longitude"] = str(city.get("Long", ""))
        h["x-geohash"] = str(city.get("GeoHash", ""))
    return h


def pick_random_city(session: requests.Session, use_all_cities: bool = False) -> tuple[dict, list[dict]]:
    r = session.get(
        "https://in.bookmyshow.com/api/explore/v1/discover/regions",
        headers=_base_headers(),
        timeout=20,
    )
    r.raise_for_status()
    bms = r.json().get("BookMyShow", {})
    top = [c for c in bms.get("TopCities", []) if c.get("AllowSales") == "Y"]
    other = [c for c in bms.get("OtherCities", []) if c.get("AllowSales") == "Y"]
    pool = (top + other) if use_all_cities else (top or other)
    if not pool:
        raise RuntimeError("No active cities found in BookMyShow regions API.")

    by_state: dict[str, list[dict]] = {}
    for city in pool:
        state = city.get("StateName") or city.get("RegionName") or "Unknown"
        by_state.setdefault(state, []).append(city)

    chosen_state = random.choice(list(by_state.keys()))
    chosen_city = random.choice(by_state[chosen_state])
    return chosen_city, pool


def _set_city_cookie(session: requests.Session, city: dict) -> dict:
    rgn_obj = {
        "regionCode": city.get("RegionCode", ""),
        "regionName": city.get("RegionName", ""),
        "subCode": "",
        "subName": "",
        "regionNameSlug": city.get("RegionSlug", ""),
        "regionCodeSlug": str(city.get("RegionCode", "")).lower(),
        "Lat": str(city.get("Lat", "")),
        "Long": str(city.get("Long", "")),
        "GeoHash": str(city.get("GeoHash", "")),
        "Seq": str(city.get("Seq", "")),
        "subtitle": "",
        "countryCode": city.get("CountryCode", "IN"),
    }
    session.cookies.set(
        "rgn",
        urllib.parse.quote(json.dumps(rgn_obj, separators=(",", ":"))),
        domain="in.bookmyshow.com",
        path="/",
    )
    return rgn_obj


def get_city_movies(session: requests.Session, city: dict, bms_id: str = "") -> list[dict]:
    _set_city_cookie(session, city)
    url = f"https://in.bookmyshow.com/explore/movies-{city['RegionSlug']}"
    r = session.get(url, headers={"Accept": "text/html,*/*"}, timeout=20)
    exp = {}
    if r.status_code == 200:
        state = extract_initial_state(r.text)
        exp = (state.get("exploreApi") or {}).get("queries") or {}

    def _extract_cards(queries_or_data):
        out = []
        seen = set()
        nodes = queries_or_data.values() if isinstance(queries_or_data, dict) else [queries_or_data]
        for q in nodes:
            data_node = q.get("data") if isinstance(q, dict) and "data" in q else q
            listings = (data_node or {}).get("listings") or []
            for lst in listings:
                for card in lst.get("cards") or []:
                    cta = card.get("ctaUrl") or (card.get("analytics") or {}).get("cta_url") or ""
                    ev = (card.get("analytics") or {}).get("event_code") or ""
                    m_ev = re.search(r"/(ET[0-9A-Z]+)", cta)
                    ev_code = ev or (m_ev.group(1) if m_ev else "")
                    if ev_code and ev_code not in seen:
                        seen.add(ev_code)
                        full_url = urllib.parse.urljoin("https://in.bookmyshow.com", cta)
                        out.append({"eventCode": ev_code, "url": full_url})
        return out

    movies = _extract_cards(exp)
    if not movies and bms_id:
        r_api = session.get(
            f"https://in.bookmyshow.com/api/explore/v1/discover/movies-{city['RegionSlug']}",
            headers=_base_headers(url, city, bms_id),
            timeout=20,
        )
        if r_api.status_code == 200:
            movies = _extract_cards([r_api.json()])
    return movies


def get_sorted_cheapest_showtimes(
    session: requests.Session, city: dict, event_code: str, bms_id: str
) -> list[dict]:
    today = datetime.now(IST).strftime("%Y%m%d")
    tomorrow = (datetime.now(IST) + timedelta(days=1)).strftime("%Y%m%d")
    candidates = []
    seen = set()

    for dcode in (today, tomorrow):
        r = session.get(
            "https://in.bookmyshow.com/api/movies-data/v5/showtimes-by-event/primary-dynamic",
            params={
                "etCodes": event_code,
                "dateCode": dcode,
                "isDesktop": "true",
                "regionCode": city["RegionCode"],
                "xLocationShared": "false",
                "memberId": "",
                "lsId": "",
                "subCode": "",
                "appCode": "WEB",
                "refEventCode": event_code,
            },
            headers=_base_headers("https://in.bookmyshow.com/", city, bms_id),
            timeout=20,
        )
        if r.status_code != 200:
            continue
        data = r.json().get("data") or {}
        gl = next((w for w in data.get("showtimeWidgets", []) if w.get("type") == "groupList"), None)
        if not gl:
            continue

        for grp in gl.get("data") or []:
            for v in grp.get("data") or []:
                v_add = v.get("additionalData") or {}
                venue_code = v_add.get("venueCode") or ""
                venue_name = v_add.get("venueName") or ""
                for sec in v.get("showtimesSections") or []:
                    for sh in sec.get("showtimes") or []:
                        add = sh.get("additionalData") or {}
                        session_id = str(add.get("sessionId") or "")
                        show_date = str(add.get("showDateCode") or dcode)
                        show_time = str(add.get("showTime") or sh.get("title") or "")
                        if not session_id or not venue_code or str(add.get("availStatus")) == "0":
                            continue
                        key = (venue_code, session_id, show_date)
                        if key in seen:
                            continue
                        seen.add(key)

                        widgets = (
                            (sh.get("customGestureCTA") or {})
                            .get("additionalData", {})
                            .get("bottomSheetData", {})
                            .get("widgets")
                            or []
                        )
                        prices = []
                        for w in widgets:
                            vd = w.get("variableData") or {}
                            cost = vd.get("seatCost")
                            avail_txt = vd.get("seatAvalibility") or ""
                            if cost and (not avail_txt or re.search(r"avail|fast", avail_txt, re.I)):
                                num = re.sub(r"[^0-9.]", "", str(cost))
                                if num:
                                    try:
                                        val = float(num)
                                        if val > 0:
                                            prices.append(val)
                                    except ValueError:
                                        pass
                        min_price = min(prices) if prices else float("inf")
                        if min_price == float("inf"):
                            for flt in sh.get("filters") or []:
                                pm = re.match(r"^pf(\d+)$", str(flt))
                                if pm:
                                    idx = int(pm.group(1))
                                    if 1 <= idx <= 9:
                                        min_price = min(min_price, float((idx - 1) * 100 + 1))

                        candidates.append({
                            "venueCode": venue_code,
                            "venueName": venue_name,
                            "sessionId": session_id,
                            "showDateCode": show_date,
                            "showTime": show_time,
                            "minPrice": min_price if min_price != float("inf") else 999999.0,
                        })
        if candidates and dcode == today:

            if min(c["minPrice"] for c in candidates) <= 200:
                break

    random.shuffle(candidates)
    candidates.sort(key=lambda c: c["minPrice"])
    return candidates


def fetch_cheapest_seats_and_book(
    session: requests.Session,
    city: dict,
    event_code: str,
    show: dict,
    bms_id: str,
) -> tuple[dict, dict] | None:
    venue_code = show["venueCode"]
    session_id = show["sessionId"]
    date_code = show["showDateCode"]
    region_code = city["RegionCode"]
    region_code_slug = city["RegionCode"].lower()
    seat_referer = (
        f"https://in.bookmyshow.com/movies/{region_code_slug}/seat-layout/"
        f"{event_code}/{venue_code}/{session_id}/{date_code}"
    )
    api_h = _base_headers(seat_referer, city, bms_id)

    r_prim = session.get(
        "https://in.bookmyshow.com/api/movies-data/seatlayout/v1/primary",
        params={
            "eventCode": event_code,
            "dateCode": date_code,
            "regionCode": region_code,
            "venueCode": venue_code,
        },
        headers=api_h,
        timeout=20,
    )
    if r_prim.status_code != 200:
        return None
    prim_data = r_prim.json().get("data") or {}
    venue_info = prim_data.get("venue") or {}
    if venue_info.get("isFullLayout") == "N":
        return None
    comp_code = venue_info.get("compCode") or ""
    sessions = prim_data.get("showTimes") or []
    sess = next((x for x in sessions if str(x.get("sessionId")) == session_id), None)
    if not sess:
        return None
    cats = sess.get("categories") or []
    cat_map = {c.get("areaCatCode"): c for c in cats if c.get("areaCatCode")}

    form_data = {
        "strAppCode": "WEB",
        "lngTransactionIdentifier": "0",
        "strCommand": "GETSEATLAYOUT",
        "strVenueCode": venue_code,
        "strParam1": session_id,
        "strParam2": "WEB",
        "strParam3": "",
        "strParam4": "",
        "strParam5": "Y",
        "strParam6": "N",
        "strParam7": "N",
        "strParam8": "",
        "strParam9": "",
        "strParam10": "",
        "strFormat": "json",
    }
    body, ctype = encode_multipart(form_data)
    r_dt = session.post(
        "https://services-in.bookmyshow.com/doTrans.aspx",
        data=body,
        headers={
            **api_h,
            "Content-Type": ctype,
            "Origin": "https://in.bookmyshow.com",
            "Referer": "https://in.bookmyshow.com/",
        },
        timeout=20,
    )
    if r_dt.status_code != 200:
        return None
    bms_node = (r_dt.json() or {}).get("BookMyShow") or {}
    if str(bms_node.get("blnSuccess")).lower() != "true" or not isinstance(bms_node.get("strData"), str):
        return None

    dec_str = decrypt_seat_layout(bms_node["strData"])
    if "||" not in dec_str:
        return None
    area_part, row_part = dec_str.split("||", 1)

    area_map = {}
    for a in area_part.split("|"):
        if not a:
            continue
        p = a.split(":")
        if len(p) >= 4:
            area_map[p[1]] = {
                "desc": p[0],
                "areaId": p[1],
                "areaCode": p[2],
                "areaNumber": p[3],
                **cat_map.get(p[2], {}),
            }

    avail = []
    for rw in row_part.split("|"):
        if not rw:
            continue
        parts = rw.split(":")
        if len(parts) < 3:
            continue
        row_id, row_num = parts[0], parts[1]
        for tok in parts[2:]:
            seg = tok.split("+")[0]
            if len(seg) >= 3 and seg[1] == "1":
                aid = seg[0]
                snum = seg[2:]
                ai = area_map.get(aid)
                if ai and ai.get("curPrice") and ai.get("priceCode"):
                    try:
                        p_val = float(str(ai["curPrice"]))
                    except ValueError:
                        continue
                    avail.append({
                        "areaCode": ai["areaCode"],
                        "areaNumber": ai["areaNumber"],
                        "priceCode": ai["priceCode"],
                        "curPrice": p_val,
                        "rowId": row_id,
                        "rowNum": row_num,
                        "seatNumber": snum,
                    })

    if not avail:
        return None

    random.shuffle(avail)
    avail.sort(key=lambda x: x["curPrice"])

    for seat in avail[:5]:
        payload = {
            "appCode": "WEB",
            "venueCode": venue_code,
            "eventCode": event_code,
            "sessionId": session_id,
            "numberOfTickets": 1,
            "ticketCategory": seat["priceCode"],
            "selectedSeats": (
                f"|1|{seat['areaCode']}|{seat['areaNumber']}|{seat['rowId']}|{seat['seatNumber']}|"
            ),
            "bmsId": bms_id,
            "token": BOOKING_TOKEN,
            "seatLayoutType": "Y",
            "offerData": {"offerSelected": False},
            "companyCode": comp_code,
        }
        r_bk = session.post(
            "https://in.bookmyshow.com/api/v2/mobile/booking/movies",
            json=payload,
            headers={
                **api_h,
                "Content-Type": "application/json",
                "Origin": "https://in.bookmyshow.com",
            },
            timeout=20,
        )
        if r_bk.status_code == 200:
            res_j = r_bk.json()
            if res_j.get("transactionId") and res_j.get("transactionUID"):
                return seat, {
                    **res_j,
                    "compCode": comp_code,
                    "amountPayable": seat["curPrice"],
                }

    return None


def export_bms_grab(
    session: requests.Session,
    city: dict,
    event_code: str,
    venue_code: str,
    book_res: dict,
    email: str,
    phone: str,
    out_dir: Path,
) -> tuple[Path, dict]:
    order_url = f"https://in.bookmyshow.com/order-summary/{event_code}/{venue_code}"
    rgn_obj = {
        "regionCode": city.get("RegionCode", ""),
        "regionName": city.get("RegionName", ""),
        "subCode": "",
        "subName": "",
        "regionNameSlug": city.get("RegionSlug", ""),
        "regionCodeSlug": str(city.get("RegionCode", "")).lower(),
        "Lat": str(city.get("Lat", "")),
        "Long": str(city.get("Long", "")),
        "GeoHash": str(city.get("GeoHash", "")),
        "Seq": str(city.get("Seq", "")),
        "subtitle": "",
        "countryCode": city.get("CountryCode", "IN"),
    }
    user_details = {
        "deemedUserEmail": email,
        "deemedUserMobile": phone,
        "countryCode": "+91",
        "isdCountryCode": "IN",
    }
    ud_obj = {
        "MEMBERID": "",
        "LSID": "",
        "MOBILE": phone,
        "MEMBEREMAIL": email,
        "ISDCODE": "+91",
        "ISDCOUNTRYCODE": "IN",
    }
    txn_info = {
        "transactionId": str(book_res["transactionId"]),
        "transactionUID": str(book_res["transactionUID"]),
        "bookingId": str(book_res.get("bookingId") or ""),
        "numberOfTickets": 1,
        "venueCode": venue_code,
        "eventCode": event_code,
        "userPreference": {"ticketType": "mTicket"},
        "flow": "movies",
        "eventType": "MT",
        "companyCode": book_res.get("compCode", ""),
        "amountPayable": book_res.get("amountPayable", 0),
        "numericBookingId": book_res.get("numericBookingId", 0),
        "appCode": "WEB",
        "customerStatus": "gc",
    }


    for cname, cval in (
        ("rgn", json.dumps(rgn_obj, separators=(",", ":"))),
        ("userDetails", urllib.parse.quote(json.dumps(user_details, separators=(",", ":")))),
        ("transactionInformation", urllib.parse.quote(json.dumps(txn_info, separators=(",", ":")))),
        ("preferences", urllib.parse.quote(json.dumps({"ticketType": "M-TICKET"}, separators=(",", ":")))),
    ):
        session.cookies.set(cname, cval, domain="in.bookmyshow.com", path="/")


    r_sum = session.get(
        order_url,
        headers={
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US",
            "Referer": "https://in.bookmyshow.com/",
            "User-Agent": DEFAULT_UA,
        },
        timeout=20,
    )
    sum_state = extract_initial_state(r_sum.text) if r_sum.status_code == 200 else {}
    app_cfg = sum_state.get("appConfig") or {
        "appCode": "WEB",
        "platformCode": "WEB",
        "userAgent": DEFAULT_UA,
        "deviceType": "desktop",
        "trueClientIp": "",
    }
    bms_id = (session.cookies.get("bmsId") or "").strip('"')

    cookies_list = []
    for c in session.cookies.jar:
        cookies_list.append({
            "name": c.name,
            "value": c.value,
            "domain": c.domain or ".bookmyshow.com",
            "path": c.path or "/",
        })

    grab = {
        "url": order_url,
        "orderSummaryUrl": order_url,
        "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "cookies": cookies_list,
        "initialState": {
            "appConfig": app_cfg,
            "config": sum_state.get("config", {}),
            "cookies": {
                "rgn": rgn_obj,
                "userDetails": user_details,
                "ud": ud_obj,
                "platform": {"segments": "", "tooltipIds": ""},
                "bmsId": bms_id,
                "transactionInformation": txn_info,
            },
        },
    }

    ts_label = datetime.now(IST).strftime("%Y-%m-%dT%H-%M-%S")
    out_path = out_dir / f"bms_grab_{ts_label}.json"
    out_path.write_text(json.dumps(grab, indent=2, ensure_ascii=False), encoding="utf-8")
    return out_path, grab


def run_checkout_generator(
    use_all_cities: bool = False,
    proxy: str | None = None,
    keep_open: bool = False,
) -> Path:
    kwargs = {"impersonate": _IMPERSONATE}
    proxy_url = format_proxy_url(proxy)
    if proxy_url:
        kwargs["proxies"] = {"http": proxy_url, "https": proxy_url}

    session = requests.Session(**kwargs)

    print("[1/6] Initializing BookMyShow HTTP session ...")
    r_home = session.get(
        "https://in.bookmyshow.com/",
        headers={"Accept": "text/html,*/*", "User-Agent": DEFAULT_UA},
        timeout=20,
    )
    if r_home.status_code != 200:
        raise RuntimeError(f"BookMyShow homepage HTTP {r_home.status_code}")

    bms_id = (session.cookies.get("bmsId") or "").strip('"')
    if not bms_id:
        bms_id = f"1.{random.randint(100000000, 999999999)}.{int(time.time() * 1000)}"

    chosen_city = None
    chosen_movie = None
    chosen_show = None
    chosen_seat = None
    book_res = None

    for city_attempt in range(1, 8):
        city, _ = pick_random_city(session, use_all_cities=use_all_cities)
        state_name = city.get("StateName") or "N/A"
        print(
            f"[2/6] Random State/City (attempt {city_attempt}): "
            f"{state_name} / {city['RegionName']} ({city['RegionSlug']})"
        )

        movies = get_city_movies(session, city, bms_id)
        if not movies:
            print("      No movies listed in this city, retrying...")
            continue

        random.shuffle(movies)
        print(f"[3/6] Found {len(movies)} movies; sampling bookable movie & cheapest showtime...")
        for mv in movies[:8]:
            ev_code = mv["eventCode"]
            shows = get_sorted_cheapest_showtimes(session, city, ev_code, bms_id)
            if not shows:
                continue
            for sh in shows[:3]:
                print(
                    f"      Trying {mv['url']} | {sh['venueName']} @ {sh['showTime']} "
                    f"(from ₹{sh['minPrice']:.0f})"
                )
                booked = fetch_cheapest_seats_and_book(session, city, ev_code, sh, bms_id)
                if booked:
                    chosen_city = city
                    chosen_movie = mv
                    chosen_show = sh
                    chosen_seat, book_res = booked
                    break
            if book_res:
                break
        if book_res:
            break

    if not book_res or not chosen_city or not chosen_movie or not chosen_show or not chosen_seat:
        raise RuntimeError("Could not find an available seat across sampled cities/movies.")

    print(
        f"[4/6] Selected showtime {chosen_show['showTime']} ({chosen_show['showDateCode']}) "
        f"@ {chosen_show['venueName']}"
    )
    print(
        f"[5/6] Blocked cheapest seat Row {chosen_seat['rowNum']} Seat {chosen_seat['seatNumber']} "
        f"(₹{chosen_seat['curPrice']:.2f})"
    )

    email = generate_random_email()
    phone = generate_random_phone()
    print(f"[6/6] Applying random contact details: email={email} | phone={phone}")

    out_path, grab = export_bms_grab(
        session,
        chosen_city,
        chosen_movie["eventCode"],
        chosen_show["venueCode"],
        book_res,
        email,
        phone,
        Path("."),
    )
    txn = grab["initialState"]["cookies"]["transactionInformation"]

    print("\n" + "=" * 60)
    print(" CHECKOUT GENERATED (Pure HTTP / curl_cffi)")
    print("=" * 60)
    print(f" State / City   : {chosen_city.get('StateName', 'N/A')} / {chosen_city['RegionName']}")
    print(f" Movie URL      : {chosen_movie['url']}")
    print(f" Venue / Time   : {chosen_show['venueName']} @ {chosen_show['showTime']}")
    print(f" Seat           : Row {chosen_seat['rowNum']} Seat {chosen_seat['seatNumber']} (₹{chosen_seat['curPrice']:.2f})")
    print(f" Email / Phone  : {email} / {phone}")
    print(f" Checkout URL   : {grab['orderSummaryUrl']}")
    print(f" Transaction ID : {txn['transactionId']}")
    print(f" Booking ID     : {txn['bookingId']}")
    print(f" Amount Payable : ₹{txn['amountPayable']}")
    print(f" Saved Grab JSON: {out_path.resolve()}")
    print("=" * 60)
    return out_path


def main() -> None:
    parser = argparse.ArgumentParser(
        description="BookMyShow random city/movie/cheapest-seat checkout generator (requests only)"
    )
    parser.add_argument(
        "--all-cities",
        action="store_true",
        help="Sample across all 2,000+ cities instead of TopCities",
    )
    parser.add_argument(
        "--proxy",
        default=None,
        help="Optional proxy in ip:port:user:pass or URL format",
    )
    args = parser.parse_args()
    run_checkout_generator(use_all_cities=args.all_cities, proxy=args.proxy)


if __name__ == "__main__":
    main()


CHECKOUT_PROXY = None
_keeper_started = False


def _cleanup_expired_checkouts(checkout_dir: Path, expire_seconds: int = 480) -> list[Path]:
    now = time.time()
    valid = []
    for p in sorted(checkout_dir.glob("bms_grab_*.json")):
        try:
            age = now - p.stat().st_mtime
            if age > expire_seconds:
                p.unlink(missing_ok=True)
            else:
                valid.append(p)
        except Exception:
            pass
    return valid


def start_background_checkout_keeper(
    checkout_dir: str | Path = Path(__file__).resolve().parent / "checkout",
    target_count: int = 5,
    expire_seconds: int = 480,
):
    global _keeper_started
    if _keeper_started:
        return
    _keeper_started = True
    cdir = Path(checkout_dir)
    cdir.mkdir(parents=True, exist_ok=True)
    initial_valid = _cleanup_expired_checkouts(cdir, expire_seconds=expire_seconds)
    print(f"[checkout_keeper] Startup: {len(initial_valid)}/{target_count} valid checkout JSON(s) in {cdir}", flush=True)

    import threading

    def _worker():
        while True:
            try:
                valid = _cleanup_expired_checkouts(cdir, expire_seconds=expire_seconds)
                if len(valid) < target_count:
                    old_cwd = os.getcwd()
                    try:
                        os.chdir(str(cdir))
                        run_checkout_generator(proxy=CHECKOUT_PROXY)
                    finally:
                        os.chdir(old_cwd)
                    time.sleep(2)
                else:
                    time.sleep(10)
            except Exception as exc:
                print(f"[checkout_keeper] error: {exc}")
                time.sleep(10)

    t = threading.Thread(target=_worker, daemon=True)
    t.start()

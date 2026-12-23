import csv
import os
import time
from datetime import datetime, timedelta, timezone
import requests

VN30_SYMBOLS = [
    "ACB", "BCM", "BID", "BVH", "CTG", "FPT", "GAS", "GVR", "HDB", "HPG",
    "MBB", "MSN", "MWG", "PLX", "POW", "SAB", "SHB", "SSB", "SSI", "STB",
    "TCB", "TPB", "VCB", "VHM", "VIB", "VIC", "VJC", "VNM", "VPB", "VRE",
]

VCI_CHART_URL = "https://trading.vietcap.com.vn/api/chart/OHLCChart/gap-chart"
VCI_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Content-Type": "application/json",
    "Origin": "https://trading.vietcap.com.vn",
    "Referer": "https://trading.vietcap.com.vn/",
}
VN_TZ = timezone(timedelta(hours=7))


def _to_end_stamp(end_date: str | None = None) -> int:
    if end_date is None:
        dt = datetime.now(VN_TZ).replace(hour=23, minute=59, second=59)
    else:
        dt = datetime.strptime(end_date, "%Y-%m-%d").replace(hour=23, minute=59, second=59, tzinfo=VN_TZ)
    return int(dt.timestamp())


def get_expected_session_date(now_dt: datetime | None = None) -> str:
    dt = now_dt or datetime.now(VN_TZ)
    d = dt.date()

    if d.weekday() == 5:
        d = d - timedelta(days=1)
    elif d.weekday() == 6:
        d = d - timedelta(days=2)
    elif dt.hour < 15:
        d = d - timedelta(days=1)
        if d.weekday() == 6:
            d = d - timedelta(days=2)
        elif d.weekday() == 5:
            d = d - timedelta(days=1)

    return d.strftime("%Y-%m-%d")


def is_csv_up_to_date(file_path: str, expected_date: str) -> tuple[bool, str | None]:
    if not os.path.exists(file_path) or os.path.getsize(file_path) < 100:
        return False, None

    try:
        with open(file_path, mode="r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            dates = []
            for row in reader:
                t_val = (row.get("time") or "").strip()
                c_val = (row.get("close") or "").strip()
                if t_val and c_val:
                    dates.append(t_val[:10])
            if not dates:
                return False, None
            last_date_str = max(dates)
            return last_date_str >= expected_date, last_date_str
    except Exception:
        return False, None


def fetch_history(symbol: str, end_date: str | None = None, count_back: int = 750) -> list[dict]:
    payload = {
        "timeFrame": "ONE_DAY",
        "symbols": [symbol],
        "to": _to_end_stamp(end_date),
        "countBack": count_back,
    }

    resp = requests.post(VCI_CHART_URL, json=payload, headers=VCI_HEADERS, timeout=20)
    if not resp.ok:
        print(f"\n[DEBUG {symbol}] HTTP {resp.status_code} | payload={payload}\nresp={resp.text[:500]}")
    resp.raise_for_status()
    raw = resp.json()

    if isinstance(raw, dict) and "data" in raw:
        raw = raw["data"]

    item = raw[0] if isinstance(raw, list) and raw else raw
    if not isinstance(item, dict) or not item.get("t"):
        return []

    ts_list = item.get("t", [])
    o_list = item.get("o", [])
    h_list = item.get("h", [])
    l_list = item.get("l", [])
    c_list = item.get("c", [])
    v_list = item.get("v", [])

    by_time: dict[str, dict] = {}
    for t, o, h, l, c, v in zip(ts_list, o_list, h_list, l_list, c_list, v_list):
        if t is None or c is None:
            continue
        dt_str = datetime.fromtimestamp(float(t), tz=VN_TZ).strftime("%Y-%m-%d %H:%M:%S")
        by_time[dt_str] = {
            "time": dt_str,
            "open": float(o),
            "high": float(h),
            "low": float(l),
            "close": float(c),
            "volume": float(v) if v is not None else 0.0,
        }

    return [by_time[k] for k in sorted(by_time.keys())]


def write_rows_csv(file_path: str, rows: list[dict]) -> None:
    fieldnames = ["time", "open", "high", "low", "close", "volume"]
    with open(file_path, mode="w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def main():
    output_dir = "data"
    os.makedirs(output_dir, exist_ok=True)

    expected_date = get_expected_session_date()
    print(f"=== PIPELINE TẢI DỮ LIỆU VN30 ({len(VN30_SYMBOLS)} MÃ) | PHIÊN KỲ VỌNG: {expected_date} ===")
    start_time = time.time()
    success_count = 0

    for idx, sym in enumerate(VN30_SYMBOLS, 1):
        file_path = os.path.join(output_dir, f"{sym}_data.csv")

        up_to_date, last_date = is_csv_up_to_date(file_path, expected_date)
        if up_to_date:
            print(f"[{idx:02d}/30] {sym}: ⏩ Đã cập nhật đến {last_date}, bỏ qua.")
            success_count += 1
            continue

        reason = f"chỉ có dữ liệu tới {last_date}" if last_date else "chưa có file hoặc file lỗi"
        print(f"[{idx:02d}/30] Đang tải {sym} ({reason})...", end=" ", flush=True)

        max_retries = 2
        for attempt in range(max_retries + 1):
            try:
                rows = fetch_history(sym)
                if rows:
                    write_rows_csv(file_path, rows)
                    new_last = max(r["time"][:10] for r in rows)
                    print(f"✅ Hoàn tất ({len(rows)} phiên, mới nhất: {new_last})")
                    success_count += 1
                    break
                else:
                    print("❌ Không có dữ liệu")
                    break
            except Exception as e:
                err_msg = str(e)
                is_rate_limit = any(k in err_msg.lower() for k in ("rate limit", "429", "too many requests"))
                if is_rate_limit and attempt < max_retries:
                    print("⏳ Chạm giới hạn, nghỉ 25s trước khi thử lại...")
                    time.sleep(25)
                else:
                    print(f"❌ Lỗi: {err_msg}")
                    break

        time.sleep(3.5)

    elapsed = round(time.time() - start_time, 1)
    print("\n" + "=" * 50)
    print(f"Tổng kết: Sẵn sàng {success_count}/30 mã | Thời gian: {elapsed}s")


if __name__ == "__main__":
    main()
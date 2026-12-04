import csv
import math
import os
from datetime import datetime
import requests


def send_telegram_message(message: str):
    """Gửi tin nhắn qua Telegram Bot (tự chia đoạn nếu vượt giới hạn 4096 ký tự)."""
    bot_token = os.getenv("TELEGRAM_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")

    if not bot_token or not chat_id:
        print("[!] Thiếu Telegram Token hoặc Chat ID. Chỉ in kết quả ra màn hình.")
        return

    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    max_len = 4000
    chunks = [message[i : i + max_len] for i in range(0, len(message), max_len)]

    for chunk in chunks:
        payload = {
            "chat_id": chat_id,
            "text": chunk,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        try:
            resp = requests.post(url, data=payload, timeout=15)
            resp.raise_for_status()
        except Exception as e:
            print(f"Lỗi khi gửi Telegram: {e}")


def _format_price(val: float) -> str:
    """Định dạng giá: nếu >= 500 thì làm tròn nguyên, nhỏ hơn thì giữ 2 số lẻ."""
    if abs(val) >= 500:
        return f"{round(val):,}"
    return f"{val:,.2f}"


def _format_pct(pct: float) -> str:
    sign = "+" if pct > 0 else ""
    return f"{sign}{pct:.2f}%"


def _calc_trade_levels(
    close_val: float, high_val: float, low_val: float, target_mult: float = 2.0
) -> tuple[str, str]:
    """Tính giá mục tiêu tham chiếu theo biên độ nến (high - low) và tỷ lệ R:R."""
    risk = close_val - low_val
    candle_range = high_val - low_val
    if risk <= 0 or candle_range <= 0:
        return "N/A", "N/A"

    target_val = close_val + target_mult * candle_range
    rr_val = (target_val - close_val) / risk
    return _format_price(target_val), f"1:{rr_val:.2f}"


def _load_ohlcv_rows(file_path: str) -> list[dict]:
    """Đọc file CSV bằng thư viện chuẩn csv, sắp xếp theo thời gian tăng dần."""
    rows = []
    with open(file_path, mode="r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for r in reader:
            t_val = (r.get("time") or "").strip()
            if not t_val:
                continue
            try:
                rows.append({
                    "time": t_val,
                    "open": float(r["open"]),
                    "high": float(r["high"]),
                    "low": float(r["low"]),
                    "close": float(r["close"]),
                    "volume": float(r["volume"]),
                })
            except (ValueError, KeyError, TypeError):
                continue

    rows.sort(key=lambda x: x["time"])
    return rows


def scan_market(
    data_dir: str = "data",
    rvol_min: float = 2.0,
    pct_min: float = 2.0,
    target_mult: float = 2.0,
):
    print("=== 🔎 BỘ QUÉT TÍN HIỆU DÒNG TIỀN ĐỘT BIẾN (VN30) ===")
    signals = []
    watchlist_rows = []
    latest_dates = []

    if not os.path.isdir(data_dir):
        print(f"[!] Không tìm thấy thư mục {data_dir}")
        return

    for file_name in sorted(os.listdir(data_dir)):
        if not file_name.endswith("_data.csv"):
            continue

        symbol = file_name.split("_")[0]
        file_path = os.path.join(data_dir, file_name)

        try:
            rows = _load_ohlcv_rows(file_path)
            if len(rows) < 21:
                continue

            last_row = rows[-1]
            prev_row = rows[-2]
            if prev_row["close"] == 0:
                continue

            recent_20_vols = [r["volume"] for r in rows[-20:]]
            vol_ma20 = sum(recent_20_vols) / 20.0
            if vol_ma20 <= 0:
                continue

            rvol = last_row["volume"] / vol_ma20
            pct = ((last_row["close"] - prev_row["close"]) / prev_row["close"]) * 100.0
            close_val = last_row["close"]
            high_val = last_row["high"]
            low_val = last_row["low"]
            vol_val = int(round(last_row["volume"]))

            if math.isnan(rvol) or math.isnan(pct):
                continue

            latest_dates.append(last_row["time"][:10])

            watchlist_rows.append({
                "symbol": symbol,
                "close": close_val,
                "pct": pct,
                "rvol": rvol,
                "volume": vol_val,
            })

            if rvol >= rvol_min and pct >= pct_min:
                target_str, rr_str = _calc_trade_levels(
                    close_val=close_val,
                    high_val=high_val,
                    low_val=low_val,
                    target_mult=target_mult,
                )
                signals.append(
                    f"🟢 <b>{symbol}</b> — Giá: <code>{_format_price(close_val)}</code> (<b>{_format_pct(pct)}</b>)\n"
                    f"• Vol: <code>{vol_val:,}</code> (<b>RVol: {rvol:.2f}x</b>)\n"
                    f"• Mục tiêu: <code>{target_str}</code> | Cắt lỗ: <code>{_format_price(low_val)}</code> | R:R: <code>{rr_str}</code>"
                )
        except Exception as e:
            print(f"[!] Lỗi xử lý {symbol}: {e}")

    session_date = max(latest_dates) if latest_dates else datetime.now().strftime("%Y-%m-%d")

    if signals:
        body = "\n\n".join(signals)
        msg = (
            f"🚀 <b>VN30 BREAKOUT SIGNAL</b> | <i>{session_date}</i>\n"
            f"Điều kiện: <code>RVol ≥ {rvol_min:.1f}x</code> &amp; <code>Tăng ≥ +{pct_min:.1f}%</code> (<b>{len(signals)}</b> mã)\n\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"{body}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"<i>Mục tiêu tính theo {target_mult:.1f}x biên độ nến. Chỉ mang tính tham khảo.</i>"
        )
    else:
        top3 = sorted(watchlist_rows, key=lambda x: x["rvol"], reverse=True)[:3]
        if top3:
            top_lines = "\n".join(
                f"{idx}. <b>{row['symbol']}</b> — RVol: <code>{row['rvol']:.2f}x</code> | Giá: <code>{_format_price(row['close'])}</code> (<code>{_format_pct(row['pct'])}</code>)"
                for idx, row in enumerate(top3, 1)
            )
            watchlist_block = f"\n\n📌 <b>Top 3 RVol cao nhất phiên để theo dõi:</b>\n{top_lines}"
        else:
            watchlist_block = ""

        msg = (
            f"💤 <b>VN30 — KHÔNG CÓ TÍN HIỆU BREAKOUT</b> | <i>{session_date}</i>\n"
            f"Điều kiện: <code>RVol ≥ {rvol_min:.1f}x</code> &amp; <code>Tăng ≥ +{pct_min:.1f}%</code>"
            f"{watchlist_block}"
        )

    print(msg)
    send_telegram_message(msg)


if __name__ == "__main__":
    scan_market()
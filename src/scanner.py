import csv
import math
import os
from datetime import datetime
from unittest import signals
import requests

from fetch_vn30 import VN_TZ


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

def _format_close_pos(close_pos: float, warn_low: bool = False) -> str:
    """Hiển thị vị trí đóng nến (0→1) và gắn cảnh báo khi đóng sát đáy ngày."""
    text = f"<code>{close_pos:.2f}</code>"
    if warn_low and close_pos < 0.30:
        return f"{text} ⚠️ <i>(bán ngược)</i>"
    return text


def _to_vnd_price(price_val: float) -> float:
    """Chuẩn hóa đơn vị giá về VNĐ (trường hợp CSV lưu theo nghìn đồng như 70.30)."""
    return price_val if abs(price_val) >= 500 else price_val * 1000.0


def _calc_trade_levels(
    close_val: float,
    high_val: float,
    low_val: float,
    prev_low: float | None = None,
    t1_mult: float = 1.0,
    t2_mult: float = 1.5,
    prev_low_max_gap_pct: float = 2.0,
    risk_warn_pct: float = 5.0,
    risk_max_pct: float = 7.0,
) -> dict:
    """Tính Stop-Loss, Risk %, T1/T2 và R:R sát thực tế giao dịch HOSE.

    Quy tắc:
    - Mặc định cắt lỗ ở `low`. Nếu `prev_low` thấp hơn `low` nhưng cách `low`
      không quá `prev_low_max_gap_pct`% thì lấy `prev_low` để tránh quét râu nến.
    - Risk % = (close - stop_loss) / close * 100.
      * > risk_max_pct (7%): gắn cờ "skip" (bỏ qua / quá rủi ro).
      * > risk_warn_pct (5%): gắn cờ "reduce" (hạ tỷ trọng ~50%).
      * Còn lại: "ok".
    """
    candle_range = high_val - low_val
    stop_loss = low_val
    stop_source = "low"

    if (
        prev_low is not None
        and prev_low < low_val
        and low_val > 0
        and ((low_val - prev_low) / low_val) * 100.0 <= prev_low_max_gap_pct
    ):
        stop_loss = prev_low
        stop_source = "prev_low"

    risk = close_val - stop_loss
    if close_val <= 0 or risk <= 0 or candle_range <= 0:
        return {
            "valid": False,
            "stop_loss": stop_loss,
            "stop_str": _format_price(stop_loss),
            "stop_source": stop_source,
            "risk_pct": None,
            "risk_status": "invalid",
            "risk_note": "N/A",
            "t1_str": "N/A",
            "t2_str": "N/A",
            "rr_t1_str": "N/A",
            "rr_t2_str": "N/A",
        }

    risk_pct = (risk / close_val) * 100.0
    if risk_pct > risk_max_pct:
        risk_status = "skip"
        risk_note = f"Rủi ro {risk_pct:.2f}% > {risk_max_pct:g}% (nên bỏ qua)"
    elif risk_pct > risk_warn_pct:
        risk_status = "reduce"
        risk_note = f"Rủi ro {risk_pct:.2f}% (hạ tỷ trọng)"
    else:
        risk_status = "ok"
        risk_note = f"Rủi ro {risk_pct:.2f}%"

    t1_val = close_val + t1_mult * candle_range
    t2_val = close_val + t2_mult * candle_range
    rr_t1 = (t1_val - close_val) / risk
    rr_t2 = (t2_val - close_val) / risk

    return {
        "valid": True,
        "stop_loss": stop_loss,
        "stop_str": _format_price(stop_loss),
        "stop_source": stop_source,
        "risk_pct": risk_pct,
        "risk_status": risk_status,
        "risk_note": risk_note,
        "t1_str": _format_price(t1_val),
        "t2_str": _format_price(t2_val),
        "rr_t1_str": f"1:{rr_t1:.2f}",
        "rr_t2_str": f"1:{rr_t2:.2f}",
    }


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


def _calc_sma(values: list[float], period: int) -> float | None:
    """Tính trung bình động giản đơn (SMA) nếu đủ số phiên."""
    if len(values) < period:
        return None
    return sum(values[-period:]) / float(period)


def _check_core_filters(
    close_val: float,
    high_val: float,
    low_val: float,
    vol_val: float,
    vol_ma20: float,
    pct: float,
    ma20: float,
    ma50: float | None,
    rvol: float,
    rvol_min: float,
    pct_min: float,
    pct_max: float,
    min_trading_value: float,
    close_pos_min: float,
    max_ext_ma20_pct: float | None,
) -> tuple[bool, list[str], dict]:
    """Kiểm tra bộ lọc đột biến cơ bản + 5 lớp lọc cốt lõi."""
    reasons = []

    trading_value_vnd = _to_vnd_price(close_val) * vol_val
    candle_range = high_val - low_val
    close_pos = (close_val - low_val) / candle_range if candle_range > 0 else 0.0
    ext_ma20_pct = ((close_val - ma20) / ma20) * 100.0 if ma20 > 0 else 0.0

    # Điều kiện gốc
    if rvol < rvol_min:
        reasons.append(f"RVol {rvol:.2f}x < {rvol_min:.1f}x")
    if pct < pct_min:
        reasons.append(f"Tăng {pct:.2f}% < {pct_min:.1f}%")

    # 1. Thanh khoản tối thiểu
    if vol_val < vol_ma20:
        reasons.append(f"Vol {int(round(vol_val)):,} < VolMA20 {int(round(vol_ma20)):,}")
    if trading_value_vnd < min_trading_value:
        reasons.append(
            f"GTGD {trading_value_vnd / 1e9:.1f} tỷ < {min_trading_value / 1e9:.0f} tỷ"
        )

    # 2. Vị trí đóng cửa trong nến (Close Position)
    if candle_range <= 0 or close_pos < close_pos_min:
        reasons.append(f"Đóng nến {close_pos:.2f} < {close_pos_min:.2f}")

    # 4. Chống đu trần / quá nhiệt
    if pct > pct_max:
        reasons.append(f"Tăng {pct:.2f}% > {pct_max:.1f}% (sát trần/quá nhiệt)")
    if max_ext_ma20_pct is not None and ext_ma20_pct > max_ext_ma20_pct:
        reasons.append(
            f"Giãn MA20 +{ext_ma20_pct:.2f}% > +{max_ext_ma20_pct:.1f}%"
        )

    # 5. Xác nhận xu hướng nền
    if close_val <= ma20:
        reasons.append(
            f"Giá {_format_price(close_val)} <= MA20 {_format_price(ma20)}"
        )
    if ma50 is not None and ma20 < ma50:
        reasons.append(
            f"MA20 {_format_price(ma20)} < MA50 {_format_price(ma50)}"
        )

    metrics = {
        "trading_value_vnd": trading_value_vnd,
        "close_pos": close_pos,
        "ext_ma20_pct": ext_ma20_pct,
    }
    return len(reasons) == 0, reasons, metrics


def scan_market(
    data_dir: str = "data",
    rvol_min: float = 2.0,
    pct_min: float = 2.0,
    pct_max: float = 6.5,
    min_trading_value: float = 50_000_000_000.0,
    close_pos_min: float = 0.65,
    max_ext_ma20_pct: float | None = 12.0,
    target_mult: float = 2.0,
    outflow_rvol_min: float = 1.5,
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

            closes = [r["close"] for r in rows]
            volumes = [r["volume"] for r in rows]

            vol_ma20 = _calc_sma(volumes, 20)
            ma20 = _calc_sma(closes, 20)
            ma50 = _calc_sma(closes, 50)
            if vol_ma20 is None or vol_ma20 <= 0 or ma20 is None or ma20 <= 0:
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

            passed, reject_reasons, metrics = _check_core_filters(
                close_val=close_val,
                high_val=high_val,
                low_val=low_val,
                vol_val=float(vol_val),
                vol_ma20=vol_ma20,
                pct=pct,
                ma20=ma20,
                ma50=ma50,
                rvol=rvol,
                rvol_min=rvol_min,
                pct_min=pct_min,
                pct_max=pct_max,
                min_trading_value=min_trading_value,
                close_pos_min=close_pos_min,
                max_ext_ma20_pct=max_ext_ma20_pct,
            )

            watchlist_rows.append({
                "symbol": symbol,
                "close": close_val,
                "pct": pct,
                "rvol": rvol,
                "volume": vol_val,
                "trading_value_ty": metrics["trading_value_vnd"] / 1e9,
                "close_pos": metrics["close_pos"],
            })

            if passed:
                levels = _calc_trade_levels(
                    close_val=close_val,
                    high_val=high_val,
                    low_val=low_val,
                    prev_low=prev_row["low"],
                    t1_mult=1.0,
                    t2_mult=1.5,
                )
                if levels["risk_status"] == "skip":
                    print(f"[BỎ QUA] {symbol}: {levels['risk_note']}")
                    continue

                risk_badge = " ⚠️" if levels["risk_status"] == "reduce" else ""
                ma50_text = _format_price(ma50) if ma50 is not None else "N/A"
                signals.append(
                    f"🟢 <b>{symbol}</b> — <code>{_format_price(close_val)}</code> (<b>{_format_pct(pct)}</b>)\n"
                    f"• Vol: <code>{vol_val:,}</code> (<b>RVol: {rvol:.2f}x</b>) | GTGD: <code>{metrics['trading_value_vnd'] / 1e9:,.1f} tỷ</code>\n"
                    f"• Đóng nến: <code>{metrics['close_pos']:.2f}</code> | MA20: <code>{_format_price(ma20)}</code> (<code>{_format_pct(metrics['ext_ma20_pct'])}</code>) | MA50: <code>{ma50_text}</code>\n"
                    f"• Cắt lỗ: <code>{levels['stop_str']}</code> ({levels['risk_note']}{risk_badge})\n"
                    f"• T1: <code>{levels['t1_str']}</code> (<code>{levels['rr_t1_str']}</code>) | T2: <code>{levels['t2_str']}</code> (<code>{levels['rr_t2_str']}</code>)"
                )
            elif rvol >= rvol_min and pct >= pct_min:
                print(
                    f"[LOẠI] {symbol} (RVol {rvol:.2f}x, {_format_pct(pct)}): "
                    f"{' | '.join(reject_reasons)}"
                )
        except Exception as e:
            print(f"[!] Lỗi xử lý {symbol}: {e}")

    session_date = max(latest_dates) if latest_dates else datetime.now(VN_TZ).strftime("%Y-%m-%d")

    # 3. Lọc hướng Watchlist: tách riêng Dòng tiền vào (pct > 0) vs Bị xả mạnh (pct < 0)
    top_inflow = sorted(
        [row for row in watchlist_rows if row["pct"] > 0],
        key=lambda x: x["rvol"],
        reverse=True,
    )[:3]
    top_outflow = sorted(
        [
            row
            for row in watchlist_rows
            if row["rvol"] >= outflow_rvol_min
            and (
                (row["pct"] <= -1.5 and row["close_pos"] <= 0.40)
                or (row["rvol"] >= 2.0 and row["pct"] < 0 and row["close_pos"] <= 0.25)
            )
        ],
        key=lambda x: x["rvol"],
        reverse=True,
    )[:3]

    line1 = f"RVol≥{rvol_min:g}x • +{pct_min:g}→{pct_max:g}% • GTGD≥{min_trading_value / 1e9:g} tỷ"
    line2_parts = [f"Đóng nến≥{close_pos_min:g}", "Giá&gt;MA20≥MA50"]
    if max_ext_ma20_pct is not None:
        line2_parts.append(f"Cách MA20≤{max_ext_ma20_pct:g}%")
    footer = (
        f"<i>Bộ lọc: {line1}\n"
        f"{' • '.join(line2_parts)}\n"
        f"Đóng nến 0→1 (gần 1 = đóng sát đỉnh ngày).</i>"
    )
    if signals:
        body = "\n\n".join(signals)
        msg = (
            f"🚀 <b>VN30 BREAKOUT SIGNAL</b> | <i>{session_date}</i>\n"
            f"Kết quả: <b>{len(signals)}</b> mã đạt chuẩn\n\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"{body}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"{footer}\n"
            f"<i>Mục tiêu tính theo {target_mult:.1f}x biên độ nến. Chỉ mang tính tham khảo.</i>"
        )
    else:
        watchlist_blocks = []
        if top_inflow:
            inflow_lines = "\n\n".join(
                f"{idx}. <b>{row['symbol']}</b> — <code>{_format_price(row['close'])}</code> (<code>{_format_pct(row['pct'])}</code>)\n"
                f"   • RVol: <code>{row['rvol']:.2f}x</code> | Đóng nến: {_format_close_pos(row['close_pos'], warn_low=True)}"
                for idx, row in enumerate(top_inflow, 1)
            )
            watchlist_blocks.append(f"📌 <b>Top 3 Dòng tiền vào (tăng giá):</b>\n{inflow_lines}")

        if top_outflow:
            outflow_lines = "\n\n".join(
                f"{idx}. <b>{row['symbol']}</b> — <code>{_format_price(row['close'])}</code> (<code>{_format_pct(row['pct'])}</code>)\n"
                f"   • RVol: <code>{row['rvol']:.2f}x</code> | Đóng nến: {_format_close_pos(row['close_pos'])}"
                for idx, row in enumerate(top_outflow, 1)
            )
            watchlist_blocks.append(f"⚠️ <b>Cảnh báo bị xả mạnh (RVol ≥ {outflow_rvol_min:.1f}x):</b>\n{outflow_lines}")

        watchlist_text = ("\n\n" + "\n\n".join(watchlist_blocks)) if watchlist_blocks else ""
        msg = (
            f"💤 <b>VN30 — KHÔNG CÓ TÍN HIỆU BREAKOUT</b> | <i>{session_date}</i>"
            f"{watchlist_text}\n\n"
            f"{footer}"
        )

    print(msg)
    send_telegram_message(msg)


if __name__ == "__main__":
    scan_market()
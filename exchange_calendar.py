# Official SSE market closures, inclusive. Weekends follow the exchange trading rules.
# https://www.sse.com.cn/disclosure/announcement/general/c/c_20251222_10802507.shtml
CLOSURES_2026 = ((101, 103), (215, 223), (404, 406), (501, 505),
                 (619, 621), (925, 927), (1001, 1007))


def exchange_closed(day):
    month_day = day.month * 100 + day.day
    return day.weekday() >= 5 or (
        day.year == 2026 and any(start <= month_day <= end for start, end in CLOSURES_2026)
    )


def closed_for_fund(db, code, day):
    row = db.execute("SELECT value FROM app_settings WHERE key=?", (f"sse_calendar:{code}",)).fetchone()
    return bool(row and row["value"] == "1" and exchange_closed(day))

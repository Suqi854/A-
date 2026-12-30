#!/usr/bin/env python3
"""A股公开行情读取（只用标准库）。数据源：腾讯财经、东方财富的公开网页接口。

  python quote.py quote 600519 000858      公开报价（价格、涨跌、量比、换手、市盈、涨跌停价、五档）
  python quote.py market                   主要指数 + 外围市场
  python quote.py kline 600519 [120]       前复权日K（默认120根）
  python quote.py screen-bars 600519 [120]  选股原始日线包，另核交易日历
  python quote.py minute 600519            当日分时（价格、均价、每分钟量）
  python quote.py flow 600519 [20]         主力资金日度净额（超大单+大单）

加 --json 输出 JSON。只读行情，不涉及账户和交易。
"""
import gzip
import io
import json
import re
import math
from datetime import datetime, timedelta, timezone
import sys
import urllib.request

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/126.0 Safari/537.36"
MAX_BYTES = 2 * 1024 * 1024
CN = timezone(timedelta(hours=8))
INDICES = ["sh000001", "sz399001", "sz399006", "sh000300", "sh000016", "sh000688", "hkHSI", "usIXIC", "usDJI", "usINX"]


def get(url, referer="https://finance.qq.com"):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": referer, "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(req, timeout=10) as r:
        raw = r.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("数据源响应超出大小限制")
        if r.headers.get("Content-Encoding") == "gzip":
            with gzip.GzipFile(fileobj=io.BytesIO(raw)) as packed:
                raw = packed.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise ValueError("数据源解压响应超出大小限制")
        return raw


def code_of(c):
    c = c.strip().lower()
    if re.fullmatch(r"\d{6}", c):
        return ("bj" if c.startswith("920") or c[0] in "48" else "sh" if c[0] in "65" else "sz") + c
    if re.fullmatch(r"(?:sh|sz|bj)\d{6}", c):
        return c
    if c in {i.lower() for i in INDICES if i.startswith(("hk", "us"))}:
        return c[:2] + c[2:].upper()
    raise ValueError("不支持的代码；请输入六位数字、带市场前缀的代码或 market 支持的外围指数")


def f(x):
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def scaled(x, factor):
    value = f(x)
    return value * factor if value is not None else None


def field(row, idx):
    return f(row[idx]) if idx < len(row) else None


def evidence(raw, mainland, fetched):
    # Strictly identify only the timestamp format for mainland quotes.
    stamp = None
    if mainland and re.fullmatch(r"\d{14}", raw or ""):
        try:
            stamp = datetime.strptime(raw, "%Y%m%d%H%M%S").replace(tzinfo=CN)
        except ValueError:
            pass
    elapsed = (fetched - stamp).total_seconds() if stamp else None
    age = int(elapsed) if elapsed is not None and elapsed >= 0 else None
    return {"source": "tencent", "source_timestamp": stamp.isoformat() if stamp else None,
            "fetched_at": fetched.isoformat(timespec="seconds"),
            "source_age_seconds": age,
            "freshness": ("unknown" if age is None else "stale" if age > 120 else "recent_unverified")}


def quotes(codes):
    if not 1 <= len(codes) <= 50:
        raise ValueError("每次查询需提供 1–50 个代码")
    text = get("https://qt.gtimg.cn/q=" + ",".join(codes)).decode("gbk", "replace")
    fetched = datetime.now(CN)
    wanted = {c.lower() for c in codes}
    out = {}
    for m in re.finditer(r'v_(\w+)="([^"]*)"', text):
        k, a = m.group(1), m.group(2).split("~")
        if k.lower() not in wanted or len(a) < 35:
            continue
        q = {"code": k, "name": a[1], "price": f(a[3]), "prev": f(a[4]), "open": f(a[5]), "chg": f(a[31]),
             "pct": f(a[32]), "high": f(a[33]), "low": f(a[34]), "time": a[30]}
        if not q["name"].strip() or q["price"] is None or q["price"] <= 0:
            continue
        mainland = k.lower().startswith(("sh", "sz", "bj"))
        q.update(evidence(a[30], mainland, fetched))
        if mainland:
            q.update({"vol_shares": scaled(a[6], 100), "amount_yuan": scaled(a[37], 1e4) if len(a) > 37 else None,
                      "turnover_pct": field(a, 38), "pe": field(a, 39), "amplitude_pct": field(a, 43),
                      "float_mcap_yi": field(a, 44), "mcap_yi": field(a, 45), "pb": field(a, 46),
                      "limit_up": field(a, 47), "limit_down": field(a, 48), "volume_ratio": field(a, 49),
                      "avg_price": field(a, 51),
                      "bid": [[field(a, 9 + 2 * i), field(a, 10 + 2 * i)] for i in range(5)],
                      "ask": [[field(a, 19 + 2 * i), field(a, 20 + 2 * i)] for i in range(5)]})
        out[k] = q
    return out


def kline(code, n=120):
    d = json.loads(get(f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={code},day,,,{n},qfq"))
    node = d["data"][code]
    rows = node.get("qfqday")
    adjustment = "qfq" if rows else "none"
    rows = rows or node.get("day") or []
    return [{"date": r[0], "open": f(r[1]), "close": f(r[2]), "high": f(r[3]), "low": f(r[4]),
             "vol_shares": scaled(r[5], 100), "source": "tencent", "adjustment": adjustment}
            for r in rows if isinstance(r, list) and len(r) >= 6]


def screen_bars(code, n=120):
    """A new, explicit raw endpoint. Completion determined against the user's dated calendar downstream."""
    if not re.fullmatch(r"(?:sh(?:60[0135]|688)|sz(?:00[0123]|30[01]))[0-9]{3}", code):
        raise ValueError("仅接受明确沪深股票代码")
    if not 65 <= n <= 600:
        raise ValueError("日线窗口应在65至600之间")
    start = datetime.now(CN)
    raw = json.loads(get(f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={code},day,,,{n},"))
    rows = raw["data"][code]["day"]
    received = datetime.now(CN)
    bars = []
    for r in rows:
        day = datetime.strptime(r[0], "%Y-%m-%d").date()
        if day > start.date() or (day == start.date() and start.strftime("%H%M%S") <= "153003"):
            continue
        bars.append(dict(date=r[0],open=f(r[1]),close=f(r[2]),high=f(r[3]),low=f(r[4]),
                         volume_shares=scaled(r[5],100),action=len(r)>6,complete=True))
    if not bars:
        raise ValueError("没有原始日线")
    return dict(symbol=code,interval="1d",source="tencent",adjustment="none",bars=bars,
                started_at=start.isoformat(),fetched_at=received.isoformat(),calendar_basis="downstream",
                source_finality="unknown",cache={"used":False})


def minute(code):
    d = json.loads(get("https://web.ifzq.gtimg.cn/appstock/app/minute/query?code=" + code))
    rows, last = [], None
    for line in d["data"][code]["data"]["data"]:
        fields = line.split()
        if len(fields) < 3 or not re.fullmatch(r"(?:[01]\d|2[0-3])[0-5]\d", fields[0]):
            continue
        t, price, volume = fields[:3]
        volume = scaled(volume, 100)
        if volume is not None and volume < 0:
            volume = None
        amount = f(fields[3]) if len(fields) > 3 else None
        # No synthetic average, and no zero on resets or missing previous observations.
        delta = volume - last if volume is not None and last is not None and volume >= last else None
        rows.append({"t": t[:2] + ":" + t[2:], "price": f(price), "vol": delta,
                     "avg": amount / volume if amount is not None and amount > 0 and volume else None})
        last = volume if volume is not None and volume >= 0 else None
    return rows


def flow(code, n=20):
    secid = ("1." if code.startswith("sh") else "0.") + code[2:]
    d = json.loads(get("https://push2his.eastmoney.com/api/qt/stock/fflow/daykline/get?lmt=%d&klt=101&secid=%s"
                       "&fields1=f1,f2,f3&fields2=f51,f52,f53,f54,f55,f56,f57" % (n, secid), "https://data.eastmoney.com/"))
    out = []
    for s in (d.get("data") or {}).get("klines") or []:
        p = s.split(",")
        if len(p) < 7:
            continue
        out.append({"date": p[0], "main_net": f(p[1]), "small": f(p[2]), "mid": f(p[3]), "large": f(p[4]),
                    "xlarge": f(p[5]), "main_pct": f(p[6])})
    return out


def show(obj, as_json):
    if as_json:
        print(json.dumps(obj, ensure_ascii=False, indent=1))
        return
    if isinstance(obj, dict):
        for q in obj.values():
            pct = f"{q['pct']:+.2f}%" if q.get("pct") is not None else "涨跌幅未知"
            print(f"{q['name']}({q['code']}) {q['price']} {pct} 源时间{q['time']} / {q['freshness']}"
                  + (f" 量比{q.get('volume_ratio')} 换手{q.get('turnover_pct')}% 市盈{q.get('pe')} "
                     f"涨停{q.get('limit_up')} 跌停{q.get('limit_down')}" if "volume_ratio" in q else ""))
    else:
        for r in obj:
            print(" ".join(f"{k}={v:.2f}" if isinstance(v, float) else f"{k}={v}" for k, v in r.items()))


def main(argv):
    as_json = "--json" in argv
    argv = [a for a in argv if a != "--json"]
    if not argv:
        print(__doc__)
        return 1
    cmd, args = argv[0], argv[1:]
    try:
        if cmd == "screen-bars":
            if len(args) not in (1,2):
                raise ValueError("screen-bars 代码 [条数]")
            print(json.dumps(screen_bars(code_of(args[0]),int(args[1]) if len(args)>1 else 120),ensure_ascii=False))
            return 0
        if cmd in ("quote", "market"):
            if cmd == "market" and args:
                raise ValueError("market 不接受额外参数")
            codes = list(dict.fromkeys(code_of(c) for c in args)) if cmd == "quote" else INDICES
            result = quotes(codes)
            received = {c.lower() for c in result}
            missing = [c for c in codes if c.lower() not in received]
            show(result, as_json)
            if missing:
                print("未返回：" + ", ".join(missing), file=sys.stderr)
                return 2
        elif cmd in ("kline", "minute", "flow"):
            if not 1 <= len(args) <= (1 if cmd == "minute" else 2):
                raise ValueError("请提供代码，并按命令要求填写条数")
            code = code_of(args[0])
            if not re.fullmatch(r"(?:sh|sz|bj)\d{6}", code):
                raise ValueError("此命令仅支持境内代码")
            if cmd == "flow" and code.startswith("bj"):
                raise ValueError("资金流未验证北交所代码，拒绝映射到深市")
            n = int(args[1]) if len(args) > 1 else (120 if cmd == "kline" else 20)
            if not 1 <= n <= (600 if cmd == "kline" else 120):
                raise ValueError("条数超出支持范围")
            result = kline(code, n) if cmd == "kline" else minute(code) if cmd == "minute" else flow(code, n)
            show(result, as_json)
            if not result:
                print("数据源未返回有效记录", file=sys.stderr)
                return 2
        else:
            raise ValueError("未知命令")
    except (ValueError, OSError, EOFError, KeyError, IndexError, TypeError) as exc:
        print(f"未取得有效数据：{type(exc).__name__}" +
              (f"（{exc}）" if type(exc) is ValueError and not isinstance(exc, json.JSONDecodeError) else ""),
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

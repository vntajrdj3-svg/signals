#!/usr/bin/env python3
"""1번 피보나치 회귀(TQQQ RSI 5층) + 2번(SPX 200일선 +4%/-3%, 보디가드) + 3번(BTC 돈치안) + 4번(코스피 할로윈) 신호 페이지 생성기.  v3.6 (2026-12-11)

표준 라이브러리만으로 계산합니다(잠금화면 PNG만 Playwright 사용, 없으면 건너뜀).
야후 파이낸스 일봉으로 docs/index.html, docs/status.json, docs/lock.html, docs/lock.png 를 씁니다.
오프라인 검증: python signal_page.py --csv-spx spx.csv --csv-tqqq tqqq.csv --csv-ndx ndx.csv
  (TradingView 내보내기 CSV: time, close 열)

이 페이지는 '규칙대로 매매했을 때의 상태'입니다. 실제 계좌와 다를 수 있으니 주문 전 TradingView와 대조하세요.
"""
import argparse, csv, datetime as dt, html, json, math, os, sys, time, urllib.request

# ---------- 전략 설정 (운용수칙과 같은 값. 바꾸지 않는 것이 원칙) ----------
# 1번 피보나치 회귀
RSI_LENS = [2, 3, 5, 8, 13]
RSI_TARGETS = [28, 28, 28, 28, 32]          # TQQQ 기준
LAYER_PCT = 20.0                            # 층당 비중(1번 자금 대비 %)
DD_TH, DD_MULT = 20.0, 0.25                 # 1번 자금 EOD DD 20% 이상이면 새 층 ×0.25
OVX_ON, OVX_OFF, OVX_MULT = 30.0, 15.0, 0.5 # 나스닥100 200일선 +30% 이상 → 새 층 ×0.5, +15% 아래에서 해제
# 2번
SMA_LEN = 200
ENTRY_PCT, EXIT_PCT = 4.0, 3.0              # SPX 200일선 +4% 위 마감 ON / -3% 아래 마감 OFF
BG_HALF, BG_ZERO, BG_BACK = 30.0, 40.0, 10.0  # 보디가드: 나스닥 이격 +30% → 50%, +40% → 0%, +10% 아래 → 100%
ON_TICKER = "133690 TIGER 미국나스닥100"
OFF_SPLIT = [("449170 TIGER KOFR금리액티브", 0.70), ("0064K0 KODEX 금액티브", 0.30)]
# 1번 매수 중지 규칙: 킬스위치(기존) + R5(2026-11-27 시범, 2027-05 확인) — claude/에너지규칙_결과_2026-11-27.md
E_LOW = 0.0006                              # 되돌림 에너지 E = (1 - VR5_3년) × 변동성_1년² 의 '낮음' 경계 (고정)
RP_RATE = 0.029 * (1 - 0.154)               # 메리츠 외화RP 세후 (킬스위치 비교용)
COMM = 0.0007
SYM_SPX, SYM_TQQQ, SYM_NDX = "^GSPC", "TQQQ", "^NDX"
# BTC 돈치안 앙상블 (업비트 KRW-BTC 일봉, 매일 09:00 KST 마감) — 2026-11-29 고정, 2027-05 점검 전 수정 금지
BTC_LOOKBACKS = [20, 60, 150, 250]
BTC_TVOL, BTC_VOLLEN, BTC_REBAL = 0.50, 90, 0.20
KST = dt.timezone(dt.timedelta(hours=9))
# 4번 코스피 할로윈 (ISA, 102110 TIGER 200) — 2026-12-01 예외 시작. 10월 마지막 거래일 종가 매수 → 4월 마지막 거래일 종가 매도
K4_SYM, K4_NAME = "102110.KS", "102110 TIGER 200"
K4_WINTER = (11, 12, 1, 2, 3, 4)
K4_EXCEPTION_ENTRY = "2026-12-02"          # 이번 겨울만 예외 진입일 (운용수칙 0장)
# KRX 휴장일 중 10월 말·4월 말 판정에 걸릴 수 있는 날만 (해마다 12월에 다음 해 것 추가)
KRX_HOLIDAYS = {"2026-10-05", "2026-10-09", "2027-05-01", "2027-05-05", "2027-05-13", "2027-10-04", "2027-10-11",
                "2028-05-01", "2028-05-05", "2028-10-03", "2028-10-09"}
TARGET_MIX = "1번 30 : 2번 50 : 3번 10 : 4번 10"


# ---------- 날짜 가드 (2026-12-03, 미국 23시간 거래 대비) ----------
# 2026-12-07(KST)부터 미국 야간 세션(21:00~04:00 ET)이 열려, 데이터 쪽에서 '정규장이 끝나지 않은 새 날짜 봉'이
# 생길 수 있습니다. 공식 종가는 그대로 16:00 ET 클로징 크로스이므로, 마지막으로 '끝난' 정규장 날짜보다
# 늦은 봉은 모두 버립니다. 종가 확정 여유: 미국 16:20 ET, 한국 15:45 KST.
GUARD_LOG = []

def _now_et():
    try:
        from zoneinfo import ZoneInfo
        return dt.datetime.now(ZoneInfo("America/New_York"))
    except Exception:   # tzdata 없을 때: 미국 서머타임(3월 둘째 일요일 ~ 11월 첫째 일요일) 직접 계산
        u = dt.datetime.now(dt.timezone.utc); y = u.year
        def nth_sun(m, n):
            d = dt.date(y, m, 1); d += dt.timedelta(days=(6 - d.weekday()) % 7); return d + dt.timedelta(weeks=n - 1)
        s = dt.datetime.combine(nth_sun(3, 2), dt.time(7), dt.timezone.utc)
        e = dt.datetime.combine(nth_sun(11, 1), dt.time(6), dt.timezone.utc)
        return u.astimezone(dt.timezone(dt.timedelta(hours=-4 if s <= u < e else -5)))


def last_done_session(market):
    """마지막으로 정규장이 끝난 날짜(휴장일이면 그날 봉이 없을 뿐이므로 평일만 따짐)."""
    if market == "US":
        now, cut = _now_et(), dt.time(16, 20)
    else:
        now, cut = dt.datetime.now(KST), dt.time(15, 45)
    d = now.date()
    if now.time() < cut: d -= dt.timedelta(days=1)
    while d.weekday() >= 5: d -= dt.timedelta(days=1)
    return d.isoformat()


def guard_dates(symbol, dates, closes, market):
    lim = last_done_session(market); n = len(dates)
    while dates and dates[-1] > lim:
        dates, closes = dates[:-1], closes[:-1]
    if len(dates) < n:
        GUARD_LOG.append(f"{symbol}: 끝나지 않은 봉 {n - len(dates)}개 버림 (기준 {lim})")
    if dates and (dt.date.fromisoformat(lim) - dt.date.fromisoformat(dates[-1])).days > 5:
        GUARD_LOG.append(f"{symbol}: 마지막 봉 {dates[-1]}이 기준일 {lim}보다 5일 넘게 오래됨 — 데이터 확인")
    return dates, closes


def fetch_yahoo(symbol, rng):
    """(날짜 목록, 종가 목록). 장중이면 끝나지 않은 오늘 봉은 버립니다. 이어서 날짜 가드를 적용합니다."""
    d, c = _fetch_yahoo_raw(symbol, rng)
    return guard_dates(symbol, d, c, "KR" if symbol.endswith((".KS", ".KQ")) else "US")


def _fetch_yahoo_raw(symbol, rng):
    last_err = None
    for host in ("query1", "query2"):
        for attempt in range(3):
            try:
                url = (f"https://{host}.finance.yahoo.com/v8/finance/chart/"
                       f"{urllib.request.quote(symbol)}?range={rng}&interval=1d")
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=30) as r:
                    res = json.load(r)["chart"]["result"][0]
                ts = res["timestamp"]; cl = res["indicators"]["quote"][0]["close"]
                gmt = res["meta"].get("gmtoffset", -18000)
                rows = [(t, c) for t, c in zip(ts, cl) if c is not None]
                reg = res["meta"].get("currentTradingPeriod", {}).get("regular", {})
                if reg and rows and time.time() < reg.get("end", 0) and rows[-1][0] >= reg.get("start", 0):
                    rows = rows[:-1]
                dates = [dt.datetime.fromtimestamp(t + gmt, dt.timezone.utc).date().isoformat() for t, _ in rows]
                return dates, [float(c) for _, c in rows]
            except Exception as e:
                last_err = e; time.sleep(2 + 2 * attempt)
    raise RuntimeError(f"{symbol} 가격을 받지 못했습니다: {last_err}")


def read_csv(path):
    dates, closes = [], []
    with open(path, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            if not row.get("close"): continue
            dates.append(dt.datetime.fromtimestamp(int(float(row["time"])), dt.timezone.utc).date().isoformat())
            closes.append(float(row["close"]))
    return dates, closes


def sma_series(closes, n=SMA_LEN):
    out = []; s = 0.0
    for i, c in enumerate(closes):
        s += c
        if i >= n: s -= closes[i - n]
        out.append(s / n if i >= n - 1 else None)
    return out


def ndx_state(dates, closes):
    """나스닥100 200일선 이격 → 1번 과열 배수(래칫), 2번 보디가드 비중(래칫)."""
    sm = sma_series(closes); ovx = False; bg = 1.0; hist = []
    for c, s in zip(closes, sm):
        if s is None: hist.append((None, ovx, bg)); continue
        g = (c / s - 1) * 100
        if g >= OVX_ON: ovx = True
        elif ovx and g < OVX_OFF: ovx = False
        if g >= BG_ZERO: bg = 0.0
        elif g >= BG_HALF: bg = min(bg, 0.5)
        elif g < BG_BACK: bg = 1.0
        hist.append((g, ovx, bg))
    g, ovx, bg = hist[-1]
    return dict(date=dates[-1], close=closes[-1], sma=sm[-1], gap=g, ovx=ovx, ovx_mult=OVX_MULT if ovx else 1.0,
                bg=bg, bg_prev=hist[-2][2] if len(hist) > 1 else bg, hist={d: h[2] for d, h in zip(dates, hist)},
                ovx_hist=[h[1] for h in hist])


def trend_state(dates, closes, ndx):
    """2번: SPX 200일선 +4%/-3% 상태 기계 + 보디가드로 133690 목표 비중."""
    sm = sma_series(closes); on = False; last_switch = None; hist = []
    for i, (c, s) in enumerate(zip(closes, sm)):
        if s is not None:
            prev = on
            if not on and c > s * (1 + ENTRY_PCT / 100): on = True
            elif on and c < s * (1 - EXIT_PCT / 100): on = False
            if on != prev: last_switch = dates[i]
        hist.append(on)
    bgh = ndx["hist"]
    def weight(i):
        b = bgh.get(dates[i]); b = 1.0 if b is None else b
        return (1.0 if hist[i] else 0.0) * b
    w, wp = weight(-1), weight(-2)
    c, s = closes[-1], sm[-1]
    k = max(len(closes) - 252, SMA_LEN - 1)
    held = (dt.date.fromisoformat(dates[-1]) - dt.date.fromisoformat(last_switch)).days if last_switch else None
    return dict(on=on, w133=w, w133_prev=wp, changed=abs(w - wp) > 1e-9, last_switch=last_switch, held_days=held,
                date=dates[-1], close=c, sma=s, pct=(c / s - 1) * 100,
                entry_line=s * (1 + ENTRY_PCT / 100), exit_line=s * (1 - EXIT_PCT / 100),
                chart=dict(dates=dates[k:], close=closes[k:], sma=sm[k:], on=hist[k:]))


def alloc_text(w):
    """2번 자금 안에서의 목표 배분 문구."""
    parts = []
    if w > 0: parts.append((ON_TICKER, w))
    for nm, f in OFF_SPLIT:
        if (1 - w) * f > 0: parts.append((nm, (1 - w) * f))
    return parts


def rsi_layers(dates, closes):
    """1번: Wilder RSI 5층. 층별 RSI, 규칙상 보유 여부, 다음 장 LOC 기준 가격."""
    out = []; c = closes; n = len(c)
    for L, T in zip(RSI_LENS, RSI_TARGETS):
        ag = max(c[1] - c[0], 0.0); al = max(c[0] - c[1], 0.0)
        rsi_prev = 100 * ag / (ag + al + 1e-300); held = False; since = None; entry_ref = None
        RS = T / (100 - T)
        for i in range(2, n):
            if rsi_prev > T:   # 어제 기준 매수 LOC 가격 (오늘 체결 수량 계산용)
                pr_buy = math.floor((c[i - 1] + RS * al * (L - 1) - ag * (L - 1)) * 100 + 1e-9) / 100
            ch = c[i] - c[i - 1]
            ag = (ag * (L - 1) + max(ch, 0.0)) / L
            al = (al * (L - 1) + max(-ch, 0.0)) / L
            rsi = 100 * ag / (ag + al + 1e-300)
            if held and rsi_prev < T and rsi >= T: held = False; since = dates[i]
            elif (not held) and rsi_prev > T and rsi <= T: held = True; since = dates[i]; entry_ref = pr_buy
            rsi_prev = rsi
        if T > rsi_prev: d = RS * al * (L - 1) - ag * (L - 1)
        else:            d = al * (L - 1) - ((100 - T) / T) * ag * (L - 1)
        raw = c[-1] + d
        if rsi_prev > T: price = math.floor(raw * 100 + 1e-9) / 100   # 매수 기준가 내림
        else:            price = math.ceil(raw * 100 - 1e-9) / 100    # 매도 기준가 올림
        if held and rsi_prev < T:   act = "sell"
        elif (not held) and rsi_prev > T: act = "buy"
        else: act = "wait"
        out.append(dict(length=L, target=T, rsi=rsi_prev, held=held, since=since, action=act,
                        price=price, dist_pct=(price / c[-1] - 1) * 100, entry_ref=entry_ref if held else None))
    return dict(date=dates[-1], close=c[-1], layers=out, chart=dict(dates=dates[-63:], close=c[-63:]))


def _vr5(x):
    m = sum(x) / len(x); v1 = sum((a - m) ** 2 for a in x) / (len(x) - 1)
    x5 = [sum(x[i:i + 5]) for i in range(len(x) - 4)]; m5 = sum(x5) / len(x5)
    v5 = sum((a - m5) ** 2 for a in x5) / (len(x5) - 1)
    return v5 / (5 * v1)


def _month_start_idx(dates):
    """마지막 데이터가 속한 달의 첫 거래일 위치 (지표는 그 전날까지 데이터로 계산 = 지난달 말)."""
    i = len(dates) - 1
    while i > 0 and dates[i - 1][:7] == dates[-1][:7]: i -= 1
    return i


def regime_energy(dates, closes):
    """나스닥100: VR5 3년·1년, 변동성 1년, 되돌림 에너지. 지난달 말까지 데이터 (백테스트와 같은 시점)."""
    i = _month_start_idx(dates)
    r = [closes[k] / closes[k - 1] - 1 for k in range(1, i)]   # 지난달 말까지 일간 수익
    if len(r) < 756: return None
    x3, x1 = r[-756:], r[-252:]
    m1 = sum(x1) / len(x1); vol = math.sqrt(sum((a - m1) ** 2 for a in x1) / (len(x1) - 1) * 252)
    v3, v1 = _vr5(x3), _vr5(x1)
    return dict(asof=dates[i - 1], vr5_3y=v3, vr5_1y=v1, vol1y=vol, E=(1 - v3) * vol ** 2)


def shadow_s1(tdates, tcloses, ndx_hist):
    """1번 '그림자' (규칙대로 계속 돌린 가상 계좌, 체제 규칙 없음). 킬스위치 판정용 자금 곡선."""
    c = tcloses; n = len(c); K = len(RSI_LENS)
    rsi = [[None] * n for _ in range(K)]; prj = [[None] * n for _ in range(K)]
    for k, (L, T) in enumerate(zip(RSI_LENS, RSI_TARGETS)):
        ag = al = None
        for t in range(1, n):
            ch = c[t] - c[t - 1]; g = max(ch, 0.0); l = max(-ch, 0.0)
            if ag is None: ag, al = g, l
            else: ag = (ag * (L - 1) + g) / L; al = (al * (L - 1) + l) / L
            rv = 50.0 if ag + al == 0 else 100 * ag / (ag + al)
            if T > rv: d = T / (100 - T) * al * (L - 1) - ag * (L - 1)
            else:      d = al * (L - 1) - ((100 - T) / T) * ag * (L - 1)
            rsi[k][t] = rv; prj[k][t] = c[t] + d
    cash = 10000.0; sh = [0.0] * K; sig = [0.0] * K; peak = cash; eq = [None] * n; rd = RP_RATE / 252
    for t in range(1, n):
        cash += cash * rd if cash > 0 else 0.0
        if t > 1:
            for k in range(K):
                r1, p1, T = rsi[k][t - 1], prj[k][t - 1], RSI_TARGETS[k]
                if r1 > T and c[t] <= p1 and sig[k] > 0:
                    q = min(sig[k], max(cash, 0) / (c[t] * (1 + COMM)))
                    if q > 0: v = q * c[t]; cash -= v * (1 + COMM); sh[k] += q
                if r1 < T and c[t] >= p1 and sh[k] > 0:
                    v = sh[k] * c[t]; cash += v * (1 - COMM); sh[k] = 0.0
        e = cash + sum(sh) * c[t]; eq[t] = e; peak = max(peak, e)
        m = DD_MULT if (peak - e) / peak * 100 >= DD_TH else 1.0
        h = ndx_hist.get(tdates[t]); m *= OVX_MULT if (h and h[1]) else 1.0
        for k in range(K):
            sig[k] = e * LAYER_PCT / 100 * m / prj[k][t] if (rsi[k][t] > RSI_TARGETS[k] and prj[k][t] > 0) else 0.0
    return eq


def kill_switch(tdates, eq):
    """K3: 지난달 말 기준 1번 그림자의 3년(756일) 수익 < RP 3년 수익이면 켜짐."""
    i = _month_start_idx(tdates) - 1
    if i - 756 < 1 or eq[i - 756] is None: return None
    s = eq[i] / eq[i - 756]; rp = (1 + RP_RATE / 252) ** 756
    return dict(asof=tdates[i], s1_3y=s - 1, rp_3y=rp - 1, on=s < rp)


def regime_rules(en, ks):
    """새 층 매수 중지 조건 (둘 중 하나라도).
    킬스위치(기존 규칙, v4.4~): 1번 그림자 3년 수익 < RP 3년.
    R5(2026-11-27 시범): VR5 1년 ≥ 1.0 그리고 되돌림 에너지 E < E_LOW."""
    why = []
    if ks is not None and ks["on"]: why.append("킬스위치")
    if en is not None and en["E"] < E_LOW and en["vr5_1y"] >= 1.0: why.append("R5")
    return dict(stop=bool(why), why=why, ok=en is not None, low=bool(en and en["E"] < E_LOW))


def fetch_upbit_btc(pages=6):
    """업비트 KRW-BTC 일봉 (공개 시세, 키 불필요). 진행 중인 오늘 봉은 버립니다."""
    rows = {}; to = None
    for _ in range(pages):
        url = "https://api.upbit.com/v1/candles/days?market=KRW-BTC&count=200" + (f"&to={to}" if to else "")
        for attempt in range(3):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
                with urllib.request.urlopen(req, timeout=30) as r: data = json.load(r)
                break
            except Exception as e:
                err = e; time.sleep(2 + 2 * attempt)
        else:
            raise RuntimeError(f"업비트 시세를 받지 못했습니다: {err}")
        if not data: break
        for c in data: rows[c["candle_date_time_utc"][:10]] = float(c["trade_price"])
        to = min(c["candle_date_time_utc"] for c in data) + "Z"
        time.sleep(0.3)
    today_utc = dt.datetime.now(dt.timezone.utc).date().isoformat()
    ds = sorted(d for d in rows if d < today_utc)          # 오늘(UTC) 봉 = 진행 중 → 제외
    return ds, [rows[d] for d in ds]


def read_csv_btc(path):
    """TradingView 업비트 일봉 CSV(time 열이 UTC 00:00). 진행 중인 오늘 봉은 버립니다."""
    ds, cs = read_csv(path)
    today_utc = dt.datetime.now(dt.timezone.utc).date().isoformat()
    keep = [i for i, d in enumerate(ds) if d < today_utc]
    return [ds[i] for i in keep], [cs[i] for i in keep]


def btc_donchian(dates, closes):
    """돈치안 4칸 + 90일 변동성 상한. 규칙대로 운용한 모형 비중으로 '오늘 조정일' 여부를 판정."""
    n = len(closes)
    if n < max(BTC_LOOKBACKS) + BTC_VOLLEN + 30: return None
    pos = {L: [False] * n for L in BTC_LOOKBACKS}; stop = {L: [None] * n for L in BTC_LOOKBACKS}
    hi = {L: [None] * n for L in BTC_LOOKBACKS}; lo = {L: [None] * n for L in BTC_LOOKBACKS}
    for L in BTC_LOOKBACKS:
        p, s_ = False, None
        for i in range(n):
            if i >= L - 1:
                w = closes[i - L + 1:i + 1]; h, l = max(w), min(w); hi[L][i], lo[L][i] = h, l
                mid = (h + l) / 2
                if p:
                    s_ = max(s_, mid)
                    if closes[i] < s_: p, s_ = False, None
                elif closes[i] >= h: p, s_ = True, mid
            pos[L][i], stop[L][i] = p, s_
    rets = [None] + [closes[i] / closes[i - 1] - 1 for i in range(1, n)]
    vol = [None] * n
    for i in range(BTC_VOLLEN, n):
        r = rets[i - BTC_VOLLEN + 1:i + 1]; m = sum(r) / len(r)
        vol[i] = (sum((x - m) ** 2 for x in r) / (len(r) - 1)) ** 0.5 * 365 ** 0.5
    start = max(BTC_LOOKBACKS) + BTC_VOLLEN
    key = lambda i: sum(1 << j for j, L in enumerate(BTC_LOOKBACKS) if pos[L][i])
    tgt = lambda i: sum(pos[L][i] for L in BTC_LOOKBACKS) / len(BTC_LOOKBACKS) * min(1.0, BTC_TVOL / vol[i])
    mw, day, last_adj = None, False, None
    hist = []
    for i in range(start, n):
        if mw is not None: mw = mw * (1 + rets[i]) / (mw * (1 + rets[i]) + (1 - mw)) if mw > 0 else 0.0
        t = tgt(i)
        sig = mw is None or key(i) != key(i - 1)
        drift = mw is not None and abs(t - mw) >= BTC_REBAL
        day = (sig and mw is not None) or drift
        if mw is None or sig or drift:
            if day: last_adj = (dt.date.fromisoformat(dates[i]) + dt.timedelta(days=1)).isoformat()
            mw = t
        hist.append(t)
    i = n - 1
    close_kst = (dt.date.fromisoformat(dates[i]) + dt.timedelta(days=1)).isoformat()   # UTC 00:00 시작 봉 → 다음날 09:00 KST 마감
    slots = [dict(n=L, pos=pos[L][i], stop=stop[L][i], hi=hi[L][i]) for L in BTC_LOOKBACKS]
    prev_t = tgt(i - 1)
    return dict(date=dates[i], close_kst=close_kst, close=closes[i], tgt=round(tgt(i), 4), prev_tgt=round(prev_t, 4),
                sig_changed=key(i) != key(i - 1), day=bool(day), model_w=round(mw, 4), last_adj=last_adj,
                vol=vol[i], scale=min(1.0, BTC_TVOL / vol[i]), slots=slots, hist=[round(x, 3) for x in hist[-365:]],
                closes=closes[-365:])


def man(x):
    """원 → '1억 34만' 같은 읽기 쉬운 표기."""
    x = int(round(x / 10000))
    return (f"{x // 10000}억 {x % 10000:,}만" if x % 10000 else f"{x // 10000}억") if x >= 10000 else f"{x:,}만"


def eok(x):
    """원 → '1.02억' 또는 '8,080만' (잠금화면용 짧은 표기)."""
    return f"{x/1e8:.2f}억" if x >= 1e8 else f"{x/1e4:,.0f}만"


def btc_todo_text(b):
    if not b["day"]: return "주문 없음"
    return f'조정일 · 목표 {b["tgt"]*100:.0f}%' + (f' (전날 {b["prev_tgt"]*100:.0f}%)' if b["sig_changed"] else " (변동성 재조정)")


def _last_krx_day(y, m):
    d = (dt.date(y, m % 12 + 1, 1) if m < 12 else dt.date(y + 1, 1, 1)) - dt.timedelta(days=1)
    while d.weekday() >= 5 or d.isoformat() in KRX_HOLIDAYS: d -= dt.timedelta(days=1)
    return d


def k4_state(k4=None, today=None):
    """4번 할로윈 상태: 겨울/여름, 오늘 할 일, 다음 매매일, 102110 종가·이번 겨울 진입가."""
    today = today or dt.datetime.now(KST).date()
    buy_d = _last_krx_day(today.year, 10); sell_d = _last_krx_day(today.year, 4)
    if today >= buy_d: sell_next = _last_krx_day(today.year + 1, 4)
    else: sell_next = sell_d
    winter = (today.month in K4_WINTER and not (today.month == 4 and today > sell_d)) or today == buy_d
    if today == buy_d: todo, act = "오늘 종가 102110 매수 (10월 마지막 거래일)", "buy"
    elif today == sell_d: todo, act = "오늘 종가 102110 전량 매도 → 449170 (4월 마지막 거래일)", "sell"
    elif today.isoformat() == K4_EXCEPTION_ENTRY: todo, act = "오늘 종가 102110 매수 (예외 시작)", "buy"
    else: todo, act = "할 일 없음", None
    if winter and act is None: nxt, nxt_lbl = sell_next, "매도"
    elif act == "buy": nxt, nxt_lbl = sell_next, "매도"
    elif act == "sell": nxt, nxt_lbl = _last_krx_day(today.year, 10), "매수"
    else:
        nxt = buy_d if today < buy_d else _last_krx_day(today.year + 1, 10); nxt_lbl = "매수"
    tomorrow = today + dt.timedelta(days=1)
    while tomorrow.weekday() >= 5: tomorrow += dt.timedelta(days=1)
    remind = act is None and (nxt == tomorrow or tomorrow.isoformat() == K4_EXCEPTION_ENTRY)
    if act is None and tomorrow.isoformat() == K4_EXCEPTION_ENTRY: nxt, nxt_lbl = tomorrow, "매수(예외 시작)"
    out = dict(winter=bool(winter or act == "buy"), todo=todo, act=act, next=nxt.isoformat(), next_lbl=nxt_lbl,
               dday=(nxt - today).days, remind=remind, close=None, date=None, entry=None, entry_date=None)
    if k4:
        ds, cs = k4
        out["close"], out["date"] = cs[-1], ds[-1]
        start = _last_krx_day(sell_next.year - 1, 10).isoformat()
        ent = K4_EXCEPTION_ENTRY if start < K4_EXCEPTION_ENTRY <= sell_next.isoformat() else start
        if out["winter"] and ent in ds:
            out["entry"], out["entry_date"] = cs[ds.index(ent)], ent
    return out


def build(spx, tq, nd, btc=None, k4=None):
    n = ndx_state(*nd); t = trend_state(*spx, n); r = rsi_layers(*tq)
    en = regime_energy(*nd)
    eq = shadow_s1(tq[0], tq[1], {d: (None, o, None) for d, o in zip(nd[0], n["ovx_hist"])})
    ks = kill_switch(tq[0], eq); rg = regime_rules(en, ks)
    n = {k: v for k, v in n.items() if k not in ("hist", "ovx_hist")}
    bt = None
    if btc:
        try: bt = btc_donchian(*btc)
        except Exception as ex: print("BTC 계산 실패:", ex)
    try: k4s = k4_state(k4)
    except Exception as ex: print("4번 계산 실패:", ex); k4s = None
    return dict(version="v3.6 (2026-12-11 1번 수량 표시 · config.json)", btc=bt, k4=k4s, mix=TARGET_MIX, updated_kst=dt.datetime.now(KST).strftime("%Y-%m-%d %H:%M"),
                trend=t, rsi=r, ndx=n, alloc=alloc_text(t["w133"]), alloc_prev=alloc_text(t["w133_prev"]),
                energy=en, kill=ks, regime=rg,
                rules=dict(layer_pct=LAYER_PCT, dd_th=DD_TH, dd_mult=DD_MULT, ovx_mult=n["ovx_mult"],
                           regime_mult=0.0 if rg["stop"] else 1.0, stop_why="·".join(rg["why"]), kill_on=bool(ks and ks["on"])))


PAGE = """<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>전략 신호</title>
<style>
:root{--bg:#eef0f3;--card:#fff;--fg:#14171c;--mut:#5f6b7a;--line:#e1e5ea;--on:#0a7d4f;--off:#b3401d;--warn:#8a5a00;--chip:#eef1f5;--sma:#7a4fd6;--track:#dfe3e8;--band:#7a4fd61a}
@media(prefers-color-scheme:dark){:root{--bg:#0b0d10;--card:#16191e;--fg:#f1f4f8;--mut:#9aa4b2;--line:#272c34;--on:#3ecf8e;--off:#ff8a65;--warn:#e3b341;--chip:#222831;--sma:#b392f0;--track:#2a3038;--band:#b392f022}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.45 system-ui,-apple-system,"Noto Sans KR",sans-serif}
main{max-width:520px;margin:0 auto;padding:12px 16px 28px}
.card{background:var(--card);border:1px solid var(--line);border-radius:18px;padding:16px;margin-top:12px}
h2{font-size:12px;font-weight:600;color:var(--mut);margin:0 0 6px;letter-spacing:.04em}
.top{display:flex;justify-content:space-between;align-items:flex-end;gap:12px}
.huge{font-size:44px;font-weight:700;line-height:1.05;letter-spacing:-.02em;font-variant-numeric:tabular-nums}
.big{font-size:24px;font-weight:700;line-height:1.2}.on{color:var(--on)}.off{color:var(--off)}.warn{color:var(--warn)}
.sub{color:var(--mut);font-size:12.5px}.kv{text-align:right}.kv b{display:block;font-size:17px;font-variant-numeric:tabular-nums}
.kv span{font-size:11px;color:var(--mut);letter-spacing:.04em}
.stats{display:flex;gap:18px;justify-content:flex-end}
svg{display:block;width:100%;height:auto;margin-top:10px}svg text{font:10px system-ui,sans-serif;fill:var(--mut)}
.row{display:flex;justify-content:space-between;gap:12px;padding:6px 0;border-top:1px solid var(--line);font-size:14px}
.num{font-variant-numeric:tabular-nums;text-align:right}
.layer{padding:10px 0;border-top:1px solid var(--line)}.layer:first-of-type{border-top:0}
.lh{display:flex;justify-content:space-between;align-items:baseline;gap:8px;font-variant-numeric:tabular-nums}
.lh .nm{font-weight:600}.lh .act{font-size:14px}.lh2{display:flex;justify-content:space-between;font-size:12px;color:var(--mut);font-variant-numeric:tabular-nums;margin-top:2px}
.chip{display:inline-block;background:var(--chip);border-radius:999px;padding:0 7px;font-size:11px;font-weight:500;margin-left:4px}
.alert{border-color:var(--warn)}input{width:100%;padding:8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--fg);font:inherit}
label{font-size:12px;color:var(--mut);display:block;margin:8px 0 4px}.grid{display:grid;grid-template-columns:1fr 1fr;gap:10px}
footer{color:var(--mut);font-size:12px;margin-top:14px}
</style></head><body><main>
<div class="sub">갱신 __UPDATED__ (한국시간) · 미국 종가 기준 · __VER__<br>목표 비중 __MIX__</div>
__BODY__
<div class="card"><h2>1번 주문 수량 계산 (이 기기에만 저장)</h2>
<div class="grid"><div><label>1번 자금 지금 (달러) = 총자산 × 30%</label><input id="cap" inputmode="decimal" placeholder="예: 4500"></div>
<div><label>1번 자금 고점 (달러)</label><input id="peak" inputmode="decimal" placeholder="예: 4700"></div></div>
<div class="sub" style="margin-top:8px">킬스위치·R5로 매수가 중지된 달에는 수량이 표시되지 않습니다(이 페이지가 자동 판정).</div>
<div class="sub" id="qtynote" style="margin-top:8px">자금을 넣으면 층마다 수량이 표시됩니다.</div></div>
__BTCFORM__
<footer>가격은 야후 파이낸스 일봉(BTC는 업비트 일봉)입니다. 이 페이지는 규칙대로 매매했을 때의 상태이며 실제 계좌와 다를 수 있습니다. 주문 전에 TradingView(피보나치 회귀 v5.0, 2번 SPX 차트)와 반드시 대조하세요. 킬스위치·체제 규칙은 매달 말 기준으로 이 페이지가 계산합니다(킬스위치는 RP 2.9% 기준 근사).</footer>
</main><script>
const L=__LAYERS__, R=__RULES__;
function g(k){try{return localStorage.getItem(k)}catch(e){return null}}
function s(k,v){try{localStorage.setItem(k,v)}catch(e){}}
const cap=document.getElementById('cap'),pk=document.getElementById('peak');
cap.value=g('cap')||'';pk.value=g('peak')||'';
function upd(){s('cap',cap.value);s('peak',pk.value);
 const c=parseFloat(cap.value),p=Math.max(parseFloat(pk.value)||0,c||0);const ok=c>0;
 const dd=ok&&p>0?(1-c/p)*100:0, dm=dd>=R.dd_th?R.dd_mult:1, m=dm*R.ovx_mult*R.regime_mult, amt=ok?c*R.layer_pct/100*m:0;
 L.forEach((x,i)=>{const el=document.getElementById('q'+i);if(!el)return;
  if(x.action==='sell'){const q=(x.qty!=null)?x.qty:((ok&&x.entry_ref)?Math.floor(Math.round(c*R.layer_pct/100*dm*R.ovx_mult)/x.entry_ref):null);el.textContent=(q!=null)?('· 수량 '+q+'주 (그 층 전량)'):'· 수량 전량';return}
  if(x.action==='buy'&&R.regime_mult===0){el.textContent='· '+R.stop_why+': 매수 안 함';return}
  if(!ok||x.action!=='buy'){el.textContent='';return}
  el.textContent='· 수량 '+Math.floor(Math.round(amt)/x.price)+'주'});
 document.getElementById('qtynote').textContent=ok?('1번 EOD DD '+dd.toFixed(1)+'% → 낙폭 ×'+dm+' · 과열 ×'+R.ovx_mult+' · 체제 ×'+R.regime_mult+' → 층당 약 $'+Math.round(amt).toLocaleString()):'자금을 넣으면 층마다 수량이 표시됩니다.'}
[cap,pk].forEach(e=>e.addEventListener('input',upd));upd();
const B=__BTC__;
if(B){const kr=document.getElementById('krw'),bq=document.getElementById('btcq'),out=document.getElementById('btctodo'),nt=document.getElementById('btcnote');
 kr.value=g('krw')||'';bq.value=g('btcq')||'';
 const won=x=>Math.round(x).toLocaleString('ko-KR')+'원';
 function ub(){s('krw',kr.value);s('btcq',bq.value);
  const k=parseFloat((kr.value||'').replace(/,/g,''))||0,q=parseFloat(bq.value)||0,px=B.close,v=q*px,tot=k+v;
  if(tot<=0){out.textContent=B.day?'조정일 · 잔고를 넣으면 금액이 나옵니다':'주문 없음';nt.textContent='';return}
  const my=v/tot,tv=tot*B.tgt,df=tv-v,day=B.day||Math.abs(B.tgt-my)>=B.rebal;let t;
  if(!day)t='주문 없음 (오늘은 조정일 아님)';
  else if(Math.abs(df)<5000&&!(B.tgt<=0.001&&q>0))t='주문 없음 (차이 5,000원 미만)';
  else if(df>0){const a=Math.floor(Math.min(df,k/1.0005)/1000)*1000;t=a>=5000?'시장가 매수 '+won(a):'주문 없음 (원화 잔고 부족)'}
  else if(B.tgt<=0.001)t='전량 매도 '+q.toFixed(8)+' BTC (약 '+won(v)+')';
  else t='시장가 매도 '+(-df/px).toFixed(8)+' BTC (약 '+won(-df)+')';
  out.textContent=t;nt.textContent='총자산 '+won(tot)+' · 목표 BTC '+won(tv)+' ('+(B.tgt*100).toFixed(0)+'%) · 지금 BTC '+won(v)+' ('+(my*100).toFixed(0)+'%) · 기준가 '+won(px)}
 [kr,bq].forEach(e=>e.addEventListener('input',ub));ub()}
</script></body></html>"""


def _path(xs, ys):
    return "M" + " L".join(f"{x:.1f},{y:.1f}" for x, y in zip(xs, ys))


def trend_chart(t):
    ch = t["chart"]; cl = ch["close"]; sm = ch["sma"]; n = len(cl)
    W, H, R, TOP, BOT = 340, 150, 40, 6, 16
    en = [v * (1 + ENTRY_PCT / 100) for v in sm]; ex = [v * (1 - EXIT_PCT / 100) for v in sm]
    lo = min(min(cl), min(ex)); hi = max(max(cl), max(en)); pad = (hi - lo) * 0.04; lo -= pad; hi += pad
    X = lambda i: (W - R) * i / (n - 1)
    Y = lambda v: TOP + (H - TOP - BOT) * (1 - (v - lo) / (hi - lo))
    xs = [X(i) for i in range(n)]
    band = _path(xs, [Y(v) for v in en]) + " L" + " L".join(f"{x:.1f},{Y(v):.1f}" for x, v in reversed(list(zip(xs, ex)))) + " Z"
    segs = []; a = 0
    for i in range(1, n + 1):
        if i == n or ch["on"][i] != ch["on"][a]:
            col = "var(--on)" if ch["on"][a] else "var(--off)"
            segs.append(f'<rect x="{X(a):.1f}" y="{H-7}" width="{max(X(i-1)-X(a),1.5):.1f}" height="3" rx="1.5" fill="{col}"/>')
            a = i
    lx = W - R + 5
    lab = (f'<text x="{lx}" y="{Y(en[-1])+3:.1f}" style="fill:var(--on)">진입선</text>'
           f'<text x="{lx}" y="{Y(sm[-1])+3:.1f}" style="fill:var(--sma)">200일</text>'
           f'<text x="{lx}" y="{Y(ex[-1])+3:.1f}" style="fill:var(--off)">청산선</text>')
    return (f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="S&amp;P500 1년 종가와 200일선">'
            f'<path d="{band}" fill="var(--band)"/>'
            f'<path d="{_path(xs,[Y(v) for v in en])}" fill="none" stroke="var(--on)" stroke-width="1"/>'
            f'<path d="{_path(xs,[Y(v) for v in ex])}" fill="none" stroke="var(--off)" stroke-width="1"/>'
            f'<path d="{_path(xs,[Y(v) for v in sm])}" fill="none" stroke="var(--sma)" stroke-width="1.6"/>'
            f'<path d="{_path(xs,[Y(v) for v in cl])}" fill="none" stroke="var(--fg)" stroke-width="1.7" stroke-linejoin="round"/>'
            f'<circle cx="{xs[-1]:.1f}" cy="{Y(cl[-1]):.1f}" r="3.2" fill="var(--fg)" stroke="var(--card)" stroke-width="1.5"/>'
            + "".join(segs) + lab +
            f'<text x="0" y="{H-11}">{ch["dates"][0][:7]}</text><text x="{W-R}" y="{H-11}" text-anchor="end">{ch["dates"][-1][5:]}</text></svg>')


def trend_gauge(t):
    W, H = 340, 44; lo, hi = -EXIT_PCT - 4, ENTRY_PCT + 5
    X = lambda p: 8 + (W - 16) * (min(max(p, lo), hi) - lo) / (hi - lo)
    y = 12
    return (f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="200일선 대비 현재 위치">'
            f'<rect x="8" y="{y-3}" width="{W-16}" height="6" rx="3" fill="var(--track)"/>'
            f'<rect x="8" y="{y-3}" width="{X(-EXIT_PCT)-8:.1f}" height="6" rx="3" fill="var(--off)"/>'
            f'<rect x="{X(ENTRY_PCT):.1f}" y="{y-3}" width="{W-8-X(ENTRY_PCT):.1f}" height="6" rx="3" fill="var(--on)"/>'
            f'<rect x="{X(0)-1:.1f}" y="{y-7}" width="2" height="14" fill="var(--sma)"/>'
            f'<circle cx="{X(t["pct"]):.1f}" cy="{y}" r="6.5" fill="var(--fg)" stroke="var(--card)" stroke-width="2.5"/>'
            f'<text x="{X(-EXIT_PCT):.1f}" y="30" text-anchor="middle" style="fill:var(--off)">청산 -{EXIT_PCT:g}%</text>'
            f'<text x="{X(-EXIT_PCT):.1f}" y="41" text-anchor="middle">{t["exit_line"]:,.0f}</text>'
            f'<text x="{X(0):.1f}" y="30" text-anchor="middle" style="fill:var(--sma)">200일선</text>'
            f'<text x="{X(0):.1f}" y="41" text-anchor="middle">{t["sma"]:,.0f}</text>'
            f'<text x="{X(ENTRY_PCT):.1f}" y="30" text-anchor="middle" style="fill:var(--on)">진입 +{ENTRY_PCT:g}%</text>'
            f'<text x="{X(ENTRY_PCT):.1f}" y="41" text-anchor="middle">{t["entry_line"]:,.0f}</text></svg>')


def rsi_gauge(x):
    W, H = 340, 16; X = lambda v: 4 + (W - 8) * v / 100
    return (f'<svg viewBox="0 0 {W} {H}" style="margin-top:6px" role="img" aria-label="RSI {x["rsi"]:.0f}, 목표 {x["target"]}">'
            f'<rect x="4" y="5" width="{W-8}" height="6" rx="3" fill="var(--track)"/>'
            f'<rect x="4" y="5" width="{X(x["target"])-4:.1f}" height="6" rx="3" fill="var(--on)" opacity=".55"/>'
            f'<rect x="{X(x["target"])-1:.1f}" y="1" width="2" height="14" fill="var(--on)"/>'
            f'<circle cx="{X(x["rsi"]):.1f}" cy="8" r="5.5" fill="var(--fg)" stroke="var(--card)" stroke-width="2"/></svg>')


def tqqq_chart(r):
    ch = r["chart"]; cl = ch["close"]; n = len(cl)
    buys = [x["price"] for x in r["layers"] if x["action"] == "buy"]
    W, H, R, TOP, BOT = 340, 96, 58, 6, 14
    lo = min(cl + buys); hi = max(cl + buys); pad = (hi - lo) * 0.08 or 1; lo -= pad; hi += pad
    X = lambda i: (W - R) * i / (n - 1)
    Y = lambda v: TOP + (H - TOP - BOT) * (1 - (v - lo) / (hi - lo))
    xs = [X(i) for i in range(n)]; zone = ""
    if buys:
        y1, y2 = Y(max(buys)), Y(min(buys))
        zone = (f'<rect x="0" y="{y1:.1f}" width="{W-R}" height="{max(y2-y1,2):.1f}" fill="var(--on)" opacity=".22"/>'
                f'<text x="{W-R+5}" y="{(y1+y2)/2-2:.1f}" style="fill:var(--on)">매수 기준가</text>'
                f'<text x="{W-R+5}" y="{(y1+y2)/2+9:.1f}">{min(buys):,.1f}~{max(buys):,.1f}</text>')
    return (f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="TQQQ 3개월 종가">{zone}'
            f'<path d="{_path(xs,[Y(v) for v in cl])}" fill="none" stroke="var(--fg)" stroke-width="1.7" stroke-linejoin="round"/>'
            f'<circle cx="{xs[-1]:.1f}" cy="{Y(cl[-1]):.1f}" r="3.2" fill="var(--fg)" stroke="var(--card)" stroke-width="1.5"/>'
            f'<text x="{W-R+5}" y="{max(Y(cl[-1])-6,9):.1f}" style="fill:var(--fg)">{cl[-1]:,.2f}</text>'
            f'<text x="0" y="{H-2}">{ch["dates"][0][5:]}</text><text x="{W-R}" y="{H-2}" text-anchor="end">{ch["dates"][-1][5:]}</text></svg>')


def fmt_alloc(parts, sep=" · "):
    return sep.join(f"{html.escape(nm.split()[0])} {f*100:.0f}%" for nm, f in parts)


def change_text(st):
    """2번 목표 배분이 바뀌었을 때 할 일."""
    t = st["trend"]; w, wp = t["w133"], t["w133_prev"]
    if wp == 0 and w > 0: return f"449170·금 매도 → 133690 {w*100:.0f}% 매수 (2번 자금 기준)"
    if w > wp: return f"133690을 2번 자금의 {w*100:.0f}%까지 늘리기 (OFF 자산에서)"
    if w == 0: return "133690 전량 매도 → 449170 70 : 금 30"
    return f"133690을 2번 자금의 {w*100:.0f}%로 줄이고, 판 돈은 449170 70 : 금 30"


def regime_text(st):
    """체제 규칙 한 줄 (페이지·잠금화면 공용)."""
    en, ks, rg = st.get("energy"), st.get("kill"), st.get("regime", {})
    if not en: return "체제 계산 불가 (데이터 부족)", ""
    k = "-" if ks is None else ("켜짐" if ks["on"] else "정상")
    base = f'되돌림 에너지 {en["E"]*1000:.2f} (낮음 < {E_LOW*1000:.1f}) · VR5 1년 {en["vr5_1y"]:.2f} · 킬스위치 {k}'
    if rg.get("stop"): return base, f'새 층 매수 중지 ({"·".join(rg["why"])})'
    return base, ""


def btc_card(b):
    e = html.escape
    if not b:
        return '<div class="card"><h2>BTC · 돈치안 앙상블</h2><div class="sub">업비트 시세를 받지 못해 이번 갱신에서는 BTC를 계산하지 못했습니다.</div></div>'
    rows = []
    for x in b["slots"]:
        if x["pos"]: st_ = f'<span class="chip on">보유</span>'; act = f'이 아래 마감 시 정리 <b>{x["stop"]:,.0f}</b>'; dist = (x["stop"] / b["close"] - 1) * 100
        else:        st_ = '<span class="chip">대기</span>';    act = f'이 위 마감 시 진입 <b>{x["hi"]:,.0f}</b>'; dist = (x["hi"] / b["close"] - 1) * 100
        rows.append(f'<div class="layer"><div class="lh"><span class="nm">{x["n"]}일{st_}</span><span class="act">{act}</span></div>'
                    f'<div class="lh2"><span>칸 비중 {25*b["scale"]:.0f}%</span><span>종가 대비 {dist:+.1f}%</span></div></div>')
    head = (f'<div class="card{" alert" if b["day"] else ""}"><h2>BTC · 돈치안 앙상블 20/60/150/250 · 업비트 일봉</h2>'
            f'<div class="top"><div><div class="huge{" warn" if b["day"] else ""}">{b["tgt"]*100:.0f}%</div><div class="sub">목표 BTC 비중 ({e(b["close_kst"][5:])} 09:00 마감 판정)</div></div>'
            f'<div class="kv"><span>종가</span><b>{b["close"]:,.0f}</b></div></div>'
            f'<div class="big{" warn" if b["day"] else ""}" style="margin-top:8px;font-size:18px">{e(btc_todo_text(b))}</div>'
            f'<div class="sub" style="margin-top:4px">90일 변동성 {b["vol"]*100:.0f}% → 배율 ×{b["scale"]:.2f} · 마지막 조정 {e(b["last_adj"] or "-")}</div>'
            f'<div style="margin-top:6px">' + "".join(rows) + '</div></div>')
    return head


BTC_FORM = """<div class="card"><h2>BTC 주문 금액 계산 (업비트 잔고 · 이 기기에만 저장)</h2>
<div class="grid"><div><label>원화 잔고 (원)</label><input id="krw" inputmode="numeric" placeholder="예: 4000000"></div>
<div><label>보유 BTC 수량</label><input id="btcq" inputmode="decimal" placeholder="예: 0.012"></div></div>
<div class="big warn" id="btctodo" style="margin-top:10px;font-size:18px"></div>
<div class="sub" id="btcnote" style="margin-top:4px"></div>
<div class="sub" style="margin-top:6px">업비트 일반 주문(시장가)으로 하세요. 예약 주문은 수수료 0.139%입니다. 주문 후 잔고를 다시 넣으세요.</div></div>"""


def k4_card(k):
    e = html.escape
    if not k: return ""
    hot = k["act"] is not None or k["remind"]
    state = '<span class="on">겨울 · 보유</span>' if k["winter"] else '<span class="sub" style="font-size:inherit">여름 · 449170 대기</span>'
    rows = [f'<div class="row"><span>다음 {e(k["next_lbl"])}일</span><span class="num">{e(k["next"])} (D-{k["dday"]})</span></div>']
    if k["close"] is not None:
        rows.append(f'<div class="row"><span>102110 종가 ({e(k["date"])})</span><span class="num">{k["close"]:,.0f}</span></div>')
    if k["entry"]:
        rows.append(f'<div class="row"><span>이번 겨울 진입 ({e(k["entry_date"])})</span><span class="num">{k["entry"]:,.0f} → {(k["close"]/k["entry"]-1)*100:+.1f}%</span></div>')
    rem = '<div class="sub warn" style="margin-top:4px">내일이 정규 매매일입니다 (장 마감 직전·종가 단일가).</div>' if k["remind"] else ""
    return (f'<div class="card{" alert" if hot else ""}"><h2>4번 · 코스피 할로윈 (11~4월 보유, ISA 102110)</h2>'
            f'<div class="big{" warn" if k["act"] else ""}" style="font-size:20px">{state}</div>'
            f'<div style="margin-top:4px">{e(k["todo"])}</div>{rem}<div style="margin-top:6px">' + "".join(rows) + '</div>'
            '<div class="sub" style="margin-top:6px">보호 규칙 없음 · 그 사이 가격을 보고 판단 바꾸기 금지 · 월말 휴장일은 직접 확인</div></div>')


def render(st):
    t, r, nd = st["trend"], st["rsi"], st["ndx"]; e = html.escape
    cls = "on" if t["on"] else "off"
    if t["on"]: gap = (t["exit_line"] / t["close"] - 1) * 100; gl = "청산선까지"
    else:       gap = (t["entry_line"] / t["close"] - 1) * 100; gl = "진입선까지"
    hd = f'{t["held_days"]}일' if t["held_days"] is not None else "-"
    bgtxt = {1.0: "보디가드 없음", 0.5: "보디가드 50%", 0.0: "보디가드 0%"}[t["w133"] if t["on"] else 1.0] if t["on"] else "신호 OFF"
    b = []
    if t["changed"]:
        b.append(f'<div class="card alert"><div class="big warn">2번 배분 변경</div>'
                 f'<div>다음 한국장 09:05 이후: {e(change_text(st))}</div></div>')
    b.append(f'<div class="card"><h2>2번 · S&amp;P500 200일선 +{ENTRY_PCT:g} / -{EXIT_PCT:g} · 보디가드</h2>'
             f'<div class="top"><div><div class="huge {cls}">{t["pct"]:+.1f}%</div><div class="sub">200일선 대비</div></div>'
             f'<div class="stats"><div class="kv"><span>{"보유" if t["on"] else "대기"} 기간</span><b>{hd}</b></div>'
             f'<div class="kv"><span>{gl}</span><b>{gap:+.1f}%</b></div></div></div>'
             f'<div class="big {cls}" style="margin-top:8px;font-size:18px">{"ON" if t["on"] else "OFF"} · {e(bgtxt)}</div>'
             f'<div style="margin-top:4px">목표 배분: <b>{fmt_alloc(st["alloc"])}</b></div>'
             + trend_chart(t) + trend_gauge(t) +
             f'<div style="margin-top:8px"><div class="row"><span>S&amp;P500 종가 ({e(t["date"])})</span><span class="num">{t["close"]:,.1f}</span></div>'
             f'<div class="row"><span>나스닥100 200일선 이격</span><span class="num">{nd["gap"]:+.1f}% (보디가드 +{BG_HALF:g}/+{BG_ZERO:g}, 복귀 +{BG_BACK:g})</span></div>'
             f'<div class="row"><span>마지막 전환</span><span class="num">{e(t["last_switch"] or "-")}</span></div></div></div>')
    nheld = sum(1 for x in r["layers"] if x["held"])
    rows = []
    for i, x in enumerate(r["layers"]):
        stop = st.get("regime", {}).get("stop")
        if x["action"] == "buy" and stop: act = f'<span class="warn">매수 중지</span> (기준 {x["price"]:,.2f})'
        elif x["action"] == "buy": act = f'매수 ≤ <b>{x["price"]:,.2f}</b>'
        elif x["action"] == "sell": act = f'매도 ≥ <b>{x["price"]:,.2f}</b>'
        else: act = "대기"
        state = '<span class="chip on">보유</span>' if x["held"] else '<span class="chip">비어 있음</span>'
        rows.append(f'<div class="layer"><div class="lh"><span class="nm">RSI {x["length"]}일{state}</span><span class="act">{act}</span></div>'
                    f'<div class="lh2"><span>RSI {x["rsi"]:.1f} · 목표 {x["target"]}</span><span>종가 대비 {x["dist_pct"]:+.1f}% <span id="q{i}"></span></span></div>'
                    + rsi_gauge(x) + '</div>')
    ovx = (f'<span class="warn">과열 ×{OVX_MULT:g}</span> (나스닥 이격 {nd["gap"]:+.1f}%, +{OVX_OFF:g}% 아래에서 해제)' if nd["ovx"]
           else f'과열 아님 (나스닥 이격 {nd["gap"]:+.1f}%, +{OVX_ON:g}% 이상이면 ×{OVX_MULT:g})')
    b.append(f'<div class="card"><h2>1번 · 피보나치 회귀 TQQQ 5층 (다음 미국장 LOC)</h2>'
             f'<div class="top"><div><div class="huge">{nheld}<span style="font-size:22px;color:var(--mut)"> / 5 층 보유</span></div></div>'
             f'<div class="kv"><span>TQQQ 종가 {e(r["date"][5:])}</span><b>{r["close"]:,.2f}</b></div></div>'
             f'<div class="sub" style="margin-top:6px">층당 {LAYER_PCT:g}% · 낙폭 {DD_TH:g}% 이상 ×{DD_MULT:g} · {ovx}</div>'
             + (lambda bt: f'<div class="sub" style="margin-top:4px">체제(지난달 말): {e(bt[0])}'
                + (f' · <b class="warn">{e(bt[1])}</b>' if bt[1] else ' · <span class="on">정상</span>') + '</div>')(regime_text(st))
             + tqqq_chart(r) + '<div style="margin-top:6px">' + "".join(rows) + '</div></div>')
    b.append(btc_card(st.get("btc")))
    b.append(k4_card(st.get("k4")))
    g = [x for x in st.get("data_guard", []) if x != "정상"]
    if g:
        warn = any(("오래됨" in x) or ("불일치" in x) for x in g)
        b.insert(0, f'<div class="card" style="border:2px solid {"#e5484d" if warn else "#888"}"><b>날짜 가드{" — 주문 전 TradingView 대조" if warn else ""}</b><br>'
                    + "<br>".join(e(x) for x in g) + "</div>")
    layers_js = json.dumps([dict(action=x["action"], price=x["price"], entry_ref=x.get("entry_ref"), qty=(x.get("qty") if x["action"] == "sell" else None)) for x in r["layers"]])
    bt = st.get("btc")
    btc_js = json.dumps(dict(close=bt["close"], tgt=bt["tgt"], day=bt["day"], rebal=BTC_REBAL) if bt else None)
    return (PAGE.replace("__UPDATED__", e(st["updated_kst"])).replace("__VER__", e(st["version"]))
            .replace("__BODY__", "\n".join(b)).replace("__LAYERS__", layers_js)
            .replace("__RULES__", json.dumps(st["rules"]))
            .replace("__BTCFORM__", BTC_FORM if bt else "").replace("__BTC__", btc_js)
            .replace("__MIX__", e(st.get("mix", ""))))


# ---------- 잠금화면·AOD용 이미지 (검정 배경, 큰 글씨, 1년 차트) ----------
LOCK = """<!doctype html><html lang="ko"><head><meta charset="utf-8"><style>
:root{--fg:#f4f6f8;--mut:#8d96a3;--card:#141518;--line:#24272c;--on:#3fb950;--off:#ff6b57;--sma:#e94fd1;--hold:#b05ce0;--cash:#e3a33b;--warn:#ffcc4d;--track:#2b2e33}
*{box-sizing:border-box}html,body{margin:0;width:480px;height:1040px;background:#000;color:var(--fg);
font:15px/1.3 "Noto Sans CJK KR","Noto Sans KR",system-ui,sans-serif;overflow:hidden}
.wrap{position:absolute;left:18px;right:18px;top:__TOP__px}
.card{background:var(--card);border-radius:26px;padding:16px 18px 14px;margin-bottom:10px}
.hd{font-size:14px;font-weight:700;color:var(--mut);letter-spacing:.02em}
.on{color:var(--on)}.off{color:var(--off)}.mut{color:var(--mut)}.warn{color:var(--warn)}.hold{color:var(--hold)}.cash{color:var(--cash)}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:4px 10px;align-items:end;margin-top:4px}
.big{font-size:58px;font-weight:800;line-height:1;letter-spacing:-.02em;font-variant-numeric:tabular-nums}
.cap{font-size:15px;color:var(--mut);margin-top:4px}
.kv{font-size:12px;color:var(--mut);font-weight:700;letter-spacing:.03em}
.kv b{display:block;font-size:21px;white-space:nowrap;color:var(--fg);letter-spacing:0;font-variant-numeric:tabular-nums}
.kv b.hold{color:var(--hold)}.kv b.cash{color:var(--cash)}
svg{display:block;width:100%;height:auto}svg text{font:700 11px "Noto Sans CJK KR",sans-serif}
.alert{border:2px solid var(--warn);border-radius:18px;padding:9px 14px;margin-bottom:10px;font-size:15px}
.alert b{display:block;font-size:20px;color:var(--warn)}
.row{display:flex;justify-content:space-between;align-items:baseline;padding:3px 0;font-variant-numeric:tabular-nums}
.row .nm{font-size:15px;font-weight:700}.row .act{font-size:20px;font-weight:800}
.foot{font-size:12px;color:var(--mut);text-align:center}
</style></head><body><div class="wrap">__BODY__</div></body></html>"""

C_ON, C_OFF, C_SMA, C_HOLD, C_CASH, C_TRACK, C_MUT = "#3fb950", "#ff6b57", "#e94fd1", "#b05ce0", "#e3a33b", "#2b2e33", "#8d96a3"


def aod_chart(t, W=444, H=138):
    """1년 차트: 진입선(초록)·200일선(분홍)·청산선(빨강) 띠 + 종가(흰색) + 아래 보유 막대."""
    ch = t["chart"]; cl = ch["close"]; sm = ch["sma"]; n = len(cl)
    en = [v * (1 + ENTRY_PCT / 100) for v in sm]; ex = [v * (1 - EXIT_PCT / 100) for v in sm]
    lo = min(min(cl), min(ex)); hi = max(max(cl), max(en)); pad = (hi - lo) * 0.05; lo -= pad; hi += pad
    PH = H - 22
    X = lambda i: 4 + (W - 18) * i / (n - 1)
    Y = lambda v: 4 + (PH - 8) * (1 - (v - lo) / (hi - lo))
    xs = [X(i) for i in range(n)]
    band = _path(xs, [Y(v) for v in en]) + " L" + " L".join(f"{x:.1f},{Y(v):.1f}" for x, v in reversed(list(zip(xs, ex)))) + " Z"
    segs = []; a = 0
    for i in range(1, n + 1):
        if i == n or ch["on"][i] != ch["on"][a]:
            col = C_HOLD if ch["on"][a] else C_CASH
            segs.append(f'<rect x="{X(a)+1:.1f}" y="{H-8}" width="{max(X(i-1)-X(a)-2,3):.1f}" height="6" rx="3" fill="{col}"/>')
            a = i
    return (f'<svg viewBox="0 0 {W} {H}">'
            f'<rect x="0" y="0" width="{W}" height="{PH}" rx="6" fill="#1b1d21"/>'
            f'<path d="{band}" fill="#2a2c31"/>'
            f'<path d="{_path(xs,[Y(v) for v in en])}" fill="none" stroke="{C_ON}" stroke-width="1.6"/>'
            f'<path d="{_path(xs,[Y(v) for v in ex])}" fill="none" stroke="{C_OFF}" stroke-width="1.6"/>'
            f'<path d="{_path(xs,[Y(v) for v in sm])}" fill="none" stroke="{C_SMA}" stroke-width="2"/>'
            f'<path d="{_path(xs,[Y(v) for v in cl])}" fill="none" stroke="#fff" stroke-width="2.2" stroke-linejoin="round"/>'
            f'<circle cx="{xs[-1]:.1f}" cy="{Y(cl[-1]):.1f}" r="7" fill="#fff" stroke="#555" stroke-width="3"/>'
            f'<text x="8" y="{Y(en[0])-5:.1f}" fill="{C_ON}">진입</text>'
            f'<text x="8" y="{min(Y(ex[0])+14, PH-4):.1f}" fill="{C_OFF}">청산</text>'
            + "".join(segs) + '</svg>')


def aod_gauge(t, W=444, H=62):
    """청산선 ~ 200일선 ~ 진입선 사이 현재 위치."""
    lo, hi = -EXIT_PCT - 5, ENTRY_PCT + 5
    X = lambda p: 10 + (W - 20) * (min(max(p, lo), hi) - lo) / (hi - lo)
    y = 14
    return (f'<svg viewBox="0 0 {W} {H}" style="margin-top:8px">'
            f'<rect x="10" y="{y-6}" width="{W-20}" height="12" rx="6" fill="{C_TRACK}"/>'
            f'<rect x="10" y="{y-6}" width="{X(-EXIT_PCT)-10:.1f}" height="12" rx="6" fill="{C_OFF}"/>'
            f'<rect x="{X(ENTRY_PCT):.1f}" y="{y-6}" width="{W-10-X(ENTRY_PCT):.1f}" height="12" rx="6" fill="{C_ON}"/>'
            f'<rect x="{X(0)-2:.1f}" y="{y-12}" width="4" height="24" rx="2" fill="{C_SMA}"/>'
            f'<circle cx="{X(t["pct"]):.1f}" cy="{y}" r="11" fill="#fff" stroke="#141518" stroke-width="3"/>'
            f'<text x="{X(-EXIT_PCT):.1f}" y="{y+30}" text-anchor="middle" fill="{C_OFF}" style="font-size:13px">청산</text>'
            f'<text x="{X(-EXIT_PCT):.1f}" y="{y+46}" text-anchor="middle" fill="{C_MUT}" style="font-size:12px">{t["exit_line"]:,.0f}</text>'
            f'<text x="{X(0):.1f}" y="{y+30}" text-anchor="middle" fill="{C_SMA}" style="font-size:13px">200일</text>'
            f'<text x="{X(0):.1f}" y="{y+46}" text-anchor="middle" fill="{C_MUT}" style="font-size:12px">{t["sma"]:,.0f}</text>'
            f'<text x="{X(ENTRY_PCT):.1f}" y="{y+30}" text-anchor="middle" fill="{C_ON}" style="font-size:13px">진입</text>'
            f'<text x="{X(ENTRY_PCT):.1f}" y="{y+46}" text-anchor="middle" fill="{C_MUT}" style="font-size:12px">{t["entry_line"]:,.0f}</text></svg>')


def aod_bg_bar(gap, W=200, H=30):
    """나스닥100 이격 막대: 보디가드 +30%(주황) / +40%(빨강)."""
    lo, hi = -20.0, 50.0
    X = lambda p: 2 + (W - 4) * (min(max(p, lo), hi) - lo) / (hi - lo)
    x0 = X(0); xg = X(gap)
    fill = (f'<rect x="{min(x0,xg):.1f}" y="4" width="{max(abs(xg-x0),3):.1f}" height="7" rx="3.5" fill="#fff"/>')
    return (f'<svg viewBox="0 0 {W} {H}" style="margin-top:4px">'
            f'<rect x="2" y="4" width="{W-4}" height="7" rx="3.5" fill="{C_TRACK}"/>' + fill +
            f'<rect x="{X(BG_HALF)-1.5:.1f}" y="0" width="3" height="15" fill="{C_CASH}"/>'
            f'<rect x="{X(BG_ZERO)-1.5:.1f}" y="0" width="3" height="15" fill="{C_OFF}"/>'
            f'<text x="{X(BG_HALF):.1f}" y="28" text-anchor="middle" fill="{C_MUT}">30%</text>'
            f'<text x="{X(BG_ZERO):.1f}" y="28" text-anchor="middle" fill="{C_MUT}">40%</text></svg>')


def _lock_blocks(st):
    t, r, nd = st["trend"], st["rsi"], st["ndx"]; e = html.escape
    cls = "on" if t["on"] else "off"
    if t["on"]: gap = (t["exit_line"] / t["close"] - 1) * 100; gl = "청산선까지"
    else:       gap = (t["entry_line"] / t["close"] - 1) * 100; gl = "진입선까지"
    hd = f'{t["held_days"]}일' if t["held_days"] is not None else "-"
    hold_name = "133690" if t["w133"] > 0 else "KOFR·금"
    hold_cls = "hold" if t["w133"] > 0 else "cash"
    wtxt = f' {t["w133"]*100:.0f}%' if 0 < t["w133"] < 1 else ""
    b = []
    if t["changed"]:
        b.append(f'<div class="alert"><b>오늘 2번 매매</b>{e(change_text(st))}</div>')
    b.append(
        f'<div class="card"><div class="hd">2번 · SPX 200일선 +{ENTRY_PCT:g}/−{EXIT_PCT:g} · 1년</div>'
        f'<div class="grid"><div><div class="big {cls}">{t["pct"]:+.1f}%</div><div class="cap">200일선 대비 · {"ON" if t["on"] else "OFF"}</div></div>'
        f'<div><div class="grid" style="margin:0"><div class="kv">{"보유" if t["on"] else "대기"} {hd}<b class="{hold_cls}">{hold_name}{wtxt}</b></div>'
        f'<div class="kv" style="text-align:right">{gl}<b>{gap:+.1f}%</b></div></div>'
        f'<div class="kv" style="margin-top:8px;display:flex;justify-content:space-between"><span>나스닥 vs 200일</span><span style="color:var(--fg);font-size:15px">{nd["gap"]:+.1f}%</span></div>'
        + aod_bg_bar(nd["gap"]) + '</div></div>'
        + f'<div style="margin-top:10px">{aod_chart(t, H=96 if t["changed"] else 138)}</div>' + aod_gauge(t) + '</div>')
    nheld = sum(1 for x in r["layers"] if x["held"]); rows = []
    for x in r["layers"]:
        if x["action"] == "buy": act = f'<span class="on">매수 ≤ {x["price"]:,.2f}{qtxt(x)}</span>'
        elif x["action"] == "sell": act = f'<span class="off">매도 ≥ {x["price"]:,.2f}{qtxt(x)}</span>'
        else: act = '<span class="mut">대기</span>'
        rows.append(f'<div class="row"><span class="nm">{x["length"]}일{" ●" if x["held"] else ""}</span><span class="act">{act}</span></div>')
    stop = st.get("regime", {}).get("stop")
    if stop:
        rows = [x.replace('<span class="on">매수 ≤', '<span class="warn">중지 · ≤') for x in rows]
    en = st.get("energy")
    rtxt = (f'<span class="warn">새 매수 중지 ({"·".join(st["regime"]["why"])})</span>' if stop else
            (f'체제 정상 · 에너지 {en["E"]*1000:.1f}' if en else '체제 -'))
    rows.append(f'<div class="row"><span class="nm">체제</span><span class="act">{rtxt}</span></div>')
    mult = f'<span class="warn">과열 ×{OVX_MULT:g}</span>' if nd["ovx"] else "과열 아님"
    b.append(f'<div class="card"><div class="hd" style="display:flex;justify-content:space-between"><span>1번 · TQQQ {nheld}/5층</span>'
             f'<span>종가 {r["close"]:,.2f} · {mult}</span></div><div style="margin-top:4px">' + "".join(rows) + '</div></div>')
    k = st.get("k4"); k4row = ""
    if k:
        if k["act"]: kt = f'<span class="warn">{"오늘 종가 매수" if k["act"]=="buy" else "오늘 종가 매도"}</span>'
        elif k["remind"]: kt = f'<span class="warn">내일 {e(k["next_lbl"].split("(")[0])}</span>'
        else: kt = f'<span class="{"hold" if k["winter"] else "cash"}">{"보유" if k["winter"] else "대기"}</span> <span class="mut" style="font-size:14px">{e(k["next_lbl"])} {e(k["next"][5:])}</span>'
        pr = f' {(k["close"]/k["entry"]-1)*100:+.1f}%' if k.get("entry") else ""
        k4row = (f'<div class="row" style="border-top:1px solid #24272c;margin-top:6px;padding-top:7px"><span class="nm">4번 할로윈 · {"겨울" if k["winter"] else "여름"}{e(pr)}</span>'
                 f'<span class="act" style="font-size:18px">{kt}</span></div>')
    bt = st.get("btc")
    if bt:
        cells = []
        for x in bt["slots"]:
            if x["pos"]: cells.append(f'<span><b class="hold">{x["n"]}●</b> {eok(x["stop"])}↓</span>')
            else:        cells.append(f'<span class="mut"><b>{x["n"]}</b> {eok(x["hi"])}↑</span>')
        todo = btc_todo_text(bt)
        b.append(f'<div class="card" style="padding:12px 18px 10px"><div class="row"><span class="nm">BTC 돈치안 · 목표 <b style="font-size:22px">{bt["tgt"]*100:.0f}%</b></span>'
                 f'<span class="act {"warn" if bt["day"] else "mut"}" style="font-size:18px">{e(todo)}</span></div>'
                 f'<div class="row" style="font-size:13px">' + "".join(cells) + '</div>'
                 f'<div class="kv" style="margin-top:2px">{e(bt["close_kst"][5:])} 09시 마감 {eok(bt["close"])}</div>' + k4row + '</div>')
    elif k4row:
        b.append(f'<div class="card" style="padding:10px 18px 8px">{k4row}</div>')
    b.append(f'<div class="foot">미국 {e(t["date"])} 종가 · 갱신 {e(st["updated_kst"][5:])}</div>')
    return b


def render_lock(st, top=250):
    return LOCK.replace("__TOP__", str(top)).replace("__BODY__", "\n".join(_lock_blocks(st)))


# v3.5: 컴퓨터 배경화면 — 3440×1440 울트라와이드 (왼쪽 위 아이콘·오른쪽 위 문서·오른쪽 가운데 위젯 자리는 비움)
DESK_W, DESK_H = 3440, 1440
DESK_BOX = dict(left=540, top=250, right=250, bottom=70)   # 내용이 들어가는 영역(바깥 여백)

DESK_CSS = """
:root{--fg:#f4f6f8;--mut:#8d96a3;--card:#131417;--line:#25282d;--on:#3fb950;--off:#ff6b57;--sma:#e94fd1;--hold:#b05ce0;--cash:#e3a33b;--warn:#ffcc4d;--track:#2b2e33}
*{box-sizing:border-box}html,body{margin:0;width:__W__px;height:__H__px;background:#000;color:var(--fg);overflow:hidden;
font:20px/1.35 "Noto Sans CJK KR","Noto Sans KR","Malgun Gothic",system-ui,sans-serif}
.wrap{position:absolute;left:__L__px;top:__T__px;right:__R__px;bottom:__B__px;display:flex;flex-direction:column;gap:18px}
.alert{border:3px solid var(--warn);border-radius:22px;padding:14px 24px;font-size:24px}.alert b{color:var(--warn);margin-right:14px}
.cols{flex:1;display:grid;grid-template-columns:1.08fr 1fr 1fr;gap:22px;min-height:0}
.card{background:var(--card);border-radius:30px;padding:24px 28px;display:flex;flex-direction:column;gap:12px;min-height:0}
.qn{display:inline-block;min-width:92px;margin-left:12px;font-size:24px;color:var(--fg)}.tq{font-size:15px;color:var(--mut);margin-top:-4px}.hd{display:flex;justify-content:space-between;align-items:baseline;font-size:20px;font-weight:700;color:var(--mut)}
.hd .t{font-size:26px;color:var(--fg)}
.on{color:var(--on)}.off{color:var(--off)}.mut{color:var(--mut)}.warn{color:var(--warn)}.hold{color:var(--hold)}.cash{color:var(--cash)}.sma{color:var(--sma)}
.big{font-size:96px;font-weight:800;line-height:1;letter-spacing:-.02em;font-variant-numeric:tabular-nums}
.kvs{display:grid;grid-template-columns:repeat(3,1fr);gap:10px 18px}
.kv{font-size:16px;color:var(--mut);font-weight:700}.kv b{display:block;font-size:28px;color:var(--fg);font-variant-numeric:tabular-nums;white-space:nowrap}
table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}
th{font-size:15px;color:var(--mut);text-align:right;font-weight:700;padding:4px 6px;border-bottom:1px solid var(--line)}th:first-child,td:first-child{text-align:left}
td{font-size:24px;text-align:right;padding:7px 6px;border-bottom:1px solid var(--line)}td.act{font-size:27px;font-weight:800}
.sec{border-top:1px solid var(--line);padding-top:12px}
svg{display:block;width:100%;height:auto}svg text{font:700 15px "Noto Sans CJK KR","Malgun Gothic",sans-serif}
.foot{display:flex;justify-content:space-between;font-size:16px;color:var(--mut)}
.pill{display:inline-block;border-radius:999px;padding:2px 12px;font-size:17px;font-weight:700;background:#24272c}
"""


def _line_chart(vals, W, H, color="#fff", hlines=(), shade=None, label_fmt="{:,.2f}", labels=True):
    """간단한 선 차트. hlines=[(값, 색, 글자)], shade=[0~1 리스트](아래 띠, 보유 비중)."""
    n = len(vals); ys = list(vals) + [v for v, _, _ in hlines]
    lo, hi = min(ys), max(ys); pad = (hi - lo) * 0.06 or 1; lo -= pad; hi += pad
    PH = H - (16 if shade else 4); RW = 120 if (hlines and labels) else 14
    X = lambda i: 6 + (W - RW) * i / max(n - 1, 1)
    Y = lambda v: 6 + (PH - 12) * (1 - (v - lo) / (hi - lo))
    xs = [X(i) for i in range(n)]
    out = [f'<svg viewBox="0 0 {W} {H}"><rect x="0" y="0" width="{W-RW+10}" height="{PH}" rx="8" fill="#1a1c20"/>']
    for v, c, t in hlines:
        out.append(f'<line x1="6" x2="{W-RW+6}" y1="{Y(v):.1f}" y2="{Y(v):.1f}" stroke="{c}" stroke-width="1.6" stroke-dasharray="6 5" opacity=".8"/>'
                   + (f'<text x="{W-RW+14}" y="{Y(v)+5:.1f}" fill="{c}">{html.escape(t)} {label_fmt.format(v)}</text>' if labels else ''))
    out.append(f'<path d="{_path(xs,[Y(v) for v in vals])}" fill="none" stroke="{color}" stroke-width="2.4" stroke-linejoin="round"/>'
               f'<circle cx="{xs[-1]:.1f}" cy="{Y(vals[-1]):.1f}" r="7" fill="{color}" stroke="#444" stroke-width="3"/>')
    if shade:
        for i in range(n):
            if shade[i] > 0:
                out.append(f'<rect x="{xs[i]-1:.1f}" y="{H-10}" width="{max((W-RW)/n+1,2):.1f}" height="8" fill="{C_HOLD}" opacity="{0.35+0.65*shade[i]:.2f}"/>')
    out.append("</svg>")
    return "".join(out)


def render_desk(st):
    t, r, nd = st["trend"], st["rsi"], st["ndx"]; e = html.escape
    rules, kill, en, reg = st.get("rules", {}), st.get("kill"), st.get("energy"), st.get("regime", {})
    alerts = []
    if t["changed"]: alerts.append(f'<b>오늘 2번 매매</b>{e(change_text(st))}')
    k = st.get("k4"); bt = st.get("btc")
    if k and k["act"]: alerts.append(f'<b>오늘 4번</b>{"종가 매수" if k["act"]=="buy" else "종가 매도"} · 102110')
    if bt and bt["day"]: alerts.append(f'<b>오늘 3번</b>{e(btc_todo_text(bt))}')
    # ── 2번
    cls = "on" if t["on"] else "off"
    hold_name = "133690" if t["w133"] > 0 else "KOFR 70 · 금 30"
    gap_line = (t["exit_line"] / t["close"] - 1) * 100 if t["on"] else (t["entry_line"] / t["close"] - 1) * 100
    c2 = (f'<div class="card"><div class="hd"><span class="t">2번 · SPX 200일선</span><span>+{ENTRY_PCT:g}% 진입 / −{EXIT_PCT:g}% 청산 · ISA</span></div>'
          f'<div style="display:flex;align-items:flex-end;gap:28px"><div class="big {cls}">{t["pct"]:+.1f}%</div>'
          f'<div style="padding-bottom:8px"><span class="pill {cls}">{"ON · 보유" if t["on"] else "OFF · 대기"}</span>'
          f'<div class="mut" style="margin-top:6px">200일선 대비 · {"청산선" if t["on"] else "진입선"}까지 <b style="color:var(--fg)">{gap_line:+.1f}%</b></div></div></div>'
          f'<div class="kvs"><div class="kv">지금 들고 있는 것<b class="{"hold" if t["w133"]>0 else "cash"}">{hold_name}</b></div>'
          f'<div class="kv">{"보유" if t["on"] else "대기"} 기간<b>{t["held_days"] if t["held_days"] is not None else "-"}일</b></div>'
          f'<div class="kv">마지막 전환<b>{e(str(t.get("last_switch") or "-"))}</b></div>'
          f'<div class="kv">SPX 종가<b>{t["close"]:,.0f}</b></div><div class="kv">진입선<b class="on">{t["entry_line"]:,.0f}</b></div>'
          f'<div class="kv">청산선<b class="off">{t["exit_line"]:,.0f}</b></div></div>'
          f'<div>{aod_chart(t, W=880, H=430)}</div>{aod_gauge(t, W=880, H=70)}'
          f'<div class="sec kvs"><div class="kv">나스닥100 vs 200일<b>{nd["gap"]:+.1f}%</b></div>'
          f'<div class="kv">보디가드 (30% 넘으면 50%)<b>{nd.get("bg",1)*100:.0f}%</b></div>'
          f'<div class="kv">미국 종가 기준일<b>{e(t["date"])}</b></div></div></div>')
    # ── 1번
    stop = reg.get("stop"); nheld = sum(1 for x in r["layers"] if x["held"])
    rows = []
    for x in r["layers"]:
        if x["action"] == "buy": act = f'<span class="{"warn" if stop else "on"}">{"중지 " if stop else "매수 ≤ "}{x["price"]:,.2f}</span>' + (f'<span class="qn">{x["qty"]}주</span>' if x.get("qty") is not None and not stop else "")
        elif x["action"] == "sell": act = f'<span class="off">매도 ≥ {x["price"]:,.2f}</span>' + (f'<span class="qn">{"약 " if x.get("qty_src") == "추정" else ""}{x["qty"]}주</span>' if x.get("qty") is not None else "")
        else: act = '<span class="mut">대기</span>'
        dist = f'{x.get("dist_pct",0):+.1f}%' if x.get("dist_pct") is not None else "-"
        rows.append(f'<tr><td>{x["length"]}일 {"<span class=hold>●</span>" if x["held"] else "<span class=mut>○</span>"}</td>'
                    f'<td>{x["rsi"]:.0f}<span class="mut" style="font-size:17px"> / {x["target"]}</span></td>'
                    f'<td class="mut" style="font-size:19px">{e(str(x.get("since") or "")[5:])}</td><td class="mut">{dist}</td><td class="act">{act}</td></tr>')
    hl = [(x["price"], C_OFF if x["action"] == "sell" else C_ON, f'{x["length"]}일') for x in r["layers"] if x["action"] in ("buy", "sell")][:4]
    mult = rules.get("layer_pct", 20) * rules.get("ovx_mult", 1) * rules.get("regime_mult", 1)
    c1 = (f'<div class="card"><div class="hd"><span class="t">1번 · TQQQ 피보나치 회귀</span><span>{nheld}/5층 보유 · 메리츠</span></div>'
          f'<div class="kvs"><div class="kv">TQQQ 종가<b>{r["close"]:,.2f}</b></div><div class="kv">층당 금액<b>{mult:.0f}%' + (f' · ${st["qty"]["amt"]:,.0f}' if st.get("qty") else '') + '</b></div>'
          f'<div class="kv">과열 (나스닥 +30%)<b class="{"warn" if nd["ovx"] else ""}">{"과열 ×"+format(OVX_MULT,"g") if nd["ovx"] else "아님"}</b></div></div>'
          f'<table><tr><th>층</th><th>RSI / 목표</th><th>진입일</th><th>거리</th><th>오늘 LOC · 수량</th></tr>{"".join(rows)}</table>'
          f'<div>{_line_chart(r["chart"]["close"], 840, 330, hlines=hl, labels=False)}</div><div class="tq">최근 3개월 TQQQ · 점선 = 오늘 LOC 가격(초록 매수 / 빨강 매도)</div>'
          f'<div class="sec kvs">'
          f'<div class="kv">새 층 매수<b class="{"warn" if stop else "on"}">{"중지 · "+"·".join(reg.get("why",[])) if stop else "정상"}</b></div>'
          f'<div class="kv">킬스위치 (3년 그림자 vs RP)<b class="{"warn" if kill and kill["on"] else ""}">'
          + (f'{kill["s1_3y"]*100:+.0f}% vs {kill["rp_3y"]*100:+.0f}%' if kill else "-") + '</b></div>'
          f'<div class="kv">에너지 E · VR5 3년/1년<b>' + (f'{en["E"]*1000:.1f} · {en["vr5_3y"]:.2f}/{en["vr5_1y"]:.2f}' if en else "-") + '</b></div>'
          f'</div></div>')
    # ── 3번 + 4번
    c3 = ['<div class="card">']
    if bt:
        srow = []
        for x in bt["slots"]:
            if x["pos"]: srow.append(f'<tr><td>{x["n"]}일 <span class="hold">●</span></td><td class="hold">보유</td><td>손절 {eok(x["stop"])}</td></tr>')
            else: srow.append(f'<tr><td>{x["n"]}일 <span class="mut">○</span></td><td class="mut">대기</td><td>돌파 {eok(x["hi"])}↑</td></tr>')
        c3.append(f'<div class="hd"><span class="t">3번 · BTC 돈치안</span><span>업비트 · 09시 판정</span></div>'
                  f'<div style="display:flex;align-items:flex-end;justify-content:space-between"><div><div class="mut" style="font-size:17px;font-weight:700">목표 비중</div>'
                  f'<div class="big" style="font-size:80px">{bt["tgt"]*100:.0f}%</div></div>'
                  f'<div style="text-align:right"><span class="pill {"warn" if bt["day"] else "mut"}" style="font-size:22px">{e(btc_todo_text(bt))}</span>'
                  f'<div class="mut" style="margin-top:6px">{e(bt["close_kst"][5:])} 마감 <b style="color:var(--fg)">{eok(bt["close"])}</b> · 변동성 {bt.get("vol",0)*100:.0f}%</div></div></div>'
                  f'<table><tr><th>창</th><th>상태</th><th>기준가</th></tr>{"".join(srow)}</table>'
                  f'<div>{_line_chart([v/1e6 for v in bt["closes"]], 840, 290, color="#f7931a", shade=bt.get("hist"), label_fmt="{:,.0f}")}</div>'
                  f'<div class="mut" style="font-size:15px;margin-top:-6px">1년 BTC 가격(백만원) · 보라 막대 = 모형 보유 비중</div>')
    if k:
        pr = f'{(k["close"]/k["entry"]-1)*100:+.1f}%' if k.get("entry") else "-"
        if k["act"]: kt = f'<span class="warn">{"오늘 종가 매수" if k["act"]=="buy" else "오늘 종가 매도"}</span>'
        elif k["remind"]: kt = f'<span class="warn">내일 {e(k["next_lbl"].split("(")[0])}</span>'
        else: kt = f'<span class="{"hold" if k["winter"] else "cash"}">{"보유" if k["winter"] else "대기"}</span>'
        c3.append(f'<div class="sec"><div class="hd"><span class="t">4번 · 코스피 할로윈</span><span>102110 · ISA · {"겨울(11~4월) 보유" if k["winter"] else "여름 대기"}</span></div>'
                  f'<div class="kvs" style="margin-top:10px"><div class="kv">오늘<b style="font-size:26px">{kt}</b></div>'
                  f'<div class="kv">다음 · {e(k["next_lbl"])}<b>{e(k["next"][5:])} (D-{k.get("dday","-")})</b></div>'
                  f'<div class="kv">102110 · 진입 대비<b>{k["close"]:,.0f} · {pr}</b></div></div></div>')
    c3.append("</div>")
    guard = st.get("data_guard") or ["정상"]
    gtxt = "정상" if guard == ["정상"] else " / ".join(guard)
    foot = (f'<div class="foot"><span>목표 비중 {e(st.get("mix", TARGET_MIX))} · 매달 모자란 쪽부터 채우기</span>'
            f'<span class="{"" if gtxt=="정상" else "warn"}">데이터 확인: {e(gtxt)}</span>'
            f'<span>미국 {e(t["date"])} 종가 · 갱신 {e(st["updated_kst"][5:])}</span></div>')
    css = (DESK_CSS.replace("__W__", str(DESK_W)).replace("__H__", str(DESK_H))
           .replace("__L__", str(DESK_BOX["left"])).replace("__T__", str(DESK_BOX["top"]))
           .replace("__R__", str(DESK_BOX["right"])).replace("__B__", str(DESK_BOX["bottom"])))
    body = ("".join(f'<div class="alert">{a}</div>' for a in alerts) +
            f'<div class="cols">{c2}{c1}{"".join(c3)}</div>' + foot)
    return ('<!doctype html><html lang="ko"><head><meta charset="utf-8"><style>' + css +
            '</style></head><body><div class="wrap">' + body + "</div></body></html>")


def load_cap(path="config.json"):
    """1번 자금(달러). 환경변수 CAP1_USD/PEAK1_USD 또는 저장소의 config.json {"cap1_usd":..,"peak1_usd":..}."""
    cfg = {}
    try:
        with open(path, encoding="utf-8") as f: cfg = json.load(f)
    except Exception:
        pass
    cap = float(os.environ.get("CAP1_USD") or cfg.get("cap1_usd") or 0)
    peak = float(os.environ.get("PEAK1_USD") or cfg.get("peak1_usd") or 0)
    hist = {str(k): float(v) for k, v in (cfg.get("cap_history") or {}).items()}
    held = cfg.get("held_qty") or {}
    return cap, max(peak, cap), hist, held


def add_qty(st, cap, peak, hist=None, held=None):
    """층마다 수량: 매수 = 오늘 층 금액 ÷ LOC 가격, 매도 = 지금 자금 기준으로 그 층을 샀을 때 수량(추정)."""
    R = st["rules"]
    if cap <= 0:
        st["qty"] = None; return
    dd = (1 - cap / peak) * 100 if peak > 0 else 0
    m = (R["dd_mult"] if dd >= R["dd_th"] else 1) * R["ovx_mult"] * R["regime_mult"]
    amt = round(cap * R["layer_pct"] / 100 * m)
    for x in st["rsi"]["layers"]:
        if x["action"] == "buy": x["qty"] = int(amt // x["price"]) if amt > 0 else 0
        elif x["held"] and x.get("entry_ref"):
            c0 = cap   # 그 층을 산 날의 1번 자금 (cap_history에 기록이 있으면 그 값)
            for d0 in sorted(hist or {}):
                if d0 <= (x.get("since") or ""): c0 = hist[d0]
            a0 = round(c0 * R["layer_pct"] / 100 * (R["dd_mult"] if dd >= R["dd_th"] else 1) * R["ovx_mult"])
            x["qty"] = int(a0 // x["entry_ref"])
        # 실제 보유 수량을 config.json held_qty에 적었고, 그 층의 진입일이 같으면 그 숫자를 씀
        h = (held or {}).get(str(x["length"]))
        def _near(d1, d2):   # 진입일이 3일 안쪽으로 맞으면 같은 매수로 봄 (한국/미국 날짜 혼동 대비)
            try: return abs((dt.date.fromisoformat(str(d1)) - dt.date.fromisoformat(str(d2))).days) <= 3
            except Exception: return False
        if x["held"] and isinstance(h, dict) and _near(h.get("since", ""), x.get("since") or ""):
            x["qty"] = int(h.get("qty", 0)); x["qty_src"] = "실제"
        elif x["held"] and x.get("qty") is not None:
            x["qty_src"] = "추정"
        elif x["action"] != "buy": x["qty"] = None
    st["qty"] = dict(cap=cap, peak=peak, dd=dd, amt=amt)


def qtxt(x):
    q = x.get("qty")
    if q is None: return ""
    if x["action"] == "buy": return f" · {q}주"
    return (f" · {'약 ' if x.get('qty_src') == '추정' else ''}{q}주") if x["held"] else ""


def save_png(html_path, png_path, w=480, h=1040, scale=3):
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("playwright가 없어 PNG는 만들지 않았습니다."); return False
    with sync_playwright() as p:
        br = p.chromium.launch()
        pg = br.new_page(viewport=dict(width=w, height=h), device_scale_factor=scale)
        pg.goto("file://" + os.path.abspath(html_path)); pg.screenshot(path=png_path); br.close()
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv-spx"); ap.add_argument("--csv-tqqq"); ap.add_argument("--csv-ndx"); ap.add_argument("--csv-btc"); ap.add_argument("--csv-k4"); ap.add_argument("--out", default="docs"); ap.add_argument("--config", default="config.json")
    ap.add_argument("--lock-top", type=int, default=250, help="잠금화면 이미지에서 내용이 시작되는 높이(0~1040)")
    a = ap.parse_args()
    spx = read_csv(a.csv_spx) if a.csv_spx else fetch_yahoo(SYM_SPX, "5y")
    tq = read_csv(a.csv_tqqq) if a.csv_tqqq else fetch_yahoo(SYM_TQQQ, "5y")
    nd = read_csv(a.csv_ndx) if a.csv_ndx else fetch_yahoo(SYM_NDX, "5y")
    if len(spx[1]) < SMA_LEN + 5 or len(nd[1]) < 800 or len(tq[1]) < 800:
        sys.exit("가격 데이터가 부족합니다.")
    try:
        btc = read_csv_btc(a.csv_btc) if a.csv_btc else fetch_upbit_btc()
    except Exception as ex:
        print("업비트 BTC 시세 실패 (1번·2번은 계속):", ex); btc = None
    try:
        k4 = read_csv(a.csv_k4) if a.csv_k4 else fetch_yahoo(K4_SYM, "1y")
    except Exception as ex:
        print("102110 시세 실패 (달력 판정은 계속):", ex); k4 = None
    lasts = {SYM_SPX: spx[0][-1], SYM_TQQQ: tq[0][-1], SYM_NDX: nd[0][-1]}
    if len(set(lasts.values())) > 1:
        GUARD_LOG.append("미국 지수 마지막 날짜 불일치: " + ", ".join(f"{k} {v}" for k, v in lasts.items()) + " — TradingView와 대조")
    st = build(spx, tq, nd, btc, k4)
    add_qty(st, *load_cap(a.config))
    st["data_guard"] = GUARD_LOG or ["정상"]
    for g in GUARD_LOG: print("[날짜 가드]", g)
    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "index.html"), "w", encoding="utf-8") as f: f.write(render(st))
    with open(os.path.join(a.out, "status.json"), "w", encoding="utf-8") as f: json.dump(st, f, ensure_ascii=False, indent=1)
    lock_html = os.path.join(a.out, "lock.html")
    with open(lock_html, "w", encoding="utf-8") as f: f.write(render_lock(st, a.lock_top))
    save_png(lock_html, os.path.join(a.out, "lock.png"))
    desk_html = os.path.join(a.out, "desktop.html")
    with open(desk_html, "w", encoding="utf-8") as f: f.write(render_desk(st))
    save_png(desk_html, os.path.join(a.out, "desktop.png"), DESK_W, DESK_H, 1)  # 3440×1440 원본 크기
    # 알림용 한 줄 (MacroDroid가 읽음). 할 일이 없으면 '없음'
    msgs = []
    if st["trend"]["changed"]: msgs.append("2번 배분 변경: " + change_text(st))
    bt = st.get("btc"); today_kst = dt.datetime.now(KST).date().isoformat()
    if bt and bt["day"] and bt["close_kst"] == today_kst:
        msgs.append(f'BTC 조정: 목표 {bt["tgt"]*100:.0f}% (전날 {bt["prev_tgt"]*100:.0f}%) - 페이지에서 금액 확인')
    k = st.get("k4")
    if k and k["act"]: msgs.append("4번 할로윈: " + k["todo"])
    elif k and k["remind"]: msgs.append(f'4번 할로윈: 내일({k["next"]}) 종가 102110 {k["next_lbl"]}')
    with open(os.path.join(a.out, "notify.txt"), "w", encoding="utf-8") as f:
        f.write((" / ".join(msgs) if msgs else "없음") + "\n")
    t, nd_ = st["trend"], st["ndx"]
    print(f"2번 {'ON' if t['on'] else 'OFF'} | SPX {t['close']:.1f} / 200일선 {t['sma']:.1f} ({t['pct']:+.2f}%) | 마지막 전환 {t['last_switch']}")
    print(f"    목표 배분: {fmt_alloc(st['alloc'])} | 나스닥 이격 {nd_['gap']:+.1f}% | 보디가드 {nd_['bg']:.2f} | 변경 {'있음' if t['changed'] else '없음'}")
    print(f"1번 과열 {'×0.5' if nd_['ovx'] else '아님'}")
    en, ks, rg = st["energy"], st["kill"], st["regime"]
    if en: print(f"1번 체제 ({en['asof']} 기준) VR5 3년 {en['vr5_3y']:.3f} · 1년 {en['vr5_1y']:.3f} · 변동성 {en['vol1y']*100:.1f}% · 에너지 {en['E']:.5f} (낮음 < {E_LOW})")
    if ks: print(f"1번 킬스위치 ({ks['asof']} 기준) 그림자 3년 {ks['s1_3y']*100:+.1f}% vs RP {ks['rp_3y']*100:+.1f}% → {'켜짐' if ks['on'] else '정상'}")
    print(f"1번 매수 중지 판정 (킬스위치 또는 R5): {'중지 ' + '·'.join(rg['why']) if rg['stop'] else '정상 (새 층 매수 가능)'}")
    bt = st.get("btc")
    if bt: print(f"BTC {bt['close_kst']} 09:00 마감 {bt['close']:,.0f} | 목표 {bt['tgt']*100:.0f}% | {btc_todo_text(bt)} | 칸 " + " ".join(f"{x['n']}{'●' if x['pos'] else '○'}" for x in bt['slots']))
    k = st.get("k4")
    if k: print(f"4번 할로윈 {'겨울(보유)' if k['winter'] else '여름(대기)'} | {k['todo']} | 다음 {k['next_lbl']} {k['next']} (D-{k['dday']})"
                 + (f" | 102110 {k['close']:,.0f}" if k['close'] else "") + (f" | 진입 {k['entry_date']} {k['entry']:,.0f}" if k['entry'] else ""))
    for x in st["rsi"]["layers"]:
        print(f"1번 {x['length']:>2}일 RSI {x['rsi']:5.1f}/{x['target']} {'보유' if x['held'] else '비움'} {x['action']:4s} 기준가 {x['price']:.2f} ({x['dist_pct']:+.1f}%)")


if __name__ == "__main__":
    main()

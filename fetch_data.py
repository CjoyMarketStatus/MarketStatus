#!/usr/bin/env python3
"""Stáhne tržní data (Yahoo Finance + FRED), spočítá metriky a uloží je do data.js."""
import io
import json
import datetime as dt
from pathlib import Path

import pandas as pd
import requests
import yfinance as yf

OUT = Path(__file__).parent / "data.js"
YF_TICKERS = ["^GSPC", "SPY", "RSP", "IWM", "^VIX", "^VIX3M", "HYG", "IEF",
              "XLY", "XLP", "SMH", "HG=F", "GC=F", "DX-Y.NYB"]
FRED_IDS = ["DGS10", "DGS2", "T10Y2Y", "DFII10", "BAMLH0A0HYM2"]


# ---------- stahování ----------
def load_yahoo():
    df = yf.download(YF_TICKERS, period="3y", auto_adjust=True, progress=False)["Close"]
    return df.ffill()


def load_fred(series_id, days=800):
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
    r = requests.get(url, timeout=30)
    r.raise_for_status()
    df = pd.read_csv(io.StringIO(r.text), index_col=0, parse_dates=True)
    s = pd.to_numeric(df.iloc[:, 0], errors="coerce").dropna()
    return s if days is None else s[s.index >= pd.Timestamp.today() - pd.Timedelta(days=days)]


# ---------- pravidla stavu: vrací green / yellow / red / neutral ----------
def vs_ma(s, n):
    return s.iloc[-1] / s.tail(n).mean() - 1


def rule_risk_on_ratio(s):      # růst poměru = chuť k riziku
    d = vs_ma(s, 50)
    return "green" if d > 0.005 else "red" if d < -0.005 else "yellow"


def rule_narrow_leadership(s):  # růst SPY/RSP = užší vedení trhu
    return "yellow" if vs_ma(s, 50) > 0 else "green"


def rule_vix(s):
    v = s.iloc[-1]
    return "green" if v < 16 else "yellow" if v < 25 else "red"


def rule_vix_term(s):
    v = s.iloc[-1]
    return "green" if v < 0.9 else "yellow" if v < 1 else "red"


def rule_spx(s):
    if s.iloc[-1] < s.tail(200).mean():
        return "red"
    return "yellow" if s.iloc[-1] < s.tail(50).mean() else "green"


def rule_curve(s):
    v = s.iloc[-1]
    return "red" if v < 0 else "yellow" if v < 0.5 else "green"


def rule_hy(s):
    v = s.iloc[-1]
    return "green" if v < 3.5 else "yellow" if v < 5 else "red"


def rule_yield(s):              # neutrální, upozorní jen na rychlý pohyb
    return "yellow" if abs(s.iloc[-1] - s.iloc[-22]) > 0.4 else "neutral"


def rule_neutral(s):
    return "neutral"


# ---------- sestavení metrik ----------
def metric(id_, name, group, s, rule, desc, unit="", kind="pct", digits=2, mid=None, in_score=True):
    s = s.dropna()
    last = float(s.iloc[-1])

    def chg(n):
        if len(s) <= n:
            return None
        p = float(s.iloc[-1 - n])
        if kind == "bp":
            return round((last - p) * 100, 1)
        if kind == "pp":
            return round(last - p, 1)
        return round((last / p - 1) * 100, 2)

    tail = s.tail(126)
    return {
        "id": id_, "name": name, "group": group, "desc": desc, "unit": unit,
        "kind": kind, "digits": digits, "mid": mid, "in_score": in_score, "value": round(last, 4),
        "chg": {"1D": chg(1), "5D": chg(5), "1M": chg(21), "3M": chg(63)},
        "pctile": round(float((s.tail(252) <= last).mean() * 100)),
        "status": rule(s),
        "dates": [d.strftime("%Y-%m-%d") for d in tail.index],
        "series": [round(float(v), 4) for v in tail.values],
    }


RATINGS = [(25, "Extrémní strach"), (45, "Strach"), (55, "Neutrální"), (75, "Chamtivost"), (101, "Extrémní chamtivost")]


def rating_cz(v):
    return next(name for lim, name in RATINGS if v < lim)


def fear_greed(y):
    """CNN Fear & Greed. Když CNN data nevydá, spočítá se vlastní odhad z už stažených dat."""
    try:
        r = requests.get(
            "https://production.dataviz.cnn.io/index/fearandgreed/graphdata",
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                                   "Chrome/124.0 Safari/537.36",
                     "Accept": "application/json", "Referer": "https://edition.cnn.com/"},
            timeout=30)
        r.raise_for_status()
        j = r.json()
        fg = j["fear_and_greed"]
        hist = [round(float(p["y"]), 1) for p in j["fear_and_greed_historical"]["data"]][-126:]
        score = float(fg["score"])
        prev = {"Včera": fg["previous_close"], "Týden": fg["previous_1_week"],
                "Měsíc": fg["previous_1_month"], "Rok": fg["previous_1_year"]}
        source = "CNN Business"
    except Exception as e:
        print("CNN Fear & Greed nedostupný, počítám vlastní odhad:", e)
        pr = lambda s: s.rolling(252).apply(lambda x: (x <= x[-1]).mean() * 100, raw=True)
        comps = pd.concat([
            pr(y["^GSPC"] / y["^GSPC"].rolling(125).mean()),          # momentum
            100 - pr(y["^VIX"] / y["^VIX"].rolling(50).mean()),       # volatilita
            pr(y["HYG"] / y["IEF"]),                                  # poptávka po rizikových dluhopisech
            pr(y["SPY"].pct_change(20) - y["IEF"].pct_change(20)),    # akcie vs. dluhopisy
            pr(y["RSP"] / y["SPY"]),                                  # šíře trhu
        ], axis=1).dropna()
        s = comps.mean(axis=1)
        hist = [round(float(v), 1) for v in s.tail(126)]
        score = hist[-1]
        at = lambda n: float(s.iloc[-1 - n]) if len(s) > n else None
        prev = {"Včera": at(1), "Týden": at(5), "Měsíc": at(21), "Rok": at(252)}
        source = "vlastní odhad (VIX, momentum, kredit, šíře trhu), CNN data nebyla dostupná"
    prev = {k: (None if v is None else round(float(v))) for k, v in prev.items()}
    return {"score": round(score), "rating": rating_cz(score), "source": source, "prev": prev, "series": hist}


def buffett(y):
    """Tržní hodnota firem / HDP (FRED), přepočtená denně podle vývoje S&P 500."""
    eq = load_fred("NCBEILQ027S", None) / 1000          # miliony USD na miliardy
    gdp = load_fred("GDP", None)
    q = pd.concat([eq, gdp], axis=1, join="inner").dropna()
    ratio = q.iloc[:, 0] / q.iloc[:, 1] * 100
    spx = y["^GSPC"].dropna()
    ends = ratio.index + pd.offsets.QuarterEnd(0)
    base = pd.DataFrame({"ratio": ratio.values, "px": [spx.asof(e) for e in ends]}, index=ends).dropna()
    b = base.reindex(spx.index, method="ffill").dropna()
    daily = (b["ratio"] * spx.reindex(b.index) / b["px"]).dropna()
    now = float(daily.iloc[-1])
    p = float((ratio <= now).mean() * 100)
    rule = lambda s: "green" if p < 50 else "yellow" if p < 85 else "red"
    desc = (f"Tržní hodnota amerických firem (data Fedu) dělená nominálním HDP. Čtvrtletní údaj je průběžně přepočítaný "
            f"vývojem S&P 500, jde tedy o odhad. Poslední oficiální hodnota: {ratio.iloc[-1]:.0f} %. Žlutá nad 50. percentilem "
            f"historie, červená nad 85. Je to dlouhodobá valuace, ne signál k načasování, proto se nezapočítává do skóre.")
    m = metric("buffett", "Buffettův indikátor (trh / HDP, %)", "Valuace", daily, rule, desc, unit="%", kind="pp",
               digits=0, mid=f"medián od roku {ratio.index[0].year}: {ratio.median():.0f} %", in_score=False)
    m["pctile"] = round(p)
    return m


def main():
    y = load_yahoo()
    f = {i: load_fred(i) for i in FRED_IDS}
    ratio = lambda a, b: (y[a] / y[b]).dropna()

    M = []
    G1, G2, G3, G4, G5 = "Šíře trhu", "Strach a volatilita", "Dluhopisy a sazby", "Kredit", "Rotace a chuť k riziku"
    M.append(metric("spx", "S&P 500", "Trend trhu", y["^GSPC"].dropna(), rule_spx,
                    "Zelená: nad 50DMA i 200DMA. Žlutá: pod 50DMA. Červená: pod 200DMA.", digits=0))
    M.append(metric("spy_rsp", "SPY / RSP (S&P 500 vs. equal weight)", G1, ratio("SPY", "RSP"), rule_narrow_leadership,
                    "Růst = trh táhne hrstka megacapů. Pokles = trh se rozšiřuje.", digits=3))
    M.append(metric("iwm_spy", "IWM / SPY (malé firmy vs. velké)", G1, ratio("IWM", "SPY"), rule_risk_on_ratio,
                    "Růst = malé firmy si vedou lépe, zdravější šíře trhu.", digits=3))
    M.append(metric("vix", "VIX", G2, y["^VIX"].dropna(), rule_vix,
                    "Pod 16 klid, 16 až 25 zvýšená opatrnost, nad 25 stres."))
    M.append(metric("vix_term", "VIX / VIX3M", G2, ratio("^VIX", "^VIX3M"), rule_vix_term,
                    "Nad 1 je křivka v backwardation, což znamená akutní stres.", digits=3))
    M.append(metric("y10", "Výnos 10Y Treasury (%)", G3, f["DGS10"], rule_yield,
                    "Změny v bazických bodech (bp). Žlutá při pohybu o více než 40 bp za měsíc.",
                    unit="%", kind="bp"))
    M.append(metric("y2", "Výnos 2Y Treasury (%)", G3, f["DGS2"], rule_yield,
                    "Odráží očekávání politiky Fedu.", unit="%", kind="bp"))
    M.append(metric("curve", "Křivka 10Y − 2Y (p. b.)", G3, f["T10Y2Y"], rule_curve,
                    "Pod 0 inverzní křivka (varování), nad 0,5 normální.", unit="p. b.", kind="bp"))
    M.append(metric("real10", "Reálný výnos 10Y (%)", G3, f["DFII10"], rule_neutral,
                    "Výnos očištěný o inflaci (TIPS). Vysoké hodnoty tlačí na ocenění akcií.",
                    unit="%", kind="bp"))
    M.append(metric("hy", "High Yield spread (p. b.)", G4, f["BAMLH0A0HYM2"], rule_hy,
                    "Pod 3,5 klid, 3,5 až 5 napětí, nad 5 stres na kreditním trhu.", unit="p. b.", kind="bp"))
    M.append(metric("hyg_ief", "HYG / IEF (rizikové vs. bezpečné dluhopisy)", G4, ratio("HYG", "IEF"), rule_risk_on_ratio,
                    "Růst = investoři jsou ochotni brát kreditní riziko.", digits=3))
    M.append(metric("xly_xlp", "XLY / XLP (cyklické vs. defenzivní)", G5, ratio("XLY", "XLP"), rule_risk_on_ratio,
                    "Růst = chuť k riziku (spotřebitelé utrácejí).", digits=3))
    M.append(metric("smh_spy", "SMH / SPY (polovodiče vs. trh)", G5, ratio("SMH", "SPY"), rule_risk_on_ratio,
                    "Polovodiče jsou motorem AI a technologií. Růst = technologické vedení.", digits=3))
    M.append(metric("cu_au", "Měď / zlato", G5, ratio("HG=F", "GC=F"), rule_risk_on_ratio,
                    "Růst = globální růst vítězí nad hledáním bezpečí.", digits=5))
    M.append(metric("dxy", "Dolarový index (DXY)", G5, y["DX-Y.NYB"].dropna(), rule_neutral,
                    "Silný dolar bývá tlakem na globální riziková aktiva."))

    try:
        M.append(buffett(y))
    except Exception as e:
        print("Buffettův indikátor se nepodařilo spočítat:", e)
    counts = {k: sum(m["status"] == k for m in M if m["in_score"]) for k in ("green", "yellow", "red")}
    payload = {"updated": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
               "score": counts, "fng": fear_greed(y), "metrics": M}
    OUT.write_text("window.DASHBOARD = " + json.dumps(payload, ensure_ascii=False) + ";\n", encoding="utf-8")
    print(f"Uloženo {len(M)} metrik do {OUT}  {counts}")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""年度用车报告 data.json 一致性校验。

用法: python3 scripts/validate_annual_report.py data.json
退出码 0 = 全部通过。
"""
import json
import sys
from pathlib import Path


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__.strip().splitlines()[2])
        return 2
    path = Path(sys.argv[1])
    d = json.loads(path.read_text(encoding="utf-8"))
    a, m, t = d["annual"], d["monthly"], d["tripMix"]
    checks = []

    def check(name, ok, detail=""):
        checks.append((name, ok))
        print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail else ""))

    s_total = sum(x["totalKm"] for x in m)
    s_adas = sum(x["adasKm"] for x in m)
    check("Σ monthly.totalKm ≈ annual.totalKm", abs(s_total - a["totalKm"]) <= a["totalKm"] * 0.005,
          f"{s_total:.1f} vs {a['totalKm']}")
    check("Σ monthly.adasKm ≈ annual.adasKm", abs(s_adas - a["adasKm"]) <= 1,
          f"{s_adas} vs {a['adasKm']}")
    check("Σ tripMix.km ≈ annual.totalKm", abs(sum(x["km"] for x in t) - a["totalKm"]) <= a["totalKm"] * 0.005,
          f"{sum(x['km'] for x in t):.1f} vs {a['totalKm']}")
    check("Σ tripMix.trips = annual.trips", sum(x["trips"] for x in t) == a["trips"],
          f"{sum(x['trips'] for x in t)} vs {a['trips']}")

    expect = round(a["adasKm"] / a["totalKm"] * 100, 1) if a["totalKm"] else None
    check("adasSharePct ≈ adasKm/totalKm", expect is not None and abs(expect - a["adasSharePct"]) <= 0.2,
          f"{expect}% vs {a['adasSharePct']}%")

    bad = [x.get("label", "?") for x in m if x["adasKm"] > x["totalKm"] and x.get("adasSharePct") is not None]
    check("adasKm > totalKm 的月份占比为 null", not bad, ", ".join(bad) or "无")
    check("caveats 非空", bool(d.get("caveats")), f"{len(d.get('caveats', []))} 条")
    check("生涯字段未混入年度", "noaKm" not in a and "autoParkCount" not in a, "")

    failed = [name for name, ok in checks if not ok]
    print("\n全部通过 ✅" if not failed else f"\n未通过 {len(failed)} 项 ❌")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

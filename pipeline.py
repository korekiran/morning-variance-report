"""Morning variance pipeline.

1. Load three source systems into a small SQLite "technical data center".
2. Reconcile them in SQL into one shift-level plan vs actual view.
3. Run data quality checks.
4. Explain each shortfall by driver with the Lua calculation module.
5. Publish one morning report as HTML.

Run:  python generate_data.py && python pipeline.py
"""
import csv
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

from jinja2 import Environment, FileSystemLoader
from lupa import LuaRuntime

ROOT = Path(__file__).parent
RAW = ROOT / "data" / "raw"
DB = ROOT / "data" / "tdc.sqlite"
OUT = ROOT / "output"
REPORT_DATE = date(2026, 11, 19)          # operating day being reported
PUBLISH_DATE = REPORT_DATE + timedelta(days=1)
LEACH_ULTIMATE, LEACH_K = 0.55, 0.02      # placeholder recovery curve parameters

# ---------------------------------------------------------------- load
def load_csv(con, table, path):
    with open(path) as f:
        rows = list(csv.DictReader(f))
    cols = rows[0].keys()
    con.execute(f"DROP TABLE IF EXISTS {table}")
    con.execute(f"CREATE TABLE {table} ({', '.join(cols)})")
    con.executemany(f"INSERT INTO {table} VALUES ({', '.join('?' * len(cols))})",
                    [tuple(r.values()) for r in rows])
    return len(rows)


def build_shift_windows(con):
    con.execute("DROP TABLE IF EXISTS shift_windows")
    con.execute("CREATE TABLE shift_windows (plan_date, shift, start_ts, end_ts)")
    rows = []
    for (d,) in con.execute("SELECT DISTINCT plan_date FROM plan"):
        day = date.fromisoformat(d)
        for shift, hour in (("Day", 6), ("Night", 18)):
            s = datetime(day.year, day.month, day.day, hour)
            e = s + timedelta(hours=12)
            rows.append((d, shift, s.strftime("%Y-%m-%dT%H:%M:%S"), e.strftime("%Y-%m-%dT%H:%M:%S")))
    con.executemany("INSERT INTO shift_windows VALUES (?,?,?,?)", rows)


DB.parent.mkdir(exist_ok=True)
DB.unlink(missing_ok=True)
con = sqlite3.connect(DB)
con.row_factory = sqlite3.Row
counts = {
    "Mine plan": load_csv(con, "plan", RAW / "plan.csv"),
    "Fleet management (truck loads)": load_csv(con, "fleet_loads", RAW / "fleet_loads.csv"),
    "Maintenance (down events)": load_csv(con, "maintenance_events", RAW / "maintenance_events.csv"),
}
# Cast numeric columns once, at the edge.
for t, cols in {"plan": ["planned_tons", "planned_ore_tons", "planned_grade_opt", "planned_trucks",
                         "planned_payload_t", "planned_cycle_min", "planned_op_hrs_per_truck"],
                "fleet_loads": ["payload_tons", "cycle_min", "grade_opt"]}.items():
    for c in cols:
        con.execute(f"UPDATE {t} SET {c} = CAST({c} AS REAL)")
build_shift_windows(con)
con.executescript((ROOT / "sql" / "reconcile.sql").read_text())

# ---------------------------------------------------------------- data quality
dq = []
def check(name, sql, expect_zero=True):
    n = con.execute(sql).fetchone()[0]
    dq.append({"name": name, "value": n, "ok": (n == 0) if expect_zero else True})

check("Truck loads that fall outside any shift window",
      """SELECT COUNT(*) FROM fleet_loads l WHERE NOT EXISTS
         (SELECT 1 FROM shift_windows w WHERE l.load_time >= w.start_ts AND l.load_time < w.end_ts)""")
check("Maintenance events ending before they start",
      "SELECT COUNT(*) FROM maintenance_events WHERE down_end <= down_start")
check("Maintenance events on equipment unknown to the fleet system",
      """SELECT COUNT(*) FROM maintenance_events m
         WHERE m.equipment_id NOT IN (SELECT truck_id FROM truck_assignment)""")
check("Plan rows with no actual production",
      "SELECT COUNT(*) FROM shift_recon WHERE loads = 0")

# ---------------------------------------------------------------- Lua calculations
lua = LuaRuntime(unpack_returned_tuples=True)
lua.execute(f"package.path = '{(ROOT / 'calcs').as_posix()}/?.lua;' .. package.path")
calc = lua.execute("return (require('variance'))")

recon = [dict(r) for r in con.execute("SELECT * FROM shift_recon ORDER BY plan_date, shift, pit")]
for r in recon:
    s = lua.table_from({
        "plan_tons": r["planned_tons"], "actual_tons": r["actual_tons"], "loads": r["loads"],
        "plan_payload": r["planned_payload_t"], "actual_payload": r["actual_payload_t"],
        "plan_cycle": r["planned_cycle_min"], "actual_cycle": r["actual_cycle_min"],
        "down_hrs": r["down_hrs"], "operating_hrs": r["operating_hrs"],
    })
    d = calc.explain_shortfall(s)
    r.update({k: d[k] for k in ("downtime", "payload", "cycle", "unexplained", "shortfall")})

tie_out = max(abs(r["shortfall"] - (r["downtime"] + r["payload"] + r["cycle"] + r["unexplained"]))
              for r in recon)
dq.append({"name": "Largest gap between shortfall and sum of drivers (tons)",
           "value": round(tie_out, 6), "ok": tie_out < 0.5})

# ---------------------------------------------------------------- the report day
day = [r for r in recon if r["plan_date"] == REPORT_DATE.isoformat()]
plan_t = sum(r["planned_tons"] for r in day)
act_t = sum(r["actual_tons"] for r in day)
shortfall = plan_t - act_t

drivers = []
events = con.execute("SELECT * FROM downtime_by_shift WHERE plan_date = ? ORDER BY down_hrs DESC",
                     (REPORT_DATE.isoformat(),)).fetchall()
plan_row = {(r["shift"], r["pit"]): r for r in day}
for e in events:
    p = plan_row[(e["shift"], e["pit"])]
    tons = calc.downtime_loss(e["down_hrs"], p["planned_payload_t"], p["planned_cycle_min"])
    drivers.append({"tons": tons, "kind": "Equipment downtime",
                    "label": f"{e['equipment_id']} down {e['down_hrs']:.1f} h ({e['reason'].lower()})",
                    "where": f"{e['pit']}, {e['shift'].lower()} shift", "ref": e["work_order"],
                    "phrase": f"{e['equipment_id']} being down {e['down_hrs']:.1f} hours ({e['reason'].lower()})"})
for r in day:
    where = f"{r['pit']}, {r['shift'].lower()} shift"
    drivers.append({"tons": r["payload"], "kind": "Payload",
                    "label": f"Trucks averaged {r['actual_payload_t']:.0f} t vs {r['planned_payload_t']:.0f} t plan",
                    "where": where, "ref": "Fleet", "phrase": "light truck payloads"})
    drivers.append({"tons": r["cycle"], "kind": "Haul cycle",
                    "label": f"Cycles averaged {r['actual_cycle_min']:.1f} min vs {r['planned_cycle_min']:.0f} min plan",
                    "where": where, "ref": "Fleet", "phrase": "slow haul cycles"})
unexplained = sum(r["unexplained"] for r in day)
drivers.sort(key=lambda x: x["tons"], reverse=True)
for x in drivers:
    x["share"] = x["tons"] / shortfall if shortfall else 0
top3 = drivers[:3]
explained_top3 = sum(x["tons"] for x in top3)

# Plain-English summary, generated from the ranked drivers.
def fmt(n): return f"{n:,.0f}"
lead = top3[0]
summary = (
    f"Thursday finished {fmt(shortfall)} tons ({shortfall / plan_t:.1%}) below plan. "
    f"The biggest single cause was {lead['phrase']} in {lead['where']}, "
    f"worth about {fmt(lead['tons'])} tons, or {lead['share']:.0%} of the gap. "
    f"Next were {top3[1]['phrase']} in {top3[1]['where']} ({fmt(top3[1]['tons'])} t) and "
    f"{top3[2]['phrase']} in {top3[2]['where']} ({fmt(top3[2]['tons'])} t). "
    f"Together the top three explain {explained_top3 / shortfall:.0%} of the shortfall. "
    + (f"About {fmt(unexplained)} tons is not explained by downtime, payload or cycle time and is worth a look at the morning meeting."
       if unexplained > 0.05 * shortfall else
       f"The rest is small items spread across shifts, partly offset by crews running about {fmt(abs(unexplained))} tons ahead of plan rate elsewhere.")
)

by_shift = []
for r in day:
    by_shift.append({**r, "var": r["actual_tons"] - r["planned_tons"],
                     "var_pct": (r["actual_tons"] - r["planned_tons"]) / r["planned_tons"]})

trend = []
for d in sorted({r["plan_date"] for r in recon}):
    rows = [r for r in recon if r["plan_date"] == d]
    p, a = sum(r["planned_tons"] for r in rows), sum(r["actual_tons"] for r in rows)
    trend.append({"date": date.fromisoformat(d).strftime("%a %d %b"), "plan": p, "actual": a,
                  "var_pct": (a - p) / p, "is_report": d == REPORT_DATE.isoformat()})

# ---------------------------------------------------------------- heap leach lag
leach = []
for d in sorted({r["plan_date"] for r in recon}):
    rows = [r for r in recon if r["plan_date"] == d]
    tons = sum(r["ore_tons"] for r in rows)
    oz = sum(r["ore_contained_oz"] for r in rows)
    days_on = (PUBLISH_DATE - date.fromisoformat(d)).days
    rec = calc.leach_recovery(days_on, LEACH_ULTIMATE, LEACH_K)
    leach.append({"date": date.fromisoformat(d).strftime("%a %d %b"), "tons": tons, "oz": oz,
                  "days": days_on, "rec": rec, "rec_oz": oz * rec})
leach_oz = sum(x["oz"] for x in leach)
leach_rec_oz = sum(x["rec_oz"] for x in leach)
leach_ult_oz = leach_oz * LEACH_ULTIMATE

# ---------------------------------------------------------------- render
env = Environment(loader=FileSystemLoader(ROOT / "templates"))
env.filters["n"] = lambda v: f"{v:,.0f}"
env.filters["pct"] = lambda v: f"{v:+.1%}"
html = env.get_template("report.html").render(
    report_day=REPORT_DATE.strftime("%A %d %B %Y"), publish_day=PUBLISH_DATE.strftime("%A %d %B"),
    plan_t=plan_t, act_t=act_t, shortfall=shortfall, var_pct=-shortfall / plan_t,
    summary=summary, top3=top3, drivers=drivers, unexplained=unexplained,
    by_shift=by_shift, trend=trend, leach=leach, leach_oz=leach_oz,
    leach_rec_oz=leach_rec_oz, leach_ult_oz=leach_ult_oz,
    ultimate=LEACH_ULTIMATE, counts=counts, dq=dq,
    generated=datetime.now().strftime("%Y-%m-%d %H:%M"),
)
OUT.mkdir(exist_ok=True)
(OUT / "morning_report.html").write_text(html)
print(summary)
print(f"\nReport: {OUT / 'morning_report.html'}")
for c in dq:
    print(("PASS " if c["ok"] else "FAIL ") + f"{c['name']}: {c['value']}")

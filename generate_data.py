"""Generate synthetic site data shaped like an open-pit, heap-leach gold mine.

Three source "systems", each in its own format, as they would arrive at site:
  plan.csv               - mine plan by date, shift and pit (planning system)
  fleet_loads.csv        - one row per haul truck load (fleet management system)
  maintenance_events.csv - equipment down events (maintenance system)

All numbers are made up. Nothing here comes from a real mine.
"""
import csv
import random
from datetime import date, datetime, timedelta
from pathlib import Path

random.seed(20)
RAW = Path(__file__).parent / "data" / "raw"
RAW.mkdir(parents=True, exist_ok=True)

START = date(2026, 11, 6)
DAYS = 14                      # 6 Nov to 19 Nov
SHIFTS = {"Day": 6, "Night": 18}  # shift start hour, 12-hour shifts
PITS = {"North Pit": [f"T{n}" for n in range(203, 210)],   # 7 trucks
        "East Pit":  [f"T{n}" for n in range(210, 215)]}   # 5 trucks
SHOVEL = {"North Pit": "SH-01", "East Pit": "SH-02"}

PLAN_PAYLOAD = 240.0   # short tons per load
PLAN_CYCLE = 32.0      # minutes per haul cycle
PLAN_OP_HRS = 10.5     # operating hours per truck per 12h shift
ORE_SHARE = 0.40       # share of material that is ore to the leach pad
PLAN_GRADE = 0.018     # troy oz per short ton

# The story the report should find on the last day (19 Nov).
LAST = START + timedelta(days=DAYS - 1)
PLANTED_DOWNTIME = [
    # (date, shift, truck, offset_hrs, duration_hrs, reason)
    (LAST, "Night", "T206", 1.0, 7.5, "Hydraulic hose failure"),
    (LAST, "Day", "T211", 4.0, 1.5, "Tire change"),
]
PLANTED_CYCLE = {(LAST, "Night", "East Pit"): 33.8}     # ramp being regraded
PLANTED_PAYLOAD = {(LAST, "Day", "North Pit"): 236.0}   # loader underfilling


def shift_window(d, shift):
    start = datetime(d.year, d.month, d.day, SHIFTS[shift])
    return start, start + timedelta(hours=12)


plan_rows, load_rows, maint_rows = [], [], []
event_id = 1000

for i in range(DAYS):
    d = START + timedelta(days=i)
    for shift in SHIFTS:
        s_start, _ = shift_window(d, shift)
        for pit, trucks in PITS.items():
            plan_tons = len(trucks) * PLAN_OP_HRS * PLAN_PAYLOAD * 60 / PLAN_CYCLE
            plan_rows.append({
                "plan_date": d.isoformat(), "shift": shift, "pit": pit,
                "planned_tons": round(plan_tons), "planned_ore_tons": round(plan_tons * ORE_SHARE),
                "planned_grade_opt": PLAN_GRADE, "planned_trucks": len(trucks),
                "planned_payload_t": PLAN_PAYLOAD, "planned_cycle_min": PLAN_CYCLE,
                "planned_op_hrs_per_truck": PLAN_OP_HRS,
            })

            for truck in trucks:
                # Background noise: occasional short unplanned stops.
                down = 0.0
                if random.random() < 0.05:
                    dur = round(random.uniform(0.5, 2.0), 1)
                    off = round(random.uniform(0.5, 9.0), 1)
                    reason = random.choice(["Engine fault code", "Brake inspection",
                                            "Electrical fault", "Fuel system"])
                    event_id += 1
                    maint_rows.append({
                        "work_order": f"WO-{event_id}", "equipment_id": truck,
                        "down_start": (s_start + timedelta(hours=off)).strftime("%Y-%m-%d %H:%M"),
                        "down_end": (s_start + timedelta(hours=off + dur)).strftime("%Y-%m-%d %H:%M"),
                        "reason": reason,
                    })
                    down += dur
                for (pd, ps, pt, off, dur, reason) in PLANTED_DOWNTIME:
                    if pd == d and ps == shift and pt == truck:
                        event_id += 1
                        maint_rows.append({
                            "work_order": f"WO-{event_id}", "equipment_id": truck,
                            "down_start": (s_start + timedelta(hours=off)).strftime("%Y-%m-%d %H:%M"),
                            "down_end": (s_start + timedelta(hours=off + dur)).strftime("%Y-%m-%d %H:%M"),
                            "reason": reason,
                        })
                        down += dur

                op_hrs = max(PLAN_OP_HRS - down, 0)
                mean_cycle = PLANTED_CYCLE.get((d, shift, pit), PLAN_CYCLE + 0.1)
                mean_payload = PLANTED_PAYLOAD.get((d, shift, pit), PLAN_PAYLOAD - 0.5)
                t = s_start + timedelta(minutes=30)
                minutes_left = op_hrs * 60
                while True:
                    cycle = random.gauss(mean_cycle, 1.2)
                    # A cycle that would finish past shift end is counted only if
                    # more than half of it fits (the fleet system logs it at dump).
                    if cycle / 2 > minutes_left:
                        break
                    minutes_left -= cycle
                    t += timedelta(minutes=cycle)
                    ore = random.random() < ORE_SHARE
                    load_rows.append({
                        "load_time": t.strftime("%Y-%m-%dT%H:%M:%S"), "truck_id": truck,
                        "shovel_id": SHOVEL[pit], "pit": pit,
                        "destination": "Leach Pad" if ore else "Waste Dump",
                        "payload_tons": round(random.gauss(mean_payload, 4.0), 1),
                        "cycle_min": round(cycle, 2),
                        "grade_opt": round(random.gauss(PLAN_GRADE, 0.002), 4) if ore else 0.0,
                    })


def write(name, rows):
    with open(RAW / name, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=rows[0].keys())
        w.writeheader()
        w.writerows(rows)
    print(f"{name}: {len(rows):,} rows")


write("plan.csv", plan_rows)
write("fleet_loads.csv", load_rows)
write("maintenance_events.csv", maint_rows)

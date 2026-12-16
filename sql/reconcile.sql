-- reconcile.sql
-- Joins the three source systems into one shift-level view:
-- plan vs actual, with maintenance downtime attached to the right pit and shift.

-- Which truck works which pit, derived from the fleet system itself,
-- because the maintenance system only knows equipment IDs.
CREATE VIEW IF NOT EXISTS truck_assignment AS
SELECT truck_id, pit
FROM (
    SELECT truck_id, pit, COUNT(*) AS n,
           ROW_NUMBER() OVER (PARTITION BY truck_id ORDER BY COUNT(*) DESC) AS rk
    FROM fleet_loads
    GROUP BY truck_id, pit
)
WHERE rk = 1;

-- Actual production per shift and pit. Night shift crosses midnight,
-- so loads are assigned by shift window, not by calendar date.
CREATE VIEW IF NOT EXISTS actual_by_shift AS
SELECT w.plan_date, w.shift, l.pit,
       COUNT(*)                                   AS loads,
       SUM(l.payload_tons)                        AS actual_tons,
       AVG(l.payload_tons)                        AS actual_payload_t,
       AVG(l.cycle_min)                           AS actual_cycle_min,
       SUM(CASE WHEN l.destination = 'Leach Pad' THEN l.payload_tons ELSE 0 END)               AS ore_tons,
       SUM(CASE WHEN l.destination = 'Leach Pad' THEN l.payload_tons * l.grade_opt ELSE 0 END) AS ore_contained_oz
FROM fleet_loads l
JOIN shift_windows w
  ON l.load_time >= w.start_ts AND l.load_time < w.end_ts
GROUP BY w.plan_date, w.shift, l.pit;

-- Hours each truck was down inside each shift window (events can straddle shifts).
CREATE VIEW IF NOT EXISTS downtime_by_shift AS
SELECT w.plan_date, w.shift, a.pit, m.equipment_id, m.reason, m.work_order,
       (MIN(julianday(m.down_end), julianday(w.end_ts))
      - MAX(julianday(m.down_start), julianday(w.start_ts))) * 24.0 AS down_hrs
FROM maintenance_events m
JOIN truck_assignment a ON a.truck_id = m.equipment_id
JOIN shift_windows w
  ON julianday(m.down_start) < julianday(w.end_ts)
 AND julianday(m.down_end)   > julianday(w.start_ts);

-- One row per date, shift and pit: the reconciled view.
CREATE VIEW IF NOT EXISTS shift_recon AS
SELECT p.plan_date, p.shift, p.pit,
       p.planned_tons, p.planned_ore_tons, p.planned_grade_opt,
       p.planned_payload_t, p.planned_cycle_min,
       COALESCE(a.actual_tons, 0)       AS actual_tons,
       COALESCE(a.loads, 0)             AS loads,
       COALESCE(a.actual_payload_t, 0)  AS actual_payload_t,
       COALESCE(a.actual_cycle_min, 0)  AS actual_cycle_min,
       COALESCE(a.ore_tons, 0)          AS ore_tons,
       COALESCE(a.ore_contained_oz, 0)  AS ore_contained_oz,
       COALESCE(d.down_hrs, 0)          AS down_hrs,
       p.planned_trucks * p.planned_op_hrs_per_truck - COALESCE(d.down_hrs, 0) AS operating_hrs
FROM plan p
LEFT JOIN actual_by_shift a
  ON a.plan_date = p.plan_date AND a.shift = p.shift AND a.pit = p.pit
LEFT JOIN (
    SELECT plan_date, shift, pit, SUM(down_hrs) AS down_hrs
    FROM downtime_by_shift GROUP BY plan_date, shift, pit
) d ON d.plan_date = p.plan_date AND d.shift = p.shift AND d.pit = p.pit;

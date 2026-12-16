-- variance.lua
-- Site calculation module: explains a production shortfall by driver.
-- Pure functions, no I/O, so the same file can be called from Python (lupa),
-- from a standalone Lua interpreter, or from any host that embeds Lua.
--
-- Units: short tons, minutes, hours, troy ounces per short ton.

local M = {}

-- Planned haulage rate for one truck, tons per operating hour.
function M.rate_tph(payload_t, cycle_min)
  if cycle_min <= 0 then return 0 end
  return payload_t * 60 / cycle_min
end

-- Tons lost while a truck was down for maintenance, valued at plan rate.
function M.downtime_loss(down_hrs, plan_payload_t, plan_cycle_min)
  return down_hrs * M.rate_tph(plan_payload_t, plan_cycle_min)
end

-- Tons lost because trucks carried less than the target payload.
function M.payload_loss(loads, plan_payload_t, actual_payload_t)
  return loads * (plan_payload_t - actual_payload_t)
end

-- Tons lost because haul cycles ran longer than plan, on the hours trucks did run.
function M.cycle_loss(operating_hrs, actual_payload_t, plan_cycle_min, actual_cycle_min)
  if actual_cycle_min <= 0 then return 0 end
  local plan_loads   = operating_hrs * 60 / plan_cycle_min
  local actual_loads = operating_hrs * 60 / actual_cycle_min
  return (plan_loads - actual_loads) * actual_payload_t
end

-- Break a shift's shortfall into drivers. Whatever the drivers do not
-- explain is reported as "unexplained" rather than hidden, so the
-- numbers always tie back to plan minus actual.
function M.explain_shortfall(s)
  local d = {}
  d.downtime = M.downtime_loss(s.down_hrs, s.plan_payload, s.plan_cycle)
  d.payload  = M.payload_loss(s.loads, s.plan_payload, s.actual_payload)
  d.cycle    = M.cycle_loss(s.operating_hrs, s.actual_payload, s.plan_cycle, s.actual_cycle)
  local shortfall = s.plan_tons - s.actual_tons
  d.unexplained = shortfall - d.downtime - d.payload - d.cycle
  d.shortfall = shortfall
  return d
end

-- Heap leach: gold in ore placed on the pad.
function M.contained_oz(tons, grade_opt)
  return tons * grade_opt
end

-- Heap leach: share of contained gold expected to be recovered after
-- `days` under leach. First-order curve approaching ultimate recovery.
-- Placeholder parameters; a real site would fit k and ultimate from
-- column tests and pad history.
function M.leach_recovery(days, ultimate, k)
  if days <= 0 then return 0 end
  return ultimate * (1 - math.exp(-k * days))
end

return M

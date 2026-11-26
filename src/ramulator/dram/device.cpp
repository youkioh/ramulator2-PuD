#include "ramulator/dram/device.h"

#include <algorithm>
#include <cmath>
#include <stdexcept>
#include <string>

#include "ramulator/controller/pud_request_validation.h"
#include "ramulator/controller/pud_sequence.h"

namespace Ramulator {

void DRAMDevice::init(std::unique_ptr<DRAMSpec> spec) {
  m_spec_owner = std::move(spec);
  m_spec = m_spec_owner.get();
  m_pud_binding = find_pud_binding(*m_spec);
  m_bank_level = m_spec->get_level_id("Bank");
  m_root = std::make_unique<DRAMNode>(m_spec, nullptr, 0, 0);
  m_root->for_each_at_level(m_bank_level, [&](DRAMNode* bank) { m_bank_nodes.push_back(bank); });
}

void DRAMDevice::set_channel_id(int channel_id) {
  m_root->m_node_id = channel_id;
}

void DRAMDevice::protect_pud(const std::shared_ptr<PuDExecutionContext>& context) {
  if (!context || context->m_device != this) {
    throw std::logic_error("Cannot protect foreign PuD invocation context");
  }
  std::erase_if(m_protected_pud, [](const auto& held) { return held.context.expired(); });
  m_protected_pud.push_back({context, context.get(),
                             get_flat_bank_id(context->locations()->operands.front().external)});
}

bool DRAMDevice::conflicts_with_protected_pud(int command, const AddrVec_t& addr_vec) const {
  if (m_pud_binding && !m_pud_binding->uses_bank_array(*m_spec, command)) return false;
  if (m_protected_pud.empty()) return false;
  // Same predicate as before: any live protected context in a target Bank.
  std::vector<int> targets;
  for_each_target_bank_while(command, addr_vec, [&](int target) { targets.push_back(target); return true; });
  for (const auto& held : m_protected_pud) {
    if (std::find(targets.begin(), targets.end(), held.bank) == targets.end()) continue;
    if (!held.context.expired()) return true;
  }
  return false;
}

std::unique_ptr<PuDExecutionContext> DRAMDevice::make_pud_context(const Request& req) const {
  if (!m_spec->supports_compute_requests() || !req.pud_locations ||
      !is_pud_request_type(req.type_id)) {
    throw std::logic_error("PuD invocation context requires a located PuD request on a compute-capable Device");
  }
  // Placement was validated at controller ingress and is immutable afterwards.
  if (req.occurrence_index != 0 || req.occurrence_issue_history.size() != get_pud_sequence_length(req)) {
    throw std::logic_error("PuD invocation context requires an initialized, unissued Request sequence");
  }
  auto context = std::unique_ptr<PuDExecutionContext>(new PuDExecutionContext(this, req.pud_locations));
  validate_pud_command(req, describe_pud_occurrence(req, 0, *m_spec), context.get());
  return context;
}

bool DRAMDevice::conflicts_with_protected_pud(const Request& req) const {
  if (m_protected_pud.empty()) return false;
  // RequestLocations::conflicts() requires the same Bank; filter on the cached
  // flat Bank first, then apply the unchanged footprint predicate.
  const int bank = get_flat_bank_id(req.pud_locations->operands.front().external);
  const auto own = req.pud_context.lock();
  for (const auto& held : m_protected_pud) {
    if (held.bank != bank) continue;
    const auto context = held.context.lock();
    if (!context || context == own) continue;
    if (req.pud_locations->conflicts(*context->locations())) return true;
  }
  return false;
}

void DRAMDevice::validate_pud_command(const Request& req, const PuDOccurrence& occurrence,
                                      const PuDExecutionContext* context) const {
  if (!context || context->m_device != this || !req.pud_locations ||
      req.pud_locations != context->m_locations || occurrence.locations != context->m_locations ||
      !is_pud_request_type(req.type_id)) {
    throw std::logic_error("Wrong or unassociated PuD invocation context");
  }
  const auto expected = describe_pud_occurrence(req, req.occurrence_index, *m_spec);
  if (occurrence.index != expected.index || occurrence.command != expected.command ||
      occurrence.action != expected.action ||
      occurrence.operand_index != expected.operand_index || occurrence.role != expected.role ||
      occurrence.terminal != expected.terminal || req.final_command != expected.command ||
      req.addr_vec != expected.location()->external) {
    throw std::logic_error("Wrong or stale PuD occurrence context");
  }
  if (req.occurrence_issue_history.size() != get_pud_sequence_length(req)) {
    throw std::logic_error("Inconsistent PuD occurrence history");
  }
  Clk_t last = Request::kOccurrenceNotIssued;
  for (size_t i = 0; i < req.occurrence_issue_history.size(); ++i) {
    const auto issued = req.occurrence_issue_history[i];
    if (i < req.occurrence_index) {
      if (issued <= last) {
        throw std::logic_error("Missing or unordered PuD occurrence history");
      }
      last = issued;
    } else if (issued != Request::kOccurrenceNotIssued) {
      throw std::logic_error("Premature PuD occurrence history");
    }
  }

  using Phase = PuDExecutionContext::Phase;
  const auto phase = context->m_phase;
  const auto command = expected.action;
  bool legal = false;
  if (is_movement_request_type(req.type_id)) {
    const auto state = describe_pud_movement_state(req);
    const auto expected_phase = !state.sequence_active ? Phase::Closed :
        (state.source_valid ? Phase::MovementDataValid : Phase::MovementActive);
    legal = phase == expected_phase;
  } else if (command == PuDCommand::ActivateWithOffsetCancellation || command == PuDCommand::ActivateWithSensingAndOffsetCancellation) {
    legal = expected.index == 0 && phase == Phase::Closed;
  } else if (command == PuDCommand::Activate) {
    legal = phase == Phase::ChargeSharing || phase == Phase::Sensed;
  } else if (command == PuDCommand::ActivateWithSensing) {
    legal = phase == Phase::ChargeSharing;
  } else if (command == PuDCommand::Invert) {
    legal = phase == Phase::Sensed;
  } else if (command == PuDCommand::Close) {
    legal = expected.terminal && phase == Phase::Sensed;
  }
  if (!legal) {
    throw std::logic_error("Incompatible PuD invocation phase");
  }
  // Ordinary preparation is separate from architectural PuD dispatch. This
  // seam never converts an invocation occurrence to a Bank-wide prerequisite PRE.
  const auto* bank = m_bank_nodes[get_flat_bank_id(expected.location()->external)];
  if (!pud_binding(*m_spec).conventional_drained(*m_spec, *bank)) {
    throw std::logic_error("PuD invocation requires drained conventional Bank state");
  }
}

bool DRAMDevice::check_pud_timing(const Request& req, const PuDOccurrence& occurrence,
                                 const PuDExecutionContext* context, Clk_t clk) {
  // An unissued movement may probe without acquiring protection. Actual issue
  // below always requires the controller's committed reservation.
  if (!is_movement_request_type(req.type_id) || req.occurrence_index != 0 ||
      !req.pud_context.expired()) validate_pud_reservation(req, context);
  validate_pud_command(req, occurrence, context);
  return pud_resources_ready(occurrence.command, clk, false) &&
         (m_act_window_mode == 0 ||
          activation_window_ready(get_flat_bank_id(occurrence.location()->external),
                                  pud_activation_units(req, occurrence), clk, false)) &&
         (!is_movement_request_type(req.type_id) ||
          check_pud_occurrence_timing(req, clk, make_movement_timing_constraints(*m_spec))) &&
         check_pud_local_timing(req, clk, *m_spec, m_pud_salp_local_edge_penalty) &&
         m_root->check_timing(occurrence.command, occurrence.location()->external, clk);
}

void DRAMDevice::issue_pud_command(Request& req, const PuDOccurrence& occurrence,
                                  PuDExecutionContext* context, Clk_t clk) {
  validate_pud_reservation(req, context);
  if (!check_pud_timing(req, occurrence, context, clk)) {
    throw std::logic_error("PuD invocation timing not ready");
  }
  // Outgoing edge inventory (DDR4_PuD + DDR4_PuD_Movement Python definitions):
  // - Channel: retain explicit shared constraints and actual command occupancy.
  // - Bank ACT_MOV -> WR_MOV/PRE and PRE -> ACT_MOV: invocation-local
  //   movement history, alongside the occurrence-specific LC/GB edges.
  // - Bank ACT_PUD*/N -> compute/PRE: PRADA phases, interpreted only by the
  //   Request-local timing helper above; no Bank history/deadline update here.
  // - Terminal PRE -> ACT/compute/ACT_MOV (Bank), -> REFab (Rank): recovery
  //   belongs to this invocation. Protected records enforce footprint conflicts
  //   and ordinary/maintenance scopes, not a shared deadline from this PRE.
  //   No conventional Bank/Rank state is closed here.
  // Incoming conventional PREpb/PREab/RDA/WRA/REFab edges are still checked by
  // the complete hierarchy. Ordinary commands keep their full update path,
  // including nRRD/nFAW; PuD ACTs enter neither activation-current history.
  // The current occurrence supplies the resolved row and MatRange together via
  // its validated immutable location/context association. The issued Request
  // prefix retains activated operand identity; no selected-range shadow exists.
  pud_binding(*m_spec).publish_shared_timing(*m_root, occurrence.command, occurrence.location()->external, clk);
  record_pud_resources(occurrence.command, clk, false);
  if (m_act_window_mode != 0) {
    record_activation(get_flat_bank_id(occurrence.location()->external), pud_activation_units(req, occurrence), clk);
  }
  const auto command = occurrence.action;
  using Phase = PuDExecutionContext::Phase;
  if (occurrence.terminal) {
    // Recovery time is recorded by the terminal Request occurrence below;
    // Controller retirement derives depart and retains protection until then.
    context->m_phase = Phase::Recovering;
  } else if (is_movement_request_type(req.type_id)) {
    if (command == PuDCommand::MoveRead) context->m_phase = Phase::MovementDataValid;
    else if (command == PuDCommand::MoveWrite || occurrence.index == 0) context->m_phase = Phase::MovementActive;
    // LC source PRE and destination ACT retain source-valid HFF metadata.
  } else if (command != PuDCommand::Invert) {
    if (command == PuDCommand::ActivateWithOffsetCancellation) {
      context->m_phase = Phase::ChargeSharing;
    } else if (command == PuDCommand::ActivateWithSensing || command == PuDCommand::ActivateWithSensingAndOffsetCancellation) {
      context->m_phase = Phase::Sensed;
    }
  }
  // Commit the existing sole Request cursor/history together with the action.
  // Callers must not observe the same occurrence again after this seam returns.
  observe_pud_command_issue(req, occurrence.command, clk, *m_spec);
}

void DRAMDevice::validate_pud_reservation(const Request& req, const PuDExecutionContext* context) const {
  if (!context || req.pud_context.lock().get() != context) {
    throw std::logic_error("PuD issue requires an associated invocation context");
  }
  for (const auto& held : m_protected_pud) {
    if (held.raw == context && !held.context.expired()) return;
  }
  throw std::logic_error("PuD issue requires protected PuD invocation context");
}

bool DRAMDevice::pud_resources_ready(int command, Clk_t clk, bool conventional) const {
  if (!m_pud_binding) return true;
  for (const auto& resource : m_pud_binding->command_resources(*m_spec, command)) {
    const auto pud = m_pud_resource_ready.find(resource.id);
    if (pud != m_pud_resource_ready.end() && clk < pud->second) return false;
    if (!conventional) {
      const auto ordinary = m_command_resource_ready.find(resource.id);
      if (ordinary != m_command_resource_ready.end() && clk < ordinary->second) return false;
    }
  }
  return true;
}

void DRAMDevice::record_pud_resources(int command, Clk_t clk, bool conventional) {
  if (!m_pud_binding) return;
  auto& ready = conventional ? m_command_resource_ready : m_pud_resource_ready;
  for (const auto& resource : m_pud_binding->command_resources(*m_spec, command)) {
    ready[resource.id] = clk + resource.occupancy;
  }
}

void DRAMDevice::issue_command(int command, const AddrVec_t& addr_vec, Clk_t clk) {
  validate_command(command, addr_vec, clk);
  if (!pud_resources_ready(command, clk, true)) throw std::logic_error("C/A occupied by PuD command");
  m_root->update_timing(command, addr_vec, clk);
  if (m_act_window_mode != 0 && command == m_act_cmd) record_activation(get_flat_bank_id(addr_vec), 1, clk);
  apply_action(command, addr_vec, clk);
  // PuD invocation dispatch must respect the current raw command cycle.
  // Conventional timing and dual/multi-cycle bus generation retain their behavior.
  record_pud_resources(command, clk, true);
}

bool DRAMDevice::check_timing(int command, const AddrVec_t& addr_vec, Clk_t clk) {
  return pud_resources_ready(command, clk, true) && m_root->check_timing(command, addr_vec, clk) &&
         (m_act_window_mode == 0 || command != m_act_cmd ||
          activation_window_ready(get_flat_bank_id(addr_vec), 1, clk, true));
}

void DRAMDevice::configure_pud_activation_window(const std::string& mode, const std::string& weights,
                                                 double k_exponent) {
  static const char* const kModes[] = {"exempt", "sense", "sense_k", "all", "all_k", "token", "token_primary",
                                       "primitive", "primitive_rrd", "primitive_strict", "primitive_strict_rrd"};
  int found = -1;
  for (int i = 0; i < 11; ++i) {
    if (mode == kModes[i]) found = i;
  }
  if (found < 0) {
    throw std::runtime_error(
        "pud_activation_window must be one of exempt, sense, sense_k, all, all_k, token, token_primary, "
        "primitive, primitive_rrd, primitive_strict, primitive_strict_rrd");
  }
  if (!(k_exponent >= 0.0) || k_exponent > 4.0) {
    throw std::runtime_error("pud_activation_k_exponent must be in [0, 4]");
  }
  m_act_k_exponent = k_exponent;
  // Token weights in ACT-equivalents (a conventional ACT is 1), in the order
  // ACT_PUD, ACT_PUD_OC, ACT_PUD_S, ACT_PUD_S_OC, N, terminal PRE.
  m_act_weights.clear();
  std::string item;
  for (size_t i = 0; i <= weights.size(); ++i) {
    if (i == weights.size() || weights[i] == ',') {
      size_t used = 0;
      double w = -1.0;
      try { w = std::stod(item, &used); } catch (const std::exception&) { used = 0; }
      if (used == 0 || used != item.size() || !(w >= 0.0)) {
        throw std::runtime_error("pud_activation_weights must be six nonnegative numbers");
      }
      m_act_weights.push_back(w);
      item.clear();
    } else if (weights[i] != ' ') {
      item += weights[i];
    }
  }
  if (m_act_weights.size() != 6) throw std::runtime_error("pud_activation_weights must be six nonnegative numbers");
  m_act_window_mode = found;
  if (found == 0) return;
  for (const char* t : {"nRRDS", "nRRDL", "nFAW"}) {
    if (!m_spec->has_timing(t)) {
      throw std::runtime_error(std::string("pud_activation_window requires timing ") + t);
    }
  }
  if (!m_spec->has_command("ACT") || !m_spec->has_level("Rank") || !m_spec->has_level("BankGroup")) {
    throw std::runtime_error("pud_activation_window requires ACT, Rank and BankGroup");
  }
  m_act_cmd = m_spec->get_command_id("ACT");
  m_act_nRRDS = m_spec->get_timing_value("nRRDS");
  m_act_nRRDL = m_spec->get_timing_value("nRRDL");
  m_act_nFAW = m_spec->get_timing_value("nFAW");
  const auto& sizes = m_spec->organization.level_sizes;
  const int rank_level = m_spec->get_level_id("Rank");
  m_act_banks_per_group = sizes[m_bank_level];
  m_act_banks_per_rank = 1;
  for (int lvl = rank_level + 1; lvl <= m_bank_level; ++lvl) m_act_banks_per_rank *= sizes[lvl];
  m_act_last.assign(m_bank_nodes.size(), -1);
  m_act_expiry.assign(m_bank_nodes.size() / m_act_banks_per_rank, {});
}

double DRAMDevice::pud_activation_units(const Request& req, const PuDOccurrence& occurrence) const {
  if (is_movement_request_type(req.type_id)) return 0;
  const auto a = occurrence.action;
  const auto& operands = req.pud_locations->operands;
  const int k = operands.empty() ? 1 : operands.front().location.origin.subarray_count;
  if (m_act_window_mode >= 7) {
    // Per primitive: one charge per compute Request, at its first command
    // (occurrence 0, the only ACT_PUD_OC / ACT_PUD_S_OC of the Request), of
    // weight k^alpha (pud_activation_k_exponent).
    return occurrence.index == 0 ? std::pow(static_cast<double>(k), m_act_k_exponent) : 0.0;
  }
  if (m_act_window_mode >= 5) {  // token: per-command ACT-equivalents, scaled by k
    int slot = -1;
    switch (a) {
      case PuDCommand::Activate: slot = 0; break;
      case PuDCommand::ActivateWithOffsetCancellation: slot = 1; break;
      case PuDCommand::ActivateWithSensing: slot = 2; break;
      case PuDCommand::ActivateWithSensingAndOffsetCancellation: slot = 3; break;
      case PuDCommand::Invert: slot = 4; break;
      case PuDCommand::Close: slot = 5; break;
      default: return 0;
    }
    const double scale = m_act_window_mode == 5 ? k : 0.496 + 0.504 * k;
    return m_act_weights[slot] * scale;
  }
  const bool sensing =
      a == PuDCommand::ActivateWithSensing || a == PuDCommand::ActivateWithSensingAndOffsetCancellation;
  const bool activation = sensing || a == PuDCommand::Activate || a == PuDCommand::ActivateWithOffsetCancellation;
  const bool counted = m_act_window_mode <= 2 ? sensing : activation;
  if (!counted) return 0;
  if (m_act_window_mode == 1 || m_act_window_mode == 3) return 1;
  return k;
}

bool DRAMDevice::activation_window_ready(int flat_bank, double units, Clk_t clk, bool conventional) const {
  if (units <= 0) return true;
  const int rank = flat_bank / m_act_banks_per_rank;
  // nRRD_S / nRRD_L to activations of other Banks (same-Bank spacing is the
  // command's own Bank/PRADA timing). Token and "primitive" modes budget
  // the window only; "primitive_rrd" also spaces PuD charges by nRRD.
  if (m_act_window_mode < 5 || m_act_window_mode == 8 || m_act_window_mode == 10 || conventional) {
    const int group = flat_bank / m_act_banks_per_group;
    for (int b = rank * m_act_banks_per_rank; b < (rank + 1) * m_act_banks_per_rank; ++b) {
      if (b == flat_bank || m_act_last[b] < 0) continue;
      const int gap = b / m_act_banks_per_group == group ? m_act_nRRDL : m_act_nRRDS;
      if (clk < m_act_last[b] + gap) return false;
    }
  }
  // nFAW: at most four activation units in flight; a command of more than
  // four units needs an empty window (record_activation releases its units
  // four per nFAW, which keeps the long-run rate at four per nFAW).
  double live = 0.0;
  for (const auto& [e, w] : m_act_expiry[rank]) {
    if (e > clk) live += w;
  }
  // Amortised primitive modes: each charge holds one of the four slots for
  // w x nFAW (w = 1: the JEDEC window; uniform w: four charges per stretched
  // window). Strict primitive modes: the whole weight must fit in the
  // remaining budget of four per nFAW; a weight above four can never issue.
  if (m_act_window_mode == 7 || m_act_window_mode == 8) return live + 1.0 <= 4.0 + 1e-9;
  if (m_act_window_mode >= 9) {
    if (units > 4.0 + 1e-9) {
      throw std::runtime_error("pud_activation_window strict: a primitive weight above four ACTs never fits in nFAW");
    }
    return live + units <= 4.0 + 1e-9;
  }
  return live + std::min(units, 4.0) <= 4.0 + 1e-9;
}

void DRAMDevice::record_activation(int flat_bank, double units, Clk_t clk) {
  if (units <= 0) return;
  m_act_last[flat_bank] = clk;
  auto& expiry = m_act_expiry[flat_bank / m_act_banks_per_rank];
  std::erase_if(expiry, [clk](const std::pair<Clk_t, double>& e) { return e.first <= clk; });
  if (m_act_window_mode == 7 || m_act_window_mode == 8) {
    expiry.emplace_back(clk + static_cast<Clk_t>(std::ceil(m_act_nFAW * units - 1e-9)), 1.0);
    return;
  }
  if (m_act_window_mode >= 9) {
    expiry.emplace_back(clk + static_cast<Clk_t>(m_act_nFAW), units);
    return;
  }
  for (int i = 0; units > 1e-12; ++i, units -= 4.0) {
    expiry.emplace_back(clk + static_cast<Clk_t>(m_act_nFAW) * (i + 1), std::min(units, 4.0));
  }
}

int DRAMDevice::get_preq_command(int command, const AddrVec_t& addr_vec, Clk_t clk) {
  validate_command(command, addr_vec, clk);
  auto preq_fn = m_spec->funcs.preqs[command];
  if (!preq_fn) return command;

  int resolved = command;
  for_each_target_bank_while(command, addr_vec, [&](int flat_bank_id) {
    int preq = preq_fn(m_bank_nodes[flat_bank_id], command, addr_vec, clk);
    if (preq != command) { resolved = preq; return false; }
    return true;
  });
  return resolved;
}

bool DRAMDevice::check_rowbuffer_hit(int command, const AddrVec_t& addr_vec, Clk_t clk) {
  auto rowhit_fn = m_spec->funcs.rowhits[command];
  if (!rowhit_fn) {
    return false;
  }
  int flat_bank_id = get_flat_bank_id(addr_vec);
  return rowhit_fn(m_bank_nodes[flat_bank_id], command, addr_vec, clk);
}

bool DRAMDevice::check_node_open(int command, const AddrVec_t& addr_vec, Clk_t clk) {
  auto rowopen_fn = m_spec->funcs.rowopens[command];
  if (!rowopen_fn) {
    return false;
  }
  int flat_bank_id = get_flat_bank_id(addr_vec);
  return rowopen_fn(m_bank_nodes[flat_bank_id], command, addr_vec, clk);
}

int DRAMDevice::get_flat_bank_id(const AddrVec_t& addr_vec) const {
  int id = 0;
  for (int lvl = 1; lvl <= m_bank_level; lvl++) {
    id = id * m_spec->organization.level_sizes[lvl] + addr_vec[lvl];
  }
  return id;
}

bool DRAMDevice::bank_matches(DRAMNode* bank, const AddrVec_t& addr_vec) {
  for (auto* n = bank; n != nullptr; n = n->m_parent_node) {
    if (addr_vec[n->m_level] != -1 && addr_vec[n->m_level] != n->m_node_id) {
      return false;
    }
  }
  return true;
}

std::vector<int> DRAMDevice::get_target_banks(int command, const AddrVec_t& addr_vec) const {
  std::vector<int> ids;
  for_each_target_bank(command, addr_vec, [&](int id) { ids.push_back(id); });
  return ids;
}

void DRAMDevice::validate_command(int command, const AddrVec_t& addr_vec, Clk_t clk) const {
  // Validate the whole scope before even the first Bank prerequisite/action
  // or hierarchical timing update. PuD dispatch has its own explicit seam.
  if (conflicts_with_protected_pud(command, addr_vec)) {
    throw std::logic_error("Command conflicts with protected PuD invocation context");
  }
  auto validate_fn = m_spec->funcs.validators[command];
  if (!validate_fn) return;
  for_each_target_bank(command, addr_vec, [&](int flat_bank_id) {
    validate_fn(m_bank_nodes[flat_bank_id], command, addr_vec, clk);
  });
}

void DRAMDevice::apply_action(int command, const AddrVec_t& addr_vec, Clk_t clk) {
  auto action_fn = m_spec->funcs.actions[command];
  if (!action_fn) return;
  for_each_target_bank(command, addr_vec, [&](int flat_bank_id) {
    action_fn(m_bank_nodes[flat_bank_id], command, addr_vec, clk);
  });
}

}  // namespace Ramulator

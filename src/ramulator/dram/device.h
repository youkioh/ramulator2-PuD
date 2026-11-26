#ifndef RAMULATOR_DRAM_DEVICE_H
#define RAMULATOR_DRAM_DEVICE_H

#include <memory>
#include <string>
#include <utility>
#include <vector>

#include "ramulator/base/config_node.h"
#include "ramulator/base/type.h"
#include "ramulator/dram/dram_spec.h"
#include "ramulator/dram/node.h"
#include "ramulator/dram/pud_binding.h"

class ComputeRangesUnderTest;
class ComputeLifecycleUnderTest;

namespace Ramulator {

struct PuDOccurrence;
class DRAMDevice;

/*
 * Request + PuDOccurrence (request.h / pud_sequence.h)
 *                      |
 *                      v
 *               DRAMDevice dispatch
 *                      | checks/updates
 *                      v
 *           +--------------------------+
 *           | PuDExecutionContext        | <-- YOU ARE HERE
 *           | Device association       |
 *           | immutable locations      |
 *           | Device-side phase        |
 *           +--------------------------+
 *                      ^
 *                      | owns lifetime
 *           ProtectedPuD (controller_base.h)
 *
 * Device registry -- weak --> context (conflict visibility only)
 * DRAMDevice -- owns --> DRAMNode tree (node.h: conventional/shared state)
 * Controller issue checks --> Device consumes the current resolved occurrence
 * Shared command-cycle occupancy lives in Device, outside the range context.
 * NO cursor/history/deadline/activated-row shadow state lives in the context.
 * Request owns sequence/history; Controller owns recovery via delayed completion.
 */

// One Device-side protocol phase per lockstep invocation, never per mat.
// Context identity associates the protected invocation with immutable locations.
// One protected invocation has one authoritative schedulable Request progression;
// Device does not version Request copies. Request owns sequence/timing history,
// and Controller protection plus delayed completion owns recovery lifetime.
class PuDExecutionContext {
 public:
  enum class Phase { Closed, ChargeSharing, Sensed, Recovering, MovementActive, MovementDataValid };
  Phase phase() const { return m_phase; }
  const auto& locations() const { return m_locations; }
  PuDExecutionContext(const PuDExecutionContext&) = delete;
  PuDExecutionContext& operator=(const PuDExecutionContext&) = delete;

 private:
  friend class DRAMDevice;
  PuDExecutionContext(const DRAMDevice* device, std::shared_ptr<const PuD::RequestLocations> locations)
      : m_device(device), m_locations(std::move(locations)) {}
  const DRAMDevice* m_device;
  std::shared_ptr<const PuD::RequestLocations> m_locations;
  Phase m_phase = Phase::Closed;
};

/**
 * @brief    DRAM Device — owns the DRAMSpec, node tree, and flat bank array.
 *
 * Provides all device-level operations: command issue (timing + state),
 * prerequisite checks, row buffer queries. The controller delegates here
 * for anything that touches DRAM state or timing.
 *
 * All operations take Clk_t clk as a parameter — the device is stateless
 * with respect to simulation time. The controller owns the clock.
 */
class DRAMDevice {
 public:
  std::unique_ptr<DRAMSpec> m_spec_owner;  // Owns the polymorphic spec
  DRAMSpec* m_spec = nullptr;              // Non-owning pointer for convenient access
  std::unique_ptr<DRAMNode> m_root;        // Hierarchical node tree (for timing)
  std::vector<DRAMNode*> m_bank_nodes;     // Flat bank view (non-owning, for state dispatch)
  int m_bank_level = -1;                   // Cached level ID for "Bank" (hot-path use)

  void init(std::unique_ptr<DRAMSpec> spec);
  void set_channel_id(int channel_id);

  // Issue a command: update timing (hierarchical) then apply state (flat bank dispatch)
  void issue_command(int command, const AddrVec_t& addr_vec, Clk_t clk);

  // Timing-only check — hierarchical (walks node tree)
  bool check_timing(int command, const AddrVec_t& addr_vec, Clk_t clk);

  // Context construction creates no ownership; GenericDDR protects compute at
  // allocation and movement at first ACT issue. Occurrences are checked against the current
  // authoritative Request before any timing/action. Null/foreign associations
  // and stale occurrences fail; callers must not dispatch divergent Request copies.
  std::unique_ptr<PuDExecutionContext> make_pud_context(const Request& req) const;

  // Non-owning visibility of controller reservations, including pre-ACT and
  // recovery. Controller release remains the sole lifetime authority.
  void protect_pud(const std::shared_ptr<PuDExecutionContext>& context);
  bool conflicts_with_protected_pud(int command, const AddrVec_t& addr_vec) const;
  bool conflicts_with_protected_pud(const Request& req) const;

  // Prerequisite check — flat bank dispatch
  int get_preq_command(int command, const AddrVec_t& addr_vec, Clk_t clk);

  // Row buffer hit check — flat bank lookup (always single bank)
  bool check_rowbuffer_hit(int command, const AddrVec_t& addr_vec, Clk_t clk);

  // Row open check — flat bank lookup (always single bank)
  bool check_node_open(int command, const AddrVec_t& addr_vec, Clk_t clk);

  // Opt-in experiment seam (controller `pud_activation_window`; default
  // "exempt" leaves PuD activations outside nRRD/nFAW, as accepted). Other
  // modes add a device-level activation ledger shared by conventional ACTs and
  // PuD compute activations: "sense"/"all" count each sensing / every ACT_PUD*
  // command as one ACT; "sense_k"/"all_k" count it as k ACTs (its subarray
  // count). Not a modeling decision; see
  // docs/pud/references/investigations/2026-11-25-peak-power-and-parallelism.md.
  // "token"/"token_primary" charge each PuD command its ACT-equivalent
  // weight (pud_activation_weights) x k (or x (0.496+0.504k)) against the
  // same four-per-nFAW budget, without nRRD for PuD commands.
  // "primitive"/"primitive_rrd" charge one unit per PuD compute Request (at
  // its first command) of weight k^pud_activation_k_exponent; a charge of
  // weight w holds one of the four nFAW slots for ceil(w x nFAW) cycles.
  // "primitive_rrd" also spaces those charges by nRRD_S/nRRD_L across Banks.
  // This is the amortised reading (one k-subarray primitive = one big-page
  // ACT). "primitive_strict"/"primitive_strict_rrd" are the strict reading (k
  // simultaneous ACTs): the weight must fit in the remaining four-per-nFAW
  // budget and a weight above four is rejected (never issuable).
  void configure_pud_activation_window(const std::string& mode, const std::string& weights = "1,1,1,1,0,0",
                                       double k_exponent = 1.0);

  // Compute flat bank index from addr_vec
  int get_flat_bank_id(const AddrVec_t& addr_vec) const;

  // Check if a bank node matches an addr_vec pattern (wildcards are -1)
  static bool bank_matches(DRAMNode* bank, const AddrVec_t& addr_vec);

  // Get indices into m_bank_nodes for the target banks of a command (cold-path wrapper)
  std::vector<int> get_target_banks(int command, const AddrVec_t& addr_vec) const;

  /// Visit target bank(s) for a command with early-exit support.
  /// Visitor signature: bool(int bank_id) — return true to continue, false to stop.
  /// Returns true if all banks were visited, false if visitor short-circuited.
  template <class Visitor>
  bool for_each_target_bank_while(int command, const AddrVec_t& addr_vec, Visitor&& visitor) const {
    switch (m_spec->bank_targets[command]) {
      case BankTarget::Single:
        return visitor(get_flat_bank_id(addr_vec));

      case BankTarget::All:
        for (int i = 0; i < static_cast<int>(m_bank_nodes.size()); ++i) {
          if (!bank_matches(m_bank_nodes[i], addr_vec)) continue;
          if (!visitor(i)) return false;
        }
        return true;

      case BankTarget::SameBank: {
        const int target_bank_id = addr_vec[m_bank_level];
        for (int i = 0; i < static_cast<int>(m_bank_nodes.size()); ++i) {
          if (m_bank_nodes[i]->m_node_id != target_bank_id) continue;
          if (!bank_matches(m_bank_nodes[i], addr_vec)) continue;
          if (!visitor(i)) return false;
        }
        return true;
      }
    }
    return true;
  }

  /// Visit all target bank(s) for a command. Visitor signature: void(int bank_id).
  template <class Visitor>
  void for_each_target_bank(int command, const AddrVec_t& addr_vec, Visitor&& visitor) const {
    for_each_target_bank_while(command, addr_vec, [&](int bank_id) {
      visitor(bank_id);
      return true;
    });
  }

 private:
  friend class ControllerBase;
  friend class ::ComputeRangesUnderTest;
  friend class ::ComputeLifecycleUnderTest;
  friend class PuDConflictUnderTest;
  // Actual occupancy, keyed by binding-provided shared resources. These do not
  // replace conventional controller bus/edge arbitration.
  const PuDBinding* m_pud_binding = nullptr;
  // Controller-configured CK added to every invocation-local PuD edge of a
  // lockstep subarray-set request (k > 1); 0 keeps k = 1 timing.
  Clk_t m_pud_salp_local_edge_penalty = 0;
  std::map<int, Clk_t> m_pud_resource_ready, m_command_resource_ready;
  // Activation ledger of configure_pud_activation_window (inactive when
  // m_act_window_mode == 0). Per flat Bank: last activation issue; per Rank:
  // expiry cycles of the activation units still inside an nFAW window.
  // 0 exempt, 1 sense, 2 sense_k, 3 all, 4 all_k, 5 token, 6 token_primary, 7 primitive, 8 primitive_rrd,
  // 9 primitive_strict, 10 primitive_strict_rrd
  int m_act_window_mode = 0;
  double m_act_k_exponent = 1.0;
  int m_act_cmd = -1, m_act_nRRDS = 0, m_act_nRRDL = 0, m_act_nFAW = 0;
  int m_act_banks_per_group = 1, m_act_banks_per_rank = 1;
  std::vector<Clk_t> m_act_last;
  std::vector<std::vector<std::pair<Clk_t, double>>> m_act_expiry;  // (expiry, units)
  std::vector<double> m_act_weights;
  double pud_activation_units(const Request& req, const PuDOccurrence& occurrence) const;
  bool activation_window_ready(int flat_bank, double units, Clk_t clk, bool conventional) const;
  void record_activation(int flat_bank, double units, Clk_t clk);
  bool pud_resources_ready(int command, Clk_t clk, bool conventional) const;
  void record_pud_resources(int command, Clk_t clk, bool conventional);
  void validate_pud_reservation(const Request& req, const PuDExecutionContext* context) const;
  bool check_pud_timing(const Request& req, const PuDOccurrence& occurrence,
                        const PuDExecutionContext* context, Clk_t clk);
  void issue_pud_command(Request& req, const PuDOccurrence& occurrence,
                         PuDExecutionContext* context, Clk_t clk);
  // Protected invocations with their immutable flat Bank and identity, cached
  // at protection so per-cycle scans compare integers before locking.
  struct ProtectedPuD {
    std::weak_ptr<PuDExecutionContext> context;
    const PuDExecutionContext* raw;
    int bank;
  };
  std::vector<ProtectedPuD> m_protected_pud;
  void validate_pud_command(const Request& req, const PuDOccurrence& occurrence,
                            const PuDExecutionContext* context) const;
  // Run any command-specific defensive validation across the complete target
  // scope before prerequisite resolution, timing mutation, or state mutation.
  void validate_command(int command, const AddrVec_t& addr_vec, Clk_t clk) const;

  // Flat bank dispatch — apply action to target banks
  void apply_action(int command, const AddrVec_t& addr_vec, Clk_t clk);
};

}  // namespace Ramulator

#endif  // RAMULATOR_DRAM_DEVICE_H

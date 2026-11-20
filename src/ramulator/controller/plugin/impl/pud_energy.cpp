#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <fstream>
#include <stdexcept>
#include <string>
#include <vector>

#include <fmt/format.h>

#include "ramulator/base/base.h"
#include "ramulator/controller/controller_base.h"
#include "ramulator/controller/plugin/i_controller_plugin.h"
#include "ramulator/controller/pud_sequence.h"
#include "ramulator/dram/dram_spec.h"

namespace Ramulator {

namespace {

// The subarray-set size k of a request (decision E §4): the shared
// origin.subarray_count of its operands (validation requires every operand
// to carry the same (bank, subarray, k)). Requests without PuD locations,
// i.e. conventional and refresh traffic, cover one subarray. This is the only
// place the plugin reads k.
inline int pud_energy_request_subarray_count(const Request& req) {
  if (!req.pud_locations || req.pud_locations->operands.empty()) return 1;
  return req.pud_locations->operands.front().location.origin.subarray_count;
}

constexpr int kMaxKSlots = 8;  // k = 1, 2, 4, ..., 128

// Command roles: an issued command identity plus its PuD/conventional role.
// Roles, not raw command names, key the energy table (decision E §3).
enum Role : int {
  RoleACT,
  RolePREpb,        // conventional (incl. preparatory PRE of a PuD request)
  RolePREab,
  RoleRD,
  RoleWR,
  RoleRDA,
  RoleWRA,
  RoleREFab,
  RoleACT_PUD,
  RoleACT_PUD_OC,
  RoleACT_PUD_S,
  RoleACT_PUD_S_OC,
  RoleN,
  RolePREpb_PUD,    // terminal PRE of a PuD compute request
  RoleACT_MOV,
  RoleRD_MOV,
  RoleWR_MOV,
  RolePREpb_MOV,    // PRE occurrence of a movement request (unmodelled)
  RoleOther,        // any other command (unmodelled, counted)
  RoleCount
};

const char* const kRoleNames[RoleCount] = {
    "ACT",      "PREpb",      "PREab",        "RD", "WR",        "RDA",     "WRA",
    "REFab",    "ACT_PUD",    "ACT_PUD_OC",   "ACT_PUD_S",       "ACT_PUD_S_OC",
    "N",        "PREpb_PUD",  "ACT_MOV",      "RD_MOV",          "WR_MOV",  "PREpb_MOV",
    "other"};

enum Category : int {
  CatConvAct,
  CatConvPre,
  CatRd,
  CatWr,
  CatIo,
  CatRef,
  CatPudWordline,
  CatPudSense,
  CatPudN,
  CatPudPre,
  CatBgActive,
  CatBgPrecharged,
  CatBgSalpExtra,
  CatCount
};

const char* const kCategoryNames[CatCount] = {
    "conventional_act", "conventional_pre", "rd",        "wr",    "io",
    "ref",              "pud_wordline",     "pud_sense", "pud_n", "pud_pre",
    "background_active", "background_precharged", "background_salp_extra"};

struct ConstantDef {
  const char* name;
  const char* unit;
  double preset;  // DDR4_8Gb_x8_2400_MicronRevH (Micron 8Gb DDR4 Rev. L, Table 152, x8, -2400, max)
};

// Order matters only for output.
const ConstantDef kCurrents[] = {
    {"vdd", "V", 1.2},     {"vpp", "V", 2.5},      {"idd0", "mA", 55.0},  {"ipp0", "mA", 3.0},
    {"idd2n", "mA", 39.0}, {"idd3n", "mA", 47.0},  {"ipp3n", "mA", 4.5},  {"idd4r", "mA", 147.0},
    {"idd4w", "mA", 181.0}, {"idd5r", "mA", 49.0}, {"ipp5r", "mA", 5.5},  {"idd7", "mA", 228.0},
    {"ipp7", "mA", 16.0},
};
constexpr int kNumCurrents = sizeof(kCurrents) / sizeof(kCurrents[0]);

int k_slot(int k) {
  if (k < 1 || (k & (k - 1)) != 0) throw std::logic_error(fmt::format("PuDEnergy: invalid subarray count {}", k));
  int slot = 0;
  while ((1 << slot) < k) ++slot;
  if (slot >= kMaxKSlots) throw std::logic_error(fmt::format("PuDEnergy: subarray count {} too large", k));
  return slot;
}

std::string num(double v) {
  if (!std::isfinite(v)) throw std::logic_error("PuDEnergy: non-finite output value");
  return fmt::format("{}", v);
}

}  // namespace

/// Opt-in, observe-only DRAM energy and power accounting (decision
/// pud-energy-power-model). It never changes scheduling.
///
/// Example config (Python):
///   ramulator.controller_plugin.PuDEnergy(path="energy.json")
///
/// Output: `<path>.ch<N>` (JSON, schema "pud-energy"), optional
/// `<trace_path>.ch<N>` (CSV window trace).
class PuDEnergy : public IControllerPlugin, public Implementation {
  RAMULATOR_REGISTER_IMPLEMENTATION(IControllerPlugin, PuDEnergy, "PuDEnergy")

 public:
  void init() override {
    RAMULATOR_PARSE_PARAM(m_path, std::string, "path").required();
    RAMULATOR_PARSE_PARAM(m_trace_path, std::string, "trace_path").default_val("");
    RAMULATOR_PARSE_PARAM(m_trace_window_ck, int, "trace_window_ck").default_val(-1);
    RAMULATOR_PARSE_PARAM(m_peak_windows_ck, std::vector<int>, "peak_windows_ck").default_val(std::vector<int>{});
    RAMULATOR_PARSE_PARAM(m_preset, std::string, "preset").default_val("DDR4_8Gb_x8_2400_MicronRevH");
    // Negative = take the value from the preset.
    RAMULATOR_PARSE_PARAM(m_vdd, double, "vdd").default_val(-1.0);
    RAMULATOR_PARSE_PARAM(m_vpp, double, "vpp").default_val(-1.0);
    RAMULATOR_PARSE_PARAM(m_idd0, double, "idd0").default_val(-1.0);
    RAMULATOR_PARSE_PARAM(m_ipp0, double, "ipp0").default_val(-1.0);
    RAMULATOR_PARSE_PARAM(m_idd2n, double, "idd2n").default_val(-1.0);
    RAMULATOR_PARSE_PARAM(m_idd3n, double, "idd3n").default_val(-1.0);
    RAMULATOR_PARSE_PARAM(m_ipp3n, double, "ipp3n").default_val(-1.0);
    RAMULATOR_PARSE_PARAM(m_idd4r, double, "idd4r").default_val(-1.0);
    RAMULATOR_PARSE_PARAM(m_idd4w, double, "idd4w").default_val(-1.0);
    RAMULATOR_PARSE_PARAM(m_idd5r, double, "idd5r").default_val(-1.0);
    RAMULATOR_PARSE_PARAM(m_ipp5r, double, "ipp5r").default_val(-1.0);
    RAMULATOR_PARSE_PARAM(m_idd7, double, "idd7").default_val(-1.0);
    RAMULATOR_PARSE_PARAM(m_ipp7, double, "ipp7").default_val(-1.0);
    m_cfg = {m_vdd, m_vpp, m_idd0, m_ipp0, m_idd2n, m_idd3n, m_ipp3n, m_idd4r, m_idd4w, m_idd5r, m_ipp5r, m_idd7, m_ipp7};
    // -1 = channel_width / dq of the active organization (8 for DDR4 x8).
    RAMULATOR_PARSE_PARAM(m_chips_cfg, int, "chips").default_val(-1);
    RAMULATOR_PARSE_PARAM(m_wordline_increment, double, "wordline_increment").default_val(0.22);
    RAMULATOR_PARSE_PARAM(m_n_fraction, double, "n_energy_fraction").default_val(0.504);
    RAMULATOR_PARSE_PARAM(m_oc_fraction, double, "oc_energy_fraction").default_val(0.0);
    RAMULATOR_PARSE_PARAM(m_salp_periphery, double, "salp_periphery_fraction").default_val(0.496);
    RAMULATOR_PARSE_PARAM(m_io_pj_per_bit, double, "io_energy_pj_per_bit").default_val(11.3);
  }

  void setup(IFrontEnd* frontend, IMemorySystem* memory_system) override {
    m_ctrl = cast_parent<ControllerBase>();
    const auto& spec = *m_ctrl->m_device.m_spec;
    m_standard = spec.standard_name;
    resolve_constants(spec);
    resolve_geometry(spec);
    resolve_commands(spec);
    resolve_windows(spec);
  }

  void on_issue(const Request& req) override {
    const int cmd = req.command;
    Role role = m_cmd_role[cmd];
    const Clk_t clk = m_ctrl->m_clk;
    const bool pud_req = is_pud_request_type(req.type_id);
    const bool occurrence = pud_req && req.command == req.final_command;
    const int k = pud_req ? pud_energy_request_subarray_count(req) : 1;

    if (role == RolePREpb && occurrence && req.occurrence_index >= 1) {
      role = is_movement_request_type(req.type_id) ? RolePREpb_MOV : RolePREpb_PUD;
    }
    // command_counts are keyed by the k that scales the command's energy:
    // only PuD-phase roles scale; a conventional role (e.g. the preparatory
    // PREpb of a k-set request) is always counted at k = 1.
    m_counts[role][m_is_pud_role[role] ? k_slot(k) : 0]++;
    ++m_issued_in_window;

    const int bank = bank_index(req.addr_vec);
    const int rank = m_rank_level >= 0 ? std::max(0, req.addr_vec[m_rank_level]) : 0;

    // Bank-open residency (decision E §5).
    if (occurrence && req.occurrence_index == 0) {
      ++m_pud_live[bank];
      refresh_bank(bank);
      m_salp_units += k - 1;
    }
    switch (role) {
      case RoleACT: m_conv_open[bank] = 1; refresh_bank(bank); break;
      case RolePREpb: m_conv_open[bank] = 0; refresh_bank(bank); break;
      case RoleRDA:
      case RoleWRA: m_conv_open[bank] = 0; refresh_bank(bank); break;
      case RolePREab: {
        int closed = 0;
        const int first = rank * m_banks_per_rank;
        for (int b = first; b < first + m_banks_per_rank; ++b) {
          if (m_conv_open[b]) { m_conv_open[b] = 0; ++closed; refresh_bank(b); }
        }
        m_preab_closed_banks += closed;
        if (closed) {
          const double e_closed = closed * m_e_dimm[RolePREab];
          add_event(clk, 0, m_interval[RolePREab], e_closed, e_closed, false);
        }
        break;
      }
      default: break;
    }
    if (occurrence && req.occurrence_index + 1 == get_pud_sequence_length(req)) {
      --m_pud_live[bank];
      if (m_pud_live[bank] < 0) throw std::logic_error("PuDEnergy: PuD context closed twice");
      refresh_bank(bank);
      m_salp_units -= k - 1;
    }

    // Power: spread event energy uniformly over its interval (decision E §6).
    if (role == RolePREab) return;
    const double e = m_e_dimm[role];
    if (e == 0.0) return;
    if (m_is_pud_role[role]) {
      add_event(clk, 0, m_interval[role], e * (m_salp_periphery + (1.0 - m_salp_periphery) * k), e * k, false);
    } else if (role == RoleREFab) {
      add_ref(clk, m_interval[role], e);
    } else {
      add_event(clk, 0, m_interval[role], e, e, false);
      if (role == RoleRD || role == RoleWR || role == RoleRDA || role == RoleWRA) {
        add_event(clk, 0, m_nBL, m_e_io, m_e_io, true);
      }
      if (role == RoleRDA || role == RoleWRA) {
        add_event(clk, m_nBL, m_nRP, m_e_pre_dimm, m_e_pre_dimm, false);
      }
    }
  }

  void post_schedule() override {
    const Clk_t clk = m_ctrl->m_clk;
    const size_t at = static_cast<size_t>(clk) & m_rate_mask;
    m_active_events += m_cnt_ring[at];
    m_rate_dyn += m_dyn_ring[at];
    m_rate_dyn_upper += m_dyn_upper_ring[at];
    m_rate_ref += m_ref_ring[at];
    m_rate_io += m_io_ring[at];
    m_cnt_ring[at] = 0;
    m_dyn_ring[at] = m_dyn_upper_ring[at] = m_ref_ring[at] = m_io_ring[at] = 0.0;
    if (m_active_events == 0) {
      // Exact reset: removes accumulated rounding when nothing is in flight.
      m_rate_dyn = m_rate_dyn_upper = m_rate_ref = m_rate_io = 0.0;
    }

    m_active_rank_cycles += m_active_ranks;
    m_precharged_rank_cycles += m_ranks - m_active_ranks;
    m_salp_unit_cycles += m_salp_units;
    const double bg = m_active_ranks * m_bg_act_cycle + (m_ranks - m_active_ranks) * m_bg_pre_cycle +
                      m_salp_units * m_bg_salp_cycle;

    const std::array<double, 4> e = {m_rate_dyn + m_rate_ref + bg, m_rate_dyn_upper + m_rate_ref + bg,
                                     m_rate_dyn, m_rate_dyn_upper};
    const size_t h = static_cast<size_t>(m_ticks) & m_hist_mask;
    for (size_t w = 0; w < m_windows.size(); ++w) {
      auto& win = m_windows[w];
      const bool evict = m_ticks >= win.width;
      const size_t old = static_cast<size_t>(m_ticks - win.width) & m_hist_mask;
      for (int s = 0; s < 4; ++s) {
        win.sum[s] += e[s];
        if (evict) win.sum[s] -= m_hist[old][s];
      }
      if (m_ticks + 1 >= win.width) {
        for (int s = 0; s < 4; ++s) {
          if (win.sum[s] > win.peak[s]) {
            win.peak[s] = win.sum[s];
            win.start[s] = clk - win.width + 1;
          }
        }
      }
    }
    m_hist[h] = e;
    ++m_ticks;

    if (m_trace) {
      m_tw_dyn += m_rate_dyn;
      m_tw_dyn_upper += m_rate_dyn_upper;
      m_tw_bg += bg;
      m_tw_ref += m_rate_ref;
      m_tw_io += m_rate_io;
      if (++m_tw_ticks == m_trace_window_ck) flush_trace_window(clk);
    }
  }

  void reset_stats() override {
    for (auto& r : m_counts) r.fill(0);
    m_preab_closed_banks = 0;
    m_active_rank_cycles = m_precharged_rank_cycles = m_salp_unit_cycles = 0;
    m_ticks = 0;
    for (auto& w : m_windows) {
      w.sum.fill(0.0);
      w.peak.fill(0.0);
      w.start.fill(-1);
    }
  }

  void finalize() override {
    if (m_finalized) return;
    m_finalized = true;
    if (m_trace) {
      if (m_tw_ticks > 0) flush_trace_window(m_ctrl->m_clk);
      m_trace_file.close();
    }
    write_record();
  }

 private:
  struct Window {
    std::string name;
    int width = 0;
    std::array<double, 4> sum{};   // total, total_upper, dynamic, dynamic_upper
    std::array<double, 4> peak{};
    std::array<Clk_t, 4> start{-1, -1, -1, -1};
  };

  ControllerBase* m_ctrl = nullptr;
  bool m_finalized = false;

  // Parameters
  std::string m_path, m_trace_path, m_preset, m_standard;
  int m_trace_window_ck = -1;
  std::vector<int> m_peak_windows_ck;
  std::array<double, kNumCurrents> m_cfg{};
  double m_vdd = -1, m_vpp = -1, m_idd0 = -1, m_ipp0 = -1, m_idd2n = -1, m_idd3n = -1, m_ipp3n = -1, m_idd4r = -1,
         m_idd4w = -1, m_idd5r = -1, m_ipp5r = -1, m_idd7 = -1, m_ipp7 = -1;
  std::array<double, kNumCurrents> m_val{};
  std::array<bool, kNumCurrents> m_from_config{};
  int m_chips_cfg = -1, m_chips = 0;
  double m_wordline_increment = 0.22, m_n_fraction = 0.504, m_oc_fraction = 0.0, m_salp_periphery = 0.496,
         m_io_pj_per_bit = 11.3;

  // Spec-derived
  double m_tck_ps = 0.0, m_tck_ns = 0.0;
  int m_nRAS = 0, m_nRP = 0, m_nRC = 0, m_nBL = 0, m_nREFI = 0, m_nRFC = 0, m_nFAW = 0;
  int m_ranks = 1, m_banks_per_rank = 1, m_banks_per_group = 1;
  int m_rank_level = -1, m_bg_level = -1, m_bank_level = -1;

  // Derived constants (per chip unless noted)
  double m_E_ACT = 0, m_E_ACT_VPP_unclamped = 0, m_E_PRE = 0, m_E = 0, m_E_RD = 0, m_E_WR = 0, m_E_REF = 0;
  double m_P_PRE_STBY = 0, m_P_ACT_STBY = 0, m_P_SALP_EXTRA = 0, m_E_IO = 0;
  double m_e_io = 0, m_e_pre_dimm = 0;
  double m_bg_act_cycle = 0, m_bg_pre_cycle = 0, m_bg_salp_cycle = 0;

  // Per command id and per role (resolved once in setup)
  std::vector<Role> m_cmd_role;
  std::array<double, RoleCount> m_e_dimm{};   // per DIMM, k = 1
  std::array<int, RoleCount> m_interval{};
  std::array<bool, RoleCount> m_is_pud_role{};

  // Counts
  std::array<std::array<uint64_t, kMaxKSlots>, RoleCount> m_counts{};
  uint64_t m_preab_closed_banks = 0;

  // Residency
  std::vector<uint8_t> m_conv_open;
  std::vector<int> m_pud_live;
  std::vector<uint8_t> m_bank_open;
  std::vector<int> m_rank_open_banks;
  int m_active_ranks = 0;
  int64_t m_salp_units = 0;
  uint64_t m_active_rank_cycles = 0, m_precharged_rank_cycles = 0, m_salp_unit_cycles = 0;

  // Rate difference rings
  size_t m_rate_mask = 0;
  std::vector<double> m_dyn_ring, m_dyn_upper_ring, m_ref_ring, m_io_ring;
  std::vector<int> m_cnt_ring;
  int64_t m_active_events = 0;
  double m_rate_dyn = 0, m_rate_dyn_upper = 0, m_rate_ref = 0, m_rate_io = 0;

  // Sliding windows
  std::vector<Window> m_windows;
  std::vector<std::array<double, 4>> m_hist;
  size_t m_hist_mask = 0;
  int64_t m_ticks = 0;

  // Window trace
  bool m_trace = false;
  std::ofstream m_trace_file;
  int m_tw_ticks = 0;
  uint64_t m_issued_in_window = 0;
  double m_tw_dyn = 0, m_tw_dyn_upper = 0, m_tw_bg = 0, m_tw_ref = 0, m_tw_io = 0;

  static bool is_ddr4_standard(const std::string& name) {
    return name == "DDR4" || name == "DDR4_PuD" || name == "DDR4_PuD_Movement";
  }

  void resolve_constants(const DRAMSpec& spec) {
    const bool preset_known = m_preset == "DDR4_8Gb_x8_2400_MicronRevH";
    if (!preset_known && m_preset != "none")
      throw std::runtime_error(fmt::format("PuDEnergy: unknown preset '{}'", m_preset));
    const bool use_preset = preset_known && is_ddr4_standard(spec.standard_name);
    for (int i = 0; i < kNumCurrents; ++i) {
      m_from_config[i] = m_cfg[i] >= 0.0;
      if (m_from_config[i]) {
        m_val[i] = m_cfg[i];
      } else if (use_preset) {
        m_val[i] = kCurrents[i].preset;
      } else {
        throw std::runtime_error(fmt::format(
            "PuDEnergy: standard {} with preset '{}' has no default for '{}'; supply every constant explicitly",
            spec.standard_name, m_preset, kCurrents[i].name));
      }
    }
    const double vdd = m_val[0], vpp = m_val[1], idd0 = m_val[2], ipp0 = m_val[3], idd2n = m_val[4],
                 idd3n = m_val[5], ipp3n = m_val[6], idd4r = m_val[7], idd4w = m_val[8], idd5r = m_val[9];

    auto timing = [&](const char* name) {
      if (!spec.has_timing(name))
        throw std::runtime_error(fmt::format("PuDEnergy: standard {} lacks timing {}", spec.standard_name, name));
      return spec.get_timing_value(name);
    };
    m_tck_ps = spec.tick_duration_ps;
    m_tck_ns = m_tck_ps / 1000.0;
    m_nRAS = timing("nRAS");
    m_nRP = timing("nRP");
    m_nRC = timing("nRC");
    m_nBL = timing("nBL");
    m_nREFI = timing("nREFI");
    m_nRFC = timing("nRFC");
    m_nFAW = timing("nFAW");

    // V * mA * ns = pJ; /1000 -> nJ.  V * mA = mW.
    const double tRAS = m_nRAS * m_tck_ns, tRP = m_nRP * m_tck_ns, tRC = m_nRC * m_tck_ns;
    m_E_ACT_VPP_unclamped = vpp * (ipp0 * tRC - ipp3n * (tRAS + tRP)) / 1000.0;
    m_E_ACT = vdd * (idd0 - idd3n) * tRAS / 1000.0 + std::max(0.0, m_E_ACT_VPP_unclamped);
    m_E_PRE = vdd * (idd0 - idd2n) * tRP / 1000.0;
    m_E = m_E_ACT + m_E_PRE;
    m_E_RD = vdd * (idd4r - idd3n) * m_nBL * m_tck_ns / 1000.0;
    m_E_WR = vdd * (idd4w - idd3n) * m_nBL * m_tck_ns / 1000.0;
    m_E_REF = vdd * (idd5r - idd2n) * m_nREFI * m_tck_ns / 1000.0;
    m_P_PRE_STBY = vdd * idd2n;
    m_P_ACT_STBY = vdd * idd3n + vpp * ipp3n;
    m_E_IO = m_io_pj_per_bit * 512.0 / 1000.0;
  }

  void resolve_geometry(const DRAMSpec& spec) {
    m_rank_level = spec.has_level("Rank") ? spec.get_level_id("Rank") : -1;
    m_bg_level = spec.has_level("BankGroup") ? spec.get_level_id("BankGroup") : -1;
    m_bank_level = spec.get_level_id("Bank");
    m_ranks = m_rank_level >= 0 ? spec.organization.level_sizes[m_rank_level] : 1;
    m_banks_per_group = spec.organization.level_sizes[m_bank_level];
    m_banks_per_rank = m_banks_per_group * (m_bg_level >= 0 ? spec.organization.level_sizes[m_bg_level] : 1);
    if (m_chips_cfg > 0) {
      m_chips = m_chips_cfg;
    } else {
      if (spec.organization.dq <= 0 || spec.channel_width % spec.organization.dq != 0)
        throw std::runtime_error("PuDEnergy: cannot derive chips from channel_width/dq; set 'chips'");
      m_chips = spec.channel_width / spec.organization.dq;
    }
    m_P_SALP_EXTRA = (m_val[5] - m_val[4]) * m_val[0] / m_banks_per_rank;
    const int banks = m_ranks * m_banks_per_rank;
    m_conv_open.assign(banks, 0);
    m_pud_live.assign(banks, 0);
    m_bank_open.assign(banks, 0);
    m_rank_open_banks.assign(m_ranks, 0);
    // mW * ns = pJ; per-cycle background energy in nJ per DIMM (one rank).
    m_bg_act_cycle = m_chips * m_P_ACT_STBY * m_tck_ns / 1000.0;
    m_bg_pre_cycle = m_chips * m_P_PRE_STBY * m_tck_ns / 1000.0;
    m_bg_salp_cycle = m_chips * m_P_SALP_EXTRA * m_tck_ns / 1000.0;
  }

  void resolve_commands(const DRAMSpec& spec) {
    m_cmd_role.assign(spec.command_count, RoleOther);
    for (int c = 0; c < spec.command_count; ++c) {
      for (int r = 0; r < RoleCount; ++r) {
        if (r == RolePREpb_PUD || r == RolePREpb_MOV || r == RoleOther) continue;
        if (spec.command_names[c] == kRoleNames[r]) m_cmd_role[c] = static_cast<Role>(r);
      }
    }

    auto pud_timing = [&](const char* cmd, const char* t) {
      if (!spec.has_command(cmd)) return 0;
      if (!spec.has_timing(t))
        throw std::runtime_error(fmt::format("PuDEnergy: command {} without timing {}", cmd, t));
      return spec.get_timing_value(t);
    };
    const double c = m_chips;
    m_e_dimm.fill(0.0);
    m_interval.fill(1);
    m_is_pud_role.fill(false);
    m_e_dimm[RoleACT] = c * m_E_ACT;               m_interval[RoleACT] = m_nRAS;
    m_e_dimm[RolePREpb] = c * m_E_PRE;             m_interval[RolePREpb] = m_nRP;
    m_e_dimm[RolePREab] = c * m_E_PRE;             m_interval[RolePREab] = m_nRP;  // per closed Bank
    m_e_dimm[RoleRD] = c * m_E_RD;                 m_interval[RoleRD] = m_nBL;
    m_e_dimm[RoleWR] = c * m_E_WR;                 m_interval[RoleWR] = m_nBL;
    m_e_dimm[RoleRDA] = c * m_E_RD;                m_interval[RoleRDA] = m_nBL;  // + PRE part
    m_e_dimm[RoleWRA] = c * m_E_WR;                m_interval[RoleWRA] = m_nBL;  // + PRE part
    m_e_dimm[RoleREFab] = c * m_E_REF;             m_interval[RoleREFab] = m_nRFC;
    m_e_dimm[RoleACT_PUD] = c * (m_wordline_increment * m_E);
    m_e_dimm[RoleACT_PUD_OC] = c * (m_wordline_increment * m_E + m_oc_fraction * m_E);
    m_e_dimm[RoleACT_PUD_S] = c * m_E_ACT;
    m_e_dimm[RoleACT_PUD_S_OC] = c * (m_E_ACT + m_oc_fraction * m_E);
    m_e_dimm[RoleN] = c * (m_n_fraction * m_E);
    m_e_dimm[RolePREpb_PUD] = c * m_E_PRE;
    m_interval[RoleACT_PUD] = pud_timing("ACT_PUD", "nPUD_ACT");
    m_interval[RoleACT_PUD_OC] = pud_timing("ACT_PUD_OC", "nPUD_ACT_OC");
    m_interval[RoleACT_PUD_S] = pud_timing("ACT_PUD_S", "nPUD_ACT_S");
    m_interval[RoleACT_PUD_S_OC] = pud_timing("ACT_PUD_S_OC", "nPUD_ACT_S_OC");
    m_interval[RoleN] = pud_timing("N", "nPUD_N");
    m_interval[RolePREpb_PUD] = m_nRP;
    for (int r : {RoleACT_PUD, RoleACT_PUD_OC, RoleACT_PUD_S, RoleACT_PUD_S_OC, RoleN, RolePREpb_PUD}) {
      m_is_pud_role[r] = true;
      m_interval[r] = std::max(1, m_interval[r]);
    }
    for (auto& v : m_interval) v = std::max(1, v);
    m_e_io = m_E_IO;
    m_e_pre_dimm = c * m_E_PRE;

    int span = 1;
    for (int r = 0; r < RoleCount; ++r) span = std::max(span, m_interval[r]);
    span = std::max(span, m_nBL + m_nRP);
    size_t ring = 1;
    while (ring <= static_cast<size_t>(span) + 1) ring <<= 1;
    m_rate_mask = ring - 1;
    m_dyn_ring.assign(ring, 0.0);
    m_dyn_upper_ring.assign(ring, 0.0);
    m_ref_ring.assign(ring, 0.0);
    m_io_ring.assign(ring, 0.0);
    m_cnt_ring.assign(ring, 0);
  }

  void resolve_windows(const DRAMSpec& spec) {
    const int us = static_cast<int>(std::ceil(1e6 / m_tck_ps));
    m_windows.clear();
    if (m_peak_windows_ck.empty()) {
      m_windows.push_back({"tFAW", m_nFAW});
      m_windows.push_back({"tRC", m_nRC});
      m_windows.push_back({"1us", us});
    } else {
      for (int w : m_peak_windows_ck) {
        if (w <= 0) throw std::runtime_error("PuDEnergy: peak_windows_ck entries must be positive");
        m_windows.push_back({fmt::format("{}ck", w), w});
      }
    }
    int widest = 1;
    for (const auto& w : m_windows) widest = std::max(widest, w.width);
    size_t hist = 1;
    while (hist < static_cast<size_t>(widest) + 1) hist <<= 1;
    m_hist_mask = hist - 1;
    m_hist.assign(hist, {0.0, 0.0, 0.0, 0.0});

    if (m_trace_window_ck < 0) m_trace_window_ck = us;
    if (m_trace_window_ck == 0) throw std::runtime_error("PuDEnergy: trace_window_ck must be positive");
    m_trace = !m_trace_path.empty();
    if (m_trace) {
      m_trace_file.open(fmt::format("{}.ch{}", m_trace_path, m_ctrl->m_channel_id));
      if (!m_trace_file) throw std::runtime_error("PuDEnergy: cannot open trace_path");
      m_trace_file << "start_cycle,cycles,dynamic_nj,dynamic_upper_nj,background_nj,refresh_nj,io_nj,commands\n";
    }
  }

  int bank_index(const AddrVec_t& a) const {
    const int rank = m_rank_level >= 0 ? a[m_rank_level] : 0;
    const int bg = m_bg_level >= 0 ? a[m_bg_level] : 0;
    const int bank = a[m_bank_level];
    if (rank < 0 || bg < 0 || bank < 0) return std::max(0, rank) * m_banks_per_rank;  // rank-wide command
    return rank * m_banks_per_rank + bg * m_banks_per_group + bank;
  }

  void refresh_bank(int bank) {
    const uint8_t open = m_conv_open[bank] || m_pud_live[bank] > 0;
    if (open == m_bank_open[bank]) return;
    m_bank_open[bank] = open;
    const int rank = bank / m_banks_per_rank;
    const int before = m_rank_open_banks[rank];
    m_rank_open_banks[rank] += open ? 1 : -1;
    if (before == 0 && m_rank_open_banks[rank] > 0) ++m_active_ranks;
    if (before > 0 && m_rank_open_banks[rank] == 0) --m_active_ranks;
  }

  void add_event(Clk_t clk, int offset, int interval, double e, double e_upper, bool io) {
    const size_t s = static_cast<size_t>(clk + offset) & m_rate_mask;
    const size_t t = static_cast<size_t>(clk + offset + interval) & m_rate_mask;
    const double r = e / interval, ru = e_upper / interval;
    m_dyn_ring[s] += r;
    m_dyn_ring[t] -= r;
    m_dyn_upper_ring[s] += ru;
    m_dyn_upper_ring[t] -= ru;
    if (io) {
      m_io_ring[s] += r;
      m_io_ring[t] -= r;
    }
    m_cnt_ring[s] += 1;
    m_cnt_ring[t] -= 1;
  }

  void add_ref(Clk_t clk, int interval, double e) {
    const size_t s = static_cast<size_t>(clk) & m_rate_mask;
    const size_t t = static_cast<size_t>(clk + interval) & m_rate_mask;
    const double r = e / interval;
    m_ref_ring[s] += r;
    m_ref_ring[t] -= r;
    m_cnt_ring[s] += 1;
    m_cnt_ring[t] -= 1;
  }

  void flush_trace_window(Clk_t clk) {
    m_trace_file << (clk - m_tw_ticks + 1) << "," << m_tw_ticks << "," << num(m_tw_dyn) << ","
                 << num(m_tw_dyn_upper) << "," << num(m_tw_bg) << "," << num(m_tw_ref) << "," << num(m_tw_io)
                 << "," << m_issued_in_window << "\n";
    m_tw_ticks = 0;
    m_issued_in_window = 0;
    m_tw_dyn = m_tw_dyn_upper = m_tw_bg = m_tw_ref = m_tw_io = 0.0;
  }

  // Category energies from counts (same arithmetic as tools/pud_energy/oracle.py).
  void category_energy(std::array<double, CatCount>& p, std::array<double, CatCount>& u) const {
    p.fill(0.0);
    u.fill(0.0);
    auto total = [&](int role) {
      uint64_t n = 0;
      for (auto v : m_counts[role]) n += v;
      return static_cast<double>(n);
    };
    const double c = m_chips;
    p[CatConvAct] = c * m_E_ACT * total(RoleACT);
    p[CatConvPre] = c * m_E_PRE * (total(RolePREpb) + static_cast<double>(m_preab_closed_banks) +
                                   total(RoleRDA) + total(RoleWRA));
    p[CatRd] = c * m_E_RD * (total(RoleRD) + total(RoleRDA));
    p[CatWr] = c * m_E_WR * (total(RoleWR) + total(RoleWRA));
    p[CatIo] = m_E_IO * (total(RoleRD) + total(RoleRDA) + total(RoleWR) + total(RoleWRA));
    p[CatRef] = c * m_E_REF * total(RoleREFab);
    for (int cat = CatConvAct; cat <= CatRef; ++cat) u[cat] = p[cat];
    struct PuDTerm { int role; int cat; };
    const PuDTerm terms[] = {{RoleACT_PUD, CatPudWordline}, {RoleACT_PUD_OC, CatPudWordline},
                             {RoleACT_PUD_S, CatPudSense},  {RoleACT_PUD_S_OC, CatPudSense},
                             {RoleN, CatPudN},              {RolePREpb_PUD, CatPudPre}};
    for (const auto& term : terms) {
      for (int slot = 0; slot < kMaxKSlots; ++slot) {
        const uint64_t n = m_counts[term.role][slot];
        if (!n) continue;
        const double k = static_cast<double>(1 << slot);
        p[term.cat] += m_e_dimm[term.role] * (m_salp_periphery + (1.0 - m_salp_periphery) * k) * n;
        u[term.cat] += m_e_dimm[term.role] * k * n;
      }
    }
    p[CatBgActive] = u[CatBgActive] = m_bg_act_cycle * static_cast<double>(m_active_rank_cycles);
    p[CatBgPrecharged] = u[CatBgPrecharged] = m_bg_pre_cycle * static_cast<double>(m_precharged_rank_cycles);
    p[CatBgSalpExtra] = u[CatBgSalpExtra] = m_bg_salp_cycle * static_cast<double>(m_salp_unit_cycles);
  }

  void write_record() {
    std::array<double, CatCount> p, u;
    category_energy(p, u);
    auto sum = [](const std::array<double, CatCount>& a, std::initializer_list<int> cats) {
      double s = 0.0;
      for (int c : cats) s += a[c];
      return s;
    };
    const auto dyn_cats = {static_cast<int>(CatConvAct), static_cast<int>(CatConvPre), static_cast<int>(CatRd),
                           static_cast<int>(CatWr), static_cast<int>(CatIo), static_cast<int>(CatPudWordline),
                           static_cast<int>(CatPudSense), static_cast<int>(CatPudN), static_cast<int>(CatPudPre)};
    const double dynamic = sum(p, dyn_cats), dynamic_upper = sum(u, dyn_cats);
    const double background = p[CatBgActive] + p[CatBgPrecharged] + p[CatBgSalpExtra];
    const double refresh = p[CatRef];
    const double total = dynamic + background + refresh;
    const double total_upper = dynamic_upper + background + refresh;
    const double time_ns = static_cast<double>(m_ticks) * m_tck_ns;
    // nJ / ns = W; * 1000 = mW.
    auto mw = [&](double nj) { return time_ns > 0 ? nj / time_ns * 1000.0 : 0.0; };

    std::ofstream out(fmt::format("{}.ch{}", m_path, m_ctrl->m_channel_id));
    if (!out) throw std::runtime_error("PuDEnergy: cannot open output path");
    out << "{\n";
    out << "  \"schema\": \"pud-energy\",\n  \"schema_version\": 1,\n";
    out << fmt::format("  \"standard\": \"{}\",\n  \"preset\": \"{}\",\n  \"channel\": {},\n", m_standard, m_preset,
                       m_ctrl->m_channel_id);
    out << fmt::format("  \"tck_ps\": {},\n  \"cycles\": {},\n  \"chips\": {},\n  \"ranks\": {},\n"
                       "  \"banks_per_rank\": {},\n",
                       num(m_tck_ps), m_ticks, m_chips, m_ranks, m_banks_per_rank);
    out << fmt::format("  \"subarray_count_source\": \"{}\",\n", "request_operands");

    out << "  \"constants\": {\n";
    std::vector<std::string> rows;
    for (int i = 0; i < kNumCurrents; ++i) {
      rows.push_back(fmt::format("    \"{}\": {{\"value\": {}, \"unit\": \"{}\", \"assumption\": {}, \"source\": \"{}\"}}",
                                 kCurrents[i].name, num(m_val[i]), kCurrents[i].unit,
                                 m_from_config[i] ? "true" : "false", m_from_config[i] ? "config" : m_preset));
    }
    auto assumed = [&](const char* name, double v, const char* unit, bool assumption, const char* source) {
      rows.push_back(fmt::format("    \"{}\": {{\"value\": {}, \"unit\": \"{}\", \"assumption\": {}, \"source\": \"{}\"}}",
                                 name, num(v), unit, assumption ? "true" : "false", source));
    };
    assumed("chips", m_chips, "count", false, m_chips_cfg > 0 ? "config" : "channel_width/dq");
    assumed("wordline_increment", m_wordline_increment, "fraction of E", true, "Ambit DDR3 +22% rule");
    assumed("n_energy_fraction", m_n_fraction, "fraction of E", true, "SALP 6.3 subarray-core share");
    assumed("oc_energy_fraction", m_oc_fraction, "fraction of E", true, "no source");
    assumed("salp_periphery_fraction", m_salp_periphery, "fraction", true, "SALP 6.3");
    assumed("io_energy_pj_per_bit", m_io_pj_per_bit, "pJ/bit", true, "PipeDRAM artifact, provenance unknown");
    write_rows(out, rows);
    out << "  },\n";

    rows.clear();
    auto derived = [&](const char* name, double v, const char* unit, bool assumption) {
      rows.push_back(fmt::format("    \"{}\": {{\"value\": {}, \"unit\": \"{}\", \"assumption\": {}}}", name, num(v),
                                 unit, assumption ? "true" : "false"));
    };
    derived("E_ACT", m_E_ACT, "nJ", false);
    derived("E_ACT_VPP_unclamped", m_E_ACT_VPP_unclamped, "nJ", false);
    derived("E_PRE", m_E_PRE, "nJ", false);
    derived("E", m_E, "nJ", false);
    derived("E_RD", m_E_RD, "nJ", false);
    derived("E_WR", m_E_WR, "nJ", false);
    derived("E_REF", m_E_REF, "nJ", false);
    derived("P_PRE_STBY", m_P_PRE_STBY, "mW", false);
    derived("P_ACT_STBY", m_P_ACT_STBY, "mW", false);
    derived("P_SALP_EXTRA", m_P_SALP_EXTRA, "mW", true);
    derived("E_IO", m_E_IO, "nJ per DIMM burst", true);
    derived("nRAS", m_nRAS, "CK", false);
    derived("nRP", m_nRP, "CK", false);
    derived("nRC", m_nRC, "CK", false);
    derived("nBL", m_nBL, "CK", false);
    derived("nREFI", m_nREFI, "CK", false);
    derived("nRFC", m_nRFC, "CK", false);
    derived("nFAW", m_nFAW, "CK", false);
    out << "  \"derived\": {\n";
    write_rows(out, rows);
    out << "  },\n";

    rows.clear();
    auto count_row = [&](const std::string& name, const std::array<uint64_t, kMaxKSlots>& slots) {
      std::string inner;
      for (int s = 0; s < kMaxKSlots; ++s) {
        if (!slots[s]) continue;
        if (!inner.empty()) inner += ", ";
        inner += fmt::format("\"{}\": {}", 1 << s, slots[s]);
      }
      if (!inner.empty()) rows.push_back(fmt::format("    \"{}\": {{{}}}", name, inner));
    };
    for (int r = 0; r < RoleCount; ++r) {
      if (r == RoleOther) continue;
      count_row(kRoleNames[r], m_counts[r]);
    }
    count_row(kRoleNames[RoleOther], m_counts[RoleOther]);
    out << "  \"command_counts\": {\n";
    write_rows(out, rows);
    out << "  },\n";
    out << fmt::format("  \"pre_all_closed_banks\": {},\n", m_preab_closed_banks);
    uint64_t unmodelled = 0;
    for (int r : {RoleACT_MOV, RoleRD_MOV, RoleWR_MOV, RolePREpb_MOV, RoleOther})
      for (auto v : m_counts[r]) unmodelled += v;
    out << fmt::format("  \"unmodelled_commands\": {},\n", unmodelled);

    auto cat_map = [&](const char* key, const std::array<double, CatCount>& a) {
      std::vector<std::string> r;
      for (int c = 0; c < CatCount; ++c) r.push_back(fmt::format("    \"{}\": {}", kCategoryNames[c], num(a[c])));
      out << fmt::format("  \"{}\": {{\n", key);
      write_rows(out, r);
      out << "  },\n";
    };
    cat_map("energy_nj", p);
    cat_map("energy_upper_nj", u);

    out << "  \"totals_nj\": {\n";
    write_rows(out, {fmt::format("    \"dynamic\": {}", num(dynamic)),
                     fmt::format("    \"dynamic_upper\": {}", num(dynamic_upper)),
                     fmt::format("    \"io\": {}", num(p[CatIo])),
                     fmt::format("    \"background\": {}", num(background)),
                     fmt::format("    \"refresh\": {}", num(refresh)),
                     fmt::format("    \"total\": {}", num(total)),
                     fmt::format("    \"total_upper\": {}", num(total_upper)),
                     fmt::format("    \"dynamic_comparable\": {}", num(dynamic - p[CatIo])),
                     fmt::format("    \"dynamic_comparable_upper\": {}", num(dynamic_upper - u[CatIo]))});
    out << "  },\n";
    out << fmt::format("  \"residency_cycles\": {{\"active_standby\": {}, \"precharged_standby\": {}, "
                       "\"salp_extra_subarray_cycles\": {}}},\n",
                       m_active_rank_cycles, m_precharged_rank_cycles, m_salp_unit_cycles);
    out << fmt::format("  \"average_power_mw\": {{\"total\": {}, \"total_upper\": {}}},\n", num(mw(total)),
                       num(mw(total_upper)));

    rows.clear();
    for (const auto& w : m_windows) {
      const bool full = m_ticks >= w.width;
      // A run shorter than the window reports its whole-run average instead.
      const double denom_ns = (full ? w.width : std::max<int64_t>(1, m_ticks)) * m_tck_ns;
      auto pk = [&](int s) { return num(full ? w.peak[s] / denom_ns * 1000.0 : w.sum[s] / denom_ns * 1000.0); };
      auto st = [&](int s) { return full ? w.start[s] : (m_ticks ? m_ctrl->m_clk - m_ticks + 1 : -1); };
      rows.push_back(fmt::format(
          "    \"{}\": {{\"window_ck\": {}, \"full_window\": {}, \"total\": {}, \"total_upper\": {}, "
          "\"dynamic\": {}, \"dynamic_upper\": {}, \"start_cycle\": {}, \"start_cycle_upper\": {}, "
          "\"start_cycle_dynamic\": {}, \"start_cycle_dynamic_upper\": {}}}",
          w.name, w.width, full ? "true" : "false", pk(0), pk(1), pk(2), pk(3), st(0), st(1), st(2), st(3)));
    }
    out << "  \"peak_power_mw\": {\n";
    write_rows(out, rows);
    out << "  },\n";
    const double tfaw = m_chips * (4.0 * m_E / (m_nFAW * m_tck_ns) * 1000.0 + m_P_ACT_STBY);
    const double idd7 = m_chips * (m_val[0] * m_val[11] + m_val[1] * m_val[12]);
    out << fmt::format("  \"envelopes_mw\": {{\"tfaw\": {}, \"idd7\": {}}}\n", num(tfaw), num(idd7));
    out << "}\n";
  }

  static void write_rows(std::ofstream& out, const std::vector<std::string>& rows) {
    for (size_t i = 0; i < rows.size(); ++i) out << rows[i] << (i + 1 < rows.size() ? ",\n" : "\n");
  }
};

}  // namespace Ramulator

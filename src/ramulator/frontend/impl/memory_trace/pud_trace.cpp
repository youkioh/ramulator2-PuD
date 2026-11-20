#include <algorithm>
#include <charconv>
#include <deque>
#include <fstream>
#include <sstream>
#include <stdexcept>
#include <string>
#include <unordered_map>
#include <vector>

#include "ramulator/base/param.h"
#include "ramulator/frontend/i_frontend.h"
#include "ramulator/memory_system/pud_request_routing.h"

namespace Ramulator {

// Finite physical Request stream. No macro semantics or payload values.
// Version 3 (pud-e2e-attention-host-model §3) adds strictly ordered PHASEs,
// HOST delays, ordinary WR/RD burst records, and the subarray-set field on
// compute lines; versions 1 and 2 keep their original grammar and behavior.
class PuDTrace : public IFrontEnd, public Implementation {
  RAMULATOR_REGISTER_IMPLEMENTATION(IFrontEnd, PuDTrace, "PuDTrace")

  std::string m_path;
  // Optional opaque, one-based Request checkpoints within selected chains.
  std::vector<int> m_latency_chain_ids, m_latency_checkpoint_requests;
  std::vector<Clk_t> s_first_submit, s_checkpoint_complete, s_final_complete;
  // One trace record: a PuD Request, or (version 3) a WR/RD record whose
  // bursts are ordinary Requests built at submission from precomputed bytes.
  struct Record {
    Request request;
    size_t channel = 0;
    int host_type = -1;  // Request::Type::Read/Write for a burst record.
    std::vector<Addr_t> bursts;
    size_t sent = 0, completed = 0;
  };
  struct Chain {
    std::vector<Record> records;
    size_t next = 0;
    size_t checkpoint_request = 0;  // Zero disables latency collection.
    size_t latency_index = 0;
  };
  std::vector<Chain> m_chains;
  std::deque<size_t> m_ready;
  size_t m_inflight = 0;
  size_t s_peak_inflight = 0;
  size_t s_submitted = 0, s_completed = 0, s_completed_occurrences = 0;
  size_t m_channels = 1;
  int m_tx_bytes = 0;

  // Version-3 phases execute strictly in order; chain scope is one phase.
  struct Phase {
    std::vector<size_t> chains;
    Clk_t host_cycles = 0;
    bool has_host = false;
  };
  bool m_phased = false;
  std::vector<Phase> m_phases;
  size_t m_phase = 0;
  bool m_phase_started = false;
  std::vector<int> s_phase_ids;
  std::vector<Clk_t> s_phase_start, s_phase_end;
  size_t s_host_reads_completed = 0, s_host_writes_completed = 0;

 public:
  void init() override {
    RAMULATOR_PARSE_PARAM(m_clock_ratio, unsigned int, "clock_ratio").required();
    RAMULATOR_PARSE_PARAM(m_path, std::string, "path").required();
    RAMULATOR_PARSE_PARAM(m_latency_chain_ids, std::vector<int>, "latency_chain_ids")
        .default_val(std::vector<int>{});
    RAMULATOR_PARSE_PARAM(m_latency_checkpoint_requests, std::vector<int>, "latency_checkpoint_requests")
        .default_val(std::vector<int>{});
    if (m_latency_chain_ids.size() != m_latency_checkpoint_requests.size())
      throw std::runtime_error("PuDTrace latency chain IDs and checkpoints must have equal lengths");
    if (!m_latency_chain_ids.empty()) {
      s_first_submit.assign(m_latency_chain_ids.size(), -1);
      s_checkpoint_complete.assign(m_latency_chain_ids.size(), -1);
      s_final_complete.assign(m_latency_chain_ids.size(), -1);
      m_stats.add("latency_chain_ids", m_latency_chain_ids);
      m_stats.add("first_submit_cycles", s_first_submit);
      m_stats.add("checkpoint_complete_cycles", s_checkpoint_complete);
      m_stats.add("final_complete_cycles", s_final_complete);
    }
    m_stats.add("physical_requests_submitted", s_submitted);
    m_stats.add("physical_requests_completed", s_completed);
    m_stats.add("physical_command_occurrences_completed", s_completed_occurrences);
    m_stats.add("physical_requests_peak_inflight", s_peak_inflight);
  }

  void setup(IFrontEnd*, IMemorySystem* memory) override {
    if (!m_latency_chain_ids.empty() && m_clock_ratio != memory->get_clock_ratio())
      throw std::runtime_error("PuDTrace latency collection requires equal frontend and memory clock ratios");
    auto resolver = memory->location_resolver();
    if (!resolver) throw std::runtime_error("PuDTrace requires an installed location resolver");
    m_channels = resolver->association().routing.channels;
    std::ifstream input(m_path);
    if (!input) throw std::runtime_error("Cannot open PuDTrace: " + m_path);
    std::string line;
    size_t line_number = 0;
    auto read_line = [&]() {
      if (!std::getline(input, line)) throw std::runtime_error("Incomplete PuDTrace header");
      ++line_number;
      if (!line.empty() && line.back() == '\r') line.pop_back();
    };
    read_line();
    m_phased = line == "PUD_TRACE 3";
    const bool versioned = m_phased || line == "PUD_TRACE 2";
    if (!versioned && line != "PUD_TRACE") throw std::runtime_error("Expected PUD_TRACE or PUD_TRACE 2");
    if (m_phased && !m_latency_chain_ids.empty())
      throw std::runtime_error("PUD_TRACE 3 does not support latency_chain_ids");
    if (m_phased && m_clock_ratio != memory->get_clock_ratio())
      throw std::runtime_error("PUD_TRACE 3 phases require equal frontend and memory clock ratios");
    m_tx_bytes = memory->get_tx_bytes();
    const auto& association = resolver->association();
    const size_t depth = association.bank_levels.size();
    read_line();
    if (line != "PROFILE " + resolver->association().profile.name)
      throw std::runtime_error("PuDTrace placement profile mismatch");
    if (versioned) {
      auto check_header = [&](const std::string& key, const auto& values) {
        read_line();
        std::ostringstream expected;
        expected << key;
        for (const auto& value : values) expected << ' ' << value;
        if (line != expected.str()) throw std::runtime_error("PuDTrace " + key + " mismatch");
      };
      check_header("BANK_LEVELS", association.bank_levels);
      check_header("BANK_SIZES", association.bank_sizes);
    } else {
      if (association.bank_levels != std::vector<std::string>{"Channel", "Rank", "BankGroup", "Bank"})
        throw std::runtime_error("legacy PuDTrace requires DDR4 hierarchy");
      read_line();
      if (line != "RANKS " + std::to_string(association.ranks))
        throw std::runtime_error("PuDTrace rank context mismatch");
    }

    std::unordered_map<int, size_t> chain_indices;
    size_t chain_index = 0;
    bool chain_selected = false;
    const std::unordered_map<std::string, int> types = {
        {"RowCopy", Request::Type::RowCopy}, {"MAJ3", Request::Type::MAJ3},
        {"MAJ5", Request::Type::MAJ5}, {"NOT", Request::Type::NOT},
        {"NOT_COPY", Request::Type::NOT_COPY}, {"LC-MOV", Request::Type::LCMOV},
        {"GB-MOV", Request::Type::GBMOV}};
    while (std::getline(input, line)) {
      ++line_number;
      try {
        std::istringstream fields(line);
        std::string opcode;
        fields >> opcode;
        if (m_phased && opcode == "PHASE") {
          std::string id, label, extra;
          if (!(fields >> id >> label) || (fields >> extra))
            throw std::runtime_error("PHASE requires an integer ID and one label token");
          int value;
          const auto parsed = std::from_chars(id.data(), id.data() + id.size(), value);
          if (parsed.ec != std::errc{} || parsed.ptr != id.data() + id.size() ||
              value != static_cast<int>(m_phases.size()))
            throw std::runtime_error("PHASE IDs must be consecutive integers starting at 0");
          m_phases.emplace_back();
          s_phase_ids.push_back(value);
          chain_indices.clear();
          chain_selected = false;
          continue;
        }
        std::vector<int> values;
        std::string token;
        while (fields >> token) {
          int value;
          const auto parsed = std::from_chars(token.data(), token.data() + token.size(), value);
          if (parsed.ec != std::errc{} || parsed.ptr != token.data() + token.size())
            throw std::runtime_error("expected an in-range integer");
          values.push_back(value);
        }
        if (m_phased && m_phases.empty())
          throw std::runtime_error("PUD_TRACE 3 records require a preceding PHASE");
        if (m_phased && opcode == "HOST") {
          if (values.size() != 1 || values[0] < 0)
            throw std::runtime_error("HOST requires one nonnegative integer cycle count");
          if (m_phases.back().has_host) throw std::runtime_error("HOST appears more than once in a PHASE");
          m_phases.back().has_host = true;
          m_phases.back().host_cycles = values[0];
          continue;
        }
        if (opcode == "CHAIN") {
          if (values.size() != 1 || values[0] < 0)
            throw std::runtime_error("CHAIN requires one nonnegative integer ID");
          auto [entry, inserted] = chain_indices.emplace(values[0], m_chains.size());
          if (inserted) {
            m_chains.emplace_back();
            if (m_phased) m_phases.back().chains.push_back(entry->second);
          }
          chain_index = entry->second;
          chain_selected = true;
          continue;
        }
        auto row = [&](int id) {
          return PuD::ExternalRow{{values.begin(), values.begin() + depth}, id};
        };
        if (m_phased && (opcode == "WR" || opcode == "RD")) {
          if (!chain_selected) throw std::runtime_error("physical request requires CHAIN selection");
          if (values.size() != depth + 3)
            throw std::runtime_error("WR/RD requires integer context, row, first burst and count");
          m_chains[chain_index].records.push_back(
              burst_record(*resolver, row(values[depth]), values[depth+1], values[depth+2],
                           opcode == "WR" ? Request::Type::Write : Request::Type::Read, chain_index));
          continue;
        }
        auto type = types.find(opcode);
        if (type == types.end()) throw std::runtime_error("unknown physical opcode");
        if (!chain_selected) throw std::runtime_error("physical request requires CHAIN selection");
        if (m_phased && is_movement_request_type(type->second))
          throw std::runtime_error("PUD_TRACE 3 does not accept LC-MOV or GB-MOV");
        // Version 3 compute lines carry the subarray-set size k after the mats.
        const size_t fixed = m_phased ? 3 : 2;
        if (values.size() < depth + fixed + 1)
          throw std::runtime_error(m_phased ? "expected integer context, mat endpoints, subarray count and operands"
                                            : "expected integer context, mat endpoints and operands");
        const int first = values[depth], last = values[depth+1];
        std::vector<PuD::PairedOperand> operands;
        if (is_movement_request_type(type->second)) {
          if (values.size() != depth + 6) throw std::runtime_error("movement requires two row/group operands");
          const PuD::MatRange src = type->second == Request::Type::GBMOV
                                      ? PuD::MatRange{first, first} : PuD::MatRange{first, last};
          const PuD::MatRange dst = type->second == Request::Type::GBMOV
                                      ? PuD::MatRange{last, last} : src;
          operands.push_back(resolver->pair(resolver->group_footprint(
              row(values[depth+2]), src, PuD::Group{values[depth+3]})));
          operands.push_back(resolver->pair(resolver->group_footprint(
              row(values[depth+4]), dst, PuD::Group{values[depth+5]})));
        } else if (!m_phased) {
          for (size_t i = depth + 2; i < values.size(); ++i)
            operands.push_back(resolver->pair(
                resolver->compute_footprint(row(values[i]), PuD::MatRange{first, last})));
        } else {
          const int subarray_count = values[depth+2];
          for (size_t i = depth + fixed; i < values.size(); ++i)
            operands.push_back(resolver->pair(
                resolver->compute_footprint(row(values[i]), PuD::MatRange{first, last}, subarray_count)));
        }
        Request request(resolver, std::move(operands), type->second);
        validate_pud_operand_count(request);
        request.size_bytes = is_movement_request_type(request.type_id)
                                 ? Request::kMovementSizeBytesNotApplicable : memory->get_tx_bytes();
        request.source_id = 0;
        request.callback = [this, chain_index](Request& completed) {
          ++s_completed;
          s_completed_occurrences += std::count_if(
              completed.occurrence_issue_history.begin(), completed.occurrence_issue_history.end(),
              [](Clk_t clock) { return clock != Request::kOccurrenceNotIssued; });
          --m_inflight;
          auto& chain = m_chains[chain_index];
          if (chain.checkpoint_request) {
            if (chain.next + 1 == chain.checkpoint_request)
              record_cycle(s_checkpoint_complete[chain.latency_index], m_clk);
            if (chain.next + 1 == chain.records.size())
              record_cycle(s_final_complete[chain.latency_index], m_clk);
          }
          ++chain.next;
          if (chain.next < chain.records.size()) m_ready.push_back(chain_index);
        };
        const size_t channel = request.operands.front().at(0);
        m_chains[chain_index].records.push_back(Record{std::move(request), channel});
      } catch (const std::exception& error) {
        throw std::runtime_error("PuDTrace line " + std::to_string(line_number) + ": " + error.what());
      }
    }
    for (size_t i = 0; i < m_latency_chain_ids.size(); ++i) {
      const auto entry = chain_indices.find(m_latency_chain_ids[i]);
      if (entry == chain_indices.end())
        throw std::runtime_error("PuDTrace latency checkpoint names an unknown chain");
      auto& chain = m_chains[entry->second];
      const int checkpoint = m_latency_checkpoint_requests[i];
      if (checkpoint <= 0 || static_cast<size_t>(checkpoint) > chain.records.size())
        throw std::runtime_error("PuDTrace latency checkpoint is outside the chain");
      if (chain.checkpoint_request)
        throw std::runtime_error("PuDTrace duplicate latency chain ID");
      chain.checkpoint_request = checkpoint;
      chain.latency_index = i;
    }
    if (m_phased) {
      m_stats.add("phase_ids", s_phase_ids);
      s_phase_start.assign(m_phases.size(), -1);
      s_phase_end.assign(m_phases.size(), -1);
      m_stats.add("phase_start_cycles", s_phase_start);
      m_stats.add("phase_end_cycles", s_phase_end);
      m_stats.add("host_reads_completed", s_host_reads_completed);
      m_stats.add("host_writes_completed", s_host_writes_completed);
      return;  // Phase 0 releases its chains on the first tick (cycle 0).
    }
    for (size_t i = 0; i < m_chains.size(); ++i) {
      if (!m_chains[i].records.empty()) m_ready.push_back(i);
    }
  }

  void tick() override {
    // Simulation submits before ticking memory. With equal ratios, acceptance
    // sees cycle m_clk-1; the following memory tick's callbacks see m_clk.
    // Advance even while waiting for callbacks; simulation starts at cycle 0.
    ++m_clk;
    // Sends below are accepted at memory cycle m_clk - 1 (see above).
    if (m_phased) advance_phases(m_clk - 1);
    if (m_ready.empty()) return;
    // Bounded scan in the existing ready order. A rejected send also consumes
    // this Channel's budget; callbacks cannot add work to the current scan.
    std::vector<bool> attempted(m_channels, false);
    const size_t ready_count = m_ready.size();
    size_t attempts = 0;
    std::deque<size_t> deferred;
    for (size_t scanned = 0; scanned < ready_count && attempts < m_channels; ++scanned) {
      const size_t index = m_ready.front();
      m_ready.pop_front();
      auto& chain = m_chains[index];
      auto& record = chain.records[chain.next];
      const size_t channel = record.channel;
      if (attempted.at(channel)) {
        deferred.push_back(index);
        continue;
      }
      attempted[channel] = true;
      ++attempts;
      if (!record.bursts.empty()) {
        send_burst(index, record);
        continue;
      }
      const size_t request_index = chain.next;
      ++m_inflight;
      if (m_memory_system->send(record.request)) {
        if (chain.checkpoint_request && request_index == 0)
          record_cycle(s_first_submit[chain.latency_index], m_clk - 1);
        ++s_submitted;
        s_peak_inflight = std::max(s_peak_inflight, m_inflight);
      } else {
        --m_inflight;
        m_ready.push_back(index);
      }
    }
    // Unattempted peers keep their place ahead of retries/callback arrivals.
    // Re-appending them during the scan would put a rejected head back ahead
    // of its same-controller peers on every tick and could starve those peers.
    m_ready.insert(m_ready.begin(), deferred.begin(), deferred.end());
  }

  bool is_finished() override {
    return m_ready.empty() && m_inflight == 0 && (!m_phased || m_phase == m_phases.size());
  }

 private:
  // A WR/RD record: one ordinary Request per burst of (ctx, row), addressed
  // by the physical byte of the burst's first cell, aligned to burst_bytes.
  Record burst_record(const PuD::LocationResolver& resolver, const PuD::ExternalRow& row,
                      int first_burst, int count, int type, size_t chain_index) {
    if (count <= 0) throw std::runtime_error("WR/RD requires a positive burst count");
    if (first_burst < 0 || first_burst > resolver.groups() - count)
      throw std::runtime_error("WR/RD burst range exceeds the row");
    Record record;
    record.channel = row.bank.at(0);
    record.host_type = type;
    const int burst_bytes = resolver.burst_bytes();
    for (int burst = first_burst; burst < first_burst + count; ++burst) {
      const PuD::ExternalLocation location{row, PuD::BurstColumn{burst}};
      const auto region = resolver.burst_footprint(location);
      Addr_t byte = resolver.inverse(resolver.cell_at(region, 0)).byte;
      byte -= byte % burst_bytes;
      if (!(resolver.resolve(PuD::PhysicalBit{byte, 0}).external == location))
        throw std::logic_error("WR/RD burst address does not map back to its burst");
      record.bursts.push_back(byte);
    }
    record.request.callback = [this, chain_index](Request& completed) {
      --m_inflight;
      if (completed.type_id == Request::Type::Read) ++s_host_reads_completed;
      else ++s_host_writes_completed;
      auto& chain = m_chains[chain_index];
      auto& current = chain.records[chain.next];
      if (++current.completed < current.bursts.size()) return;
      ++chain.next;
      if (chain.next < chain.records.size()) m_ready.push_back(chain_index);
    };
    return record;
  }

  // Burst Requests of one record may all be outstanding together; the chain
  // stays ready until every burst is accepted and moves on when all complete.
  void send_burst(size_t index, Record& record) {
    Request request(record.bursts[record.sent], record.host_type);
    request.size_bytes = m_tx_bytes;
    request.source_id = 0;
    request.callback = record.request.callback;
    ++m_inflight;
    ++record.sent;
    // A coalesced write may complete synchronously inside send().
    if (m_memory_system->send(request)) {
      s_peak_inflight = std::max(s_peak_inflight, m_inflight);
      if (record.sent < record.bursts.size()) m_ready.push_back(index);
    } else {
      // A rejected burst keeps its chain's turn (front of the ready order), so
      // chains alternate per accepted burst. Re-appending it would phase-lock
      // the retry rotation to the controller's service period and starve
      // peers (e.g. two Banks: one chain wins every freed queue slot).
      --record.sent;
      --m_inflight;
      m_ready.push_front(index);
    }
  }

  // Phase p+1 starts at the cycle phase p ends; a phase ends when all its
  // chains completed and at least HOST cycles elapsed since its start.
  void advance_phases(Clk_t now) {
    while (m_phase < m_phases.size()) {
      auto& phase = m_phases[m_phase];
      if (!m_phase_started) {
        m_phase_started = true;
        s_phase_start[m_phase] = now;
        for (size_t chain : phase.chains)
          if (!m_chains[chain].records.empty()) m_ready.push_back(chain);
      }
      if (!m_ready.empty() || m_inflight != 0 || now < s_phase_start[m_phase] + phase.host_cycles) return;
      s_phase_end[m_phase] = now;
      ++m_phase;
      m_phase_started = false;
    }
  }

  static void record_cycle(Clk_t& timestamp, Clk_t cycle) {
    if (timestamp != -1) throw std::logic_error("PuDTrace duplicate latency timestamp");
    timestamp = cycle;
  }
};

}  // namespace Ramulator

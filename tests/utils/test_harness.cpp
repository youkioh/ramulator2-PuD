#include <nanobind/nanobind.h>
#include <nanobind/stl/map.h>
#include <nanobind/stl/string.h>
#include <nanobind/stl/vector.h>

#include <fmt/format.h>
#include <memory>
#include <stdexcept>
#include <string>

#include "ramulator/base/factory.h"
#include "ramulator/base/request.h"
#include "ramulator/controller/controller_base.h"
#include "ramulator/controller/pud_sequence.h"
#include "ramulator/controller/pud_request_validation.h"
#include "ramulator/controller/i_controller.h"
#include "ramulator/controller/plugin/controller_validation_hook.h"
#include "ramulator/dram/device.h"
#include "ramulator/dram/dram_spec.h"
#include "ramulator/frontend/i_frontend.h"
#include "ramulator/memory_system/channel_mapper/i_channel_mapper.h"
#include "ramulator/memory_system/i_memory_system.h"
#include "ramulator/memory_system/pud_request_routing.h"
#include "ramulator/python/binding_utils.h"

#include "pud_location_harness.h"

// ---- DeviceUnderTest ----

class DeviceUnderTestCpp {
 public:
  explicit DeviceUnderTestCpp(nb::dict dram_config, int channel_id) {
    ConfigNode cfg = py_to_confignode(dram_config);
    std::string dram_impl = cfg["impl"].as<std::string>();
    m_device.init(DRAMSpec::create(dram_impl, ConfigNode(ConfigNode::Map{{"dram", std::move(cfg)}})));
    m_device.set_channel_id(channel_id);
  }

  std::vector<std::string> level_names() const {
    return spec().level_names;
  }

  std::vector<std::string> command_names() const {
    return spec().command_names;
  }

  std::vector<std::string> state_names() const {
    return spec().state_names;
  }

  nb::dict command_info(const std::string& command_name) const {
    int command = spec().get_command_id(command_name);
    const auto& meta = spec().command_meta[command];

    nb::dict out;
    out["is_opening"] = meta.is_opening;
    out["is_closing"] = meta.is_closing;
    out["is_accessing"] = meta.is_accessing;
    out["is_refreshing"] = meta.is_refreshing;
    switch (spec().bank_targets[command]) {
      case BankTarget::Single:
        out["bank_target"] = "Single";
        break;
      case BankTarget::All:
        out["bank_target"] = "All";
        break;
      case BankTarget::SameBank:
        out["bank_target"] = "SameBank";
        break;
    }
    out["has_action"] = spec().funcs.actions[command] != nullptr;
    out["has_preq"] = spec().funcs.preqs[command] != nullptr;
    out["has_rowhit"] = spec().funcs.rowhits[command] != nullptr;
    out["has_rowopen"] = spec().funcs.rowopens[command] != nullptr;
    return out;
  }

  nb::dict timings() const {
    return timing_map(spec());
  }

  nb::object timing(const std::string& name) const {
    if (name == "tCK_ps") return nb::cast(spec().tick_duration_ps);
    return nb::cast(spec().get_timing_value(name));
  }

  bool supports_controller_sequenced_request(int type_id) const {
    return spec().supports_controller_sequenced_request(type_id);
  }

  bool supports_inherited_pud_requests() const {
    return spec().supports_inherited_pud_requests();
  }
  bool supports_compute_requests() const {
    return spec().supports_compute_requests();
  }

  bool supports_movement_requests() const {
    return spec().supports_movement_requests();
  }

  bool supports_hffs_per_mat_config() const {
    return spec().supports_hffs_per_mat;
  }

  int hffs_per_mat() const {
    return spec().hffs_per_mat.value_or(-1);
  }

  nb::dict bank_info(const AddrVec_t& addr_vec) const {
    validate_addr_vec_size(spec(), addr_vec);
    int bank_id = m_device.get_flat_bank_id(addr_vec);
    if (bank_id < 0 || bank_id >= static_cast<int>(m_device.m_bank_nodes.size())) {
      throw std::runtime_error("bank_info address does not identify a valid Bank");
    }

    const auto* bank = m_device.m_bank_nodes[bank_id];
    std::map<int, std::string> row_state;
    for (const auto& [row, state] : bank->m_row_state) {
      row_state[row] = spec().state_names[state];
    }

    nb::dict out;
    out["state"] = spec().state_names[bank->m_state];
    out["row_state"] = row_state;
    return out;
  }

  nb::dict probe(const std::string& command_name, const AddrVec_t& addr_vec, Clk_t clk) {
    validate_addr_vec_size(spec(), addr_vec);
    int cmd = spec().get_command_id(command_name);

    int preq = m_device.get_preq_command(cmd, addr_vec, clk);
    bool timing_ok = m_device.check_timing(cmd, addr_vec, clk);
    bool ready = (preq == cmd) && timing_ok;

    bool row_hit = false;
    bool row_open = false;
    if (can_query_bank_local_state(cmd, addr_vec)) {
      row_hit = m_device.check_rowbuffer_hit(cmd, addr_vec, clk);
      row_open = m_device.check_node_open(cmd, addr_vec, clk);
    }

    nb::dict out;
    out["preq"] = spec().command_names[preq];
    out["timing_OK"] = timing_ok;
    out["ready"] = ready;
    out["row_hit"] = row_hit;
    out["row_open"] = row_open;
    return out;
  }

  void issue(const std::string& command_name, const AddrVec_t& addr_vec, Clk_t clk) {
    validate_addr_vec_size(spec(), addr_vec);
    int cmd = spec().get_command_id(command_name);

    int preq = m_device.get_preq_command(cmd, addr_vec, clk);
    if (preq != cmd) {
      throw std::runtime_error("Cannot issue command '" + command_name + "' at clk=" + std::to_string(clk) +
                               ": prerequisite is '" + spec().command_names[preq] + "'");
    }

    if (!m_device.check_timing(cmd, addr_vec, clk)) {
      throw std::runtime_error("Cannot issue command '" + command_name + "' at clk=" + std::to_string(clk) +
                               ": timing not ready");
    }

    m_device.issue_command(cmd, addr_vec, clk);
  }

 private:
  DRAMDevice m_device;

  const DRAMSpec& spec() const {
    return *m_device.m_spec;
  }

  bool can_query_bank_local_state(int command, const AddrVec_t& addr_vec) const {
    if (!spec().has_level("Bank") || spec().bank_targets[command] != BankTarget::Single) {
      return false;
    }
    int bank_level = spec().get_level_id("Bank");
    for (int lvl = 0; lvl <= bank_level; lvl++) {
      if (addr_vec[lvl] < 0) {
        return false;
      }
    }
    return true;
  }
};

// ---- ControllerUnderTest harness ----

class HarnessFrontEnd final : public IFrontEnd, public Implementation {
 public:
  explicit HarnessFrontEnd(int num_cores)
      : Implementation(ConfigNode(ConfigNode::Map{}), IFrontEnd::get_name(), "HarnessFrontEnd", nullptr),
        m_num_cores(num_cores) {
    IFrontEnd::m_impl = this;
  }

  void init() override {}
  void setup(IFrontEnd* frontend, IMemorySystem* memory_system) override {}
  void tick() override {}
  bool is_finished() override { return false; }
  int get_num_cores() override { return m_num_cores; }

 protected:
  std::string get_name() const override { return "HarnessFrontEnd"; }
  std::string get_ifce_name() const override { return IFrontEnd::get_name(); }

 private:
  int m_num_cores = 1;
};

class HarnessMemorySystem final : public IMemorySystem, public Implementation {
 public:
  explicit HarnessMemorySystem(ConfigNode controller_config)
      : Implementation(ConfigNode(ConfigNode::Map{}), IMemorySystem::get_name(), "HarnessMemorySystem", nullptr) {
    IMemorySystem::m_impl = this;

    ConfigNode wrapped = wrap_interface_config(IController::get_name(), std::move(controller_config));
    Implementation* controller_impl = Factory::create_implementation(IController::get_name(), wrapped, this);
    add_child(controller_impl);

    m_controller = dynamic_cast<IController*>(controller_impl);
    if (!m_controller) {
      throw std::runtime_error("HarnessMemorySystem failed to create a controller");
    }
    controller_impl->set_id("Channel 0");
    m_controller->m_channel_id = 0;
    m_controller->m_clock_ratio = 1;

    gather_components();
  }

  void init() override {}
  void setup(IFrontEnd* frontend, IMemorySystem* memory_system) override {}

  bool send(Request& req) override {
    if (is_pud_request_type(req.type_id)) {
      int channel = validate_pud_routing(req, 1);
      if (channel != 0) {
        throw std::runtime_error("HarnessMemorySystem only owns channel 0");
      }
      return m_controller->send(req);
    }
    if (req.intra_channel_addr < 0) {
      req.intra_channel_addr = req.addr;
    }
    return m_controller->send(req);
  }

  void tick() override {
    m_controller->tick();
  }

  int get_clock_ratio() override { return m_controller->m_clock_ratio; }
  float get_tCK() override { return m_controller->get_tCK(); }
  int get_tx_bytes() override { return m_controller->get_tx_bytes(); }

  IController* controller() const { return m_controller; }

  template <typename T>
  T* find_component() const {
    for (auto* component : m_components) {
      if (auto* typed = dynamic_cast<T*>(component)) {
        return typed;
      }
    }
    return nullptr;
  }

 protected:
  std::string get_name() const override { return "HarnessMemorySystem"; }
  std::string get_ifce_name() const override { return IMemorySystem::get_name(); }

 private:
  IController* m_controller = nullptr;
};

// Test-only controller used to observe which GenericDRAMSystem channel receives
// a request without exposing the production controller list.
class RoutingControllerStub final : public IController, public Implementation {
  RAMULATOR_REGISTER_IMPLEMENTATION(IController, RoutingControllerStub, "RoutingControllerStub");

 public:
  inline static int last_receiver = -1;
  inline static Request last_request{};
  inline static bool reject_next = false;

  static void reset(bool reject_first = false) {
    last_receiver = -1;
    last_request = Request{};
    reject_next = reject_first;
  }

  void init() override {}
  bool send(Request& req) override {
    if (reject_next) {
      reject_next = false;
      return false;
    }
    last_receiver = m_channel_id;
    last_request = req;
    return true;
  }
  bool priority_send(Request& req) override { return send(req); }
  void tick() override {}
  int get_tx_bytes() const override { return 64; }
  int get_num_levels() const override { return 0; }
  float get_tCK() const override { return 1.0f; }
  bool supports_movement_requests() const override { return true; }
};

class PuDRoutingSystemUnderTestCpp {
 public:
  explicit PuDRoutingSystemUnderTestCpp(int num_channels)
      : m_frontend(std::make_unique<HarnessFrontEnd>(1)) {
    if (num_channels <= 0) {
      throw std::runtime_error("PuDRoutingSystemUnderTest requires at least one channel");
    }

    ConfigNode::Seq controllers;
    for (int channel = 0; channel < num_channels; channel++) {
      controllers.emplace_back(ConfigNode::Map{{"impl", "RoutingControllerStub"}});
    }
    ConfigNode system_config(ConfigNode::Map{
        {"impl", "GenericDRAM"},
        {"clock_ratio", 1},
        {"channel_mapper", ConfigNode::Map{{"impl", "PassThroughChannelMapper"}}},
        {"controllers", std::move(controllers)},
    });
    ConfigNode wrapped = wrap_interface_config(IMemorySystem::get_name(), std::move(system_config));
    m_memory_system = Factory::create_memory_system(wrapped);
    m_memory_system_impl.reset(dynamic_cast<Implementation*>(m_memory_system));
    if (!m_memory_system_impl) {
      throw std::runtime_error("PuDRoutingSystemUnderTest failed to create GenericDRAMSystem");
    }

    m_frontend->connect_memory_system(m_memory_system);
    m_memory_system->connect_frontend(m_frontend.get());
  }

  nb::dict send_pud_request(
      int type_id, const std::vector<AddrVec_t>& operands, int size_bytes = 64) {
    RoutingControllerStub::reset();
    Request req(operands, type_id);
    req.size_bytes = size_bytes;
    if (!m_memory_system->send(req)) {
      throw std::runtime_error("GenericDRAMSystem failed to route PuD request");
    }

    nb::dict out;
    out["receiver"] = RoutingControllerStub::last_receiver;
    out["operands"] = RoutingControllerStub::last_request.operands;
    return out;
  }

  nb::dict send_regular_request(int type_id, const AddrVec_t& addr_vec, int size_bytes) {
    RoutingControllerStub::reset();
    Request req(addr_vec, type_id);
    req.addr = 0;
    req.size_bytes = size_bytes;
    if (!m_memory_system->send(req)) {
      throw std::runtime_error("GenericDRAMSystem failed to route regular request");
    }

    nb::dict out;
    out["receiver"] = RoutingControllerStub::last_receiver;
    out["size_bytes"] = RoutingControllerStub::last_request.size_bytes;
    return out;
  }

  nb::dict send_movement_request(
      int type_id,
      const std::vector<AddrVec_t>& operands,
      const std::string& metadata_kind,
      int first_mat,
      int second_mat,
      int size_bytes = Request::kMovementSizeBytesNotApplicable,
      bool retry_once = false) {
    RoutingControllerStub::reset(retry_once);
    Request req(operands, type_id);
    req.size_bytes = size_bytes;
    if (metadata_kind == "LC") {
      req.movement = Request::LCMovementMetadata{{first_mat, second_mat}};
    } else if (metadata_kind == "GB") {
      req.movement = Request::GBMovementMetadata{first_mat, second_mat};
    } else if (!metadata_kind.empty()) {
      throw std::runtime_error("Unknown movement metadata kind " + metadata_kind);
    }

    bool accepted = m_memory_system->send(req);
    if (!accepted && retry_once) {
      accepted = m_memory_system->send(req);
    }
    if (!accepted) {
      throw std::runtime_error("GenericDRAMSystem failed to route movement request");
    }

    const Request& stored = RoutingControllerStub::last_request;
    nb::dict out;
    out["receiver"] = RoutingControllerStub::last_receiver;
    out["operands"] = stored.operands;
    out["size_bytes"] = stored.size_bytes;
    if (const auto* lc = std::get_if<Request::LCMovementMetadata>(&stored.movement)) {
      out["metadata_kind"] = "LC";
      out["first_mat"] = lc->mats.begin;
      out["second_mat"] = lc->mats.end;
    } else if (const auto* gb = std::get_if<Request::GBMovementMetadata>(&stored.movement)) {
      out["metadata_kind"] = "GB";
      out["first_mat"] = gb->source_mat;
      out["second_mat"] = gb->destination_mat;
    } else {
      out["metadata_kind"] = "";
      out["first_mat"] = -1;
      out["second_mat"] = -1;
    }
    return out;
  }

  nb::dict stats() const {
    return nb::cast<nb::dict>(confignode_to_py(m_memory_system_impl->collect_stats()));
  }

  nb::dict retry_located(Request& req) {
    RoutingControllerStub::reset(true);
    nb::dict out;
    out["first"] = m_memory_system->send(req);
    out["before_retry"] = stats();
    out["second"] = m_memory_system->send(req);
    out["receiver"] = RoutingControllerStub::last_receiver;
    out["same_bundle"] = RoutingControllerStub::last_request.pud_locations == req.pud_locations;
    out["external"] = RoutingControllerStub::last_request.operands;
    return out;
  }

 private:
  std::unique_ptr<HarnessFrontEnd> m_frontend;
  std::unique_ptr<Implementation> m_memory_system_impl;
  IMemorySystem* m_memory_system = nullptr;
};

// ---- ChannelMapperUnderTest harness ----

class ChannelMapperUnderTestCpp {
 public:
  ChannelMapperUnderTestCpp(nb::dict mapper_config, int num_channels, int tx_offset) {
    ConfigNode cfg = py_to_confignode(mapper_config);
    ConfigNode wrapped = wrap_interface_config(IChannelMapper::get_name(), std::move(cfg));
    Implementation* mapper_impl =
        Factory::create_implementation(IChannelMapper::get_name(), wrapped, nullptr);
    m_impl.reset(mapper_impl);

    m_mapper = dynamic_cast<IChannelMapper*>(mapper_impl);
    if (!m_mapper) {
      throw std::runtime_error("ChannelMapperUnderTest failed to create a channel mapper");
    }

    m_mapper->setup(num_channels, tx_offset);
  }

  nb::dict apply(Addr_t addr, int ingress_id, int source_id) const {
    Request req(addr, Request::Type::Read);
    req.source_id = source_id;
    req.ingress_id = ingress_id;

    m_mapper->apply(req);

    nb::dict out;
    out["addr"] = req.addr;
    out["intra_channel_addr"] = req.intra_channel_addr;
    out["addr_vec"] = req.addr_vec;
    out["channel"] = req.addr_vec.empty() ? -1 : req.addr_vec[0];
    return out;
  }

 private:
  std::unique_ptr<Implementation> m_impl;
  IChannelMapper* m_mapper = nullptr;
};

class ControllerUnderTestCpp {
  friend class Ramulator::PuDConflictUnderTest;
 public:
  inline static constexpr int kHarnessInternalSourceId = -2;

  ControllerUnderTestCpp(nb::dict controller_config, int num_cores, bool install_profile = true)
      : m_frontend(std::make_unique<HarnessFrontEnd>(num_cores)),
        m_memory_system(std::make_unique<HarnessMemorySystem>(
            inject_issued_command_validation_hook(py_to_confignode(controller_config)))) {
    m_frontend->connect_memory_system(m_memory_system.get());
    m_memory_system->connect_frontend(m_frontend.get());

    m_controller = m_memory_system->controller();
    m_controller_base = dynamic_cast<ControllerBase*>(m_controller);
    if (!m_controller_base) {
      throw std::runtime_error("ControllerUnderTest requires a ControllerBase-derived controller");
    }

    if (install_profile && spec().supports_movement_requests() && !m_controller->location_resolver()) {
      auto profile = PuD::PlacementProfile::mimdram_ddr4_8gb_x8_v1();
      // Fixture-only rank variants; the public physical profile is unchanged.
      profile.rank_counts = {spec().organization.level_sizes[spec().get_level_id("Rank")]};
      // This harness submits explicit vectors through PassThroughAddrMapper;
      // install the fixture resolver directly, without claiming mapper support.
      m_controller_base->m_location_resolver = std::make_shared<PuD::LocationResolver>(
          std::move(profile), spec(), PuD::MappingContext{"physical", 1, "CacheLineInterleave",
          "RoBaRaCoCh", false, 0});
    }

    m_validation_hook = m_memory_system->find_component<IControllerValidationHook>();
    if (!m_validation_hook) {
      throw std::runtime_error("ControllerUnderTest could not find IssuedCommandValidationHook");
    }
  }

  std::vector<std::string> level_names() const { return spec().level_names; }
  std::vector<std::string> command_names() const { return spec().command_names; }
  nb::dict timings() const { return timing_map(spec()); }

  AddrVec_t map_address(Addr_t intra_channel_address) const {
    Request req(intra_channel_address, Request::Type::Read);
    req.intra_channel_addr = intra_channel_address;
    m_controller_base->m_addr_mapper->apply(req);
    req.addr_vec[0] = 0;  // This harness owns controller/channel 0.
    return req.addr_vec;
  }

  nb::object timing(const std::string& name) const {
    if (name == "tCK_ps") return nb::cast(spec().tick_duration_ps);
    return nb::cast(spec().get_timing_value(name));
  }

  nb::dict probe_command_timing(
      int type_id, const std::string& command_name,
      const AddrVec_t& addr_vec) const {
    validate_addr_vec_size(spec(), addr_vec);
    Request req(addr_vec, type_id);
    req.command = spec().get_command_id(command_name);
    req.final_command = req.command;

    nb::dict out;
    out["clk"] = m_controller_base->m_clk;
    out["device_ready"] = m_controller_base->check_timing(req.command, req.addr_vec);
    out["request_ready"] = m_controller_base->check_request_timing(req);
    return out;
  }

  nb::dict probe_movement_timing(
      int type_id, const std::vector<AddrVec_t>& operands,
      size_t occurrence_index,
      const std::vector<Clk_t>& occurrence_issue_history) const {
    if (!is_movement_request_type(type_id)) {
      throw std::runtime_error("Movement timing probe requires LC-MOV or GB-MOV");
    }
    for (const auto& operand : operands) {
      validate_concrete_addr_vec(operand);
    }

    Request req(operands, type_id);
    req.occurrence_index = occurrence_index;
    req.occurrence_issue_history = occurrence_issue_history;
    const auto occurrence = describe_pud_occurrence(req, occurrence_index, spec());
    req.addr_vec = req.operands[occurrence.operand_index];
    req.command = occurrence.command;
    req.final_command = occurrence.command;

    const size_t cursor_before = req.occurrence_index;
    const auto history_before = req.occurrence_issue_history;
    const auto local_constraints = make_movement_timing_constraints(spec());
    const bool local_ready = check_pud_occurrence_timing(
        req, m_controller_base->m_clk, local_constraints);
    const bool device_ready =
        m_controller_base->check_timing(req.command, req.addr_vec);
    const bool request_ready = m_controller_base->check_request_timing(req);

    nb::dict out;
    out["clk"] = m_controller_base->m_clk;
    out["command"] = spec().command_names[req.command];
    out["local_ready"] = local_ready;
    out["device_ready"] = device_ready;
    out["request_ready"] = request_ready;
    out["cursor_before"] = cursor_before;
    out["cursor_after"] = req.occurrence_index;
    out["history_before"] = history_before;
    out["history_after"] = req.occurrence_issue_history;
    return out;
  }

  bool probe_final_issue_validation(
      int type_id, const std::string& command_name,
      const std::string& final_command_name,
      const AddrVec_t& addr_vec) const {
    validate_addr_vec_size(spec(), addr_vec);
    Request req(addr_vec, type_id);
    req.command = spec().get_command_id(command_name);
    req.final_command = spec().get_command_id(final_command_name);
    return m_controller_base->validate_request_for_issue(req);
  }

  void send_request(int type_id, const AddrVec_t& addr_vec, int source_id) {
    validate_concrete_addr_vec(addr_vec);
    Request req(addr_vec, type_id);
    req.addr = synthesize_addr(addr_vec);
    req.intra_channel_addr = req.addr;
    req.source_id = source_id;

    bool read_like = is_read_like_request(type_id);
    if (read_like) {
      m_read_completions_pending++;
      req.callback = [this](Request& completed) {
        if (m_read_completions_pending == 0) {
          throw std::runtime_error("ControllerUnderTest read completion accounting underflow");
        }
        m_read_completions_pending--;
        record_completion(completed);
      };
    }

    if (!m_controller->send(req)) {
      if (read_like) {
        m_read_completions_pending--;
      }
      throw std::runtime_error("ControllerUnderTest failed to enqueue request");
    }

    bool was_forwarded = read_like && req.depart != -1;
    if (!was_forwarded) {
      m_command_outstanding++;
    }
  }

  // A WRITE whose completion callback is recorded with the controller clock
  // at which it runs (depart := that clock), for write-completion tests.
  void send_tracked_write(const AddrVec_t& addr_vec, int source_id) {
    validate_concrete_addr_vec(addr_vec);
    Request req(addr_vec, Request::Type::Write);
    req.addr = synthesize_addr(addr_vec);
    req.intra_channel_addr = req.addr;
    req.source_id = source_id;
    m_write_completions_pending++;
    req.callback = [this](Request& completed) {
      if (m_write_completions_pending == 0) {
        throw std::runtime_error("ControllerUnderTest write completion accounting underflow");
      }
      m_write_completions_pending--;
      Request observed = completed;
      observed.depart = m_controller_base->m_clk;
      record_completion(observed);
    };
    if (!m_controller->send(req)) {
      m_write_completions_pending--;
      throw std::runtime_error("ControllerUnderTest failed to enqueue request");
    }
    m_command_outstanding++;
  }

  void send_read_with_reentrant_forwarded_read(
      const AddrVec_t& addr_vec,
      int source_id,
      const AddrVec_t& forwarded_addr_vec,
      int forwarded_source_id) {
    validate_concrete_addr_vec(addr_vec);
    validate_concrete_addr_vec(forwarded_addr_vec);

    Request req(addr_vec, Request::Type::Read);
    req.addr = synthesize_addr(addr_vec);
    req.intra_channel_addr = req.addr;
    req.source_id = source_id;
    m_read_completions_pending++;
    req.callback = [this, forwarded_addr_vec, forwarded_source_id](Request& completed) {
      if (m_read_completions_pending == 0) {
        throw std::runtime_error("ControllerUnderTest read completion accounting underflow");
      }
      m_read_completions_pending--;
      record_completion(completed);

      Request forwarded(forwarded_addr_vec, Request::Type::Read);
      forwarded.addr = synthesize_addr(forwarded_addr_vec);
      forwarded.intra_channel_addr = forwarded.addr;
      forwarded.source_id = forwarded_source_id;
      m_read_completions_pending++;
      forwarded.callback = [this](Request& forwarded_completed) {
        if (m_read_completions_pending == 0) {
          throw std::runtime_error("ControllerUnderTest read completion accounting underflow");
        }
        m_read_completions_pending--;
        record_completion(forwarded_completed);
      };

      if (!m_memory_system->send(forwarded)) {
        m_read_completions_pending--;
        throw std::runtime_error("ControllerUnderTest failed to enqueue reentrant forwarded read");
      }
      if (forwarded.depart == -1) {
        throw std::runtime_error("ControllerUnderTest reentrant read was not write-forwarded");
      }
    };

    if (!m_controller->send(req)) {
      m_read_completions_pending--;
      throw std::runtime_error("ControllerUnderTest failed to enqueue reentrant-callback read");
    }
    if (req.depart == -1) {
      m_command_outstanding++;
    }
  }

  nb::dict send_pud_request(int type_id, const std::vector<AddrVec_t>& operands, int source_id) {
    nb::dict out = try_send_pud_request(type_id, operands, source_id);
    if (!nb::cast<bool>(out["accepted"])) {
      throw std::runtime_error("ControllerUnderTest failed to enqueue PuD request");
    }
    return out;
  }

  nb::dict try_send_pud_request(
      int type_id, const std::vector<AddrVec_t>& operands, int source_id) {
    Request req(operands, type_id);
    req.size_bytes = m_controller->get_tx_bytes();
    req.source_id = source_id;
    m_pud_completions_pending++;
    req.callback = [this](Request& completed) {
      if (m_pud_completions_pending == 0) {
        throw std::runtime_error("ControllerUnderTest PuD completion accounting underflow");
      }
      m_pud_completions_pending--;
      record_completion(completed);
    };

    size_t before = m_controller_base->pending_pud_requests().size();
    if (!m_memory_system->send(req)) {
      m_pud_completions_pending--;
      nb::dict out;
      out["accepted"] = false;
      out["type_id"] = req.type_id;
      out["operands"] = req.operands;
      out["addr_vec"] = req.addr_vec;
      out["source_id"] = req.source_id;
      out["arrive"] = req.arrive;
      return out;
    }
    const auto& pending = m_controller_base->pending_pud_requests();
    if (pending.size() != before + 1) {
      throw std::runtime_error("ControllerUnderTest PuD request was not preserved by the controller");
    }
    const Request& stored = pending.buffer.back();
    m_command_outstanding++;

    nb::dict out;
    out["accepted"] = true;
    out["type_id"] = stored.type_id;
    out["operands"] = stored.operands;
    out["addr_vec"] = stored.addr_vec;
    out["source_id"] = stored.source_id;
    out["arrive"] = stored.arrive;
    return out;
  }

  Request located_movement(int type, const std::vector<AddrVec_t>& operands,
                           int first, int second) const {
    const auto resolver = m_controller->location_resolver();
    std::vector<PuD::PairedOperand> paired;
    for (size_t i = 0; i < operands.size(); ++i) {
      const auto& a = operands[i];
      const PuD::MatRange mats = type == Request::Type::LCMOV ? PuD::MatRange{first, second} :
          PuD::MatRange{i == 0 ? first : second, i == 0 ? first : second};
      paired.push_back(resolver->pair(resolver->group_footprint(
          {{a.at(0), a.at(1), a.at(2), a.at(3)}, a.at(4)}, mats, PuD::Group{a.at(5)})));
    }
    return Request(resolver, std::move(paired), type);
  }

  nb::dict try_send_movement_request_for_testing(
      int type_id, const std::vector<AddrVec_t>& operands,
      int first_mat, int second_mat, int source_id) {
    if (!is_movement_request_type(type_id)) {
      throw std::runtime_error("Movement execution test seam requires LC-MOV or GB-MOV");
    }

    Request req = located_movement(type_id, operands, first_mat, second_mat);
    req.size_bytes = Request::kMovementSizeBytesNotApplicable;
    req.source_id = source_id;
    m_pud_completions_pending++;
    req.callback = [this](Request& completed) {
      if (m_pud_completions_pending == 0) {
        throw std::runtime_error("ControllerUnderTest PuD completion accounting underflow");
      }
      if (m_command_outstanding == 0) {
        throw std::runtime_error("ControllerUnderTest movement command accounting underflow");
      }
      m_pud_completions_pending--;
      m_command_outstanding--;
      record_completion(completed);
    };
    if (!m_controller->send(req)) {
      m_pud_completions_pending--;
      nb::dict out;
      out["accepted"] = false;
      out["arrive"] = req.arrive;
      return out;
    }
    m_command_outstanding++;
    nb::dict out;
    out["accepted"] = true;
    out["arrive"] = req.arrive;
    return out;
  }

  void send_movement_request_for_testing(
      int type_id, const std::vector<AddrVec_t>& operands,
      int first_mat, int second_mat, int source_id) {
    nb::dict out = try_send_movement_request_for_testing(
        type_id, operands, first_mat, second_mat, source_id);
    if (!nb::cast<bool>(out["accepted"])) {
      throw std::runtime_error("ControllerUnderTest failed to enqueue movement request");
    }
  }

  void send_movement_with_reentrant_forwarded_read(
      int type_id, const std::vector<AddrVec_t>& operands,
      int first_mat, int second_mat, int source_id,
      const AddrVec_t& forwarded_addr_vec, int forwarded_source_id) {
    if (!is_movement_request_type(type_id)) {
      throw std::runtime_error("Movement execution test seam requires LC-MOV or GB-MOV");
    }
    validate_concrete_addr_vec(forwarded_addr_vec);

    Request req = located_movement(type_id, operands, first_mat, second_mat);
    req.size_bytes = Request::kMovementSizeBytesNotApplicable;
    req.source_id = source_id;
    m_pud_completions_pending++;
    req.callback = [this, forwarded_addr_vec, forwarded_source_id](Request& completed) {
      if (m_pud_completions_pending == 0) {
        throw std::runtime_error("ControllerUnderTest PuD completion accounting underflow");
      }
      if (m_command_outstanding == 0) {
        throw std::runtime_error("ControllerUnderTest movement command accounting underflow");
      }
      m_pud_completions_pending--;
      m_command_outstanding--;
      record_completion(completed);

      Request forwarded(forwarded_addr_vec, Request::Type::Read);
      forwarded.addr = synthesize_addr(forwarded_addr_vec);
      forwarded.intra_channel_addr = forwarded.addr;
      forwarded.source_id = forwarded_source_id;
      m_read_completions_pending++;
      forwarded.callback = [this](Request& forwarded_completed) {
        if (m_read_completions_pending == 0) {
          throw std::runtime_error("ControllerUnderTest read completion accounting underflow");
        }
        m_read_completions_pending--;
        record_completion(forwarded_completed);
      };
      if (!m_memory_system->send(forwarded)) {
        m_read_completions_pending--;
        throw std::runtime_error("ControllerUnderTest failed to enqueue reentrant forwarded read");
      }
      if (forwarded.depart == -1) {
        throw std::runtime_error("ControllerUnderTest reentrant read was not write-forwarded");
      }
    };
    if (!m_controller->send(req)) {
      m_pud_completions_pending--;
      throw std::runtime_error("ControllerUnderTest failed to enqueue movement request");
    }
    m_command_outstanding++;
  }

  nb::list completions() const {
    nb::list out;
    for (const auto& completed : m_completions) {
      nb::dict item;
      item["type_id"] = completed.type_id;
      item["source_id"] = completed.source_id;
      item["arrive"] = completed.arrive;
      item["depart"] = completed.depart;
      out.append(item);
    }
    return out;
  }

  std::vector<std::vector<Clk_t>> completion_occurrence_histories() const {
    std::vector<std::vector<Clk_t>> out;
    out.reserve(m_completions.size());
    for (const auto& completed : m_completions) {
      out.push_back(completed.occurrence_issue_history);
    }
    return out;
  }

  nb::list completion_callback_stats() const {
    nb::list out;
    for (const auto& stats : m_completion_callback_stats) {
      out.append(nb::cast<nb::dict>(confignode_to_py(stats)));
    }
    return out;
  }

  void priority_send(const std::string& command_name, const AddrVec_t& addr_vec) {
    validate_addr_vec_size(spec(), addr_vec);
    int command = spec().get_command_id(command_name);

    Request req(addr_vec, Request::Cmd, command);
    req.source_id = kHarnessInternalSourceId;
    if (!m_controller->priority_send(req)) {
      throw std::runtime_error("ControllerUnderTest failed to enqueue internal command");
    }
    m_command_outstanding++;
  }

  nb::list tick() {
    m_memory_system->tick();

    nb::list issued;
    for (const auto& rec : m_validation_hook->take_issued_commands_this_tick()) {
      bool pud_final = is_inherited_pud_request_type(rec.type_id) &&
                       rec.command == rec.final_command &&
                       spec().command_names[rec.command] == "PREpb";
      bool tracked_final = pud_final ||
                           (!is_pud_request_type(rec.type_id) &&
                            rec.command == rec.final_command &&
                            (rec.type_id != -1 || rec.source_id == kHarnessInternalSourceId));
      if (tracked_final) {
        if (m_command_outstanding == 0) {
          throw std::runtime_error("ControllerUnderTest command accounting underflow");
        }
        m_command_outstanding--;
      }

      nb::dict item;
      item["clk"] = rec.clk;
      item["command"] = spec().command_names[rec.command];
      item["addr_vec"] = rec.addr_vec;
      item["type_id"] = rec.type_id;
      item["source_id"] = rec.source_id;
      issued.append(item);
    }

    return issued;
  }

  bool is_idle() const {
    return m_command_outstanding == 0 &&
           m_read_completions_pending == 0 &&
           m_write_completions_pending == 0 &&
           m_pud_completions_pending == 0;
  }

  nb::dict stats() {
    if (!m_stats_finalized) {
      m_memory_system->IMemorySystem::finalize();
      m_stats_finalized = true;
    }
    return nb::cast<nb::dict>(confignode_to_py(m_controller->collect_stats()));
  }

  nb::dict sample_stats() {
    m_controller_base->update_stats();
    return nb::cast<nb::dict>(confignode_to_py(m_controller->collect_stats()));
  }

 private:
  std::unique_ptr<HarnessFrontEnd> m_frontend;
  std::unique_ptr<HarnessMemorySystem> m_memory_system;
  IController* m_controller = nullptr;
  ControllerBase* m_controller_base = nullptr;
  IControllerValidationHook* m_validation_hook = nullptr;
  size_t m_command_outstanding = 0;
  size_t m_read_completions_pending = 0;
  size_t m_write_completions_pending = 0;
  size_t m_pud_completions_pending = 0;
  bool m_stats_finalized = false;

  struct CompletionRecord {
    int type_id;
    int source_id;
    Clk_t arrive;
    Clk_t depart;
    std::vector<Clk_t> occurrence_issue_history;
  };
  std::vector<CompletionRecord> m_completions;
  std::vector<ConfigNode> m_completion_callback_stats;

  void record_completion(const Request& req) {
    m_completions.push_back({
        req.type_id,
        req.source_id,
        req.arrive,
        req.depart,
        req.occurrence_issue_history,
    });
    m_completion_callback_stats.push_back(m_controller->collect_stats());
  }

  const DRAMSpec& spec() const {
    return *m_controller_base->m_device.m_spec;
  }

  void validate_concrete_addr_vec(const AddrVec_t& addr_vec) const {
    validate_addr_vec_size(spec(), addr_vec);
    for (int level = 0; level < spec().level_count; level++) {
      if (addr_vec[level] < 0) {
        throw std::runtime_error("ControllerUnderTest.send_request requires a concrete addr_vec");
      }
    }
  }

  bool is_read_like_request(int type_id) const {
    return type_id == Request::Type::Read;
  }

  Addr_t synthesize_addr(const AddrVec_t& addr_vec) const {
    if (const auto resolver = m_controller->location_resolver()) {
      const auto burst = resolver->burst_footprint({
          {{addr_vec.at(0), addr_vec.at(1), addr_vec.at(2), addr_vec.at(3)}, addr_vec.at(4)},
          PuD::BurstColumn{addr_vec.at(5)}});
      return resolver->inverse(resolver->cell_at(burst, 0)).byte;
    }
    Addr_t addr = 0;
    for (int level = 0; level < spec().level_count; level++) {
      int count = spec().organization.level_sizes[level];
      if (count <= 0) {
        throw std::runtime_error(fmt::format(
            "synthesize_addr: level {} has invalid size {}", level, count));
      }
      addr = addr * count + addr_vec[level];
    }
    return addr;
  }
};

// Controlled completion/backpressure for the real PuDTrace frontend. This
// test-only memory endpoint assigns no DRAM timing or GEMV meaning to requests.
class PuDTraceUnderTestCpp final : public IMemorySystem {
 public:
  PuDTraceUnderTestCpp(const std::string& path, LocationResolverUnderTest& resolver,
                      const std::vector<int>& chain_ids, const std::vector<int>& checkpoints)
      : m_resolver(resolver.resolver()) {
    ConfigNode ids(ConfigNode::Seq{}), requests(ConfigNode::Seq{});
    for (int id : chain_ids) ids.push_back(id);
    for (int checkpoint : checkpoints) requests.push_back(checkpoint);
    m_trace.reset(Factory::create_frontend(ConfigNode(ConfigNode::Map{
        {"frontend", ConfigNode::Map{{"impl", "PuDTrace"}, {"clock_ratio", 1}, {"path", path},
                                    {"latency_chain_ids", ids}, {"latency_checkpoint_requests", requests}}}})));
    m_trace->connect_memory_system(this);
  }

  std::shared_ptr<const PuD::LocationResolver> location_resolver() const override { return m_resolver; }
  int get_clock_ratio() override { return 1; }
  int get_tx_bytes() override { return m_resolver->burst_bytes(); }
  void tick() override { m_trace->tick(); }
  bool send(Request& request) override {
    const int channel = request.operands.at(0).at(0);
    for (const auto& attempt : m_attempts)
      if (attempt[0] == channel) throw std::logic_error("more than one send attempt per controller per tick");
    const int row = request.operands.at(0).at(m_resolver->association().bank_levels.size());
    m_attempted = row;
    m_attempts.push_back({channel, row});
    auto [it, inserted] = m_first_attempt.emplace(row, &request);
    if (!inserted && it->second != &request)
      throw std::logic_error("retry replaced the canonical Request");
    const bool accepted = m_accept_channels.empty() ? m_accept : m_accept_channels.at(channel);
    if (accepted && !m_pending.emplace(row, request).second)
      throw std::logic_error("request accepted twice");
    return accepted;
  }
  int step(bool accept) {
    m_accept = accept;
    m_attempted = -1;
    m_attempts.clear();
    m_accept_channels.clear();
    tick();
    return m_attempted;
  }
  std::vector<std::vector<int>> step_channels(const std::vector<bool>& accept) {
    m_accept_channels = accept;
    m_attempts.clear();
    tick();
    return m_attempts;
  }
  void complete(int row, const std::vector<Clk_t>& history) {
    Request request = std::move(m_pending.at(row));
    m_pending.erase(row);
    request.occurrence_issue_history = history;
    request.callback(request);
  }
  bool finished() { return m_trace->is_finished(); }
  nb::dict stats() const { return nb::cast<nb::dict>(confignode_to_py(m_trace->collect_stats())); }

 private:
  std::shared_ptr<const PuD::LocationResolver> m_resolver;
  std::unique_ptr<IFrontEnd> m_trace;
  std::map<int, Request> m_pending;
  std::map<int, const Request*> m_first_attempt;
  bool m_accept = true;
  int m_attempted = -1;
  std::vector<std::vector<int>> m_attempts;
  std::vector<bool> m_accept_channels;
};

// ---- nanobind module ----

#include "pud_request_harness.h"

NB_MODULE(_ramulator_test, m) {
  m.doc() = "Ramulator2 test harness bindings";
  bind_pud_location_harness(m);
  bind_pud_request_harness(m);

  nb::class_<PuDTraceUnderTestCpp>(m, "_PuDTraceUnderTest")
      .def(nb::init<const std::string&, LocationResolverUnderTest&, const std::vector<int>&, const std::vector<int>&>(),
           nb::arg("path"), nb::arg("resolver"), nb::arg("chain_ids") = std::vector<int>{},
           nb::arg("checkpoints") = std::vector<int>{})
      .def("step", &PuDTraceUnderTestCpp::step)
      .def("step_channels", &PuDTraceUnderTestCpp::step_channels)
      .def("complete", &PuDTraceUnderTestCpp::complete)
      .def("finished", &PuDTraceUnderTestCpp::finished)
      .def("stats", &PuDTraceUnderTestCpp::stats);

  nb::class_<DeviceUnderTestCpp>(m, "_DeviceUnderTest")
      .def(nb::init<nb::dict, int>(), nb::arg("dram_config"), nb::arg("channel_id") = 0)
      .def_prop_ro("level_names", &DeviceUnderTestCpp::level_names)
      .def_prop_ro("command_names", &DeviceUnderTestCpp::command_names)
      .def_prop_ro("state_names", &DeviceUnderTestCpp::state_names)
      .def_prop_ro("timings", &DeviceUnderTestCpp::timings)
      .def("timing", &DeviceUnderTestCpp::timing, nb::arg("name"))
      .def("supports_controller_sequenced_request",
           &DeviceUnderTestCpp::supports_controller_sequenced_request,
           nb::arg("type_id"))
      .def("supports_inherited_pud_requests", &DeviceUnderTestCpp::supports_inherited_pud_requests)
      .def("supports_compute_requests", &DeviceUnderTestCpp::supports_compute_requests)
      .def("supports_movement_requests", &DeviceUnderTestCpp::supports_movement_requests)
      .def_prop_ro("supports_hffs_per_mat_config", &DeviceUnderTestCpp::supports_hffs_per_mat_config)
      .def_prop_ro("hffs_per_mat", &DeviceUnderTestCpp::hffs_per_mat)
      .def("bank_info", &DeviceUnderTestCpp::bank_info, nb::arg("addr_vec"))
      .def("command_info", &DeviceUnderTestCpp::command_info, nb::arg("command"))
      .def("probe", &DeviceUnderTestCpp::probe, nb::arg("command"), nb::arg("addr_vec"), nb::arg("clk"))
      .def("issue", &DeviceUnderTestCpp::issue, nb::arg("command"), nb::arg("addr_vec"), nb::arg("clk"));

  nb::class_<ChannelMapperUnderTestCpp>(m, "_ChannelMapperUnderTest")
      .def(nb::init<nb::dict, int, int>(),
           nb::arg("mapper_config"),
           nb::arg("num_channels"),
           nb::arg("tx_offset"))
      .def("apply",
           &ChannelMapperUnderTestCpp::apply,
           nb::arg("addr"),
           nb::arg("ingress_id") = -1,
           nb::arg("source_id") = 0);

  nb::class_<ControllerUnderTestCpp>(m, "_ControllerUnderTest")
      .def(nb::init<nb::dict, int>(), nb::arg("controller_config"), nb::arg("num_cores") = 1)
      .def("map_address", &ControllerUnderTestCpp::map_address)
      .def_prop_ro("level_names", &ControllerUnderTestCpp::level_names)
      .def_prop_ro("command_names", &ControllerUnderTestCpp::command_names)
      .def_prop_ro("timings", &ControllerUnderTestCpp::timings)
      .def("timing", &ControllerUnderTestCpp::timing, nb::arg("name"))
      .def("probe_command_timing", &ControllerUnderTestCpp::probe_command_timing,
           nb::arg("type_id"), nb::arg("command"), nb::arg("addr_vec"))
      .def("probe_movement_timing", &ControllerUnderTestCpp::probe_movement_timing,
           nb::arg("type_id"), nb::arg("operands"), nb::arg("occurrence_index"),
           nb::arg("occurrence_issue_history"))
      .def("probe_final_issue_validation",
           &ControllerUnderTestCpp::probe_final_issue_validation,
           nb::arg("type_id"), nb::arg("command"),
           nb::arg("final_command"), nb::arg("addr_vec"))
      .def("send_request", &ControllerUnderTestCpp::send_request,
           nb::arg("type_id"), nb::arg("addr_vec"), nb::arg("source_id") = 0)
      .def("send_tracked_write", &ControllerUnderTestCpp::send_tracked_write,
           nb::arg("addr_vec"), nb::arg("source_id") = 0)
      .def("send_read_with_reentrant_forwarded_read",
           &ControllerUnderTestCpp::send_read_with_reentrant_forwarded_read,
           nb::arg("addr_vec"),
           nb::arg("source_id"),
           nb::arg("forwarded_addr_vec"),
           nb::arg("forwarded_source_id"))
      .def("send_pud_request", &ControllerUnderTestCpp::send_pud_request,
           nb::arg("type_id"), nb::arg("operands"), nb::arg("source_id") = 0)
      .def("try_send_pud_request", &ControllerUnderTestCpp::try_send_pud_request,
           nb::arg("type_id"), nb::arg("operands"), nb::arg("source_id") = 0)
      .def("send_movement_request_for_testing",
           &ControllerUnderTestCpp::send_movement_request_for_testing,
           nb::arg("type_id"), nb::arg("operands"), nb::arg("first_mat"),
           nb::arg("second_mat"), nb::arg("source_id") = 0)
      .def("try_send_movement_request_for_testing",
           &ControllerUnderTestCpp::try_send_movement_request_for_testing,
           nb::arg("type_id"), nb::arg("operands"), nb::arg("first_mat"),
           nb::arg("second_mat"), nb::arg("source_id") = 0)
      .def("send_movement_with_reentrant_forwarded_read",
           &ControllerUnderTestCpp::send_movement_with_reentrant_forwarded_read,
           nb::arg("type_id"), nb::arg("operands"), nb::arg("first_mat"),
           nb::arg("second_mat"), nb::arg("source_id"),
           nb::arg("forwarded_addr_vec"), nb::arg("forwarded_source_id"))
      .def("priority_send", &ControllerUnderTestCpp::priority_send, nb::arg("command"), nb::arg("addr_vec"))
      .def("tick", &ControllerUnderTestCpp::tick)
      .def("is_idle", &ControllerUnderTestCpp::is_idle)
      .def("completions", &ControllerUnderTestCpp::completions)
      .def("completion_occurrence_histories",
           &ControllerUnderTestCpp::completion_occurrence_histories)
      .def("completion_callback_stats", &ControllerUnderTestCpp::completion_callback_stats)
      .def("sample_stats", &ControllerUnderTestCpp::sample_stats)
      .def("stats", &ControllerUnderTestCpp::stats);

  nb::class_<PuDRoutingSystemUnderTestCpp>(m, "_PuDRoutingSystemUnderTest")
      .def(nb::init<int>(), nb::arg("num_channels"))
      .def("retry_located", &PuDRoutingSystemUnderTestCpp::retry_located)
      .def("send_pud_request", &PuDRoutingSystemUnderTestCpp::send_pud_request,
           nb::arg("type_id"), nb::arg("operands"), nb::arg("size_bytes") = 64)
      .def("send_regular_request", &PuDRoutingSystemUnderTestCpp::send_regular_request,
           nb::arg("type_id"), nb::arg("addr_vec"), nb::arg("size_bytes"))
      .def("send_movement_request", &PuDRoutingSystemUnderTestCpp::send_movement_request,
           nb::arg("type_id"), nb::arg("operands"), nb::arg("metadata_kind"),
           nb::arg("first_mat"), nb::arg("second_mat"),
           nb::arg("size_bytes") = Request::kMovementSizeBytesNotApplicable,
           nb::arg("retry_once") = false)
      .def("stats", &PuDRoutingSystemUnderTestCpp::stats);

  m.def("_validate_pud_routing",
        [](int type_id, const std::vector<AddrVec_t>& operands, int num_channels) {
          Request req(operands, type_id);
          return validate_pud_routing(req, num_channels);
        },
        nb::arg("type_id"), nb::arg("operands"), nb::arg("num_channels"));
  m.def("_request_type_info", [](int type_id) {
    nb::dict out;
    out["name"] = request_type_name(type_id);
    out["inherited_pud"] = is_inherited_pud_request_type(type_id);
    out["movement"] = is_movement_request_type(type_id);
    out["pud"] = is_pud_request_type(type_id);
    out["controller_sequenced"] = is_controller_sequenced_request_type(type_id);
    const auto slot = legacy_pud_statistic_slot(type_id);
    out["legacy_stat_slot"] = slot.has_value() ? nb::cast(*slot) : nb::none();
    return out;
  }, nb::arg("type_id"));
  m.def("_request_size_contract", [](int type_id, int size_bytes, int tx_bytes) {
    return is_valid_external_request_size(type_id, size_bytes, tx_bytes);
  }, nb::arg("type_id"), nb::arg("size_bytes"), nb::arg("tx_bytes"));
  m.def("_exercise_pud_sequence", [](
      nb::dict dram_config, int type_id, const std::vector<AddrVec_t>& operands,
      const std::vector<std::string>& issued_commands,
      const std::vector<Clk_t>& issue_clks) {
    if (issued_commands.size() != issue_clks.size()) {
      throw std::runtime_error("issued_commands and issue_clks must have equal length");
    }

    ConfigNode cfg = py_to_confignode(dram_config);
    std::string dram_impl = cfg["impl"].as<std::string>();
    auto spec = DRAMSpec::create(
        dram_impl, ConfigNode(ConfigNode::Map{{"dram", std::move(cfg)}}));

    Request req(operands, type_id);
    initialize_pud_sequence(req, *spec);

    nb::list descriptors;
    const size_t sequence_length = get_pud_sequence_length(req);
    for (size_t index = 0; index < sequence_length; index++) {
      const auto occurrence = describe_pud_occurrence(req, index, *spec);
      nb::dict item;
      item["command"] = spec->command_names[occurrence.command];
      item["addr_vec"] = req.operands[occurrence.operand_index];
      item["operand_index"] = occurrence.operand_index;
      item["role"] = pud_occurrence_role_name(occurrence.role);
      item["index"] = occurrence.index;
      item["terminal"] = occurrence.terminal;
      descriptors.append(item);
    }

    nb::list events;
    for (size_t index = 0; index < issued_commands.size(); index++) {
      const int command = spec->get_command_id(issued_commands[index]);
      const size_t before = req.occurrence_index;
      const auto progress = observe_pud_command_issue(
          req, command, issue_clks[index], *spec);

      nb::dict event;
      event["cursor_before"] = before;
      event["cursor_after"] = req.occurrence_index;
      event["history"] = req.occurrence_issue_history;
      event["progress"] =
          progress == PuDOccurrenceAdvance::NotIssued
              ? "not_issued"
              : progress == PuDOccurrenceAdvance::Advanced ? "advanced" : "complete";
      events.append(event);

      // Exercise the same value-copy behavior used by controller queue insertion
      // and pending-to-active promotion after every architectural occurrence.
      if (progress == PuDOccurrenceAdvance::Advanced) {
        ReqBuffer copied;
        if (!copied.enqueue(req)) {
          throw std::runtime_error("sequence harness copy failed");
        }
        req = copied.buffer.front();
      }
    }

    nb::dict out;
    out["descriptors"] = descriptors;
    out["events"] = events;
    out["cursor"] = req.occurrence_index;
    out["history"] = req.occurrence_issue_history;
    return out;
  }, nb::arg("dram_config"), nb::arg("type_id"), nb::arg("operands"),
     nb::arg("issued_commands"), nb::arg("issue_clks"));
  m.def("_internal_request_default_size", []() {
    Request req(AddrVec_t{}, Request::Cmd, 0);
    return req.size_bytes;
  });
  m.def("_validate_movement_placement", [](
      nb::dict dram_config, int type_id, const std::vector<AddrVec_t>& operands,
      const std::string& metadata_kind, int first_mat, int second_mat,
      int controller_channel_id) {
    ConfigNode cfg = py_to_confignode(dram_config);
    std::string dram_impl = cfg["impl"].as<std::string>();
    auto spec = DRAMSpec::create(
        dram_impl, ConfigNode(ConfigNode::Map{{"dram", std::move(cfg)}}));

    Request req(operands, type_id);
    if (metadata_kind == "LC") {
      req.movement = Request::LCMovementMetadata{{first_mat, second_mat}};
    } else if (metadata_kind == "GB") {
      req.movement = Request::GBMovementMetadata{first_mat, second_mat};
    }
    validate_pud_placement(
        req, *spec, controller_channel_id, get_pud_placement_levels(*spec));
    return get_movement_moved_bits(req, *spec);
  }, nb::arg("dram_config"), nb::arg("type_id"), nb::arg("operands"),
     nb::arg("metadata_kind"), nb::arg("first_mat"), nb::arg("second_mat"),
     nb::arg("controller_channel_id") = 0);
}

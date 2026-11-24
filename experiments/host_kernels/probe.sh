#!/usr/bin/env bash
# Machine probe recorded with the data (R7). Read-only.
set -u
echo "# machine probe $(date -Iseconds)"
echo "## uname"; uname -a
echo "## lscpu"; lscpu
echo "## topology (cpu: thread_siblings_list / core_id / L3 shared_cpu_list)"
for c in /sys/devices/system/cpu/cpu[0-9]*; do
  n=${c##*cpu}
  echo "cpu$n $(cat $c/topology/thread_siblings_list) core=$(cat $c/topology/core_id) l3=$(cat $c/cache/index3/shared_cpu_list 2>/dev/null)"
done | sort -V
echo "## cpufreq (cpu0)"
for f in scaling_driver scaling_governor scaling_min_freq scaling_max_freq cpuinfo_max_freq bios_limit scaling_available_frequencies; do
  echo "$f: $(cat /sys/devices/system/cpu/cpu0/cpufreq/$f 2>/dev/null)"
done
echo "boost: $(cat /sys/devices/system/cpu/cpufreq/boost 2>/dev/null)"
echo "## THP"; cat /sys/kernel/mm/transparent_hugepage/enabled /sys/kernel/mm/transparent_hugepage/defrag
echo "## memory"; free -g; grep -E "MemTotal|Hugepagesize|HugePages_Total" /proc/meminfo
echo "## NUMA"; ls -d /sys/devices/system/node/node* 2>/dev/null
echo "## cgroup"; cat /proc/self/cgroup; cat /sys/fs/cgroup/cpu.max 2>/dev/null; cat /sys/fs/cgroup/cpuset.cpus.effective 2>/dev/null
echo "## counters / energy"
echo "perf_event_paranoid: $(cat /proc/sys/kernel/perf_event_paranoid)"
ls /sys/class/powercap 2>/dev/null; ls /dev/cpu 2>/dev/null || echo "/dev/cpu absent"
echo "## capabilities"; grep -E "Cap(Eff|Bnd)" /proc/self/status
echo "## hypervisor flag"; grep -c hypervisor /proc/cpuinfo || true
echo "## toolchain"; gcc --version | head -1; clang --version 2>/dev/null | head -1; objdump --version | head -1
echo "## loadavg"; cat /proc/loadavg
echo "## not observable from this container: BIOS power/cTDP/turbo/C-state settings, DIMM population, memory speed"

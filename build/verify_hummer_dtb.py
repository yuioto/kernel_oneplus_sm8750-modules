#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Validate PKR110 storage, audio, power, cooling and IOMMU links on applied device trees."""

import argparse
import subprocess
from pathlib import Path


class Tree:
    def __init__(self, fdtget, path):
        self.fdtget = fdtget
        self.path = path

    def read(self, *args):
        return subprocess.check_output([self.fdtget, *args], text=True).splitlines()

    def children(self, parent):
        return [parent + "/" + child for child in self.read("-l", self.path, parent)]

    def props(self, items, kind="u", default=None):
        options = ["-t", kind]
        if default is not None:
            options += ["-d", default]
        values = self.read(*options, self.path, *(v for pair in items for v in pair))
        if len(values) != len(items):
            raise ValueError("unexpected property count")
        if kind == "u":
            return [tuple(map(int, row.split())) for row in values]
        return values

    def symbols(self, *names):
        return self.props([("/__symbols__", name) for name in names], "s")

    def enabled(self, *nodes):
        values = self.props([(node, "status") for node in nodes], "s", "okay")
        for path, value in zip(nodes, values):
            if value not in ("ok", "okay"):
                raise ValueError(f"{path} is {value}")


def check_clocks(tree, node, expected):
    names, = tree.props([(node, "clock-names")], "s")
    names = names.split()
    if len(names) != len(expected) or set(names) != expected.keys():
        raise ValueError(f"{node} unexpected clock names {names}")
    cells, = tree.props([(node, "clocks")])
    pos = 0
    for name in names:
        link = expected[name]
        if cells[pos:pos + len(link)] != link:
            raise ValueError(f"{node} wrong {name} clock, expected {link}")
        pos += len(link)
    if pos != len(cells):
        raise ValueError(f"{node} trailing clock cells")


def check_ufs_supplies(tree, host):
    if tree.props([("/aliases", "ufshc1")], "s") != [host]:
        raise ValueError("wrong primary UFS controller")
    sources = tree.symbols("pm_humu_l17", "pm_v8d_l1", "pm_v8i_s7", "pm_v8i_l2")
    tree.enabled(*sources)
    ids = tree.props([(node, "phandle") for node in sources])
    if len(set(ids)) != 4 or any(len(p) != 1 or p[0] in (0, 0xffffffff) for p in ids):
        raise ValueError("invalid UFS supply phandles")
    rails = ("vcc", "vccq", "qcom,vccq-parent", "qcom,vddp-ref-clk", "qcom,vccq-proxy-vote")
    wiring = tree.props([(host, name + "-supply") for name in rails])
    if wiring != [*ids, ids[1]]:
        raise ValueError(f"invalid UFS supply routing {wiring}")
    loads = tree.props([(host, name + "-max-microamp") for name in rails])
    if any(len(load) != 1 or not 0 < load[0] <= 0x7fffffff for load in loads):
        raise ValueError(f"invalid UFS regulator loads {loads}")


def check_ufs_engine(tree, host):
    config, = tree.symbols("ice_cfg")
    tree.enabled(config)
    target, link = tree.props([(config, "phandle"), (host, "shared-ice-cfg")])
    if len(target) != 1 or target[0] in (0, 0xffffffff) or target != link:
        raise ValueError(f"wrong UFS shared engine reference {link}")
    if "qcom,ice-use-hwkm" not in tree.read("-p", tree.path, host):
        raise ValueError("missing hardware key manager binding")
    nodes = tree.children(config)
    if not nodes:
        raise ValueError("empty UFS allocation config")
    status = tree.props([(node, "status") for node in nodes], "s", "okay")
    selected = [node for node, state in zip(nodes, status) if state in ("ok", "okay")]
    if len(selected) != 1 or tree.props([(selected[0], "alg-name")], "s") != ["alg3"]:
        raise ValueError(f"unexpected UFS engine allocation {selected}")
    allocation, = tree.props([(selected[0], "num-core")])
    if allocation != (28, 28, 15, 13):
        raise ValueError(f"unexpected UFS engine core distribution {allocation}")


def check_ufs(tree):
    # The PHY uses the mux inputs, the host uses its gated branch outputs.
    symbols = ("gcc", "rpmhcc", "tcsrcc", "ufs_phy_rx_symbol_0_clk",
               "ufs_phy_rx_symbol_1_clk", "ufs_phy_tx_symbol_0_clk",
               "pcie_0_pipe_clk", "sleep_clk", "usb3_phy_wrapper_gcc_usb30_pipe_clk")
    providers = tree.symbols(*symbols)
    phy, host, mem, gdsc = tree.symbols("ufsphy_mem", "ufshc_mem", "gcc_ufs_mem_phy_gdsc",
                                        "gcc_ufs_phy_gdsc")
    nodes = [*providers, phy, host, mem, gdsc]
    tree.enabled(*nodes)
    check_ufs_supplies(tree, host)
    check_ufs_engine(tree, host)
    ids = tree.props([(node, "phandle") for node in nodes])
    if len(set(ids)) != len(nodes) or any(len(p) != 1 or p[0] in (0, 0xffffffff) for p in ids):
        raise ValueError("invalid UFS phandles")
    widths = tree.props([(node, "#clock-cells") for node in providers])
    if widths != [(1,)] * 3 + [(0,)] * 6:
        raise ValueError(f"unexpected UFS clock provider widths {widths}")
    gcc, rpmh, tcsr, rx0, rx1, tx0, pcie, sleep, usb, phy_id, host_id, phy_domain, host_domain = ids
    wiring = tree.props([(phy, "resets"), (host, "phys"), (phy, "vdd-phy-gdsc-supply"),
                         (host, "vdd-hba-supply"), (phy, "lanes-per-direction"),
                         (host, "lanes-per-direction"), (host, "#reset-cells"), (phy, "#phy-cells")])
    if wiring != [host_id + (0,), phy_id, phy_domain, host_domain, (2,), (2,), (1,), (0,)]:
        raise ValueError(f"invalid UFS links or lanes {wiring}")
    for domain in (mem, gdsc):
        if "qcom,retain-regs" not in tree.read("-p", tree.path, domain):
            raise ValueError(f"{domain} must retain UFS registers")
    check_clocks(tree, providers[0], {
        "bi_tcxo": rpmh + (0,), "pcie_0_pipe_clk": pcie, "sleep_clk": sleep,
        "ufs_phy_rx_symbol_0_clk": rx0, "ufs_phy_rx_symbol_1_clk": rx1,
        "ufs_phy_tx_symbol_0_clk": tx0, "usb3_phy_wrapper_gcc_usb30_pipe_clk": usb,
    })
    check_clocks(tree, phy, {
        "ref_clk_src": rpmh + (0,), "ref_aux_clk": gcc + (144,), "qref_clk": tcsr + (1,),
        "rx_sym0_mux_clk": gcc + (148,), "rx_sym1_mux_clk": gcc + (150,),
        "tx_sym0_mux_clk": gcc + (152,), "rx_sym0_phy_clk": rx0,
        "rx_sym1_phy_clk": rx1, "tx_sym0_phy_clk": tx0,
    })
    check_clocks(tree, host, {
        "core_clk": gcc + (138,), "bus_aggr_clk": gcc + (1,), "iface_clk": gcc + (137,),
        "core_clk_unipro": gcc + (153,), "core_clk_ice": gcc + (141,),
        "ref_clk": rpmh + (4,), "tx_lane0_sync_clk": gcc + (151,),
        "rx_lane0_sync_clk": gcc + (147,), "rx_lane1_sync_clk": gcc + (149,),
    })


def check_tlmm(tree):
    tlmm, ufs, i2c = tree.symbols("tlmm", "ufshc_mem", "qupv3_hub_i2c4")
    tree.enabled(tlmm, i2c)
    (provider,), reserved, reset = tree.props(
        [(tlmm, "phandle"), (tlmm, "qcom,gpios-reserved"), (ufs, "reset-gpios")]
    )
    if not provider or provider == 0xffffffff or reset != (provider, 215, 1) or 215 in reserved:
        raise ValueError(f"invalid UFS reset {reset} on TLMM {provider}")
    seen = {0, 0xffffffff, provider}
    for channel, (side, gpio, addr) in enumerate((("L", 2, 0x6c), ("R", 164, 0x6d))):
        state, amp, codec = tree.symbols(f"sia91xx_gpio_{side}", f"sia91xx_{side}", f"sipa_i2c_{side}")
        tree.enabled(amp, codec)
        if gpio in reserved or not state.startswith(tlmm + "/") or not codec.startswith(i2c + "/"):
            raise ValueError(f"invalid {side} speaker wiring")
        mux, config = state + "/mux", state + "/config"
        pins = tree.props([(mux, "pins"), (mux, "function"), (config, "pins")], "s")
        if pins != [f"gpio{gpio}", "gpio", f"gpio{gpio}"]:
            raise ValueError(f"invalid {side} speaker pin group {pins}")
        state_id, amp_id = tree.props([(state, "phandle"), (amp, "phandle")])
        for (handle,) in (state_id, amp_id):
            if handle in seen:
                raise ValueError(f"invalid {side} speaker phandle {handle}")
            seen.add(handle)
        wiring = tree.props([(config, "drive-strength"), (amp, "channel_num"),
                             (amp, "si,si_pa_reset"), (amp, "pinctrl-0"),
                             (codec, "reg"), (codec, "si,sipa-dev")])
        if wiring != [(6,), (channel,), (provider, gpio, 0), state_id, (addr,), amp_id]:
            raise ValueError(f"invalid {side} speaker GPIO or I2C link {wiring}")


def check_bcl(tree):
    pm8550, pmih, soc = tree.symbols("pm8550_bcl", "pmih010x_bcl", "bcl_soc")
    zone_dir = "/soc/thermal-zones/"
    phandles = tree.props([(node, "phandle") for node in (pm8550, pmih, soc)])
    if len(set(phandles)) != 3 or any(len(ids) != 1 or not ids[0] for ids in phandles):
        raise ValueError("invalid battery limiter phandles")
    chips = (("pm8550", pm8550, 1, "qcom,pm8550-bcl-v5"),
             ("pmih010x", pmih, 7, "qcom,bcl-v5"))
    zones = {"socd": phandles[2], "vbat": (*phandles[1], 2)}
    for index, (name, node, sid, compat) in enumerate(chips):
        tree.enabled(node.rsplit("/", 1)[0], node)
        strings = tree.props([(node, "compatible"), (node, "interrupt-names")], "s")
        regs, irqs = tree.props([(node, "reg"), (node, "interrupts")])
        if strings != [compat, "bcl-lvl0 bcl-lvl1 bcl-lvl2"] or regs != (0x4700, 0x100):
            raise ValueError(f"{node} invalid BCL binding")
        if irqs != tuple(v for level in range(3) for v in (sid, 0x47, level, 0)):
            raise ValueError(f"{node} invalid BCL interrupts {irqs}")
        for level in range(3):
            zones[f"{name}-bcl-lvl{level}"] = (*phandles[index], 5 + level)
    for level in range(2):
        zones[f"pmih010x-ibat-lvl{level}"] = (*phandles[1], level)
    tree.enabled(soc, *(zone_dir + name for name in zones))
    if tree.props([(soc, "compatible")], "s") != ["qcom,msm-bcl-soc"]:
        raise ValueError("invalid battery depletion sensor")
    sensors = tree.props([(zone_dir + name, "thermal-sensors") for name in zones])
    for name, actual in zip(zones, sensors):
        if actual != zones[name]:
            raise ValueError(f"{name} uses {actual}, expected {zones[name]}")
    trips = tree.children(zone_dir + "vbat/trips")
    if len(trips) != 3:
        raise ValueError("expected three VBAT comparator levels")
    levels = tree.props([(trip, "temperature") for trip in trips])
    if any(len(row) != 1 or not 2250 <= row[0] <= 3600 for row in levels) or not (
            levels[0] > levels[1] > levels[2]):
        raise ValueError(f"invalid VBAT trip order or range {levels}")


def check_sdam(tree):
    pmic, bank1, bank2, ocp, alarm, restart = tree.symbols(
        "pmk8550", "pmk8550_sdam_1", "pmk8550_sdam_2", "ocp_log", "alarm_log", "restart_reason")
    banks = [node for node in tree.children(pmic) if node.startswith(pmic + "/sdam@")]
    if not {bank1, bank2}.issubset(banks):
        raise ValueError("missing PMK8550 SDAM banks")
    tree.enabled(pmic, bank1, bank2)
    if tree.props([(b, "compatible") for b in (bank1, bank2)], "s") != ["qcom,spmi-sdam"] * 2:
        raise ValueError("unexpected PMK8550 SDAM provider")
    if tree.props([(b, "reg") for b in (bank1, bank2)]) != [(0x7000,), (0x7100,)]:
        raise ValueError("unexpected PMK8550 register banks")

    # ACK validates all legacy cells before publishing a bank, even unused cells.
    cells = [cell for bank in banks for cell in tree.children(bank)]
    regs = dict(zip(cells, tree.props([(cell, "reg") for cell in cells])))
    bits = dict(zip(cells, tree.props([(cell, "bits") for cell in cells], default="")))
    for cell, reg in regs.items():
        if len(reg) != 2 or not reg[1] or reg[0] < 0x40 or sum(reg) > 0x100:
            raise ValueError(f"{cell} invalid SDAM register {reg}")
        field = bits[cell]
        if field and (len(field) != 2 or field[1] < 1 or sum(field) > 8 * reg[1]):
            raise ValueError(f"{cell} invalid SDAM bit field {field}")

    for node, parent, reg, field in ((ocp, bank1, (0x76, 6), ()), (alarm, bank2, (0x76, 6), ()),
                                     (restart, bank2, (0x48, 1), (1, 7))):
        if node.rpartition("/")[0] != parent or regs.get(node) != reg or bits.get(node) != field:
            raise ValueError(f"{node} invalid PMK8550 SDAM cell")
    tree.enabled(ocp, alarm, restart)
    phandles = tree.props([(node, "phandle") for node in (ocp, alarm, restart)])
    if len(set(phandles)) != 3 or any(len(v) != 1 or v[0] in (0, 0xffffffff) for v in phandles):
        raise ValueError("invalid PMK8550 SDAM phandles")
    notifier, reboot = "/soc/regulator-ocp-notifier", "/soc/reboot_reason"
    tree.enabled(notifier, reboot)
    for node, expected in ((notifier, {"ocp_log": phandles[0], "alarm_log": phandles[1]}),
                           (reboot, {"restart_reason": phandles[2]})):
        names, = tree.props([(node, "nvmem-cell-names")], "s")
        values, = tree.props([(node, "nvmem-cells")])
        if (len(names.split()) != len(values) or len(values) != len(expected) or
                dict(zip(names.split(), values)) != {k: v[0] for k, v in expected.items()}):
            raise ValueError(f"{node} invalid PMK8550 SDAM routing")


def check_ddr(tree):
    ddr, table, mc, trip = tree.symbols("ddr_cdev", "thermal_ddr_freq_table", "mc_virt", "ddr_config0")
    link = "/soc/thermal-zones/ddr/cooling-maps/ddr_cdev"
    tree.enabled(ddr, table, mc, link, trip)
    ids = tree.props([(node, "phandle") for node in (ddr, table, mc, trip)])
    if len(set(ids)) != len(ids) or any(len(v) != 1 or v[0] in (0, 0xffffffff) for v in ids):
        raise ValueError("invalid DDR cooling phandles")
    cdev, freq, (provider,), target = ids
    if tree.props([(ddr, "compatible"), (mc, "compatible")], "s") != [
            "qcom,ddr-cooling-device", "qcom,sun-mc_virt"]:
        raise ValueError("wrong DDR cooling provider")
    cells = tree.props([(ddr, "qcom,freq-table"), (ddr, "interconnects"), (link, "trip"),
                        (link, "cooling-device"), (ddr, "#cooling-cells")])
    if cells != [freq, (provider, 3, provider, 513), target, (*cdev, 1, 1), (2,)]:
        raise ValueError(f"incorrect DDR cooling links {cells}")
    (width,), rates = tree.props([(ddr, "qcom,bus-width"), (table, "qcom,freq-tbl")])
    if not rates or not all(0 < rate * width <= 0xffffffff for rate in rates):
        raise ValueError(f"invalid DDR bandwidth {width} x {rates}")


def check_props(tree, items, kind="u"):
    values = tree.props([(node, key) for node, key, _ in items], kind)
    for (node, key, expected), actual in zip(items, values):
        if expected != actual:
            raise ValueError(f"{node} {key} is {actual}, expected {expected}")


def handles(tree, paths):
    values = tree.props([(node, "phandle") for node in paths])
    if len(set(values)) != len(paths) or any(len(row) != 1 or row[0] in (0, 0xffffffff) for row in values):
        raise ValueError(f"invalid or duplicate phandles for {paths}")
    return {node: value[0] for node, value in zip(paths, values)}


def check_skin_sensor(tree, profile=None):
    adc, skip, gpu = tree.symbols("pmk8550_vadc", "sys_therm2_config0", "gpu_dump_skip_cdev")
    ids = handles(tree, (adc, skip, gpu))
    skin = adc + "/pm8550_skin_therm"
    zone = "/soc/thermal-zones/sys-therm-2"
    link = zone + "/cooling-maps/gpu_dump_skip"
    trips = tree.children(zone + "/trips")
    if [Path(node).name for node in trips[:3]] != ["active-config0", "active-config1", "sys-therm2-config0"]:
        raise ValueError("changed vendor skin trip indices")
    # These passive trips generate samples when ACK keeps hysteresis read-only.
    levels = {"light": 48, "moderate": 49, "severe": 50, "critical": 60, "emergency": 61, "shutdown": 90}
    points = {zone + "/trips/skin-" + name: level * 1000 for name, level in levels.items()}
    if profile == "board" or (profile is None and len(trips) == 3):
        points.clear()
    if trips[2] != skip or set(trips[3:]) != points.keys():
        raise ValueError(f"unexpected skin trips for {profile or 'auto'} profile")
    tree.enabled(adc, skin, zone, gpu, link, *trips)
    check_props(tree, [(adc, "compatible", "qcom,spmi-adc5-gen3"),
                       (adc, "interrupt-names", "adc-sdam0 adc-sdam1"),
                       (skin, "label", "pm8550_skin_therm"),
                       *((trip, "type", "passive") for trip in trips)], "s")
    cells = [(adc, "reg", (0x9000, 0x9100)), (adc, "#thermal-sensor-cells", (1,)),
             (adc, "interrupts", (0, 0x90, 1, 1, 0, 0x91, 1, 1)),
             (skin, "reg", (0x144,)), (skin, "qcom,adc-tm-type", (1,)),
             (zone, "thermal-sensors", (ids[adc], 0x144)),
             (zone, "polling-delay", (0,)), (zone, "polling-delay-passive", (0,)),
             (skip, "temperature", (60000,)), (skip, "hysteresis", (10000,)),
             (link, "trip", (ids[skip],)), (link, "cooling-device", (ids[gpu], 1, 1))]
    for trip in trips[:2]:
        cells += [(trip, "temperature", (125000,)), (trip, "hysteresis", (1000,))]
    for trip, temp in points.items():
        cells += [(trip, "temperature", (temp,)), (trip, "hysteresis", (2000,))]
    check_props(tree, cells)


def check_tsens(tree):
    controllers = tree.symbols("tsens0", "tsens1", "tsens2", "tsens3")
    ids = handles(tree, controllers)
    sensors = []
    for cluster, cores in enumerate((6, 2)):
        cpu = [f"cpu-{cluster}-{i}-{j}" for i in range(cores) for j in range(2)]
        sensors.append([f"aoss-{cluster}", *cpu, f"cpuss-{cluster}-0", f"cpuss-{cluster}-1"])
    sensors += [["aoss-2", *(f"gpuss-{i}" for i in range(8)), *(f"mdmss-{i}" for i in range(4)),
                 "camera-0", "camera-1", "video"], ["aoss-3"]]
    (soc, revision), = tree.props([("/", "qcom,msm-id")])
    if soc != 618 or revision < 0x10000:
        raise ValueError(f"not a Sun thermal layout {soc, revision}")
    # Sun v2 reroutes the DSP and DDR sensors from TSENS1 to TSENS3.
    sensors[3 if revision >= 0x20000 else 1] += [
        *(f"nsphvx-{i}" for i in range(3)), *(f"nsphmx-{i}" for i in range(4)), "ddr"]
    cells, strings, zones = [], [], []
    for i, (controller, names) in enumerate(zip(controllers, sensors)):
        strings += [(controller, "compatible", "qcom,tsens-v2"),
                    (controller, "interrupt-names", "uplow critical")]
        cells += [(controller, "#qcom,sensors", (len(names),)), (controller, "#thermal-sensor-cells", (1,)),
                  (controller, "interrupts", (0, 771 + i, 4, 0, 484 + i, 4))]
        for channel, name in enumerate(names):
            zone = "/soc/thermal-zones/" + name
            zones.append(zone)
            cells.append((zone, "thermal-sensors", (ids[controller], channel)))
    tree.enabled(*controllers, *zones)
    check_props(tree, strings, "s")
    check_props(tree, cells)


def check_cpu_cooling(tree):
    cpus = tree.symbols(*(f"CPU{i}" for i in range(8)))
    scmi, cpucp = tree.symbols("scmi_perf", "cpucp")
    freq = "/soc/qcom,cpufreq-thermal"
    hp, pause = "/soc/qcom,cpu-hotplug", "/soc/qcom,cpu-pause"
    controls = {}
    for cpu in range(8):
        controls[f"{hp}/cpu{cpu}-hotplug"] = (f"cpu-hotplug{cpu}", [cpu])
        controls[f"{pause}/cpu{cpu}-pause"] = (f"thermal-pause-{1 << cpu:X}", [cpu])
    for i, group in enumerate(([2, 3, 4, 5], [6, 7])):
        controls[f"{pause}/apc{i}-mx-cx-pause"] = (f"thermal-pause-{sum(1 << c for c in group):X}", group)
    ids = handles(tree, [*cpus, scmi, cpucp, *controls])
    cells = [(freq, "mboxes", (ids[cpucp], 5, ids[cpucp], 6)), (freq, "qcom,policy-cpus", (0, 6))]
    strings = [(freq, "compatible", "qcom,cpufreq-thermal"), (hp, "compatible", "qcom,cpu-hotplug"),
               (pause, "compatible", "qcom,thermal-pause")]
    for path in controls:
        cells.append((path, "#cooling-cells", (2,)))
    for i, cpu in enumerate(cpus):
        cluster, core = (0, i) if i < 6 else (1, i - 6)
        cells.append((cpu, "clocks", (ids[scmi], cluster)))
        cells.append((f"/cpus/cpu-map/cluster{cluster}/core{core}", "cpu", (ids[cpu],)))
        controls[f"{pause}/pause-cpu{i}"] = (f"pause-cpu{i}", [i])
    for path, (alias, members) in controls.items():
        prop = "qcom,cpu" if path.startswith(hp + "/") else "qcom,cpus"
        cells.append((path, prop, tuple(ids[cpus[i]] for i in members)))
        strings.append((path, "qcom,cdev-alias", alias))
    tree.enabled(*cpus, scmi, cpucp, freq, hp, pause, *controls)
    check_props(tree, strings, "s")
    check_props(tree, cells)

    trips, maps, expected = [], [], []
    for cpu in range(8):
        cluster, core = (0, cpu) if cpu < 6 else (1, cpu - 6)
        for channel in range(2):
            zone = f"/soc/thermal-zones/cpu-{cluster}-{core}-{channel}"
            trip = f"{zone}/trips/cpu{cpu}-emerg{channel}"
            trips += [trip + "-cfg", trip + "-1-cfg", zone + "/trips/reset-mon-cfg"]
            link = f"{zone}/cooling-maps/cpu{cluster}{core}{channel}_cdev"
            maps += [link, link + "1"]
            expected += [ids[f"{pause}/cpu{cpu}-pause"], ids[f"{hp}/cpu{cpu}-hotplug"]]
    tree.enabled(*trips, *maps)
    values = tree.props([(node, name) for node in trips for name in ("temperature", "hysteresis")])
    for i in range(0, len(values), 6):
        (limit,), (h1,), (offline,), (h2,), (reset,), _ = values[i:i + 6]
        if not (0 < limit < offline < reset and 0 < h1 < limit and 0 < h2 < offline):
            raise ValueError(f"invalid emergency trips for {trips[i // 2]}")
    check_props(tree, [(trip, "type", "hot" if i % 3 == 2 else "passive")
                       for i, trip in enumerate(trips)], "s")
    targets = handles(tree, [trip for i, trip in enumerate(trips) if i % 3 != 2])
    check_props(tree, [(link, "trip", (target,)) for link, target in zip(maps, targets.values())] +
                [(link, "cooling-device", (target, 1, 1)) for link, target in zip(maps, expected)])


def check_remote_cooling(tree):
    sensor, display = tree.symbols("qmi_sensor", "display_fps")
    tmd = "/soc/qmi-tmd-devices"
    modem, cdsp = tmd + "/modem", tmd + "/cdsp"
    remote = sensor + "/modem"
    zone = "/soc/thermal-zones/"
    names = {"sdr0_pa": 72, "sdr0": 38, "mmw0": 46, "mmw1": 47, "mmw2": 48, "mmw3": 49, "mmw_ific0": 50}
    ids = handles(tree, [sensor, display])
    tree.enabled(sensor, remote, tmd, modem, cdsp, display, display.rsplit("/", 1)[0],
                 *(zone + name for name in names))
    check_props(tree, [(sensor, "compatible", "qcom,qmi-sensors"), (tmd, "compatible", "qcom,qmi-cooling-devices"),
                       (display.rsplit("/", 1)[0], "compatible", "qcom,userspace-cooling-devices")], "s")
    available = tree.props([(remote, "qcom,qmi-sensor-names")], "s")[0].split()
    if len(available) != len(set(available)) or not names.keys() <= set(available):
        raise ValueError(f"invalid modem thermal sources {available}")
    cells = [(sensor, "#thermal-sensor-cells", (1,)), (remote, "qcom,instance-id", (0,)),
             (modem, "qcom,instance-id", (0,)), (cdsp, "qcom,instance-id", (67,)), (display, "#cooling-cells", (2,))]
    cells += [(zone + name, "thermal-sensors", (ids[sensor], channel)) for name, channel in names.items()]
    aliases = {"cdsp": "cdsp_sw", "modem_vdd": "cpuv_restriction_cold", "modem_bcl": "bcl"}
    for provider, required in (
        (cdsp, {"cdsp", "cdsp_sw_hvx", "cdsp_sw_hmx", "cdsp_hw"}),
        (modem, {"modem_vdd", "modem_bcl", "modem_lte_dsc", "modem_nr_dsc", "modem_nr_scg_dsc"}),
    ):
        children = tree.children(provider)
        missing = required - {path.rsplit("/", 1)[1] for path in children}
        if missing:
            raise ValueError(f"{provider} missing cooling devices {sorted(missing)}")
        tree.enabled(*children)
        strings = tree.props([(child, "qcom,qmi-dev-name") for child in children], "s")
        if not strings or len({s.lower() for s in strings}) != len(strings):
            raise ValueError(f"missing or duplicate QMI device names at {provider}")
        for child, actual in zip(children, strings):
            label = child.rsplit("/", 1)[1]
            if not 0 < len(actual) <= 32 or (label in required and actual != aliases.get(label, label)):
                raise ValueError(f"{child} invalid remote device name {actual}")
            cells.append((child, "#cooling-cells", (2,)))
    system = zone + "sys-therm-0"
    mapping = system + "/cooling-maps/"
    controls = {"apc0_cdev": "/soc/qcom,cpu-pause/apc0-mx-cx-pause",
                "apc1_cdev": "/soc/qcom,cpu-pause/apc1-mx-cx-pause",
                "cdsp_cdev": cdsp + "/cdsp", "lte_cdev": modem + "/modem_lte_dsc",
                "nr_cdev": modem + "/modem_nr_scg_dsc"}
    controls.update({f"cpu{i}_hot_cdev": f"/soc/qcom,cpu-hotplug/cpu{i}-hotplug" for i in range(3, 8)})
    targets = handles(tree, list(controls.values()))
    tree.enabled(system, *(mapping + key for key in controls))
    links = tree.props([(mapping + key, "cooling-device") for key in controls])
    for path, (target, lower, upper) in zip(controls.values(), links):
        if target != targets[path] or lower > upper:
            raise ValueError(f"{path} inconsistent cooling map {target, lower, upper}")

    (maximum,), = tree.props([(display, "qcom,max-level")])
    levels = range(1, 4)
    trips = handles(tree, [system + f"/trips/display-test-config{i}" for i in levels])
    tree.enabled(*trips, *(mapping + f"display_cdev{i}" for i in levels))
    for i, trip in zip(levels, trips.values()):
        link = mapping + f"display_cdev{i}"
        cells += [(link, "cooling-device", (ids[display], i, i)), (link, "trip", (trip,))]
        if i > maximum:
            raise ValueError(f"display cooling state {i} exceeds {maximum}")
    check_props(tree, cells)


def check(tree, thermal_profile=None):
    check_bcl(tree)
    check_sdam(tree)
    check_ddr(tree)
    check_ufs(tree)
    check_tlmm(tree)
    gpu, gmu, iommu, pdc = tree.symbols("msm_gpu", "gmu", "kgsl_msm_iommu", "pcie_pdc")
    cpu_cdev = "/soc/qcom,cpufreq-cdev"
    gpu_cdev = "/soc/qcom,devfreq-cdev"
    tree.enabled(gpu, gmu, iommu, pdc, cpu_cdev, gpu_cdev)
    cpu_nodes = tree.symbols(*(f"CPU{i}" for i in range(8)))
    cpu_ids = tree.props([(node, "phandle") for node in cpu_nodes])
    if len(set(cpu_ids)) != 8 or any(len(ids) != 1 or not ids[0] for ids in cpu_ids):
        raise ValueError("invalid CPU phandles")
    clusters = [cpu_cdev + "/cpu-cluster0", cpu_cdev + "/cpu-cluster1"]
    tree.enabled(*clusters)
    cpu_map = tree.props([(node, "qcom,cpus") for node in clusters])
    if [set(group) for group in cpu_map] != [
        {v[0] for v in cpu_ids[:6]}, {v[0] for v in cpu_ids[6:]}
    ] or list(map(len, cpu_map)) != [6, 2]:
        raise ValueError(f"wrong CPU cooling clusters {cpu_map}")

    gpu_id, target = tree.props([(gpu, "phandle"), (gpu_cdev, "qcom,devfreq")])
    if target != gpu_id or len(target) != 1 or not target[0]:
        raise ValueError("GPU cooling target mismatch")
    names, = tree.props([(gmu, "power-domain-names")], "s")
    if names.split() != ["cx", "gmu_cx", "gx"]:
        raise ValueError(f"unexpected GMU domains {names}")
    providers = tree.symbols("gpucc", "gxclkctl", "kgsl_smmu")
    tree.enabled(*providers)
    (gpucc,), (gx,), (smmu,) = tree.props([(node, "phandle") for node in providers])
    domains, = tree.props([(gmu, "power-domains")])
    if domains != (gpucc, 0, gpucc, 2, gx, 0):
        raise ValueError(f"bad GMU domain links {domains}")
    banks = [iommu + "/gfx3d_" + kind for kind in ("user", "lpac", "secure")]
    tree.enabled(*banks)
    links = tree.props([(bank, "iommus") for bank in banks])
    if links != [(smmu, i, 0) for i in range(3)]:
        raise ValueError(f"invalid GPU context banks {links}")
    pdc_reg, = tree.props([(pdc, "reg")])
    if len(pdc_reg) != 2 or pdc_reg[1] < 0x4804:
        raise ValueError(f"short PCIe PDC register resource {pdc_reg}")

    bins = tree.children(gpu + "/qcom,gpu-pwrlevel-bins")
    if not bins:
        raise ValueError("GPU has no power bins")
    counts = []
    for path in bins:
        levels = tree.children(path)
        if not 1 <= len(levels) <= 32:
            raise ValueError(f"{path} invalid power level count")
        values = tree.props([(node, prop) for node in levels
                             for prop in ("reg", "qcom,gpu-freq")])
        if any(len(row) != 1 for row in values):
            raise ValueError(f"{path} bad level or frequency")
        entries = sorted((idx, hz) for (idx,), (hz,) in zip(values[::2], values[1::2]))
        freqs = [hz for idx, hz in entries]
        if entries != list(enumerate(sorted(freqs, reverse=True))) or not freqs[-1]:
            raise ValueError(f"{path} invalid GPU power table {entries}")
        (initial,), = tree.props([(path, "qcom,initial-pwrlevel")])
        if initial >= len(levels):
            raise ValueError(f"{path} initial GPU level {initial} is out of range")
        counts.append(f"{len(freqs)}/{len(set(freqs))}")
    check_skin_sensor(tree, thermal_profile)
    check_tsens(tree)
    check_cpu_cooling(tree)
    check_remote_cooling(tree)
    print(f"{tree.path.name} CPU 6+2, GPU levels/OPPs {', '.join(counts)}, "
          "IOMMU, PDC, dual BCL, skin, TSENS, CPU cooling, QMI, display, UFS and speaker GPIOs OK")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fdtget", default="fdtget")
    parser.add_argument("--thermal-profile", choices=("board", "qcom"))
    parser.add_argument("trees", nargs="+", type=Path)
    args = parser.parse_args()
    for path in args.trees:
        try:
            check(Tree(args.fdtget, path), args.thermal_profile)
        except (OSError, ValueError, subprocess.CalledProcessError) as error:
            parser.error(f"{path}: {error}")


if __name__ == "__main__":
    main()

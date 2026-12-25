#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Validate PKR110 power, cooling and IOMMU links on the applied device trees."""

import argparse
from pathlib import Path
import subprocess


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


def check(tree):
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
    print(f"{tree.path.name} CPU 6+2, GPU levels/OPPs {', '.join(counts)}, IOMMU and PDC OK")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fdtget", default="fdtget")
    parser.add_argument("trees", nargs="+", type=Path)
    args = parser.parse_args()
    for path in args.trees:
        try:
            check(Tree(args.fdtget, path))
        except (OSError, ValueError, subprocess.CalledProcessError) as error:
            parser.error(f"{path}: {error}")


if __name__ == "__main__":
    main()

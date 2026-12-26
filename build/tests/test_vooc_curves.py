# SPDX-License-Identifier: GPL-2.0-only
"""Exercise the Hummer VOOC and SVOOC profile decoders, including applied DT data."""
import os
import re
import unittest
from pathlib import Path

from test_charging import CHARGER, PRELUDE, check
from test_hummer_dtb import dt
from test_lpm import functions
from test_vooc_qos import AP

HEADER = (CHARGER / "voocphy/oplus_voocphy.h").read_text()
SOC = ("0_to_50", "0_to_50_mid", "0_to_50_high", "50_to_75", "75_to_85", "85_to_90")
TEMP = ("little_cold", "cool", "little_cool", "little_cool_high",
        "normal_low_pre", "normal_low", "normal_high", "warm")


def boards():
    for soc in ("sun", "sun-v2"):
        for variant in ("", "-evb"):
            path = Path(os.environ["TEST_DTB"]) / f"{soc}-hummer-24811{variant}.dtb"
            tree = dt.Tree(os.environ.get("FDTGET", "fdtget"), path)
            master, = tree.symbols("master_vphy_sc8517")
            tree.enabled(master)
            yield tree, master


def fixture():
    rows = []
    for board, (tree, root) in enumerate(boards()):
        for protocol, prefix in enumerate(("vooc", "svooc")):
            for i, soc in enumerate(SOC):
                path = f"{root}/{prefix}_charge_strategy/strategy_soc_{soc}"
                names = tree.read("-p", tree.path, path)
                items = [(path, "strategy_temp_" + name) for name in TEMP if "strategy_temp_" + name in names]
                for (_, name), cells in zip(items, tree.props(items)):
                    j = TEMP.index(name.removeprefix("strategy_temp_"))
                    values = ", ".join(map(str, cells))
                    rows.append(f'{{{board}, {protocol}, {i}, {j}, "{name}", {len(cells)}, {{{values}}}}}')
    return "static const struct sample data[] = {\n" + ",\n".join(rows) + "\n};\n"


def tables():
    output = HEADER[HEADER.index("enum {\n\tBATT_SOC_0_TO_50,"):HEADER.index("enum {\n\tVOOCPHY_SUCCESS,")]
    output += HEADER[HEADER.index("struct batt_sys_curve {"):HEADER.index("enum oplus_adapter_abnormal_type")]
    output += "\n".join(re.findall(r"^struct batt_sys_curves s?vooc_curves_soc.*", AP, re.MULTILINE)) + "\n"
    output += AP[AP.index("static const char * const strategy_soc"):AP.index("static void oplus_voocphy_parse_full_voltage")]
    return output


MODEL = PRELUDE + r"""
typedef uint32_t u32;
#undef static_assert
#define static_assert(expr) _Static_assert(expr, #expr)
#define voocphy_err(...) ((void)0)
#define voocphy_info(...) ((void)0)
#define __free(t) __attribute__((cleanup(drop_node)))
struct device_node { int board, protocol, soc; };
struct device { struct device_node *of_node; };
struct oplus_voocphy_manager { struct device *dev; int temp_region_cnt; };
struct sample { int board, protocol, soc, temp; const char *name; int len; u32 words[150]; };
static int refs, read_error, fail_soc = -1;
static struct device_node root, sub, child;
static struct sample custom __attribute__((unused)) = {0, 0, 0, 0, "strategy_temp_little_cold", 5, {4200, 28, 0, 60, 0}};
static const struct sample *override;
static void drop_node(struct device_node **np) {
    if (*np) assert(refs-- > 0);
}
static struct device_node *of_get_child_by_name(struct device_node *node, const char *name) {
    const char *names[] = {"strategy_soc_0_to_50", "strategy_soc_0_to_50_mid",
                           "strategy_soc_0_to_50_high", "strategy_soc_50_to_75",
                           "strategy_soc_75_to_85", "strategy_soc_85_to_90"};
    if (node == &root) {
        int protocol = !strcmp(name, "svooc_charge_strategy");
        if (!protocol && strcmp(name, "vooc_charge_strategy")) return NULL;
        sub = (struct device_node){node->board, protocol, -1};
        refs++;
        return &sub;
    }
    assert(node == &sub);
    for (size_t i = 0; i < ARRAY_SIZE(names); i++)
        if (!strcmp(names[i], name) && (int)i != fail_soc) {
            child = (struct device_node){node->board, node->protocol, (int)i};
            refs++;
            return &child;
        }
    return NULL;
}
static const struct sample *find_sample(struct device_node *n, const char *name) {
    if (override && !strcmp(name, override->name)) return override;
    for (size_t i = 0; i < ARRAY_SIZE(data); i++)
        if (data[i].board == n->board && data[i].protocol == n->protocol &&
            data[i].soc == n->soc && !strcmp(data[i].name, name)) return &data[i];
    return NULL;
}
static int of_property_count_u32_elems(struct device_node *node, const char *name) {
    const struct sample *item = find_sample(node, name);
    return item ? item->len : -EINVAL;
}
#define of_property_present(n,k) (find_sample(n,k) != NULL)
static int of_property_read_u32_array(struct device_node *node, const char *name, u32 *out, int len) {
    const struct sample *item = find_sample(node, name);
    if (read_error) return -EIO;
    assert(item && len > 0 && len <= 150 && len == item->len);
    memcpy(out, item->words, len * sizeof(*out));
    return 0;
}
"""


def model(samples):
    pos = MODEL.index("static int refs")
    return MODEL[:pos] + samples + MODEL[pos:] + tables()


def readers():
    return functions(AP, "voocphy_curves_for_soc", "voocphy_read_curve", "voocphy_read_curves")


COMPARE = r"""
static struct batt_sys_curves *const actual[2][6] = {
    {vooc_curves_soc0_2_50, vooc_curves_soc0_2_50_mid, vooc_curves_soc0_2_50_high,
     vooc_curves_soc50_2_75, vooc_curves_soc75_2_85, vooc_curves_soc85_2_90},
    {svooc_curves_soc0_2_50, svooc_curves_soc0_2_50_mid, svooc_curves_soc0_2_50_high,
     svooc_curves_soc50_2_75, svooc_curves_soc75_2_85, svooc_curves_soc85_2_90},
};
int main(void) {
    struct device dev = {&root};
    struct oplus_voocphy_manager chip = {&dev, 0};
    int tables = 0, rows = 0;
    for (int board = 0; board < 4; board++) {
        root.board = board;
        int regions = 0;
        for (int protocol = 1; protocol >= 0; protocol--) {
            assert(!voocphy_read_curves(&chip, &root, protocol));
            assert(!refs);
            for (int i = 0; i < 6; i++)
                for (int j = 0; j < 8; j++) {
                    const struct sample *item = NULL;
                    for (size_t n = 0; n < ARRAY_SIZE(data); n++)
                        if (data[n].board == board && data[n].protocol == protocol &&
                            data[n].soc == i && data[n].temp == j) item = &data[n];
                    struct batt_sys_curves *table = &actual[protocol][i][j];
                    if (!item) { assert(!table->sys_curv_num); continue; }
                    tables++;
                    if (protocol && i == 0) regions++;
                    assert(table->sys_curv_num * 5 == item->len);
                    for (int k = 0; k < table->sys_curv_num; k++) {
                        const u32 *v = item->words + k * 5;
                        const struct batt_sys_curve *row = &table->batt_sys_curve[k];
                        assert(row->target_vbat == v[0] && row->target_ibus == v[1] && row->exit == v[2]);
                        assert(row->target_time == v[3] && row->chg_time == v[4]);
                        rows++;
                    }
                }
            assert(regions == chip.temp_region_cnt);
        }
    }
    assert((int)ARRAY_SIZE(data) == tables);
    printf("4 boards, %d tables and %d rows decoded, all fields matched\n", tables, rows);
    return 0;
}
"""

BOUNDARIES = r"""
int main(void) {
    struct oplus_voocphy_manager chip = {0};
    struct batt_sys_curves result;
    override = &custom;
    assert(!voocphy_curves_for_soc(true, -1) && !voocphy_curves_for_soc(false, 6));
    for (int n = -1; n <= 155; n++) {
        custom.len = n;
        result.sys_curv_num = 0;
        int rc = voocphy_read_curve(&root, custom.name, &result);
        if (n > 0 && n <= 150 && n % 5 == 0) {
            assert(!rc && result.sys_curv_num == n / 5);
        } else assert(rc < 0 && !result.sys_curv_num);
    }
    custom.len = 150;
    custom.words[147] = 2;
    assert(voocphy_read_curve(&root, custom.name, &result) == -EINVAL);
    custom.words[147] = 1;
    read_error = 1;
    assert(voocphy_read_curves(&chip, &root, true) == -EIO && !refs);
    read_error = 0;
    fail_soc = 0;
    assert(voocphy_read_curves(&chip, &root, false) < 0 && !refs);
    assert(!voocphy_read_curve(&root, custom.name, &result));
    assert(result.sys_curv_num == 30 && result.batt_sys_curve[29].exit);
    puts("VOOC length, exit flag, count, missing child, read and reference checks passed");
    return 0;
}
"""


class VoocCurveTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("TEST_DTB"), "set TEST_DTB to the merged DT directory")
    def test_applied_profiles(self):
        check(model(fixture()) + readers() + COMPARE)

    def test_boundary(self):
        check(model("static const struct sample data[] = {{0}};\n") + readers() + BOUNDARIES)

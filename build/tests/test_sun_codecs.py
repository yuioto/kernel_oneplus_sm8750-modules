# SPDX-License-Identifier: GPL-2.0-only
"""Bind the actual Sun codec templates against Hummer's four DT codecs."""
import re
import unittest

from test_charging import BASE, check, functions

ASOC = BASE / "qcom/opensource/audio-kernel/asoc"
SOURCE = (ASOC / "sun.c").read_text()
HEADER = (ASOC / "msm_dailink.h").read_text()
PRELUDE = r"""
#include <stdbool.h>
#include <errno.h>
#include <assert.h>
#include <stdlib.h>
#include <string.h>
#include <stdio.h>
struct device_node { const char *name; int refs; bool disabled; };
static struct device_node nodes[] = {
    {.name="msm-stub-codec.1"}, {.name="lpass-cdc"},
    {.name="wcd939x_codec"}, {.name="swr-haptics"}
};
struct device { struct device_node *of_node; };
struct snd_soc_dai_link_component { const char *name; struct device_node *of_node; };
struct snd_soc_dai_link { int init; unsigned num_codecs; struct snd_soc_dai_link_component *codecs; };
struct snd_soc_card { struct device *dev; int num_links; struct snd_soc_dai_link *dai_link; };
#define dev_err_probe(dev,ret,...) (ret)
#define msm_common_dai_link_init 1
#define devm_kcalloc(dev,n,size,gfp) (assert(dev),mem=calloc(n,size))
#define of_device_is_available(n) (!(n)->disabled)
#define of_property_match_string(np,prop,name) lookup(name)
#define of_parse_phandle(np,prop,i) get(i)
#define devm_add_action_or_reset(dev,put,obj) hold(put,obj)
static int refs, fault;
static void *mem;
static struct device_node *saved[16];
static int lookup(const char *name) {
    for (int i=0;i<4;i++) if (!strcmp(name,nodes[i].name)) return i;
    return -ENOENT;
}
static struct device_node *get(int i) {
    if (fault==1) return NULL;
    nodes[i].refs++;
    return &nodes[i];
}
static void of_node_put(struct device_node *n) { assert(n->refs-- > 0); }
static int hold(void (*put)(void *), void *n) {
    if (fault==2) { put(n); return -ENOMEM; }
    saved[refs++]=n; return 0;
}
"""
TEST = r"""
#define RUN(a,expected) run(a,sizeof(a)/sizeof(*a),expected)
static void run(struct snd_soc_dai_link_component *list, unsigned n, int expected) {
    struct device dev={};
    struct snd_soc_dai_link link={0,n,list};
    struct snd_soc_card card={&dev,1,&link};
    int rc=msm_populate_dai_link_component_of_node(&card);
    if (expected<0) assert(rc==expected);
    else {
        assert(!rc && link.init && link.codecs!=list && link.num_codecs==(unsigned)expected);
        unsigned k=0;
        for (unsigned j=0;j<n;j++) {
            int i=list[j].name ? lookup(list[j].name) : -1;
            struct device_node *node=i>=0 ? &nodes[i] : list[j].of_node;
            if (!node || node->disabled) continue;
            assert(k<link.num_codecs && link.codecs[k].of_node==node && !link.codecs[k].name);
            k++;
        }
        if (!k) for (;k<n;k++) assert(link.codecs[k].name==list[k].name);
        assert(k==link.num_codecs);
    }
    while (refs) of_node_put(saved[--refs]);
    for (int i=0;i<4;i++) assert(!nodes[i].refs);
    free(mem);
}
int main(void) {
    struct snd_soc_dai_link_component ext[]={{.name="sipa.4-006c"},{.name="sipa.4-006d"}};
    struct snd_soc_dai_link_component mixed[]={{.name="first"},{.of_node=&nodes[1]},{.name="last"}};
    struct snd_soc_dai_link_component single[]={{.name="wcd939x_codec"}};
    RUN(ext,2); RUN(mixed,1);
    nodes[2].disabled=true; RUN(single,-ENODEV); nodes[2].disabled=false;
    fault=1; RUN(single,-ENODEV); fault=2; RUN(single,-ENOMEM); fault=0;
    RUN(single,1);
"""


class SunCodecs(unittest.TestCase):
    def test_board_templates(self):
        code = PRELUDE + functions(SOURCE, "sun_put_codec_node", "msm_populate_dai_link_component_of_node") + TEST
        links = re.findall(r"SND_SOC_DAILINK_REG\(((?:rx_dma_rx[01235]|tx_dma_tx[34]|wsa2_dma_(?:rx[01]|tx1)))\)", SOURCE)
        self.assertEqual(len(set(links)), 10)
        for link in links:
            template = HEADER.split(f"SND_SOC_DAILINK_DEFS({link},", 1)[1].split(";", 1)[0]
            names = re.findall(r'COMP_CODEC\("([^"]+)"', template)
            self.assertGreaterEqual(len(names), 2)
            code += "struct snd_soc_dai_link_component " + link + "[] = {"
            code += ",".join('{.name="' + name + '"}' for name in names)
            expected = 1 if link in ("wsa2_dma_rx0", "wsa2_dma_tx1") else 2
            code += f"}}; RUN({link},{expected}); RUN({link},{expected});\n"
        self.assertEqual(check(code + 'puts("Sun codecs OK");}'), "Sun codecs OK")

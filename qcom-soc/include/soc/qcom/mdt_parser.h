/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef _SOC_QCOM_MDT_PARSER_H
#define _SOC_QCOM_MDT_PARSER_H

#include <linux/elf.h>
#include <linux/firmware.h>
#include <linux/sizes.h>
#include <linux/soc/qcom/mdt_loader.h>

struct qcom_mdt_layout {
	const struct elf32_phdr *phdrs;
	unsigned int count;
	bool relocatable;
	phys_addr_t start;
	phys_addr_t end;
};

static inline bool qcom_mdt_loadable(const struct elf32_phdr *phdr)
{
	return phdr->p_type == PT_LOAD && phdr->p_memsz &&
	       (phdr->p_flags & QCOM_MDT_TYPE_MASK) != QCOM_MDT_TYPE_HASH;
}

/* Qualcomm MDT uses a little-endian ELF32 table directly after the header. */
static inline const struct elf32_hdr *qcom_mdt_header(const struct firmware *fw)
{
	const struct elf32_hdr *hdr;

	if (!fw || !fw->data || fw->size < sizeof(*hdr))
		return NULL;

	hdr = (const struct elf32_hdr *)fw->data;
	if (memcmp(hdr->e_ident, ELFMAG, SELFMAG) ||
	    hdr->e_ident[EI_CLASS] != ELFCLASS32 || hdr->e_ident[EI_DATA] != ELFDATA2LSB ||
	    hdr->e_ehsize != sizeof(*hdr) || hdr->e_phoff != sizeof(*hdr) ||
	    hdr->e_phentsize != sizeof(struct elf32_phdr) ||
	    !hdr->e_phnum || hdr->e_phnum == PN_XNUM ||
	    hdr->e_phnum > (fw->size - sizeof(*hdr)) / sizeof(struct elf32_phdr))
		return NULL;

	return hdr;
}

static inline int qcom_mdt_parse(const struct firmware *fw, struct qcom_mdt_layout *layout)
{
	const struct elf32_hdr *hdr = qcom_mdt_header(fw);
	unsigned int i;

	if (!hdr)
		return -EINVAL;

	layout->phdrs = (const struct elf32_phdr *)(hdr + 1);
	layout->count = hdr->e_phnum;
	layout->relocatable = false;
	layout->start = PHYS_ADDR_MAX;
	layout->end = 0;

	for (i = 0; i < layout->count; i++) {
		const struct elf32_phdr *phdr = &layout->phdrs[i];
		u64 end;

		if (!qcom_mdt_loadable(phdr))
			continue;
		end = (u64)phdr->p_paddr + phdr->p_memsz;
		if (end > BIT_ULL(32) || phdr->p_filesz > phdr->p_memsz)
			return -EINVAL;
		layout->relocatable |= !!(phdr->p_flags & QCOM_MDT_RELOCATABLE);
		layout->start = min_t(phys_addr_t, layout->start, phdr->p_paddr);
		layout->end = max_t(phys_addr_t, layout->end, end);
	}

	return layout->end ? 0 : -EINVAL;
}

static inline bool qcom_mdt_fits(const struct qcom_mdt_layout *layout,
				  phys_addr_t base, size_t size)
{
	phys_addr_t end = layout->end;

	if (layout->relocatable) {
		base = layout->start;
		end = ALIGN(end, SZ_4K);
	}
	return layout->start >= base && end - base <= size;
}

#endif

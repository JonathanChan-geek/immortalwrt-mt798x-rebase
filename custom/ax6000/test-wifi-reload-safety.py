#!/usr/bin/env python3
"""Compile actual patched mt_wifi + warp hot-reload functions with kernel/DMA test doubles."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import tempfile


def extract_function(text: str, anchor: str) -> str:
    start = text.index(anchor)
    brace = text.index("{", start)
    depth = 1
    end = brace + 1
    while depth:
        ch = text[end]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        end += 1
    return text[start:end]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mt_wifi_dir", type=Path, help="prepared mt_wifi package directory")
    parser.add_argument("warp_dir", type=Path, help="prepared warp package directory")
    args = parser.parse_args()

    rt_linux = (args.mt_wifi_dir / "mt_wifi/os/linux/rt_linux.c").read_text(encoding="latin1")
    fwdl_mt = (args.mt_wifi_dir / "mt_wifi/mcu/fwdl_mt.c").read_text(encoding="latin1")
    token_c = (args.mt_wifi_dir / "mt_wifi/embedded/common/token.c").read_text(encoding="latin1")
    hook_c = (args.mt_wifi_dir / "mt_wifi/os/linux/rt_txrx_hook.c").read_text(encoding="latin1")
    proxy_c = (args.mt_wifi_dir / "mt_wifi/embedded/plug_in/warp_proxy/warp_proxy.c").read_text(encoding="latin1")
    hw_init = (args.mt_wifi_dir / "mt_wifi/hw_ctrl/hw_init.c").read_text(encoding="latin1")

    bm_c = (args.warp_dir / "warp_bm_v2.c").read_text(encoding="latin1")
    wed_c = (args.warp_dir / "wed.c").read_text(encoding="latin1")
    warp_main_c = (args.warp_dir / "warp_main.c").read_text(encoding="latin1")

    # Source-level contract checks on integration points
    assert "#if defined(MT7981) || defined(MT7986)" in rt_linux, "MT7986 vmalloc missing in rt_linux.c"
    assert fwdl_mt.count("#if defined(MT7981) || defined(MT7986)") >= 2, "MT7986 vfree missing in fwdl_mt.c"
    assert "if (warp_ring_init(ad) < 0)" in proxy_c, "warp_proxy ignores warp_ring_init error"
    assert "if (WLAN_HOOK_CALL(WLAN_HOOK_HIF_INIT, pAd, NULL) != 0)" in hw_init, "WfHifInit ignores HIF_INIT hook error"
    assert "if (wed_rx_bm_init(wed, &warp->wifi.hw) < 0)" in warp_main_c, "warp_ring_init ignores wed_rx_bm_init error"

    extracted = "\n\n".join([
        extract_function(token_c, "static INT token_rx_deinit("),
        extract_function(token_c, "UINT32 token_rx_dmad_init("),
        extract_function(rt_linux, "void os_load_code_from_bin("),
        extract_function(fwdl_mt, "static VOID free_fw_buf("),
        extract_function(hook_c, "int mt_wlan_hook_call("),
        extract_function(wed_c, "int wed_acquire_rx_token("),
        extract_function(bm_c, "static int\ngrp_info_alloc("),
        extract_function(bm_c, "static void\nwed_rx_bm_dma_cb_free_unregistered("),
        extract_function(bm_c, "static void\nwed_rx_bm_dma_cb_exit("),
        extract_function(bm_c, "static inline void rx_bm_page_frag_cache_drain("),
        extract_function(bm_c, "static void\nwed_rx_bm_ring_exit("),
        extract_function(bm_c, "static int\nwed_rx_bm_dma_cb_init("),
        extract_function(bm_c, "static int\nwed_rx_bm_ring_init("),
        extract_function(bm_c, "int\nwed_rx_bm_token_init("),
        extract_function(bm_c, "static void\nwed_rx_budget_ring_exit("),
        extract_function(bm_c, "static int\nwed_rx_budget_ring_init("),
        extract_function(bm_c, "void\nwed_rx_bm_exit("),
        extract_function(bm_c, "int\nwed_rx_bm_init("),
    ])

    prelude = r'''
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define MT7986 1
#define WED_DYNAMIC_RXBM_SUPPORT 1
#define KERNEL_VERSION(a,b,c) (((a)<<16)|((b)<<8)|(c))
#define LINUX_VERSION_CODE KERNEL_VERSION(6,12,112)

typedef int INT, INT32;
typedef unsigned char UCHAR, UINT8, u8;
typedef unsigned short UINT16, u16;
typedef unsigned int UINT32, u32, gfp_t;
typedef unsigned long ULONG;
typedef void VOID, *PVOID, *PNDIS_PACKET;
typedef uintptr_t NDIS_PHYSICAL_ADDRESS, dma_addr_t;

#define GFP_KERNEL 0x10u
#define GFP_ATOMIC 0x20u
#define DMA_FROM_DEVICE 1
#define DMA_TO_DEVICE 2
#define RTMP_PCI_DMA_FROMDEVICE 1
#define NDIS_STATUS_SUCCESS 0
#define NDIS_STATUS_RESOURCES 3
#define SKB_BUF_HEADROOM_RSV 64
#define SKB_BUF_TAILROOM_RSV 64
#define SKB_DATA_ALIGN(x) (((x) + 63u) & ~63u)
#define RX_TOKEN_ID_SHIFT 16
#define WED_HW_CAP_DYN_RXBM (1u << 0)
#define IS_WED_HW_CAP(wed, cap) (((wed)->hw_cap & (cap)) != 0)
#define unlikely(x) (x)
#define WRITE_ONCE(x, y) ((x) = (y))
#define BIT(n) (1u << (n))
#define MAX_CPU 2
#define BIN_METHOD 1
#define WARP_DBG_ERR 0
#define WARP_DBG_INF 1
#define WARP_DBG_OFF 2
#define WARP_DBG_LOU 3
#define warp_dbg(...) ((void)0)
#define MTWF_DBG(...) ((void)0)
#define MEM_DBG_PKT_FREE_INC(x) ((void)(x))
#define ceil(a, b) (((a) + (b) - 1) / (b))

/* Doubly linked list compatible with Linux & MTK DlList */
struct list_head { struct list_head *next, *prev; };
static inline void INIT_LIST_HEAD(struct list_head *h) { h->next = h; h->prev = h; }
static inline void list_add(struct list_head *n, struct list_head *h) {
    n->next = h->next; n->prev = h; h->next->prev = n; h->next = n;
}
#define list_entry(ptr, type, member) ((type *)((char *)(ptr) - offsetof(type, member)))
#define list_for_each_safe(pos, n, head) for (pos = (head)->next, n = pos->next; pos != (head); pos = n, n = pos->next)
static inline void list_del(struct list_head *e) { e->prev->next = e->next; e->next->prev = e->prev; }

typedef struct _DL_LIST { struct _DL_LIST *Next; struct _DL_LIST *Prev; } DL_LIST;
#define DlListEntry(item, type, member) ((type *)((char *)(item) - offsetof(type, member)))
#define DlListForEach(item, list, type, member) \
    for (item = DlListEntry((list)->Next, type, member); &item->member != (list); item = DlListEntry(item->member.Next, type, member))

/* Test telemetry */
static int g_fail_frag_at = -1;
static int g_fail_dma_at = -1;
static int g_frag_calls = 0;
static int g_dma_calls = 0;
static int g_live_frags = 0;
static int g_live_dma_maps = 0;
static int g_null_frees = 0;
static int g_double_frees = 0;
static int g_bad_unmaps = 0;
static int g_kernel_gfp_frags = 0;
static int g_atomic_gfp_frags = 0;
static int g_vmalloc_calls = 0;
static int g_vfree_calls = 0;
static int g_kmalloc_fw_calls = 0;
static int g_live_desc_allocs = 0;
static int g_live_os_allocs = 0;
static int g_drains = 0;

struct alloc_rec { void *ptr; int freed; int mapped; uintptr_t pa; };
#define MAX_RECS 4096
static struct alloc_rec g_recs[MAX_RECS];
static int g_rec_cnt = 0;

static void reset_stats(void) {
    for (int i = 0; i < g_rec_cnt; i++) {
        if (!g_recs[i].freed && g_recs[i].ptr) free(g_recs[i].ptr);
    }
    g_rec_cnt = 0;
    g_fail_frag_at = -1;
    g_fail_dma_at = -1;
    g_frag_calls = g_dma_calls = 0;
    g_live_frags = g_live_dma_maps = 0;
    g_null_frees = g_double_frees = g_bad_unmaps = 0;
    g_kernel_gfp_frags = g_atomic_gfp_frags = 0;
    g_vmalloc_calls = g_vfree_calls = g_kmalloc_fw_calls = 0;
    g_live_desc_allocs = g_live_os_allocs = g_drains = 0;
}

static struct alloc_rec *find_rec_by_ptr(void *p) {
    for (int i = 0; i < g_rec_cnt; i++) if (g_recs[i].ptr == p) return &g_recs[i];
    return NULL;
}
static struct alloc_rec *find_rec_by_pa(uintptr_t pa) {
    for (int i = 0; i < g_rec_cnt; i++) if (g_recs[i].mapped && g_recs[i].pa == pa) return &g_recs[i];
    return NULL;
}

typedef struct { int v; } atomic_t;
static inline int atomic_read(const atomic_t *a) { return a->v; }
static inline void atomic_set(atomic_t *a, int v) { a->v = v; }
static inline void atomic_inc(atomic_t *a) { a->v++; }

struct device { int dummy; };
struct pci_dev { struct device dev; };
struct platform_device { struct device dev; };
struct sk_buff { int dummy; };
struct page { int dummy; };
struct page_frag_cache { void *va; unsigned int pagecnt_bias; };

static struct page *virt_to_page(void *va) { assert(va != NULL); return (struct page *)va; }
static void __page_frag_cache_drain(struct page *p, unsigned int count) { (void)p; (void)count; g_drains++; }

static void *page_frag_alloc(struct page_frag_cache *cache, unsigned int size, gfp_t gfp) {
    if (gfp == GFP_KERNEL) g_kernel_gfp_frags++;
    else if (gfp == GFP_ATOMIC) g_atomic_gfp_frags++;
    int idx = g_frag_calls++;
    if (g_fail_frag_at >= 0 && idx == g_fail_frag_at) return NULL;
    void *p = calloc(1, size);
    assert(p != NULL);
    assert(g_rec_cnt < MAX_RECS);
    g_recs[g_rec_cnt++] = (struct alloc_rec){ .ptr = p, .freed = 0, .mapped = 0, .pa = 0 };
    g_live_frags++;
    if (cache && !cache->va) { cache->va = p; cache->pagecnt_bias = 1; }
    return p;
}

static void page_frag_free(void *ptr) {
    if (!ptr) { g_null_frees++; return; }
    struct alloc_rec *r = find_rec_by_ptr(ptr);
    if (!r || r->freed) { g_double_frees++; return; }
    r->freed = 1;
    free(ptr);
    g_live_frags--;
}

static const dma_addr_t TEST_DMA_ERR = ~(dma_addr_t)0;
static int dma_mapping_error(struct device *dev, dma_addr_t pa) { (void)dev; return pa == TEST_DMA_ERR; }
static dma_addr_t dma_map_single(struct device *dev, void *va, size_t size, int dir) {
    (void)dev; (void)size; (void)dir;
    assert((uintptr_t)va >= 0x1000u); /* catch NULL + headroom mapping! */
    int idx = g_dma_calls++;
    if (g_fail_dma_at >= 0 && idx == g_fail_dma_at) return TEST_DMA_ERR;
    dma_addr_t pa = (dma_addr_t)va;
    /* Track packet mappings when matching an allocated frag (va == ptr or va == ptr + headroom) */
    struct alloc_rec *r = find_rec_by_ptr(va);
    if (!r) r = find_rec_by_ptr((unsigned char *)va - SKB_BUF_HEADROOM_RSV);
    if (r) {
        assert(!r->mapped);
        r->mapped = 1;
        r->pa = pa;
    }
    g_live_dma_maps++;
    return pa;
}
static void dma_unmap_single(struct device *dev, dma_addr_t pa, size_t size, int dir) {
    (void)dev; (void)size; (void)dir;
    if (!pa || pa == TEST_DMA_ERR) { g_bad_unmaps++; return; }
    struct alloc_rec *r = find_rec_by_pa(pa);
    if (r) {
        r->mapped = 0;
        r->pa = 0;
    }
    if (g_live_dma_maps <= 0) g_bad_unmaps++;
    else g_live_dma_maps--;
}
#define PCI_UNMAP_SINGLE(ad, pa, sz, dir) do { (void)(ad); dma_unmap_single(NULL, (pa), (sz), (dir)); } while (0)

static void *vzalloc(size_t n) { g_live_os_allocs++; return calloc(1, n); }
static void *vmalloc(size_t n) { g_vmalloc_calls++; return malloc(n); }
static void vfree(void *p) { if (!p) return; free(p); if (g_live_os_allocs > 0) g_live_os_allocs--; else g_vfree_calls++; }
static void *vmalloc_fw_ptr = NULL;
static void vfree_track(void *p) {
    if (!p) return;
    if (p == vmalloc_fw_ptr) { g_vfree_calls++; vmalloc_fw_ptr = NULL; free(p); }
    else { vfree(p); }
}

static int warp_os_alloc_mem(unsigned char **mem, unsigned long size, u32 gfp) {
    (void)gfp;
    *mem = calloc(1, size);
    if (!*mem) return -1;
    g_live_os_allocs++;
    return 0;
}
static void warp_os_free_mem(void *mem) {
    if (!mem) return;
    free(mem);
    g_live_os_allocs--;
}

/* mt_wifi minimal structs */
struct token_rx_dma_buf { dma_addr_t AllocPa; void *AllocVa; ULONG AllocSize; };
struct token_rx_pkt_entry { PNDIS_PACKET pkt_buf; struct token_rx_dma_buf dma_buf; };
struct token_rx_pkt_queue { atomic_t cur_free_idx; UINT32 pkt_tkid_cnt; struct token_rx_pkt_entry *pkt_token; };
typedef struct { struct token_rx_pkt_queue rx_que; void *pAd; } PKT_TOKEN_CB;

struct img_source { unsigned char *img_ptr; char *bin_name; UINT32 img_len; int applied_method; };
struct fw_profile_entry { struct img_source source; };
struct fwdl_ctrl_s { struct fw_profile_entry fw_profile[MAX_CPU]; };
struct mcu_ctrl_s { struct fwdl_ctrl_s fwdl_ctrl; };
typedef struct _RTMP_CHIP_CAP { UINT32 need_load_fw; } RTMP_CHIP_CAP;
typedef struct _RTMP_ADAPTER { struct mcu_ctrl_s MCUCtrl; void *hdev_ctrl; } RTMP_ADAPTER;

static RTMP_CHIP_CAP g_chip_cap = { .need_load_fw = BIT(0) };
static RTMP_CHIP_CAP *hc_get_chip_cap(void *h) { (void)h; return &g_chip_cap; }
static struct device g_fw_dev;
static struct device *rtmp_get_dev(void *pAd) { (void)pAd; return &g_fw_dev; }

struct firmware { size_t size; const unsigned char *data; };
static unsigned char g_fake_fw_data[256];
static size_t g_fake_fw_size = 2229264; /* exact MT7986 WIFI_RAM_CODE_MT7986.bin size */
static int request_firmware(const struct firmware **fw, const char *name, struct device *dev) {
    (void)name; (void)dev;
    struct firmware *f = malloc(sizeof(*f));
    unsigned char *buf = calloc(1, g_fake_fw_size);
    buf[0] = 0x5A; buf[g_fake_fw_size - 1] = 0xA5;
    f->size = g_fake_fw_size; f->data = buf;
    *fw = f;
    return 0;
}
static void release_firmware(const struct firmware *fw) {
    if (fw) { free((void *)fw->data); free((void *)fw); }
}
static __attribute__((unused)) int os_alloc_mem(void *pAd, unsigned char **mem, ULONG size) {
    (void)pAd; (void)size; g_kmalloc_fw_calls++; *mem = NULL; return -1;
}
static void os_free_mem(void *p) { if (p) { free(p); } }

/* Hook structs */
struct mt_wlan_hook_ops {
    DL_LIST list;
    const char name[32];
    unsigned int (*fun)(unsigned short hook, void *ad, void *priv);
    unsigned short priority;
    unsigned short hooks;
};
struct mt_wlan_hook_ctrl { DL_LIST hook_head; };
static struct mt_wlan_hook_ctrl wlan_hook;

/* WARP minimal structs */
struct warp_bm_rxdmad { u32 sdp0; u32 token; };
struct warp_dma_buf { void *alloc_va; dma_addr_t alloc_pa; size_t alloc_size; };
struct warp_dma_cb {
    u32 alloc_size; void *alloc_va; dma_addr_t alloc_pa;
    u32 pkt_size; void *next;
    struct sk_buff *pkt; unsigned char *pkt_va; dma_addr_t pkt_pa;
};
struct warp_rx_ring { struct warp_dma_cb *cell; void *head; };
struct wed_rx_bm_res {
    struct pci_dev *hif_dev;
    u32 ring_num, ring_len, rxd_len, pkt_num, pkt_len;
    struct warp_dma_buf *desc;
    struct warp_rx_ring *ring;
    struct page_frag_cache rx_page[2];
    u32 budget_grp;
};
struct wed_rx_ctrl {
    struct wed_rx_bm_res res;
    struct wed_rx_bm_res extra;
    u32 budget_head_idx;
    u32 budget_tail_idx;
};
struct wed_pkt_info {
    struct list_head list;
    u32 len, desc_len, fd_len;
    struct sk_buff *pkt;
    unsigned char *pkt_va;
    dma_addr_t pkt_pa, desc_pa, fdesc_pa;
    void *desc_va, *fdesc_va;
};
struct wed_buf_res {
    u32 pkt_len, dmad_len, fd_len;
    struct page_frag_cache tx_page;
    struct warp_dma_buf des_buf, fbuf;
};
struct wed_tx_ctrl { struct wed_buf_res res; };
struct wed_res_ctrl { struct wed_rx_ctrl rx_ctrl; struct wed_tx_ctrl tx_ctrl; };
struct dybm_conf_t { bool enable; u32 vld_group; u32 max_group; u32 buf_high; u32 buf_low; u32 alt_quota; u32 budget_limit; };
struct sw_conf_t { struct dybm_conf_t rxbm; };
struct wed_entry {
    struct platform_device *pdev;
    void *warp;
    u8 sub_ver;
    u32 hw_cap;
    struct sw_conf_t *sw_conf;
    struct wed_res_ctrl res_ctrl;
};
struct wifi_hw {
    void *priv;
    struct pci_dev *hif_dev;
    u32 hw_rx_token_num;
    u32 rx_pkt_size;
    u32 rx_ring_size;
    u32 rx_ring_num;
};
struct wifi_ops {
    u32 (*token_rx_dmad_init)(void *priv, void *pkt, unsigned long alloc_size, void *alloc_va, dma_addr_t alloc_pa);
};
struct wifi_entry { struct wifi_hw hw; struct wifi_ops *ops; };
struct warp_entry { struct wifi_entry wifi; struct wed_entry wed; };

static int warp_dma_buf_alloc(struct platform_device *pdev, struct warp_dma_buf *buf, u32 len) {
    (void)pdev;
    buf->alloc_va = calloc(1, len);
    if (!buf->alloc_va) return -1;
    buf->alloc_pa = (dma_addr_t)buf->alloc_va;
    buf->alloc_size = len;
    g_live_desc_allocs++;
    return 0;
}
static void warp_dma_buf_free(struct platform_device *pdev, struct warp_dma_buf *buf) {
    (void)pdev;
    if (buf->alloc_va) {
        free(buf->alloc_va);
        buf->alloc_va = NULL;
        buf->alloc_pa = 0;
        buf->alloc_size = 0;
        g_live_desc_allocs--;
    }
}
static void grp_info_free(struct wed_entry *wed, struct wed_buf_res *res, struct list_head *head) {
    struct list_head *cur, *next;
    (void)res;
    list_for_each_safe(cur, next, head) {
        struct wed_pkt_info *info = list_entry(cur, struct wed_pkt_info, list);
        if (info->pkt_pa && info->pkt) {
            dma_unmap_single(&wed->pdev->dev, info->pkt_pa, info->len, DMA_TO_DEVICE);
            page_frag_free(info->pkt);
        }
        list_del(&info->list);
        warp_os_free_mem(info);
    }
}
static int wed_acquire_rx_token(struct wed_entry *wed, struct warp_dma_cb *cb, u32 *token_id);
'''

    tests = r'''
static PKT_TOKEN_CB g_token_cb;
static u32 test_client_token_rx_dmad_init(void *priv, void *pkt, unsigned long sz, void *va, dma_addr_t pa) {
    (void)priv;
    return token_rx_dmad_init(&g_token_cb.rx_que, pkt, sz, va, pa);
}

static void init_token_table(UINT32 cap, UINT32 prefill_host) {
    memset(&g_token_cb, 0, sizeof(g_token_cb));
    g_token_cb.rx_que.pkt_tkid_cnt = cap;
    g_token_cb.rx_que.pkt_token = calloc(cap, sizeof(struct token_rx_pkt_entry));
    atomic_set(&g_token_cb.rx_que.cur_free_idx, 0);
    struct page_frag_cache host_cache = {0};
    struct device host_dev = {0};
    for (UINT32 i = 0; i < prefill_host; i++) {
        void *p = page_frag_alloc(&host_cache, 2048, GFP_ATOMIC);
        void *va = (unsigned char *)p + SKB_BUF_HEADROOM_RSV;
        dma_addr_t pa = dma_map_single(&host_dev, va, 1712, DMA_FROM_DEVICE);
        u32 id = token_rx_dmad_init(&g_token_cb.rx_que, p, 1712, va, pa);
        assert(id == i);
    }
}

static unsigned int hook_ok(unsigned short h, void *a, void *p) { (void)h; (void)a; (void)p; return 0; }
static unsigned int hook_fail(unsigned short h, void *a, void *p) { (void)h; (void)a; (void)p; return 1; }

int main(void) {
    struct platform_device pdev = {0};
    struct pci_dev hif_dev = {0};
    struct wifi_ops wops = { .token_rx_dmad_init = test_client_token_rx_dmad_init };
    struct sw_conf_t sw_conf = {0};
    struct warp_entry warp;
    struct wed_entry *wed;
    int rc;

    /* 1) Normal RX BM init + ownership transfer + exit + token_rx_deinit */
    reset_stats();
    init_token_table(16, 4);
    g_atomic_gfp_frags = 0; g_kernel_gfp_frags = 0;
    memset(&warp, 0, sizeof(warp));
    wed = &warp.wed;
    wed->pdev = &pdev; wed->warp = &warp; wed->sw_conf = &sw_conf;
    warp.wifi.ops = &wops;
    warp.wifi.hw.hif_dev = &hif_dev;
    warp.wifi.hw.hw_rx_token_num = 12;
    warp.wifi.hw.rx_pkt_size = 1712;
    rc = wed_rx_bm_init(wed, &warp.wifi.hw);
    assert(rc == 0);
    assert(g_kernel_gfp_frags == 12 && g_atomic_gfp_frags == 0);
    assert(atomic_read(&g_token_cb.rx_que.cur_free_idx) == 16);
    assert(g_live_frags == 16 && g_live_dma_maps == 16);
    wed_rx_bm_exit(wed);
    /* Already-transferred buffers must NOT be freed by WARP */
    assert(g_live_frags == 16 && g_live_dma_maps == 16 && g_double_frees == 0);
    assert(g_live_desc_allocs == 0 && g_live_os_allocs == 0);
    token_rx_deinit(&g_token_cb);
    assert(g_live_frags == 0 && g_live_dma_maps == 0 && g_null_frees == 0 && g_double_frees == 0 && g_bad_unmaps == 0);
    assert(g_token_cb.rx_que.pkt_token == NULL && atomic_read(&g_token_cb.rx_que.cur_free_idx) == 0);

    /* 2) Pre-registration page_frag_alloc failure at buffer #5 of 12 */
    reset_stats();
    init_token_table(16, 4);
    g_fail_frag_at = g_frag_calls + 5;
    memset(&warp, 0, sizeof(warp));
    wed = &warp.wed;
    wed->pdev = &pdev; wed->warp = &warp; wed->sw_conf = &sw_conf;
    warp.wifi.ops = &wops;
    warp.wifi.hw.hif_dev = &hif_dev;
    warp.wifi.hw.hw_rx_token_num = 12;
    warp.wifi.hw.rx_pkt_size = 1712;
    rc = wed_rx_bm_init(wed, &warp.wifi.hw);
    assert(rc < 0);
    assert(atomic_read(&g_token_cb.rx_que.cur_free_idx) == 4); /* 0 WARP tokens registered! */
    assert(g_live_frags == 4 && g_live_dma_maps == 4); /* all 5 WARP buffers cleanly freed+unmapped! */
    assert(g_live_desc_allocs == 0 && g_live_os_allocs == 0);
    /* Second wed_rx_bm_exit from WfHifSysExit must be idempotent */
    wed_rx_bm_exit(wed);
    token_rx_deinit(&g_token_cb);
    assert(g_live_frags == 0 && g_live_dma_maps == 0 && g_null_frees == 0 && g_double_frees == 0 && g_bad_unmaps == 0);

    /* 3) Pre-registration dma_map_single failure at buffer #3 of 12 */
    reset_stats();
    init_token_table(16, 4);
    g_fail_dma_at = g_dma_calls + 3;
    memset(&warp, 0, sizeof(warp));
    wed = &warp.wed;
    wed->pdev = &pdev; wed->warp = &warp; wed->sw_conf = &sw_conf;
    warp.wifi.ops = &wops;
    warp.wifi.hw.hif_dev = &hif_dev;
    warp.wifi.hw.hw_rx_token_num = 12;
    warp.wifi.hw.rx_pkt_size = 1712;
    rc = wed_rx_bm_init(wed, &warp.wifi.hw);
    assert(rc < 0);
    assert(atomic_read(&g_token_cb.rx_que.cur_free_idx) == 4);
    assert(g_live_frags == 4 && g_live_dma_maps == 4);
    token_rx_deinit(&g_token_cb);
    assert(g_live_frags == 0 && g_live_dma_maps == 0 && g_null_frees == 0 && g_double_frees == 0 && g_bad_unmaps == 0);

    /* 4) Mid-registration token table overflow: table has room for 4 host + 7 warp (total 11), warp tries 12 */
    reset_stats();
    init_token_table(11, 4);
    memset(&warp, 0, sizeof(warp));
    wed = &warp.wed;
    wed->pdev = &pdev; wed->warp = &warp; wed->sw_conf = &sw_conf;
    warp.wifi.ops = &wops;
    warp.wifi.hw.hif_dev = &hif_dev;
    warp.wifi.hw.hw_rx_token_num = 12;
    warp.wifi.hw.rx_pkt_size = 1712;
    rc = wed_rx_bm_init(wed, &warp.wifi.hw);
    assert(rc < 0);
    /* 7 registered to mt_wifi, 5 unregistered freed by wed_rx_bm_exit -> 11 live total */
    assert(atomic_read(&g_token_cb.rx_que.cur_free_idx) == 11);
    assert(g_live_frags == 11 && g_live_dma_maps == 11);
    assert(g_live_desc_allocs == 0 && g_live_os_allocs == 0);
    token_rx_deinit(&g_token_cb);
    assert(g_live_frags == 0 && g_live_dma_maps == 0 && g_null_frees == 0 && g_double_frees == 0 && g_bad_unmaps == 0);

    /* 5) Defensive token_rx_deinit with sparse NULL entries + repeated call */
    reset_stats();
    init_token_table(4, 2);
    g_token_cb.rx_que.pkt_token[2].pkt_buf = NULL;
    g_token_cb.rx_que.pkt_token[2].dma_buf.AllocPa = 0;
    atomic_set(&g_token_cb.rx_que.cur_free_idx, 4);
    token_rx_deinit(&g_token_cb);
    token_rx_deinit(&g_token_cb);
    assert(g_live_frags == 0 && g_live_dma_maps == 0 && g_null_frees == 0 && g_double_frees == 0 && g_bad_unmaps == 0);

    /* 6) Dynamic budget ring init in tasklet (GFP_ATOMIC) failure rollback + budget_tail_idx == 0 exit */
    reset_stats();
    init_token_table(16, 0);
    memset(&warp, 0, sizeof(warp));
    wed = &warp.wed;
    wed->pdev = &pdev; wed->warp = &warp; wed->sw_conf = &sw_conf;
    wed->hw_cap = WED_HW_CAP_DYN_RXBM;
    warp.wifi.ops = &wops;
    struct wed_rx_bm_res *ex = &wed->res_ctrl.rx_ctrl.extra;
    ex->hif_dev = &hif_dev; ex->rxd_len = sizeof(struct warp_bm_rxdmad);
    ex->ring_num = 2; ex->ring_len = 8; ex->pkt_num = 8; ex->pkt_len = 1712;
    warp_os_alloc_mem((unsigned char **)&ex->desc, sizeof(struct warp_dma_buf) * 2, GFP_KERNEL);
    warp_os_alloc_mem((unsigned char **)&ex->ring, sizeof(struct warp_rx_ring) * 2, GFP_KERNEL);
    g_fail_frag_at = g_frag_calls + 4;
    rc = wed_rx_budget_ring_init(wed, 0, ex, GFP_ATOMIC);
    assert(rc < 0 && g_atomic_gfp_frags == 5 && g_kernel_gfp_frags == 0);
    assert(g_live_frags == 0 && g_live_dma_maps == 0);
    /* budget_tail_idx == 0 must not underflow in wed_rx_bm_exit */
    wed->res_ctrl.rx_ctrl.budget_tail_idx = 0;
    wed_rx_bm_exit(wed);
    assert(g_live_os_allocs == 0 && g_double_frees == 0);
    token_rx_deinit(&g_token_cb);

    /* 7) TX BM grp_info_alloc: GFP_KERNEL vs GFP_ATOMIC and dma_mapping_error leak fix */
    reset_stats();
    struct wed_buf_res tx_res = { .pkt_len = 1712, .dmad_len = 16, .fd_len = 128 };
    tx_res.des_buf.alloc_va = calloc(1, 16 * 8); tx_res.des_buf.alloc_pa = 0x10000;
    tx_res.fbuf.alloc_va = calloc(1, 128 * 8); tx_res.fbuf.alloc_pa = 0x20000;
    struct list_head tx_head;
    INIT_LIST_HEAD(&tx_head);
    g_fail_dma_at = g_dma_calls + 2;
    rc = grp_info_alloc(wed, &tx_res, 0, 4, &tx_head, GFP_KERNEL);
    assert(rc < 0 && g_kernel_gfp_frags == 3 && g_atomic_gfp_frags == 0);
    assert(g_live_frags == 0 && g_live_dma_maps == 0 && g_live_os_allocs == 0);
    free(tx_res.des_buf.alloc_va); free(tx_res.fbuf.alloc_va);

    /* 8) mt_wlan_hook_call error propagation */
    struct mt_wlan_hook_ops op1 = { .name = "ok", .fun = hook_ok, .hooks = (1u << 0) };
    struct mt_wlan_hook_ops op2 = { .name = "fail", .fun = hook_fail, .hooks = (1u << 0) };
    wlan_hook.hook_head.Next = &op1.list; op1.list.Prev = &wlan_hook.hook_head;
    op1.list.Next = &op2.list; op2.list.Prev = &op1.list;
    op2.list.Next = &wlan_hook.hook_head; wlan_hook.hook_head.Prev = &op2.list;
    assert(mt_wlan_hook_call(0, NULL, NULL) == 1);
    op2.fun = hook_ok;
    assert(mt_wlan_hook_call(0, NULL, NULL) == 0);

    /* 9) MT7986 2.13 MiB firmware load uses vmalloc/vfree, never kmalloc */
    reset_stats();
    RTMP_ADAPTER ad;
    memset(&ad, 0, sizeof(ad));
    struct img_source *src = &ad.MCUCtrl.fwdl_ctrl.fw_profile[0].source;
    src->bin_name = "WIFI_RAM_CODE_MT7986.bin";
    os_load_code_from_bin(&ad, &src->img_ptr, src->bin_name, &src->img_len);
    assert(src->img_ptr != NULL && src->img_len == 2229264);
    assert(src->img_ptr[0] == 0x5A && src->img_ptr[2229263] == 0xA5);
    assert(g_vmalloc_calls == 1 && g_kmalloc_fw_calls == 0);
    src->applied_method = BIN_METHOD;
    vmalloc_fw_ptr = src->img_ptr;
    free_fw_buf(&ad);
    assert(src->img_ptr == NULL && g_vfree_calls == 1);

    /* 10) DYN_RXBM pre-alloc: budget_idx=0 succeeds, budget_idx=1 fails mid-way -> wed_rx_budget_ring_exit runs cleanly */
    reset_stats();
    init_token_table(512, 0);
    memset(&warp, 0, sizeof(warp));
    memset(&sw_conf, 0, sizeof(sw_conf));
    sw_conf.rxbm.enable = true;
    sw_conf.rxbm.vld_group = 1;    /* primary pkt_num = 128 */
    sw_conf.rxbm.max_group = 4;    /* rx_bm_max = 512 -> extra ring_num = 3 */
    sw_conf.rxbm.alt_quota = 1;    /* extra ring_len = 128 */
    sw_conf.rxbm.budget_limit = 2; /* pre-alloc budget_idx = 0, 1 */
    wed = &warp.wed;
    wed->pdev = &pdev; wed->warp = &warp; wed->sw_conf = &sw_conf;
    wed->sub_ver = 2;
    warp.wifi.ops = &wops;
    warp.wifi.hw.hif_dev = &hif_dev;
    warp.wifi.hw.hw_rx_token_num = 512;
    warp.wifi.hw.rx_pkt_size = 1712;
    /* Fail at frag #128 (primary) + #128 (budget 0) + #50 (mid budget 1) = 306 */
    g_fail_frag_at = g_frag_calls + 306;
    rc = wed_rx_bm_init(wed, &warp.wifi.hw);
    assert(rc < 0);
    assert(g_kernel_gfp_frags == 307 && g_atomic_gfp_frags == 0);
    /* Primary (128) + budget_idx=0 (128) were registered to mt_wifi; budget_idx=1's 50 frags were rolled back */
    assert(atomic_read(&g_token_cb.rx_que.cur_free_idx) == 256);
    assert(g_live_frags == 256 && g_live_dma_maps == 256);
    assert(g_live_desc_allocs == 0 && g_live_os_allocs == 0);
    assert(wed->res_ctrl.rx_ctrl.budget_tail_idx == 0);
    wed_rx_bm_exit(wed); /* idempotent second exit */
    token_rx_deinit(&g_token_cb);
    assert(g_live_frags == 0 && g_live_dma_maps == 0 && g_null_frees == 0 && g_double_frees == 0 && g_bad_unmaps == 0);

    printf("ALL_TESTS_PASSED\n");
    return 0;
}
'''

    # Route vfree in free_fw_buf to vfree_track so we distinguish fw vfree from ring cell vfree
    extracted = extracted.replace("vfree(src->img_ptr);", "vfree_track(src->img_ptr);")

    with tempfile.TemporaryDirectory(prefix="ax6000-wifi-reload-") as tmp:
        path = Path(tmp)
        c_file = path / "test_reload.c"
        bin_file = path / "test_reload"
        c_file.write_text(prelude + "\n" + extracted + "\n" + tests)
        subprocess.run(
            ["cc", "-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror",
             "-Wno-unused-variable", "-Wno-unused-parameter", "-Wno-unused-but-set-variable",
             "-fsanitize=undefined,address", "-fno-omit-frame-pointer",
             str(c_file), "-o", str(bin_file)],
            check=True,
        )
        out = subprocess.check_output([str(bin_file)], text=True).strip()
        assert out == "ALL_TESTS_PASSED", out

    print(json.dumps({
        "wifi_reload_safety_cases": 10,
        "mt7986_fw_vmalloc_verified": True,
        "rxbm_gfp_kernel_init_and_atomic_tasklet_verified": True,
        "pre_and_post_registration_ownership_zero_leak_zero_double_free": True,
        "hif_hook_error_propagation_verified": True,
        "scope": "actual patched C functions under GCC ASan+UBSan with host kernel/DMA doubles; device live reload still requires matching firmware build and flash",
    }))


if __name__ == "__main__":
    main()

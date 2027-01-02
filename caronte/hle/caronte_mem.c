/* Implementación C11 de los SVCs de memoria de Horizon OS (0x01, 0x02, 0x1E..0x20).
 *
 * ABI de registros ARM11 verificado contra 3DBrew y wrappers reales de 3DS:
 *   0x01 ControlMemory:     in  r0=op, r1=addr0, r2=addr1, r3=size, r4=perm
 *                           out r0=Result, r1=out_addr
 *   0x02 QueryMemory:       in  r2=addr
 *                           out r0=Result, r1=base, r2=size, r3=perm, r4=state, r5=flags
 *   0x1E CreateMemoryBlock: in  r0=other_perm, r1=addr, r2=size, r3=my_perm
 *                           out r0=Result, r1=handle
 *   0x1F MapMemoryBlock:    in  r0=handle, r1=addr, r2=my_perm, r3=other_perm
 *                           out r0=Result
 *   0x20 UnmapMemoryBlock:  in  r0=handle, r1=addr
 *                           out r0=Result
 */

#include "caronte_mem.h"

#include <stddef.h>
#include <string.h>

static int is_page_aligned(uint32_t val) {
    return (val & (CARONTE_MEM_PAGE_SIZE - 1u)) == 0u;
}

static int valid_rw_perm(uint32_t perm) {
    /* En ARM11/3DS no existe permiso solo-escritura (W=2) ni X en ControlMemory/MapMemoryBlock. */
    return (perm == CARONTE_MEMPERM_NONE || perm == CARONTE_MEMPERM_R || perm == CARONTE_MEMPERM_RW);
}

static int ranges_overlap(uint32_t a_start, uint32_t a_size, uint32_t b_start, uint32_t b_size) {
    uint64_t a_end = (uint64_t)a_start + (uint64_t)a_size;
    uint64_t b_end = (uint64_t)b_start + (uint64_t)b_size;
    return ((uint64_t)a_start < b_end) && ((uint64_t)b_start < a_end);
}

static int range_inside(uint32_t addr, uint32_t size, uint32_t base, uint32_t limit_size) {
    if (addr < base) {
        return 0;
    }
    uint32_t off = addr - base;
    return (off <= limit_size && size <= limit_size - off);
}

static void zero_ram_if_mapped(
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    uint32_t addr,
    uint32_t size
) {
    if (!mem || size == 0u) {
        return;
    }
    if (range_inside(addr, size, mem_base, mem_size)) {
        memset(mem + (addr - mem_base), 0, size);
    }
}

static int has_overlap(const CaronteMem *mgr, uint32_t addr, uint32_t size) {
    for (uint32_t i = 0u; i < CARONTE_MEM_MAX_REGIONS; i++) {
        if (mgr->regions[i].active
            && ranges_overlap(addr, size, mgr->regions[i].base, mgr->regions[i].size)) {
            return 1;
        }
    }
    return 0;
}

static CaronteMemRegion *alloc_region(CaronteMem *mgr) {
    for (uint32_t i = 0u; i < CARONTE_MEM_MAX_REGIONS; i++) {
        if (!mgr->regions[i].active) {
            memset(&mgr->regions[i], 0, sizeof(mgr->regions[i]));
            return &mgr->regions[i];
        }
    }
    return NULL;
}

static CaronteMemRegion *find_region_exact(CaronteMem *mgr, uint32_t addr, uint32_t size) {
    for (uint32_t i = 0u; i < CARONTE_MEM_MAX_REGIONS; i++) {
        if (mgr->regions[i].active && mgr->regions[i].base == addr && mgr->regions[i].size == size) {
            return &mgr->regions[i];
        }
    }
    return NULL;
}

static const CaronteMemRegion *find_region_containing(const CaronteMem *mgr, uint32_t addr) {
    for (uint32_t i = 0u; i < CARONTE_MEM_MAX_REGIONS; i++) {
        const CaronteMemRegion *r = &mgr->regions[i];
        if (r->active && range_inside(addr, 1u, r->base, r->size)) {
            return r;
        }
    }
    return NULL;
}

static CaronteMemBlock *find_block(CaronteMem *mgr, uint32_t handle) {
    if (handle == 0u) {
        return NULL;
    }
    for (uint32_t i = 0u; i < CARONTE_MEM_MAX_BLOCKS; i++) {
        if (mgr->blocks[i].active && mgr->blocks[i].handle == handle) {
            return &mgr->blocks[i];
        }
    }
    return NULL;
}

static CaronteMemBlock *alloc_block(CaronteMem *mgr) {
    for (uint32_t i = 0u; i < CARONTE_MEM_MAX_BLOCKS; i++) {
        if (!mgr->blocks[i].active) {
            memset(&mgr->blocks[i], 0, sizeof(mgr->blocks[i]));
            return &mgr->blocks[i];
        }
    }
    return NULL;
}

static void handle_control_memory(
    CaronteMem *mgr,
    CaronteCpu *cpu,
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size
) {
    uint32_t op = cpu->r[0];
    uint32_t addr0 = cpu->r[1];
    uint32_t size = cpu->r[3];
    uint32_t perm = cpu->r[4];
    uint32_t base_op = op & 0xFFu;
    uint32_t is_linear = (op & CARONTE_MEMOP_LINEAR) != 0u;

    if (size == 0u || !is_page_aligned(size) || (!is_linear && !is_page_aligned(addr0))) {
        cpu->r[0] = CARONTE_RES_MISALIGNED;
        return;
    }

    switch (base_op) {
    case CARONTE_MEMOP_COMMIT: {
        if (!valid_rw_perm(perm)) {
            cpu->r[0] = CARONTE_RES_INVALID_ENUM;
            return;
        }
        uint32_t target = addr0;
        uint32_t state = CARONTE_MEMSTATE_PRIVATE;
        if (is_linear) {
            /* El kernel ignora addr0 (salvo validación) y asigna una franja contigua del heap lineal. */
            if (addr0 != 0u && !is_page_aligned(addr0)) {
                cpu->r[0] = CARONTE_RES_MISALIGNED;
                return;
            }
            if (!range_inside(mgr->linear_cursor, size, mgr->linear_base, mgr->linear_size)) {
                cpu->r[0] = CARONTE_RES_OUT_OF_MEMORY;
                return;
            }
            target = mgr->linear_cursor;
            state = CARONTE_MEMSTATE_CONTINUOUS;
        } else {
            if (!range_inside(target, size, mgr->heap_base, mgr->heap_size)) {
                cpu->r[0] = CARONTE_RES_INVALID_ADDRESS;
                return;
            }
            if (has_overlap(mgr, target, size)) {
                cpu->r[0] = CARONTE_RES_OUT_OF_MEMORY;
                return;
            }
        }
        CaronteMemRegion *reg = alloc_region(mgr);
        if (!reg) {
            cpu->r[0] = CARONTE_RES_OUT_OF_MEMORY;
            return;
        }
        reg->active = 1u;
        reg->base = target;
        reg->size = size;
        reg->permission = perm;
        reg->state = state;
        if (is_linear) {
            mgr->linear_cursor += size;
        }
        zero_ram_if_mapped(mem, mem_base, mem_size, target, size);
        cpu->r[0] = CARONTE_RES_OK;
        cpu->r[1] = target;
        return;
    }

    case CARONTE_MEMOP_FREE: {
        CaronteMemRegion *reg = find_region_exact(mgr, addr0, size);
        if (!reg || reg->state == CARONTE_MEMSTATE_SHARED) {
            cpu->r[0] = CARONTE_RES_INVALID_ADDRESS;
            return;
        }
        memset(reg, 0, sizeof(*reg));
        cpu->r[0] = CARONTE_RES_OK;
        cpu->r[1] = addr0;
        return;
    }

    case CARONTE_MEMOP_PROTECT: {
        if (!valid_rw_perm(perm)) {
            cpu->r[0] = CARONTE_RES_INVALID_ENUM;
            return;
        }
        CaronteMemRegion *reg = find_region_exact(mgr, addr0, size);
        if (!reg) {
            cpu->r[0] = CARONTE_RES_INVALID_ADDRESS;
            return;
        }
        reg->permission = perm;
        cpu->r[0] = CARONTE_RES_OK;
        cpu->r[1] = addr0;
        return;
    }

    default:
        cpu->r[0] = CARONTE_RES_NOT_IMPLEMENTED;
        return;
    }
}

static void handle_query_memory(CaronteMem *mgr, CaronteCpu *cpu) {
    uint32_t addr = cpu->r[2];
    const CaronteMemRegion *reg = find_region_containing(mgr, addr);
    cpu->r[0] = CARONTE_RES_OK;
    if (reg) {
        cpu->r[1] = reg->base;
        cpu->r[2] = reg->size;
        cpu->r[3] = reg->permission;
        cpu->r[4] = reg->state;
        cpu->r[5] = 0u;
    } else {
        cpu->r[1] = addr & ~(CARONTE_MEM_PAGE_SIZE - 1u);
        cpu->r[2] = CARONTE_MEM_PAGE_SIZE;
        cpu->r[3] = CARONTE_MEMPERM_NONE;
        cpu->r[4] = CARONTE_MEMSTATE_FREE;
        cpu->r[5] = 0u;
    }
}

static void handle_create_memory_block(CaronteMem *mgr, CaronteCpu *cpu) {
    uint32_t other_perm = cpu->r[0];
    uint32_t addr = cpu->r[1];
    uint32_t size = cpu->r[2];
    uint32_t my_perm = cpu->r[3];

    if (size == 0u || !is_page_aligned(size) || (addr != 0u && !is_page_aligned(addr))) {
        cpu->r[0] = CARONTE_RES_MISALIGNED;
        return;
    }
    if (!valid_rw_perm(my_perm)
        || (other_perm != CARONTE_MEMPERM_DONTCARE && !valid_rw_perm(other_perm))) {
        cpu->r[0] = CARONTE_RES_INVALID_ENUM;
        return;
    }
    CaronteMemBlock *blk = alloc_block(mgr);
    if (!blk) {
        cpu->r[0] = CARONTE_RES_OUT_OF_HANDLES;
        return;
    }
    uint32_t handle = 0u;
    uint32_t res = caronte_hle_create_memblock(mgr->hle, &handle);
    if (res != CARONTE_RES_OK) {
        cpu->r[0] = res;
        return;
    }
    blk->active = 1u;
    blk->handle = handle;
    blk->size = size;
    cpu->r[0] = CARONTE_RES_OK;
    cpu->r[1] = handle;
}

static void handle_map_memory_block(
    CaronteMem *mgr,
    CaronteCpu *cpu,
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size
) {
    uint32_t handle = cpu->r[0];
    uint32_t addr = cpu->r[1];
    uint32_t my_perm = cpu->r[2];
    uint32_t other_perm = cpu->r[3];

    if (addr == 0u || !is_page_aligned(addr)) {
        cpu->r[0] = CARONTE_RES_MISALIGNED;
        return;
    }
    if (!valid_rw_perm(my_perm)
        || (other_perm != CARONTE_MEMPERM_DONTCARE && !valid_rw_perm(other_perm))) {
        cpu->r[0] = CARONTE_RES_INVALID_ENUM;
        return;
    }
    CaronteMemBlock *blk = find_block(mgr, handle);
    int alive = caronte_hle_has_handle(mgr->hle, handle, CARONTE_OBJ_MEMBLOCK)
        || caronte_hle_has_handle(mgr->hle, handle, CARONTE_OBJ_SESSION);
    if (!blk || !alive) {
        cpu->r[0] = CARONTE_RES_INVALID_HANDLE;
        return;
    }
    if (blk->mapped || has_overlap(mgr, addr, blk->size)) {
        cpu->r[0] = CARONTE_RES_INVALID_ADDRESS;
        return;
    }
    CaronteMemRegion *reg = alloc_region(mgr);
    if (!reg) {
        cpu->r[0] = CARONTE_RES_OUT_OF_MEMORY;
        return;
    }
    reg->active = 1u;
    reg->base = addr;
    reg->size = blk->size;
    reg->permission = my_perm;
    reg->state = CARONTE_MEMSTATE_SHARED;
    reg->block_handle = handle;
    blk->mapped = 1u;
    blk->mapped_addr = addr;
    zero_ram_if_mapped(mem, mem_base, mem_size, addr, blk->size);
    cpu->r[0] = CARONTE_RES_OK;
}

static void handle_unmap_memory_block(CaronteMem *mgr, CaronteCpu *cpu) {
    uint32_t handle = cpu->r[0];
    uint32_t addr = cpu->r[1];

    if (!is_page_aligned(addr)) {
        cpu->r[0] = CARONTE_RES_MISALIGNED;
        return;
    }
    CaronteMemBlock *blk = find_block(mgr, handle);
    if (!blk || !blk->mapped || blk->mapped_addr != addr) {
        cpu->r[0] = CARONTE_RES_INVALID_HANDLE;
        return;
    }
    CaronteMemRegion *reg = find_region_exact(mgr, addr, blk->size);
    if (reg && reg->block_handle == handle) {
        memset(reg, 0, sizeof(*reg));
    }
    blk->mapped = 0u;
    blk->mapped_addr = 0u;
    cpu->r[0] = CARONTE_RES_OK;
}

static void mem_dispatch_svc(
    void *user_data,
    CaronteCpu *cpu,
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    uint32_t imm
) {
    CaronteMem *mgr = (CaronteMem *)user_data;
    if (!mgr || !cpu) {
        return;
    }
    switch (imm) {
    case 0x01u:
        handle_control_memory(mgr, cpu, mem, mem_base, mem_size);
        return;
    case 0x02u:
        handle_query_memory(mgr, cpu);
        return;
    case 0x1Eu:
        handle_create_memory_block(mgr, cpu);
        return;
    case 0x1Fu:
        handle_map_memory_block(mgr, cpu, mem, mem_base, mem_size);
        return;
    case 0x20u:
        handle_unmap_memory_block(mgr, cpu);
        return;
    default:
        cpu->r[0] = CARONTE_RES_NOT_IMPLEMENTED;
        return;
    }
}

int caronte_mem_init(
    CaronteMem *mgr,
    CaronteHleContext *hle,
    uint32_t heap_base,
    uint32_t heap_size,
    uint32_t linear_base,
    uint32_t linear_size
) {
    if (!mgr || !hle) {
        return 0;
    }
    if (!is_page_aligned(heap_base) || !is_page_aligned(heap_size)
        || !is_page_aligned(linear_base) || !is_page_aligned(linear_size)) {
        return 0;
    }
    memset(mgr, 0, sizeof(*mgr));
    mgr->hle = hle;
    mgr->heap_base = heap_base;
    mgr->heap_size = heap_size;
    mgr->linear_base = linear_base;
    mgr->linear_size = linear_size;
    mgr->linear_cursor = linear_base;
    hle->callbacks.mem_user_data = mgr;
    hle->callbacks.on_memory_svc = mem_dispatch_svc;
    return 1;
}

int caronte_mem_register_shared_block(
    CaronteMem *mgr,
    uint32_t handle,
    uint32_t size
) {
    if (!mgr || handle == 0u || size == 0u || !is_page_aligned(size)) {
        return 0;
    }
    if (find_block(mgr, handle)) {
        return 1;
    }
    CaronteMemBlock *blk = alloc_block(mgr);
    if (!blk) {
        return 0;
    }
    blk->active = 1u;
    blk->handle = handle;
    blk->size = size;
    return 1;
}

#ifndef CARONTE_MEM_H
#define CARONTE_MEM_H

/* Gestor de memoria virtual y bloques compartidos de Horizon OS en C11 puro.
 *
 * Decisión de proyecto: separar ControlMemory/QueryMemory/MapMemoryBlock de
 * caronte_hle.c mantiene el núcleo base ligero e independiente y permite
 * evolucionar hacia un mapeo completo de regiones (heap, lineal, VRAM y SHM)
 * sin alterar los servicios IPC existentes.
 */

#include "caronte_hle.h"

#define CARONTE_MEM_PAGE_SIZE 0x1000u
#define CARONTE_MEM_MAX_REGIONS 128u
#define CARONTE_MEM_MAX_BLOCKS 64u

/* enum MemoryOperation (3DBrew / Memory_Management) */
#define CARONTE_MEMOP_FREE 1u
#define CARONTE_MEMOP_RESERVE 2u
#define CARONTE_MEMOP_COMMIT 3u
#define CARONTE_MEMOP_MAP 4u
#define CARONTE_MEMOP_UNMAP 5u
#define CARONTE_MEMOP_PROTECT 6u
#define CARONTE_MEMOP_LINEAR 0x10000u

/* enum MemoryPermission */
#define CARONTE_MEMPERM_NONE 0u
#define CARONTE_MEMPERM_R 1u
#define CARONTE_MEMPERM_W 2u
#define CARONTE_MEMPERM_RW 3u
#define CARONTE_MEMPERM_DONTCARE 0x10000000u

/* enum MemoryState */
#define CARONTE_MEMSTATE_FREE 0u
#define CARONTE_MEMSTATE_RESERVED 1u
#define CARONTE_MEMSTATE_PRIVATE 5u
#define CARONTE_MEMSTATE_SHARED 6u
#define CARONTE_MEMSTATE_CONTINUOUS 7u

typedef struct {
    uint32_t active;
    uint32_t base;
    uint32_t size;
    uint32_t permission;
    uint32_t state;
    uint32_t block_handle;
} CaronteMemRegion;

typedef struct {
    uint32_t active;
    uint32_t handle;
    uint32_t size;
    uint32_t mapped;
    uint32_t mapped_addr;
} CaronteMemBlock;

typedef struct {
    CaronteHleContext *hle;
    uint32_t heap_base;
    uint32_t heap_size;
    uint32_t linear_base;
    uint32_t linear_size;
    uint32_t linear_cursor;
    CaronteMemRegion regions[CARONTE_MEM_MAX_REGIONS];
    CaronteMemBlock blocks[CARONTE_MEM_MAX_BLOCKS];
} CaronteMem;

int caronte_mem_init(
    CaronteMem *mgr,
    CaronteHleContext *hle,
    uint32_t heap_base,
    uint32_t heap_size,
    uint32_t linear_base,
    uint32_t linear_size
);

int caronte_mem_register_shared_block(
    CaronteMem *mgr,
    uint32_t handle,
    uint32_t size
);

#endif /* CARONTE_MEM_H */

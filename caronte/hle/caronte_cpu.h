#ifndef CARONTE_CPU_H
#define CARONTE_CPU_H

#include <stdint.h>

typedef struct {
    uint32_t r[16];
    uint32_t s[32];
    uint32_t cpsr;
    uint32_t fpscr;
    uint32_t tls;
    uint32_t exclusive_addr;
    uint32_t exclusive_valid;
} CaronteCpu;

void caronte_fn(CaronteCpu *cpu, uint8_t *mem, uint32_t mem_base, uint32_t mem_size);
void caronte_svc(CaronteCpu *cpu, uint8_t *mem, uint32_t mem_base, uint32_t mem_size, uint32_t imm);

#endif /* CARONTE_CPU_H */

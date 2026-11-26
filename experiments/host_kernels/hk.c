/* Host-kernel benchmark harness (stage-1 measurement; see README.md).
 *
 * hk --cpus 0-31 --configs FILE --out samples.csv --launch N --build TAG
 * hk --cpus 0-31 --check DIR      (correctness dump, compared by check.py)
 *
 * One process = one launch. A persistent pool of pinned threads (thread 0 is
 * the master) executes one "phase" per dispatch; the timed interval runs from
 * just before the master wakes the workers to the moment the master observes
 * that every thread has finished its share (dispatch + work + barrier).
 * After its share each thread runs a dependent-add frequency probe (outside
 * the timed interval). */
#define _GNU_SOURCE
#include <errno.h>
#include <linux/futex.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

#include "kernels.h"

#define KiB (1024ull)
#define MiB (1024ull * KiB)
#define GiB (1024ull * MiB)
#define MAXT 128

static double now_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC_RAW, &ts);
    return ts.tv_sec * 1e9 + ts.tv_nsec;
}

/* ------------------------------------------------------- frequency probe */
/* 8 dependent 64-bit ADDs per iteration (latency 1 cycle each on every x86
 * core, incl. Zen 4/5); the loop counter runs in parallel. cycles = 8*n. */
#define PROBE_N 5000
static double probe_ghz(void) {
    double t0 = now_ns();
    uint64_t x = 0, n = PROBE_N;
    __asm__ volatile("1:\n\t"
                     ".rept 8\n\tadd $1, %[x]\n\t.endr\n\t"
                     "dec %[n]\n\tjnz 1b\n"
                     : [x] "+r"(x), [n] "+r"(n)
                     :
                     : "cc");
    double t1 = now_ns();
    return 8.0 * PROBE_N / (t1 - t0);
}

/* ------------------------------------------------------------ thread pool */
typedef void (*job_fn)(int t, void *arg);
static struct {
    int T;
    int cpus[MAXT];
    pthread_t th[MAXT];
    _Atomic int gen;
    _Atomic int done_k, done_all;
    job_fn fn;
    void *arg;
    int spin, prev_spin;
    int quit;
    double ghz[MAXT];
    unsigned mxcsr[MAXT];
} P;

static void pin(int cpu) {
    cpu_set_t s;
    CPU_ZERO(&s);
    CPU_SET(cpu, &s);
    if (pthread_setaffinity_np(pthread_self(), sizeof s, &s)) {
        perror("setaffinity");
        exit(1);
    }
}
static void set_ftz_daz(int t) {
    _mm_setcsr(_mm_getcsr() | 0x8040); /* FTZ (bit 15) | DAZ (bit 6) */
    P.mxcsr[t] = _mm_getcsr();
}

static void *worker(void *a) {
    int t = (int)(long)a;
    pin(P.cpus[t]);
    set_ftz_daz(t);
    int last = 0;
    for (;;) {
        if (P.spin) {
            while (atomic_load_explicit(&P.gen, memory_order_acquire) == last) _mm_pause();
        } else {
            while (atomic_load_explicit(&P.gen, memory_order_acquire) == last)
                syscall(SYS_futex, &P.gen, FUTEX_WAIT_PRIVATE, last, NULL, NULL, 0);
        }
        last = atomic_load_explicit(&P.gen, memory_order_acquire);
        if (P.quit) return NULL;
        P.fn(t, P.arg);
        atomic_fetch_sub_explicit(&P.done_k, 1, memory_order_release);
        P.ghz[t] = probe_ghz();
        atomic_fetch_sub_explicit(&P.done_all, 1, memory_order_release);
    }
}

static void pool_start(void) {
    pin(P.cpus[0]);
    set_ftz_daz(0);
    for (int t = 1; t < P.T; t++) pthread_create(&P.th[t], NULL, worker, (void *)(long)t);
}

/* returns timed ns; P.ghz[] holds the per-thread probe of this dispatch */
static double pool_run(job_fn fn, void *arg) {
    P.fn = fn;
    P.arg = arg;
    atomic_store(&P.done_k, P.T);
    atomic_store(&P.done_all, P.T);
    double t0 = now_ns();
    atomic_fetch_add_explicit(&P.gen, 1, memory_order_release);
    if (!P.spin || P.prev_spin == 0) syscall(SYS_futex, &P.gen, FUTEX_WAKE_PRIVATE, MAXT, NULL, NULL, 0);
    P.prev_spin = P.spin;
    fn(0, arg);
    atomic_fetch_sub_explicit(&P.done_k, 1, memory_order_release);
    while (atomic_load_explicit(&P.done_k, memory_order_acquire)) _mm_pause();
    double t1 = now_ns();
    P.ghz[0] = probe_ghz();
    atomic_fetch_sub_explicit(&P.done_all, 1, memory_order_release);
    while (atomic_load_explicit(&P.done_all, memory_order_acquire)) _mm_pause();
    return t1 - t0;
}

static void pool_stop(void) {
    P.quit = 1;
    atomic_fetch_add(&P.gen, 1);
    syscall(SYS_futex, &P.gen, FUTEX_WAKE_PRIVATE, MAXT, NULL, NULL, 0);
    for (int t = 1; t < P.T; t++) pthread_join(P.th[t], NULL);
}

/* -------------------------------------------------------------- RNG/fill */
static inline uint64_t xs(uint64_t *s) {
    uint64_t x = *s;
    x ^= x >> 12;
    x ^= x << 25;
    x ^= x >> 27;
    *s = x;
    return x * 0x2545F4914F6CDD1DULL;
}

enum { K_SCORE_PS, K_CONTEXT_PS, K_OPERAND, K_S, K_SCORES_F32, K_NONE, NKIND };
static const char *KIND_NAME[] = {"score_ps", "context_ps", "operand", "s", "scores_f32", "none"};
static const char *FMT_NAME[] = {"e4m3", "e5m2", "int8"};
static char g_input_dir[512] = "inputs";

/* 65536-entry inverse-CDF table per (fmt, kind) from inputs/hist_*.txt, with
 * 1% of uniformly drawn finite non-NaN codes (not for the S kind). */
static uint8_t *cdf_tab[3][4];
static int finite_code(int fmt, int b) {
    int m = b & 0x7F;
    if (fmt == F_E4M3) return m != 0x7F;
    if (fmt == F_E5M2) return m < 0x7C;
    return 1;
}
static uint8_t *get_cdf(int fmt, int kind) {
    if (cdf_tab[fmt][kind]) return cdf_tab[fmt][kind];
    char path[700];
    snprintf(path, sizeof path, "%s/hist_%s_%s.txt", g_input_dir, FMT_NAME[fmt], KIND_NAME[kind]);
    FILE *f = fopen(path, "r");
    if (!f) {
        fprintf(stderr, "missing %s (run gen_inputs.py)\n", path);
        exit(1);
    }
    double w[256], tot = 0;
    for (int i = 0; i < 256; i++) {
        long long v;
        if (fscanf(f, "%lld", &v) != 1) exit(1);
        w[i] = (double)v;
        tot += w[i];
    }
    fclose(f);
    double mix = kind == K_S ? 0.0 : 0.01;
    int nfin = 0;
    for (int i = 0; i < 256; i++) nfin += finite_code(fmt, i);
    double p[256];
    for (int i = 0; i < 256; i++) p[i] = (1 - mix) * w[i] / tot + (finite_code(fmt, i) ? mix / nfin : 0);
    uint8_t *tab = malloc(65536);
    double c = 0;
    int j = 0;
    for (int i = 0; i < 256; i++) {
        c += p[i];
        int lim = (int)(c * 65536 + 0.5);
        if (i == 255) lim = 65536;
        while (j < lim) tab[j++] = (uint8_t)i;
    }
    cdf_tab[fmt][kind] = tab;
    return tab;
}

static float dec_scalar(int fmt, uint8_t b) {
    if (fmt == F_INT8) return (float)(int8_t)b;
    int m = b & 0x7F, s = b >> 7;
    uint32_t f;
    if (fmt == F_E4M3) {
        if (m < 8) f = 0;
        else if (m == 0x7F) f = 0x7FC00000;
        else f = ((uint32_t)m << 20) + (120u << 23);
    } else {
        if (m < 4) f = 0;
        else if (m >= 0x7C) f = ((uint32_t)m << 21) + 0x70000000u;
        else f = ((uint32_t)m << 21) + 0x38000000u;
    }
    f |= (uint32_t)s << 31;
    float r;
    memcpy(&r, &f, 4);
    return r;
}
static uint16_t bf16_of(int fmt, uint8_t b) {
    float x = dec_scalar(fmt, b);
    uint32_t u;
    memcpy(&u, &x, 4);
    return (uint16_t)(u >> 16); /* exact: FP8 values have <= 3 mantissa bits */
}

typedef struct {
    uint8_t *p;
    size_t n;
    const uint8_t *tab;
    uint64_t seed;
    const float *base_f;
    size_t base_n;
    int mode; /* 0 bytes from tab, 1 zero, 2 replicate float base */
} fill_t;
static void fill_job(int t, void *a) {
    fill_t *f = a;
    size_t lo = f->n * t / P.T, hi = f->n * (t + 1) / P.T;
    if (f->mode == 1) {
        memset(f->p + lo, 0, hi - lo);
        return;
    }
    if (f->mode == 2) {
        float *q = (float *)f->p;
        size_t nf = f->n / 4, a0 = nf * t / P.T, a1 = nf * (t + 1) / P.T;
        for (size_t i = a0; i < a1; i++) q[i] = f->base_f[i % f->base_n];
        return;
    }
    uint64_t s = f->seed * 0x9E3779B97F4A7C15ULL + t * 7919 + 1;
    for (size_t i = lo; i < hi; i += 4) {
        uint64_t r = xs(&s);
        for (int k = 0; k < 4 && i + k < hi; k++) f->p[i + k] = f->tab[(r >> (16 * k)) & 0xFFFF];
    }
}
static void fill_bytes(uint8_t *p, size_t n, int fmt, int kind, uint64_t seed) {
    fill_t f = {p, n, get_cdf(fmt, kind), seed, NULL, 0, 0};
    pool_run(fill_job, &f);
}
static void fill_zero(void *p, size_t n) {
    fill_t f = {p, n, NULL, 0, NULL, 0, 1};
    pool_run(fill_job, &f);
}
/* realistic FP32 scores: sum of 128 decoded Score partial sums (d = 1) */
static float *score_base[3];
#define SCORE_BASE_N (1u << 20)
typedef struct {
    float *o;
    int fmt;
    const uint8_t *tab;
} sb_t;
static void sb_job(int t, void *a) {
    sb_t *s = a;
    size_t lo = (size_t)SCORE_BASE_N * t / P.T, hi = (size_t)SCORE_BASE_N * (t + 1) / P.T;
    uint64_t st = 0xABCDEF12345ULL + t * 104729;
    for (size_t i = lo; i < hi; i++) {
        float acc = 0;
        for (int c = 0; c < 128; c++) acc += dec_scalar(s->fmt, s->tab[xs(&st) & 0xFFFF]);
        s->o[i] = acc;
    }
}
static const float *get_score_base(int fmt) {
    if (!score_base[fmt]) {
        score_base[fmt] = aligned_alloc(64, SCORE_BASE_N * 4);
        sb_t s = {score_base[fmt], fmt, get_cdf(fmt, K_SCORE_PS)};
        pool_run(sb_job, &s);
    }
    return score_base[fmt];
}
static void fill_scores(float *p, size_t nbytes, int fmt) {
    fill_t f = {(uint8_t *)p, nbytes, NULL, 0, get_score_base(fmt), SCORE_BASE_N, 2};
    pool_run(fill_job, &f);
}

/* ---------------------------------------------------------------- configs */
enum {
    KN_ACC_SCORE, KN_ACC_CONTEXT, KN_SOFTMAX, KN_PHASE_SOFTMAX, KN_BASE_SCORE, KN_BASE_CONTEXT,
    KN_NAIVE_SCORE, KN_NAIVE_CONTEXT, KN_TRANSPOSE, KN_READBW, KN_NOOP, KN_PEAK_DPBUSD, KN_PEAK_DPBF16,
    KN_PEAK_ADDPS, KN_PEAK_PADDD, NKN
};
static const char *KN_NAME[] = {"acc_score", "acc_context", "softmax", "phase_softmax", "base_score",
                                "base_context", "naive_score", "naive_context", "transpose_v2h", "readbw",
                                "noop", "peak_dpbusd", "peak_dpbf16", "peak_addps", "peak_paddd"};
enum { V_LO, V_HI, V_PEAK };
static const char *VAR_NAME[] = {"lo", "hi", "peak"};

typedef struct {
    char id[96];
    int kn, fmt, G, L, d, u, var, spin, reps, warm, ninst;
    char shape[32];
    /* derived */
    int kind;
    size_t in_inst, out_inst; /* bytes per instance (peak: per block) */
    double work_inst;         /* work units per instance (adds, elements, MACs, bytes) */
    const char *unit;
} cfg_t;

static int shape_G(const char *s) {
    if (!strcmp(s, "gpt3-6.7b")) return 1;
    if (!strcmp(s, "llama3.1-8b")) return 4;
    if (!strcmp(s, "llama3.1-70b")) return 8;
    if (!strcmp(s, "none")) return 1;
    fprintf(stderr, "bad shape %s\n", s);
    exit(1);
}
static int lookup(const char *s, const char **names, int n) {
    for (int i = 0; i < n; i++)
        if (!strcmp(s, names[i])) return i;
    fprintf(stderr, "unknown token %s\n", s);
    exit(1);
}

static void derive(cfg_t *c) {
    const int G = c->G, L = c->L, d = c->d;
    c->kind = K_NONE;
    switch (c->kn) {
    case KN_ACC_SCORE:
        c->kind = K_SCORE_PS;
        c->in_inst = (size_t)G * L * (D_HEAD / d);
        c->out_inst = (size_t)G * L * 4;
        c->work_inst = (double)G * L * (D_HEAD / d - 1);
        c->unit = "adds";
        break;
    case KN_ACC_CONTEXT:
        c->kind = K_CONTEXT_PS;
        c->in_inst = (size_t)G * D_HEAD * (L / d);
        c->out_inst = (size_t)G * D_HEAD * 4;
        c->work_inst = (double)G * D_HEAD * (L / d - 1);
        c->unit = "adds";
        break;
    case KN_SOFTMAX:
        c->kind = K_SCORES_F32;
        c->in_inst = (size_t)G * L * 4;
        c->out_inst = (size_t)G * L;
        c->work_inst = (double)G * L;
        c->unit = "elements";
        break;
    case KN_PHASE_SOFTMAX:
        c->kind = K_SCORE_PS;
        c->in_inst = (size_t)G * L * (D_HEAD / d);
        c->out_inst = (size_t)G * L;
        c->work_inst = (double)G * L * (D_HEAD / d - 1);
        c->unit = "adds(+G*L softmax elements)";
        break;
    case KN_BASE_SCORE:
    case KN_NAIVE_SCORE:
    case KN_BASE_CONTEXT:
    case KN_NAIVE_CONTEXT:
        c->kind = K_OPERAND;
        c->in_inst = (size_t)L * D_HEAD;
        c->out_inst = (c->kn == KN_BASE_SCORE || c->kn == KN_NAIVE_SCORE) ? (size_t)G * L * 4 : (size_t)G * D_HEAD * 4;
        c->work_inst = (double)G * L * D_HEAD;
        c->unit = "MACs";
        break;
    case KN_TRANSPOSE:
        c->kind = K_SCORE_PS;
        c->in_inst = (size_t)G * L * (D_HEAD / d);
        c->out_inst = c->in_inst;
        c->work_inst = (double)c->in_inst;
        c->unit = "bytes";
        break;
    case KN_READBW:
        c->kind = K_OPERAND;
        c->in_inst = 16 * MiB;
        c->out_inst = 64;
        c->work_inst = (double)c->in_inst;
        c->unit = "bytes";
        break;
    default:
        c->in_inst = 0;
        c->out_inst = 64;
        c->work_inst = 0;
        c->unit = "ops";
    }
    if (c->var == V_PEAK && (c->kn == KN_ACC_SCORE || c->kn == KN_ACC_CONTEXT || c->kn == KN_SOFTMAX ||
                             c->kn == KN_PHASE_SOFTMAX)) {
        /* peak block = one (instance, query): <= 256 KiB, L2-resident */
        c->in_inst /= G;
        c->out_inst /= G;
        c->work_inst /= G;
    }
}

static int parse_configs(const char *path, cfg_t **out) {
    FILE *f = fopen(path, "r");
    if (!f) {
        perror(path);
        exit(1);
    }
    int n = 0, cap = 64;
    cfg_t *v = malloc(cap * sizeof *v);
    char line[512];
    while (fgets(line, sizeof line, f)) {
        if (line[0] == '#' || line[0] == '\n') continue;
        char id[96], kn[32], fmt[16], shape[32], var[8], mode[8];
        int d, u, reps, warm, mult;
        if (sscanf(line, "%95s %31s %15s %31s %d %d %7s %7s %d %d %d", id, kn, fmt, shape, &d, &u, var, mode, &reps,
                   &warm, &mult) != 11) {
            fprintf(stderr, "bad config line: %s", line);
            exit(1);
        }
        if (n == cap) v = realloc(v, (cap *= 2) * sizeof *v);
        cfg_t *c = &v[n++];
        memset(c, 0, sizeof *c);
        snprintf(c->id, sizeof c->id, "%s", id);
        snprintf(c->shape, sizeof c->shape, "%s", shape);
        c->kn = lookup(kn, KN_NAME, NKN);
        c->fmt = lookup(fmt, FMT_NAME, 3);
        c->var = lookup(var, VAR_NAME, 3);
        c->spin = !strcmp(mode, "spin");
        c->G = shape_G(shape);
        c->L = 2048;
        c->d = d;
        c->u = u;
        c->reps = reps;
        c->warm = warm;
        c->ninst = 128 * mult; /* B*H_kv per socket = 128 for all three shapes */
        derive(c);
    }
    fclose(f);
    *out = v;
    return n;
}

/* ------------------------------------------------------------- phase job */
typedef struct {
    const cfg_t *c;
    uint8_t *in;  /* this repetition's input replica */
    uint8_t *out; /* this repetition's output replica */
    int alias;    /* lo: per-thread window reuse (phase input + output > LO_CAP) */
    size_t win;   /* window bytes (multiple of in_inst) */
    int alias_o;  /* same for outputs */
    size_t win_o;
    const uint8_t *aux;  /* Q (score) or S (context) per instance, hot */
    const float *sscale; /* per (instance, query) S row scale */
    long iters;          /* peak repetitions per dispatch */
    volatile uint64_t sink[MAXT * 8];
} job_t;

#define LO_CAP (96 * MiB)
#define LO_WIN (3 * MiB)

static inline void inst_range(int t, int n, int *a, int *b) {
    *a = (int)((long)n * t / P.T);
    *b = (int)((long)n * (t + 1) / P.T);
}

/* scratch per thread */
static float *g_tmp[MAXT];      /* L floats */
static uint8_t *g_qu[MAXT];     /* 8*128 */
static uint32_t *g_bf[MAXT];    /* 8*L/2 pairs */

/* ---- noinline kernel entry points (one per format, for disassembly) ---- */
#define DEF_ACC(F, NAME) \
    __attribute__((noinline)) static void NAME(const uint8_t *ps, float *o, int nt, int nc, int u) { acc_tiles(F, ps, o, nt, nc, u); }
DEF_ACC(F_E4M3, acc_e4m3)
DEF_ACC(F_E5M2, acc_e5m2)
DEF_ACC(F_INT8, acc_int8)
static void acc_any(int fmt, const uint8_t *ps, float *o, int nt, int nc, int u) {
    if (fmt == F_E4M3) acc_e4m3(ps, o, nt, nc, u);
    else if (fmt == F_E5M2) acc_e5m2(ps, o, nt, nc, u);
    else acc_int8(ps, o, nt, nc, u);
}
#define DEF_SM(F, NAME) \
    __attribute__((noinline)) static float NAME(const float *x, uint8_t *o, float *tmp, int L) { return softmax_row(F, x, o, tmp, L); }
DEF_SM(F_E4M3, sm_e4m3)
DEF_SM(F_E5M2, sm_e5m2)
DEF_SM(F_INT8, sm_int8)
static float sm_any(int fmt, const float *x, uint8_t *o, float *tmp, int L) {
    return fmt == F_E4M3 ? sm_e4m3(x, o, tmp, L) : fmt == F_E5M2 ? sm_e5m2(x, o, tmp, L) : sm_int8(x, o, tmp, L);
}
__attribute__((noinline)) static void bs_i8_any(const uint8_t *qu, const uint8_t *kb, float *o, int L, int G) {
    if (G == 1) bs_i8(qu, kb, o, L, 1, 8);
    else if (G == 4) bs_i8(qu, kb, o, L, 4, 4);
    else bs_i8(qu, kb, o, L, 8, 2);
}
__attribute__((noinline)) static void bc_i8_any(const uint8_t *s, const uint8_t *vb, float *o, const float *sc, int L,
                                                int G) {
    if (G == 1) bc_i8(s, vb, o, sc, L, 1, 8);
    else if (G == 4) bc_i8(s, vb, o, sc, L, 4, 4);
    else bc_i8(s, vb, o, sc, L, 8, 2);
}
#define DEF_BSBF(F, NAME) \
    __attribute__((noinline)) static void NAME(const uint32_t *q, const uint8_t *kb, float *o, int L, int G) { \
        if (G == 1) bs_bf(F, q, kb, o, L, 1, 8);                                                           \
        else if (G == 4) bs_bf(F, q, kb, o, L, 4, 4);                                                      \
        else bs_bf(F, q, kb, o, L, 8, 2);                                                                  \
    }
DEF_BSBF(F_E4M3, bs_bf_e4m3)
DEF_BSBF(F_E5M2, bs_bf_e5m2)
#define DEF_BCBF(F, NAME) \
    __attribute__((noinline)) static void NAME(const uint32_t *s, const uint8_t *vb, float *o, int L, int G) { \
        if (G == 1) bc_bf(F, s, vb, o, L, 1, 8);                                                           \
        else if (G == 4) bc_bf(F, s, vb, o, L, 4, 4);                                                      \
        else bc_bf(F, s, vb, o, L, 8, 2);                                                                  \
    }
DEF_BCBF(F_E4M3, bc_bf_e4m3)
DEF_BCBF(F_E5M2, bc_bf_e5m2)
__attribute__((noinline)) static void tr_v2h_k(const uint8_t *in, uint8_t *out, size_t ng) { tr_v2h(in, out, ng); }

/* naive scalar references (row-major K[L][128], V[L][128]; no vectorisation) */
__attribute__((noinline, optimize("no-tree-vectorize"))) static void naive_score(int fmt, const uint8_t *Q,
                                                                                 const uint8_t *K, float *o, int G,
                                                                                 int L) {
    if (fmt == F_INT8) {
        for (int g = 0; g < G; g++)
            for (int l = 0; l < L; l++) {
                int32_t s = 0;
                for (int i = 0; i < D_HEAD; i++) s += (int8_t)Q[g * D_HEAD + i] * (int8_t)K[(size_t)l * D_HEAD + i];
                o[(size_t)g * L + l] = (float)s;
            }
    } else {
        float lut[256];
        for (int b = 0; b < 256; b++) lut[b] = dec_scalar(fmt, (uint8_t)b);
        for (int g = 0; g < G; g++)
            for (int l = 0; l < L; l++) {
                float s = 0;
                for (int i = 0; i < D_HEAD; i++) s += lut[Q[g * D_HEAD + i]] * lut[K[(size_t)l * D_HEAD + i]];
                o[(size_t)g * L + l] = s;
            }
    }
}
__attribute__((noinline, optimize("no-tree-vectorize"))) static void naive_context(int fmt, const uint8_t *S,
                                                                                   const uint8_t *V, float *o,
                                                                                   const float *sc, int G, int L) {
    if (fmt == F_INT8) {
        for (int g = 0; g < G; g++)
            for (int c = 0; c < D_HEAD; c++) {
                int32_t s = 0;
                for (int l = 0; l < L; l++) s += (int32_t)S[(size_t)g * L + l] * (int8_t)V[(size_t)l * D_HEAD + c];
                o[g * D_HEAD + c] = (float)s * sc[g];
            }
    } else {
        float lut[256];
        for (int b = 0; b < 256; b++) lut[b] = dec_scalar(fmt, (uint8_t)b);
        for (int g = 0; g < G; g++)
            for (int c = 0; c < D_HEAD; c++) {
                float s = 0;
                for (int l = 0; l < L; l++) s += lut[S[(size_t)g * L + l]] * lut[V[(size_t)l * D_HEAD + c]];
                o[g * D_HEAD + c] = s;
            }
    }
}

/* instruction-throughput probes: 12 independent register chains */
#define PEAK_CHAINS 12
static volatile int32_t g_vol_seed = 0x01020304;
__attribute__((noinline)) static uint64_t peak_dpbusd_k(long n) {
    vi a[PEAK_CHAINS], x = i_set1(g_vol_seed), y = i_set1(g_vol_seed + 1);
    for (int k = 0; k < PEAK_CHAINS; k++) a[k] = i_set1(k);
    for (long r = 0; r < n; r++) UNR for (int k = 0; k < PEAK_CHAINS; k++) a[k] = dpbusd(a[k], x, y);
    vi s = a[0];
    for (int k = 1; k < PEAK_CHAINS; k++) s = i_add(s, a[k]);
    int32_t o[NL];
    i_st(o, s);
    return (uint64_t)o[0];
}
__attribute__((noinline)) static uint64_t peak_dpbf16_k(long n) {
    vf a[PEAK_CHAINS];
    vi x = i_set1(0x3F803F80 + (g_vol_seed & 1)), y = i_set1(0x3C003C00);
    for (int k = 0; k < PEAK_CHAINS; k++) a[k] = f_set1((float)k);
    for (long r = 0; r < n; r++) UNR for (int k = 0; k < PEAK_CHAINS; k++) a[k] = dpbf16(a[k], x, y);
    vf s = a[0];
    for (int k = 1; k < PEAK_CHAINS; k++) s = f_add(s, a[k]);
    return (uint64_t)f_hsum(s);
}
__attribute__((noinline)) static uint64_t peak_addps_k(long n) {
    vf a[PEAK_CHAINS], x = f_set1(1e-7f * (float)(g_vol_seed & 7));
    for (int k = 0; k < PEAK_CHAINS; k++) a[k] = f_set1((float)k);
    for (long r = 0; r < n; r++) UNR for (int k = 0; k < PEAK_CHAINS; k++) a[k] = f_add(a[k], x);
    vf s = a[0];
    for (int k = 1; k < PEAK_CHAINS; k++) s = f_add(s, a[k]);
    return (uint64_t)f_hsum(s);
}
__attribute__((noinline)) static uint64_t peak_paddd_k(long n) {
    vi a[PEAK_CHAINS], x = i_set1(g_vol_seed);
    for (int k = 0; k < PEAK_CHAINS; k++) a[k] = i_set1(k);
    for (long r = 0; r < n; r++) UNR for (int k = 0; k < PEAK_CHAINS; k++) a[k] = i_add(a[k], x);
    vi s = a[0];
    for (int k = 1; k < PEAK_CHAINS; k++) s = i_add(s, a[k]);
    int32_t o[NL];
    i_st(o, s);
    return (uint64_t)o[0];
}
__attribute__((noinline)) static uint64_t readbw_k(const uint8_t *p, size_t n) {
    vi a0 = i_zero(), a1 = i_zero(), a2 = i_zero(), a3 = i_zero();
    for (size_t i = 0; i + 4 * NB <= n; i += 4 * NB) {
        a0 = i_add(a0, i_ld(p + i));
        a1 = i_add(a1, i_ld(p + i + NB));
        a2 = i_add(a2, i_ld(p + i + 2 * NB));
        a3 = i_add(a3, i_ld(p + i + 3 * NB));
    }
    int32_t o[NL];
    i_st(o, i_add(i_add(a0, a1), i_add(a2, a3)));
    return (uint64_t)o[0];
}

static inline const uint8_t *inst_in(job_t *j, int t, int i, int i0) {
    const cfg_t *c = j->c;
    if (j->alias) return j->in + (size_t)t * j->win + ((size_t)(i - i0) * c->in_inst) % j->win;
    return j->in + (size_t)i * c->in_inst;
}

static inline uint8_t *inst_out(job_t *j, int t, int i, int i0) {
    const cfg_t *c = j->c;
    if (j->alias_o) return j->out + (size_t)t * j->win_o + ((size_t)(i - i0) * c->out_inst) % j->win_o;
    return j->out + (size_t)i * c->out_inst;
}

/* one instance of a kernel; in/out are that instance's buffers */
static void run_instance(job_t *j, int t, int i, const uint8_t *in, uint8_t *out) {
    const cfg_t *c = j->c;
    const int G = c->G, L = c->L, d = c->d, u = c->u, fmt = c->fmt;
    const int peak = c->var == V_PEAK;
    const int nq = (peak && c->kn <= KN_PHASE_SOFTMAX) ? 1 : G;
    switch (c->kn) {
    case KN_ACC_SCORE:
        for (int g = 0; g < nq; g++)
            acc_any(fmt, in + (size_t)g * L * (D_HEAD / d), (float *)out + (size_t)g * L, L / u, D_HEAD / d, u);
        break;
    case KN_ACC_CONTEXT:
        for (int g = 0; g < nq; g++)
            acc_any(fmt, in + (size_t)g * D_HEAD * (L / d), (float *)out + (size_t)g * D_HEAD, D_HEAD / u, L / d, u);
        break;
    case KN_SOFTMAX:
        for (int g = 0; g < nq; g++) sm_any(fmt, (const float *)in + (size_t)g * L, out + (size_t)g * L, g_tmp[t], L);
        break;
    case KN_PHASE_SOFTMAX: {
        float *row = g_tmp[t] + L; /* second half of the scratch */
        for (int g = 0; g < nq; g++) {
            acc_any(fmt, in + (size_t)g * L * (D_HEAD / d), row, L / u, D_HEAD / d, u);
            sm_any(fmt, row, out + (size_t)g * L, g_tmp[t], L);
        }
        break;
    }
    case KN_BASE_SCORE: {
        const uint8_t *Q = j->aux + (size_t)i * G * D_HEAD;
        if (fmt == F_INT8) {
            uint8_t *qu = g_qu[t];
            for (int k = 0; k < G * D_HEAD; k++) qu[k] = Q[k] ^ 0x80;
            bs_i8_any(qu, in, (float *)out, L, G);
        } else {
            uint32_t *qb = g_bf[t];
            for (int k = 0; k < G * 64; k++)
                qb[k] = bf16_of(fmt, Q[2 * k]) | ((uint32_t)bf16_of(fmt, Q[2 * k + 1]) << 16);
            (fmt == F_E4M3 ? bs_bf_e4m3 : bs_bf_e5m2)(qb, in, (float *)out, L, G);
        }
        break;
    }
    case KN_BASE_CONTEXT: {
        const uint8_t *S = j->aux + (size_t)i * G * L;
        if (fmt == F_INT8) {
            bc_i8_any(S, in, (float *)out, j->sscale + (size_t)i * G, L, G);
        } else {
            uint32_t *sb = g_bf[t];
            for (int k = 0; k < G * L / 2; k++)
                sb[k] = bf16_of(fmt, S[2 * k]) | ((uint32_t)bf16_of(fmt, S[2 * k + 1]) << 16);
            (fmt == F_E4M3 ? bc_bf_e4m3 : bc_bf_e5m2)(sb, in, (float *)out, L, G);
        }
        break;
    }
    case KN_NAIVE_SCORE:
        naive_score(fmt, j->aux + (size_t)i * G * D_HEAD, in, (float *)out, G, L);
        break;
    case KN_NAIVE_CONTEXT:
        naive_context(fmt, j->aux + (size_t)i * G * L, in, (float *)out, j->sscale + (size_t)i * G, G, L);
        break;
    case KN_TRANSPOSE:
        tr_v2h_k(in, out, c->in_inst / 512);
        break;
    case KN_READBW:
        j->sink[t * 8] += readbw_k(in, c->in_inst);
        break;
    default:
        break;
    }
}

static void phase_job(int t, void *a) {
    job_t *j = a;
    const cfg_t *c = j->c;
    switch (c->kn) {
    case KN_NOOP:
        return;
    case KN_PEAK_DPBUSD:
        j->sink[t * 8] += peak_dpbusd_k(j->iters);
        return;
    case KN_PEAK_DPBF16:
        j->sink[t * 8] += peak_dpbf16_k(j->iters);
        return;
    case KN_PEAK_ADDPS:
        j->sink[t * 8] += peak_addps_k(j->iters);
        return;
    case KN_PEAK_PADDD:
        j->sink[t * 8] += peak_paddd_k(j->iters);
        return;
    default:
        break;
    }
    if (c->var == V_PEAK) {
        const uint8_t *in = j->in + (size_t)t * c->in_inst;
        uint8_t *out = j->out + (size_t)t * c->out_inst;
        for (long r = 0; r < j->iters; r++) run_instance(j, t, t, in, out);
        return;
    }
    int i0, i1;
    inst_range(t, c->ninst, &i0, &i1);
    for (int i = i0; i < i1; i++) run_instance(j, t, i, inst_in(j, t, i, i0), inst_out(j, t, i, i0));
}

/* -------------------------------------------------------------- reorders */
static void block_score(int fmt, const uint8_t *K, uint8_t *Kb, int L, int G) { /* row-major -> kernel layout */
    const int B = G == 1 ? 8 : G == 4 ? 4 : 2, gs = NL * B; /* keys per block group */
    for (int l = 0; l < L; l++)
        for (int i = 0; i < D_HEAD; i++) {
            size_t o, base = (size_t)(l / gs) * 128 * gs;
            int b = (l % gs) / NL;
            if (fmt == F_INT8) o = base + ((i / 4) * B + b) * NL * 4 + (l % NL) * 4 + i % 4;
            else o = base + ((i / 2) * B + b) * NL * 2 + (l % NL) * 2 + i % 2;
            Kb[o] = K[(size_t)l * D_HEAD + i];
        }
}
static void block_context(int fmt, const uint8_t *V, uint8_t *Vb, int L, int G) {
    for (int l = 0; l < L; l++)
        for (int c = 0; c < D_HEAD; c++) {
            size_t o;
            if (fmt == F_INT8) o = ((size_t)(c / NL) * (L / 4) + l / 4) * NL * 4 + (c % NL) * 4 + l % 4;
            else o = ((size_t)(c / NL) * (L / 2) + l / 2) * NL * 2 + (c % NL) * 2 + l % 2;
            Vb[o] = V[(size_t)l * D_HEAD + c];
        }
}

/* ------------------------------------------------------------ arena mgmt */
static uint8_t *A_in, *A_out;
static size_t A_in_n, A_out_n;
static int A_fmt = -1, A_kind = -1;

static size_t round_up(size_t x, size_t a) { return (x + a - 1) / a * a; }
static size_t phase_in(const cfg_t *c) { return round_up((size_t)c->ninst * c->in_inst, 4096); }
static size_t phase_out(const cfg_t *c) { return round_up((size_t)c->ninst * c->out_inst, 4096); }
static size_t hi_reps_in(const cfg_t *c) {
    size_t p = phase_in(c);
    size_t r = (GiB + p - 1) / p;
    return r < 2 ? 2 : r;
}
static size_t hi_reps_out(const cfg_t *c) {
    size_t p = phase_out(c);
    size_t r = (512 * MiB + p - 1) / p;
    return r < 2 ? 2 : r;
}
/* lo: the phase does not fit in cache (input + output > LO_CAP; rule of 2026-11-26 -- before it, input
 * and output were tested separately, which left e.g. a 96 MiB input window plus 96 MiB of fresh outputs) */
static int lo_big(const cfg_t *c) {
    return c->var == V_LO && c->kn != KN_READBW && phase_in(c) + phase_out(c) > LO_CAP;
}
static size_t need_in(const cfg_t *c) {
    if (c->kn == KN_READBW) return phase_in(c);
    if (c->var == V_PEAK) return round_up((size_t)P.T * c->in_inst, 4096);
    if (c->var == V_HI) return hi_reps_in(c) * phase_in(c);
    if (lo_big(c)) return (size_t)P.T * round_up(LO_WIN + c->in_inst, 4096);
    return phase_in(c);
}
static size_t need_out(const cfg_t *c) {
    if (c->var == V_PEAK) return round_up((size_t)P.T * c->out_inst, 4096);
    if (c->var == V_HI && c->ninst > 128) return (size_t)P.T * round_up(LO_WIN + c->out_inst, 4096); /* streaming run */
    if (c->var == V_HI) return hi_reps_out(c) * phase_out(c);
    if (lo_big(c)) return (size_t)P.T * round_up(LO_WIN + c->out_inst, 4096);
    return phase_out(c);
}

static void arena_prepare(cfg_t *cs, int n, int k) {
    /* (re)allocate for the group of consecutive configs sharing (fmt, kind) */
    const cfg_t *c = &cs[k];
    if (c->kind == K_NONE) return;
    if (c->fmt == A_fmt && c->kind == A_kind) return;
    size_t ni = 0, no = 0;
    for (int q = k; q < n && cs[q].fmt == c->fmt && cs[q].kind == c->kind; q++) {
        if (need_in(&cs[q]) > ni) ni = need_in(&cs[q]);
        if (need_out(&cs[q]) > no) no = need_out(&cs[q]);
    }
    free(A_in);
    free(A_out);
    A_in_n = round_up(ni, 2 * MiB);
    A_out_n = round_up(no, 2 * MiB);
    A_in = aligned_alloc(2 * MiB, A_in_n);
    A_out = aligned_alloc(2 * MiB, A_out_n);
    if (!A_in || !A_out) {
        fprintf(stderr, "alloc failed\n");
        exit(1);
    }
    double t0 = now_ns();
    if (c->kind == K_SCORES_F32) fill_scores((float *)A_in, A_in_n, c->fmt);
    else fill_bytes(A_in, A_in_n, c->fmt, c->kind, 12345 + c->fmt * 7 + c->kind);
    fill_zero(A_out, A_out_n);
    fprintf(stderr, "[arena] %s/%s in %.0f MiB out %.0f MiB fill %.2f s\n", FMT_NAME[c->fmt], KIND_NAME[c->kind],
            A_in_n / (double)MiB, A_out_n / (double)MiB, (now_ns() - t0) / 1e9);
    A_fmt = c->fmt;
    A_kind = c->kind;
}

static int cmp_d(const void *a, const void *b) {
    double x = *(const double *)a, y = *(const double *)b;
    return (x > y) - (x < y);
}

/* ---------------------------------------------------------------- bench */
static void bench(cfg_t *cs, int n, FILE *out, int launch, const char *build) {
    for (int k = 0; k < n; k++) {
        cfg_t *c = &cs[k];
        arena_prepare(cs, n, k);
        job_t *j = calloc(1, sizeof *j);
        j->c = c;
        P.spin = c->spin;
        uint8_t *aux = NULL;
        float *ssc = NULL;
        if (c->kn == KN_BASE_SCORE || c->kn == KN_NAIVE_SCORE) {
            aux = aligned_alloc(64, round_up((size_t)c->ninst * c->G * D_HEAD, 64));
            fill_bytes(aux, (size_t)c->ninst * c->G * D_HEAD, c->fmt, K_OPERAND, 99);
        } else if (c->kn == KN_BASE_CONTEXT || c->kn == KN_NAIVE_CONTEXT) {
            aux = aligned_alloc(64, round_up((size_t)c->ninst * c->G * c->L, 64));
            fill_bytes(aux, (size_t)c->ninst * c->G * c->L, c->fmt, K_S, 98);
            ssc = malloc((size_t)c->ninst * c->G * 4);
            for (size_t q = 0; q < (size_t)c->ninst * c->G; q++) ssc[q] = c->fmt == F_INT8 ? 1.f / 127.f : 1.f;
        }
        j->aux = aux;
        j->sscale = ssc;
        size_t pin_ = phase_in(c), pout = phase_out(c);
        size_t R = c->var == V_HI && c->kn != KN_READBW ? hi_reps_in(c) : 1;
        size_t Ro = c->var == V_HI && c->ninst <= 128 ? hi_reps_out(c) : 1;
        if (lo_big(c)) {
            j->alias = 1;
            j->win = (LO_WIN / c->in_inst) * c->in_inst;
            if (j->win < c->in_inst) j->win = c->in_inst;
        }
        /* lo phases that do not fit, and the long streaming runs (ninst > 128): outputs reuse a per-thread
         * window. lo: the outputs of the instances of one input window (same period, so input + output
         * windows stay <= ~3.4 MiB per thread, inside L2 + the thread's L3 share); streaming: 256 KiB,
         * L2-resident (the scores of one instance are consumed by the next kernel while hot), so only the
         * K/V input stream is cold */
        if (lo_big(c) || (c->var == V_HI && c->ninst > 128)) {
            j->alias_o = 1;
            j->win_o = c->var == V_HI ? (256 * KiB / c->out_inst) * c->out_inst : (j->win / c->in_inst) * c->out_inst;
            if (j->win_o < c->out_inst) j->win_o = c->out_inst;
        }
        /* peak / instruction probes: calibrate iterations to ~2 ms per dispatch */
        int is_probe = c->kn >= KN_PEAK_DPBUSD;
        if (c->var == V_PEAK || is_probe) {
            j->in = A_in;
            j->out = A_out;
            j->iters = is_probe ? 1000 : 4;
            double tt = pool_run(phase_job, j);
            tt = pool_run(phase_job, j);
            long it = (long)(j->iters * 2e6 / (tt > 1 ? tt : 1));
            j->iters = it < 1 ? 1 : it;
        }
        double *ns = malloc(sizeof(double) * (c->reps + c->warm));
        double total = c->var == V_PEAK || is_probe ? (double)P.T * j->iters : (double)c->ninst;
        double work = total * c->work_inst;
        if (c->kn == KN_PEAK_DPBUSD) work = total * PEAK_CHAINS * NL * 4;       /* MACs */
        else if (c->kn == KN_PEAK_DPBF16) work = total * PEAK_CHAINS * NL * 2;  /* MACs */
        else if (c->kn == KN_PEAK_ADDPS || c->kn == KN_PEAK_PADDD) work = total * PEAK_CHAINS * NL; /* lane ops */
        else if (c->kn == KN_READBW) work = (double)c->ninst * c->in_inst;
        double cks = 0;
        for (int r = 0; r < c->warm + c->reps; r++) {
            if (!(c->var == V_PEAK || is_probe)) {
                size_t rr = (size_t)r % R, ro = (size_t)r % Ro;
                j->in = A_in + (c->kn == KN_READBW ? 0 : rr * pin_);
                j->out = A_out + ro * pout;
            }
            double t = pool_run(phase_job, j);
            ns[r] = t;
            double g[MAXT];
            for (int q = 0; q < P.T; q++) g[q] = P.ghz[q];
            qsort(g, P.T, sizeof(double), cmp_d);
            /* consume outputs: sample one float/byte per instance */
            double ck = 0;
            if (c->kn <= KN_TRANSPOSE && c->var == V_PEAK) {
                for (int i = 0; i < P.T; i++) ck += j->out[(size_t)i * c->out_inst + (size_t)(r * 37) % c->out_inst];
            } else if (c->kn <= KN_TRANSPOSE) {
                for (int t = 0; t < P.T; t++) {
                    int i0, i1;
                    inst_range(t, c->ninst, &i0, &i1);
                    for (int i = i0; i < i1; i++) ck += inst_out(j, t, i, i0)[(size_t)(r * 37) % c->out_inst];
                }
            } else {
                for (int q = 0; q < P.T; q++) ck += (double)(j->sink[q * 8] & 0xFF);
            }
            cks += ck;
            fprintf(out, "%d,%s,%d,%s,%s,%s,%s,%s,%d,%d,%s,%s,%d,%d,%d,%.0f,%.6g,%s,%.3f,%.3f,%.3f\n", launch,
                    build, P.T, c->id, KN_NAME[c->kn], FMT_NAME[c->fmt], c->shape, VAR_NAME[c->var], c->d, c->u,
                    c->spin ? "spin" : "sleep", j->alias ? (j->alias_o ? "alias_io" : "alias_i") : "fresh", c->ninst, r, r < c->warm, t, work,
                    c->unit, g[0], g[P.T / 2], g[P.T - 1]);
        }
        /* stdout summary: median of timed reps */
        qsort(ns + c->warm, c->reps, sizeof(double), cmp_d);
        double med = ns[c->warm + c->reps / 2];
        fprintf(stderr, "%-44s med %10.1f ns  rate %9.2f %s/ns  ck %.3g\n", c->id, med, work / med, c->unit, cks);
        fflush(out);
        free(ns);
        free(aux);
        free(ssc);
        free(j);
    }
}

/* ---------------------------------------------------------------- check */
static void dump(const char *dir, const char *name, const char *ext, const void *p, size_t n) {
    char path[1024];
    snprintf(path, sizeof path, "%s/%s.%s.bin", dir, name, ext);
    FILE *f = fopen(path, "wb");
    if (!f || fwrite(p, 1, n, f) != n) {
        perror(path);
        exit(1);
    }
    fclose(f);
}

static void check(const char *dir) {
    char mpath[1024];
    snprintf(mpath, sizeof mpath, "%s/manifest.txt", dir);
    FILE *man = fopen(mpath, "w");
    const int ninst = 8, L = 2048;
    const char *shapes[] = {"gpt3-6.7b", "llama3.1-8b", "llama3.1-70b"};
    for (int fmt = 0; fmt < 3; fmt++) {
        for (int si = 0; si < 3; si++) {
            const int G = shape_G(shapes[si]);
            /* (4,4): the capacity-derived headline point (headline unit, 2026-11-26). The FP8 fold
             * supports u <= 8 only, so (1,16) is not a kernel configuration. */
            const int du[4][2] = {{1, 4}, {4, 8}, {8, 4}, {4, 4}};
            for (int kn = KN_ACC_SCORE; kn <= KN_TRANSPOSE; kn++) {
                int ndu = (kn == KN_ACC_SCORE || kn == KN_ACC_CONTEXT || kn == KN_PHASE_SOFTMAX) ? 4 : 1;
                if (kn == KN_TRANSPOSE && fmt != F_E4M3) continue;
                for (int q = 0; q < ndu; q++) {
                    cfg_t c;
                    memset(&c, 0, sizeof c);
                    c.kn = kn;
                    c.fmt = fmt;
                    c.G = G;
                    c.L = L;
                    c.d = du[q][0];
                    c.u = du[q][1];
                    c.var = V_LO;
                    c.ninst = ninst;
                    snprintf(c.shape, sizeof c.shape, "%s", shapes[si]);
                    derive(&c);
                    snprintf(c.id, sizeof c.id, "%s_%s_%s_d%d_u%d", KN_NAME[kn], FMT_NAME[fmt], shapes[si], c.d, c.u);
                    size_t nin = (size_t)ninst * c.in_inst, nout = (size_t)ninst * c.out_inst;
                    uint8_t *in = aligned_alloc(64, round_up(nin, 64));
                    uint8_t *inb = aligned_alloc(64, round_up(nin, 64));
                    uint8_t *out = aligned_alloc(64, round_up(nout, 64));
                    memset(out, 0xEE, nout);
                    job_t *j = calloc(1, sizeof *j);
                    j->c = &c;
                    uint8_t *aux = NULL;
                    float *ssc = NULL;
                    if (c.kind == K_SCORES_F32) {
                        const float *b = get_score_base(fmt);
                        for (size_t z = 0; z < nin / 4; z++) ((float *)in)[z] = b[(z * 7) % SCORE_BASE_N];
                    } else {
                        fill_bytes(in, nin, fmt, c.kind, 777 + kn);
                    }
                    memcpy(inb, in, nin);
                    if (kn >= KN_BASE_SCORE && kn <= KN_NAIVE_CONTEXT) {
                        int sc = kn == KN_BASE_SCORE || kn == KN_NAIVE_SCORE;
                        size_t na = (size_t)ninst * G * (sc ? D_HEAD : L);
                        aux = aligned_alloc(64, round_up(na, 64));
                        fill_bytes(aux, na, fmt, sc ? K_OPERAND : K_S, 555 + kn);
                        ssc = malloc((size_t)ninst * G * 4);
                        for (int z = 0; z < ninst * G; z++) ssc[z] = fmt == F_INT8 ? 1.f / (100 + z) : 1.f;
                        dump(dir, c.id, "aux", aux, na);
                        dump(dir, c.id, "scale", ssc, (size_t)ninst * G * 4);
                        if (kn == KN_BASE_SCORE || kn == KN_BASE_CONTEXT)
                            for (int i = 0; i < ninst; i++)
                                (sc ? block_score : block_context)(fmt, in + (size_t)i * c.in_inst,
                                                                   inb + (size_t)i * c.in_inst, L, G);
                    }
                    j->aux = aux;
                    j->sscale = ssc;
                    j->in = inb;
                    j->out = out;
                    pool_run(phase_job, j);
                    dump(dir, c.id, "in", in, nin);
                    dump(dir, c.id, "out", out, nout);
                    fprintf(man, "%s %s %s %s %d %d %d %d\n", c.id, KN_NAME[kn], FMT_NAME[fmt], shapes[si], c.d, c.u,
                            G, ninst);
                    free(in);
                    free(inb);
                    free(out);
                    free(aux);
                    free(ssc);
                    free(j);
                }
            }
        }
    }
    fclose(man);
    fprintf(stderr, "check dump written to %s\n", dir);
}

/* ----------------------------------------------------------------- main */
static int parse_cpus(const char *s, int *cpus) {
    int n = 0;
    while (*s) {
        int a = strtol(s, (char **)&s, 10), b = a;
        if (*s == '-') b = strtol(s + 1, (char **)&s, 10);
        for (int x = a; x <= b; x++) cpus[n++] = x;
        if (*s == ',') s++;
    }
    return n;
}

int main(int argc, char **argv) {
    const char *cpus = "0-31", *cfgp = NULL, *outp = NULL, *chk = NULL, *build = "unknown";
    int launch = 0;
    for (int a = 1; a < argc; a++) {
        if (!strcmp(argv[a], "--cpus")) cpus = argv[++a];
        else if (!strcmp(argv[a], "--configs")) cfgp = argv[++a];
        else if (!strcmp(argv[a], "--out")) outp = argv[++a];
        else if (!strcmp(argv[a], "--launch")) launch = atoi(argv[++a]);
        else if (!strcmp(argv[a], "--build")) build = argv[++a];
        else if (!strcmp(argv[a], "--check")) chk = argv[++a];
        else if (!strcmp(argv[a], "--inputs")) snprintf(g_input_dir, sizeof g_input_dir, "%s", argv[++a]);
        else {
            fprintf(stderr, "unknown arg %s\n", argv[a]);
            return 1;
        }
    }
    P.T = parse_cpus(cpus, P.cpus);
    P.spin = 0;
    P.prev_spin = 0;
    pool_start();
    for (int t = 0; t < P.T; t++) {
        g_tmp[t] = aligned_alloc(64, 2 * 2048 * 4);
        g_qu[t] = aligned_alloc(64, 8 * 128);
        g_bf[t] = aligned_alloc(64, 8 * 1024 * 4);
    }
    if (chk) {
        check(chk);
        pool_stop();
        return 0;
    }
    cfg_t *cs;
    int n = parse_configs(cfgp, &cs);
    FILE *out = fopen(outp, "a");
    /* launch warm-up: >= 0.5 s of all-thread work (frequency ramp) */
    {
        cfg_t w;
        memset(&w, 0, sizeof w);
        w.kn = KN_PEAK_ADDPS;
        job_t *j = calloc(1, sizeof *j);
        j->c = &w;
        j->iters = 200000;
        double t0 = now_ns();
        while (now_ns() - t0 < 0.6e9) pool_run(phase_job, j);
        free(j);
    }
    fprintf(stderr, "[launch %d] threads %d mxcsr %#x build %s\n", launch, P.T, P.mxcsr[0], build);
    bench(cs, n, out, launch, build);
    fclose(out);
    pool_stop();
    return 0;
}
